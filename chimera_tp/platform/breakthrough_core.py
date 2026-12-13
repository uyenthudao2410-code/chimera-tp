"""CHIMERA Breakthrough Core — 4 Zero-SQLite, Stdlib-Only, Lazy-Ready Reliability Engines.

Obeys all 7 CHIMERA Invariant Laws (Law 7: <80 MiB daemon RSS, 0 B boot RSS when
lazily imported, 0 new SQLite DBs, 0 external dependencies, CREATE_NO_WINDOW on Windows):

  1. Zero-Silence Exception Trap   — bounded 256-slot dedup swallow store + AST scanner + guard
  2. Living-Corpse & Drift Radar   — <10 ms /proc (deleted) scan + 60s-cached software genome + drift
  3. Mycelium Release Spore        — LF-normalized tar.gz + MANIFEST.sha256 + HMAC-SHA256 + atomic stage
  4. Self-Growing Chaos Vaccine    — chimera.auto_scar.v1 sanitized scar store + proxy-immune 5xx replay
"""

from __future__ import annotations

import ast
import collections
import contextlib
import gzip
import hashlib
import hmac
import http.client
import io
import json
import os
import platform
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

__all__ = [
    # 1. Zero-Silence Exception Trap
    "record_swallow",
    "get_silent_swallows",
    "reset_silent_swallows",
    "scan_silent_excepts",
    "swallow_guard",
    # 2. Living-Corpse & Cluster-Drift Radar
    "scan_living_corpses",
    "collect_software_genome",
    "detect_cluster_drift",
    # 3. Mycelium Auto-Converging Release Spore
    "build_signed_release_spore",
    "verify_and_stage_release_spore",
    "check_epoch_convergence",
    # 4. Self-Growing Chaos Vaccine
    "record_auto_scar",
    "load_auto_scars",
    "replay_auto_scars",
]


# ---------------------------------------------------------------------------
# Shared lightweight helpers (stdlib-only, no eager chimera_tp imports)
# ---------------------------------------------------------------------------

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SEMVER_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+._][A-Za-z0-9.]+)?)\b")
_EPOCH_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_EPOCH_DATE_RE = re.compile(r"(20\d{6})$")


def _chimera_home(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.environ.get("CHIMERA_HOME", "").strip()
    return Path(env).expanduser() if env else (Path.home() / ".chimera")


def _default_releases_root(chimera_home: Path | str | None = None) -> Path:
    if chimera_home is not None:
        return Path(chimera_home) / "releases"
    env_override = os.environ.get("CHIMERA_RELEASES_ROOT", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "chimera" / "releases"
    xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg_data) / "chimera" / "releases"


def _loopback_opener() -> urllib.request.OpenerDirector:
    """Return a URL opener immune to HTTP_PROXY/HTTPS_PROXY for loopback probes."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _atomic_write_json(path: Path, obj: Any) -> None:
    raw = json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(path, raw)


def _run_version_cmd(cmd: list[str], timeout_s: float = 2.0) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0 and out:
            return out.splitlines()[0].strip()
    except Exception:
        return None
    return None


def _extract_version_token(raw: str | None) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    m = _SEMVER_RE.search(s)
    return m.group(1) if m else s


# ---------------------------------------------------------------------------
# 1. Zero-Silence Exception Trap
# ---------------------------------------------------------------------------

_MAX_SWALLOW_SLOTS = 256
_MAX_SWALLOW_MSG_LEN = 160
_SWALLOW_LOCK = threading.Lock()
_SWALLOW_STORE: collections.OrderedDict[tuple[str, int, str], dict[str, Any]] = collections.OrderedDict()


def _caller_location(stacklevel: int) -> tuple[str, int]:
    try:
        frame = sys._getframe(max(1, int(stacklevel)))
        return str(frame.f_code.co_filename), int(frame.f_lineno)
    except (ValueError, AttributeError):
        return "<unknown>", 0


def record_swallow(
    exc: BaseException | str | None = None,
    context: str = "",
    *,
    file: str | None = None,
    line: int | None = None,
    ring: Any | None = None,
    stacklevel: int = 1,
) -> dict[str, Any]:
    """Record a caught/swallowed exception in the bounded 256-slot dedup store.

    Optionally emits a compact structured event to a `TelemetryRing` instance.
    """
    if exc is None:
        _, active_exc, _ = sys.exc_info()
        exc = active_exc

    if isinstance(exc, BaseException):
        exc_type = type(exc).__name__
        raw_msg = str(exc) or (str(context) if context else exc_type)
    elif exc is not None:
        exc_type = str(exc).strip() or "UnknownException"
        raw_msg = str(context).strip() if context else exc_type
    else:
        exc_type = "UnknownException"
        raw_msg = str(context).strip()

    if file is None or line is None:
        det_file, det_line = _caller_location(stacklevel + 1)
        f_str = det_file if file is None else str(file)
        ln = det_line if line is None else int(line)
    else:
        f_str = str(file)
        ln = int(line)

    msg = str(raw_msg)[:_MAX_SWALLOW_MSG_LEN]
    ctx = str(context or "")[:80]
    now = round(time.time(), 3)
    key = (f_str, ln, exc_type)

    with _SWALLOW_LOCK:
        existing = _SWALLOW_STORE.get(key)
        if existing is not None:
            existing["count"] = int(existing["count"]) + 1
            existing["last_msg"] = msg
            existing["last_ts"] = now
            if ctx:
                existing["context"] = ctx
            _SWALLOW_STORE.move_to_end(key)
            snapshot = dict(existing)
        else:
            while len(_SWALLOW_STORE) >= _MAX_SWALLOW_SLOTS:
                _SWALLOW_STORE.popitem(last=False)
            entry = {
                "file": f_str,
                "line": ln,
                "exc_type": exc_type,
                "count": 1,
                "last_msg": msg,
                "last_ts": now,
                "first_ts": now,
                "context": ctx,
            }
            _SWALLOW_STORE[key] = entry
            snapshot = dict(entry)

    if ring is not None and hasattr(ring, "append"):
        with contextlib.suppress(Exception):
            ring.append(
                {
                    "kind": "silent_swallow",
                    "file": snapshot["file"],
                    "line": snapshot["line"],
                    "exc_type": snapshot["exc_type"],
                    "count": snapshot["count"],
                    "last_msg": snapshot["last_msg"],
                    "context": snapshot["context"],
                    "ts": snapshot["last_ts"],
                }
            )

    return snapshot


def get_silent_swallows(threshold: int = 3) -> dict[str, Any]:
    """Return all tracked swallowed exceptions and alert entries meeting `threshold`."""
    thr = max(1, int(threshold))
    with _SWALLOW_LOCK:
        entries = [dict(v) for v in _SWALLOW_STORE.values()]
    entries.sort(key=lambda e: (-int(e["count"]), -float(e["last_ts"])))
    alert_entries = [e for e in entries if int(e["count"]) >= thr]
    return {
        "ok": True,
        "threshold": thr,
        "max_slots": _MAX_SWALLOW_SLOTS,
        "total_entries": len(entries),
        "total_swallows": sum(int(e["count"]) for e in entries),
        "alert_count": len(alert_entries),
        "alert_entries": alert_entries,
        "entries": entries,
        "has_alert": bool(alert_entries),
    }


def reset_silent_swallows() -> dict[str, Any]:
    """Clear the bounded silent-swallow store."""
    with _SWALLOW_LOCK:
        cleared = len(_SWALLOW_STORE)
        _SWALLOW_STORE.clear()
    return {"ok": True, "cleared": cleared}


class swallow_guard(contextlib.ContextDecorator):
    """Context manager / decorator that replaces silent `except: pass` with tracked swallows."""

    def __init__(
        self,
        context: str = "",
        *,
        catch: tuple[type[BaseException], ...] = (Exception,),
        ring: Any | None = None,
        file: str | None = None,
        line: int | None = None,
    ) -> None:
        self.context = str(context or "")
        self.catch = catch
        self.ring = ring
        self.file = file
        self.line = line
        self.caught: BaseException | None = None
        self.entry: dict[str, Any] | None = None

    def _recreate_cm(self) -> "swallow_guard":
        return swallow_guard(
            self.context,
            catch=self.catch,
            ring=self.ring,
            file=self.file,
            line=self.line,
        )

    def __enter__(self) -> "swallow_guard":
        self.caught = None
        self.entry = None
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        if exc_val is None or not isinstance(exc_val, self.catch):
            return False
        f_name = self.file
        l_no = self.line
        if (f_name is None or l_no is None) and exc_tb is not None:
            # Walk to the deepest traceback frame where the exception originated
            tb = exc_tb
            while tb.tb_next is not None:
                tb = tb.tb_next
            if f_name is None:
                f_name = str(tb.tb_frame.f_code.co_filename)
            if l_no is None:
                l_no = int(tb.tb_lineno)
        self.caught = exc_val
        self.entry = record_swallow(
            exc_val,
            self.context,
            file=f_name,
            line=l_no,
            ring=self.ring,
            stacklevel=2,
        )
        return True


def _is_silent_handler_body(body: list[ast.stmt]) -> str | None:
    if not body:
        return None
    saw_pass = False
    saw_ellipsis = False
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            saw_pass = True
        elif (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            saw_ellipsis = True
        else:
            return None
    if saw_pass:
        return "pass"
    if saw_ellipsis:
        return "ellipsis"
    return None


def scan_silent_excepts(
    root: Path | str,
    *,
    max_files: int = 1000,
    exclude_dirs: tuple[str, ...] = (
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        "build",
        "dist",
        ".pytest_cache",
        ".mypy_cache",
    ),
) -> dict[str, Any]:
    """Fast stdlib AST scanner reporting `except ...: pass` hotspots under `root`."""
    t0 = time.perf_counter()
    root_path = Path(root)
    py_files: list[Path] = []
    excluded = set(exclude_dirs)

    if root_path.is_file():
        if root_path.suffix == ".py":
            py_files.append(root_path)
        base_dir = root_path.parent
    elif root_path.is_dir():
        base_dir = root_path
        limit = max(1, int(max_files))
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = [d for d in sorted(dirnames) if d not in excluded]
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    py_files.append(Path(dirpath) / fn)
                    if len(py_files) >= limit:
                        break
            if len(py_files) >= limit:
                break
    else:
        return {
            "ok": False,
            "error": f"path_not_found:{root_path}",
            "root": str(root_path),
            "files_scanned": 0,
            "parse_errors": 0,
            "hotspot_count": 0,
            "hotspots": [],
            "top_files": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    hotspots: list[dict[str, Any]] = []
    per_file: dict[str, int] = {}
    parse_errors = 0

    for fp in py_files:
        try:
            src = fp.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=str(fp))
        except (OSError, SyntaxError, ValueError):
            parse_errors += 1
            continue

        try:
            rel = fp.relative_to(base_dir).as_posix()
        except ValueError:
            rel = fp.name

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                kind = _is_silent_handler_body(node.body)
                if kind is not None:
                    if node.type is None:
                        exc_name = "bare_except"
                    else:
                        try:
                            exc_name = ast.unparse(node.type)
                        except Exception:
                            exc_name = getattr(node.type, "id", "Exception")
                    hotspots.append(
                        {
                            "file": rel,
                            "line": int(node.lineno),
                            "exc_type": exc_name,
                            "kind": kind,
                        }
                    )
                    per_file[rel] = per_file.get(rel, 0) + 1

    hotspots.sort(key=lambda h: (h["file"], h["line"]))
    top_files = [
        {"file": f, "count": c}
        for f, c in sorted(per_file.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    ]
    return {
        "ok": True,
        "root": str(root_path),
        "files_scanned": len(py_files),
        "parse_errors": parse_errors,
        "hotspot_count": len(hotspots),
        "hotspots": hotspots,
        "top_files": top_files,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


# ---------------------------------------------------------------------------
# 2. Living-Corpse & Cluster-Drift Radar
# ---------------------------------------------------------------------------

_GENOME_CACHE_LOCK = threading.Lock()
_GENOME_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CORE_DRIFT_KEYS = ("chimera", "chimera_shim")
_DEFAULT_DRIFT_KEYS = ("chimera", "chimera_shim", "antigravity", "agy")


_OS_DESKTOP_COMM_EXACT = frozenset(
    {
        "dbus-daemon",
        "dbus-broker",
        "dbus-launch",
        "pipewire",
        "pipewire-pulse",
        "pipewire-media-",
        "wireplumber",
        "dconf-service",
        "xwayland",
        "xorg",
        "bwrap",
        "gjs",
        "gjs-console",
        "pulseaudio",
        "systemd",
        "(sd-pam)",
        "ssh-agent",
        "gpg-agent",
        "snapd",
        "im-launch",
        "update-notifier",
        "nm-applet",
        "obexd",
        "colord",
        "upowerd",
        "polkitd",
        "udisksd",
        "rtkit-daemon",
        "thermald",
        "accounts-daemon",
        "bluetoothd",
        "localsearch-3",
        "tinysparql-3",
    }
)
_OS_DESKTOP_COMM_PREFIXES = (
    "gnome-",
    "org.gnome.",
    "gsd-",
    "gvfs",
    "ibus-",
    "xdg-",
    "gcr-",
    "goa-",
    "mutter-",
    "glycin-",
    "at-spi",
    "user-session-",
    "pipewire-",
    "evolution-",
    "tracker-",
    "systemd-",
    "fcitx",
    "webkit",
)
_APP_RUNTIME_COMM_PREFIXES = (
    "python",
    "node",
    "chimera",
    "antigravity",
    "agy",
    "electron",
    "esbuild",
    "language_server",
    "deno",
    "bun",
    "uv",
    "uvicorn",
    "gunicorn",
    "rustc",
    "cargo",
)
_SYSTEM_LIB_PREFIXES = ("/usr/lib/", "/usr/lib64/", "/lib/", "/lib64/")


def _is_os_desktop_daemon(comm: str) -> bool:
    low = comm.strip().lower()
    if not low:
        return False
    return low in _OS_DESKTOP_COMM_EXACT or low.startswith(_OS_DESKTOP_COMM_PREFIXES)


def _is_app_runtime_comm(comm: str) -> bool:
    low = comm.strip().lower()
    if not low:
        return True
    return low.startswith(_APP_RUNTIME_COMM_PREFIXES)


def _extract_deleted_map_path(line: str, *, include_system_libs: bool = True) -> str | None:
    """Extract a deleted `.so` or `.asar` mapped file path from a `/proc/<pid>/maps` line."""
    if "(deleted)" not in line:
        return None
    parts = line.strip().split(None, 5)
    if len(parts) < 6:
        return None
    raw_target = parts[5].strip()
    if not raw_target.endswith("(deleted)"):
        return None
    clean = raw_target[: -len("(deleted)")].strip()
    if not clean:
        return None
    # Ignore Linux anonymous/shared-memory pseudo-mappings (memfd, /dev/shm, /dev/zero, SYSV)
    if clean.startswith(("/dev/", "/memfd:", "memfd:", "/SYSV", "[")):
        return None
    base = posixpath.basename(clean.replace("\\", "/"))
    if base.endswith(".asar"):
        return clean
    if base.endswith(".so") or ".so." in base:
        if not include_system_libs and clean.startswith(_SYSTEM_LIB_PREFIXES):
            return None
        return clean
    return None


def _scan_proc_corpses(
    proc_root: Path,
    *,
    uid: int | None = None,
    max_pids: int = 512,
) -> tuple[int, list[dict[str, Any]]]:
    corpses: list[dict[str, Any]] = []
    scanned = 0
    is_real_proc = str(proc_root) == "/proc"
    if uid is not None:
        target_uid: int | None = int(uid)
    elif hasattr(os, "getuid"):
        target_uid = os.getuid()
    else:
        target_uid = None

    try:
        it = os.scandir(proc_root)
    except OSError:
        return 0, []

    with it:
        for entry in it:
            if scanned >= max_pids:
                break
            if not entry.name.isdigit():
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if target_uid is not None and st.st_uid != target_uid:
                continue

            scanned += 1
            pid_path = entry.path
            deleted_cwd: str | None = None
            deleted_maps: list[str] = []
            reasons: list[str] = []

            # 0. Read /proc/<pid>/comm first (tiny 1-line read) to avoid heavy maps reads on OS desktop daemons
            comm = ""
            comm_path = os.path.join(pid_path, "comm")
            with contextlib.suppress(OSError):
                with open(comm_path, "r", encoding="utf-8", errors="replace") as cfh:
                    comm = cfh.read(128).strip()

            # 1. Always inspect /proc/<pid>/cwd across all uid PIDs
            cwd_path = os.path.join(pid_path, "cwd")
            cwd_target: str | None = None
            try:
                if os.path.islink(cwd_path):
                    cwd_target = os.readlink(cwd_path)
                elif not is_real_proc and os.path.isfile(cwd_path):
                    # Mock fallback on unprivileged platforms where symlinks aren't created
                    with open(cwd_path, "r", encoding="utf-8", errors="replace") as wfh:
                        cwd_target = wfh.readline().strip()
            except OSError:
                cwd_target = None

            if cwd_target and "(deleted)" in cwd_target:
                deleted_cwd = cwd_target
                reasons.append("deleted_cwd")

            # 2. Inspect /proc/<pid>/maps for deleted .so / .asar mappings (skip OS desktop session daemons)
            if not _is_os_desktop_daemon(comm):
                include_sys = _is_app_runtime_comm(comm)
                maps_path = os.path.join(pid_path, "maps")
                seen_maps: set[str] = set()
                with contextlib.suppress(OSError):
                    with open(maps_path, "rb") as mfh:
                        raw_maps = mfh.read()
                    if b"(deleted)" in raw_maps:
                        for raw_line in raw_maps.splitlines():
                            if b"(deleted)" not in raw_line:
                                continue
                            mp = _extract_deleted_map_path(
                                raw_line.decode("utf-8", errors="replace"),
                                include_system_libs=include_sys,
                            )
                            if mp and mp not in seen_maps:
                                seen_maps.add(mp)
                                deleted_maps.append(mp)
                                if len(deleted_maps) >= 16:
                                    break

            if deleted_maps:
                reasons.append("deleted_mapped_artifact")

            if reasons:
                corpses.append(
                    {
                        "pid": int(entry.name),
                        "comm": comm,
                        "deleted_cwd": deleted_cwd,
                        "deleted_maps": deleted_maps,
                        "reasons": reasons,
                    }
                )

    return scanned, corpses


def _scan_windows_corpses(chimera_home: Path | str | None = None) -> list[dict[str, Any]]:
    corpses: list[dict[str, Any]] = []
    ch = _chimera_home(chimera_home)

    rt_candidates: list[Path] = [ch / "runtime.json"]
    if chimera_home is None:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            p = Path(local_app) / "chimera" / "runtime.json"
            if p not in rt_candidates:
                rt_candidates.append(p)

    seen_dirs: set[str] = set()
    for rt_path in rt_candidates:
        if not rt_path.is_file():
            continue
        try:
            rt = json.loads(rt_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(rt, dict):
            continue
        src_dir = str(rt.get("runtime_source_dir") or "").strip()
        if src_dir and src_dir not in seen_dirs:
            seen_dirs.add(src_dir)
            sp = Path(src_dir)
            if not sp.is_dir() or not (sp / "chimera_tp").is_dir():
                corpses.append(
                    {
                        "pid": rt.get("pid"),
                        "kind": "missing_runtime_source_dir",
                        "path": src_dir,
                        "runtime_beacon": str(rt_path),
                        "reasons": ["runtime_source_dir_missing"],
                    }
                )

    rel_root = _default_releases_root(chimera_home)
    desired_p = rel_root / "DESIRED_RELEASE.json"
    if desired_p.is_file():
        with contextlib.suppress(OSError, ValueError):
            desired = json.loads(desired_p.read_text(encoding="utf-8", errors="replace"))
            epoch = str(desired.get("epoch") or "").strip() if isinstance(desired, dict) else ""
            if epoch:
                ep_dir = rel_root / epoch
                if not ep_dir.is_dir():
                    corpses.append(
                        {
                            "pid": None,
                            "kind": "missing_active_release",
                            "epoch": epoch,
                            "path": str(ep_dir),
                            "reasons": ["active_release_path_missing"],
                        }
                    )

    cur_link = rel_root / "current"
    if cur_link.is_symlink() and not cur_link.is_dir():
        target = ""
        with contextlib.suppress(OSError):
            target = os.readlink(cur_link)
        corpses.append(
            {
                "pid": None,
                "kind": "dangling_current_release",
                "path": str(cur_link),
                "target": target,
                "reasons": ["current_release_symlink_broken"],
            }
        )

    return corpses


def scan_living_corpses(
    *,
    proc_root: Path | str | None = None,
    uid: int | None = None,
    chimera_home: Path | str | None = None,
    max_pids: int = 512,
) -> dict[str, Any]:
    """Detect living-corpse processes (deleted cwd / deleted mapped .so|.asar on Linux,
    or missing `runtime_source_dir` / active release paths on Windows).
    """
    t0 = time.perf_counter()
    if proc_root is not None:
        scanned, corpses = _scan_proc_corpses(Path(proc_root), uid=uid, max_pids=max_pids)
        os_name = "linux"
    elif os.name != "nt":
        scanned, corpses = _scan_proc_corpses(Path("/proc"), uid=uid, max_pids=max_pids)
        os_name = platform.system().lower() or "linux"
    else:
        scanned = 0
        corpses = _scan_windows_corpses(chimera_home=chimera_home)
        os_name = "windows"

    return {
        "ok": True,
        "os": os_name,
        "scanned_pids": scanned,
        "corpse_count": len(corpses),
        "corpses": corpses,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _parse_asar_package_version(asar_path: Path) -> str | None:
    """Fast pure-Python ASAR header parser extracting `package.json`'s `version` (<1 ms)."""
    if not asar_path.is_file():
        return None
    try:
        with asar_path.open("rb") as fh:
            hdr = fh.read(16)
            if len(hdr) < 16:
                return None
            _, header_pickle_size, _, json_len = struct.unpack("<IIII", hdr)
            if json_len == 0 or json_len > 64 * 1024 * 1024:
                return None
            hraw = fh.read(json_len)
            if len(hraw) < json_len:
                return None
            hjson = json.loads(hraw.decode("utf-8", errors="replace"))
            pkg_meta = (hjson.get("files") or {}).get("package.json")
            if not isinstance(pkg_meta, dict):
                return None
            size = int(pkg_meta.get("size") or 0)
            offset = int(pkg_meta.get("offset") or 0)
            if size <= 0 or size > 2 * 1024 * 1024 or offset < 0:
                return None
            data_base = 8 + header_pickle_size
            fh.seek(data_base + offset)
            pkg = json.loads(fh.read(size).decode("utf-8", errors="replace"))
            ver = str(pkg.get("version") or "").strip()
            return ver or None
    except Exception:
        return None


def _win_pe_file_version(exe_path: Path) -> str | None:
    """Read Windows PE FileVersion via ctypes version.dll without spawning a subprocess."""
    if os.name != "nt" or not exe_path.is_file():
        return None
    try:
        import ctypes
        from ctypes import wintypes

        ver_dll = ctypes.WinDLL("version", use_last_error=True)
        ver_dll.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        ver_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        ver_dll.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        ver_dll.GetFileVersionInfoW.restype = wintypes.BOOL
        ver_dll.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        ver_dll.VerQueryValueW.restype = wintypes.BOOL
        path_str = str(exe_path)
        dummy = wintypes.DWORD(0)
        size = ver_dll.GetFileVersionInfoSizeW(path_str, ctypes.byref(dummy))
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver_dll.GetFileVersionInfoW(path_str, 0, size, buf):
            return None

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
                ("dwFileFlagsMask", wintypes.DWORD),
                ("dwFileFlags", wintypes.DWORD),
                ("dwFileOS", wintypes.DWORD),
                ("dwFileType", wintypes.DWORD),
                ("dwFileSubtype", wintypes.DWORD),
                ("dwFileDateMS", wintypes.DWORD),
                ("dwFileDateLS", wintypes.DWORD),
            ]

        ptr = ctypes.c_void_p()
        length = wintypes.UINT(0)
        if not ver_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return None
        if not ptr.value or length.value < ctypes.sizeof(_VS_FIXEDFILEINFO):
            return None
        ffi = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        if ffi.dwSignature != 0xFEEF04BD:
            return None
        ms = ffi.dwFileVersionMS
        ls = ffi.dwFileVersionLS
        return f"{(ms >> 16) & 0xFFFF}.{ms & 0xFFFF}.{(ls >> 16) & 0xFFFF}"
    except Exception:
        return None


def _detect_antigravity_version() -> str | None:
    if os.name != "nt":
        for asar in (
            Path("/opt/antigravity/resources/app.asar"),
            Path("/usr/share/antigravity/resources/app.asar"),
            Path("/usr/lib/antigravity/resources/app.asar"),
        ):
            ver = _parse_asar_package_version(asar)
            if ver:
                return ver
        for pkg in (
            Path("/opt/antigravity/resources/app/package.json"),
            Path("/usr/share/antigravity/resources/app/package.json"),
        ):
            if pkg.is_file():
                with contextlib.suppress(OSError, ValueError):
                    v = str(json.loads(pkg.read_text(encoding="utf-8", errors="replace")).get("version") or "").strip()
                    if v:
                        return v
        return None

    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    bases: list[Path] = []
    if local_app:
        bases.append(Path(local_app) / "Programs" / "Antigravity")
    bases.append(Path("C:/Program Files/Antigravity"))

    for base in bases:
        ver = _parse_asar_package_version(base / "resources" / "app.asar")
        if ver:
            return ver
        pkg = base / "resources" / "app" / "package.json"
        if pkg.is_file():
            with contextlib.suppress(OSError, ValueError):
                v = str(json.loads(pkg.read_text(encoding="utf-8", errors="replace")).get("version") or "").strip()
                if v:
                    return v
        pe_ver = _win_pe_file_version(base / "Antigravity.exe")
        if pe_ver:
            return pe_ver
        vf = base / "version"
        if vf.is_file():
            with contextlib.suppress(OSError):
                v = vf.read_text(encoding="utf-8", errors="replace").strip()
                if v:
                    return v
    return None


def _detect_agy_version() -> tuple[str | None, str | None]:
    home = Path.home()
    candidates: list[Path] = [home / ".local" / "bin" / "agy"]
    if os.name == "nt":
        candidates.insert(0, home / ".local" / "bin" / "agy.exe")
        candidates.append(home / ".local" / "bin" / "agy.cmd")
    w = shutil.which("agy")
    if w:
        p = Path(w)
        if p not in candidates:
            candidates.append(p)
    for p in candidates:
        if p.is_file():
            raw = _run_version_cmd([str(p), "--version"], timeout_s=2.0)
            if raw:
                return _extract_version_token(raw), raw
    return None, None


def _detect_rustc_version() -> tuple[str | None, str | None]:
    candidates: list[Path] = []
    w = shutil.which("rustc")
    if w:
        candidates.append(Path(w))
    exe = "rustc.exe" if os.name == "nt" else "rustc"
    cargo_rustc = Path.home() / ".cargo" / "bin" / exe
    if cargo_rustc not in candidates:
        candidates.append(cargo_rustc)
    for p in candidates:
        if p.is_file():
            raw = _run_version_cmd([str(p), "--version"], timeout_s=2.0)
            if raw:
                return _extract_version_token(raw), raw
    return None, None


def collect_software_genome(
    chimera_home: Path | str | None = None,
    *,
    force_refresh: bool = False,
    cache_ttl_s: float = 60.0,
) -> dict[str, Any]:
    """Collect versions of chimera, chimera_shim, python, antigravity, agy, and rustc.

    Results are cached in memory per `chimera_home` for `cache_ttl_s` (default 60s).
    """
    ch = _chimera_home(chimera_home)
    cache_key = str(ch.resolve()) if ch.exists() else str(ch)
    now_mono = time.monotonic()

    if not force_refresh and cache_ttl_s > 0:
        with _GENOME_CACHE_LOCK:
            cached = _GENOME_CACHE.get(cache_key)
            if cached is not None and (now_mono - cached[0]) < cache_ttl_s:
                out = dict(cached[1])
                out["components"] = dict(cached[1]["components"])
                out["raw"] = dict(cached[1]["raw"])
                out["cached"] = True
                return out

    from .. import __version__ as chimera_version
    from .infra_shield import find_chimera_shim_binary

    shim_bin: Path | None = None
    if chimera_home is not None:
        exe = "chimera-shim.exe" if os.name == "nt" else "chimera-shim"
        local_shim = ch / "bin" / exe
        if local_shim.is_file():
            shim_bin = local_shim
    if shim_bin is None:
        shim_bin = find_chimera_shim_binary()

    shim_raw = _run_version_cmd([str(shim_bin), "--version"], timeout_s=2.0) if shim_bin else None
    shim_ver = _extract_version_token(shim_raw)
    py_ver = platform.python_version()
    ag_ver = _detect_antigravity_version()
    agy_ver, agy_raw = _detect_agy_version()
    rustc_ver, rustc_raw = _detect_rustc_version()

    components = {
        "chimera": str(chimera_version),
        "chimera_shim": shim_ver,
        "python": py_ver,
        "antigravity": ag_ver,
        "agy": agy_ver,
        "rustc": rustc_ver,
    }
    raw = {
        "chimera_shim_path": str(shim_bin) if shim_bin else None,
        "chimera_shim_raw": shim_raw,
        "agy_raw": agy_raw,
        "rustc_raw": rustc_raw,
    }
    result: dict[str, Any] = {
        "ok": True,
        "schema": "chimera.software_genome.v1",
        "node": platform.node(),
        "os": platform.system().lower(),
        "collected_at": round(time.time(), 2),
        "cached": False,
        "components": components,
        "raw": raw,
        **components,
    }

    with _GENOME_CACHE_LOCK:
        _GENOME_CACHE[cache_key] = (now_mono, result)

    out = dict(result)
    out["components"] = dict(components)
    out["raw"] = dict(raw)
    return out


def _extract_genome_components(genome: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(genome, dict):
        return {}
    if isinstance(genome.get("software_genome"), dict):
        genome = genome["software_genome"]
    if isinstance(genome.get("components"), dict):
        return dict(genome["components"])
    return dict(genome)


def _norm_ver(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("none", "null", "absent", "unknown"):
        return None
    return _extract_version_token(s)


def detect_cluster_drift(
    local_genome: dict[str, Any],
    peer_genomes: dict[str, dict[str, Any]] | list[dict[str, Any]],
    *,
    keys: tuple[str, ...] = _DEFAULT_DRIFT_KEYS,
    strict_optional: bool = False,
) -> dict[str, Any]:
    """Compare key software components (`chimera`, `chimera_shim`, `antigravity`, `agy`)
    between `local_genome` and one or more `peer_genomes`.
    """
    local_comp = _extract_genome_components(local_genome)
    peer_items: list[tuple[str, dict[str, Any]]] = []

    if isinstance(peer_genomes, dict):
        for pname, pval in sorted(peer_genomes.items()):
            if isinstance(pval, dict):
                peer_items.append((str(pname), _extract_genome_components(pval)))
    elif isinstance(peer_genomes, (list, tuple)):
        for idx, pval in enumerate(peer_genomes):
            if isinstance(pval, dict):
                pname = str(pval.get("node") or pval.get("peer") or f"peer_{idx}")
                peer_items.append((pname, _extract_genome_components(pval)))

    drifts: list[dict[str, Any]] = []
    for pname, pcomp in peer_items:
        for k in keys:
            lv = _norm_ver(local_comp.get(k))
            pv = _norm_ver(pcomp.get(k))
            if lv == pv:
                continue
            is_core = k in _CORE_DRIFT_KEYS
            if not is_core and not strict_optional and (lv is None or pv is None):
                continue
            drifts.append(
                {
                    "peer": pname,
                    "component": k,
                    "local": lv,
                    "remote": pv,
                    "severity": "alert" if is_core else "degraded",
                }
            )

    return {
        "ok": True,
        "peers_checked": len(peer_items),
        "compared_keys": list(keys),
        "drift_count": len(drifts),
        "has_drift": bool(drifts),
        "drifts": drifts,
    }


# ---------------------------------------------------------------------------
# 3. Mycelium Auto-Converging Release Spore
# ---------------------------------------------------------------------------

_SPORE_SKIP_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".venv", "venv"})
_SPORE_SKIP_SUFFIXES = frozenset({".pyc", ".pyo", ".tmp"})
_TEXT_EXTS = frozenset(
    {
        ".py",
        ".rs",
        ".sh",
        ".ps1",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".md",
        ".txt",
        ".cfg",
        ".ini",
        ".conf",
        ".service",
        ".timer",
        ".path",
        ".js",
        ".ts",
        ".css",
        ".html",
        ".sql",
        ".xml",
    }
)


def _validate_epoch(epoch: str) -> str:
    ep = str(epoch or "").strip()
    if not ep or ep in (".", "..") or not _EPOCH_RE.fullmatch(ep):
        raise ValueError(f"invalid_epoch:{ep!r}")
    return ep


def _normalize_secret(secret: bytes | str) -> bytes:
    raw = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if not raw:
        raise ValueError("empty_secret")
    return raw


def _sign_spore_manifest(epoch: str, tree_sha256: str, file_count: int, secret: bytes) -> str:
    msg = f"{epoch}|{tree_sha256}|{int(file_count)}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _normalize_lf_if_text(path: Path, data: bytes) -> bytes:
    if path.suffix.lower() in _TEXT_EXTS and b"\x00" not in data:
        return data.replace(b"\r\n", b"\n")
    return data


def _collect_spore_files(release_dir: Path) -> list[tuple[str, Path]]:
    collected: list[tuple[str, Path]] = []
    for sub in ("chimera_tp", "scripts"):
        sub_dir = release_dir / sub
        if not sub_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(sub_dir):
            dirnames[:] = [d for d in sorted(dirnames) if d not in _SPORE_SKIP_DIRS]
            for fn in sorted(filenames):
                if fn == ".DS_Store" or any(fn.endswith(suf) for suf in _SPORE_SKIP_SUFFIXES):
                    continue
                fp = Path(dirpath) / fn
                if fp.is_symlink() or not fp.is_file():
                    continue
                rel = fp.relative_to(release_dir).as_posix()
                collected.append((rel, fp))

    shim_rs = release_dir / "native" / "chimera_shim.rs"
    if shim_rs.is_file() and not shim_rs.is_symlink():
        collected.append(("native/chimera_shim.rs", shim_rs))

    collected.sort(key=lambda item: item[0])
    return collected


def build_signed_release_spore(
    release_dir: Path | str,
    epoch: str,
    secret: bytes | str,
    out_tar_gz: Path | str | None = None,
) -> dict[str, Any]:
    """Create a deterministic, LF-normalized tar.gz release spore of
    `chimera_tp/` + `scripts/` + `native/chimera_shim.rs` with `MANIFEST.sha256`
    and an HMAC-SHA256 signature over `(epoch, tree_sha256, file_count)`.
    """
    ep = _validate_epoch(epoch)
    secret_bytes = _normalize_secret(secret)
    rel_dir = Path(release_dir).resolve()
    if not rel_dir.is_dir():
        raise FileNotFoundError(f"release_dir_not_found:{rel_dir}")

    files = _collect_spore_files(rel_dir)
    if not files:
        raise ValueError(f"no_spore_files_found_in:{rel_dir}")

    manifest_lines: list[str] = []
    payloads: list[tuple[str, bytes]] = []
    for rel_posix, fp in files:
        raw = _normalize_lf_if_text(fp, fp.read_bytes())
        digest = hashlib.sha256(raw).hexdigest()
        manifest_lines.append(f"{digest}  {rel_posix}\n")
        payloads.append((rel_posix, raw))

    manifest_bytes = "".join(manifest_lines).encode("utf-8")
    tree_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    file_count = len(payloads)
    signature = _sign_spore_manifest(ep, tree_sha256, file_count, secret_bytes)

    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for rel_posix, raw in payloads:
                ti = tarfile.TarInfo(name=rel_posix)
                ti.size = len(raw)
                ti.mtime = 0
                ti.uid = 0
                ti.gid = 0
                ti.uname = ""
                ti.gname = ""
                ti.mode = 0o755 if rel_posix.endswith(".sh") else 0o644
                tf.addfile(ti, io.BytesIO(raw))

            mti = tarfile.TarInfo(name="MANIFEST.sha256")
            mti.size = len(manifest_bytes)
            mti.mtime = 0
            mti.uid = 0
            mti.gid = 0
            mti.uname = ""
            mti.gname = ""
            mti.mode = 0o644
            tf.addfile(mti, io.BytesIO(manifest_bytes))

    tar_bytes = buf.getvalue()
    out_path_str: str | None = None
    if out_tar_gz is not None:
        out_p = Path(out_tar_gz)
        _atomic_write_bytes(out_p, tar_bytes)
        out_path_str = str(out_p)

    return {
        "ok": True,
        "schema": "chimera.release_spore.v1",
        "epoch": ep,
        "tree_sha256": tree_sha256,
        "file_count": file_count,
        "signature": signature,
        "tar_sha256": hashlib.sha256(tar_bytes).hexdigest(),
        "tar_bytes_len": len(tar_bytes),
        "tar_bytes": tar_bytes,
        "out_path": out_path_str,
    }


def _validate_safe_member_path(name: str) -> str:
    if not name or "\x00" in name or "\\" in name:
        raise ValueError(f"unsafe_tar_member_path:{name!r}")
    if name.startswith("/") or name.startswith("~"):
        raise ValueError(f"absolute_tar_member_path:{name!r}")
    clean = name[2:] if name.startswith("./") and name != "./" else name
    parts = clean.split("/")
    if not parts or ":" in parts[0]:
        raise ValueError(f"unsafe_tar_member_path:{name!r}")
    for seg in parts:
        if seg in ("", ".", ".."):
            raise ValueError(f"path_traversal_detected:{name!r}")
    norm = posixpath.normpath(clean)
    if norm != clean or norm.startswith("/") or norm.startswith(".."):
        raise ValueError(f"path_traversal_detected:{name!r}")
    return clean


def _parse_manifest_sha256(manifest_bytes: bytes) -> dict[str, str]:
    entries: dict[str, str] = {}
    text = manifest_bytes.decode("utf-8")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2:
            raise ValueError(f"malformed_manifest_line:{raw_line!r}")
        digest, rel = parts[0].strip().lower(), parts[1].strip()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"invalid_manifest_sha256:{digest!r}")
        clean_rel = _validate_safe_member_path(rel)
        if clean_rel == "MANIFEST.sha256" or clean_rel in entries:
            raise ValueError(f"invalid_or_duplicate_manifest_entry:{clean_rel!r}")
        entries[clean_rel] = digest
    if not entries:
        raise ValueError("empty_manifest")
    return entries


def verify_and_stage_release_spore(
    tar_bytes: bytes,
    signature: str,
    expected_epoch: str,
    releases_root: Path | str,
    secret: bytes | str,
) -> dict[str, Any]:
    """Verify HMAC-SHA256 signature, reject path traversal/unsafe members, verify
    every file's SHA-256 against `MANIFEST.sha256`, and atomically stage into
    `releases_root/<expected_epoch>`.
    """
    ep = _validate_epoch(expected_epoch)
    secret_bytes = _normalize_secret(secret)
    sig = str(signature or "").strip().lower()
    if not sig:
        raise ValueError("missing_signature")
    if not isinstance(tar_bytes, (bytes, bytearray)) or not tar_bytes:
        raise ValueError("empty_tar_bytes")

    # 1. Inspect and read entire archive in memory BEFORE touching the filesystem
    files_in_tar: dict[str, tuple[bytes, int]] = {}
    manifest_bytes: bytes | None = None

    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ValueError(f"unsafe_tar_member_type:{member.name!r}")
                if member.isdir():
                    # Still validate directory member names against traversal
                    trimmed = member.name.rstrip("/")
                    if trimmed and trimmed != ".":
                        _validate_safe_member_path(trimmed)
                    continue
                if not member.isfile():
                    raise ValueError(f"unsupported_tar_member:{member.name!r}")

                clean_name = _validate_safe_member_path(member.name)
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise ValueError(f"unreadable_tar_member:{clean_name!r}")
                data = extracted.read()

                if clean_name == "MANIFEST.sha256":
                    if manifest_bytes is not None:
                        raise ValueError("duplicate_manifest")
                    manifest_bytes = data
                else:
                    if clean_name in files_in_tar:
                        raise ValueError(f"duplicate_tar_member:{clean_name!r}")
                    mode = 0o755 if (member.mode & 0o111) else 0o644
                    files_in_tar[clean_name] = (data, mode)
    except tarfile.TarError as exc:
        raise ValueError(f"invalid_tar_gz:{exc}") from exc

    if manifest_bytes is None:
        raise ValueError("missing_manifest")

    # 2. Parse manifest & verify HMAC-SHA256 via constant-time compare_digest
    manifest = _parse_manifest_sha256(manifest_bytes)
    tree_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    file_count = len(manifest)
    expected_sig = _sign_spore_manifest(ep, tree_sha256, file_count, secret_bytes)
    if not hmac.compare_digest(sig, expected_sig):
        raise ValueError("invalid_hmac_signature")

    # 3. Verify exact file set parity & every file's SHA-256 against MANIFEST.sha256
    if set(files_in_tar.keys()) != set(manifest.keys()):
        missing = sorted(set(manifest.keys()) - set(files_in_tar.keys()))
        extra = sorted(set(files_in_tar.keys()) - set(manifest.keys()))
        raise ValueError(f"manifest_file_set_mismatch:missing={missing[:5]},extra={extra[:5]}")

    for rel_path, expected_hash in manifest.items():
        data, _ = files_in_tar[rel_path]
        actual_hash = hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(actual_hash, expected_hash):
            raise ValueError(f"file_sha256_mismatch:{rel_path}")

    # 4. Atomically stage into releases_root/<expected_epoch>
    root = Path(releases_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    final_dir = (root / ep).resolve()
    if final_dir.parent != root:
        raise ValueError(f"unsafe_stage_target:{final_dir}")

    stage_dir = root / f".stage_{ep}_{os.getpid()}_{time.time_ns()}"
    backup_dir = root / f".prev_{ep}_{os.getpid()}_{time.time_ns()}"
    stage_dir.mkdir(parents=True, exist_ok=False)
    stage_resolved = stage_dir.resolve()
    try:
        for rel_path, (data, mode) in files_in_tar.items():
            dest = (stage_dir / rel_path).resolve()
            if not dest.is_relative_to(stage_resolved):
                raise ValueError(f"stage_escape_detected:{rel_path}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            if os.name != "nt":
                with contextlib.suppress(OSError):
                    os.chmod(dest, mode)

        (stage_dir / "MANIFEST.sha256").write_bytes(manifest_bytes)

        if final_dir.exists():
            os.replace(final_dir, backup_dir)
            try:
                os.replace(stage_dir, final_dir)
            except Exception:
                if backup_dir.exists() and not final_dir.exists():
                    os.replace(backup_dir, final_dir)
                raise
            shutil.rmtree(backup_dir, ignore_errors=True)
        else:
            os.replace(stage_dir, final_dir)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    return {
        "ok": True,
        "verified": True,
        "epoch": ep,
        "staged_dir": str(final_dir),
        "tree_sha256": tree_sha256,
        "file_count": file_count,
        "signature_prefix": sig[:16],
    }


def check_epoch_convergence(
    local_epoch: str | None,
    cluster_epoch: str | None,
) -> dict[str, Any]:
    """Decide whether the local node needs to converge to `cluster_epoch`."""
    loc = str(local_epoch or "").strip()
    clu = str(cluster_epoch or "").strip()

    if not clu:
        return {
            "ok": True,
            "local_epoch": loc,
            "cluster_epoch": clu,
            "converged": True,
            "needs_convergence": False,
            "action": "noop",
            "reason": "no_cluster_epoch",
        }
    if loc == clu:
        return {
            "ok": True,
            "local_epoch": loc,
            "cluster_epoch": clu,
            "converged": True,
            "needs_convergence": False,
            "action": "noop",
            "reason": "already_converged",
        }

    reason = "local_epoch_missing" if not loc else "epoch_mismatch"
    direction = "upgrade"
    ml = _EPOCH_DATE_RE.search(loc)
    mc = _EPOCH_DATE_RE.search(clu)
    if ml and mc and int(mc.group(1)) < int(ml.group(1)):
        direction = "rollback"

    return {
        "ok": True,
        "local_epoch": loc,
        "cluster_epoch": clu,
        "converged": False,
        "needs_convergence": True,
        "action": "stage_and_converge",
        "direction": direction,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# 4. Self-Growing Chaos Vaccine (Auto-Scars)
# ---------------------------------------------------------------------------

_AUTO_SCAR_SCHEMA = "chimera.auto_scar.v1"
_REPLAY_SAFE_METHODS = frozenset({"GET", "HEAD"})
_SENSITIVE_PARAM_TOKENS = (
    "token",
    "secret",
    "key",
    "auth",
    "password",
    "passwd",
    "pwd",
    "sig",
    "signature",
    "cookie",
    "session",
    "jwt",
    "bearer",
    "cred",
)


def _auto_scars_dir(chimera_home: Path | str | None = None) -> Path:
    return _chimera_home(chimera_home) / "auto_scars"


def _sanitize_scar_path(raw_path: str) -> str:
    """Strip any scheme/host and drop secret/token query parameters."""
    text = str(raw_path or "/").strip()
    parsed = urllib.parse.urlsplit(text)
    clean_path = parsed.path or "/"
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path

    if not parsed.query:
        return clean_path

    safe_pairs: list[tuple[str, str]] = []
    for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        kl = k.lower()
        vl = v.lower()
        if any(tok in kl for tok in _SENSITIVE_PARAM_TOKENS):
            continue
        if vl.startswith("bearer ") or vl.startswith("eyj"):
            continue
        safe_pairs.append((k, v))

    if not safe_pairs:
        return clean_path
    return f"{clean_path}?{urllib.parse.urlencode(safe_pairs, doseq=True)}"


def record_auto_scar(
    method: str,
    path: str,
    status: int,
    *,
    source: str = "python",
    chimera_home: Path | str | None = None,
    detail: str = "",
) -> dict[str, Any]:
    """Atomically store a sanitized `chimera.auto_scar.v1` fixture under `<chimera_home>/auto_scars/`."""
    meth = str(method or "GET").strip().upper() or "GET"
    clean_path = _sanitize_scar_path(path)
    code = int(status)
    scar_hash = hashlib.sha256(f"{meth}:{clean_path}".encode("utf-8")).hexdigest()[:16]

    scar: dict[str, Any] = {
        "schema": _AUTO_SCAR_SCHEMA,
        "id": f"scar_{scar_hash}",
        "method": meth,
        "path": clean_path,
        "status": code,
        "ts": round(time.time(), 2),
        "source": str(source or "python")[:64],
    }
    if detail:
        scar["detail"] = str(detail)[:160]

    scar_file = _auto_scars_dir(chimera_home) / f"scar_{scar_hash}.json"
    _atomic_write_json(scar_file, scar)
    return {
        "ok": True,
        "scar_file": str(scar_file),
        "scar": scar,
    }


def load_auto_scars(
    chimera_home: Path | str | None = None,
    *,
    max_scars: int = 100,
) -> list[dict[str, Any]]:
    """Load sanitized `chimera.auto_scar.v1` fixtures from `<chimera_home>/auto_scars/scar_*.json`."""
    limit = int(max_scars)
    if limit <= 0:
        return []
    sdir = _auto_scars_dir(chimera_home)
    if not sdir.is_dir():
        return []

    loaded: list[tuple[float, dict[str, Any]]] = []
    for fp in sdir.glob("scar_*.json"):
        try:
            obj = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("schema") != _AUTO_SCAR_SCHEMA:
            continue
        meth = str(obj.get("method") or "").strip().upper()
        raw_path = str(obj.get("path") or "").strip()
        if not meth or not raw_path:
            continue
        clean_path = _sanitize_scar_path(raw_path)
        ts_val = obj.get("ts")
        try:
            ts = float(ts_val) if ts_val is not None else fp.stat().st_mtime
        except (TypeError, ValueError, OSError):
            ts = 0.0
        entry = {
            "schema": _AUTO_SCAR_SCHEMA,
            "id": str(obj.get("id") or fp.stem),
            "method": meth,
            "path": clean_path,
            "status": int(obj.get("status") or 500),
            "ts": ts,
            "source": str(obj.get("source") or "unknown")[:64],
            "file": fp.name,
        }
        if obj.get("detail"):
            entry["detail"] = str(obj["detail"])[:160]
        loaded.append((ts, entry))

    loaded.sort(key=lambda item: (-item[0], item[1]["id"]))
    return [item[1] for item in loaded[:limit]]


def replay_auto_scars(
    anchor_url: str,
    chimera_home: Path | str | None = None,
    max_scars: int = 20,
    *,
    timeout_s: float = 3.0,
) -> dict[str, Any]:
    """Replay recorded GET/HEAD auto-scars against `anchor_url` via proxy-immune loopback opener.

    Fails if ANY replayed scar returns HTTP 5xx or triggers a connection/protocol error.
    """
    t0 = time.perf_counter()
    base = str(anchor_url).rstrip("/")
    scars = load_auto_scars(chimera_home=chimera_home, max_scars=max(1, int(max_scars)))

    opener = _loopback_opener()
    total = 0
    passed = 0
    skipped = 0
    failed: list[dict[str, Any]] = []

    for sc in scars:
        method = str(sc.get("method") or "GET").upper()
        if method not in _REPLAY_SAFE_METHODS:
            skipped += 1
            continue

        total += 1
        path = _sanitize_scar_path(str(sc.get("path") or "/"))
        url = f"{base}{path}"
        req = urllib.request.Request(url, method=method)

        try:
            with opener.open(req, timeout=timeout_s) as resp:
                status = int(getattr(resp, "status", 200))
                resp.read(4096)
            if 500 <= status < 600:
                failed.append(
                    {
                        "id": sc.get("id"),
                        "method": method,
                        "path": path,
                        "status": status,
                        "error": f"http_{status}",
                    }
                )
            else:
                passed += 1
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 500))
            if 500 <= status < 600:
                failed.append(
                    {
                        "id": sc.get("id"),
                        "method": method,
                        "path": path,
                        "status": status,
                        "error": f"http_{status}",
                    }
                )
            else:
                passed += 1
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
            failed.append(
                {
                    "id": sc.get("id"),
                    "method": method,
                    "path": path,
                    "status": 0,
                    "error": str(exc)[:160],
                }
            )

    return {
        "ok": len(failed) == 0,
        "anchor_url": base,
        "total": total,
        "passed": passed,
        "failed_count": len(failed),
        "failed": failed,
        "skipped": skipped,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
