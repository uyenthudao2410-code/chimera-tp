"""CHIMERA Omega-Spine: MCP 2025-03-26 Streamable HTTP Server (`/mcp` on `:9780`).

Exposes 6 crisp Eager Super-Tools (never 40 bloated tools) over JSON-RPC 2.0
Streamable HTTP with `Mcp-Session-Id` session management, strict CWD / repo
confinement (`resolve_safe_repo`), Iron Cage + Singleflight coalescing, in-RAM
atomic patch syntax gating with rollback, BLAKE2s verification caching, and
Hive/Akashic/Tournament integration.
"""

from __future__ import annotations

import ast
import collections
import fnmatch
import hashlib
import json
import math
import os
import re
import shutil
import sys
import textwrap
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .. import __version__
from .iron_cage import IronCage, compute_workspace_fingerprint, get_iron_cage, resolve_console_python
from .mcp_catalog import EAGER_SUPER_TOOLS, catalog_reply
from .precog_tournament import PrecogVerifier, ShadowTournament, syntax_gate_content
from .workspace_paths import _is_chimera_release_dir as _is_chimera_release_dir
from .workspace_paths import resolve_safe_repo as _resolve_safe_repo

MCP_PROTOCOL_VERSION = "2025-03-26"
_RUNTIME_SOURCE_DIR = str(Path(__file__).resolve().parents[1]).replace("\\", "/")

_SKIP_DIRS = frozenset({
    ".git",
    "bin",
    "obj",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "target",
    "dist",
    "build",
    "artifacts",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".chimera_cold_backing",
})

_TEXT_EXTS = frozenset({
    ".cs", ".csproj", ".sln", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".rs", ".c", ".h", ".cpp", ".hpp", ".go", ".java", ".json", ".toml", ".yaml",
    ".yml", ".xml", ".md", ".txt", ".ini", ".cfg", ".sh", ".ps1", ".sql", ".html",
    ".css", ".razor", ".xaml",
})

# Older hook clients import this alias. Both paths now enforce the same
# release-directory and relative-root checks without loading C# parsers.
_fallback_resolve_safe_repo = _resolve_safe_repo


_SVHOME_REPO_MIRRORS: tuple[tuple[str, str], ...] = (
    ("e:/dev/chimera-tp", "/home/svhome/DEV/chimera-tp"),
    ("e:/dev/chung/.ch-relay/local-relay", "/home/svhome/DEV/Tqouta/local-relay"),
)


def _current_win_commit_pct() -> float:
    """Read current Windows OS Commit percentage via stdlib ctypes (+0 B boot RSS)."""
    if os.name != "nt":
        return 0.0
    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        ms = _MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(ms)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)) and ms.ullTotalPageFile > 0:
            used = ms.ullTotalPageFile - ms.ullAvailPageFile
            return round((100.0 * used) / ms.ullTotalPageFile, 2)
    except Exception:
        pass
    return 0.0


def _resolve_svhome_mirror(repo: Path, explicit_remote: str = "") -> str | None:
    cand = str(explicit_remote or "").strip()
    if cand:
        if cand.startswith("/home/svhome/") and ".." not in cand and not any(c in cand for c in ";|&$`\n\r"):
            return cand
        return None
    norm = str(repo.resolve()).replace("\\", "/").rstrip("/").lower()
    for win_prefix, linux_dir in _SVHOME_REPO_MIRRORS:
        if norm == win_prefix:
            return linux_dir
    return None


def _collect_dirty_overlay_bundle(
    local_repo: Path | None,
    *,
    explicit_files: list[str] | None = None,
    max_files: int = 128,
    max_raw_bytes: int = 4 * 1024 * 1024,
) -> tuple[str, list[str]] | None:
    """Pack uncommitted/modified local files into a compact base64 tar.gz for `/dev/shm` overlay on svhome.

    Returns `(tar_b64, deleted_rels)`, or `None` if dirty state exceeds safe inline teleport budget.
    """
    if local_repo is None or not local_repo.is_dir():
        return ("", [])
    import base64 as _b64
    import io as _io
    import subprocess as _sp
    import tarfile as _tf

    root = local_repo.resolve()
    candidates: set[str] = set()
    deleted: list[str] = []
    for ef in explicit_files or []:
        rel = str(ef or "").replace("\\", "/").lstrip("./")
        if rel and ".." not in rel.split("/"):
            candidates.add(rel)

    git_exe = shutil.which("git")
    if git_exe and (root / ".git").exists():
        flags = getattr(_sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = _sp.run(
                [git_exe, "--no-optional-locks", "status", "--porcelain", "-uall"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3.0,
                creationflags=flags,
            )
            if proc.returncode == 0:
                for line in (proc.stdout or "").splitlines():
                    if len(line) < 4:
                        continue
                    st_code = line[:2]
                    rel_part = line[3:].strip()
                    if " -> " in rel_part:
                        old_p, new_p = rel_part.split(" -> ", 1)
                        old_clean = old_p.strip().strip('"').replace("\\", "/")
                        if old_clean and ".." not in old_clean.split("/"):
                            deleted.append(old_clean)
                        rel_part = new_p
                    rel_clean = rel_part.strip().strip('"').replace("\\", "/")
                    if not rel_clean or ".." in rel_clean.split("/"):
                        continue
                    if "D" in st_code and not (root / rel_clean).exists():
                        deleted.append(rel_clean)
                    else:
                        candidates.add(rel_clean)
        except Exception:
            pass

    if not candidates and not deleted:
        return ("", [])
    if len(candidates) > max_files:
        # If explicit changed_files fits within budget, overlay at least changed_files + tests
        narrowed = [
            str(ef).replace("\\", "/").lstrip("./")
            for ef in (explicit_files or [])
            if ef and ".." not in str(ef).replace("\\", "/").split("/")
        ]
        if not narrowed or len(narrowed) > max_files:
            return None
        candidates = set(narrowed)

    total_bytes = 0
    valid_files: list[tuple[str, Path]] = []
    for rel in sorted(candidates):
        fp = (root / rel).resolve()
        try:
            fp.relative_to(root)
        except ValueError:
            continue
        if not fp.is_file():
            continue
        sz = fp.stat().st_size
        total_bytes += sz
        if total_bytes > max_raw_bytes:
            return None
        valid_files.append((rel, fp))

    if not valid_files:
        return ("", deleted[:max_files])

    buf = _io.BytesIO()
    with _tf.open(fileobj=buf, mode="w:gz", compresslevel=5) as tf:
        for rel, fp in valid_files:
            tf.add(fp, arcname=rel)
    return (_b64.b64encode(buf.getvalue()).decode("ascii"), deleted[:max_files])


_SVHOME_SHM_RUNNER_PY = r'''
import base64, io, json, os, shutil, subprocess, sys, tarfile, time
from pathlib import Path

req = json.loads(sys.stdin.read())
remote_dir = Path(req["remote_dir"])
if not remote_dir.is_dir():
    print("__CHIMERA_EXILE_FALLBACK__:missing_remote_dir", file=sys.stderr)
    sys.exit(91)

# Law 3 peer_guard fuse on svhome: verify /dev/shm free >= 512 MiB
shm_root = Path("/dev/shm")
use_shm = shm_root.is_dir() and (shutil.disk_usage(shm_root).free >= 512 * 1024 * 1024)
tar_b64 = req.get("tar_b64") or ""
deleted = req.get("deleted") or []
if (tar_b64 or deleted) and not use_shm:
    print("__CHIMERA_EXILE_FALLBACK__:shm_low_memory", file=sys.stderr)
    sys.exit(92)

py_candidates = [
    str(remote_dir / ".venv/bin/python"),
    os.path.expanduser("~/.venvs/chimera/bin/python"),
    "python3",
]
py_bin = next((c for c in py_candidates if c == "python3" or os.access(c, os.X_OK)), "python3")
argv = list(req["argv"])
if argv and argv[0] == "__PY__":
    argv[0] = py_bin

work_dir = remote_dir
overlay_dir = None
try:
    if use_shm:
        overlay_dir = Path(os.path.realpath(str(shm_root))) / f"chimera_verify_{os.getpid()}_{time.time_ns() % 1000000}"
        overlay_prefix = str(overlay_dir) + os.sep
        # Cross-mount zero-copy symlink tree (ext4 -> /dev/shm tmpfs in <4ms, 0 SSD writes!)
        cp = subprocess.run(["cp", "-as", f"{os.path.realpath(str(remote_dir))}/.", str(overlay_dir)], capture_output=True, text=True)
        if cp.returncode != 0:
            overlay_dir = None
        else:
            work_dir = overlay_dir
            for drel in deleted:
                norm_d = os.path.normpath(str(work_dir / drel))
                if norm_d.startswith(overlay_prefix) and os.path.lexists(norm_d):
                    os.unlink(norm_d)
            if tar_b64:
                raw_tar = base64.b64decode(tar_b64)
                with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:gz") as tf:
                    for m in tf.getmembers():
                        if not m.isfile():
                            continue
                        norm_dest = os.path.normpath(str(work_dir / m.name))
                        if not norm_dest.startswith(overlay_prefix):
                            continue
                        os.makedirs(os.path.dirname(norm_dest), exist_ok=True)
                        # CRITICAL: unlink symlink BEFORE writing so base repo file on SSD is NEVER touched!
                        if os.path.lexists(norm_dest):
                            os.unlink(norm_dest)
                        fobj = tf.extractfile(m)
                        if fobj is not None:
                            with open(norm_dest, "wb") as wf:
                                wf.write(fobj.read())
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if overlay_dir is not None:
        tmp_sub = overlay_dir / ".tmp_run"
        tmp_sub.mkdir(exist_ok=True)
        env["TMPDIR"] = str(tmp_sub)
    proc = subprocess.run(argv, cwd=str(work_dir), env=env, capture_output=True, text=True)
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    sys.exit(proc.returncode)
finally:
    if overlay_dir is not None and overlay_dir.exists():
        shutil.rmtree(overlay_dir, ignore_errors=True)
'''


def _run_svhome_exile_verify(
    remote_dir: str,
    exec_cmd: list[str] | str,
    runner: str,
    timeout_s: float,
    *,
    local_repo: Path | None = None,
    changed_files: list[str] | None = None,
) -> dict[str, Any] | None:
    """Mutation 3: Execute verify command in `/dev/shm` RAM-disk dirty-diff overlay on `svhome` (0 SSD wear)."""
    import shlex
    import subprocess as _sp

    if isinstance(exec_cmd, list):
        argv = [str(x) for x in exec_cmd]
        if argv and argv[0].lower().endswith(("python.exe", "pythonw.exe", "python", "python3")):
            argv[0] = "__PY__"
    else:
        raw_cmd = str(exec_cmd).strip()
        if not raw_cmd:
            return None
        argv = shlex.split(raw_cmd)

    overlay = _collect_dirty_overlay_bundle(local_repo, explicit_files=changed_files)
    if overlay is None:
        return None
    tar_b64, deleted_rels = overlay

    ssh_exe = shutil.which("ssh")
    if not ssh_exe:
        return None
    payload = json.dumps({
        "remote_dir": remote_dir,
        "argv": argv,
        "tar_b64": tar_b64,
        "deleted": deleted_rels,
    })
    import base64 as _b64

    runner_b64 = _b64.b64encode(_SVHOME_SHM_RUNNER_PY.encode("utf-8")).decode("ascii")
    remote_boot = f"python3 -c \"import base64;exec(base64.b64decode('{runner_b64}'))\""
    flags = getattr(_sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = _sp.run(
            [ssh_exe, "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "svhome", remote_boot],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5.0, float(timeout_s)),
            creationflags=flags,
        )
        err_txt = proc.stderr or ""
        if proc.returncode in (255, 91, 92) and ("__CHIMERA_EXILE_FALLBACK__" in err_txt or not proc.stdout.strip()):
            return None
        if proc.returncode != 0 and (
            "No module named pytest" in err_txt
            or ("cd: " in err_txt and "No such file or directory" in err_txt)
        ):
            return None
        return {
            "ok": proc.returncode == 0,
            "exit_code": int(proc.returncode),
            "timed_out": False,
            "stdout": proc.stdout or "",
            "stderr": err_txt,
            "conhost_avoided": True,
            "shm_overlay_used": True,
            "dirty_overlay_bytes": len(tar_b64),
        }
    except _sp.TimeoutExpired as exc:
        return {
            "ok": False,
            "exit_code": 124,
            "timed_out": True,
            "stdout": str(exc.stdout or ""),
            "stderr": f"svhome_exile_timeout_after_{timeout_s}s",
            "conhost_avoided": True,
        }
    except OSError:
        return None


def _fallback_outline_file(path: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    raw = path.read_text(encoding="utf-8", errors="replace")
    lines = raw.splitlines()
    ext = path.suffix.lower()
    symbols: list[dict[str, Any]] = []
    if ext == ".py":
        import ast
        try:
            tree = ast.parse(raw)
            for node in ast.walk(tree):
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    kind = "class" if isinstance(node, ast.ClassDef) else "function"
                    symbols.append({
                        "name": node.name,
                        "kind": kind,
                        "container": "",
                        "start_line": int(getattr(node, "lineno", 1)),
                        "end_line": int(getattr(node, "end_lineno", getattr(node, "lineno", 1))),
                        "signature": lines[node.lineno - 1].strip() if 0 < node.lineno <= len(lines) else node.name,
                    })
            symbols.sort(key=lambda s: s["start_line"])
        except SyntaxError:
            pass
    else:
        pat = re.compile(
            r"^\s*(?:public|private|protected|internal|static|async|virtual|override|sealed|abstract|partial|\s)*"
            r"(?P<kind>namespace|class|struct|record|interface|enum|function)\s+(?P<name>[A-Za-z_][A-Za-z0-9_.]*)"
        )
        for idx, ln in enumerate(lines, start=1):
            m = pat.match(ln)
            if m:
                symbols.append({
                    "name": m.group("name"),
                    "kind": m.group("kind"),
                    "container": "",
                    "start_line": idx,
                    "end_line": idx,
                    "signature": ln.strip()[:160],
                })
    return {
        "ok": True,
        "lang": ext.lstrip(".") or "text",
        "path": str(path).replace("\\", "/"),
        "lines": len(lines),
        "symbols": symbols,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _call_outline_file(path: Path) -> dict[str, Any]:
    try:
        from .csharp_xray import outline_file
        return outline_file(path)
    except ImportError:
        return _fallback_outline_file(path)


def _fallback_surgical_bundle(repo: Path, symbol: str, max_bytes: int = 7600) -> dict[str, Any]:
    t0 = time.perf_counter()
    sym_re = re.compile(rf"\b{re.escape(symbol)}\b")
    defs: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    tests: list[dict[str, Any]] = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fn in files:
            fp = Path(root) / fn
            if fp.suffix.lower() not in _TEXT_EXTS:
                continue
            try:
                raw_b = fp.read_bytes()
            except OSError:
                continue
            if symbol.encode("utf-8") not in raw_b:
                continue
            rel = fp.relative_to(repo).as_posix()
            text = raw_b.decode("utf-8", errors="replace")
            lines = text.splitlines()
            is_test = ("test" in fn.lower()) or ("/tests/" in f"/{rel.lower()}")
            for idx, ln in enumerate(lines, start=1):
                if sym_re.search(ln):
                    snippet = "\n".join(lines[max(0, idx - 1): min(len(lines), idx + 15)])
                    if re.search(rf"\b(class|struct|record|interface|def|function|void|async|public|private|internal|protected)\b.*\b{re.escape(symbol)}\b", ln):
                        defs.append({"file": rel, "line": idx, "snippet": snippet[:1200]})
                    elif is_test:
                        tests.append({"file": rel, "line": idx, "line_text": ln.strip()[:200]})
                    else:
                        refs.append({"file": rel, "line": idx, "line_text": ln.strip()[:200]})
                    if len(defs) >= 5 and len(refs) >= 12:
                        break
    packet = {
        "ok": True,
        "symbol": symbol,
        "repo": str(repo).replace("\\", "/"),
        "definitions": defs[:5],
        "references": refs[:12],
        "tests": tests[:8],
        "fallback": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
    raw_json = json.dumps(packet, ensure_ascii=False)
    if len(raw_json.encode("utf-8")) > max_bytes:
        packet["references"] = packet["references"][:4]
        packet["tests"] = packet["tests"][:3]
    return packet


def _call_surgical_bundle(
    repo: Path, symbol: str, *, hops: int = 2, max_bytes: int = 7600, snapshot=None,
) -> dict[str, Any]:
    try:
        from .csharp_xray import surgical_bundle
        return surgical_bundle(repo, symbol, hops=hops, max_bytes=max_bytes, _snapshot=snapshot)
    except ImportError:
        return _fallback_surgical_bundle(repo, symbol, max_bytes=max_bytes)


def _csharp_paths_from_bundle(bundle: dict[str, Any]) -> list[str]:
    paths = []
    for key in ("definitions", "callers", "callees", "tests", "files"):
        entries = bundle.get(key)
        if isinstance(entries, str):
            entries = (entries,)
        if not isinstance(entries, (list, tuple, dict)):
            continue
        for entry in entries:
            path = entry
            if isinstance(entry, dict):
                path = entry.get("file") or entry.get("path") or entry.get("rel_path")
            if isinstance(path, str) and path.lower().endswith((".cs", ".csproj")):
                paths.append(path)
    return paths


def _call_impacted_dotnet_tests(repo: Path, changed_files: list[str]) -> dict[str, Any]:
    try:
        from .csharp_xray import impacted_dotnet_tests
        return impacted_dotnet_tests(repo, changed_files)
    except ImportError:
        test_projs: list[str] = []
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for fn in files:
                if fn.endswith(".csproj") and "test" in fn.lower():
                    test_projs.append(str((Path(root) / fn).relative_to(repo).as_posix()))
        filters = [Path(f).stem for f in changed_files if Path(f).suffix.lower() == ".cs"]
        filter_expr = "|".join(f"FullyQualifiedName~{stem}" for stem in filters[:8])
        cmds: list[list[str]] = []
        for tp in test_projs[:4]:
            cmd = ["dotnet", "test", tp, "--no-restore", "--nologo"]
            if filter_expr:
                cmd.extend(["--filter", filter_expr])
            cmds.append(cmd)
        return {"ok": True, "test_projects": test_projs, "commands": cmds, "filter": filter_expr}


class _FallbackAkashicCortex:
    """In-memory fallback used ONLY if sibling `akashic_cortex.py` is absent during parallel build."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._capsules: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._failures: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._antibodies: list[dict[str, Any]] = []
        self._hits = 0

    def put_symbol_capsule(
        self,
        repo: str,
        rel_path: str,
        file_sha256: str,
        symbol: str,
        summary: str,
        invariants: list[str],
        line_range: str = "",
        author: str = "",
        runtime_shape: str = "",
    ) -> dict[str, Any]:
        key = (str(repo).replace("\\", "/"), str(rel_path).replace("\\", "/"), str(symbol))
        inv_list = [str(x)[:120] for x in (invariants or [])][:7]
        clean_shape = " ".join(str(runtime_shape or "").split())[:220]
        if clean_shape:
            inv_list.insert(0, f"runtime_shape:{clean_shape}")
        cap = {
            "repo": key[0],
            "rel_path": key[1],
            "file_sha256": str(file_sha256),
            "symbol": key[2],
            "summary": str(summary)[:360],
            "invariants": inv_list[:8],
            "line_range": str(line_range or ""),
            "author": str(author or ""),
            "stale": 0,
            "updated_at": round(time.time(), 3),
        }
        with self._lock:
            self._capsules[key] = cap
        return {"ok": True, "capsule": cap}

    def recall_for_files(self, repo: str, file_hashes: dict[str, str], limit: int = 8) -> list[dict[str, Any]]:
        nrepo = str(repo).replace("\\", "/")
        norm_hashes = {str(k).replace("\\", "/"): str(v) for k, v in (file_hashes or {}).items()}
        out: list[dict[str, Any]] = []
        with self._lock:
            for (crepo, rel, _sym), cap in self._capsules.items():
                if crepo != nrepo or rel not in norm_hashes:
                    continue
                if cap["file_sha256"] == norm_hashes[rel]:
                    out.append(dict(cap))
                else:
                    cap["stale"] = 1
        return out[: max(1, int(limit))]

    def record_tool_outcome(
        self,
        conversation_id: str,
        repo: str,
        tool_name: str,
        args: dict[str, Any],
        ok: bool,
        error: str = "",
        diff_hint: str = "",
    ) -> dict[str, Any] | None:
        key = (str(conversation_id), str(repo).replace("\\", "/"))
        with self._lock:
            if not ok and error:
                self._failures.setdefault(key, []).append({
                    "tool": tool_name,
                    "error": str(error)[:240],
                    "args": dict(args or {}),
                    "ts": time.time(),
                })
                self._failures[key] = self._failures[key][-5:]
                return None
            prev = self._failures.get(key) or []
            if ok and prev:
                last_err = prev.pop()
                pat = str((last_err.get("args") or {}).get("path") or (last_err.get("args") or {}).get("file_path") or tool_name)
                ab = {
                    "antibody_id": f"ab_{hashlib.blake2s((last_err['error'] + pat).encode('utf-8'), digest_size=5).hexdigest()}",
                    "error_sig": last_err["error"][:160],
                    "fix_hint": (diff_hint or f"Resolved {tool_name} after prior error")[:200],
                    "file_pattern": str(pat).replace("\\", "/"),
                    "confidence": 0.75,
                    "hit_count": 0,
                    "ttl": 86400,
                }
                self._antibodies.append(ab)
                self._antibodies = self._antibodies[-64:]
                return ab
        return None

    def match_antibodies(self, text_or_path: str, limit: int = 5) -> list[dict[str, Any]]:
        needle = str(text_or_path or "").replace("\\", "/").lower()
        if not needle:
            return []
        hits: list[dict[str, Any]] = []
        with self._lock:
            for ab in reversed(self._antibodies):
                fp = str(ab.get("file_pattern") or "").lower()
                es = str(ab.get("error_sig") or "").lower()
                if (fp and (fp in needle or needle in fp or fnmatch.fnmatch(needle, fp))) or (es and es[:24] in needle):
                    ab["hit_count"] = int(ab.get("hit_count", 0)) + 1
                    self._hits += 1
                    hits.append(dict(ab))
                    if len(hits) >= max(1, int(limit)):
                        break
        return hits

    def status(self) -> dict[str, Any]:
        with self._lock:
            stale = sum(1 for c in self._capsules.values() if c.get("stale"))
            return {
                "ok": True,
                "backend": "fallback_memory",
                "capsules": len(self._capsules),
                "stale_capsules": stale,
                "active_antibodies": len(self._antibodies),
                "total_antibody_hits": self._hits,
            }


def resolve_akashic_cortex(db_path: Path | None = None) -> Any:
    try:
        from .akashic_cortex import AkashicCortex, get_akashic_cortex
        if db_path is not None:
            return AkashicCortex(db_path=db_path, defer_open=True)
        return get_akashic_cortex()
    except ImportError:
        return _FallbackAkashicCortex()


# ---------------------------------------------------------------------------
# Shared Session & Hive Lease Registry (Soft Leases, Hard Locks & Mutations)
# ---------------------------------------------------------------------------

class OmegaSessionRegistry:
    """Maps Antigravity `conversationId -> workspace` and tracks per-session touched files."""

    MAX_SESSIONS = 512

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._last_workspace: str = ""

    def register(self, conversation_id: str, workspace: str | Path) -> dict[str, Any]:
        cid = str(conversation_id or "").strip() or "default"
        ws = str(Path(workspace).expanduser()).replace("\\", "/")
        now = time.time()
        with self._lock:
            cur = self._sessions.get(cid) or {}
            entry = {
                "conversation_id": cid,
                "workspace": ws,
                "registered_at": cur.get("registered_at", round(now, 3)),
                "updated_at": round(now, 3),
                "touched_files": list(cur.get("touched_files") or []),
                "last_mutation_seq": int(cur.get("last_mutation_seq", 0)),
                "seen_capsules": set(cur.get("seen_capsules") or set()),
                "pending_advisories": list(cur.get("pending_advisories") or []),
                "invocations": int(cur.get("invocations", 0)),
            }
            self._sessions[cid] = entry
            self._sessions.move_to_end(cid)
            if ws:
                self._last_workspace = ws
            while len(self._sessions) > self.MAX_SESSIONS:
                self._sessions.popitem(last=False)
            return {k: v for k, v in entry.items() if k != "seen_capsules"}

    def get_workspace(self, conversation_id: str | None = None) -> str | None:
        with self._lock:
            if conversation_id:
                ent = self._sessions.get(str(conversation_id))
                if ent and ent.get("workspace"):
                    return str(ent["workspace"])
            return self._last_workspace or None

    def resolve_unambiguous_session_for_repo(
        self,
        repo: str | Path,
        *,
        ttl_s: float = 1800.0,
    ) -> str | None:
        """Return active session ID for `repo` ONLY if binding is strictly unambiguous (count == 1).

        Never used for authorization; returns None when 0 or >= 2 sessions share the repo.
        """
        try:
            target = str(Path(repo).expanduser().resolve()).replace("\\", "/").rstrip("/")
        except OSError:
            target = str(repo or "").strip().replace("\\", "/").rstrip("/")
        if not target:
            return None
        if os.name == "nt":
            target = target.lower()
        now = time.time()
        matches: list[str] = []
        with self._lock:
            for cid, ent in self._sessions.items():
                if cid in ("", "default", "mcp", "mcp-client"):
                    continue
                if (now - float(ent.get("updated_at") or 0.0)) > ttl_s:
                    continue
                raw_ws = str(ent.get("workspace") or "").strip()
                if not raw_ws:
                    continue
                try:
                    ws_norm = str(Path(raw_ws).expanduser().resolve()).replace("\\", "/").rstrip("/")
                except OSError:
                    ws_norm = raw_ws.replace("\\", "/").rstrip("/")
                if os.name == "nt":
                    ws_norm = ws_norm.lower()
                if ws_norm == target:
                    matches.append(cid)
        return matches[0] if len(matches) == 1 else None

    def record_touched_file(self, conversation_id: str, rel_path: str) -> None:
        cid = str(conversation_id or "default")
        rel = str(rel_path or "").replace("\\", "/").lstrip("./")
        if not rel:
            return
        with self._lock:
            ent = self._sessions.setdefault(cid, {
                "conversation_id": cid,
                "workspace": self._last_workspace,
                "registered_at": round(time.time(), 3),
                "updated_at": round(time.time(), 3),
                "touched_files": [],
                "last_mutation_seq": 0,
                "seen_capsules": set(),
                "pending_advisories": [],
                "invocations": 0,
            })
            files = ent["touched_files"]
            if rel in files:
                files.remove(rel)
            files.append(rel)
            if len(files) > 32:
                del files[:-32]
            ent["updated_at"] = round(time.time(), 3)

    def get_touched_files(self, conversation_id: str) -> list[str]:
        with self._lock:
            ent = self._sessions.get(str(conversation_id or "default"))
            return list(ent.get("touched_files") or []) if ent else []

    def push_advisory(self, conversation_id: str, kind: str, message: str) -> None:
        cid = str(conversation_id or "default")
        with self._lock:
            ent = self._sessions.setdefault(cid, {
                "conversation_id": cid,
                "workspace": self._last_workspace,
                "registered_at": round(time.time(), 3),
                "updated_at": round(time.time(), 3),
                "touched_files": [],
                "last_mutation_seq": 0,
                "seen_capsules": set(),
                "pending_advisories": [],
                "invocations": 0,
            })
            adv = ent["pending_advisories"]
            item = {"kind": kind, "message": message[:320]}
            if item not in adv:
                adv.append(item)
            if len(adv) > 16:
                del adv[:-16]

    def drain_advisories(self, conversation_id: str) -> list[dict[str, str]]:
        cid = str(conversation_id or "default")
        with self._lock:
            ent = self._sessions.get(cid)
            if not ent:
                return []
            items = list(ent.get("pending_advisories") or [])
            ent["pending_advisories"] = []
            return items

    def get_and_advance_mutation_seq(self, conversation_id: str, new_seq: int) -> int:
        cid = str(conversation_id or "default")
        with self._lock:
            ent = self._sessions.setdefault(cid, {
                "conversation_id": cid,
                "workspace": self._last_workspace,
                "registered_at": round(time.time(), 3),
                "updated_at": round(time.time(), 3),
                "touched_files": [],
                "last_mutation_seq": 0,
                "seen_capsules": set(),
                "pending_advisories": [],
                "invocations": 0,
            })
            prev = int(ent.get("last_mutation_seq", 0))
            if new_seq > prev:
                ent["last_mutation_seq"] = new_seq
            return prev

    def filter_unseen_capsules(self, conversation_id: str, capsules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cid = str(conversation_id or "default")
        out: list[dict[str, Any]] = []
        with self._lock:
            ent = self._sessions.setdefault(cid, {
                "conversation_id": cid,
                "workspace": self._last_workspace,
                "registered_at": round(time.time(), 3),
                "updated_at": round(time.time(), 3),
                "touched_files": [],
                "last_mutation_seq": 0,
                "seen_capsules": set(),
                "pending_advisories": [],
                "invocations": 0,
            })
            seen: set[str] = ent["seen_capsules"]
            for c in capsules:
                sig = f"{c.get('rel_path', '')}|{c.get('symbol', '')}|{c.get('file_sha256', '')}"
                if sig not in seen:
                    seen.add(sig)
                    out.append(c)
        return out

    def bump_invocation(self, conversation_id: str, info: dict[str, Any] | None = None) -> int:
        cid = str(conversation_id or "default")
        with self._lock:
            ent = self._sessions.setdefault(cid, {
                "conversation_id": cid,
                "workspace": self._last_workspace,
                "registered_at": round(time.time(), 3),
                "updated_at": round(time.time(), 3),
                "touched_files": [],
                "last_mutation_seq": 0,
                "seen_capsules": set(),
                "pending_advisories": [],
                "invocations": 0,
            })
            ent["invocations"] = int(ent.get("invocations", 0)) + 1
            ent["updated_at"] = round(time.time(), 3)
            if info:
                ent["last_invocation_info"] = dict(info)
            return int(ent["invocations"])

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_sessions": len(self._sessions),
                "last_workspace": self._last_workspace,
            }


class OmegaHiveStore:
    """In-RAM Hive soft-lease, hard-lock, and Swarm mutation ledger."""

    MAX_LEASES = 128
    MAX_MUTATIONS = 128

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._leases: dict[str, dict[str, Any]] = {}
        self._mutations: collections.deque[dict[str, Any]] = collections.deque(maxlen=self.MAX_MUTATIONS)
        self._mut_seq = 0

    @staticmethod
    def _nrepo(repo: str | Path) -> str:
        try:
            return str(Path(repo).resolve()).replace("\\", "/")
        except OSError:
            return str(repo).replace("\\", "/")

    @staticmethod
    def _nrel(path: str) -> str:
        return str(path or "").strip().replace("\\", "/").lstrip("./")

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._leases.items() if float(v.get("expires_at", 0.0)) <= now]
        for k in expired:
            self._leases.pop(k, None)

    def acquire_lease(
        self,
        *,
        agent_id: str,
        repo: str | Path,
        files: list[str] | None = None,
        intent: str = "",
        ttl_s: float = 120.0,
        hard_lock: bool = False,
    ) -> dict[str, Any]:
        aid = str(agent_id or "agent").strip()[:64]
        nrepo = self._nrepo(repo)
        nfiles = sorted({self._nrel(f) for f in (files or []) if self._nrel(f)})[:64]
        now = time.time()
        ttl = max(5.0, min(900.0, float(ttl_s or 120.0)))
        key = f"{aid}::{nrepo}"

        with self._lock:
            self._prune_locked(now)
            conflicts = self._find_conflicts_locked(aid, nrepo, nfiles, now)
            hard_conflicts = [c for c in conflicts if c.get("hard_lock")]
            if hard_conflicts:
                return {
                    "ok": False,
                    "blocked_by_hard_lock": True,
                    "conflicts": conflicts,
                    "hard_conflicts": hard_conflicts,
                }
            # Merge with existing leased files for the same agent/repo so sequential edits stay leased
            existing = self._leases.get(key)
            merged_files = sorted(set((existing or {}).get("files") or []) | set(nfiles))[:64]
            lease = {
                "lease_id": key,
                "agent_id": aid,
                "repo": nrepo,
                "files": merged_files,
                "intent": str(intent or (existing or {}).get("intent") or "")[:180],
                "hard_lock": bool(hard_lock),
                "updated_at": round(now, 3),
                "expires_at": round(now + ttl, 3),
            }
            if len(self._leases) >= self.MAX_LEASES and key not in self._leases:
                oldest = min(self._leases.items(), key=lambda kv: kv[1].get("updated_at", 0.0))[0]
                self._leases.pop(oldest, None)
            self._leases[key] = lease

        return {
            "ok": True,
            "blocked_by_hard_lock": False,
            "lease": lease,
            "conflicts": conflicts,
            "hard_conflicts": [],
        }

    def release_lease(self, *, agent_id: str, repo: str | Path | None = None) -> dict[str, Any]:
        aid = str(agent_id or "").strip()
        nrepo = self._nrepo(repo) if repo else None
        removed = 0
        with self._lock:
            keys = [
                k for k, v in self._leases.items()
                if v.get("agent_id") == aid and (nrepo is None or v.get("repo") == nrepo)
            ]
            for k in keys:
                self._leases.pop(k, None)
                removed += 1
        return {"ok": True, "removed": removed}

    def check_conflicts(self, *, agent_id: str, repo: str | Path, files: list[str]) -> list[dict[str, Any]]:
        nrepo = self._nrepo(repo)
        nfiles = sorted({self._nrel(f) for f in (files or []) if self._nrel(f)})
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            return self._find_conflicts_locked(str(agent_id or ""), nrepo, nfiles, now)

    def _find_conflicts_locked(
        self,
        agent_id: str,
        nrepo: str,
        nfiles: list[str],
        now: float,
    ) -> list[dict[str, Any]]:
        fset = set(nfiles)
        out: list[dict[str, Any]] = []
        for lease in self._leases.values():
            if lease.get("agent_id") == agent_id or lease.get("repo") != nrepo:
                continue
            other = set(lease.get("files") or [])
            overlap = sorted(fset & other) if (fset and other) else []
            if overlap or (not other and fset):
                out.append({
                    "type": "hard_lock" if lease.get("hard_lock") else "soft_lease",
                    "hard_lock": bool(lease.get("hard_lock")),
                    "agent_id": lease.get("agent_id"),
                    "intent": lease.get("intent", ""),
                    "overlap": overlap,
                    "age_s": round(max(0.0, now - float(lease.get("updated_at", now))), 1),
                })
        return out

    def record_mutation(
        self,
        *,
        agent_id: str,
        repo: str | Path,
        files: list[str],
        kind: str = "edit",
        detail: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            self._mut_seq += 1
            entry = {
                "seq": self._mut_seq,
                "agent_id": str(agent_id or "agent")[:64],
                "repo": self._nrepo(repo),
                "files": sorted({self._nrel(f) for f in files if self._nrel(f)})[:32],
                "kind": str(kind or "edit")[:24],
                "detail": str(detail or "")[:160],
                "ts": round(time.time(), 3),
            }
            self._mutations.append(entry)
            return entry

    def sibling_mutations_since(
        self,
        *,
        agent_id: str,
        repo: str | Path,
        since_seq: int,
    ) -> tuple[list[dict[str, Any]], int]:
        nrepo = self._nrepo(repo)
        with self._lock:
            head_seq = self._mut_seq
            out = [
                dict(m) for m in self._mutations
                if int(m["seq"]) > int(since_seq)
                and m["repo"] == nrepo
                and m["agent_id"] != str(agent_id or "")
            ]
        return out[-10:], head_seq

    def list_leases(self, repo: str | Path | None = None) -> list[dict[str, Any]]:
        now = time.time()
        nrepo = self._nrepo(repo) if repo else None
        with self._lock:
            self._prune_locked(now)
            return [
                dict(v, ttl_left_s=round(max(0.0, float(v["expires_at"]) - now), 1))
                for v in self._leases.values()
                if nrepo is None or v.get("repo") == nrepo
            ]

    def status(self, repo: str | Path | None = None) -> dict[str, Any]:
        leases = self.list_leases(repo=repo)
        nrepo = self._nrepo(repo) if repo else None
        with self._lock:
            muts = [
                dict(m) for m in reversed(self._mutations)
                if nrepo is None or m.get("repo") == nrepo
            ][:12]
        return {
            "ok": True,
            "active_leases": leases,
            "lease_count": len(leases),
            "recent_mutations": muts,
        }


# ---------------------------------------------------------------------------
# Fast Repo Utilities (Confinement, Git Info, File Tree, Search)
# ---------------------------------------------------------------------------

def _confine_path(repo_root: Path, raw_path: str) -> tuple[Path, str]:
    """Resolve `raw_path` strictly inside `repo_root`; reject traversal escapes."""
    root_res = repo_root.resolve()
    p = Path(str(raw_path or "."))
    cand = p.resolve() if p.is_absolute() else (root_res / p).resolve()
    if cand != root_res and root_res not in cand.parents:
        raise ValueError(f"Path '{raw_path}' escapes repository root '{root_res}'")
    rel = "." if cand == root_res else cand.relative_to(root_res).as_posix()
    return cand, rel


def _fast_git_summary(repo_root: Path, iron_cage: IronCage, *, include_status: bool = True) -> dict[str, Any]:
    git_entry = repo_root / ".git"
    if not git_entry.exists():
        return {"is_git": False, "branch": "", "head_sha": "", "dirty": False, "dirty_count": 0, "modified": []}

    git_dir = git_entry
    if git_entry.is_file():
        try:
            raw = git_entry.read_text(encoding="utf-8", errors="ignore").strip()
            if raw.lower().startswith("gitdir:"):
                gd = Path(raw.split(":", 1)[1].strip())
                git_dir = gd if gd.is_absolute() else (repo_root / gd)
        except OSError:
            pass

    branch = ""
    head_sha = ""
    try:
        head_txt = (git_dir / "HEAD").read_text(encoding="utf-8", errors="ignore").strip()
        if head_txt.startswith("ref:"):
            ref = head_txt.split(":", 1)[1].strip()
            branch = ref.replace("refs/heads/", "")
            ref_file = git_dir / ref
            if ref_file.is_file():
                head_sha = ref_file.read_text(encoding="utf-8", errors="ignore").strip()[:12]
        else:
            branch = "DETACHED"
            head_sha = head_txt[:12]
    except OSError:
        pass

    modified: list[str] = []
    if include_status and shutil.which("git"):
        res = iron_cage.spawn_caged(
            ["git", "--no-optional-locks", "status", "--porcelain=v1", "-uall"],
            cwd=repo_root,
            timeout_s=4.0,
            use_singleflight=False,
            retain_result=False,
            bypass_cache=True,
        )
        if not res.get("ok"):
            return dict(is_git=True, branch=branch, head_sha=head_sha, status_checked=False,
                        dirty=None, dirty_count=None, modified=[], error="git_status_failed")
        for ln in (res.get("stdout") or "").splitlines():
            if len(ln) >= 4:
                modified.append(ln[3:].strip().replace("\\", "/"))
    return {
        "is_git": True,
        "branch": branch,
        "head_sha": head_sha,
        "dirty": len(modified) > 0,
        "dirty_count": len(modified),
        "modified": modified[:24],
    }


_BOOTSTRAP_GIT_CACHE_LOCK = threading.Lock()
_BOOTSTRAP_GIT_CACHE: dict[tuple[str, str, int], tuple[float, dict[str, Any]]] = {}
_BOOTSTRAP_GIT_INFLIGHT: set[tuple[str, str, int]] = set()


def _cached_git_summary(repo_root: Path, iron_cage: IronCage, *, ttl_s: float = 3.0) -> dict[str, Any]:
    """Return fresh status when available and refresh misses off the bootstrap path."""
    base = _fast_git_summary(repo_root, iron_cage, include_status=False)
    if not base.get("is_git"):
        return dict(base, status_checked=True)

    git_dir = repo_root / ".git"
    try:
        if git_dir.is_file():
            raw = git_dir.read_text(encoding="utf-8", errors="ignore").strip()
            if raw.lower().startswith("gitdir:"):
                gd = Path(raw.split(":", 1)[1].strip())
                git_dir = gd if gd.is_absolute() else (repo_root / gd)
        if not (git_dir / "HEAD").is_file():
            return dict(base, status_checked=False, dirty=None, dirty_count=None, modified=[])
        index_mtime_ns = (git_dir / "index").stat().st_mtime_ns
    except OSError:
        if not (git_dir / "HEAD").is_file():
            return dict(base, status_checked=False, dirty=None, dirty_count=None, modified=[])
        index_mtime_ns = 0
    key = (str(repo_root.resolve()), f"{base.get('branch')}:{base.get('head_sha')}", index_mtime_ns)

    with _BOOTSTRAP_GIT_CACHE_LOCK:
        entry = _BOOTSTRAP_GIT_CACHE.get(key)
        if entry is not None:
            ts, cached = entry
            if time.monotonic() - ts <= ttl_s:
                return dict(cached, status_checked=True, modified=list(cached.get("modified") or []))
            del _BOOTSTRAP_GIT_CACHE[key]
        start_refresh = key not in _BOOTSTRAP_GIT_INFLIGHT
        if start_refresh:
            _BOOTSTRAP_GIT_INFLIGHT.add(key)

    def refresh() -> None:
        try:
            # The synchronous helper skips status when Git is unavailable.
            if not shutil.which("git"):
                return
            status = _fast_git_summary(repo_root, iron_cage, include_status=True)
            if status.get("status_checked") is False or not status.get("is_git"):
                return
            with _BOOTSTRAP_GIT_CACHE_LOCK:
                _BOOTSTRAP_GIT_CACHE[key] = (time.monotonic(), dict(status, status_checked=True))
                if len(_BOOTSTRAP_GIT_CACHE) > 64:
                    del _BOOTSTRAP_GIT_CACHE[next(iter(_BOOTSTRAP_GIT_CACHE))]
        except Exception:
            # Leave status unknown so the next bootstrap can retry.
            return
        finally:
            with _BOOTSTRAP_GIT_CACHE_LOCK:
                _BOOTSTRAP_GIT_INFLIGHT.discard(key)

    if start_refresh:
        try:
            threading.Thread(target=refresh, name="chimera-bootstrap-git", daemon=True).start()
        except RuntimeError:
            with _BOOTSTRAP_GIT_CACHE_LOCK:
                _BOOTSTRAP_GIT_INFLIGHT.discard(key)
    return dict(base, status_checked=False, dirty=None, dirty_count=None, modified=[])


def _repo_tree_preview(repo_root: Path, max_entries: int = 40) -> list[str]:
    """Show the root before spending the remaining budget on children."""
    cap = max(5, min(200, int(max_entries or 40)))

    def scan(folder):
        try:
            with os.scandir(folder) as stream:
                items = [(not ent.is_dir(follow_symlinks=False), ent.name) for ent in stream
                         if ent.name not in _SKIP_DIRS and not ent.name.startswith(".chimera-pyc-")]
        except OSError:
            return []
        items.sort(key=lambda pair: (pair[0], pair[1].casefold()))
        return [name if leaf else name + "/" for leaf, name in items]

    roots = scan(repo_root)
    entries = roots[:cap]
    for name in roots:
        if len(entries) >= cap:
            break
        if name.endswith("/"):
            entries.extend(name + child for child in scan(repo_root / name)[:min(6, cap - len(entries))])
    return entries


def _sha256_file(path: Path) -> str:
    try:
        from .native_xray import sha256_file_fast
        return sha256_file_fast(path)
    except Exception:
        try:
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            return ""


def _matches_write(path: Path, expected: str | None) -> bool:
    """A missing digest means we removed the file. Refuse redirected paths."""
    if path.is_symlink() or path.resolve() != path:
        return False
    if expected is None:
        return not path.exists()
    return path.is_file() and _sha256_file(path) == expected


def _verified_writes(result, snapshots, digests):
    """A passing command cannot attest to files changed during verification."""
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        return {"ok": False, "exit_code": -1, "error": "invalid verification result"}
    if result["ok"]:
        changed = []
        for target, (rel, _) in snapshots.items():
            try:
                if _matches_write(target, digests.get(rel)):
                    continue
            except (OSError, RuntimeError):
                pass
            changed.append(rel)
        if changed:
            return {**result, "ok": False, "error": "source changed during verification",
                    "changed_during_verify": changed}
    return result


def _restore_write(path: Path, original: bytes | None, expected: str | None) -> bool:
    try:
        if not _matches_write(path, expected):
            return False
        if original is not None:
            _atomic_write_bytes(path, original)
        elif expected is not None:
            path.unlink()
            try:
                from .native_xray import bloom_invalidate
                bloom_invalidate(path)
            except Exception:
                pass
        return True
    except (OSError, RuntimeError):
        return False


def _replace_stamp(path: Path):
    try:
        stat = path.lstat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.chimera.{os.getpid()}.{threading.get_ident()}.tmp")
    original = _replace_stamp(path)
    try:
        tmp.write_bytes(data)
        # A Windows reader can briefly hold either name without share-delete.
        # Never retry permanent errors or overwrite an intervening edit.
        for attempt in range(6):
            try:
                if _replace_stamp(path) != original:
                    raise OSError("Target changed before replacement")
                os.replace(tmp, path)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (32, 33) or attempt == 5:
                    raise
                time.sleep(0.005 * (2 ** attempt))
                if _replace_stamp(path) != original:
                    raise OSError("Target changed while waiting to replace file") from exc
        try:
            from .native_xray import bloom_invalidate
            bloom_invalidate(path)
        except Exception:
            pass
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Streamable HTTP MCP Server
# ---------------------------------------------------------------------------

_SAFE_PY_TRANSFORM_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "chr": chr,
    "dict": dict,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "frozenset": frozenset,
    "int": int,
    "isinstance": isinstance,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "ord": ord,
    "range": range,
    "reversed": reversed,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "ValueError": ValueError,
    "KeyError": KeyError,
    "IndexError": IndexError,
}

_FORBIDDEN_TRANSFORM_NAMES = frozenset({
    "__import__",
    "eval",
    "exec",
    "compile",
    "open",
    "getattr",
    "setattr",
    "delattr",
    "vars",
    "locals",
    "globals",
    "breakpoint",
    "input",
    "type",
    "object",
    "super",
})


def _validate_py_transform_ast(code: str) -> str | None:
    if len(code) > 24_000:
        return "py_transform exceeds 24 KB limit"
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"py_transform syntax error at line {exc.lineno}: {exc.msg}"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Delete, ast.Await, ast.AsyncFunctionDef)):
            return f"py_transform forbids {type(node).__name__}"
        if isinstance(node, ast.Attribute) and str(node.attr).startswith("_"):
            return f"py_transform forbids private/dunder attribute `{node.attr}`"
        if isinstance(node, ast.Name) and (str(node.id).startswith("__") or str(node.id) in _FORBIDDEN_TRANSFORM_NAMES):
            return f"py_transform forbids identifier `{node.id}`"
    return None


def _apply_program_patch(ed: dict[str, Any], cur_txt: str, rel: str, *, file_exists: bool) -> tuple[str | None, str | None, int]:
    """Execute deterministic zero-LLM Program-as-Patch (`regex_sub`, `line_ops`, or sandboxed `py_transform`).
    Returns `(new_text, error_msg, spec_chars)`.
    """
    if "regex_sub" in ed and isinstance(ed["regex_sub"], (dict, list)):
        if not file_exists:
            return None, f"Cannot regex_sub in missing file: {rel}", 0
        raw_rs = ed["regex_sub"]
        specs = [raw_rs] if isinstance(raw_rs, dict) else [s for s in raw_rs if isinstance(s, dict)]
        if not specs:
            return None, f"regex_sub list is empty for {rel}", 0
        nl = "\r\n" if "\r\n" in cur_txt else "\n"
        work_txt = cur_txt.replace("\r\n", "\n")
        for spec in specs:
            pat = str(spec.get("pattern") or "")
            repl = str(spec.get("repl") if spec.get("repl") is not None else "")
            if not pat:
                return None, f"regex_sub missing `pattern` for {rel}", 0
            flags_raw = str(spec.get("flags") or "")
            fl = 0
            if "i" in flags_raw:
                fl |= re.IGNORECASE
            if "m" in flags_raw:
                fl |= re.MULTILINE
            if "s" in flags_raw:
                fl |= re.DOTALL
            count = max(0, int(spec.get("count") or 0))
            pat_norm = pat.replace("\r\n", "\n")
            repl_norm = repl.replace("\r\n", "\n")
            try:
                work_txt, n_subs = re.subn(pat_norm, repl_norm, work_txt, count=count, flags=fl)
            except re.error as exc:
                return None, f"Invalid regex_sub pattern in {rel}: {exc}", 0
            if n_subs == 0 and not bool(spec.get("allow_noop", False)):
                return None, f"regex_sub matched 0 occurrences in {rel}", 0
        updated = work_txt.replace("\r\n", "\n").replace("\n", nl)
        return updated, None, len(json.dumps(raw_rs, ensure_ascii=False))

    if "line_ops" in ed and isinstance(ed["line_ops"], list):
        if not file_exists:
            return None, f"Cannot apply line_ops to missing file: {rel}", 0
        ops_in = [op for op in ed["line_ops"] if isinstance(op, dict)]
        if not ops_in:
            return None, f"line_ops must be non-empty for {rel}", 0
        nl = "\r\n" if "\r\n" in cur_txt else "\n"
        had_trailing_nl = cur_txt.endswith("\n")
        lines = cur_txt.splitlines()
        try:
            ordered = sorted(ops_in, key=lambda o: int(o.get("start_line") or 0), reverse=True)
        except Exception:
            return None, f"Invalid start_line in line_ops for {rel}", 0
        for op_item in ordered:
            kind = str(op_item.get("op") or "replace").strip().lower()
            s_ln = int(op_item.get("start_line") or 0)
            e_ln = int(op_item.get("end_line") or s_ln)
            if s_ln < 1 or s_ln > max(1, len(lines) + 1) or e_ln < s_ln:
                return None, f"line_ops out-of-range ({s_ln}..{e_ln}) for {rel} ({len(lines)} lines)", 0
            text_val = op_item.get("text")
            rep_lines = str(text_val).splitlines() if text_val is not None else []
            idx0 = s_ln - 1
            if kind == "replace":
                if e_ln > len(lines):
                    return None, f"line_ops replace end_line {e_ln} > {len(lines)} in {rel}", 0
                lines[idx0:e_ln] = rep_lines
            elif kind == "delete":
                if e_ln > len(lines):
                    return None, f"line_ops delete end_line {e_ln} > {len(lines)} in {rel}", 0
                del lines[idx0:e_ln]
            elif kind == "insert_before":
                lines[idx0:idx0] = rep_lines
            elif kind == "insert_after":
                ins_at = min(len(lines), e_ln)
                lines[ins_at:ins_at] = rep_lines
            else:
                return None, f"Unsupported line_ops op `{kind}` in {rel}", 0
        updated = nl.join(lines) + (nl if (had_trailing_nl and lines) else "")
        return updated, None, len(json.dumps(ops_in, ensure_ascii=False))

    if "py_transform" in ed and isinstance(ed["py_transform"], str):
        code = ed["py_transform"].strip()
        if not code:
            return None, f"Empty py_transform for {rel}", 0
        err = _validate_py_transform_ast(code)
        if err:
            return None, err, 0
        nl = "\r\n" if "\r\n" in cur_txt else "\n"
        work_txt = cur_txt.replace("\r\n", "\n")
        env: dict[str, Any] = {
            "__builtins__": _SAFE_PY_TRANSFORM_BUILTINS,
            "src": work_txt,
            "re": re,
            "json": json,
            "ast": ast,
            "math": math,
            "textwrap": textwrap,
        }
        try:
            compiled = compile(code, f"<chimera_py_transform:{rel}>", "exec")
            exec(compiled, env, env)
            if callable(env.get("transform")):
                result = env["transform"](work_txt)
            elif "out" in env:
                result = env["out"]
            else:
                return None, f"py_transform for {rel} must define `transform(src)` or set `out`", 0
        except Exception as exc:
            return None, f"py_transform runtime error in {rel}: {type(exc).__name__}: {exc}", 0
        if not isinstance(result, str):
            return None, f"py_transform for {rel} must return str, got {type(result).__name__}", 0
        if len(result) > 2_000_000:
            return None, f"py_transform output exceeds 2 MB cap for {rel}", 0
        result_out = result.replace("\r\n", "\n").replace("\n", nl)
        return result_out, None, len(code)

    return None, None, 0


_TB_PY_FILE_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+(\d+)')
_TB_GENERIC_COLON_RE = re.compile(
    r"(?:^|[\s(\['\"])([A-Za-z]:[\\/][^\s:'\"()<>]+?\.(?:py|cs|js|mjs|cjs|ts|tsx)|"
    r"[A-Za-z0-9_./\\-]+\.(?:py|cs|js|mjs|cjs|ts|tsx)):(\d+)(?::\d+)?"
)
_TB_CSHARP_RE = re.compile(r"\bin\s+([^\r\n:]+?\.cs):line\s+(\d+)", re.IGNORECASE)
_XRAY_PIPE_REF_RE = re.compile(r"^\$([A-Za-z0-9_-]+)(?:\.(.+))?$")


def _extract_traceback_slices(
    repo: Path,
    log_text: str,
    *,
    context_lines: int = 15,
    max_frames: int = 4,
    max_total_chars: int = 3600,
) -> list[dict[str, Any]]:
    """Parse failing Python/pytest/C#/JS stack frames inside `repo` and slice +-context_lines.

    Eliminates follow-up serial read_file turns after a failed verification run.
    """
    if not log_text:
        return []
    ctx = max(3, min(40, int(context_lines)))
    cap_frames = max(1, min(8, int(max_frames)))
    budget = max(400, min(12000, int(max_total_chars)))
    repo_resolved = repo.resolve()

    raw_frames: list[tuple[str, int]] = []
    for rx in (_TB_PY_FILE_RE, _TB_CSHARP_RE, _TB_GENERIC_COLON_RE):
        for m in rx.finditer(log_text):
            raw_p = str(m.group(1) or "").strip()
            try:
                lno = int(m.group(2))
            except ValueError:
                continue
            if not raw_p or lno <= 0:
                continue
            raw_frames.append((raw_p, lno))

    if not raw_frames:
        return []

    # Resolve & confine strictly within repo; prioritize deepest (later) frames first while deduping clusters
    resolved_frames: list[tuple[Path, str, int]] = []
    seen_clusters: set[tuple[str, int]] = set()
    for raw_p, lno in reversed(raw_frames):
        try:
            cand = Path(raw_p)
            if not cand.is_absolute():
                cand = repo_resolved / cand
            cand_res = cand.resolve()
            rel = cand_res.relative_to(repo_resolved).as_posix()
        except Exception:
            continue
        if not cand_res.is_file():
            continue
        if any(part in _SKIP_DIRS for part in Path(rel).parts):
            continue
        cluster = (rel, lno // 8)
        if cluster in seen_clusters:
            continue
        seen_clusters.add(cluster)
        resolved_frames.append((cand_res, rel, lno))
        if len(resolved_frames) >= cap_frames * 2:
            break

    slices: list[dict[str, Any]] = []
    used_chars = 0
    for abs_p, rel, lno in resolved_frames:
        if len(slices) >= cap_frames or used_chars >= budget:
            break
        start = max(1, lno - ctx)
        end = lno + ctx
        lines_out: list[str] = []
        total_lines = 0
        try:
            with abs_p.open("r", encoding="utf-8", errors="replace", newline=None) as fh:
                for cur_no, raw_line in enumerate(fh, start=1):
                    total_lines = cur_no
                    if start <= cur_no <= end:
                        marker = ">>>" if cur_no == lno else "   "
                        lines_out.append(f"{marker} {cur_no:4d}: {raw_line.rstrip(chr(13) + chr(10))[:180]}")
        except OSError:
            continue
        if not lines_out:
            continue
        snippet = "\n".join(lines_out)
        rem = budget - used_chars
        if len(snippet) > rem:
            if rem < 120:
                break
            snippet = snippet[: rem - 16] + "\n... [truncated]"
        used_chars += len(snippet)
        slices.append({
            "path": rel,
            "line": lno,
            "start_line": start,
            "end_line": min(total_lines, end),
            "snippet": snippet,
        })
    return slices


def _lookup_prior_op(
    ref: Any,
    prior_results: list[dict[str, Any]],
    id_index: dict[str, int],
) -> dict[str, Any] | None:
    if not prior_results:
        return None
    if ref is None or ref == "":
        return prior_results[-1]
    if isinstance(ref, int):
        return prior_results[ref] if 0 <= ref < len(prior_results) else None
    s = str(ref).strip()
    if s.startswith("$"):
        s = s[1:]
    if s in id_index:
        idx = id_index[s]
        return prior_results[idx] if 0 <= idx < len(prior_results) else None
    if s.isdigit():
        idx = int(s)
        return prior_results[idx] if 0 <= idx < len(prior_results) else None
    return None


def _traverse_pipe_expr(obj: Any, expr: str) -> Any:
    cur = obj
    for part in expr.split("."):
        if cur is None:
            return None
        m = re.match(r"^([A-Za-z0-9_]+)\[(\d+)\]$", part)
        if m:
            key, idx = m.group(1), int(m.group(2))
            if isinstance(cur, dict):
                cur = cur.get(key)
            else:
                return None
            if isinstance(cur, list) and 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


def _resolve_xray_pipe_refs(
    spec: dict[str, Any],
    prior_results: list[dict[str, Any]],
    id_index: dict[str, int],
) -> dict[str, Any]:
    """Resolve `$op_id.field[0].sub` references inside a batch op spec."""
    if not prior_results:
        return spec

    def _sub(val: Any) -> Any:
        if isinstance(val, str):
            m = _XRAY_PIPE_REF_RE.match(val.strip())
            if m:
                ref_key, expr = m.group(1), m.group(2)
                base = _lookup_prior_op(ref_key, prior_results, id_index)
                if base is None:
                    return val
                return _traverse_pipe_expr(base, expr) if expr else base
            return val
        if isinstance(val, list):
            return [_sub(v) for v in val]
        if isinstance(val, dict):
            return {k: (_sub(v) if k != "from" else v) for k, v in val.items()}
        return val

    resolved = _sub(spec)
    return resolved if isinstance(resolved, dict) else spec


def _extract_rel_files_from_prior(prior: dict[str, Any] | None) -> list[str]:
    if not isinstance(prior, dict):
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _add(p: Any) -> None:
        s = str(p or "").strip().replace("\\", "/").lstrip("./")
        if s and s != "." and s not in seen:
            seen.add(s)
            out.append(s)

    for h in prior.get("hits") or []:
        if isinstance(h, dict) and h.get("file"):
            _add(h["file"])
    for f in prior.get("files") or []:
        if isinstance(f, str):
            _add(f)
    for t in prior.get("tests") or []:
        if isinstance(t, str):
            _add(t)
        elif isinstance(t, dict) and t.get("path"):
            _add(t["path"])
    for sl in prior.get("slices") or []:
        if isinstance(sl, dict) and sl.get("path"):
            _add(sl["path"])
    for k in ("path", "rel_path"):
        if isinstance(prior.get(k), str):
            _add(prior[k])
    return out


def _find_related_tests_for_files(repo: Path, rel_files: list[str], *, max_files: int = 4) -> list[str]:
    """Zero-spawn lookup of test files corresponding to `rel_files` inside `repo`."""
    cap = max(1, min(12, int(max_files)))
    found: list[str] = []
    seen: set[str] = set()
    tests_dir = repo / "tests"
    all_test_files: list[Path] | None = None

    def _add(p: Path) -> bool:
        try:
            rel = p.resolve().relative_to(repo.resolve()).as_posix()
        except Exception:
            return False
        if rel not in seen and p.is_file():
            seen.add(rel)
            found.append(rel)
            return True
        return False

    for rel in rel_files:
        if len(found) >= cap:
            break
        rp = Path(rel)
        stem = rp.stem
        low_stem = stem.lower()
        if not stem:
            continue
        if low_stem.startswith("test_") or low_stem.endswith("_test") or low_stem.endswith("tests"):
            _add(repo / rel)
            continue

        direct_cands = [
            tests_dir / f"test_{stem}.py",
            repo / rp.parent / f"test_{stem}.py",
            tests_dir / f"{stem}_test.py",
            repo / rp.parent / f"{stem}.test.js",
            repo / rp.parent / f"{stem}.test.mjs",
            repo / rp.parent / f"{stem}.test.ts",
            tests_dir / f"{stem}Tests.cs",
        ]
        matched_here = False
        for cand in direct_cands:
            if cand.is_file():
                _add(cand)
                matched_here = True
                if len(found) >= cap:
                    break
        if matched_here or len(found) >= cap:
            continue

        # Fallback: basename token match inside tests/ (strictly bounded, 0 subprocess)
        if tests_dir.is_dir():
            if all_test_files is None:
                all_test_files = sorted(tests_dir.glob("test_*.py"))[:300]
            tokens = [tok for tok in re.split(r"[^a-z0-9]+", low_stem) if len(tok) >= 4]
            for tf in all_test_files:
                tname = tf.stem.lower()
                if low_stem in tname or (tokens and any(tok in tname for tok in tokens[:2])):
                    _add(tf)
                    if len(found) >= cap:
                        break
    return found[:cap]


_ANTI_SPILL_DEFAULT_BYTES = 7_600
_ATOMIC_PATCH_DRAFT_MAX_COUNT = 16
_ATOMIC_PATCH_DRAFT_MAX_BYTES = 2 * 1024 * 1024
_ATOMIC_PATCH_DRAFT_TTL_S = 600.0
_ATOMIC_PATCH_FAILURE_MAX_BYTES = 4_000
READ_DEDUP_MAX_SESSIONS = 32
READ_DEDUP_MAX_FILES = 128
READ_DEDUP_TTL_S = 1800.0
READ_DEDUP_MIN_BYTES = 1500
READ_DEDUP_RETRY_WINDOW_S = 30.0
READ_DEDUP_INLINE_MAX_BYTES = 40_000
READ_DEDUP_INLINE_MAX_LINES = 800
_XRAY_OVERFLOW_LOCK = threading.Lock()
_XRAY_OVERFLOW_STORE: collections.OrderedDict[str, str] = collections.OrderedDict()
_XRAY_OVERFLOW_MAX_ENTRIES = 8
_XRAY_OVERFLOW_MAX_ENTRY_BYTES = 262_144


def is_read_dedup_guard_enabled() -> bool:
    """Kill-switch `CHIMERA_READ_DEDUP_GUARD=0` disables bidirectional session read-dedup."""
    return str(os.environ.get("CHIMERA_READ_DEDUP_GUARD", "1")).strip().lower() not in (
        "0", "false", "no", "off",
    )


def canonical_file_key(path: Path, *, resolved_path: Path | None = None) -> str:
    """Format a canonical cache key; Windows normcase guarantees `e:\\` == `E:\\` parity."""
    try:
        p = resolved_path if resolved_path is not None else path.resolve()
    except OSError:
        p = path
    s = os.path.normpath(str(p))
    if os.name == "nt":
        s = os.path.normcase(s)
    return s.replace("\\", "/")


class SessionReadDedupCache:
    """Bounded in-RAM LRU tracking proved inline complete line ranges per session & file.

    Bounds: <= 32 sessions, <= 128 tracked files total, 1,800 s TTL.
    Keyed by session, canonical path, metadata and a digest of the bytes read.
    """

    def __init__(
        self,
        *,
        max_sessions: int = READ_DEDUP_MAX_SESSIONS,
        max_files: int = READ_DEDUP_MAX_FILES,
        ttl_s: float = READ_DEDUP_TTL_S,
        retry_window_s: float = READ_DEDUP_RETRY_WINDOW_S,
    ) -> None:
        self._lock = threading.Lock()
        self._max_sessions = max(1, int(max_sessions))
        self._max_files = max(1, int(max_files))
        self._ttl_s = max(10.0, float(ttl_s))
        self._retry_window_s = max(1.0, float(retry_window_s))
        self._sessions: collections.OrderedDict[str, collections.OrderedDict[str, dict[str, Any]]] = collections.OrderedDict()
        self._retry_escapes: collections.OrderedDict[tuple[str, str, int, int, int, int], float] = collections.OrderedDict()
        self._stats = {
            "read_dedup_blocks": 0,
            "read_dedup_xray_stubs": 0,
            "read_dedup_est_billed_saved": 0,
        }

    @staticmethod
    def _is_valid_cid(cid: str | None) -> bool:
        s = str(cid or "").strip()
        return bool(s) and s not in ("default", "mcp", "mcp-client")

    def _total_files_locked(self) -> int:
        return sum(len(fmap) for fmap in self._sessions.values())

    def _prune_locked(self, now_m: float | None = None) -> None:
        now = time.monotonic() if now_m is None else now_m
        dead_sids: list[str] = []
        for sid, fmap in self._sessions.items():
            dead_paths = [
                p for p, rec in fmap.items()
                if (now - float(rec.get("updated_mono") or 0.0)) > self._ttl_s
            ]
            for p in dead_paths:
                fmap.pop(p, None)
            if not fmap:
                dead_sids.append(sid)
        for sid in dead_sids:
            self._sessions.pop(sid, None)
        dead_esc = [
            k for k, ts in self._retry_escapes.items()
            if (now - ts) > self._retry_window_s
        ]
        for k in dead_esc:
            self._retry_escapes.pop(k, None)

    @staticmethod
    def _merge_ranges(ranges: list[tuple[int, int]], new_s: int, new_e: int) -> list[tuple[int, int]]:
        items = sorted(ranges + [(new_s, new_e)], key=lambda r: (r[0], r[1]))
        merged: list[tuple[int, int]] = []
        for s, e in items:
            if not merged or s > merged[-1][1] + 1:
                merged.append((s, e))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        return merged[-16:]

    def record_range(
        self,
        cid: str,
        canon_path: str,
        mtime_ns: int,
        size: int,
        start_line: int,
        end_line: int,
        *,
        content_sha256: str | None = None,
    ) -> bool:
        if not is_read_dedup_guard_enabled() or not self._is_valid_cid(cid) or not canon_path:
            return False
        digest = content_sha256 if content_sha256 is not None else _sha256_file(Path(canon_path))
        if not digest:
            return False
        s_ln = int(start_line)
        e_ln = int(end_line)
        if s_ln < 1 or e_ln < s_ln:
            return False
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            fmap = self._sessions.get(cid)
            if fmap is None:
                while len(self._sessions) >= self._max_sessions:
                    self._sessions.popitem(last=False)
                fmap = collections.OrderedDict()
                self._sessions[cid] = fmap
            else:
                self._sessions.move_to_end(cid)

            rec = fmap.get(canon_path)
            if (rec is not None and rec.get("mtime_ns") == mtime_ns and rec.get("size") == size
                    and rec.get("sha256") == digest):
                rec["ranges"] = self._merge_ranges(list(rec.get("ranges") or []), s_ln, e_ln)
                rec["updated_mono"] = now
                fmap.move_to_end(canon_path)
            else:
                fmap[canon_path] = {
                    "mtime_ns": int(mtime_ns),
                    "size": int(size),
                    "ranges": [(s_ln, e_ln)],
                    "sha256": digest,
                    "updated_mono": now,
                }
                fmap.move_to_end(canon_path)

            while self._total_files_locked() > self._max_files:
                # Evict oldest file from least-recently-used session first
                evicted = False
                for old_sid in list(self._sessions.keys()):
                    old_fmap = self._sessions[old_sid]
                    if old_fmap:
                        old_fmap.popitem(last=False)
                        if not old_fmap:
                            self._sessions.pop(old_sid, None)
                        evicted = True
                        break
                if not evicted:
                    break
        return True

    def find_subsuming_range(
        self,
        cid: str,
        canon_path: str,
        mtime_ns: int,
        size: int,
        req_start: int,
        req_end: int,
        *,
        content_sha256: str | None = None,
    ) -> tuple[int, int] | None:
        if not is_read_dedup_guard_enabled() or not self._is_valid_cid(cid) or not canon_path:
            return None
        digest = content_sha256 if content_sha256 is not None else _sha256_file(Path(canon_path))
        if not digest:
            return None
        s_ln = int(req_start)
        e_ln = int(req_end)
        if s_ln < 1 or e_ln < s_ln:
            return None
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            fmap = self._sessions.get(cid)
            if not fmap:
                return None
            rec = fmap.get(canon_path)
            if rec is None:
                return None
            if (rec.get("mtime_ns") != int(mtime_ns) or rec.get("size") != int(size)
                    or rec.get("sha256") != digest):
                fmap.pop(canon_path, None)
                if not fmap:
                    self._sessions.pop(cid, None)
                return None
            for cov_s, cov_e in rec.get("ranges") or []:
                if cov_s <= s_ln and e_ln <= cov_e:
                    fmap.move_to_end(canon_path)
                    self._sessions.move_to_end(cid)
                    return (int(cov_s), int(cov_e))
            return None

    def check_and_consume_retry_escape(
        self,
        cid: str,
        canon_path: str,
        req_start: int,
        req_end: int,
        mtime_ns: int,
        size: int,
    ) -> bool:
        key = (str(cid), str(canon_path), int(req_start), int(req_end), int(mtime_ns), int(size))
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            ts = self._retry_escapes.pop(key, None)
            return ts is not None and (now - ts) <= self._retry_window_s

    def arm_retry_escape(
        self,
        cid: str,
        canon_path: str,
        req_start: int,
        req_end: int,
        mtime_ns: int,
        size: int,
    ) -> None:
        key = (str(cid), str(canon_path), int(req_start), int(req_end), int(mtime_ns), int(size))
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            self._retry_escapes[key] = now
            self._retry_escapes.move_to_end(key)
            while len(self._retry_escapes) > 64:
                self._retry_escapes.popitem(last=False)

    def invalidate_path(self, canon_path: str) -> int:
        if not canon_path:
            return 0
        removed = 0
        with self._lock:
            dead_sids: list[str] = []
            for sid, fmap in self._sessions.items():
                if fmap.pop(canon_path, None) is not None:
                    removed += 1
                if not fmap:
                    dead_sids.append(sid)
            for sid in dead_sids:
                self._sessions.pop(sid, None)
            dead_esc = [k for k in self._retry_escapes if k[1] == canon_path]
            for k in dead_esc:
                self._retry_escapes.pop(k, None)
        return removed

    def record_block(self, est_billed_saved: int) -> None:
        with self._lock:
            self._stats["read_dedup_blocks"] += 1
            self._stats["read_dedup_est_billed_saved"] += max(0, int(est_billed_saved))

    def record_xray_stub(self, est_billed_saved: int) -> None:
        with self._lock:
            self._stats["read_dedup_xray_stubs"] += 1
            self._stats["read_dedup_est_billed_saved"] += max(0, int(est_billed_saved))

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._prune_locked()
            return {
                "ok": True,
                "enabled": is_read_dedup_guard_enabled(),
                "active_sessions": len(self._sessions),
                "tracked_files": self._total_files_locked(),
                "max_sessions": self._max_sessions,
                "max_files": self._max_files,
                "ttl_s": self._ttl_s,
                "read_dedup_blocks": int(self._stats["read_dedup_blocks"]),
                "read_dedup_xray_stubs": int(self._stats["read_dedup_xray_stubs"]),
                "read_dedup_est_billed_saved": int(self._stats["read_dedup_est_billed_saved"]),
                "counters_are_estimates": True,
            }


def _enforce_atomic_patch_verify_cap(
    out_patch: dict[str, Any],
    max_bytes: int,
    *,
    overflow_store_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Guarantee serialized MCP output of `chimera_atomic_patch(auto_verify=True)` stays <= `max_bytes`."""
    cap = max(1024, int(max_bytes or _ANTI_SPILL_DEFAULT_BYTES))
    ver_in = out_patch.get("verification") if isinstance(out_patch.get("verification"), dict) else None
    full_stdout = ver_in.pop("_full_raw_stdout", None) if isinstance(ver_in, dict) else None
    full_stderr = ver_in.pop("_full_raw_stderr", None) if isinstance(ver_in, dict) else None
    has_truncated_raw = bool(full_stdout is not None or full_stderr is not None)

    if not has_truncated_raw and _mcp_wire_utf8_len(out_patch) <= cap:
        return out_patch

    raw_snapshot = dict(out_patch)
    if isinstance(ver_in, dict):
        raw_ver = dict(ver_in)
        if full_stdout is not None:
            raw_ver["stdout"] = full_stdout
        if full_stderr is not None:
            raw_ver["stderr"] = full_stderr
        raw_snapshot["verification"] = raw_ver
    full_json = json.dumps(raw_snapshot, ensure_ascii=False)
    raw_bytes = len(full_json.encode("utf-8"))
    overflow_ref = ""
    if overflow_store_fn is not None:
        try:
            overflow_ref = str(overflow_store_fn(full_json) or "")
        except Exception:
            overflow_ref = ""
    if not overflow_ref:
        overflow_ref = _store_xray_overflow_fallback(full_json)

    shaped = dict(out_patch)
    ver = dict(ver_in) if isinstance(ver_in, dict) else {}
    shaped["verification"] = ver
    shaped["wire_shaped"] = True
    shaped["wire_bytes_before"] = raw_bytes
    shaped["wire_cap_bytes"] = cap
    if overflow_ref:
        shaped["overflow_raw_ref"] = overflow_ref
    if has_truncated_raw:
        ver["truncated"] = True

    # Trim verbose verification stdout/stderr keeping tail errors/exit_code & traceback slices first
    for k in ("stdout", "stderr", "output"):
        if isinstance(ver.get(k), str) and len(ver[k]) > 1200 and _mcp_wire_utf8_len(shaped) > cap:
            txt = ver[k]
            head = txt[:320].rstrip()
            tail = txt[-720:].lstrip()
            ver[k] = f"{head}\n... [trimmed; full raw ref={overflow_ref}] ...\n{tail}"
            ver["truncated"] = True

    # Progressive shrinking until serialized wire length <= cap
    for _ in range(48):
        cur = _mcp_wire_utf8_len(shaped)
        if cur <= cap:
            break
        excess = cur - cap + 48
        trimmed_any = False
        for k in ("stdout", "stderr", "output", "local_root_cause", "codex_root_cause"):
            val = ver.get(k)
            if isinstance(val, str) and len(val) > 120:
                keep = max(64, len(val) - max(excess, len(val) // 2))
                ver[k] = f"...[ref={overflow_ref}]...\n" + val[-keep:]
                ver["truncated"] = True
                trimmed_any = True
                break
        if trimmed_any:
            continue
        if isinstance(shaped.get("traceback_slices"), list) and len(shaped["traceback_slices"]) > 1:
            shaped["traceback_slices"] = shaped["traceback_slices"][:1]
            continue
        if isinstance(ver.get("traceback_slices"), list) and len(ver["traceback_slices"]) > 1:
            ver["traceback_slices"] = ver["traceback_slices"][:1]
            continue
        if isinstance(ver.get("cpu_oracle_slices"), list) and ver["cpu_oracle_slices"]:
            ver.pop("cpu_oracle_slices", None)
            continue
        if isinstance(shaped.get("contract_diagnostics"), list) and len(shaped["contract_diagnostics"]) > 2:
            shaped["contract_diagnostics"] = shaped["contract_diagnostics"][:2]
            continue
        if isinstance(shaped.get("sha256"), dict) and len(shaped["sha256"]) > 4:
            shaped["sha256_count"] = len(shaped["sha256"])
            shaped.pop("sha256", None)
            continue
        break

    shaped["wire_bytes_after"] = _mcp_wire_utf8_len(shaped)
    return shaped


def default_xray_max_bytes() -> int:
    """Default anti-spill ceiling for `chimera_xray_batch` and `chimera_surgical_bundle` (7,600 B)."""
    raw = str(os.environ.get("CHIMERA_XRAY_MAX_BYTES") or "").strip()
    if raw:
        try:
            return max(512, min(64_000, int(raw)))
        except ValueError:
            pass
    return _ANTI_SPILL_DEFAULT_BYTES


def is_atomic_patch_draft_enabled() -> bool:
    """Kill-switch `CHIMERA_ATOMIC_PATCH_DRAFT=0` disables atomic-patch draft staging & resume."""
    return str(os.environ.get("CHIMERA_ATOMIC_PATCH_DRAFT", "1")).strip().lower() not in (
        "0", "false", "no", "off",
    )


def is_xray_antispill_enabled() -> bool:
    """Kill-switches `CHIMERA_XRAY_ANTISPILL=0` or `CHIMERA_ANTI_SPILL=0` disable batch shaping."""
    for env_key in ("CHIMERA_XRAY_ANTISPILL", "CHIMERA_ANTI_SPILL"):
        if str(os.environ.get(env_key, "1")).strip().lower() in ("0", "false", "no", "off"):
            return False
    return True


def _mcp_wire_utf8_len(obj: Any) -> int:
    """Exact UTF-8 byte length produced by MCP `tools/call` (`json.dumps(obj, ensure_ascii=False)`)."""
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _json_utf8_len(obj: Any) -> int:
    return _mcp_wire_utf8_len(obj)


def _line_anchor(number: int, text: str) -> str:
    # The short label is for navigation only. Writes also require the full digest.
    return f"{number}#{hashlib.sha256(text.encode('utf-8')).hexdigest()[:2]}"


def _slice_bytes(target, start, end, hasher, *, strict=False):
    """Hash the same bytes as displayed. Stream large or newline-dense inputs."""
    import io

    errors = "strict" if strict else "replace"
    with target.open("rb") as stream:
        data = stream.read(65536)
        if len(data) == 65536:
            data += stream.read((1 << 20) - 65536 + 1)
        if len(data) <= 1 << 20 and data.count(b"\n") + data.count(b"\r") <= 32768:
            if hasher is not None:
                hasher.update(data)
            rows = data.splitlines(keepends=True)
            selected = rows[start - 1:end]
            lines = [line.rstrip(b"\r\n").decode("utf-8", errors) for line in selected]
            return lines, len(rows), sum(map(len, selected))

        stream.seek(0)
        del data
        total = size = 0
        lines = []
        with io.TextIOWrapper(stream, encoding="utf-8", errors="surrogateescape", newline="") as text:
            for total, line in enumerate(text, 1):
                if hasher is not None or start <= total <= end:
                    raw = line.encode("utf-8", "surrogateescape")
                    if hasher is not None:
                        hasher.update(raw)
                    if start <= total <= end:
                        lines.append(raw.rstrip(b"\r\n").decode("utf-8", errors))
                        size += len(raw)
        return lines, total, size


def _split_line_eol(line_with_end: str) -> tuple[str, str]:
    if line_with_end.endswith("\r\n"):
        return line_with_end[:-2], "\r\n"
    if line_with_end.endswith("\n"):
        return line_with_end[:-1], "\n"
    if line_with_end.endswith("\r"):
        return line_with_end[:-1], "\r"
    return line_with_end, ""


def _leading_ws(line: str) -> str:
    idx = 0
    n = len(line)
    while idx < n and line[idx] in (" ", "\t"):
        idx += 1
    return line[:idx]


def _reindent_line(line: str, old_indent: str, file_indent: str) -> str:
    if not line or not line.strip(" \t"):
        return ""
    if old_indent == file_indent:
        return line
    if old_indent and line.startswith(old_indent):
        return file_indent + line[len(old_indent):]
    if not old_indent:
        return file_indent + line
    if file_indent and line.startswith(file_indent):
        return line
    cur_ind = _leading_ws(line)
    if len(cur_ind) >= len(old_indent):
        return file_indent + cur_ind[len(old_indent):] + line[len(cur_ind):]
    return file_indent + line[len(cur_ind):]


def _iter_patch_lines(data: bytes):
    """Equivalent to UTF-8/ignore followed by splitlines(), without two file-sized strings."""
    import io

    # TextIOWrapper keeps split CRLF and UTF-8 sequences intact across reads.
    # str.splitlines also knows NEL, Unicode separators and vertical whitespace.
    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="ignore", newline="") as stream:
        for line in stream:
            yield from line.splitlines()


def _match_and_replace_snippet(
    cur_txt: str,
    old: str,
    new: str,
    *,
    replace_all: bool,
    rel: str,
) -> tuple[str | None, str | None, str | None, list[int]]:
    """Apply `old`->`new` with precedence: literal -> CRLF/LF exact -> trailing-ws -> leading+trailing-ws.

    Normalized fallbacks strictly require a UNIQUE match (`len(matches) == 1`); ambiguous matches
    fail with candidate 1-indexed line numbers without mutating any bytes.
    Returns `(updated_text, match_mode, error_msg, candidate_lines)`.
    """
    # 1) Literal exact match (highest precedence)
    if old in cur_txt:
        updated = cur_txt.replace(old, new) if replace_all else cur_txt.replace(old, new, 1)
        return updated, "literal", None, []

    # 2) Existing CRLF / mixed-EOL exact match
    old_lf = old.replace("\r\n", "\n")
    new_lf = new.replace("\r\n", "\n")
    old_crlf = old_lf.replace("\n", "\r\n")
    if "\r\n" in cur_txt and old_crlf in cur_txt:
        new_crlf = new_lf.replace("\n", "\r\n")
        updated = cur_txt.replace(old_crlf, new_crlf) if replace_all else cur_txt.replace(old_crlf, new_crlf, 1)
        return updated, "crlf_exact", None, []

    cur_lf = cur_txt.replace("\r\n", "\n")
    if old_lf in cur_lf:
        # Match boundaries are nondecreasing. Translate only those boundaries,
        # skipping each CR in a CRLF pair once, even across adjacent matches.
        # A dense table of Python integer offsets can exceed the daemon budget.
        skipped_cr = 0
        pair = cur_txt.find("\r\n")

        def original_position(normalized: int) -> int:
            nonlocal pair, skipped_cr
            while 0 <= pair < normalized + skipped_cr:
                skipped_cr += 1
                pair = cur_txt.find("\r\n", pair + 2)
            return normalized + skipped_cr

        out_chunks: list[str] = []
        prev_orig = 0
        search_pos = 0
        old_lf_len = len(old_lf)
        while True:
            idx_lf = cur_lf.find(old_lf, search_pos)
            if idx_lf < 0:
                break
            s_orig = original_position(idx_lf)
            e_orig = original_position(idx_lf + old_lf_len)
            matched_slice = cur_txt[s_orig:e_orig]
            use_crlf = "\r\n" in matched_slice or (
                "\n" not in matched_slice and "\r\n" in cur_txt
            )
            repl = new_lf.replace("\n", "\r\n") if use_crlf else new_lf
            out_chunks.append(cur_txt[prev_orig:s_orig])
            out_chunks.append(repl)
            prev_orig = e_orig
            search_pos = idx_lf + max(1, old_lf_len)
            if not replace_all:
                break
        out_chunks.append(cur_txt[prev_orig:])
        return "".join(out_chunks), "mixed_eol_exact", None, []

    # 3) Normalized line-wise unique fallback (Wave 6 Item 1)
    if not old_lf:
        return None, None, f"Target snippet is empty in {rel}", []

    cur_lines = cur_txt.splitlines(keepends=True)
    if not cur_lines:
        return None, None, f"Target snippet not found in {rel}", []

    old_lines = old_lf[:-1].split("\n") if old_lf.endswith("\n") else old_lf.split("\n")
    new_has_tnl = new_lf.endswith("\n")
    if new_lf == "":
        new_lines: list[str] = []
    else:
        new_lines = new_lf[:-1].split("\n") if new_has_tnl else new_lf.split("\n")

    m = len(old_lines)
    if m == 0 or m > len(cur_lines):
        return None, None, f"Target snippet not found in {rel}", []

    cur_bodies = [_split_line_eol(ln)[0] for ln in cur_lines]

    def _find_matches(mode: str) -> list[int]:
        if mode == "rstrip":
            norm_old = [ln.rstrip(" \t") for ln in old_lines]
            norm_cur = [b.rstrip(" \t") for b in cur_bodies]
        else:
            norm_old = [ln.strip(" \t") for ln in old_lines]
            if not any(norm_old):
                return []
            norm_cur = [b.strip(" \t") for b in cur_bodies]
        hits: list[int] = []
        limit = len(cur_lines) - m + 1
        first = norm_old[0]
        for i in range(limit):
            if norm_cur[i] != first:
                continue
            ok = True
            for j in range(1, m):
                if norm_cur[i + j] != norm_old[j]:
                    ok = False
                    break
            if ok:
                hits.append(i + 1)  # 1-indexed
        return hits

    # 3A: Trailing spaces/tabs per line
    cands = _find_matches("rstrip")
    norm_kind = "trailing"
    if len(cands) > 1:
        return (
            None,
            None,
            f"Ambiguous normalized match in {rel} at lines {cands[:10]} (strictly 1 match required)",
            cands[:10],
        )

    # 3B: Leading + trailing spaces/tabs per line (only if 3A found 0 matches)
    if not cands:
        cands = _find_matches("strip")
        norm_kind = "leading_trailing"
        if len(cands) > 1:
            return (
                None,
                None,
                f"Ambiguous normalized match in {rel} at lines {cands[:10]} (strictly 1 match required)",
                cands[:10],
            )

    if len(cands) != 1:
        return None, None, f"Target snippet not found in {rel}", []

    idx = cands[0] - 1
    matched_raw = cur_lines[idx : idx + m]
    slice_has_crlf = any(ln.endswith("\r\n") for ln in matched_raw)
    slice_has_lf_only = any(ln.endswith("\n") and not ln.endswith("\r\n") for ln in matched_raw)
    if slice_has_crlf:
        eol = "\r\n"
    elif slice_has_lf_only:
        eol = "\n"
    else:
        eol = "\r\n" if "\r\n" in cur_txt else "\n"

    tail_eol = _split_line_eol(matched_raw[-1])[1]
    if new_lf == "":
        repl_chunk = ""
    else:
        if norm_kind == "leading_trailing":
            anchor_j = next((j for j, ln in enumerate(old_lines) if ln.strip(" \t")), 0)
            old_ind = _leading_ws(old_lines[anchor_j])
            file_ind = _leading_ws(cur_bodies[idx + anchor_j])
            adj_lines = [_reindent_line(nl, old_ind, file_ind) for nl in new_lines]
        else:
            adj_lines = list(new_lines)
        repl_chunk = eol.join(adj_lines) + (tail_eol if tail_eol else (eol if new_has_tnl else ""))

    updated = "".join(cur_lines[:idx]) + repl_chunk + "".join(cur_lines[idx + m:])
    return updated, "normalized_unique", None, [cands[0]]


def _extract_numbered_context(
    cur_txt: str | None,
    *,
    old: str = "",
    anchor: str = "",
    start_line: int | None = None,
    error_line: int | None = None,
    candidate_lines: list[int] | None = None,
    window: int = 16,
) -> list[str]:
    """Return ~15-20 bounded numbered context lines near best anchor inside a repo-confined file."""
    if not cur_txt:
        return []
    lines = cur_txt.splitlines()
    total = len(lines)
    if total == 0:
        return []

    center: int | None = None
    if error_line is not None and error_line >= 1:
        center = min(total, error_line)
    elif candidate_lines:
        center = max(1, min(total, int(candidate_lines[0])))
    elif start_line is not None:
        center = max(1, min(total, int(start_line)))
    else:
        probe_lines: list[str] = []
        if anchor and anchor.strip():
            probe_lines.append(anchor.strip())
        if old:
            for ln in old.replace("\r\n", "\n").splitlines():
                s = ln.strip()
                if s:
                    probe_lines.append(s)
        # Prefer distinctive identifier line (>= 6 chars)
        best_probe = next((p for p in probe_lines if len(p) >= 6), probe_lines[0] if probe_lines else "")
        if best_probe:
            for i, ln in enumerate(lines, start=1):
                if best_probe in ln:
                    center = i
                    break
            if center is None:
                toks = [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", best_probe)][:6]
                if toks:
                    best_score = 0
                    for i, ln in enumerate(lines, start=1):
                        sc = sum(1 for t in toks if t in ln)
                        if sc > best_score:
                            best_score = sc
                            center = i
    if center is None:
        center = 1

    half = max(1, window // 2)
    s_ln = max(1, center - half)
    e_ln = min(total, s_ln + window - 1)
    if (e_ln - s_ln + 1) < window and s_ln > 1:
        s_ln = max(1, e_ln - window + 1)
    return [f"{lno:4d}: {lines[lno - 1][:140]}" for lno in range(s_ln, e_ln + 1)]


def _enforce_surgical_bundle_cap(
    out: dict[str, Any],
    max_bytes: int,
    *,
    overflow_store_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Guarantee serialized MCP output of `chimera_surgical_bundle` stays <= `max_bytes`."""
    cap = max(512, int(max_bytes or _ANTI_SPILL_DEFAULT_BYTES))
    if _mcp_wire_utf8_len(out) <= cap:
        return out

    full_json = json.dumps(out, ensure_ascii=False)
    raw_bytes = len(full_json.encode("utf-8"))
    overflow_ref = ""
    if overflow_store_fn is not None:
        try:
            overflow_ref = str(overflow_store_fn(full_json) or "")
        except Exception:
            overflow_ref = ""
    if not overflow_ref:
        overflow_ref = _store_xray_overflow_fallback(full_json)

    shaped = dict(out)
    shaped["wire_trimmed"] = True
    shaped["wire_bytes_before"] = raw_bytes
    shaped["wire_cap_bytes"] = cap
    if overflow_ref:
        shaped["overflow_raw_ref"] = overflow_ref

    # Deep-copy list containers we may pop from so cached objects are never mutated in place
    for lk in ("capsules", "tests", "related_types", "callees", "callers", "references", "snippets", "definitions"):
        if isinstance(shaped.get(lk), list):
            shaped[lk] = [dict(x) if isinstance(x, dict) else x for x in shaped[lk]]
    if isinstance(shaped.get("target"), dict):
        shaped["target"] = dict(shaped["target"])

    # Pass 1: Drop secondary sections first
    for trim_key in ("capsules", "tests", "related_types", "callees", "callers", "references", "snippets"):
        val = shaped.get(trim_key)
        if isinstance(val, list) and val:
            while val and _mcp_wire_utf8_len(shaped) > cap:
                val.pop()
        elif isinstance(val, str) and len(val) > 160 and _mcp_wire_utf8_len(shaped) > cap:
            shaped[trim_key] = val[:160] + "...[trimmed]"

    # Pass 2: Trim extra definitions if multiple
    defs = shaped.get("definitions")
    if isinstance(defs, list):
        while len(defs) > 1 and _mcp_wire_utf8_len(shaped) > cap:
            defs.pop()

    # Pass 3: Shrink largest remaining text fields iteratively until <= cap
    for _ in range(32):
        cur = _mcp_wire_utf8_len(shaped)
        if cur <= cap:
            break
        excess = cur - cap + 48
        shrank = False
        # Check nested target / definitions snippets first
        containers: list[tuple[dict[str, Any], str]] = []
        for tk in ("packet", "bundle_text", "context", "source", "definition"):
            if isinstance(shaped.get(tk), str) and len(shaped[tk]) > 96:
                containers.append((shaped, tk))
        if isinstance(shaped.get("target"), dict):
            for tk in ("body", "snippet", "code", "source", "definition"):
                if isinstance(shaped["target"].get(tk), str) and len(shaped["target"][tk]) > 96:
                    containers.append((shaped["target"], tk))
        if isinstance(shaped.get("definitions"), list):
            for d_item in shaped["definitions"]:
                if isinstance(d_item, dict):
                    for tk in ("snippet", "body", "code", "source"):
                        if isinstance(d_item.get(tk), str) and len(d_item[tk]) > 96:
                            containers.append((d_item, tk))
        if not containers:
            break
        containers.sort(key=lambda pair: len(str(pair[0].get(pair[1]) or "")), reverse=True)
        holder, key = containers[0]
        val = str(holder[key])
        keep = max(48, len(val) - max(excess, len(val) // 3))
        holder[key] = val[:keep] + f"...[ref={overflow_ref}]"
        shrank = True
        if not shrank:
            break

    return shaped


def _store_xray_overflow_fallback(full_json: str) -> str:
    """Bounded in-RAM fallback store when Mnemosyne raw store is unavailable (<= 2 MiB max)."""
    raw_bytes = full_json.encode("utf-8", errors="replace")
    if len(raw_bytes) > _XRAY_OVERFLOW_MAX_ENTRY_BYTES:
        stored = raw_bytes[:_XRAY_OVERFLOW_MAX_ENTRY_BYTES].decode("utf-8", errors="ignore")
    else:
        stored = full_json
    ref_id = "xray_" + hashlib.sha256(raw_bytes).hexdigest()[:12]
    with _XRAY_OVERFLOW_LOCK:
        _XRAY_OVERFLOW_STORE[ref_id] = stored
        _XRAY_OVERFLOW_STORE.move_to_end(ref_id)
        while len(_XRAY_OVERFLOW_STORE) > _XRAY_OVERFLOW_MAX_ENTRIES:
            _XRAY_OVERFLOW_STORE.popitem(last=False)
    return ref_id


def get_xray_overflow_raw(ref_id: str) -> str | None:
    """Retrieve a previously offloaded xray_batch overflow payload from the fallback store."""
    with _XRAY_OVERFLOW_LOCK:
        return _XRAY_OVERFLOW_STORE.get(str(ref_id or ""))


def _finalize_xray_batch(shaped: dict[str, Any], cap: int) -> dict[str, Any]:
    """Fit even when omission notices or a Unicode path exceed the whole budget."""
    def measure(payload):
        # The digits of the measured size count towards the size itself.
        while (actual := _json_utf8_len(payload)) != payload["wire_bytes_after"]:
            payload["wire_bytes_after"] = actual
        return actual

    if measure(shaped) <= cap:
        return shaped
    ref = shaped.get("overflow_raw_ref")
    shaped["overflow_hint"] = f"ref={ref}" if ref else "Narrow the query."
    if measure(shaped) <= cap:
        return shaped

    # Preserve indexes on the surviving rows. A dropped result cannot be
    # acknowledged as a successful read, even if it was computed in full.
    rows = shaped["results"]
    compact = {key: shaped[key] for key in (
        "ok", "count", "wire_cap_bytes", "wire_bytes_before", "wire_bytes_after",
        "wire_shaped", "overflow_raw_ref", "overflow_hint", "overflow_truncated",
    ) if key in shaped}
    compact.update(results=[], results_omitted=len(rows))
    if measure(compact) > cap:
        # A custom store may supply an arbitrarily long handle.
        compact.pop("overflow_raw_ref", None)
        compact["overflow_hint"] = "Narrow the query."
    room = cap - measure(compact) - 2
    keep = set()
    for index in sorted(range(len(rows)), key=lambda i: (
        bool(rows[i].get("omitted_for_wire_cap")), bool(rows[i].get("truncated")),
        rows[i].get("op") not in ("file_slice", "slice_hits", "regex_search"),
    )):
        cost = _json_utf8_len(rows[index]) + (2 if keep else 0)
        if cost <= room:
            room -= cost
            keep.add(index)
    compact["results"] = [row for i, row in enumerate(rows) if i in keep]
    compact["results_omitted"] -= len(keep)
    measure(compact)
    return compact


def _shape_xray_batch_response(
    resp: dict[str, Any],
    *,
    max_inline_bytes: int = _ANTI_SPILL_DEFAULT_BYTES,
    overflow_store_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Anti-Spill Wire-Shaper: keep `chimera_xray_batch` strictly <= `max_inline_bytes` (default 12 KB).

    Prevents IDE spill-to-disk (`.system_generated/steps/N/output.txt`) that forces extra
    full-history replay turns. Preserves core `file_slice` & `regex_search` hits FIRST while
    compacting/paginating verbose `list_files` / `outline` / low-priority ops and storing the
    complete pre-shaping payload losslessly in the local raw store with an actionable handle.
    Zero mutation when already <= max_inline_bytes.
    """
    cap = max(512, int(max_inline_bytes or _ANTI_SPILL_DEFAULT_BYTES))
    full_json = json.dumps(resp, ensure_ascii=False)
    raw_bytes = len(full_json.encode("utf-8"))
    if raw_bytes <= cap:
        return resp

    overflow_ref = ""
    if overflow_store_fn is not None:
        try:
            overflow_ref = str(overflow_store_fn(full_json) or "")
        except Exception:
            overflow_ref = ""
    partial_store = not overflow_ref and raw_bytes > _XRAY_OVERFLOW_MAX_ENTRY_BYTES
    if not overflow_ref:
        overflow_ref = _store_xray_overflow_fallback(full_json)

    shaped = dict(resp)
    if partial_store:
        shaped["overflow_truncated"] = True
    rows = [dict(r) if isinstance(r, dict) else r for r in (resp.get("results") or [])]
    shaped["results"] = rows
    shaped["wire_shaped"] = True
    shaped["wire_bytes_before"] = raw_bytes
    shaped["wire_cap_bytes"] = cap
    shaped["wire_bytes_after"] = 0
    if overflow_ref:
        shaped["overflow_raw_ref"] = overflow_ref
        shaped["overflow_hint"] = (
            f"Output prefix saved as ref={overflow_ref}. Narrow the query." if partial_store else
            f"Retrieve {raw_bytes}B with ref={overflow_ref} or narrow file_slice(start_line,end_line)."
        )

    # Pass 1: Compact low-priority/verbose metadata & `outline` / `list_files` / `ui_map` FIRST
    # so high-value `file_slice` and `regex_search` results survive untouched whenever possible!
    shaped.pop("psychic_trailer", None)
    for row in rows:
        if not isinstance(row, dict):
            continue
        op = str(row.get("op") or "")
        if row.get("rel_path"):
            row.pop("path", None)
        row.pop("speculative_hit", None)
        row.pop("ms", None)
        if op == "outline" and isinstance(row.get("symbols"), list):
            compact_syms = []
            for s in row["symbols"][:80]:
                if isinstance(s, dict):
                    nm = str(s.get("name") or "")
                    sl = s.get("start_line")
                    el = s.get("end_line")
                    k = str(s.get("kind") or "")[:3]
                    if nm and sl:
                        compact_syms.append(f"{k}:{nm}@L{sl}-{el}" if el else f"{k}:{nm}@L{sl}")
                elif isinstance(s, str):
                    compact_syms.append(s)
            total_syms = len(row["symbols"])
            row["symbol_count"] = total_syms
            row["symbols_compact"] = compact_syms
            row.pop("symbols", None)
            if total_syms > 80:
                row["symbols_truncated"] = total_syms - 80
        elif op == "list_files" and isinstance(row.get("files"), list) and len(row["files"]) > 24:
            total_f = len(row["files"])
            row["files"] = row["files"][:24]
            row["truncated"] = True
            row["files_omitted"] = total_f - 24
        elif op == "ui_map":
            for lk, lim in (("functions", 20), ("css_blocks", 15), ("dom_landmarks", 15), ("banners", 10)):
                if isinstance(row.get(lk), list) and len(row[lk]) > lim:
                    row[f"{lk}_omitted"] = len(row[lk]) - lim
                    row[lk] = row[lk][:lim]

    cur_bytes = _json_utf8_len(shaped)

    # Pass 2: Progressively paginate low-priority ops (`list_files`, `outline`, `ui_map`, etc.)
    # BEFORE trimming `file_slice` or `regex_search`!
    if cur_bytes > cap:
        for lf_lim, sym_lim in ((12, 28), (5, 14), (2, 6)):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                op = str(row.get("op") or "")
                if op == "list_files" and isinstance(row.get("files"), list) and len(row["files"]) > lf_lim:
                    extra = len(row["files"]) - lf_lim
                    row["files"] = row["files"][:lf_lim]
                    row["truncated"] = True
                    row["files_omitted"] = int(row.get("files_omitted") or 0) + extra
                elif op == "outline" and isinstance(row.get("symbols_compact"), list) and len(row["symbols_compact"]) > sym_lim:
                    extra = len(row["symbols_compact"]) - sym_lim
                    row["symbols_compact"] = row["symbols_compact"][:sym_lim]
                    row["symbols_truncated"] = int(row.get("symbols_truncated") or 0) + extra
                elif op == "ui_map":
                    for lk in ("functions", "css_blocks", "dom_landmarks", "banners"):
                        if isinstance(row.get(lk), list) and len(row[lk]) > lf_lim:
                            extra = len(row[lk]) - lf_lim
                            row[lk] = row[lk][:lf_lim]
                            row[f"{lk}_omitted"] = int(row.get(f"{lk}_omitted") or 0) + extra
            cur_bytes = _json_utf8_len(shaped)
            if cur_bytes <= cap:
                break

    # Pass 3: Compact `regex_search` hit previews while keeping top matches intact
    if cur_bytes > cap:
        for row in rows:
            if not isinstance(row, dict) or str(row.get("op") or "") != "regex_search":
                continue
            if isinstance(row.get("hits"), list):
                orig_n = len(row["hits"])
                kept = [
                    {
                        "file": h.get("file"),
                        "line": h.get("line"),
                        "text": str(h.get("text") or "")[:120],
                    }
                    for h in row["hits"][:30]
                    if isinstance(h, dict)
                ]
                row["hits"] = kept
                if orig_n > len(kept):
                    row["hits_omitted"] = int(row.get("hits_omitted") or 0) + (orig_n - len(kept))
        cur_bytes = _json_utf8_len(shaped)

    # Pass 4: Proportional trimming of `file_slice` & `slice_hits` ONLY when still > cap
    if cur_bytes > cap:
        text_holders: list[tuple[dict[str, Any], str]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if isinstance(row.get("content"), str) and len(row["content"]) > 360:
                text_holders.append((row, "content"))
            if isinstance(row.get("slices"), list):
                for sl in row["slices"]:
                    if isinstance(sl, dict) and isinstance(sl.get("content"), str) and len(sl["content"]) > 300:
                        text_holders.append((sl, "content"))
        if text_holders:
            non_text_overhead = max(900, cur_bytes - sum(len(str(h.get(k) or "").encode("utf-8")) for h, k in text_holders))
            avail = max(400, cap - non_text_overhead - 192)
            per_budget = max(160, avail // max(1, len(text_holders)))
            suffix = f"\n... [trimmed; narrow file_slice or ref={overflow_ref}]"
            for holder, key in text_holders:
                txt = str(holder.get(key) or "")
                if len(txt) > per_budget:
                    keep_n = max(80, per_budget - len(suffix))
                    holder[key] = txt[:keep_n] + suffix
                    holder["truncated"] = True
        cur_bytes = _json_utf8_len(shaped)

    # Pass 5: Guaranteed hard ceiling loop — strictly enforce serialized UTF-8 bytes <= cap
    _core_ops = frozenset({"file_slice", "slice_hits", "regex_search"})
    target_cap = max(256, cap - 16)
    # Shrinking one row changes the wire size by exactly the difference in
    # its encoded lengths. Avoid serializing a 40-op batch on every iteration.
    row_sizes = [_json_utf8_len(row) for row in rows]
    cur_bytes = _json_utf8_len(shaped)
    for _ in range(64):
        if cur_bytes <= target_cap:
            break
        # Find largest shrinkable row; always shed non-core ops BEFORE core file_slice/regex_search!
        best_idx = -1
        best_score = (-1, -1)
        for i, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("omitted_for_wire_cap"):
                continue
            r_len = row_sizes[i]
            if r_len <= 110:
                continue
            prio = 0 if str(row.get("op") or "") in _core_ops else 1
            score = (prio, r_len)
            if score > best_score:
                best_score = score
                best_idx = i
        if best_idx < 0:
            break

        row = rows[best_idx]
        shrunk = False
        for lk in ("files", "symbols_compact", "hits", "slices", "functions", "css_blocks", "dom_landmarks", "banners"):
            lst = row.get(lk)
            if isinstance(lst, list) and len(lst) > 1:
                new_len = max(1, len(lst) // 2)
                extra = len(lst) - new_len
                row[lk] = lst[:new_len]
                row["truncated"] = True
                row[f"{lk}_omitted"] = int(row.get(f"{lk}_omitted") or 0) + extra
                shrunk = True
                break
        if not shrunk and isinstance(row.get("content"), str) and len(row["content"]) > 120:
            new_len = max(64, (len(row["content"]) * 2) // 3)
            row["content"] = row["content"][:new_len] + f"...[ref={overflow_ref}]"
            row["truncated"] = True
            shrunk = True
        if not shrunk and isinstance(row.get("slices"), list):
            for sl in row["slices"]:
                if isinstance(sl, dict) and isinstance(sl.get("content"), str) and len(sl["content"]) > 100:
                    sl["content"] = sl["content"][: max(50, len(sl["content"]) // 2)] + "..."
                    sl["truncated"] = True
                    shrunk = True
                    break
        if not shrunk:
            rows[best_idx] = {
                "index": row.get("index", best_idx),
                "op": row.get("op", ""),
                "ok": bool(row.get("ok", True)),
                "rel_path": row.get("rel_path") or row.get("path") or "",
                "omitted_for_wire_cap": True,
            }

        size = _json_utf8_len(rows[best_idx])
        cur_bytes += size - row_sizes[best_idx]
        row_sizes[best_idx] = size
    return _finalize_xray_batch(shaped, cap)


_SCOUT_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    "target", "bin", "obj", ".next", ".cache", "data", "runtime-data", "logs",
    "archive", "backups", "coverage", "tmp", "temp", "test-results", "artifacts",
})
_SCOUT_CODE_EXTS = frozenset({
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".py", ".cs", ".go", ".rs", ".json", ".css", ".html", ".md", ".ps1",
})
_SCOUT_DOC_EXTS = frozenset({".md", ".json"})
_SCOUT_FILE_LIST_MAX_REPOS = 4
_SCOUT_FILE_LIST_CACHE: collections.OrderedDict[str, tuple[float, list[tuple[str, Path]]]] = collections.OrderedDict()
_SCOUT_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "your", "have", "will", "should",
    "please", "check", "update", "change", "make", "file", "code", "function", "class", "const",
    "return", "import", "export", "async", "await", "true", "false", "null", "none", "test", "tests",
    "cua", "cho", "voi", "trong", "nay", "nhung", "nhu", "nao", "duoc", "khong", "sua", "chay", "kiem",
})


def build_surgical_scout_packet(
    repo_root: str | Path,
    prompt: str,
    *,
    max_chars: int = 3600,
    max_files: int = 5,
    max_hits_per_file: int = 6,
) -> dict[str, Any]:
    """Split-Brain Local Scout (< 30 ms, 0 Google tokens):
    Extracts explicit filenames, identifiers, and UI/code tokens from a user prompt and returns
    a compact `<chimera_scout_packet>` with exact line numbers, EOL style, monolith Program-as-Patch
    hints, and mapped unit test files so XHigh can solve in 1-2 turns instead of 15-25 read turns.
    """
    t0 = time.perf_counter()
    raw_prompt = str(prompt or "").strip()
    if not raw_prompt or not str(repo_root or "").strip():
        return {"ok": False, "packet": "", "reason": "empty_repo_or_prompt", "google_tokens_used": 0}
    try:
        root = Path(repo_root).expanduser().resolve()
    except Exception:
        return {"ok": False, "packet": "", "reason": "invalid_repo", "google_tokens_used": 0}
    if not root.exists() or not root.is_dir():
        return {"ok": False, "packet": "", "reason": "repo_not_found", "google_tokens_used": 0}

    # 1. Extract explicit filenames and salient symbols/identifiers from prompt
    file_mentions: list[str] = []
    for m in re.finditer(r"([A-Za-z0-9_./-]+\.(?:js|mjs|cjs|ts|tsx|py|cs|go|rs|json|css|html|md|ps1))\b", raw_prompt):
        cand = m.group(1).strip("./\\")
        if cand and cand not in file_mentions:
            file_mentions.append(cand)
        if len(file_mentions) >= 8:
            break

    symbols: list[str] = []
    # camelCase, snake_case, kebab-id, CSS #id / .class, or backticked tokens
    for pat in (
        r"`([A-Za-z0-9_./#-]{3,48})`",
        r"\b([a-z][a-zA-Z0-9]*[A-Z][a-zA-Z0-9]{2,40})\b",
        r"\b([A-Z][a-zA-Z0-9]{2,40}(?:[A-Z][a-zA-Z0-9]+)+)\b",
        r"\b([a-z][a-z0-9]+_[a-z0-9_]{2,40})\b",
        r"[#.]([a-zA-Z][a-zA-Z0-9_-]{3,36})\b",
    ):
        for m in re.finditer(pat, raw_prompt):
            tok = m.group(1).strip()
            if (
                len(tok) >= 4
                and tok.lower() not in _SCOUT_STOPWORDS
                and tok not in symbols
                and not tok.endswith((".js", ".py", ".ts", ".json", ".md"))
            ):
                symbols.append(tok)
            if len(symbols) >= 10:
                break
        if len(symbols) >= 10:
            break

    if not file_mentions and not symbols:
        return {
            "ok": True,
            "packet": "",
            "files_matched": [],
            "symbols_matched": [],
            "monolith_files": [],
            "test_files": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "google_tokens_used": 0,
        }

    # 2. Cached bounded workspace walk (60s TTL, <= 900 code files) for < 30 ms latency
    root_key = str(root)
    now_mono = time.monotonic()
    cached_list = _SCOUT_FILE_LIST_CACHE.get(root_key)
    if cached_list is not None and (now_mono - cached_list[0]) < 60.0:
        all_code_files = cached_list[1]
    else:
        all_code_files = []
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in _SCOUT_SKIP_DIRS and not d.startswith(".")]
            for fn in fns:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in _SCOUT_CODE_EXTS:
                    continue
                fp = Path(dp) / fn
                try:
                    rel = fp.relative_to(root).as_posix()
                except Exception:
                    continue
                all_code_files.append((rel, fp))
                if len(all_code_files) >= 900:
                    break
            if len(all_code_files) >= 900:
                break
        _SCOUT_FILE_LIST_CACHE[root_key] = (now_mono, all_code_files)
        _SCOUT_FILE_LIST_CACHE.move_to_end(root_key)
        while len(_SCOUT_FILE_LIST_CACHE) > _SCOUT_FILE_LIST_MAX_REPOS:
            _SCOUT_FILE_LIST_CACHE.popitem(last=False)

    scored: list[tuple[int, str, Path, list[tuple[int, str]], int, str]] = []
    monolith_files: list[str] = []
    sym_lows = [s.lower() for s in symbols]
    fm_lows = [fm.lower() for fm in file_mentions]
    matched_syms_set: set[str] = set()
    sym_bytes_re = (
        re.compile(b"|".join(re.escape(s.encode("utf-8")) for s in symbols), re.IGNORECASE)
        if symbols
        else None
    )

    # Prioritize explicitly named files first so we can finish in < 25 ms
    named_candidates: list[tuple[int, str, Path, bool]] = []
    other_candidates: list[tuple[int, str, Path, bool]] = []
    for rel, fp in all_code_files:
        rel_low = rel.lower()
        base_low = os.path.basename(rel_low)
        is_test = "/test/" in f"/{rel_low}" or "/tests/" in f"/{rel_low}" or ".test." in base_low or base_low.startswith("test_")
        name_score = 0
        for fm in fm_lows:
            if rel_low == fm or rel_low.endswith("/" + fm) or base_low == os.path.basename(fm):
                name_score += 50
            elif os.path.splitext(os.path.basename(fm))[0] in base_low:
                name_score += 12
        if name_score > 0:
            named_candidates.append((name_score, rel, fp, is_test))
        elif not is_test and sym_lows:
            other_candidates.append((0, rel, fp, is_test))

    scan_deadline = t0 + 0.16
    ordered_candidates = named_candidates + other_candidates
    named_hits_found = 0

    for name_score, rel, fp, is_test in ordered_candidates:
        if name_score == 0:
            if time.perf_counter() > scan_deadline:
                break
            ext = os.path.splitext(rel)[1].lower()
            if named_hits_found > 0 and ext in _SCOUT_DOC_EXTS:
                continue
        try:
            raw_bytes = fp.read_bytes()
        except Exception:
            continue
        if len(raw_bytes) > 1_600_000:
            continue
        if name_score == 0 and sym_bytes_re is not None and sym_bytes_re.search(raw_bytes) is None:
            continue
        eol = "CRLF" if b"\r\n" in raw_bytes[:8192] or b"\r\n" in raw_bytes else "LF"
        txt = raw_bytes.decode("utf-8", errors="replace")
        txt_low = txt.lower()
        hits: list[tuple[int, str]] = []
        sym_score = 0
        if sym_lows:
            present = [s for s, sl in zip(symbols, sym_lows) if sl in txt_low]
            if present:
                sym_score = len(present) * 15
                lines_list = txt.splitlines()
                per_sym_cap = max(2, max_hits_per_file // max(1, len(present)))
                per_sym_counts: dict[str, int] = {s: 0 for s in present}
                present_pairs = [(s, s.lower()) for s in present]
                for ln_idx, line_str in enumerate(lines_list, 1):
                    ll = line_str.lower()
                    for s, sl in present_pairs:
                        if per_sym_counts[s] < per_sym_cap and sl in ll:
                            matched_syms_set.add(s)
                            per_sym_counts[s] += 1
                            hits.append((ln_idx, line_str.strip()[:120]))
                            break
                    if len(hits) >= max_hits_per_file:
                        break
                total_lines = len(lines_list)
            else:
                if name_score == 0:
                    continue
                total_lines = txt.count("\n") + (1 if txt else 0)
        else:
            total_lines = txt.count("\n") + (1 if txt else 0)

        total_score = name_score + sym_score + (0 if is_test else 5)
        if total_score <= 0:
            continue
        if name_score >= 50:
            named_hits_found += 1
        # If file was explicitly named and had few symbol hits, pull top function/class anchors
        if name_score >= 50 and len(hits) < 4:
            for ln_idx, line_str in enumerate(txt.splitlines(), 1):
                if re.match(r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|def)\s+[A-Za-z_]", line_str):
                    hits.append((ln_idx, line_str.strip()[:110]))
                    if len(hits) >= max_hits_per_file:
                        break
        scored.append((total_score, rel, fp, hits, total_lines, eol))

    scored.sort(key=lambda x: (-x[0], x[1]))
    top_files = scored[:max_files]
    if not top_files:
        return {
            "ok": True,
            "packet": "",
            "files_matched": [],
            "symbols_matched": [],
            "monolith_files": [],
            "test_files": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "google_tokens_used": 0,
        }

    # 3. Map matching test files automatically (0 tokens)
    stems = {
        os.path.splitext(os.path.basename(rel))[0].lower()
        for _, rel, _, _, _, _ in top_files
    }
    test_files: list[str] = []
    for rel, _ in all_code_files:
        rl = rel.lower()
        if not ("/test/" in f"/{rl}" or "/tests/" in f"/{rl}" or ".test." in rl):
            continue
        if any(st in rl for st in stems if len(st) >= 4):
            test_files.append(rel)
            if len(test_files) >= 6:
                break

    # 4. Assemble compact `<chimera_scout_packet>`
    out_lines: list[str] = [
        "[SPLIT-BRAIN SCOUT PACKET — 0 XHigh tokens; jump directly to exact lines & edit in 1-2 turns]"
    ]
    files_matched: list[str] = []
    for _, rel, _, hits, total_lines, eol in top_files:
        files_matched.append(rel)
        mono_tag = ""
        if total_lines >= 1500:
            monolith_files.append(rel)
            mono_tag = " [MONOLITH -> edit via chimera_atomic_patch Program-as-Patch: line_ops|regex_sub|py_transform]"
        out_lines.append(f"- {rel} ({total_lines}L, {eol}){mono_tag}")
        for ln, snippet in hits[:max_hits_per_file]:
            out_lines.append(f"  @L{ln}: {snippet}")
    if test_files:
        out_lines.append("- Matching tests: " + ", ".join(test_files))

    packet = "\n".join(out_lines)[: max(400, int(max_chars or 3600))]
    return {
        "ok": True,
        "packet": packet,
        "files_matched": files_matched,
        "symbols_matched": sorted(matched_syms_set),
        "monolith_files": monolith_files,
        "test_files": test_files,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "google_tokens_used": 0,
    }


class StreamableMcpServer:
    """MCP 2025-03-26 Streamable HTTP protocol handler + 6 Eager Super-Tools."""

    def __init__(
        self,
        *,
        iron_cage: IronCage | None = None,
        precog: PrecogVerifier | None = None,
        tournament: ShadowTournament | None = None,
        cortex: Any = None,
        hive: OmegaHiveStore | None = None,
        sessions: OmegaSessionRegistry | None = None,
        read_dedup: SessionReadDedupCache | None = None,
        on_activity: Callable[[str, bool, int], None] | None = None,
    ) -> None:
        self.iron_cage = iron_cage or get_iron_cage()
        self.precog = precog or PrecogVerifier(iron_cage=self.iron_cage)
        self.tournament = tournament or ShadowTournament(iron_cage=self.iron_cage)
        self._cortex = cortex
        self._on_activity = on_activity
        self.hive = hive or OmegaHiveStore()
        self.sessions = sessions or OmegaSessionRegistry()
        self.read_dedup = read_dedup if read_dedup is not None else SessionReadDedupCache()
        self._lock = threading.Lock()
        self._exec_batch_lock = threading.Lock()
        self._source_facts = None
        self._mcp_sessions: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._verify_cache: collections.OrderedDict[str, tuple[float, dict[str, Any]]] = collections.OrderedDict()
        self._patch_drafts: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._patch_drafts_bytes: int = 0
        self._operation_samples: collections.deque = collections.deque(maxlen=96)
        self._cycle_contexts: collections.OrderedDict = collections.OrderedDict()
        self._stats = {
            "requests": 0,
            "tool_calls": 0,
            "tool_errors": 0,
            "verify_cache_hits": 0,
            "drafts_created": 0,
            "resumes": 0,
            "normalized_matches": 0,
            "line_range_edits": 0,
        }

    def record_catalog_requests(self, count: int) -> None:
        """Account for the stateless listings served before runtime creation."""
        with self._lock:
            self._stats["requests"] += count

    @staticmethod
    def _probe_services(rt):
        # Third-party runtimes may still expose only the original hook interface.
        services = getattr(rt, "probe_services", None)
        return services if services is not None else getattr(rt, "hooks", None)

    def _record_speculative_hit(self, rt):
        services = self._probe_services(rt)
        if hasattr(services, "record_speculative_hit"):
            services.record_speculative_hit()
        elif hasattr(services, "_lock") and hasattr(services, "_stats"):
            with services._lock:
                services._stats["speculative_hits"] = int(services._stats.get("speculative_hits", 0)) + 1

    def _capture_overflow_raw(self, repo: Path, cid: str, tool_name: str, full_json: str) -> str:
        rt_ov = getattr(self, "_runtime_ref", None)
        hooks_ov = self._probe_services(rt_ov)
        if hooks_ov is not None:
            mn_ov = hooks_ov._get_mnemosyne() if hasattr(hooks_ov, "_get_mnemosyne") else None
            if mn_ov is not None:
                try:
                    cap_res = mn_ov.raw.capture_tool_output(
                        repo=str(repo).replace("\\", "/"),
                        cid=cid,
                        cmd=f"mcp:{tool_name}",
                        output_text=full_json,
                        exit_code=0,
                    )
                    ref = str((cap_res or {}).get("raw_ref_id") or "")
                    if ref:
                        return ref
                except Exception:
                    pass
            # Keep the bounded emergency buffer on the hook router. Successful
            # durable writes never have to instantiate it.
            hooks_ov = getattr(rt_ov, "hooks", None)
            if hasattr(hooks_ov, "_store_ephemeral_raw_output"):
                try:
                    return str(
                        hooks_ov._store_ephemeral_raw_output(
                            repo=str(repo).replace("\\", "/"),
                            cid=cid,
                            tool_name=tool_name,
                            cmd=f"mcp:{tool_name}",
                            output_text=full_json,
                            exit_code=0,
                        )
                        or ""
                    )
                except Exception:
                    pass
        return ""

    @staticmethod
    def _norm_repo_scope(repo: Path) -> str:
        s = str(repo.resolve()).replace("\\", "/").rstrip("/")
        return s.lower() if os.name == "nt" else s

    def _prune_patch_drafts_locked(self, now_mono: float | None = None) -> None:
        now_m = time.monotonic() if now_mono is None else now_mono
        expired = [
            k for k, v in self._patch_drafts.items()
            if (now_m - float(v.get("created_mono") or 0.0)) > _ATOMIC_PATCH_DRAFT_TTL_S
        ]
        for k in expired:
            old_v = self._patch_drafts.pop(k, None)
            if old_v is not None:
                self._patch_drafts_bytes = max(0, self._patch_drafts_bytes - int(old_v.get("approx_bytes") or 0))

    def _store_patch_draft(
        self,
        *,
        repo: Path,
        cid: str,
        edits: list[dict[str, Any]],
        orig_fingerprints: dict[str, dict[str, Any]],
        staged_valid_files: list[str],
        failed_paths: list[str],
        draft_meta: dict[str, Any],
    ) -> tuple[str | None, str | None]:
        """Store a bounded in-RAM LRU draft (<=16 drafts, <=2 MiB total, 600 s TTL)."""
        if not is_atomic_patch_draft_enabled():
            return None, "disabled_by_env"
        entry_payload = {
            "repo": self._norm_repo_scope(repo),
            "conversation_id": str(cid or ""),
            "edits": json.loads(json.dumps(edits, ensure_ascii=False)),
            "orig_fingerprints": dict(orig_fingerprints),
            "staged_valid_files": list(staged_valid_files),
            "failed_paths": list(failed_paths),
            "meta": dict(draft_meta),
        }
        approx_bytes = len(json.dumps(entry_payload, ensure_ascii=False).encode("utf-8"))
        if approx_bytes > _ATOMIC_PATCH_DRAFT_MAX_BYTES:
            return None, "exceeds_2mib_cap"
        draft_id = "draft_" + uuid.uuid4().hex[:12]
        entry_payload["draft_id"] = draft_id
        entry_payload["created_mono"] = time.monotonic()
        entry_payload["approx_bytes"] = approx_bytes
        with self._lock:
            self._prune_patch_drafts_locked(entry_payload["created_mono"])
            while (
                len(self._patch_drafts) >= _ATOMIC_PATCH_DRAFT_MAX_COUNT
                or (self._patch_drafts_bytes + approx_bytes) > _ATOMIC_PATCH_DRAFT_MAX_BYTES
            ):
                if not self._patch_drafts:
                    break
                _, ev = self._patch_drafts.popitem(last=False)
                self._patch_drafts_bytes = max(0, self._patch_drafts_bytes - int(ev.get("approx_bytes") or 0))
            self._patch_drafts[draft_id] = entry_payload
            self._patch_drafts.move_to_end(draft_id)
            self._patch_drafts_bytes += approx_bytes
            self._stats["drafts_created"] += 1
        return draft_id, None

    def _get_patch_draft(self, draft_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._prune_patch_drafts_locked()
            entry = self._patch_drafts.get(draft_id)
            if entry is None:
                return None
            self._patch_drafts.move_to_end(draft_id)
            return dict(entry)

    def _consume_patch_draft(self, draft_id: str) -> bool:
        with self._lock:
            old_v = self._patch_drafts.pop(draft_id, None)
            if old_v is not None:
                self._patch_drafts_bytes = max(0, self._patch_drafts_bytes - int(old_v.get("approx_bytes") or 0))
                return True
            return False

    @staticmethod
    def _build_compact_patch_failure(
        *,
        stage: str,
        error: str,
        failed_edits: list[dict[str, Any]],
        staged_valid_files: list[str],
        draft_id: str | None,
        draft_skipped: str | None,
        syntax_errors: list[dict[str, Any]],
        elapsed_ms: float,
    ) -> dict[str, Any]:
        """Build a compact <= 4,000 B failure response with numbered context & resume hint."""
        resp: dict[str, Any] = {
            "ok": False,
            "stage": stage,
            "error": error[:320],
            "written": [],
            "rolled_back": False,
            "staged_valid_files": list(staged_valid_files),
            "failed_edits": [dict(fe) for fe in failed_edits],
            "elapsed_ms": elapsed_ms,
        }
        if draft_id:
            resp["draft_id"] = draft_id
            resp["draft_ttl_s"] = int(_ATOMIC_PATCH_DRAFT_TTL_S)
            resp["resume_hint"] = (
                f"Call chimera_atomic_patch(repo=..., resume_draft_id='{draft_id}', "
                f"override_edits=[...]) with ONLY the fixed edit(s)."
            )
        elif draft_skipped:
            resp["draft_skipped"] = draft_skipped
        if syntax_errors:
            resp["errors"] = list(syntax_errors[:8])

        cap = _ATOMIC_PATCH_FAILURE_MAX_BYTES
        if _mcp_wire_utf8_len(resp) <= cap:
            return resp

        # Progressive trim keeping draft_id, resume_hint, staged_valid_files & failed_edits metadata intact
        for max_ctx in (14, 10, 6, 3, 0):
            for fe in resp["failed_edits"]:
                ctx = fe.get("context_lines")
                if isinstance(ctx, list) and len(ctx) > max_ctx:
                    if max_ctx == 0:
                        fe.pop("context_lines", None)
                    else:
                        fe["context_lines"] = ctx[:max_ctx]
            if _mcp_wire_utf8_len(resp) <= cap:
                return resp

        if "errors" in resp and len(resp["errors"]) > 2:
            resp["errors"] = resp["errors"][:2]
            if _mcp_wire_utf8_len(resp) <= cap:
                return resp

        if len(resp["staged_valid_files"]) > 20:
            total_sv = len(resp["staged_valid_files"])
            resp["staged_valid_files"] = resp["staged_valid_files"][:20]
            resp["staged_valid_omitted"] = total_sv - 20
            if _mcp_wire_utf8_len(resp) <= cap:
                return resp

        for fe in resp["failed_edits"]:
            if isinstance(fe.get("error"), str) and len(fe["error"]) > 160:
                fe["error"] = fe["error"][:157] + "..."
        while len(resp["failed_edits"]) > 1 and _mcp_wire_utf8_len(resp) > cap:
            resp["failed_edits"].pop()
            resp["failed_edits_truncated"] = True
        if _mcp_wire_utf8_len(resp) > cap and "errors" in resp:
            resp["errors"] = resp["errors"][:1]
        return resp

    @property
    def cortex(self) -> Any:
        if self._cortex is None:
            owner = getattr(self, "_runtime_ref", None)
            self._cortex = owner.cortex if owner is not None else resolve_akashic_cortex()
        return self._cortex

    def _audit_db_path(self) -> Path:
        """Use the attached runtime's store even before its first writable access."""
        if self._cortex is not None:
            return Path(self._cortex.db_path)
        configured = getattr(getattr(self, "_runtime_ref", None), "_db_path", None)
        if configured is not None:
            return Path(configured)
        from .akashic_cortex import _default_db_path
        return _default_db_path()

    def _resolve_repo_for_call(self, args: dict[str, Any]) -> Path:
        raw_repo = str(args.get("repo") or "").strip() or None
        cid = str(args.get("conversation_id") or "").strip() or None
        fallback = self.sessions.get_workspace(cid) if raw_repo is None else None
        return _resolve_safe_repo(raw_repo, fallback_cwd=fallback)

    # --- HTTP Transport Entry Points ---

    def handle_get(self, headers: Any = None) -> tuple[int, dict[str, Any], dict[str, str]]:
        """Per MCP 2025-03-26 Streamable HTTP spec, return 405 if GET SSE stream is not offered."""
        return (
            405,
            {
                "ok": False,
                "error": "Method Not Allowed",
                "detail": "Streamable HTTP MCP server serves JSON-RPC 2.0 via POST /mcp (protocol 2025-03-26).",
            },
            {"Allow": "POST, DELETE, OPTIONS"},
        )

    def handle_delete(self, headers: Any = None) -> tuple[int, dict[str, Any], dict[str, str]]:
        sid = self._header(headers, "Mcp-Session-Id")
        closed = False
        if sid:
            with self._lock:
                closed = self._mcp_sessions.pop(sid, None) is not None
        return 200, {"ok": True, "session_id": sid, "closed": closed}, {}

    def handle_post(
        self,
        raw_body: bytes,
        headers: Any = None,
    ) -> tuple[int, Any, dict[str, str]]:
        """Handle POST /mcp JSON-RPC 2.0 request (single or batch)."""
        with self._lock:
            self._stats["requests"] += 1

        try:
            payload = json.loads((raw_body or b"").decode("utf-8"))
        except Exception as exc:
            return (
                400,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                {},
            )

        incoming_sid = self._header(headers, "Mcp-Session-Id")
        extra_headers: dict[str, str] = {}

        if isinstance(payload, list):
            if not payload:
                return (
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Empty batch"}},
                    {},
                )
            responses: list[dict[str, Any]] = []
            for item in payload:
                resp, sid_out = self._dispatch_single(item, incoming_sid)
                if sid_out:
                    incoming_sid = sid_out
                    extra_headers["Mcp-Session-Id"] = sid_out
                if resp is not None:
                    responses.append(resp)
            if not responses:
                return 202, None, extra_headers
            return 200, responses, extra_headers

        if not isinstance(payload, dict):
            return (
                400,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
                {},
            )

        resp, sid_out = self._dispatch_single(payload, incoming_sid)
        if sid_out:
            extra_headers["Mcp-Session-Id"] = sid_out
        if resp is None:
            return 202, None, extra_headers
        return 200, resp, extra_headers

    @staticmethod
    def _header(headers: Any, name: str) -> str:
        if headers is None:
            return ""
        if hasattr(headers, "get"):
            val = headers.get(name) or headers.get(name.lower()) or ""
            return str(val).strip()
        return ""

    def _dispatch_single(self, req: Any, session_id: str) -> tuple[dict[str, Any] | None, str]:
        if not isinstance(req, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, session_id

        req_id = req.get("id")
        is_notification = ("id" not in req)
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if method == "initialize":
            from .nano_guard import isolation_active

            # Never adopt a client-supplied session identifier. A role-created
            # transport remains restricted even after expiry or LRU eviction.
            restricted = isolation_active() or session_id.startswith("nano-")
            sid = ("nano-" if restricted else "mcp_") + uuid.uuid4().hex
            client_info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            with self._lock:
                self._mcp_sessions[sid] = {
                    "session_id": sid,
                    "nano_restricted": restricted,
                    "created_at": round(time.time(), 3),
                    "client_info": client_info,
                    "protocol_version": str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION),
                    "initialized": False,
                }
                self._mcp_sessions.move_to_end(sid)
                while len(self._mcp_sessions) > 256:
                    self._mcp_sessions.popitem(last=False)
            # Tag observable client@version on QuotaShield Harness Seismograph
            cname = str(client_info.get("name") or "").strip()
            cver = str(client_info.get("version") or "").strip()
            if cname:
                ctag = f"{cname}@{cver}" if cver else cname
                try:
                    self._get_quota_shield().register_client_harness(ctag, session_id=sid)
                except Exception:
                    pass
            result = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "chimera-omega-spine", "version": __version__},
                "instructions": (
                    "Pass explicit `repo` path on tool calls. Use `chimera_bootstrap` once per repo, "
                    "`chimera_surgical_bundle` for C#/Py/JS symbols, `chimera_xray_batch` for batched reads, "
                    "`chimera_atomic_patch` for syntax-gated edits, `chimera_commit_verify` for cached tests or parallel `jobs` DAG (`smart_digest` + 150ms orphan-pipe detach)."
                ),
            }
            return (None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}), sid

        if method == "notifications/initialized":
            if session_id:
                with self._lock:
                    if session_id in self._mcp_sessions:
                        self._mcp_sessions[session_id]["initialized"] = True
            return (None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}), session_id

        if method == "ping":
            return (None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}), session_id

        if method == "tools/list":
            return (None if is_notification else catalog_reply(req_id)), session_id

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            valid_names = {t["name"] for t in EAGER_SUPER_TOOLS}
            if tool_name not in valid_names:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
                }, session_id

            with self._lock:
                self._stats["tool_calls"] += 1
                transport = self._mcp_sessions.get(session_id)
                issued = session_id if transport and transport.get("nano_restricted") is False else ""
            try:
                if session_id.startswith("nano-"):
                    out = {"ok": False, "error": "nano_role_isolation", "written": []}
                else:
                    out = self._call_guarded(tool_name, tool_args, issued_session=issued)
                is_err = not bool(out.get("ok", True))
                if is_err:
                    with self._lock:
                        self._stats["tool_errors"] += 1
                res_obj = {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
                    "structuredContent": out,
                    "isError": is_err,
                }
            except Exception as exc:
                with self._lock:
                    self._stats["tool_errors"] += 1
                err_payload = {"ok": False, "tool": tool_name, "error": str(exc)}
                res_obj = {
                    "content": [{"type": "text", "text": json.dumps(err_payload, ensure_ascii=False)}],
                    "structuredContent": err_payload,
                    "isError": True,
                }
            return (None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": res_obj}), session_id

        if is_notification:
            return None, session_id

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }, session_id

    # --- Tool Implementations ---

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_guarded(name, args, issued_session="")

    def _call_guarded(self, name: str, args: dict[str, Any], *, issued_session: str) -> dict[str, Any]:
        from .nano_guard import tool_denied

        session = str((args or {}).get("conversation_id") or "").strip()
        if tool_denied(session, name, args or {}, issued_session=issued_session):
            return {"ok": False, "error": "nano_role_isolation", "written": []}
        dispatch: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "chimera_bootstrap": self._tool_bootstrap,
            "chimera_xray_batch": self._tool_xray_batch,
            "chimera_surgical_bundle": self._tool_surgical_bundle,
            "chimera_atomic_patch": self._tool_atomic_patch,
            "chimera_commit_verify": self._tool_commit_verify,
            "chimera_hive_cortex": self._tool_hive_cortex,
        }
        fn = dispatch.get(name)
        if fn is None:
            raise ValueError(f"Unknown tool: {name}")
        if name in ("chimera_atomic_patch", "chimera_commit_verify", "chimera_surgical_bundle",
                    "chimera_xray_batch") or (args or {}).get("action") == "agent_cycle":
            from .agent_cycle import observe
            return observe(self, name, fn, dict(args or {}))
        return fn(dict(args or {}))

    def _repo_repairs(self, repo, limit):
        browse = getattr(self.cortex, "repo_antibodies", None)
        return browse(repo, limit) if browse else []

    def _recent_capsules(self, repo: Path, limit: int):
        """Check a bounded set of current files. Historical DB paths are untrusted."""
        candidates = getattr(self.cortex, "recent_capsule_paths", None)
        if candidates is None:
            return []
        key = repo.as_posix()
        hashes = {}
        budget = 2 << 20
        for rel in candidates(key):
            try:
                raw = Path(rel)
                if raw.anchor or ".." in raw.parts or ":" in rel:
                    continue
                target, clean = _confine_path(repo, rel)
                if clean != rel or not target.is_file() or target.stat().st_size > budget:
                    continue
                with target.open("rb") as stream:
                    data = stream.read(budget + 1)
                budget -= len(data)
                if budget < 0:
                    break
                hashes[clean] = hashlib.sha256(data).hexdigest()
                # The first paths normally cover the entire preview. If some
                # were stale, keep looking and let the final query rank all hits.
                if len(hashes) == limit and limit < 12:
                    verified = self.cortex.recall_for_files(key, hashes, limit=limit)
                    if len(verified) >= limit:
                        return verified
                if len(hashes) >= 12:
                    break
            except (OSError, ValueError, RuntimeError):
                continue
        return self.cortex.recall_for_files(key, hashes, limit=limit) if hashes else []

    def _tool_bootstrap(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = last = time.perf_counter()
        timings: dict[str, float] = {}

        def mark(stage: str) -> None:
            nonlocal last
            now = time.perf_counter()
            timings[stage] = round((now - last) * 1000.0, 3)
            last = now

        repo = self._resolve_repo_for_call(args)
        nrepo = str(repo).replace("\\", "/")
        cid = str(args.get("conversation_id") or "").strip()
        if cid:
            self.sessions.register(cid, repo)

        tree = _repo_tree_preview(repo, max_entries=int(args.get("max_entries") or 40))
        if args.get("quick", os.getenv("CHIMERA_BOOTSTRAP_QUICK") == "1") is True:
            git = _fast_git_summary(repo, self.iron_cage, include_status=False)
            git.update(status_checked=False, dirty=None, dirty_count=None, modified=None)
            return dict(ok=True, repo=nrepo, runtime_source_dir=_RUNTIME_SOURCE_DIR, repo_tree=tree,
                        git=git, quick=True, deferred=["git_status", "memory", "leases", "primer", "quota"],
                        elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2))

        mark("resolve_tree")
        git_info = _cached_git_summary(repo, self.iron_cage)
        mark("git")
        leases = self.hive.list_leases(repo=repo)
        mark("leases")

        # Hash modified + touched files for instant fresh capsule recall
        candidate_files = list(git_info.get("modified") or [])[:8]
        if cid:
            for tf in self.sessions.get_touched_files(cid)[:8]:
                if tf not in candidate_files:
                    candidate_files.append(tf)
        file_hashes: dict[str, str] = {}
        for rel in candidate_files[:12]:
            fp = repo / rel
            if fp.is_file():
                sha = _sha256_file(fp)
                if sha:
                    file_hashes[rel] = sha

        mark("hash_files")
        capsules = self.cortex.recall_for_files(nrepo, file_hashes, limit=6) if file_hashes else []
        if not capsules:
            capsules = self._recent_capsules(repo, 3)
        mark("capsules")
        antibodies = self._repo_repairs(nrepo, 3)
        mark("repairs")
        blocking = self.precog.get_blocking_errors(cid, repo) if cid else []
        mark("precog")

        primer: dict[str, Any] = {}
        try:
            from ..platform.mnemosyne import get_mnemosyne_core
            mn = get_mnemosyne_core()
            mark("memory_init")
            # A repo basename is a poor global FTS query. Use the bounded
            # per-repo index at startup. Explicit raw_recall still ranks all hits.
            pr = mn.primer.prime(repo, cid=cid or "mcp-boot", include_raw_recall=False)
            mark("primer")
            primer = {
                "env": pr.get("env"),
                "docs": pr.get("docs") or [],
                "swarm_bulletin": pr.get("swarm_bulletin") or [],
                "raw_recall": [],
                "recall_mode": "recent_repo_tools",
                "active_workers": pr.get("active_workers") or 1,
                "pacing_warning": pr.get("pacing_warning") or "",
            }
            primer["raw_recall"] = mn.raw.recent_tool_previews(nrepo)
            mark("previews")
        except Exception:
            # A failed preview must not discard the environment and documents.
            mark("memory_error")

        quota_summary: dict[str, Any] = {}
        try:
            qs = self._get_quota_shield()
            qst = qs.status(cid=cid or None)
            quota_summary = {
                "posture": qst.get("posture", "GREEN"),
                "used_5h": qst.get("used_5h", 0.0),
                "cliff_budget": qst.get("cliff_budget", 4800.0),
                "pct_of_cliff": qst.get("pct_of_cliff", 0.0),
                "active_sessions_5m": qst.get("active_sessions_5m", 0),
                "recommended_max_workers": qst.get("recommended_max_workers", 3),
                "allow_new_worker_spawn": qst.get("allow_new_worker_spawn", True),
            }
        except Exception:
            quota_summary = {}
        mark("quota")
        elapsed_ms = (last - t0) * 1000.0

        return {
            "ok": True,
            "repo": nrepo,
            "runtime_source_dir": _RUNTIME_SOURCE_DIR,
            "repo_tree": tree,
            "git": git_info,
            "hive_leases": leases,
            "akashic_capsules": capsules,
            "immune_antibodies": antibodies,
            "precog_blocking": blocking,
            "primer": primer,
            "quota_radar": quota_summary,
            "elapsed_ms": round(elapsed_ms, 2),
            # Expose timings only over the startup target. No query or path values.
            **({"phase_ms": timings} if elapsed_ms >= 25 else {}),
        }

    def _note_csharp_activity(self, repo, paths):
        if os.getenv("CHIMERA_DOTNET_ACTIVITY_LEASE") != "1":
            return False
        session = getattr(self.iron_cage, "_dotnet_session", None)
        if session is None or not any(str(path).lower().endswith((".cs", ".csproj")) for path in paths):
            return False
        return session.note_csharp_activity(repo)

    def _tool_xray_batch(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        ops = args.get("ops")
        if not isinstance(ops, list) or not ops:
            raise ValueError("`ops` must be a non-empty array of probe objects")
        if len(ops) > 40:
            raise ValueError("`ops` exceeds maximum batch size of 40")

        bypass = bool(args.get("bypass_cache", False))
        # Source snapshots have explicit scope and lifetime. Never memoize the
        # operation (especially its token) in an outer request cache.
        if any(isinstance(op, dict) and str(op.get("op", "")).strip().lower() in
               {"source_facts", "nano_projection", "nano_zoom", "nano_test_zoom", "nano_diff_zoom"} for op in ops):
            bypass = True
        # Resolve verified session binding for Wave 7A bidirectional Read-Dedup
        explicit_cid = str(args.get("conversation_id") or "").strip()
        identified = explicit_cid and explicit_cid not in ("default", "mcp", "mcp-client")
        repo = None
        # The exact canonical name of an immutable snapshot is a label. No
        # other operation may rely on it as an authorization to read files.
        store = getattr(self, "_source_facts", None)
        if identified and store is not None and len(ops) == 1 and isinstance(ops[0], dict):
            frozen = dict(ops[0])
            if frozen.get("op") == "source_facts" and frozen.get("action") == "pinned":
                ops = [frozen]
                repo = store.pinned_root(args.get("repo"), explicit_cid, frozen.get("snapshot_id"))
        if repo is None:
            repo = self._resolve_repo_for_call(args)
        if identified:
            dedup_cid: str | None = explicit_cid
        else:
            dedup_cid = self.sessions.resolve_unambiguous_session_for_repo(repo)
        has_file_slice = any(
            isinstance(op, dict) and str(op.get("op") or "").strip().lower() == "file_slice"
            for op in ops
        )
        # Session slices use their own content proof. A pure slice batch needs
        # neither a preflight stat nor two additional reads to certify a TTL.
        if has_file_slice and dedup_cid and is_read_dedup_guard_enabled() and not bypass:
            if all(isinstance(op, dict) and op.get("op") == "file_slice" for op in ops):
                bypass = True
            else:
                for op in ops:
                    if isinstance(op, dict) and str(op.get("op", "")).strip().lower() == "file_slice":
                        try:
                            target, _ = _confine_path(repo, str(op.get("path") or ""))
                            if target.stat().st_size >= READ_DEDUP_MIN_BYTES:
                                bypass = True
                                break
                        except (ValueError, OSError, RuntimeError):
                            # batch_key rechecks rejected paths on every call.
                            continue

        from .source_revisions import batch_key

        # Capture once so speculation, singleflight and all symbols in the
        # batch refer to exactly the bytes from which the key was derived.
        snapshot = None
        source_fp = ""
        if any(isinstance(op, dict) and str(op.get("op", "")).strip().lower() == "surgical_bundle"
               for op in ops):
            from .csharp_xray import _get_repo_snapshot, code_tree_fingerprint

            snapshot = _get_repo_snapshot(repo)
            source_fp = code_tree_fingerprint(repo, snapshot=snapshot)
        proof = None if bypass else batch_key(repo, ops, _confine_path, _SKIP_DIRS, source_fp)
        read_proofs: dict[int, str] = {}
        # The shaper can drop or shorten individual rows. Keep tentative
        # source text local to this call and never attach it to a wire row.
        pending_deltas: dict[int, tuple[Path, str, int]] = {}
        if proof is not None:
            canon = json.dumps(ops, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            sf_suffix = f":cid={dedup_cid}" if (has_file_slice and dedup_cid) else ""
            sf_key = self.iron_cage.singleflight.make_key(repo, f"xray_batch:{canon}{sf_suffix}", proof)

        def _exec_batch() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            id_index: dict[str, int] = {}
            for idx, op_obj in enumerate(ops):
                if not isinstance(op_obj, dict):
                    out.append({"index": idx, "ok": False, "error": "invalid_op_object"})
                    continue
                resolved_obj = _resolve_xray_pipe_refs(op_obj, out, id_index)
                op_name = str(resolved_obj.get("op") or "").strip().lower()
                op_id = str(resolved_obj.get("id") or "").strip()
                try:
                    row = self._run_xray_op(
                        repo,
                        op_name,
                        resolved_obj,
                        idx,
                        prior_results=out,
                        id_index=id_index,
                        dedup_cid=dedup_cid,
                        snapshot=snapshot,
                        read_proofs=read_proofs,
                        pending_deltas=pending_deltas,
                    )
                    if op_id:
                        row["id"] = op_id
                        id_index[op_id] = idx
                    out.append(row)
                except Exception as exc:
                    err_row: dict[str, Any] = {"index": idx, "op": op_name, "ok": False, "error": str(exc)}
                    if op_id:
                        err_row["id"] = op_id
                        id_index[op_id] = idx
                    out.append(err_row)
            if self._on_activity is not None:
                try:
                    self._on_activity("agent.xray_batch", all(row.get("ok") is True for row in out), len(out))
                except Exception:
                    # A telemetry failure must not replay the completed batch.
                    pass
            # Do not publish a response under the pre-read key if an editor
            # changed an explicit input during the batch.
            if proof is not None and batch_key(repo, ops, _confine_path, _SKIP_DIRS, source_fp) == proof:
                self.iron_cage.singleflight.put(sf_key, out)
            return out

        if proof is None:
            results, mode = _exec_batch(), "executed"
        else:
            results, mode = self.iron_cage.singleflight.run_or_join(sf_key, _exec_batch, retain_result=False)
            if mode != "executed":
                # Git can change independently of the files in a mixed batch.
                for row in results:
                    if row.get("op") == "git_status":
                        row.update(_fast_git_summary(repo, self.iron_cage, include_status=True))
        resp_batch: dict[str, Any] = {
            "ok": True,
            "repo": str(repo).replace("\\", "/"),
            "count": len(results),
            "results": results,
            "singleflight_hit": mode != "executed",
            "singleflight_mode": mode,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        def activity_paths():
            for spec, row in zip(ops, results):
                if not row.get("ok"):
                    continue
                op = row.get("op")
                if op in ("file_slice", "outline", "file_hash"):
                    yield row.get("path") or row.get("rel_path")
                elif op == "regex_search":
                    yield spec.get("path")
                    for hit in row.get("hits") or ():
                        if isinstance(hit, dict):
                            yield hit.get("file")
                elif op == "surgical_bundle":
                    yield from _csharp_paths_from_bundle(row)

        if self._note_csharp_activity(repo, activity_paths()):
            resp_batch["compiler_activity"] = "renewed"

        # An explicit false opts out even on single-file calls.
        if (
            args.get("include_psychic_trailer", len(ops) == 1) is True
            and os.environ.get("CHIMERA_PSYCHIC_TRAILER", "1") != "0"
        ):
            rt = getattr(self, "_runtime_ref", None)
            hooks = self._probe_services(rt)
            if hooks is not None and hasattr(hooks, "build_psychic_trailer"):
                probe_files: list[str] = []
                for row in results:
                    if isinstance(row, dict) and row.get("ok"):
                        for k in ("rel_path", "path"):
                            v = str(row.get(k) or "").strip()
                            if v and v != "." and v not in probe_files:
                                probe_files.append(v)
                if probe_files:
                    try:
                        trailer = hooks.build_psychic_trailer(
                            str(repo).replace("\\", "/"),
                            probe_files[0],
                            cid=str(args.get("conversation_id") or ""),
                            exclude_paths=probe_files,
                        )
                        if trailer and trailer.get("hit"):
                            resp_batch["psychic_trailer"] = trailer
                    except Exception:
                        pass
        # Anti-Spill Wire-Shaper: prevent IDE spill-to-disk (steps/N/output.txt) forcing extra turns!
        if not bool(args.get("raw_unshaped", False)) and is_xray_antispill_enabled():
            explicit_cap = args.get("max_bytes")
            if explicit_cap is None:
                explicit_cap = args.get("max_response_bytes")
            if explicit_cap is not None:
                inline_cap = max(512, min(64_000, int(explicit_cap)))
            else:
                default_cap = default_xray_max_bytes()
                inline_cap = default_cap
                try:
                    qs_cap = int(self._get_quota_shield().recommended_spill_cap_bytes(str(args.get("conversation_id") or "") or None))
                    if qs_cap < default_cap:
                        inline_cap = min(default_cap, max(4096, qs_cap))
                except Exception:
                    pass

            cid_ov = str(args.get("conversation_id") or "mcp")
            resp_batch = _shape_xray_batch_response(
                resp_batch,
                max_inline_bytes=inline_cap,
                overflow_store_fn=lambda fj: self._capture_overflow_raw(repo, cid_ov, "chimera_xray_batch", fj),
            )

        # Wave 7A Read-Dedup: record proved inline complete `file_slice` ranges ONLY AFTER final shaping!
        if dedup_cid and is_read_dedup_guard_enabled():
            for row in resp_batch.get("results") or []:
                if not isinstance(row, dict):
                    continue
                if (
                    row.get("op") != "file_slice"
                    or row.get("ok") is not True
                    or row.get("truncated")
                    or row.get("omitted_for_wire_cap")
                    or row.get("dedup_cached_in_context")
                    or row.get("index") not in read_proofs
                ):
                    continue
                content_s = row.get("content")
                if not isinstance(content_s, str):
                    continue
                if row.get("delta_read"):
                    preview = pending_deltas.pop(row["index"], None)
                    if preview is not None and content_s == results[row["index"]].get("content"):
                        from .read_delta import shared_delta

                        original_path, new_text, _ = preview
                        shared_delta.record_snapshot(
                            dedup_cid, original_path, text=new_text,
                            start_line=row["start_line"], end_line=row["end_line"],
                        )
                    continue
                if "[trimmed;" in content_s or "[wire-shaped" in content_s or "...[ref=" in content_s:
                    continue
                try:
                    r_start = int(row.get("start_line") or 0)
                    r_end = int(row.get("end_line") or 0)
                    rel_p = str(row.get("path") or row.get("rel_path") or "").strip()
                    if r_start >= 1 and r_end >= r_start and rel_p:
                        t_p, _ = _confine_path(repo, rel_p)
                        if t_p.is_file():
                            st_f = os.stat(t_p)
                            self.read_dedup.record_range(
                                dedup_cid,
                                canonical_file_key(t_p),
                                st_f.st_mtime_ns,
                                st_f.st_size,
                                r_start,
                                r_end,
                                content_sha256=read_proofs[row["index"]],
                            )
                            # S10A Diff-Delta Read snapshot + Markov prewarm touch
                            if not row.get("delta_read"):
                                try:
                                    from .hyper_retrieval import get_hyper_retrieval_core
                                    hc = get_hyper_retrieval_core()
                                    if os.environ.get("CHIMERA_DIFF_DELTA_READ", "1") != "0":
                                        hc.delta_engine.record_snapshot(
                                            dedup_cid,
                                            t_p,
                                            text=content_s,
                                            start_line=r_start,
                                            end_line=r_end,
                                            mtime_ns=st_f.st_mtime_ns,
                                            size=st_f.st_size,
                                        )
                                    hc.prewarmer.record_touch(dedup_cid, repo, rel_p)
                                except Exception:
                                    pass
                except Exception:
                    continue
        # S10A Zero-JSON Sigil-Wire opt-in (`wire="sigil"` cuts 55-72% bytes losslessly)
        if str(args.get("wire") or "").strip().lower() == "sigil":
            try:
                from .hyper_retrieval import format_sigil_wire
                return format_sigil_wire(resp_batch)
            except Exception:
                pass
        return resp_batch

    def _run_xray_op(
        self,
        repo: Path,
        op_name: str,
        spec: dict[str, Any],
        idx: int,
        *,
        prior_results: list[dict[str, Any]] | None = None,
        id_index: dict[str, int] | None = None,
        dedup_cid: str | None = None,
        snapshot=None,
        read_proofs: dict[int, str] | None = None,
        pending_deltas: dict[int, tuple[Path, str, int]] | None = None,
    ) -> dict[str, Any]:
        if op_name == "source_facts":
            from ..platform.batch_policy import configured_mode
            if configured_mode() != "lab":
                return dict(index=idx, op=op_name, ok=False, error="source_facts_requires_lab")
            with self._lock:
                if self._source_facts is None:
                    from .source_facts import SourceFacts
                    self._source_facts = SourceFacts()
                store = self._source_facts
            result = store.query(repo, spec, scope=dedup_cid or "")
            return {"index": idx, "op": op_name, **result}

        if op_name in ("nano_test_zoom", "nano_diff_zoom"):
            from .nano_review import review

            target, _ = _confine_path(repo, str(spec.get("path") or ""))
            if not target.is_file():
                raise ValueError("expected a repository file")
            return review(target, op_name, index=idx, exit_code=spec.get("exit_code"),
                          offset=spec.get("offset"), raw_ref=spec.get("raw_ref"))

        if op_name in ("nano_projection", "nano_zoom"):
            from .nano_projection import project_file

            target, rel = _confine_path(repo, str(spec.get("path") or ""))
            # MCP carries the same view in text and structuredContent. A compact
            # default keeps both copies plus metadata within one small response.
            default_limit = 1250 if spec.get("detail") == "summary" else 4800
            focus = spec.get("focus", "")
            outline = spec.get("focus_outline", False)
            if type(outline) in (str, int):
                if focus != "":
                    raise ValueError("supply focus_outline as a name or use focus with true")
                focus, outline = outline, True
            view = project_file(
                target, focus=focus, limit=spec.get("limit", default_limit),
                offset=spec.get("offset", 0), expected=spec.get("sha256", ""),
                detail=spec.get("detail", "outline"), query=spec.get("query", ""),
                zoom=op_name == "nano_zoom", focus_outline=outline,
                section=spec.get("section"), where=spec.get("where", ""),
            )
            return {"index": idx, "op": op_name, "path": rel, "ok": True, **view}

        if op_name == "quick_bootstrap":
            result = self._tool_bootstrap(dict(repo=str(repo), quick=True, max_entries=spec.get("max_entries")))
            return {"index": idx, "op": op_name, **result}

        if op_name == "outline":
            target, rel = _confine_path(repo, str(spec.get("path") or ""))
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel}")
            # SINGULARITY Pha 2.1: Speculative Cache sub-1ms fast-path (SHA256-verified!)
            rt = getattr(self, "_runtime_ref", None)
            spec_cache = getattr(rt, "speculative_cache", None) if rt is not None else None
            if spec_cache is not None:
                try:
                    cached = spec_cache.get(spec_cache.make_file_key(repo, rel))
                    if isinstance(cached, dict) and isinstance(cached.get("outline"), dict):
                        cur_sha = _sha256_file(target)
                        if cur_sha and cur_sha == cached.get("file_sha256"):
                            self._record_speculative_hit(rt)
                            return {"index": idx, "op": "outline", "rel_path": rel, "speculative_hit": True, **cached["outline"]}
                except Exception:
                    pass
            _t_ol = time.perf_counter_ns()
            res = _call_outline_file(target)
            try:
                from .hotspot_recorder import get_hotspot_recorder
                from .native_xray import is_native_xray_disabled
                get_hotspot_recorder().record(
                    "xray.outline",
                    time.perf_counter_ns() - _t_ol,
                    sample={"rel_path": rel, "lang": res.get("lang", "")},
                    pure=True,
                    native_used=not is_native_xray_disabled(),
                )
            except Exception:
                pass
            if spec_cache is not None and isinstance(res, dict) and res.get("ok"):
                try:
                    cur_sha = _sha256_file(target)
                    syms_w = list(res.get("symbols") or [])
                    top_sym_w = str(syms_w[0].get("name") or target.stem) if syms_w and isinstance(syms_w[0], dict) else target.stem
                    spec_cache.put(
                        spec_cache.make_file_key(repo, rel),
                        {
                            "rel_path": rel,
                            "file_sha256": cur_sha,
                            "outline": res,
                            "top_symbol": top_sym_w,
                            "whisper": None,
                            "warmed_at": round(time.time(), 3),
                        },
                    )
                except Exception:
                    pass
            return {"index": idx, "op": "outline", "rel_path": rel, "speculative_hit": False, **res}

        if op_name == "ui_map":
            target, rel = _confine_path(repo, str(spec.get("path") or ""))
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel}")
            query_str = str(spec.get("query") or spec.get("pattern") or "").strip()
            q_rx = re.compile(query_str, re.IGNORECASE) if query_str else None
            max_items = max(10, min(120, int(spec.get("max_items") or 60)))
            fn_rx = re.compile(
                r"^(?:export\s+)?(?:async\s+)?(?:function\s+([A-Za-z_$][A-Za-z0-9_$]*)|"
                r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>|"
                r"class\s+([A-Za-z_$][A-Za-z0-9_$]*))"
            )
            css_rx = re.compile(r"^\s*([.#@][A-Za-z0-9_.-][^{/\r\n]{1,70})\s*\{")
            dom_rx = re.compile(r"""(?:id|data-tab|data-panel|data-section|data-view)=["']([A-Za-z0-9_.:-]{2,64})["']""")
            banner_rx = re.compile(r"^\s*(?://|/\*)\s*[-=*#]{3,}\s*(.{3,80})")
            functions: list[dict[str, Any]] = []
            css_blocks: list[dict[str, Any]] = []
            dom_landmarks: list[dict[str, Any]] = []
            banners: list[dict[str, Any]] = []
            total_lines = 0
            with target.open("r", encoding="utf-8", errors="replace", newline=None) as fh:
                for lno, raw_line in enumerate(fh, start=1):
                    total_lines = lno
                    s = raw_line.strip()
                    if not s:
                        continue
                    if q_rx is not None and not q_rx.search(s):
                        continue
                    mb = banner_rx.match(raw_line)
                    if mb and len(banners) < max_items:
                        banners.append({"line": lno, "label": mb.group(1).strip(" -*=/")[:80]})
                    mf = fn_rx.match(s)
                    if mf and len(functions) < max_items:
                        name = mf.group(1) or mf.group(2) or mf.group(3)
                        functions.append({"line": lno, "name": name, "sig": s[:110]})
                    mc = css_rx.match(raw_line)
                    if mc and len(css_blocks) < max_items:
                        css_blocks.append({"line": lno, "selector": mc.group(1).strip()[:72]})
                    if len(dom_landmarks) < max_items and ("id=" in s or "data-" in s):
                        for md in dom_rx.finditer(s):
                            dom_landmarks.append({"line": lno, "attr": md.group(0)[:72]})
                            if len(dom_landmarks) >= max_items:
                                break
            return {
                "index": idx,
                "op": "ui_map",
                "ok": True,
                "path": rel,
                "total_lines": total_lines,
                "query": query_str or None,
                "banners": banners[:25],
                "functions": functions[:40],
                "css_blocks": css_blocks[:35],
                "dom_landmarks": dom_landmarks[:40],
            }

        if op_name == "list_files":
            base, rel_base = _confine_path(repo, str(spec.get("path") or "."))
            pattern = str(spec.get("glob") or "*")
            max_files = max(1, min(500, int(spec.get("max_files") or 100)))
            # A mounted mirror can lag disk. Use it only for explicit snapshot reads.
            try:
                from ..platform.vram_live_twin import get_vram_live_twin
                twin_lf = get_vram_live_twin()
                if spec.get("allow_snapshot") and twin_lf.is_mounted_for(repo):
                    l0_files = twin_lf.list_files(glob_pat=pattern, prefix="" if rel_base == "." else rel_base)
                    if l0_files is not None:
                        trunc_l0 = len(l0_files) > max_files
                        return {
                            "index": idx,
                            "op": "list_files",
                            "ok": True,
                            "path": rel_base,
                            "count": min(len(l0_files), max_files),
                            "truncated": trunc_l0,
                            "l0_backend": twin_lf._backend,
                            "files": l0_files[:max_files],
                        }
            except Exception:
                pass
            found: list[str] = []
            truncated = False
            if base.is_dir():
                for root, dirs, files in os.walk(base):
                    dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                    for fn in sorted(files):
                        fp = Path(root) / fn
                        rel = fp.relative_to(repo).as_posix()
                        if fnmatch.fnmatch(fn, pattern) or fnmatch.fnmatch(rel, pattern):
                            found.append(rel)
                            if len(found) >= max_files:
                                truncated = True
                                break
                    if truncated:
                        break
            return {
                "index": idx,
                "op": "list_files",
                "ok": True,
                "path": rel_base,
                "count": len(found),
                "truncated": truncated,
                "files": found,
            }

        if op_name == "regex_search":
            pat_str = str(spec.get("pattern") or "")
            if not pat_str:
                raise ValueError("regex_search requires `pattern`")
            ignore_case = bool(spec.get("ignore_case", False))
            base, rel_base_rx = _confine_path(repo, str(spec.get("path") or "."))
            glob_pat = str(spec.get("glob") or "*")
            max_hits = max(1, min(200, int(spec.get("max_hits") or 50)))
            _t_rx = time.perf_counter_ns()
            out_rx: dict[str, Any] | None = None
            twin_loader = None
            # S10B L0 VRAM Live Twin fast path for plain literal repo searches (0 B SSD read!)
            if (spec.get("allow_snapshot") and glob_pat == "*" and len(pat_str) >= 3
                    and not any(ch in pat_str for ch in r"^$.*+?()[]{}|\\")):
                try:
                    from ..platform.vram_live_twin import get_vram_live_twin
                    twin_rx = get_vram_live_twin()
                    if twin_rx.is_mounted_for(repo):
                        twin_loader = twin_rx.read_file_text
                        out_rx = twin_rx.search_literal(
                            pat_str,
                            path_prefix="" if rel_base_rx == "." else rel_base_rx,
                            ignore_case=ignore_case,
                            max_hits=max_hits,
                        )
                except Exception:
                    out_rx = None
            if out_rx is None:
                from .native_xray import is_native_xray_disabled, regex_search_dir
                out_rx = regex_search_dir(
                    repo,
                    base,
                    pat_str,
                    ignore_case=ignore_case,
                    glob_pat=glob_pat,
                    max_hits=max_hits,
                )
            else:
                def is_native_xray_disabled() -> bool:  # type: ignore[misc]
                    return False
            # S10A Speculative Grep-Slice Fusion: attach +/-context lines when hit_count <= 4 (opt-in/env default ON)
            if (
                bool(spec.get("fuse_context", False))
                or (
                    os.environ.get("CHIMERA_GREP_SLICE_FUSION", "1") != "0"
                    and spec.get("fuse_context") is not False
                    and 1 <= int(out_rx.get("hit_count") or 0) <= 4
                    and bool(spec.get("context_lines"))
                )
            ):
                try:
                    from .hyper_retrieval import enrich_grep_slice_fusion
                    ctx_n = max(1, min(10, int(spec.get("context_lines") or 4)))
                    out_rx = enrich_grep_slice_fusion(repo, out_rx, max_fuse_hits=5, context_lines=ctx_n, text_loader=twin_loader)
                except Exception:
                    pass
            try:
                from .hotspot_recorder import get_hotspot_recorder
                get_hotspot_recorder().record(
                    "xray.regex_search",
                    time.perf_counter_ns() - _t_rx,
                    sample={"pattern": pat_str, "glob": glob_pat, "ignore_case": ignore_case, "max_hits": max_hits},
                    pure=True,
                    native_used=not is_native_xray_disabled(),
                )
            except Exception:
                pass
            return {"index": idx, "op": "regex_search", **out_rx}

        if op_name == "file_slice":
            target, rel = _confine_path(repo, str(spec.get("path") or ""))
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel}")
            start = max(1, int(spec.get("start_line") or 1))
            end = max(start, int(spec.get("end_line") or (start + 119)))
            sliced: list[str] = []
            total_lines = 0
            slice_bytes = 0
            l0_used = ""
            anchored = spec.get("anchors") is True
            l0_txt = None
            if spec.get("allow_snapshot") and not anchored:
                try:
                    from ..platform.vram_live_twin import get_vram_live_twin
                    twin_fs = get_vram_live_twin()
                    if twin_fs.is_mounted_for(repo):
                        l0_txt = twin_fs.read_file_text(rel)
                        if l0_txt is not None:
                            l0_used = twin_fs._backend
                except Exception:
                    l0_txt = None

            hasher = None
            if l0_txt is not None:
                all_lns = l0_txt.splitlines()
                total_lines = len(all_lns)
                sliced = all_lns[start - 1:end]
            else:
                if anchored or (dedup_cid and is_read_dedup_guard_enabled()):
                    hasher = hashlib.sha256()
                sliced, total_lines, slice_bytes = _slice_bytes(target, start, end, hasher, strict=anchored)
                if anchored:
                    # Decorated lines must never seed plain-text delta or dedup caches.
                    content = "\n".join(f"{_line_anchor(i, line)}|{line}" for i, line in enumerate(sliced, start))
                    return dict(index=idx, op=op_name, ok=True, path=rel, start_line=start,
                                end_line=min(total_lines, end), total_lines=total_lines,
                                base_sha256=hasher.hexdigest(), anchors=True, content=content)
                if read_proofs is not None and hasher is not None:
                    read_proofs[idx] = hasher.hexdigest()
            end_clamped = min(total_lines, end)
            # Wave 7A Read-Dedup: return compact stub if unchanged & subsumed in same session (>= 1,500 B), unless force=true
            if (
                dedup_cid
                and hasher is not None
                and not bool(spec.get("force", False))
                and end_clamped >= start
                and slice_bytes >= READ_DEDUP_MIN_BYTES
            ):
                try:
                    st_f = os.stat(target)
                    subsumed = self.read_dedup.find_subsuming_range(
                        dedup_cid,
                        canonical_file_key(target),
                        st_f.st_mtime_ns,
                        st_f.st_size,
                        start,
                        end_clamped,
                        content_sha256=hasher.hexdigest(),
                    )
                    if subsumed is not None:
                        est_tok = self._get_quota_shield().estimate_billed_tokens(
                            uncached_tokens=max(1, int(round(slice_bytes / 4.0))),
                        )
                        self.read_dedup.record_xray_stub(est_tok)
                        return {
                            "index": idx,
                            "op": "file_slice",
                            "ok": True,
                            "path": rel,
                            "start_line": start,
                            "end_line": end_clamped,
                            "total_lines": total_lines,
                            "dedup_cached_in_context": True,
                            "covered_range": [subsumed[0], subsumed[1]],
                            "est_billed_saved": est_tok,
                            "note": (
                                f"Unchanged {rel} L{start}-{end_clamped} already in session context "
                                f"(L{subsumed[0]}-{subsumed[1]}); pass force=true to re-fetch."
                            ),
                        }
                    # S10A Diff-Delta Read Engine: if file was edited slightly since last read, emit compact unified diff!
                    if (os.environ.get("CHIMERA_DIFF_DELTA_READ", "1") != "0"
                            and pending_deltas is not None
                            and slice_bytes + sum(t[2] for t in pending_deltas.values()) <= 512 * 1024):
                        from .read_delta import shared_delta

                        new_text = "\n".join(sliced)
                        delta = shared_delta.compute_delta(
                            dedup_cid,
                            target,
                            new_text=new_text,
                            start_line=start,
                            end_line=end_clamped,
                            rel_path=rel,
                            refresh=False,
                        )
                        if delta is not None:
                            if delta["delta_mode"] == "unified_diff":
                                pending_deltas[idx] = (target, new_text, slice_bytes)
                            return {
                                "index": idx,
                                "op": "file_slice",
                                "ok": True,
                                "path": rel,
                                "start_line": start,
                                "end_line": end_clamped,
                                "total_lines": total_lines,
                                "delta_read": True,
                                "delta_mode": delta["delta_mode"],
                                "raw_bytes": delta["raw_bytes"],
                                "delta_bytes": delta["delta_bytes"],
                                "saved_pct": delta["saved_pct"],
                                "hunks": delta["hunks"],
                                "content": delta["content"],
                            }
                except OSError:
                    pass
            res_fs: dict[str, Any] = {
                "index": idx,
                "op": "file_slice",
                "ok": True,
                "path": rel,
                "start_line": start,
                "end_line": end_clamped,
                "total_lines": total_lines,
                "content": "\n".join(sliced),
            }
            if l0_used:
                res_fs["l0_backend"] = l0_used
            return res_fs

        if op_name == "skeleton_focus":
            target, rel = _confine_path(repo, str(spec.get("path") or ""))
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel}")
            from .hyper_retrieval import build_ast_skeleton_focus
            l0_src = None
            try:
                from ..platform.vram_live_twin import get_vram_live_twin
                twin_sk = get_vram_live_twin()
                if twin_sk.is_mounted_for(repo):
                    l0_src = twin_sk.read_file_text(rel)
            except Exception:
                pass
            sk = build_ast_skeleton_focus(
                target,
                rel_path=rel,
                focus_symbols=list(spec.get("focus_symbols") or spec.get("symbols") or []),
                max_bytes=int(spec.get("max_bytes") or 7200),
                source_text=l0_src,
            )
            return {"index": idx, "op": "skeleton_focus", **sk}

        if op_name == "json_query":
            target, rel = _confine_path(repo, str(spec.get("path") or ""))
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel}")
            from .hyper_retrieval import query_json_path
            jq = query_json_path(target, str(spec.get("query") or ""), max_bytes=int(spec.get("max_bytes") or 2400))
            jq["path"] = rel
            return {"index": idx, "op": "json_query", **jq}

        if op_name == "ast_diff":
            from .hyper_retrieval import ast_git_diff
            rp_d = str(spec.get("path") or "").strip() or None
            return {"index": idx, "op": "ast_diff", **ast_git_diff(repo, rel_path=rp_d)}

        if op_name == "semantic_search":
            from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
            fab = get_mesh_retrieval_fabric()
            if fab.l1._stats["chunks_indexed"] == 0:
                fab.l1.index_repo(repo)
            q_s = str(spec.get("query") or spec.get("pattern") or "")
            return {
                "index": idx,
                "op": "semantic_search",
                **fab.l1.search(q_s, top_k=int(spec.get("top_k") or 5), include_callgraph=bool(spec.get("include_callgraph", True))),
            }

        if op_name == "l2_recall":
            from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
            q_l2 = str(spec.get("query") or spec.get("pattern") or "")
            return {
                "index": idx,
                "op": "l2_recall",
                **get_mesh_retrieval_fabric().l2_query_federated(
                    q_l2,
                    scope=str(spec.get("scope") or "all"),
                    limit=int(spec.get("limit") or 6),
                ),
            }

        if op_name in ("git_log", "git_diff_stat"):
            # Fixed argv only; no revisions, paths or formatting from the caller.
            limit = min(50, max(1, int(spec.get("limit", 10))))
            git = ["git", "--no-optional-locks", "--no-pager"]
            if op_name == "git_log":
                git += ["log", "--no-show-signature", "-z", f"-{limit + 1}",
                        "--format=%H%x00%ct%x00%s", "--", "."]
            else:
                git += ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                        "--relative", "--numstat", "-z"]
                if spec.get("staged") is True:
                    git.append("--cached")
                git += ["--", "."]
            run = self.iron_cage.spawn_caged(git, cwd=repo, timeout_s=5.0, use_singleflight=False)
            if not run.get("ok") or run.get("exit_code") != 0:
                return dict(index=idx, op=op_name, ok=False, error="git_failed", exit_code=run.get("exit_code"))
            raw_out = run.get("stdout") or ""
            partial = False
            if op_name == "git_diff_stat":
                partial = bool(run.get("truncated"))
                if raw_out and not raw_out.endswith("\0"):
                    partial = True
                    raw_out = raw_out.rsplit("\0", 1)[0] + "\0" if "\0" in raw_out else ""
            data = raw_out.removesuffix("\0")
            fields = data.split("\0") if data else []
            rows = []
            if op_name == "git_log":
                if len(fields) % 3:
                    raise ValueError("Incomplete git log record")
                for i in range(0, min(len(fields), 3 * limit), 3):
                    rows.append(dict(sha=fields[i], timestamp=int(fields[i+1]), subject=fields[i+2][:320]))
                count = len(fields) // 3
            else:
                parsed_rows = []
                i = 0
                n_fields = len(fields)
                while i < n_fields:
                    record = fields[i]
                    i += 1
                    parts = record.split("\t", 2)
                    if len(parts) != 3:
                        continue
                    added, deleted, name = parts
                    if any(value != "-" and not value.isdigit() for value in (added, deleted)):
                        continue
                    if not name:
                        # `git diff --numstat -z` rename/copy emits `added\tdeleted\t\0old\0new\0`.
                        if i + 1 < n_fields:
                            old_name, new_name = fields[i], fields[i + 1]
                            i += 2
                            name = f"{old_name} -> {new_name}" if old_name and new_name else (new_name or old_name)
                        else:
                            partial = True
                            break
                    if not name:
                        continue
                    try:
                        parsed_rows.append(dict(path=name, added=None if added == "-" else int(added),
                                                deleted=None if deleted == "-" else int(deleted)))
                    except ValueError:
                        # Some Unicode digits and overlong digit strings cannot be parsed by int().
                        continue
                count = len(parsed_rows)
                rows = parsed_rows[:limit]
            return dict(index=idx, op=op_name, ok=True, rows=rows, count=len(rows),
                        truncated=bool(partial or count > limit))

        if op_name == "git_status":
            return {"index": idx, "op": "git_status", "ok": True, **_fast_git_summary(repo, self.iron_cage, include_status=True)}

        if op_name == "surgical_bundle":
            symbol = str(spec.get("symbol") or "").strip()
            if not symbol:
                raise ValueError("surgical_bundle op requires `symbol`")
            hops = max(1, min(4, int(spec.get("hops") or 2)))
            max_bytes = max(512, min(65536, int(spec.get("max_bytes") or default_xray_max_bytes())))
            bundle = _call_surgical_bundle(repo, symbol, hops=hops, max_bytes=max_bytes, snapshot=snapshot)
            row_b = {"index": idx, "op": "surgical_bundle", **bundle}
            return _enforce_surgical_bundle_cap(row_b, max_bytes)

        if op_name in ("file_hash", "sha256"):
            paths = spec.get("paths") or ([spec.get("path")] if spec.get("path") else [])
            if not isinstance(paths, list) or not paths:
                raise ValueError("file_hash op requires `paths` or `path`")
            _t_fh = time.perf_counter_ns()
            confined = [_confine_path(repo, str(raw)) for raw in paths[:64]]
            from .native_xray import is_native_xray_disabled, sha256_batch
            batch_res = sha256_batch([t for t, _ in confined])
            hashes: dict[str, Any] = {}
            for (_, rel), (dig, sz) in zip(confined, batch_res):
                if sz >= 0 and dig:
                    hashes[rel] = {"sha256": dig, "bytes": sz}
                else:
                    hashes[rel] = {"exists": False}
            try:
                from .hotspot_recorder import get_hotspot_recorder
                get_hotspot_recorder().record(
                    "xray.file_hash",
                    time.perf_counter_ns() - _t_fh,
                    sample={"count": len(confined)},
                    pure=True,
                    native_used=not is_native_xray_disabled(),
                )
            except Exception:
                pass
            return {"index": idx, "op": "file_hash", "ok": True, "count": len(hashes), "hashes": hashes}

        if op_name in ("win_probe", "sys_probe"):
            from ..platform.mnemosyne import audit_system_entropy
            return {"index": idx, "op": "win_probe", **audit_system_entropy()}

        if op_name in ("raw_recall", "mnemosyne_recall"):
            from ..platform.mnemosyne import get_mnemosyne_core
            res = get_mnemosyne_core().dispatch(
                "raw_recall",
                query=str(spec.get("query") or ""),
                repo=str(repo).replace("\\", "/"),
                top_k=int(spec.get("top_k") or 6),
                causal_hops=int(spec.get("causal_hops") if spec.get("causal_hops") is not None else 1),
            )
            return {"index": idx, "op": "raw_recall", **res}

        if op_name in ("doc_page", "pdf_page"):
            from ..platform.mnemosyne import get_mnemosyne_core
            target, rel = _confine_path(repo, str(spec.get("path") or spec.get("rel_path") or ""))
            res = get_mnemosyne_core().dispatch("doc_page", repo=str(repo), rel_path=rel, page=int(spec.get("page") or 1))
            return {"index": idx, "op": "doc_page", **res}

        if op_name == "slice_hits":
            prior = _lookup_prior_op(spec.get("from"), prior_results or [], id_index or {})
            if prior is None:
                raise ValueError("slice_hits requires a preceding op or valid `from` reference")
            raw_hits = prior.get("hits") if isinstance(prior.get("hits"), list) else []
            ctx_lines = max(2, min(60, int(spec.get("context_lines") or 20)))
            max_hits = max(1, min(12, int(spec.get("max_hits") or 5)))
            default_cap = 5500
            try:
                default_cap = min(default_cap, int(self._get_quota_shield().recommended_spill_cap_bytes()))
            except Exception:
                pass
            max_chars = max(400, min(16000, int(spec.get("max_total_chars") or default_cap)))

            # Group & merge overlapping line windows per file
            per_file: dict[str, list[tuple[int, int, int]]] = {}
            for h in raw_hits[: max_hits * 3]:
                if not isinstance(h, dict):
                    continue
                f_rel = str(h.get("file") or "").strip()
                lno = int(h.get("line") or 0)
                if not f_rel or lno <= 0:
                    continue
                per_file.setdefault(f_rel, []).append((max(1, lno - ctx_lines), lno + ctx_lines, lno))

            merged_jobs: list[tuple[str, int, int, list[int]]] = []
            for f_rel, intervals in per_file.items():
                intervals.sort(key=lambda x: x[0])
                cur_s, cur_e, cur_lines = intervals[0][0], intervals[0][1], [intervals[0][2]]
                for ns, ne, nl in intervals[1:]:
                    if ns <= cur_e + 3:
                        cur_e = max(cur_e, ne)
                        cur_lines.append(nl)
                    else:
                        merged_jobs.append((f_rel, cur_s, cur_e, cur_lines))
                        cur_s, cur_e, cur_lines = ns, ne, [nl]
                merged_jobs.append((f_rel, cur_s, cur_e, cur_lines))

            slices_out: list[dict[str, Any]] = []
            used_chars = 0
            for f_rel, start_l, end_l, hit_lines in merged_jobs[:max_hits]:
                if used_chars >= max_chars:
                    break
                try:
                    target, clean_rel = _confine_path(repo, f_rel)
                except Exception:
                    continue
                if not target.is_file():
                    continue
                buf: list[str] = []
                total_l = 0
                hit_set = set(hit_lines)
                try:
                    with target.open("r", encoding="utf-8", errors="replace", newline=None) as fh:
                        for cur_no, raw_line in enumerate(fh, start=1):
                            total_l = cur_no
                            if start_l <= cur_no <= end_l:
                                mark = ">>>" if cur_no in hit_set else "   "
                                buf.append(f"{mark} {cur_no:4d}: {raw_line.rstrip(chr(13) + chr(10))[:200]}")
                except OSError:
                    continue
                txt = "\n".join(buf)
                rem = max_chars - used_chars
                if len(txt) > rem:
                    if rem < 120:
                        break
                    txt = txt[: rem - 16] + "\n... [truncated]"
                used_chars += len(txt)
                slices_out.append({
                    "path": clean_rel,
                    "start_line": start_l,
                    "end_line": min(total_l, end_l),
                    "total_lines": total_l,
                    "hit_lines": hit_lines[:8],
                    "content": txt,
                })
            return {
                "index": idx,
                "op": "slice_hits",
                "ok": True,
                "from_op": prior.get("id") or prior.get("index"),
                "slice_count": len(slices_out),
                "total_chars": used_chars,
                "slices": slices_out,
            }

        if op_name == "related_tests":
            src_files: list[str] = []
            if isinstance(spec.get("files"), list):
                src_files = [str(f) for f in spec["files"] if f]
            elif spec.get("path"):
                src_files = [str(spec["path"])]
            else:
                prior = _lookup_prior_op(spec.get("from"), prior_results or [], id_index or {})
                src_files = _extract_rel_files_from_prior(prior)
            max_f = max(1, min(10, int(spec.get("max_files") or 4)))
            inc_outline = bool(spec.get("include_outline", True))
            tests_found = _find_related_tests_for_files(repo, src_files, max_files=max_f)
            entries: list[dict[str, Any]] = []
            for trel in tests_found:
                row_t: dict[str, Any] = {"path": trel}
                if inc_outline:
                    try:
                        ol = _call_outline_file(repo / trel)
                        syms = list(ol.get("symbols") or [])[:16]
                        row_t["lines"] = int(ol.get("lines") or 0)
                        row_t["symbols"] = [f"{s.get('name')}@L{s.get('start_line')}" for s in syms if s.get("name")]
                    except Exception:
                        pass
                entries.append(row_t)
            return {
                "index": idx,
                "op": "related_tests",
                "ok": True,
                "source_files": src_files[:8],
                "count": len(entries),
                "tests": entries,
            }

        if op_name == "outline_from":
            prior = _lookup_prior_op(spec.get("from"), prior_results or [], id_index or {})
            if prior is None:
                raise ValueError("outline_from requires a preceding op or valid `from` reference")
            cand_files = _extract_rel_files_from_prior(prior)
            max_f = max(1, min(8, int(spec.get("max_files") or 4)))
            outlines: list[dict[str, Any]] = []
            for rel_f in cand_files[:max_f]:
                try:
                    target, clean_rel = _confine_path(repo, rel_f)
                    if not target.is_file():
                        continue
                    ol = _call_outline_file(target)
                    syms = list(ol.get("symbols") or [])[:24]
                    outlines.append({
                        "path": clean_rel,
                        "lines": int(ol.get("lines") or 0),
                        "lang": ol.get("lang", ""),
                        "symbol_count": len(ol.get("symbols") or []),
                        "symbols": [
                            {"name": s.get("name"), "kind": s.get("kind"), "start_line": s.get("start_line"), "end_line": s.get("end_line")}
                            for s in syms
                        ],
                    })
                except Exception:
                    continue
            return {
                "index": idx,
                "op": "outline_from",
                "ok": True,
                "from_op": prior.get("id") or prior.get("index"),
                "count": len(outlines),
                "outlines": outlines,
            }

        if op_name in ("watch_until", "remote_xray"):
            from ..platform.agent_probe import get_default_agent_bus
            _, res = get_default_agent_bus().probe._exec_one(idx, spec, repo)
            return {"index": idx, **res}

        if op_name in ("sqlite_ro", "sqlite", "sql"):
            raw_db = str(spec.get("db") or spec.get("path") or "").strip()
            if not raw_db:
                raise ValueError("sqlite_ro requires `db` or `path`")
            _, clean_rel = _confine_path(repo, raw_db)
            from ..platform.agent_probe import get_default_agent_bus

            clean_spec = {k: v for k, v in spec.items() if k != "path"}
            clean_spec["db"] = clean_rel
            res = get_default_agent_bus().probe._op_sqlite_ro(clean_spec, repo, confine_to_base=True)
            if res.get("ok"):
                res["db"] = clean_rel
            return {"index": idx, "op": op_name, **res}

        if op_name in ("tala_delta_slice", "delta_slice"):
            raw_p = str(spec.get("path") or "").strip()
            if not raw_p:
                raise ValueError("tala_delta_slice requires `path`")
            _, clean_rel = _confine_path(repo, raw_p)
            from ..platform.agent_probe import get_default_agent_bus

            clean_spec = {**spec, "path": clean_rel}
            res = get_default_agent_bus().probe._op_delta_slice(clean_spec, repo, confine_to_base=True)
            return {"index": idx, "op": op_name, **res}

        if op_name in ("smart_digest", "digest"):
            raw_p = str(spec.get("path") or "").strip()
            if not raw_p:
                raise ValueError("smart_digest requires `path`")
            _, clean_rel = _confine_path(repo, raw_p)
            from ..platform.spine_client import smart_digest_file

            cap_b = max(1024, min(32768, int(spec.get("max_bytes") or 8800)))
            res = smart_digest_file(repo, clean_rel, max_bytes=cap_b)
            return {"index": idx, "op": "smart_digest", **res}

        if op_name == "spine_batch":
            sub_ops = spec.get("ops")
            if not isinstance(sub_ops, list) or not sub_ops:
                raise ValueError("spine_batch requires non-empty `ops` list")
            _allowed_ro = {"stat", "list_files", "fd", "read_slice", "file_slice", "slice", "search", "rg", "grep", "outline", "smart_digest", "digest", "hash", "sha256"}
            safe_ops = [o for o in sub_ops if isinstance(o, dict) and str(o.get("op") or "").lower() in _allowed_ro]
            if len(safe_ops) != len(sub_ops):
                return {"index": idx, "op": "spine_batch", "ok": False, "error": "readonly_spine_ops_only"}
            from ..platform.spine_client import spine_batch as _run_spine_batch

            cap_b = max(1024, min(65536, int(spec.get("max_bytes") or 8800)))
            res = _run_spine_batch(repo, safe_ops, max_bytes=cap_b)
            if not isinstance(res, dict):
                return {"index": idx, "op": "spine_batch", "ok": False, "error": "native_spine_unavailable"}
            return {"index": idx, "op": "spine_batch", **res}

        if op_name in ("spine_savings", "spine_status"):
            from ..platform.spine_client import spine_savings as _get_spine_savings

            res = _get_spine_savings()
            if not isinstance(res, dict):
                return {"index": idx, "op": op_name, "ok": False, "error": "native_spine_unavailable"}
            return {"index": idx, "op": op_name, **res}

        if op_name in ("cas_query", "cas_teleport"):
            from ..platform.cas_teleport import query_cas_artifact

            res = query_cas_artifact(
                ref=(str(spec["ref"]) if spec.get("ref") is not None else None),
                path=(str(spec["path"]) if spec.get("path") is not None else None),
                sha256=(str(spec["sha256"]) if spec.get("sha256") is not None else None),
                query=(str(spec["query"]) if spec.get("query") is not None else None),
                find=(str(spec["find"]) if spec.get("find") is not None else None),
                start_line=(int(spec["start_line"]) if spec.get("start_line") is not None else None),
                end_line=(int(spec["end_line"]) if spec.get("end_line") is not None else None),
                max_bytes=int(spec.get("max_bytes") or 2400),
                top_k=int(spec.get("top_k") or 5),
                repo=repo,
                runtime_ref=getattr(self, "_runtime_ref", None),
            )
            return {"index": idx, "op": "cas_query", **res}

        raise ValueError(f"Unsupported xray op: {op_name}")

    def _tool_surgical_bundle(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        repo = self._resolve_repo_for_call(args)
        symbol = str(args.get("symbol") or "").strip()
        if not symbol:
            raise ValueError("`symbol` is required")
        hops = max(1, min(4, int(args.get("hops") or 2)))
        explicit_sb_cap = args.get("max_bytes")
        max_bytes = (
            max(512, min(65536, int(explicit_sb_cap)))
            if explicit_sb_cap is not None
            else default_xray_max_bytes()
        )
        cid_sb = str(args.get("conversation_id") or "mcp")
        apply_sb_cap = not bool(args.get("raw_unshaped", False)) and (
            explicit_sb_cap is not None or is_xray_antispill_enabled()
        )

        # The Git index and repository directory alone miss nested editor
        # writes. Speculation and singleflight must agree on the source tree.
        from .csharp_xray import _get_repo_snapshot, code_tree_fingerprint

        snapshot = _get_repo_snapshot(repo)
        source_fp = code_tree_fingerprint(repo, snapshot=snapshot)
        rt = getattr(self, "_runtime_ref", None)
        spec_cache = getattr(rt, "speculative_cache", None) if rt is not None else None
        if spec_cache is not None and hops == 2:
            try:
                cached = spec_cache.get(spec_cache.make_symbol_key(repo, symbol))
                if (
                    isinstance(cached, dict)
                    and cached.get("source_fp") == source_fp
                    and isinstance(cached.get("bundle"), dict)
                    and cached["bundle"].get("ok")
                    and not cached["bundle"].get("truncated")
                    and cached["bundle"].get("bytes", 0) <= max_bytes
                    and not any(
                        d.get("body", "").endswith("// ... (truncated)")
                        for d in cached["bundle"].get("definitions", ())
                    )
                ):
                    out_spec = dict(cached["bundle"])
                    out_spec["repo"] = str(repo).replace("\\", "/")
                    out_spec["speculative_hit"] = True
                    out_spec["singleflight_hit"] = True
                    out_spec["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                    self._record_speculative_hit(rt)
                    if self._note_csharp_activity(repo, _csharp_paths_from_bundle(out_spec)):
                        out_spec["compiler_activity"] = "renewed"
                    if apply_sb_cap:
                        out_spec = _enforce_surgical_bundle_cap(
                            out_spec,
                            max_bytes,
                            overflow_store_fn=lambda fj: self._capture_overflow_raw(repo, cid_sb, "chimera_surgical_bundle", fj),
                        )
                    return out_spec
            except Exception:
                pass

        fp = compute_workspace_fingerprint(repo) + ":" + source_fp
        sf_key = self.iron_cage.singleflight.make_key(repo, f"surgical_bundle:{symbol}:{hops}:{max_bytes}", fp)
        bundle, mode = self.iron_cage.singleflight.run_or_join(
            sf_key,
            lambda: _call_surgical_bundle(repo, symbol, hops=hops, max_bytes=max_bytes, snapshot=snapshot),
        )
        out = dict(bundle) if isinstance(bundle, dict) else {"ok": True, "data": bundle}
        out.setdefault("ok", True)
        out["repo"] = str(repo).replace("\\", "/")
        out["speculative_hit"] = False
        out["singleflight_hit"] = mode != "executed"
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if self._note_csharp_activity(repo, _csharp_paths_from_bundle(out)):
            out["compiler_activity"] = "renewed"
        if apply_sb_cap:
            out = _enforce_surgical_bundle_cap(
                out,
                max_bytes,
                overflow_store_fn=lambda fj: self._capture_overflow_raw(repo, cid_sb, "chimera_surgical_bundle", fj),
            )
        return out

    def _tool_atomic_patch(
        self, args: dict[str, Any], *,
        snapshots: dict[Path, tuple[str, bytes | None]] | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        repo = self._resolve_repo_for_call(args)
        dry_run = bool(args.get("dry_run", False))
        agent_id = str(args.get("agent_id") or args.get("conversation_id") or "mcp-client")
        cid = str(args.get("conversation_id") or agent_id)

        resume_draft_id = str(args.get("resume_draft_id") or "").strip()
        raw_edits = args.get("edits")
        raw_overrides = args.get("override_edits")
        resumed_draft: dict[str, Any] | None = None

        if resume_draft_id:
            if not is_atomic_patch_draft_enabled():
                return {
                    "ok": False,
                    "stage": "draft_resume",
                    "error": "Atomic patch draft resume disabled by CHIMERA_ATOMIC_PATCH_DRAFT=0",
                    "written": [],
                    "rolled_back": False,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            resumed_draft = self._get_patch_draft(resume_draft_id)
            if resumed_draft is None:
                return {
                    "ok": False,
                    "stage": "draft_resume",
                    "error": f"Draft not found or expired: {resume_draft_id}",
                    "written": [],
                    "rolled_back": False,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            if self._norm_repo_scope(repo) != resumed_draft.get("repo"):
                return {
                    "ok": False,
                    "stage": "draft_resume",
                    "error": "Draft repo scope mismatch",
                    "written": [],
                    "rolled_back": False,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
            draft_cid = str(resumed_draft.get("conversation_id") or "")
            if (
                draft_cid
                and cid
                and draft_cid not in ("", "mcp-client")
                and cid not in ("", "mcp-client")
                and draft_cid != cid
            ):
                return {
                    "ok": False,
                    "stage": "draft_resume",
                    "error": "Draft session scope mismatch",
                    "written": [],
                    "rolled_back": False,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

            overrides_in: list[Any]
            if isinstance(raw_overrides, list):
                overrides_in = raw_overrides
            elif isinstance(raw_edits, list):
                overrides_in = raw_edits
            else:
                overrides_in = []

            override_rels: set[str] = set()
            for o_idx, o_ed in enumerate(overrides_in):
                if not isinstance(o_ed, dict):
                    raise ValueError(f"Override edit #{o_idx} must be an object")
                o_raw = str(o_ed.get("path") or "").strip()
                if not o_raw:
                    raise ValueError(f"Override edit #{o_idx} missing `path`")
                _, o_rel = _confine_path(repo, o_raw)
                override_rels.add(o_rel)

            # Staleness verification on disk for every untouched file from the staged draft
            stale_files: list[str] = []
            orig_fps = resumed_draft.get("orig_fingerprints") or {}
            for fp_rel, fp_rec in orig_fps.items():
                if fp_rel in override_rels:
                    continue
                fp_target, _ = _confine_path(repo, fp_rel)
                cur_exists = fp_target.is_file()
                exp_exists = bool(fp_rec.get("exists"))
                if cur_exists != exp_exists:
                    stale_files.append(fp_rel)
                    continue
                if cur_exists:
                    cur_sha = _sha256_file(fp_target)
                    if cur_sha != str(fp_rec.get("sha256") or ""):
                        stale_files.append(fp_rel)
            if stale_files:
                self._consume_patch_draft(resume_draft_id)
                return {
                    "ok": False,
                    "stage": "draft_stale",
                    "error": f"Draft {resume_draft_id} is stale: disk changed for {', '.join(sorted(stale_files))}",
                    "stale_files": sorted(stale_files),
                    "written": [],
                    "rolled_back": False,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

            # Merge overrides by path while retaining all other original proposals
            merged_edits: list[dict[str, Any]] = []
            for d_ed in resumed_draft.get("edits") or []:
                if not isinstance(d_ed, dict):
                    continue
                _, d_rel = _confine_path(repo, str(d_ed.get("path") or ""))
                if d_rel not in override_rels:
                    merged_edits.append(dict(d_ed))
            merged_edits.extend(dict(o_ed) for o_ed in overrides_in)
            edits = merged_edits
            if not edits:
                raise ValueError("Resumed draft contains no edits")
        else:
            if not isinstance(raw_edits, list) or not raw_edits:
                raise ValueError("`edits` must be a non-empty array (or provide `resume_draft_id`)")
            edits = raw_edits

        # Phase 1: Full in-RAM validation & simulation across ALL edits (zero disk mutations yet)
        staged: dict[Path, bytes | None] = {}
        rel_map: dict[Path, str] = {}
        orig_map: dict[Path, bytes | None] = {}
        orig_fingerprints: dict[str, dict[str, Any]] = {}
        failed_targets: set[Path] = set()
        failed_edits: list[dict[str, Any]] = []
        edit_match_modes: list[str] = []
        normalized_count = 0
        line_range_count = 0
        prog_spec_chars = 0
        prog_materialized_chars = 0
        prog_edit_count = 0

        # Pre-validate structure and confine EVERY path before reading/simulating
        anchored_targets: set[Path] = set()
        nano_targets: dict[Path, list] = {}
        nano_edits = []
        confined_edits: list[tuple[int, dict[str, Any], Path, str]] = []
        for idx, ed in enumerate(edits):
            if not isinstance(ed, dict):
                raise ValueError(f"Edit #{idx} must be an object")
            raw_path = str(ed.get("path") or "").strip()
            if not raw_path:
                raise ValueError(f"Edit #{idx} missing `path`")
            target, rel = _confine_path(repo, raw_path)
            rel_map[target] = rel
            if target not in orig_map:
                orig_b = target.read_bytes() if target.is_file() else None
                orig_map[target] = orig_b
                orig_fingerprints[rel] = {
                    "exists": orig_b is not None,
                    "sha256": hashlib.sha256(orig_b).hexdigest() if orig_b is not None else "",
                }
            if "symbol" in ed or "section" in ed:
                from .nano_patch import anchor
                import subprocess as _child

                try:
                    ed, receipt, shape = anchor(ed, orig_map[target], target, rel, _line_anchor)
                except (ValueError, OSError, _child.SubprocessError) as exc:
                    stale = str(exc) in ("anchor_stale", "source changed")
                    return dict(ok=False, stage="anchor_stale" if stale else "nano_target",
                                path=rel, index=idx, written=[], rolled_back=False,
                                error="Refresh nano_zoom and use an exact declaration or complete landmark.")
                nano_targets.setdefault(target, []).append((receipt, shape))
                nano_edits.append(receipt)
            if "anchor_start" in ed or "anchor_end" in ed or "base_sha256" in ed:
                first = str(ed.get("anchor_start", ""))
                last = str(ed.get("anchor_end", first))
                marks = [re.fullmatch(r"([1-9][0-9]{0,8})#[0-9a-f]{2}", mark) for mark in (first, last)]
                allowed = {"path", "anchor_start", "anchor_end", "base_sha256", "new"}
                if (not all(marks) or set(ed) - allowed or not isinstance(ed.get("new"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", str(ed.get("base_sha256", "")))):
                    raise ValueError(f"Invalid anchored edit #{idx}: require L#hh, base_sha256 and new")
                anchored_targets.add(target)
                ed = dict(ed, start_line=int(marks[0][1]), end_line=int(marks[1][1]))
            confined_edits.append((idx, ed, target, rel))

        for idx, ed, target, rel in confined_edits:
            if target in anchored_targets:
                if "anchor_start" not in ed:
                    raise ValueError("Do not mix anchored and unanchored edits on one file")
                if orig_map[target] is None or ed["base_sha256"] != orig_fingerprints[rel]["sha256"]:
                    return dict(ok=False, stage="anchor_stale", path=rel, index=idx, written=[],
                                error="File changed. Request a new anchored file_slice.")
        for target in anchored_targets:
            try:
                orig_map[target].decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                return dict(ok=False, stage="invalid_encoding", path=rel_map[target], written=[],
                            error="Anchored edits require UTF-8 source")

        def _is_line_range_shorthand(ed_obj: dict[str, Any]) -> bool:
            return (
                "start_line" in ed_obj
                and not ed_obj.get("delete")
                and not any(k in ed_obj for k in ("regex_sub", "line_ops", "py_transform", "content", "old"))
            )

        processed_indices: set[int] = set()
        for pos, (idx, ed, target, rel) in enumerate(confined_edits):
            if idx in processed_indices:
                continue
            if target in failed_targets:
                continue

            cur_bytes = staged[target] if target in staged else orig_map[target]
            if ed.get("delete"):
                staged[target] = None
                processed_indices.add(idx)
                continue

            program = any(k in ed for k in ("regex_sub", "line_ops", "py_transform"))
            if not program and ed.get("content") is not None:
                staged[target] = str(ed["content"]).encode("utf-8")
                processed_indices.add(idx)
                continue

            cur_txt = cur_bytes.decode("utf-8", errors="replace") if cur_bytes is not None else None
            if program:
                updated, prog_err, spec_ch = _apply_program_patch(
                    ed,
                    cur_txt or "",
                    rel,
                    file_exists=cur_bytes is not None,
                )
                processed_indices.add(idx)
                if prog_err is not None or updated is None:
                    failed_targets.add(target)
                    staged.pop(target, None)
                    failed_edits.append({
                        "index": idx,
                        "path": rel,
                        "stage": "program_patch",
                        "error": prog_err or f"Program-as-Patch failed for {rel}",
                        "context_lines": _extract_numbered_context(cur_txt),
                    })
                    continue
                staged[target] = updated.encode("utf-8")
                prog_edit_count += 1
                prog_spec_chars += spec_ch
                prog_materialized_chars += len(updated)
                del updated, cur_txt
                continue

            if _is_line_range_shorthand(ed):
                # Group all remaining line-range shorthand edits for the SAME file so bounds/overlap
                # checks evaluate against original line coordinates and apply bottom-up cleanly!
                lr_group: list[tuple[int, dict[str, Any]]] = [(idx, ed)]
                processed_indices.add(idx)
                for later_idx, later_ed, later_t, _ in confined_edits[pos + 1:]:
                    if later_t == target:
                        if _is_line_range_shorthand(later_ed):
                            lr_group.append((later_idx, later_ed))
                            processed_indices.add(later_idx)
                        else:
                            break

                if cur_bytes is None or cur_txt is None:
                    failed_targets.add(target)
                    staged.pop(target, None)
                    failed_edits.append({
                        "index": idx,
                        "path": rel,
                        "stage": "line_range",
                        "error": f"Cannot apply line-range edit to missing file: {rel}",
                    })
                    continue

                if target in anchored_targets:
                    import io
                    cur_lines = io.StringIO(cur_txt, newline="").readlines()
                else:
                    cur_lines = cur_txt.splitlines(keepends=True)
                total_lines = len(cur_lines)
                parsed_ranges: list[tuple[int, int, int, str]] = []
                lr_failed = False

                for g_idx, g_ed in lr_group:
                    raw_s = g_ed.get("start_line")
                    raw_e = g_ed.get("end_line") if g_ed.get("end_line") is not None else raw_s
                    if (
                        isinstance(raw_s, bool)
                        or isinstance(raw_e, bool)
                        or not isinstance(raw_s, int)
                        or not isinstance(raw_e, int)
                    ):
                        try:
                            if isinstance(raw_s, bool) or isinstance(raw_e, bool):
                                raise ValueError("bool line number")
                            s_ln = int(raw_s)
                            e_ln = int(raw_e)
                        except (TypeError, ValueError):
                            lr_failed = True
                            failed_edits.append({
                                "index": g_idx,
                                "path": rel,
                                "stage": "line_range",
                                "error": f"Invalid integer start_line/end_line in {rel}",
                                "context_lines": _extract_numbered_context(cur_txt),
                            })
                            continue
                    else:
                        s_ln, e_ln = raw_s, raw_e

                    if "new" not in g_ed or g_ed.get("new") is None:
                        lr_failed = True
                        failed_edits.append({
                            "index": g_idx,
                            "path": rel,
                            "stage": "line_range",
                            "error": f"Line-range edit #{g_idx} ({rel}) requires `new`",
                            "context_lines": _extract_numbered_context(cur_txt, start_line=max(1, s_ln)),
                        })
                        continue

                    if total_lines == 0 or s_ln < 1 or e_ln < s_ln or e_ln > total_lines:
                        lr_failed = True
                        failed_edits.append({
                            "index": g_idx,
                            "path": rel,
                            "stage": "line_range",
                            "error": f"Line range L{s_ln}..L{e_ln} out of bounds for {rel} ({total_lines} lines)",
                            "context_lines": _extract_numbered_context(cur_txt, start_line=max(1, min(total_lines, s_ln))),
                        })
                        continue

                    if target in anchored_targets:
                        first = g_ed["anchor_start"]
                        last = g_ed.get("anchor_end", first)
                        if any(_line_anchor(n, _split_line_eol(cur_lines[n - 1])[0]) != label
                               for n, label in ((s_ln, first), (e_ln, last))):
                            lr_failed = True
                            failed_edits.append(dict(index=g_idx, path=rel, stage="line_range",
                                                     error="Line anchor mismatch"))
                            continue

                    anchor_sub = g_ed.get("anchor_first_line")
                    if anchor_sub is not None and str(anchor_sub) != "":
                        first_body = _split_line_eol(cur_lines[s_ln - 1])[0]
                        if str(anchor_sub) not in first_body:
                            lr_failed = True
                            failed_edits.append({
                                "index": g_idx,
                                "path": rel,
                                "stage": "line_range",
                                "error": f"anchor_first_line mismatch at {rel}:L{s_ln} (expected substring {str(anchor_sub)[:60]!r})",
                                "context_lines": _extract_numbered_context(cur_txt, anchor=str(anchor_sub), start_line=s_ln),
                            })
                            continue

                    parsed_ranges.append((g_idx, s_ln, e_ln, str(g_ed["new"])))

                # Check pairwise overlap among all same-file ranges before applying
                if not lr_failed and len(parsed_ranges) > 1:
                    by_start = sorted(parsed_ranges, key=lambda r: (r[1], r[2]))
                    for k in range(1, len(by_start)):
                        prev_i, prev_s, prev_e, _ = by_start[k - 1]
                        cur_i, cur_s, cur_e, _ = by_start[k]
                        if cur_s <= prev_e:
                            lr_failed = True
                            failed_edits.append({
                                "index": cur_i,
                                "path": rel,
                                "stage": "line_range",
                                "error": f"Overlapping line ranges in {rel}: L{prev_s}-L{prev_e} overlaps L{cur_s}-L{cur_e}",
                                "context_lines": _extract_numbered_context(cur_txt, start_line=cur_s),
                            })
                            break

                if lr_failed:
                    failed_targets.add(target)
                    staged.pop(target, None)
                    continue

                # Apply non-overlapping same-file ranges strictly bottom-up preserving EOL & untouched lines
                eol = "\r\n" if "\r\n" in cur_txt else ("\r" if "\r" in cur_txt and "\n" not in cur_txt else "\n")
                work_lines = list(cur_lines)
                for _, s_ln, e_ln, new_str in sorted(parsed_ranges, key=lambda r: r[1], reverse=True):
                    tail_eol = _split_line_eol(work_lines[e_ln - 1])[1]
                    if new_str == "":
                        work_lines[s_ln - 1 : e_ln] = []
                    else:
                        line_eol = _split_line_eol(cur_lines[s_ln - 1])[1] or tail_eol or eol
                        norm_new = new_str.replace("\r\n", "\n").replace("\r", "\n").replace("\n", line_eol)
                        if tail_eol and not norm_new.endswith(("\r\n", "\n", "\r")):
                            norm_new = norm_new + tail_eol
                        work_lines[s_ln - 1 : e_ln] = [norm_new]
                del cur_txt, cur_lines
                staged[target] = "".join(work_lines).encode("utf-8")
                del work_lines
                line_range_count += len(parsed_ranges)
                edit_match_modes.append("line_range")
                continue

            if "old" in ed and "new" in ed:
                processed_indices.add(idx)
                if cur_bytes is None or cur_txt is None:
                    failed_targets.add(target)
                    staged.pop(target, None)
                    failed_edits.append({
                        "index": idx,
                        "path": rel,
                        "stage": "simulate",
                        "error": f"Cannot replace in missing file: {rel}",
                    })
                    continue
                old = str(ed["old"])
                new = str(ed["new"])
                replace_all = bool(ed.get("replace_all"))
                updated, m_mode, m_err, cand_lines = _match_and_replace_snippet(
                    cur_txt,
                    old,
                    new,
                    replace_all=replace_all,
                    rel=rel,
                )
                if m_err is not None or updated is None:
                    failed_targets.add(target)
                    staged.pop(target, None)
                    fe_item: dict[str, Any] = {
                        "index": idx,
                        "path": rel,
                        "stage": "simulate",
                        "error": m_err or f"Target snippet not found in {rel}",
                        "context_lines": _extract_numbered_context(
                            cur_txt,
                            old=old,
                            candidate_lines=cand_lines or None,
                        ),
                    }
                    if cand_lines:
                        fe_item["candidate_lines"] = cand_lines
                    failed_edits.append(fe_item)
                    continue
                # A single supplementary character can widen the entire
                # decoded source to four bytes per character. Keep the bytes
                # for the checks and rollback, release the transient strings.
                del cur_txt
                staged[target] = updated.encode("utf-8")
                del updated
                if m_mode:
                    edit_match_modes.append(m_mode)
                if m_mode == "normalized_unique":
                    normalized_count += 1
                continue

            raise ValueError(
                f"Edit #{idx} ({rel}) requires `content`, `old`+`new`, `start_line`+`new`, `delete: true`, or Program-as-Patch (`regex_sub`|`line_ops`|`py_transform`)"
            )

        # Phase 1b: In-RAM Syntax Gate on ALL successfully simulated files BEFORE touching disk!
        syntax_errors: list[dict[str, Any]] = []
        for target, new_bytes in list(staged.items()):
            if new_bytes is None or target in failed_targets:
                continue
            rel = rel_map[target]
            new_txt = new_bytes.decode("utf-8", errors="replace")
            if target in nano_targets:
                from .nano_patch import validate_staged

                try:
                    validate_staged(target, new_bytes, nano_targets[target])
                except (ValueError, OSError, _child.SubprocessError):
                    return dict(ok=False, stage="nano_replacement", path=rel, written=[], rolled_back=False,
                                error="Replacement must preserve a complete named declaration or statement.")
                if target.suffix.lower() != ".py":
                    new_txt = new_txt.removeprefix("\ufeff")
            gate = syntax_gate_content(new_txt, rel, iron_cage=self.iron_cage)
            if not gate["ok"]:
                diags = list(gate.get("diagnostics") or [])
                syntax_errors.extend(diags)
                failed_targets.add(target)
                staged.pop(target, None)
                first_ln = None
                first_msg = f"Syntax error in {rel}"
                if diags and isinstance(diags[0], dict):
                    first_ln = diags[0].get("line")
                    first_msg = str(diags[0].get("message") or first_msg)
                fe_idx = next((i for i, _, t, _ in confined_edits if t == target), 0)
                failed_edits.append({
                    "index": fe_idx,
                    "path": rel,
                    "stage": "syntax_gate",
                    "error": f"Pre-write syntax gate rejected {rel}: {first_msg}",
                    "context_lines": _extract_numbered_context(
                        new_txt,
                        error_line=int(first_ln) if isinstance(first_ln, int) else None,
                    ),
                })
            del new_txt

        if failed_edits:
            staged_valid_files = sorted(rel_map[t] for t in staged if t not in failed_targets)
            failed_paths = sorted(rel_map[t] for t in failed_targets)
            all_syntax = all(fe.get("stage") == "syntax_gate" for fe in failed_edits)
            primary_stage = "syntax_gate" if all_syntax else str(failed_edits[0].get("stage") or "simulate")
            if all_syntax:
                top_err = f"Pre-write syntax gate rejected patch ({len(syntax_errors)} error(s))"
            elif len(failed_edits) == 1:
                top_err = str(failed_edits[0].get("error") or "Atomic patch simulation failed")
            else:
                top_err = (
                    f"Atomic patch failed ({len(failed_edits)} edit(s) failed, "
                    f"{len(staged_valid_files)} file(s) staged valid)"
                )

            draft_id: str | None = None
            draft_skipped: str | None = None
            if len(staged_valid_files) >= 1 or len(edits) >= 2:
                draft_id, draft_skipped = self._store_patch_draft(
                    repo=repo,
                    cid=cid,
                    edits=edits,
                    orig_fingerprints=orig_fingerprints,
                    staged_valid_files=staged_valid_files,
                    failed_paths=failed_paths,
                    draft_meta={
                        "primary_stage": primary_stage,
                        "failed_count": len(failed_edits),
                    },
                )

            return self._build_compact_patch_failure(
                stage=primary_stage,
                error=top_err,
                failed_edits=failed_edits,
                staged_valid_files=staged_valid_files,
                draft_id=draft_id,
                draft_skipped=draft_skipped,
                syntax_errors=syntax_errors,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        if any(ed.get("numeric_contracts") is not None for ed in edits):
            from ..platform.frontier.concolic_prover import staged_contracts

            sources = {rel_map[t].replace("\\", "/"): b.decode("utf-8")
                       for t, b in staged.items() if b is not None and rel_map[t].endswith(".py")}
            result = staged_contracts(edits, sources)
            if not result["ok"]:
                return {**result, "stage": "numeric_gate", "written": [], "rolled_back": False}

        # Phase 1b+: Cross-File Static Contract Gate (in-RAM < 25 ms, catches INVALID_KWARG / MISSING_METHOD / MISSING_SUBMODULE_IMPORT)
        contract_mode = str(args.get("contract_gate") or os.environ.get("CHIMERA_CONTRACT_GATE", "advisory")).strip().lower()
        contract_res: dict[str, Any] | None = None
        if contract_mode in ("advisory", "strict"):
            py_staged = {
                rel_map[t]: b.decode("utf-8", errors="replace")
                for t, b in staged.items()
                if b is not None and rel_map[t].lower().endswith(".py")
            }
            if py_staged:
                try:
                    from .contract_gate import check_python_contracts

                    contract_res = check_python_contracts(repo, py_staged)
                    if contract_mode == "strict" and not contract_res.get("ok", True):
                        return {
                            "ok": False,
                            "stage": "contract_gate",
                            "error": f"Pre-write cross-file contract gate rejected patch ({contract_res['error_count']} error(s))",
                            "contract_diagnostics": contract_res["diagnostics"],
                            "errors": contract_res["errors"],
                            "written": [],
                            "rolled_back": False,
                            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                except Exception as exc:
                    if contract_mode == "strict":
                        return {"ok": False, "stage": "contract_gate", "written": [],
                                "error": f"Contract check unavailable ({type(exc).__name__})"}
                    contract_res = {"ok": False, "error": "contract_check_unavailable"}
            del py_staged

            from .contract_gate import nano_mode
            from .nano_guard import JS_SUFFIXES, javascript_findings

            js_staged = {rel_map[t]: b.decode("utf-8", errors="replace") for t, b in staged.items()
                         if b is not None and rel_map[t].lower().endswith(JS_SUFFIXES)}
            if js_staged:
                findings = javascript_findings(
                    repo, js_staged, strict=contract_mode == "strict" and nano_mode() == "strict",
                )
                errors = [d for d in findings if d["severity"] == "error"]
                if errors:
                    return {"ok": False, "stage": "contract_gate", "written": [], "rolled_back": False,
                            "error": "Pre-write JS/TS nano gate rejected patch",
                            "contract_diagnostics": findings, "errors": errors}
                if findings:
                    contract_res = dict(contract_res or {})
                    contract_res["diagnostics"] = contract_res.get("diagnostics", []) + findings
            del js_staged

        # Phase 1c: Pre-Edit Pain-Reflex Veto (Constitutional Invariants + Kioxia Negative VSA Repellers)
        pain_advisory: dict[str, Any] | None = None
        if not bool(args.get("override_pain_veto", False)):
            try:
                from ..platform.kioxia_organ import get_shared_kioxia_organ

                cand_parts: list[str] = []
                for target, new_bytes in staged.items():
                    if new_bytes is None:
                        continue
                    old_b = orig_map.get(target)
                    if new_bytes == old_b:
                        continue  # Unchanged bytes cannot add a line. Still run the veto below.
                    old_lines = set(_iter_patch_lines(old_b)) if old_b else set()
                    for ln in _iter_patch_lines(new_bytes):
                        if ln not in old_lines and ln.strip():
                            cand_parts.append(ln[:300])
                            if len(cand_parts) >= 24:
                                break
                    del old_lines
                pain_res = get_shared_kioxia_organ().dispatch(
                    "pain_check",
                    candidate="\n".join(cand_parts)[:1600],
                    rel_paths=sorted(rel_map.values()),
                    timeout_s=0.30,
                )
                if pain_res.get("veto"):
                    return {
                        "ok": False,
                        "stage": "pain_reflex_veto",
                        "error": "CHIMERA Pre-Edit Pain-Reflex vetoed constitutional invariant violation",
                        "pain_reflex": pain_res,
                        "written": [],
                        "rolled_back": False,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
                if pain_res.get("triggered"):
                    pain_advisory = pain_res
            except Exception:
                pass

        if dry_run:
            dry_out: dict[str, Any] = {
                "ok": True,
                "dry_run": True,
                "repo": str(repo).replace("\\", "/"),
                "files": sorted(rel_map.values()),
                "written": [],
                "rolled_back": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            if resumed_draft is not None:
                dry_out["resumed_from_draft"] = resume_draft_id
            if normalized_count > 0:
                dry_out["match_mode"] = "normalized_unique"
            if line_range_count > 0:
                dry_out["line_range_edits"] = line_range_count
            if nano_edits:
                dry_out["nano_edits"] = nano_edits
            return dry_out

        # A gate or an editor may have changed a source during validation.
        for target in anchored_targets:
            if not target.is_file() or target.read_bytes() != orig_map[target]:
                return dict(ok=False, stage="anchor_stale", path=rel_map[target], written=[],
                            error="Source changed during verification")

        # Phase 2: Transactional disk write + automatic rollback on any failure
        written: list[Path] = []
        sha_out: dict[str, str] = {}
        try:
            for target, new_bytes in staged.items():
                rel = rel_map[target]
                if target in anchored_targets or snapshots is not None:
                    expected = orig_fingerprints[rel]["sha256"] if orig_map[target] is not None else None
                    if not _matches_write(target, expected):
                        raise OSError("Source changed during publication: " + rel)
                if snapshots is not None:
                    snapshots[target] = (rel, orig_map[target])
                if new_bytes is None:
                    if target.exists():
                        target.unlink()
                        try:
                            from .native_xray import bloom_invalidate
                            bloom_invalidate(target)
                        except Exception:
                            pass
                    written.append(target)
                else:
                    _atomic_write_bytes(target, new_bytes)
                    written.append(target)
                    sha_out[rel] = hashlib.sha256(new_bytes).hexdigest()
        except Exception as exc:
            restored, conflicts = [], []
            for target in reversed(written):
                rel = rel_map[target]
                ok = _restore_write(target, orig_map.get(target), sha_out.get(rel))
                (restored if ok else conflicts).append(rel)
            return {
                "ok": False,
                "stage": "write",
                "error": str(exc),
                "written": [],
                "rolled_back": bool(restored) and not conflicts,
                "rolled_back_files": restored,
                "rollback_conflicts": conflicts,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if resumed_draft is not None:
            self._consume_patch_draft(resume_draft_id)
        with self._lock:
            if resumed_draft is not None:
                self._stats["resumes"] += 1
            if normalized_count > 0:
                self._stats["normalized_matches"] += normalized_count
            if line_range_count > 0:
                self._stats["line_range_edits"] += line_range_count

        touched_rels = sorted(rel_map.values())
        nrepo = str(repo).replace("\\", "/")
        try:
            tm_before = {rel_map[t]: orig_map.get(t) for t in staged}
            tm_after = {rel_map[t]: staged.get(t) for t in staged}
            tm_rec = self._get_time_machine().record_frame(
                repo=repo,
                agent_id=agent_id,
                conversation_id=cid,
                before_files=tm_before,
                after_files=tm_after,
                detail=f"atomic_patch:{len(touched_rels)}f",
            )
        except Exception:
            tm_rec = None
        self.iron_cage.singleflight.invalidate()
        self.hive.record_mutation(
            agent_id=agent_id,
            repo=repo,
            files=touched_rels,
            kind="atomic_patch",
            detail=f"{len(touched_rels)} file(s)",
        )
        mn_exo = self._get_mnemosyne()
        rt_patch = getattr(self, "_runtime_ref", None)
        spec_cache_patch = getattr(rt_patch, "speculative_cache", None) if rt_patch is not None else None
        hooks_patch = getattr(rt_patch, "hooks", None) if rt_patch is not None else None
        if hooks_patch is not None:
            if cid and hasattr(hooks_patch, "record_self_write"):
                try:
                    hooks_patch.record_self_write(cid, touched_rels)
                except Exception:
                    pass
            if len(touched_rels) >= 2 and hasattr(hooks_patch, "record_stigmergic_coedit"):
                try:
                    hooks_patch.record_stigmergic_coedit(nrepo, touched_rels, cid=cid)
                except Exception:
                    pass
        # Drop obsolete Nano indexes only when the optional module has been used.
        # Never parse a file synchronously on the write path.
        nano = sys.modules.get(f"{__package__}.nano_projection")
        hot = []
        for target_inv in staged.keys():
            if nano is not None and target_inv.suffix.lower() in {
                ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".cts", ".mts",
            }:
                try:
                    if nano.invalidate_content(orig_map.get(target_inv)):
                        hot.append(target_inv)
                except Exception:
                    pass  # index refresh must never change write semantics
            try:
                self.read_dedup.invalidate_path(canonical_file_key(target_inv))
            except Exception:
                pass
        self._note_csharp_activity(repo, touched_rels)
        for rel in touched_rels:
            self.sessions.record_touched_file(cid, rel)
            if spec_cache_patch is not None:
                try:
                    spec_cache_patch.invalidate_file(repo, rel)
                except Exception:
                    pass
            if mn_exo is not None and rel in sha_out:
                try:
                    mn_exo.mark_stale_for_file(nrepo, rel, sha_out[rel])
                except Exception:
                    pass

        out_patch: dict[str, Any] = {
            "ok": True,
            "repo": nrepo,
            "written": touched_rels,
            "sha256": sha_out,
            "rolled_back": False,
        }
        if nano_edits:
            out_patch["nano_edits"] = nano_edits
        if resumed_draft is not None:
            out_patch["resumed_from_draft"] = resume_draft_id
        if normalized_count > 0:
            out_patch["match_mode"] = "normalized_unique"
            out_patch["normalized_matches"] = normalized_count
        elif edit_match_modes:
            out_patch["match_mode"] = edit_match_modes[0] if len(set(edit_match_modes)) == 1 else "mixed"
        if line_range_count > 0:
            out_patch["line_range_edits"] = line_range_count
        if pain_advisory is not None:
            out_patch["pain_reflex_advisory"] = pain_advisory
        if isinstance(contract_res, dict) and contract_res.get("worker"):
            out_patch["worker_peak_mib"] = contract_res["worker"]["peak_rss_mib"]
        if isinstance(contract_res, dict) and contract_res.get("diagnostics"):
            out_patch["contract_diagnostics"] = contract_res["diagnostics"][:8]
        if isinstance(tm_rec, dict) and tm_rec.get("recorded"):
            out_patch["causal_seq"] = tm_rec["seq"]
        if prog_edit_count > 0:
            out_patch["program_patch_metrics"] = {
                "program_edits": prog_edit_count,
                "input_spec_chars": prog_spec_chars,
                "materialized_chars": prog_materialized_chars,
                "expansion_ratio": round(prog_materialized_chars / max(1, prog_spec_chars), 2),
                "google_tokens_saved_est": max(0, (prog_materialized_chars - prog_spec_chars) // 4),
            }
        if bool(args.get("auto_verify", False)):
            use_antispill = not bool(args.get("raw_unshaped", False)) and is_xray_antispill_enabled()
            verify_args: dict[str, Any] = {
                "repo": nrepo,
                "changed_files": touched_rels,
                "conversation_id": cid,
                "timeout_s": args.get("verify_timeout_s") or 60.0,
                "force": bool(args.get("verify_force", False)),
                "_preserve_full_verify_output": use_antispill,
            }
            if args.get("verify_cmd"):
                verify_args["cmd"] = str(args["verify_cmd"])
            if nano_edits:
                # A symbolic replacement is always bound to a revision. A failed
                # auto-verify must not leave its unverified changes on disk.
                before = {path: (rel_map[path], orig_map[path]) for path in written}
                try:
                    verify_res = _verified_writes(self._tool_commit_verify(verify_args), before, sha_out)
                except Exception as exc:
                    verify_res = {"ok": False, "exit_code": -1, "error": f"commit_verify_exception:{exc}"}
                if not verify_res["ok"]:
                    restored, conflicts = [], []
                    for path, (rel, original) in reversed(before.items()):
                        ok = _restore_write(path, original, sha_out.get(rel))
                        (restored if ok else conflicts).append(rel)
                    out_patch.update(rolled_back=bool(restored) and not conflicts,
                                     rolled_back_files=restored, rollback_conflicts=conflicts)
            else:
                verify_res = self._tool_commit_verify(verify_args)
            out_patch["auto_verified"] = True
            out_patch["patch_ok"] = True
            out_patch["verify_ok"] = bool(verify_res.get("ok"))
            out_patch["verification"] = verify_res
            if not verify_res.get("ok") and verify_res.get("traceback_slices"):
                out_patch["traceback_slices"] = verify_res["traceback_slices"]
            out_patch["ok"] = bool(verify_res.get("ok"))
            if out_patch["ok"] and nano is not None and hot:
                nano.warm_after_patch(nrepo, staged, hot)
            out_patch["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            if use_antispill:
                out_patch = _enforce_atomic_patch_verify_cap(
                    out_patch,
                    max_bytes=default_xray_max_bytes(),
                    overflow_store_fn=lambda fj: self._capture_overflow_raw(repo, cid, "chimera_atomic_patch", fj),
                )
            return out_patch
        elif (
            not bool(args.get("_skip_chrono_precog", False))
            and os.environ.get("CHIMERA_CHRONO_PRECOG", "1") == "1"
            and not getattr(getattr(self, "_runtime_ref", None), "_ephemeral", False)
        ):
            # Leap I: Speculatively run impacted verify in background while LLM thinks!
            out_patch["chrono_precog"] = self._get_chrono().schedule_speculative_verify(
                nrepo,
                touched_rels,
                conversation_id=cid,
            )

        if nano is not None and hot:
            nano.warm_after_patch(nrepo, staged, hot)
        out_patch["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return out_patch

    def _get_exec_batch(self) -> Any:
        eb = getattr(self, "_exec_batch_engine", None)
        if eb is None:
            with self._exec_batch_lock:
                eb = getattr(self, "_exec_batch_engine", None)
                if eb is None:
                    from ..platform.agent_symbiont import DirectExecEngine
                    from ..platform.exec_batch import ExecBatchEngine

                    eb = ExecBatchEngine(DirectExecEngine())
                    self._exec_batch_engine = eb
        return eb

    def _tool_commit_verify(self, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        repo = self._resolve_repo_for_call(args)
        nrepo = str(repo).replace("\\", "/")
        cid = str(args.get("conversation_id") or "mcp-verify")
        from ..platform.batch_policy import configured_mode

        admission_mode = configured_mode()
        if admission_mode == "lab" and str(args.get("offload", "")).strip().lower() == "svhome":
            from ..platform.peer_guard import guarded_build_required
            return {**guarded_build_required(), "repo": nrepo, "cache_hit": False}
        raw_jobs = args.get("jobs")
        if isinstance(raw_jobs, list) and raw_jobs:
            res = self._get_exec_batch().run_batch(
                raw_jobs,
                cwd=repo,
                max_concurrency=int(args.get("max_concurrency") or 4),
                fail_fast=bool(args.get("fail_fast", False)),
                combined_budget_bytes=int(args.get("digest_budget") or 8800),
                confine_root=repo,
                use_cache=bool(args.get("use_cache", True)),
                force=bool(args.get("force", False)),
            )
            res["repo"] = nrepo
            res["runner"] = "exec_batch"
            self.cortex.record_tool_outcome(
                cid,
                nrepo,
                "chimera_commit_verify",
                {"jobs": len(raw_jobs)},
                bool(res.get("ok")),
                error=(None if res.get("ok") else str(res.get("error") or "exec_batch_failed")),
            )
            return res
        force = bool(args.get("force", False))
        timeout_s = max(2.0, min(300.0, float(args.get("timeout_s") or 60.0)))

        raw_files = args.get("changed_files")
        changed_files: list[str] = []
        if isinstance(raw_files, list):
            for f in raw_files:
                _, rel = _confine_path(repo, str(f))
                if rel != ".":
                    changed_files.append(rel)
        if not changed_files:
            git_st = _fast_git_summary(repo, self.iron_cage, include_status=True)
            changed_files = list(git_st.get("modified") or [])[:32]

        custom_cmd = args.get("cmd") or args.get("command")
        if not isinstance(args.get("typecheck", False), bool):
            return {"ok": False, "error": "invalid_typecheck", "cache_hit": False}
        if args.get("typecheck"):
            from .polyglot_impact import language
            if custom_cmd or not any(language(f) == "node" for f in changed_files):
                return {"ok": False, "error": "invalid_typecheck", "cache_hit": False}

        selection = None
        # Choose verification command
        exec_cmd: str | list[str] | None = None
        runner = "syntax_only"
        if custom_cmd:
            exec_cmd = custom_cmd
            runner = "custom"
        else:
            if any(not f.lower().endswith(".py") for f in changed_files):
                from .polyglot_impact import language
                if any(language(path) in ("node", "dotnet") for path in changed_files):
                    from .polyglot_verify import verify
                    if admission_mode == "legacy":
                        result = verify(self, repo, changed_files, args, timeout_s)
                    else:
                        from ..platform.batch_scheduler import shared_scheduler
                        result = shared_scheduler().run_local(
                            repo, ["polyglot-verify", *changed_files],
                            lambda: verify(self, repo, changed_files, args, timeout_s),
                            shadow=admission_mode == "shadow", heavy=True,
                        )
                    self.cortex.record_tool_outcome(
                        cid, nrepo, "chimera_commit_verify", {"changed_files": changed_files},
                        bool(result.get("ok")), error=result.get("error"),
                    )
                    return result
            if any(f.lower().endswith(".py") for f in changed_files):
                selected = args.get("_selected_tests")
                if isinstance(selected, list) and selected:
                    py_tests = [_confine_path(repo, str(p))[1] for p in selected]
                    if not all(p.endswith(".py") and (repo / p).is_file() for p in py_tests):
                        return {"ok": False, "error": "selected_test_missing", "cache_hit": False}
                else:
                    py_tests = []
                    for rel in changed_files:
                        stem = Path(rel).stem
                        if stem.startswith("test_") and (repo / rel).is_file():
                            py_tests.append(rel)
                        else:
                            cand = repo / "tests" / f"test_{stem}.py"
                            if cand.is_file():
                                py_tests.append(cand.relative_to(repo).as_posix())
                    if not py_tests and (repo / "tests").is_dir():
                        from .python_impact import impact
                        selection = impact(repo, changed_files, limit=6)
                        py_tests = selection["tests"]
                if py_tests:
                    import importlib.util as _ilu
                    py_exe = resolve_console_python(sys.executable)
                    test_paths = [f"./{p}" for p in dict.fromkeys(py_tests)]
                    if _ilu.find_spec("pytest") is not None:
                        exec_cmd = [py_exe, "-m", "pytest", "-q", *test_paths]
                        runner = "pytest"
                    else:
                        exec_cmd = [py_exe, "-m", "unittest", *test_paths]
                        runner = "unittest"

        from copy import deepcopy
        from ..platform.verification_inputs import CACHE_TTL, capture, literal_probe

        offload_mode = str(args.get("offload") or "auto").strip().lower()
        remote_repo_arg = str(args.get("remote_repo") or "").strip()
        win_commit_pct = _current_win_commit_pct()
        may_exile = (os.name == "nt" and exec_cmd and (
            offload_mode == "svhome" or (offload_mode == "auto" and win_commit_pct >= 71.0
                                        and runner in ("pytest", "unittest", "node_test"))))
        # Pressure alone cannot move a job without a matching mirror.
        # Resolve the target once for both proof eligibility and dispatch.
        # An overlay alone is neither a measured placement nor a receiver
        # reservation. The trial uses only the guarded build-placement path.
        mirror_dir = (_resolve_svhome_mirror(repo, remote_repo_arg)
                      if may_exile and admission_mode != "lab" else None)
        disabled = ""
        if not args.get("use_cache", True) or args.get("cacheable") is False:
            disabled = "disabled"
        elif args.get("_preserve_full_verify_output") or args.get("nano_test_zoom") is True:
            disabled = "full_output"
        elif mirror_dir or offload_mode == "svhome":
            disabled = "remote_inputs"
        elif custom_cmd and not (args.get("cacheable") is True or literal_probe(custom_cmd, repo)):
            disabled = "dynamic_command"
        elif runner in ("dotnet_build", "dotnet_test", "node_test") and args.get("cacheable") is not True:
            disabled = "external_toolchain"
        import shlex
        argv = exec_cmd if isinstance(exec_cmd, list) else []
        if isinstance(exec_cmd, str) and not disabled:
            try:
                argv = shlex.split(exec_cmd, posix=os.name != "nt")
            except ValueError:
                disabled = "ambiguous_command"
        executable = (str(argv[0]).strip('"'),) if argv else (sys.executable,)

        def snapshot():
            git = _fast_git_summary(repo, self.iron_cage, include_status=False)
            return capture(repo, [
                git.get("branch"), git.get("head_sha"), runner, exec_cmd, changed_files,
                offload_mode, remote_repo_arg, timeout_s, bool(args.get("strict_svg_gate")),
                bool(args.get("auto_harvest", True)),
            ], executables=executable, disabled=disabled)

        before = snapshot()
        digest = before.key
        if before.reusable:
            with self._lock:
                cached = self._verify_cache.get(digest)
                if cached and (force or time.monotonic() - cached[0] > CACHE_TTL):
                    self._verify_cache.pop(digest, None)
                    cached = None
                if cached:
                    self._verify_cache.move_to_end(digest)
                    self._stats["verify_cache_hits"] += 1
                    res = deepcopy(cached[1])
                    res["cache_hit"] = True
                    if res.get("speculative_chrono"):
                        res["chrono_time_travel_hit"] = True
                        self._get_chrono().record_time_travel_hit()
                    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                    return res

        # Fast in-RAM syntax gate first
        syntax_errors: list[dict[str, Any]] = []
        for rel in changed_files:
            fp = repo / rel
            if fp.suffix.lower() in {".cs", ".py", ".json", ".toml", ".js", ".mjs", ".cjs"} and fp.is_file():
                gate = syntax_gate_content(fp.read_text(encoding="utf-8", errors="replace"), rel, iron_cage=self.iron_cage)
                if not gate["ok"]:
                    syntax_errors.extend(gate["diagnostics"])

        if syntax_errors:
            out = {
                "ok": False,
                "repo": nrepo,
                "blake2s": digest,
                "cache_hit": False,
                "stage": "syntax_gate",
                "receipt": before.receipt(reason="syntax_error"),
                "changed_files": changed_files,
                "syntax_errors": syntax_errors,
                "exit_code": 1,
                "stdout": "",
                "stderr": syntax_errors[0].get("message", "syntax error"),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            self.cortex.record_tool_outcome(cid, nrepo, "chimera_commit_verify", {"changed_files": changed_files}, False, error=out["stderr"])
            return out


        if exec_cmd is None:
            out = {
                "ok": True,
                "repo": nrepo,
                "blake2s": digest,
                "cache_hit": False,
                "runner": runner,
                "cmd": None,
                "changed_files": changed_files,
                "syntax_errors": [],
                "exit_code": 0,
                "stdout": "syntax_gate_passed (no matching test runner)",
                "stderr": "",
                "execution_node": "local",
                "offload_reason": "syntax_only",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        else:
            execution_node = "local"
            offload_reason = "local_iron_cage"
            run_res: dict[str, Any] | None = None

            if mirror_dir:
                exile_res = _run_svhome_exile_verify(
                    mirror_dir,
                    exec_cmd,
                    runner,
                    timeout_s,
                    local_repo=Path(repo),
                    changed_files=changed_files,
                )
                if exile_res is not None:
                    run_res = exile_res
                    execution_node = "svhome"
                    offload_reason = "explicit_svhome" if offload_mode == "svhome" else f"auto_win_commit_{win_commit_pct:.1f}pct"
                else:
                    offload_reason = "svhome_unavailable_fallback_local"

            if run_res is None:
                from contextlib import ExitStack

                with ExitStack() as resources:
                    local_cmd = exec_cmd
                    if runner in ("pytest", "unittest"):
                        flags = ["-B"]
                        if before.has_bytecode or not before.reusable:
                            # -B still reads stale bytecode and cannot prevent
                            # explicit py_compile calls. Own only this run's
                            # private prefix, outside the workspace snapshot.
                            from tempfile import TemporaryDirectory

                            prefix = resources.enter_context(TemporaryDirectory(prefix="chimera-pyc-"))
                            flags.extend(["-X", "pycache_prefix=" + prefix])
                        local_cmd = [exec_cmd[0], *flags, *exec_cmd[1:]]
                    def local_verify():
                        # Coalesce in-flight work only. The outer receipt owns reuse.
                        return self.iron_cage.spawn_caged(
                            local_cmd, cwd=repo, timeout_s=timeout_s,
                            use_singleflight=before.reusable and not force,
                            fingerprint=digest, bypass_cache=True, retain_result=False,
                        )

                    if admission_mode == "legacy":
                        run_res = local_verify()
                    else:
                        from ..platform.batch_scheduler import shared_scheduler
                        run_res = shared_scheduler().run_local(
                            repo, exec_cmd, local_verify, shadow=admission_mode == "shadow",
                            heavy=runner in ("pytest", "unittest", "node_test"),
                        )
            raw_out = str(run_res.get("stdout") or "")
            raw_err = str(run_res.get("stderr") or "")
            out = {
                "ok": bool(run_res.get("ok")),
                "repo": nrepo,
                "blake2s": digest,
                "cache_hit": False,
                "runner": runner,
                "cmd": exec_cmd,
                "changed_files": changed_files,
                "syntax_errors": [],
                "exit_code": int(run_res.get("exit_code", -1)),
                "timed_out": bool(run_res.get("timed_out", False)),
                "timeout_s": float(timeout_s),
                "stdout": raw_out[-4000:],
                "stderr": raw_err[-2000:],
                "conhost_avoided": bool(run_res.get("conhost_avoided", False)),
                "execution_node": execution_node,
                "offload_reason": offload_reason,
                "win_commit_pct": win_commit_pct,
                "speculative_chrono": bool(args.get("_speculative_chrono", False)),
                **{k: run_res[k] for k in ("queue_ms", "workload") if k in run_res},
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            # Auto-Traceback Slicer: parse failing frames inside `repo` & bundle +-15L snippets in SAME response
            if not out["ok"] and bool(args.get("auto_traceback_slice", True)):
                try:
                    tb_slices = _extract_traceback_slices(
                        repo,
                        f"{raw_out}\n{raw_err}",
                        context_lines=int(args.get("traceback_context_lines") or 15),
                        max_frames=int(args.get("traceback_max_frames") or 4),
                    )
                    if tb_slices:
                        out["traceback_slices"] = tb_slices
                except Exception:
                    pass
            # PROMETHEUS-ZERO Wave 1.3 + OVERDRIVE Package A2: Auto-Distill on >4 KB failures.
            # Default path is 100% local zero-network AST distillation (0 Google tokens, 0 Codex tokens,
            # 0 remote 499 aborts). Only invoke remote Codex verify_shadow when shadow_relay_url or
            # use_remote_codex_shadow=True is explicitly requested.
            if not out["ok"] and bool(args.get("auto_shadow", True)):
                combined_log = f"{raw_out}\n{raw_err}".strip()
                if len(combined_log) > 4000:
                    explicit_remote = bool(str(args.get("shadow_relay_url") or "").strip()) or bool(
                        args.get("use_remote_codex_shadow", False)
                    )
                    if explicit_remote:
                        try:
                            rt = getattr(self, "_runtime_ref", None)
                            hs = getattr(rt, "hyper_synapse", None) if rt is not None else None
                            if hs is None:
                                hs = getattr(self, "_hyper_synapse_local", None)
                                if hs is None:
                                    from .hyper_synapse import HyperSynapseEngine
                                    hs = HyperSynapseEngine(mcp_server=self, runtime_ref=rt)
                                    self._hyper_synapse_local = hs
                            shadow = hs.verify_shadow(
                                repo,
                                combined_log,
                                changed_files=changed_files,
                                min_log_chars=4000,
                                relay_url=str(args.get("shadow_relay_url") or "") or None,
                                tquota_admin_url=str(args.get("shadow_tquota_admin_url") or "") or None,
                                timeout_s=float(args.get("shadow_timeout_s") or 12.0),
                                conversation_id=cid,
                            )
                            if isinstance(shadow, dict) and shadow.get("ok"):
                                out["codex_root_cause"] = str(shadow.get("diagnosis") or "")[:1536]
                                out["shadow_offloaded"] = bool(shadow.get("offloaded_to_codex"))
                                out["shadow_compression_ratio"] = shadow.get("compression_ratio")
                                out["shadow_google_tokens_used"] = int(shadow.get("google_tokens_used") or 0)
                        except Exception:
                            pass
                    else:
                        try:
                            rt = getattr(self, "_runtime_ref", None)
                            pz = getattr(rt, "prometheus_zero", None) if rt is not None else None
                            if pz is None:
                                pz = getattr(self, "_prometheus_zero_local", None)
                                if pz is None:
                                    from .prometheus_zero import PrometheusZeroEngine
                                    pz = PrometheusZeroEngine(mcp_server=self, runtime_ref=rt)
                                    self._prometheus_zero_local = pz
                            dist = pz.distill_failure_log(repo, combined_log, max_chars=1400)
                            if isinstance(dist, dict) and dist.get("ok"):
                                out["local_root_cause"] = str(dist.get("distilled") or "")[:1536]
                                out["codex_root_cause"] = out["local_root_cause"]
                                out["shadow_offloaded"] = False
                                out["shadow_local_distilled"] = True
                                out["shadow_compression_ratio"] = dist.get("compression_ratio")
                                out["shadow_google_tokens_used"] = 0
                                out["shadow_codex_tokens_used"] = 0
                        except Exception:
                            pass


        # MITOSIS v4.2 CPU-Oracle Micro-Slice & SVG Geometry Gate (0 LLM tokens, < 3 ms)
        try:
            from .cpu_oracle import build_micro_slice_diagnostic, inspect_svg_geometry_contract

            if not out.get("ok"):
                oracle = build_micro_slice_diagnostic(
                    repo,
                    stderr=str(out.get("stderr") or ""),
                    stdout=str(out.get("stdout") or ""),
                    radius=12,
                    max_slices=2,
                    max_total_bytes=2200,
                )
                if oracle.get("slice_count", 0) > 0:
                    out["cpu_oracle_slices"] = oracle["slices"]
            html_targets = [f for f in changed_files if f.lower().endswith((".html", ".htm", ".svg"))][:4]
            if html_targets:
                geom_checks = []
                for rel in html_targets:
                    fp = repo / rel
                    if fp.is_file():
                        geom_checks.append(inspect_svg_geometry_contract(fp))
                if geom_checks:
                    out["svg_geometry_gate"] = geom_checks
                    strict_svg = bool(args.get("strict_svg_gate", False))
                    failed_geom = [
                        g
                        for g in geom_checks
                        if g.get("has_collapsed_lines") or (strict_svg and not g.get("ok"))
                    ]
                    if failed_geom:
                        out["ok"] = False
                        out["svg_geometry_gate_failed"] = True
                        bad_paths = ", ".join(str(g.get("path") or "svg") for g in failed_geom)
                        gate_msg = f"svg_geometry_gate failed for: {bad_paths}"
                        existing_err = str(out.get("stderr") or "").strip()
                        out["stderr"] = f"{existing_err}\n{gate_msg}".strip() if existing_err else gate_msg
        except Exception:
            pass

        if runner == "unittest" and re.search(r"(?m)^Ran 0 tests? in ", raw_err):
            # On some Python versions unittest returns zero for a pytest-only
            # suite. An empty run must never be cached or harvested as proof.
            out.update(ok=False, error="no_tests_run",
                       stderr=(out["stderr"] + "\nunittest discovered no tests.").strip())

        reason = ""
        if not out["ok"] or out.get("timed_out") or out.get("exit_code") != 0:
            reason = "failed"
        elif before.reusable and snapshot() != before:
            reason = "inputs_changed"
            out.update(ok=False, error=reason, retryable=True,
                       stderr="Verification inputs changed during execution. Run again.")
        if selection:
            out["selection"] = {k: selection[k] for k in ("tests", "matched", "scope", "warnings")}
        out["receipt"] = before.receipt(reason=reason)

        # OMEGA-FABRIC Phase 3A: Auto-harvest verified passing episodes into Cerebellum JSONL (0 LLM, PII-scrubbed)
        if (
            out.get("ok")
            and not out.get("cache_hit")
            and runner != "syntax_only"
            and changed_files
            and bool(args.get("auto_harvest", True))
        ):
            try:
                rt = getattr(self, "_runtime_ref", None)
                pz = getattr(rt, "prometheus_zero", None) if rt is not None else None
                if pz is None:
                    pz = getattr(self, "_prometheus_zero_local", None)
                    if pz is None:
                        from .prometheus_zero import PrometheusZeroEngine
                        pz = PrometheusZeroEngine(mcp_server=self, runtime_ref=rt)
                        self._prometheus_zero_local = pz
                note = str(args.get("task_note") or f"commit_verify:{runner}:{','.join(changed_files[:4])}")
                hv = pz.harvest_verified_trajectory(
                    repo,
                    prompt_or_error=note,
                    winning_action={
                        "type": "commit_verify_pass",
                        "runner": runner,
                        "execution_node": out.get("execution_node", "local"),
                        "changed_files": changed_files[:16],
                        "blake2s": digest,
                    },
                    verify_cmd=str(exec_cmd or ""),
                    passed=True,
                )
                out["cerebellum_harvested"] = bool(hv.get("stored") or hv.get("duplicate"))
            except Exception:
                pass

        self.cortex.record_tool_outcome(
            cid,
            nrepo,
            "chimera_commit_verify",
            {"changed_files": changed_files, "cmd": str(exec_cmd or "")},
            bool(out["ok"]),
            error="" if out["ok"] else (out.get("stderr") or out.get("stdout") or "verify_failed")[:240],
        )
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if before.reusable:
            with self._lock:
                if reason:
                    self._verify_cache.pop(digest, None)
                else:
                    self._verify_cache[digest] = (time.monotonic(), deepcopy(out))
                    self._verify_cache.move_to_end(digest)
                    while len(self._verify_cache) > 64:
                        self._verify_cache.popitem(last=False)
        if (args.get("nano_test_zoom") is True and not args.get("_preserve_full_verify_output")
                and exec_cmd is not None and not syntax_errors and out.get("execution_node") == "local"):
            try:
                from .nano_review import summarize_verification
                summarize_verification(out, raw_out, raw_err)
            except (ValueError, TypeError, UnicodeError):
                # A presentation error must not replace the underlying verdict.
                pass
        if bool(args.get("_preserve_full_verify_output", False)) and exec_cmd is not None:
            if len(raw_out) > 4000:
                out["_full_raw_stdout"] = raw_out[:262_144]
            if len(raw_err) > 2000:
                out["_full_raw_stderr"] = raw_err[:131_072]
        return out

    def _tool_hive_cortex(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action") or "status").strip().lower()

        if action == "agent_cycle":
            from .agent_cycle import run_cycle
            return run_cycle(self, self._resolve_repo_for_call(args), args)

        if action == "lease":
            repo = self._resolve_repo_for_call(args)
            res = self.hive.acquire_lease(
                agent_id=str(args.get("agent_id") or "mcp-agent"),
                repo=repo,
                files=list(args.get("files") or []),
                intent=str(args.get("intent") or ""),
                ttl_s=float(args.get("ttl_s") or 120.0),
                hard_lock=bool(args.get("hard_lock", False)),
            )
            ab = self._repo_repairs(repo.as_posix(), 4)
            res["antibodies"] = ab
            return res

        if action == "release":
            raw_repo = str(args.get("repo") or "").strip() or None
            repo = _resolve_safe_repo(raw_repo) if raw_repo else None
            return self.hive.release_lease(
                agent_id=str(args.get("agent_id") or "mcp-agent"),
                repo=repo,
            )

        if action == "status":
            raw_repo = str(args.get("repo") or "").strip() or None
            repo = _resolve_safe_repo(raw_repo) if raw_repo else None
            return {
                "ok": True,
                "hive": self.hive.status(repo=repo),
                "akashic": self.cortex.status(),
                "iron_cage": self.iron_cage.status(),
                "precog": self.precog.status(),
                "tournament": self.tournament.status(),
                "sessions": self.sessions.status(),
            }

        if action == "put_capsule":
            repo = self._resolve_repo_for_call(args)
            nrepo = str(repo).replace("\\", "/")
            rel_path = str(args.get("rel_path") or "").strip().replace("\\", "/").lstrip("./")
            symbol = str(args.get("symbol") or "").strip()
            summary = str(args.get("summary") or "").strip()
            if not rel_path or not symbol or not summary:
                raise ValueError("put_capsule requires `rel_path`, `symbol`, and `summary`")
            sha = str(args.get("file_sha256") or "").strip()
            if not sha:
                target, rel_path = _confine_path(repo, rel_path)
                sha = _sha256_file(target) if target.is_file() else hashlib.sha256(b"").hexdigest()
            from .cpu_oracle import compact_runtime_shape

            raw_shape = args.get("runtime_shape")
            shape_str = compact_runtime_shape(raw_shape) if raw_shape is not None else ""
            return self.cortex.put_symbol_capsule(
                nrepo,
                rel_path,
                sha,
                symbol,
                summary,
                list(args.get("invariants") or []),
                line_range=str(args.get("line_range") or ""),
                author=str(args.get("agent_id") or "mcp-agent"),
                runtime_shape=shape_str,
            )

        if action == "recall_capsules":
            repo = self._resolve_repo_for_call(args)
            nrepo = str(repo).replace("\\", "/")
            file_hashes = dict(args.get("file_hashes") or {})
            if not file_hashes:
                for rel in list(args.get("files") or []):
                    target, clean_rel = _confine_path(repo, str(rel))
                    if target.is_file():
                        file_hashes[clean_rel] = _sha256_file(target)
            limit = min(32, max(1, int(args.get("limit") or 8)))
            if "files" not in args and "file_hashes" not in args:
                caps = self._recent_capsules(repo, limit)
            else:
                caps = self.cortex.recall_for_files(nrepo, file_hashes, limit=limit)
            return {"ok": True, "repo": nrepo, "count": len(caps), "capsules": caps}

        if action == "antibodies":
            q = str(args.get("query") or "").strip()
            limit = min(32, max(1, int(args.get("limit") or 5)))
            if not q and args.get("repo"):
                q = self._resolve_repo_for_call(args).as_posix()
                hits = self._repo_repairs(q, limit)
            else:
                hits = self.cortex.match_antibodies(q, limit=limit) if q else []
            return {"ok": True, "query": q, "count": len(hits), "antibodies": hits, "cortex": self.cortex.status()}

        if action == "tournament_run":
            if bool(args.get("promote")) and args.get("tournament_id"):
                return self.tournament.promote_winner(str(args["tournament_id"]))
            repo = self._resolve_repo_for_call(args)
            return self.tournament.run(
                repo=repo,
                candidates=list(args.get("candidates") or []),
                oracle_cmd=args.get("oracle_cmd"),
                timeout_s=float(args.get("timeout_s") or 30.0),
                isolation=str(args.get("isolation") or "auto"),
            )

        if action == "cage_status":
            sweep_res = self.iron_cage.cage_sweep_agent_children() if bool(args.get("sweep")) else None
            st = self.iron_cage.status()
            if sweep_res is not None:
                st["sweep"] = sweep_res
            return st

        if action == "release_status":
            rc = self._get_release_conductor()
            return rc.status()

        if action == "release_stage":
            rc = self._get_release_conductor()
            repo = self._resolve_repo_for_call(args)
            return rc.stage_release(
                repo,
                epoch=args.get("epoch") or None,
                verify=bool(args.get("verify", True)),
                write_desired=bool(args.get("write_desired", False)),
            )

        if action == "release_replicate":
            rc = self._get_release_conductor()
            epoch = str(args.get("epoch") or "").strip()
            peer_url = str(args.get("peer_url") or "").strip()
            if not epoch or not peer_url:
                raise ValueError("release_replicate requires both 'epoch' and 'peer_url'")
            return rc.replicate_to_peer(epoch, peer_url, write_desired=bool(args.get("write_desired", True)))

        if action == "blocker_alerts":
            rt = getattr(self, "_runtime_ref", None)
            hooks = getattr(rt, "hooks", None) if rt is not None else None
            repo_q = str(args.get("repo") or "").strip() or None
            alerts = hooks.list_blocker_alerts(repo=repo_q) if hooks is not None else []
            return {"ok": True, "count": len(alerts), "alerts": alerts}

        if action == "context_hygiene":
            from .release_conductor import context_hygiene_audit

            repo_q = str(args.get("repo") or "").strip()
            return context_hygiene_audit([repo_q] if repo_q else [])

        if action in (
            "raw_recall",
            "raw_ingest",
            "raw_slice",
            "warm_repl",
            "entropy_audit",
            "raw_arena",
            "swarm_watchdog",
            "shell_guard_status",
        ):
            from ..platform.mnemosyne import get_mnemosyne_core
            mn = get_mnemosyne_core()
            if action == "shell_guard_status":
                return mn.shell_guard.status()
            return mn.dispatch(action, **{k: v for k, v in args.items() if k != "action"})

        if action in (
            "prometheus_status",
            "axioms",
            "axiom_check",
            "epoch_status",
            "epoch_seal",
            "epoch_verify",
            "soak_acquire",
            "soak_release",
            "epoch_promote",
            "worktrees",
            "galileo_status",
            "oracle_probe",
            "phantom_probe",
            "oracle_speculate",
            "morning_brief",
            "ghost_status",
            "ghost_read",
            "spine_status",
        ):
            from ..platform.prometheus import get_prometheus_core
            prom = get_prometheus_core()
            act_norm = "status" if action == "prometheus_status" else action
            return prom.dispatch(act_norm, **{k: v for k, v in args.items() if k != "action"})

        if action == "mnemosyne_genesis":
            mn_exo = self._get_mnemosyne()
            if mn_exo is None:
                return {"ok": False, "error": "mnemosyne_cortex_unavailable"}
            raw_repo = str(args.get("repo") or "").strip()
            if not raw_repo:
                cid = str(args.get("conversation_id") or "").strip() or None
                raw_repo = self.sessions.get_workspace(cid) or ""
            max_chars = max(128, min(16000, int(args.get("max_chars") or 2400)))
            return mn_exo.build_genesis_capsule(raw_repo, max_chars=max_chars)

        if action == "mnemosyne_record":
            mn_exo = self._get_mnemosyne()
            if mn_exo is None:
                return {"ok": False, "error": "mnemosyne_cortex_unavailable"}
            tier = str(args.get("tier") or "").strip()
            content = str(args.get("content") or "").strip()
            if not tier or not content:
                raise ValueError("mnemosyne_record requires `tier` and `content`")
            raw_repo = str(args.get("repo") or "").strip()
            if not raw_repo:
                cid = str(args.get("conversation_id") or "").strip() or None
                raw_repo = self.sessions.get_workspace(cid) or ""
            return mn_exo.record_memory(
                tier,
                raw_repo,
                content,
                rationale=str(args.get("rationale") or ""),
                file_path=str(args.get("file_path") or args.get("rel_path") or ""),
                symbol=str(args.get("symbol") or ""),
                symbol_sha256=str(args.get("symbol_sha256") or args.get("file_sha256") or ""),
                source=str(args.get("source") or "mcp"),
                pinned=args.get("pinned"),
                supersedes_id=args.get("supersedes_id"),
                tags=list(args["tags"]) if isinstance(args.get("tags"), list) else None,
            )

        if action == "mnemosyne_excavate":
            mn_exo = self._get_mnemosyne()
            if mn_exo is None:
                return {"ok": False, "error": "mnemosyne_cortex_unavailable"}
            brain_dir = str(args.get("brain_dir") or "").strip()
            if not brain_dir:
                try:
                    from .hook_router import discover_default_brain_dir
                    brain_dir = discover_default_brain_dir()
                except Exception:
                    brain_dir = ""
            if not brain_dir:
                raise ValueError("mnemosyne_excavate requires `brain_dir`")
            legacy_dir = args.get("legacy_chimera_dir")
            if legacy_dir is None:
                legacy_dir = str(Path.home() / ".chimera")
            return mn_exo.excavate_transcripts(
                brain_dir,
                legacy_chimera_dir=legacy_dir or None,
                limit=max(1, min(1000, int(args.get("limit") or 200))),
            )

        if action == "guard_cycle":
            gd = self._get_guard()
            if gd is None:
                return {"ok": False, "error": "guard_evolver_unavailable"}
            rt = getattr(self, "_runtime_ref", None)
            omega_st = (
                args.get("omega_status")
                if isinstance(args.get("omega_status"), dict)
                else (rt.exocortex_status() if (rt is not None and hasattr(rt, "exocortex_status")) else self.status())
            )
            tquota_reqs = args.get("tquota_requests") if isinstance(args.get("tquota_requests"), list) else []
            return gd.run_shadow_cycle(
                tquota_reqs,
                omega_st,
                codex_endpoint=args.get("codex_endpoint") or None,
                use_codex_arena=bool(args.get("use_codex_arena", False)),
            )

        if action == "exocortex_status":
            rt = getattr(self, "_runtime_ref", None)
            if rt is not None and hasattr(rt, "exocortex_status"):
                return rt.exocortex_status()
            mn_exo = self._get_mnemosyne()
            gd = self._get_guard()
            return {
                "ok": True,
                "akashic": self.cortex.status(),
                "mnemosyne": mn_exo.status() if mn_exo is not None else {"ok": False, "available": False},
                "guard": gd.status() if gd is not None else {"ok": False, "available": False},
                "mcp": self.status(),
                "hive": self.hive.status(),
                "precog": self.precog.status(),
                "sessions": self.sessions.status(),
            }

        if action in ("vsa_recall", "vsa_record", "vsa_status"):
            rt = getattr(self, "_runtime_ref", None)
            sz = getattr(rt, "singularity_zero", None) if rt is not None else None
            if sz is None:
                sz = getattr(self, "_singularity_zero_local", None)
                if sz is None:
                    from .singularity_zero import SingularityZeroEngine
                    sz = SingularityZeroEngine(mcp_server=self, runtime_ref=rt)
                    self._singularity_zero_local = sz
            if action == "vsa_status":
                return sz.vsa_status()
            repo = self._resolve_repo_for_call(args)
            if action == "vsa_record":
                return sz.vsa_record_episode(
                    repo,
                    str(args.get("query") or args.get("symptom") or ""),
                    files=list(args.get("files") or []),
                    symbols=list(args.get("symbols") or []),
                    resolution=str(args.get("resolution") or args.get("summary") or ""),
                    verify_cmd=str(args.get("verify_cmd") or ""),
                    reward=float(args.get("reward") or 1.0),
                )
            return sz.vsa_recall_episode(
                repo,
                str(args.get("query") or args.get("prompt") or ""),
                top_k=int(args.get("top_k") or args.get("limit") or 3),
                min_similarity=float(args.get("min_similarity") or 0.525),
                max_chars=int(args.get("max_chars") or 1300),
            )

        if action in ("run_pipeline", "codex_scout", "codex_fix", "auto_scout", "verify_shadow", "synapse_status", "cla_worker"):
            rt = getattr(self, "_runtime_ref", None)
            hs = getattr(rt, "hyper_synapse", None) if rt is not None else None
            if hs is None:
                hs = getattr(self, "_hyper_synapse_local", None)
                if hs is None:
                    from .hyper_synapse import HyperSynapseEngine
                    hs = HyperSynapseEngine(mcp_server=self, runtime_ref=rt)
                    self._hyper_synapse_local = hs
            if action == "synapse_status":
                return hs.thermal_status(
                    tquota_admin_url=str(args.get("tquota_admin_url") or "").strip() or None,
                )
            if action == "cla_worker":
                repo = self._resolve_repo_for_call(args)
                return hs.cla_worker(
                    repo,
                    str(args.get("task") or args.get("query") or ""),
                    files=list(args.get("files") or []),
                    symbols=list(args.get("symbols") or []),
                    target_model=str(args.get("target_model") or "claude-sonnet-4-6"),
                    relay_url=str(args.get("relay_url") or "").strip() or None,
                    timeout_s=float(args.get("timeout_s") or 25.0),
                    max_chars=int(args.get("max_chars") or 4000),
                )
            if action == "run_pipeline":
                repo = self._resolve_repo_for_call(args)
                return hs.run_pipeline(
                    repo,
                    list(args.get("steps") or []),
                    conversation_id=str(args.get("conversation_id") or ""),
                    agent_id=str(args.get("agent_id") or "hyper-synapse"),
                    max_result_bytes=int(args.get("max_result_bytes") or 2560),
                    on_fail=str(args.get("on_fail") or "stop"),
                )
            if action == "auto_scout":
                repo = self._resolve_repo_for_call(args)
                return hs.auto_scout(
                    repo,
                    list(args.get("files") or []),
                    str(args.get("task") or args.get("query") or ""),
                    symbols=list(args.get("symbols") or []),
                    min_files=int(args.get("min_files") or 4),
                    relay_url=str(args.get("relay_url") or args.get("codex_endpoint") or "").strip() or None,
                    tquota_admin_url=str(args.get("tquota_admin_url") or "").strip() or None,
                    target_model=str(args.get("target_model") or "gpt-6-luna"),
                    timeout_s=float(args.get("timeout_s") or 20.0),
                    conversation_id=str(args.get("conversation_id") or ""),
                )
            if action == "verify_shadow":
                repo = self._resolve_repo_for_call(args)
                return hs.verify_shadow(
                    repo,
                    str(args.get("error_log") or args.get("content") or ""),
                    changed_files=list(args.get("changed_files") or args.get("files") or []),
                    min_log_chars=int(args.get("min_log_chars") or 4000),
                    relay_url=str(args.get("relay_url") or args.get("codex_endpoint") or "").strip() or None,
                    tquota_admin_url=str(args.get("tquota_admin_url") or "").strip() or None,
                    target_model=str(args.get("target_model") or "gpt-6-luna"),
                    timeout_s=float(args.get("timeout_s") or 20.0),
                    conversation_id=str(args.get("conversation_id") or ""),
                )
            repo = self._resolve_repo_for_call(args)
            mode = "fix" if action == "codex_fix" else "scout"
            return hs.codex_hand(
                repo,
                str(args.get("task") or args.get("query") or ""),
                mode=mode,
                files=list(args.get("files") or []),
                symbols=list(args.get("symbols") or []),
                relay_url=str(args.get("relay_url") or args.get("codex_endpoint") or "").strip() or None,
                target_model=str(args.get("target_model") or "gpt-6-luna"),
                timeout_s=float(args.get("timeout_s") or 20.0),
                conversation_id=str(args.get("conversation_id") or ""),
            )

        if action in (
            "hologram_pack",
            "distill_log",
            "precog_bundle",
            "superposition_run",
            "draft_gate",
            "cerebellum_harvest",
            "cerebellum_status",
            "prometheus_zero_status",
            "darwin_evolve",
            "darwin_status",
            "hotspot_report",
            "native_xray_status",
        ):
            if action in ("hotspot_report", "native_xray_status"):
                from .hotspot_recorder import get_hotspot_recorder
                from .native_xray import native_xray_status
                nx = native_xray_status()
                if action == "native_xray_status":
                    return {"ok": True, **nx}
                rep = get_hotspot_recorder().report(
                    threshold_pct=float(args["threshold_pct"]) if args.get("threshold_pct") is not None else None
                )
                rep["native_xray"] = nx
                return rep
            rt = getattr(self, "_runtime_ref", None)
            if action in ("darwin_evolve", "darwin_status"):
                dw = getattr(rt, "darwin", None) if rt is not None else None
                if dw is None:
                    dw = getattr(self, "_darwin_local", None)
                    if dw is None:
                        from .darwin_evolver import ChimeraDarwinEvolver
                        dw = ChimeraDarwinEvolver(mnemosyne=self._get_mnemosyne())
                        self._darwin_local = dw
                if action == "darwin_status":
                    return dw.status()
                return dw.evolve_cycle(
                    observed_metrics=args.get("observed_metrics") if isinstance(args.get("observed_metrics"), dict) else None,
                    tquota_admin_url=str(args.get("tquota_admin_url") or "").strip() or None,
                    push_policy=bool(args.get("push_policy", True)),
                    aa_samples=args.get("aa_samples") if isinstance(args.get("aa_samples"), dict) else None,
                    require_aa_gate=bool(args.get("require_aa_gate", False)),
                )
            pz = getattr(rt, "prometheus_zero", None) if rt is not None else None
            if pz is None:
                pz = getattr(self, "_prometheus_zero_local", None)
                if pz is None:
                    from .prometheus_zero import PrometheusZeroEngine
                    pz = PrometheusZeroEngine(mcp_server=self, runtime_ref=rt)
                    self._prometheus_zero_local = pz
            if action == "prometheus_zero_status":
                return pz.status()
            if action == "cerebellum_status":
                return pz.cerebellum_status()
            repo = self._resolve_repo_for_call(args)
            if action == "hologram_pack":
                return pz.build_hologram_turn0_pack(
                    repo,
                    str(args.get("prompt") or args.get("query") or ""),
                    max_chars=int(args.get("max_chars") or 2400),
                    max_files=int(args.get("max_files") or 4),
                )
            if action == "distill_log":
                return pz.distill_failure_log(
                    repo,
                    str(args.get("error_log") or args.get("log") or ""),
                    max_chars=int(args.get("max_chars") or 1400),
                    traceback_lines=int(args.get("traceback_lines") or 16),
                )
            if action == "precog_bundle":
                return pz.build_precog_bundle(
                    repo,
                    list(args.get("paths") or args.get("files") or []),
                    symbols=list(args.get("symbols") or []),
                    max_chars=int(args.get("max_chars") or 1200),
                )
            if action == "superposition_run":
                return pz.run_superposition_tournament(
                    repo,
                    list(args.get("candidates") or []),
                    args.get("verify_cmd") or args.get("cmd") or "",
                    timeout_s=float(args.get("timeout_s") or 45.0),
                    auto_commit=bool(args.get("auto_commit", True)),
                    task_note=str(args.get("task_note") or ""),
                )
            if action == "draft_gate":
                return pz.evaluate_draft_proposal(
                    repo,
                    list(args.get("draft_edits") or args.get("edits") or []),
                    args.get("verify_cmd") or args.get("cmd") or "",
                    prompt_or_error=str(args.get("prompt") or args.get("task_note") or ""),
                    timeout_s=float(args.get("timeout_s") or 45.0),
                    auto_commit=bool(args.get("auto_commit", True)),
                    proposer=str(args.get("proposer") or "cerebellum-draft-svhome"),
                )
            return pz.harvest_verified_trajectory(
                repo,
                str(args.get("prompt") or args.get("error") or ""),
                dict(args.get("action_payload") or args.get("winning_action") or {}),
                verify_cmd=str(args.get("verify_cmd") or ""),
                passed=bool(args.get("passed", True)),
            )

        if action in (
            "singularity_status",
            "crystal_publish",
            "crystal_recall",
            "eagle_materialize",
            "eagle_pop",
            "cerebellum_presolve",
            "reflex_audit",
        ):
            rt = getattr(self, "_runtime_ref", None)
            sz = getattr(rt, "singularity_zero", None) if rt is not None else None
            if sz is None:
                sz = getattr(self, "_singularity_zero_local", None)
                if sz is None:
                    from .singularity_zero import SingularityZeroEngine
                    sz = SingularityZeroEngine(mcp_server=self, runtime_ref=rt)
                    self._singularity_zero_local = sz
            if action == "singularity_status":
                return sz.status()
            repo = self._resolve_repo_for_call(args)
            if action == "reflex_audit":
                return sz.reflex_audit(repo)
            if action == "crystal_publish":
                return sz.publish_crystal(
                    repo,
                    session_id=str(args.get("session_id") or ""),
                    crystal_text=str(args.get("crystal_text") or args.get("text") or ""),
                    files=list(args.get("files") or []),
                    symbols=list(args.get("symbols") or []),
                )
            if action == "crystal_recall":
                return sz.recall_crystal(
                    repo,
                    exclude_session_id=str(args.get("exclude_session_id") or args.get("session_id") or ""),
                )
            if action == "eagle_materialize":
                return sz.materialize_eagle_stash(
                    repo,
                    str(args.get("session_id") or "default"),
                    list(args.get("paths") or args.get("files") or []),
                    symbols=list(args.get("symbols") or []),
                    max_chars=int(args.get("max_chars") or 1100),
                )
            if action == "eagle_pop":
                return sz.pop_eagle_stash(repo, str(args.get("session_id") or "default"))
            return sz.cerebellum_presolve(
                repo,
                str(args.get("task") or args.get("prompt") or args.get("query") or ""),
                paths=list(args.get("paths") or args.get("files") or []),
                error_log=str(args.get("error_log") or ""),
                tier1_url=str(args.get("tier1_url") or "").strip() or None,
                model=str(args.get("model") or "").strip() or None,
                max_chars=int(args.get("max_chars") or 1800),
                timeout_s=float(args.get("timeout_s") or 8.0),
            )

        if action == "quota_radar_status":
            qs = self._get_quota_shield()
            cid_q = str(args.get("cid") or args.get("conversation_id") or "").strip() or None
            return qs.status(cid=cid_q)

        if action == "quota_slayer_status":
            from .agy_quota_slayer import get_agy_quota_slayer
            return get_agy_quota_slayer().status()

        if action == "ssd_status":
            from ..platform.ssd_immortality import get_ssd_immortality_hub
            inc_m = bool(args.get("include_mirage", True))
            return get_ssd_immortality_hub().status(include_mirage=inc_m, apply_guillotine=False)

        if action == "ssd_guillotine":
            from ..platform.ssd_immortality import get_ssd_immortality_hub
            return get_ssd_immortality_hub().guillotine.scan(apply=bool(args.get("apply", True)))

        if action == "retrieval_status":
            from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
            return get_mesh_retrieval_fabric().status()

        if action == "vram_mount":
            from ..platform.vram_live_twin import get_vram_live_twin
            rp_m = str(args.get("repo") or "").strip()
            return get_vram_live_twin().mount(rp_m, start_watcher=bool(args.get("start_watcher", True)))

        if action == "semantic_search":
            from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
            fab = get_mesh_retrieval_fabric()
            if fab.l1._stats["chunks_indexed"] == 0 and args.get("repo"):
                fab.l1.index_repo(str(args.get("repo")))
            return fab.l1.search(
                str(args.get("query") or ""),
                top_k=int(args.get("top_k") or 5),
                include_callgraph=bool(args.get("include_callgraph", True)),
            )

        if action == "l2_recall":
            from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
            return get_mesh_retrieval_fabric().l2_query_federated(
                str(args.get("query") or ""),
                scope=str(args.get("scope") or "all"),
                limit=int(args.get("limit") or 6),
            )

        if action == "autonomy_status":
            from ..platform.autonomy_ladder import get_autonomy_ladder_hub
            return get_autonomy_ladder_hub().status()

        if action == "synthetic_scout":
            from .reflex_autonomy import get_reflex_autonomy_hub
            return get_reflex_autonomy_hub().scout.scout(
                str(args.get("query") or ""),
                repo=str(args.get("repo") or "."),
                urls=list(args.get("urls") or []) or None,
                max_bytes=int(args.get("max_bytes") or 2048),
                include_l2=bool(args.get("include_l2", True)),
            )

        if action == "reflex_run":
            from .reflex_autonomy import get_reflex_autonomy_hub
            return get_reflex_autonomy_hub().reflex.run_macro(
                str(args.get("name") or "repo_health_and_ssd_audit"),
                repo=str(args.get("repo") or ""),
                params=dict(args.get("params") or {}),
            )

        if action == "micro_doctor":
            from .reflex_autonomy import get_reflex_autonomy_hub
            if args.get("file_path"):
                return get_reflex_autonomy_hub().doctor.heal_file(
                    str(args.get("file_path")),
                    str(args.get("error_text") or ""),
                    dry_run=bool(args.get("dry_run", True)),
                )
            return get_reflex_autonomy_hub().doctor.diagnose_error(str(args.get("error_text") or ""))

        if action == "tquota_lane":
            from ..platform.autonomy_ladder import get_autonomy_ladder_hub
            return get_autonomy_ladder_hub().switchboard.dispatch(
                str(args.get("lane") or "scout"),
                str(args.get("task") or args.get("payload") or ""),
                frame_id=str(args.get("frame_id") or ""),
                dry_run=bool(args.get("dry_run", True)),
            )

        if action == "cognitive_frame":
            from ..platform.autonomy_ladder import get_autonomy_ladder_hub
            hub_cf = get_autonomy_ladder_hub().frames
            sub_op = str(args.get("op") or "create").strip().lower()
            if sub_op == "sibling":
                return hub_cf.post_sibling_note(
                    str(args.get("frame_id") or ""),
                    agent=str(args.get("agent") or "worker"),
                    kind=str(args.get("kind") or "fact"),
                    note=str(args.get("note") or ""),
                )
            if sub_op == "capsule":
                return hub_cf.seal_mutation_capsule(
                    str(args.get("frame_id") or ""),
                    lane=str(args.get("lane") or "worker"),
                    tier_used=str(args.get("tier_used") or "T0"),
                    files_changed=list(args.get("files_changed") or []),
                    tests_passed=bool(args.get("tests_passed", False)),
                    findings=list(args.get("findings") or []),
                )
            if sub_op == "read":
                return hub_cf.read_frame(str(args.get("frame_id") or ""))
            return hub_cf.create_frame(
                goal=str(args.get("goal") or ""),
                repo=str(args.get("repo") or ""),
                pinned_symbols=list(args.get("pinned_symbols") or []),
            )

        if action == "escalate":
            from ..platform.autonomy_ladder import get_autonomy_ladder_hub
            return get_autonomy_ladder_hub().escalate(
                kind=str(args.get("kind") or "scout"),
                query_or_error=str(args.get("query") or args.get("error_text") or ""),
                repo=str(args.get("repo") or ""),
                file_path=str(args.get("file_path") or ""),
                macro_name=str(args.get("macro_name") or ""),
                lane=str(args.get("lane") or "scout"),
                allow_t2_live=bool(args.get("allow_t2_live", False)),
            )

        if action == "exoskeleton_status":
            from ..platform.screensaver_darwin import get_screensaver_darwin
            from ..platform.speculative_zygote import get_speculative_executor
            from ..platform.time_travel_cow import get_time_travel_workspace
            return {
                "ok": True,
                "schema": "chimera.exoskeleton.v1",
                "speculative_zygote": get_speculative_executor().status(),
                "time_travel": get_time_travel_workspace().status(),
                "screensaver_darwin": get_screensaver_darwin().status(),
            }

        if action == "context_for_intent":
            from .hyper_verbs import context_for_intent
            return context_for_intent(
                str(args.get("intent") or args.get("query") or ""),
                repo=str(args.get("repo") or "."),
                max_bytes=int(args.get("max_bytes") or 3200),
            )

        if action == "edit_and_prove":
            from .hyper_verbs import edit_and_prove
            return edit_and_prove(
                str(args.get("repo") or "."),
                list(args.get("edits") or []),
                tests=list(args.get("tests") or []) or None,
                auto_heal=bool(args.get("auto_heal", True)),
                rollback_on_fail=bool(args.get("rollback_on_fail", True)),
            )

        if action == "verify_and_ship":
            from .hyper_verbs import verify_and_ship
            return verify_and_ship(
                str(args.get("repo") or "."),
                tests=list(args.get("tests") or []) or None,
                epoch=args.get("epoch"),
                stage=bool(args.get("stage", False)),
            )

        if action == "time_travel":
            from ..platform.time_travel_cow import get_time_travel_workspace
            tm = get_time_travel_workspace()
            sub = str(args.get("op") or "status").strip().lower()
            if sub == "snapshot":
                return tm.snapshot(str(args.get("repo") or "."), list(args.get("files") or []), label=str(args.get("label") or "mcp"))
            if sub == "rollback":
                return tm.rollback(str(args.get("snapshot_id") or ""))
            if sub == "diff":
                return tm.diff(str(args.get("snapshot_id") or ""))
            return tm.status()

        if action == "zygote_test":
            from ..platform.speculative_zygote import get_speculative_executor
            return get_speculative_executor().zygote.run_tests(
                str(args.get("repo") or "."),
                list(args.get("pytest_args") or []),
                edited_files=list(args.get("edited_files") or []) or None,
                use_proof_cache=bool(args.get("use_proof_cache", True)),
            )

        if action == "darwin_audit":
            from ..platform.screensaver_darwin import get_screensaver_darwin
            return get_screensaver_darwin().run_idle_audit(force=bool(args.get("force", False)))

        if action == "codex_hand":
            from .agy_quota_slayer import get_agy_quota_slayer
            return get_agy_quota_slayer().codex_hand.run_task(
                task=str(args.get("task") or ""),
                mode=str(args.get("mode") or "scout"),
                repo=str(args.get("repo") or ""),
                files=list(args.get("files") or []),
                model=str(args.get("model") or "gpt-6.2-sol"),
                timeout_s=float(args.get("timeout_s") or 45.0),
            )

        if action == "dom_distill":
            from .agy_quota_slayer import distill_url_zero_vision
            return distill_url_zero_vision(
                str(args.get("url") or ""),
                max_chars=int(args.get("max_chars") or 2400),
                timeout_s=float(args.get("timeout_s") or 8.0),
            )

        if action == "quota_pacer_check":
            qs = self._get_quota_shield()
            cid_q = str(args.get("cid") or args.get("conversation_id") or "").strip()
            repo_q = str(args.get("repo") or "").strip()
            req_w = int(args.get("requested_workers") or 1)
            act_w = int(args["active_workers"]) if args.get("active_workers") is not None else None
            return qs.pacer_check(cid=cid_q, repo=repo_q, requested_workers=req_w, active_workers=act_w)

        if action == "stream_continuation":
            qs = self._get_quota_shield()
            rec = qs.record_stream_continuation(
                output_tokens=int(args.get("output_tokens") or args.get("outputTokens") or 0),
                stream_calls=int(args.get("stream_calls") or args.get("streamCalls") or 1),
                turns=int(args.get("turns") or 1),
            )
            rec["pure_gemini_economics"] = qs.status().get("pure_gemini_economics")
            return rec

        if action == "trajectory_crystallize":
            qs = self._get_quota_shield()
            cid_q = str(args.get("cid") or args.get("conversation_id") or "default").strip() or "default"
            repo_q = str(args.get("repo") or self.sessions.get_workspace(cid_q) or "").strip()
            rt = getattr(self, "_runtime_ref", None)
            sing = getattr(rt, "_singularity_zero", None) if rt is not None else None
            return qs.crystallize_session(
                cid_q,
                repo=repo_q,
                cortex=self.cortex,
                singularity=sing,
                reason=str(args.get("reason") or "manual"),
                max_chars=int(args.get("max_chars") or 2200),
                auto=False,
            )

        if action == "prompt_hygiene_report":
            from .quota_shield import QuotaShieldEngine
            repo_q = str(args.get("repo") or "").strip()
            return QuotaShieldEngine.prompt_hygiene_report([repo_q] if repo_q else [])

        if action == "oauth_sovereignty_audit":
            return self._get_quota_shield().oauth_sovereignty_audit()

        if action == "harness_seismograph":
            return self._get_quota_shield().harness_seismograph()

        if action == "batch_audit":
            from .serial_coroner import audit_brain_dir

            b_dir = str(args.get("brain_dir") or "").strip() or None
            lim = max(1, min(100, int(args.get("limit") or 20)))
            return audit_brain_dir(brain_dir=b_dir, limit=lim)

        if action == "psychic_trailer_stats":
            rt = getattr(self, "_runtime_ref", None)
            hr = self._probe_services(rt)
            if hr is not None and hasattr(hr, "psychic_trailer_stats"):
                return hr.psychic_trailer_stats()
            return {"ok": True, "enabled": os.environ.get("CHIMERA_PSYCHIC_TRAILER", "1") != "0", "loaded": False}

        if action == "hook_atp_audit":
            from .serial_coroner import audit_hook_atp

            b_dir = str(args.get("brain_dir") or "").strip() or None
            lim = max(1, min(100, int(args.get("limit") or 20)))
            return audit_hook_atp(brain_dir=b_dir, limit=lim)

        if action == "quota_auction":
            qs = self._get_quota_shield()
            cid_q = str(args.get("cid") or args.get("conversation_id") or args.get("agent_id") or "").strip()
            win_c = float(args.get("win_commit_pct") or 0.0)
            if win_c <= 0.0:
                win_c = _current_win_commit_pct()
            return qs.auction_quota(
                cid=cid_q,
                role=str(args.get("role") or "auto"),
                requested_workers=int(args.get("requested_workers") or 1),
                win_commit_pct=win_c,
            )

        if action == "contract_check":
            from .contract_gate import check_python_contracts

            repo = self._resolve_repo_for_call(args)
            files_in = list(args.get("files") or [])
            staged_map: dict[str, str] = {}
            for raw_f in files_in[:16]:
                target, clean_rel = _confine_path(repo, str(raw_f))
                if target.is_file() and clean_rel.lower().endswith(".py"):
                    staged_map[clean_rel] = target.read_text(encoding="utf-8", errors="replace")
            return check_python_contracts(repo, staged_map)

        if action in ("overdrive_status", "wire_twin"):
            from .codex_overdrive import get_codex_overdrive, simulate_http2_wire_stalls
            if action == "overdrive_status":
                return get_codex_overdrive().status()
            raw_assets = args.get("reads") or args.get("files") or []
            norm_assets = [
                a if isinstance(a, dict) else {"path": str(a)}
                for a in (raw_assets if isinstance(raw_assets, list) else [])
            ]
            return simulate_http2_wire_stalls(
                norm_assets,
                bandwidth_mbps=float(args.get("bandwidth_mbps") or 1.6),
                rtt_ms=float(args.get("rtt_ms") or 150.0),
                cpu_slowdown=float(args.get("cpu_slowdown") or 4.0),
            )

        if action in ("sentinel_status", "sentinel_sync"):
            from .sentinel_mesh import get_sentinel_mesh_store
            sm = get_sentinel_mesh_store()
            if action == "sentinel_status":
                return sm.status()
            return sm.sync_from_node(
                source_node=str(args.get("caller_source") or args.get("agent_id") or "mcp_client"),
                model_build_tag=str(args.get("model") or ""),
                antibodies=list(args.get("antibodies") or []) if isinstance(args.get("antibodies"), list) else [],
                metrics=dict(args.get("metrics") or {}) if isinstance(args.get("metrics"), dict) else {},
            )

        if action in ("phoenix_pack", "phoenix_reincarnate", "phoenix_claim", "phoenix_status", "lineage_search"):
            from .phoenix_reincarnation import get_phoenix_engine
            phx = get_phoenix_engine()
            qs = self._get_quota_shield()
            cid_q = str(args.get("cid") or args.get("conversation_id") or args.get("agent_id") or "default").strip() or "default"
            repo_q = str(args.get("repo") or self.sessions.get_workspace(cid_q) or self.sessions.get_workspace() or "").strip()
            rt = getattr(self, "_runtime_ref", None)
            hr = getattr(rt, "hooks", None) if rt is not None else None
            mn_ref = getattr(rt, "mnemosyne", None) if rt is not None else None
            hot_c = hr.get_session_hot_coords(cid_q) if (hr is not None and hasattr(hr, "get_session_hot_coords")) else None
            b_dir = Path(str(args["brain_dir"])) if args.get("brain_dir") else None

            if action == "phoenix_status":
                st_p = phx.status(repo=repo_q)
                if cid_q and cid_q != "default":
                    q_sess = qs.status(cid=cid_q).get("session") or {}
                    st_p["viscosity"] = phx.compute_viscosity(
                        cid=cid_q,
                        est_traj_chars=int(args.get("est_traj_chars") or q_sess.get("est_traj_chars") or 0),
                        tool_calls=int(args.get("tool_calls") or q_sess.get("tool_calls") or 0),
                        invocations=int(q_sess.get("invocations") or 0),
                        compacted=bool(args.get("compacted", False)),
                    )
                return st_p

            if action == "lineage_search":
                return phx.lineage_search(
                    str(args.get("query") or args.get("content") or ""),
                    lineage_id=str(args.get("lineage_id") or ""),
                    repo=repo_q,
                    limit=int(args.get("limit") or 5),
                )

            if action == "phoenix_claim":
                return phx.claim_pending_soul(
                    cid_q,
                    repo_q,
                    soul_id=str(args.get("soul_id") or ""),
                    target_species=str(args.get("caller_source") or "mcp_claim"),
                    hive=self.hive,
                )

            if action == "phoenix_pack":
                return phx.pack_soul_crystal(
                    cid_q,
                    repo_q,
                    mission=str(args.get("mission") or args.get("summary") or args.get("intent") or ""),
                    next_steps=list(args.get("next_steps") or []),
                    origin_species=str(args.get("caller_source") or "antigravity"),
                    hot_coords=hot_c,
                    hive=self.hive,
                    mnemosyne=mn_ref,
                    quota_shield=qs,
                    brain_dir=b_dir,
                    max_chars=int(args.get("max_chars") or 3800),
                )

            return phx.reincarnate_session(
                cid_q,
                repo_q,
                mission=str(args.get("mission") or args.get("summary") or args.get("intent") or ""),
                next_steps=list(args.get("next_steps") or []),
                caller_source=str(args.get("caller_source") or "antigravity"),
                spawn_antigravity=bool(args.get("spawn_antigravity", False)),
                archive_old=bool(args.get("archive_old", True)),
                title=str(args.get("title") or ""),
                model=str(args.get("model") or ""),
                project_id=str(args.get("project_id") or ""),
                environment_id=str(args.get("environment_id") or ""),
                ls_address=str(args.get("ls_address") or ""),
                csrf_token=str(args.get("csrf_token") or ""),
                hot_coords=hot_c,
                hive=self.hive,
                mnemosyne=mn_ref,
                quota_shield=qs,
                brain_dir=b_dir,
            )

        if action == "blackboard_post":
            qs = self._get_quota_shield()
            repo_q = str(args.get("repo") or self.sessions.get_workspace() or "").strip()
            peer_u = str(args.get("peer_url") or self._default_peer_url()).strip()
            return qs.blackboard_post(
                repo=repo_q,
                topic=str(args.get("topic") or "handoff"),
                summary=str(args.get("summary") or args.get("content") or ""),
                author_agent=str(args.get("author_agent") or args.get("agent_id") or "agent"),
                origin_node=str(args.get("origin_node") or ""),
                files=list(args.get("files") or []),
                file_hashes=args.get("file_hashes") if isinstance(args.get("file_hashes"), dict) else None,
                verify_verdict=str(args.get("verify_verdict") or ""),
                cortex=self.cortex,
                peer_url=peer_u,
                replicate=bool(args.get("replicate", False)),
                persist_snapshot=True,
            )

        if action == "blackboard_read":
            qs = self._get_quota_shield()
            return qs.blackboard_read(
                repo=str(args.get("repo") or ""),
                topic=str(args.get("topic") or ""),
                exclude_agent=str(args.get("exclude_agent") or ""),
                since_seq=int(args.get("since_seq") or 0),
                limit=int(args.get("limit") or 12),
            )

        if action == "blackboard_sync":
            qs = self._get_quota_shield()
            peer_u = str(args.get("peer_url") or self._default_peer_url()).strip()
            return qs.blackboard_sync(
                peer_url=peer_u,
                repo=str(args.get("repo") or ""),
                timeout_s=float(args.get("timeout_s") or 3.0),
                persist_snapshot=True,
            )

        if action == "trinity_sync":
            qs = self._get_quota_shield()
            repo_q = str(args.get("repo") or "").strip()
            peer_u = str(args.get("peer_url") or self._default_peer_url()).strip()
            local_bb = qs.blackboard_read(repo=repo_q, limit=64)
            snap_file = qs._persist_blackboard_snapshot(local_bb["entries"])
            peer_sync = (
                qs.blackboard_sync(peer_url=peer_u, repo=repo_q, timeout_s=float(args.get("timeout_s") or 3.5))
                if peer_u
                else {"ok": False, "skipped": True, "reason": "no_peer_configured"}
            )
            sov = qs.oauth_sovereignty_audit()
            colab_bin_present = bool(
                (Path.home() / ".local" / "bin" / ("colab.exe" if os.name == "nt" else "colab")).exists()
            )
            return {
                "ok": True,
                "local_node": qs.node_name,
                "sovereignty": sov,
                "peer_sync": peer_sync,
                "colab_bridge": {
                    "snapshot_exported": bool(snap_file),
                    "snapshot_path": snap_file,
                    "colab_cli_present": colab_bin_present,
                    "zero_consumer_oauth": True,
                },
                "blackboard_total": qs.status().get("blackboard_entries", 0),
            }

        if action == "turn_transaction":
            return self._execute_turn_transaction(args)

        if action == "chrono_precog":
            sub = str(args.get("subaction") or "status").strip().lower()
            if sub == "schedule":
                repo = self._resolve_repo_for_call(args)
                return self._get_chrono().schedule_speculative_verify(
                    repo,
                    list(args.get("changed_files") or []),
                    conversation_id=str(args.get("conversation_id") or ""),
                    offload=str(args.get("offload") or "auto"),
                )
            return self._get_chrono().status()

        if action == "roslyn_check":
            from .roslyn_zygote import get_roslyn_zygote

            if str(args.get("subaction") or "").lower() == "status":
                return get_roslyn_zygote().status()
            repo = self._resolve_repo_for_call(args)
            fp = str(args.get("path") or args.get("file_path") or "").strip()
            if not fp:
                raise ValueError("roslyn_check requires `path`")
            return get_roslyn_zygote().check_semantics(repo, fp, content=args.get("content"))

        if action == "quota_compress":
            qc = self._get_quota_4x()
            if str(args.get("subaction") or "").lower() == "status":
                return qc.status()
            txt = args.get("content")
            rel = str(args.get("path") or "").strip()
            if txt is None and rel:
                repo = self._resolve_repo_for_call(args)
                target, rel = _confine_path(repo, rel)
                txt = target.read_text(encoding="utf-8", errors="replace")
            return qc.compress(
                str(txt or ""),
                path=rel,
                focus_symbols=list(args.get("focus_symbols") or []),
                max_chars=int(args.get("max_chars") or 8000),
            )

        if action == "cross_mind_radar":
            radar = self._get_gpu_radar()
            sub = str(args.get("subaction") or "query").strip().lower()
            dev_root = str(args.get("dev_root") or r"E:\DEV")
            if sub == "index":
                return radar.build_index(dev_root, max_repos=int(args.get("max_repos") or 32))
            q = str(args.get("query") or args.get("symbol") or "").strip()
            return radar.query(q, top_k=int(args.get("top_k") or 8), auto_index_root=dev_root)

        if action == "merkle_cas_sync":
            cas = self._get_merkle_cas()
            repo = self._resolve_repo_for_call(args)
            peer_url = str(args.get("peer_url") or self._default_peer_url() or "https://svhome.tail0e4032.ts.net:9781").strip()
            sec = str(args.get("peer_secret") or "").strip()
            if not sec:
                try:
                    from ..platform.peer_guard import load_peer_secret

                    sec = load_peer_secret() or ""
                except Exception:
                    sec = ""
            only_f = list(args.get("files") or []) or None
            return cas.sync_to_peer(repo, peer_url, peer_secret=sec, only_files=only_f)

        if action == "darwin_dream":
            dd = self._get_darwin_dreamer()
            if str(args.get("subaction") or "run").lower() == "read":
                return dd.read_morning_capsules()
            return dd.run_dream_cycle(dev_root=args.get("dev_root"))

        if action == "hgt_vaccine":
            hgt = self._get_hgt_factory()
            sub = str(args.get("subaction") or "sweep").strip().lower()
            if sub == "register":
                return hgt.register_vaccine_from_fix(
                    vaccine_id=str(args.get("vaccine_id") or f"vac_{int(time.time())}"),
                    title=str(args.get("title") or "Custom HGT Vaccine"),
                    ext=str(args.get("ext") or ".py"),
                    old_code=str(args.get("old_code") or ""),
                    new_code=str(args.get("new_code") or ""),
                    severity=str(args.get("severity") or "high"),
                )
            dev_root = str(args.get("dev_root") or (r"E:\DEV" if os.name == "nt" else "/home/svhome/DEV"))
            return hgt.sweep_ecosystem(
                dev_root,
                vaccine_id=args.get("vaccine_id"),
                max_repos=int(args.get("max_repos") or 32),
                max_hits=int(args.get("max_hits") or 40),
            )

        if action == "multiverse_race":
            repo = self._resolve_repo_for_call(args)
            mv = self._get_multiverse()
            vcmd = args.get("verify_cmd") or args.get("cmd")
            if not vcmd:
                raise ValueError("multiverse_race requires `verify_cmd`")
            return mv.run_multiverse(
                repo,
                list(args.get("variants") or []),
                verify_cmd=vcmd,
                timeout_s=float(args.get("timeout_s") or 30.0),
                promote_winner=bool(args.get("promote_winner", False)),
            )

        if action == "native_transmute":
            nt = self._get_native_transmuter()
            py_src = str(args.get("py_source") or args.get("content") or "")
            if not py_src and args.get("path"):
                repo = self._resolve_repo_for_call(args)
                target, _ = _confine_path(repo, str(args["path"]))
                py_src = target.read_text(encoding="utf-8", errors="replace")
            return nt.transmute_and_verify(
                py_src,
                fn_name=args.get("fn_name"),
                scalar_type=str(args.get("scalar_type") or "i64"),
                fuzz_rounds=int(args.get("fuzz_rounds") or 1000),
                bench_loops=int(args.get("bench_loops") or 200),
                max_loop_arg=int(args.get("max_loop_arg") or 500),
            )

        if action == "time_machine":
            tm = self._get_time_machine()
            sub = str(args.get("subaction") or "status").strip().lower()
            repo = self._resolve_repo_for_call(args)
            if sub == "rollback_agent":
                return tm.selective_agent_rollback(
                    repo,
                    target_agent_id=str(args.get("target_agent_id") or args.get("agent_id") or ""),
                    max_frames=int(args.get("max_frames") or 20),
                )
            if sub == "auto_bisect":
                vcmd = args.get("verify_cmd") or args.get("cmd")
                if not vcmd:
                    raise ValueError("auto_bisect requires `verify_cmd`")
                return tm.auto_bisect_regression(
                    repo,
                    vcmd,
                    good_seq=int(args["good_seq"]) if args.get("good_seq") is not None else None,
                    bad_seq=int(args["bad_seq"]) if args.get("bad_seq") is not None else None,
                    timeout_s=float(args.get("timeout_s") or 20.0),
                )
            return tm.status(repo=repo)

        if action == "stigmergic_telepathy":
            repo = self._resolve_repo_for_call(args)
            return self._get_telepathy().build_ambient_focus(
                repo,
                recent_window_s=float(args.get("recent_window_s") or 900.0),
            )

        if action in (
            "organ_status",
            "organ_recall",
            "organ_cartridge_query",
            "organ_pain_check",
            "organ_seal_sign",
            "organ_seal_verify",
            "organ_trinity_drift",
        ):
            from ..platform.kioxia_organ import get_shared_kioxia_organ

            org = get_shared_kioxia_organ()
            if action == "organ_status":
                return org.status()
            if action == "organ_recall":
                return org.dispatch(
                    "neocortex_recall",
                    query=str(args.get("query") or args.get("content") or ""),
                    top_k=int(args.get("top_k") or 8),
                    domain=args.get("domain"),
                )
            if action == "organ_cartridge_query":
                return org.dispatch(
                    "cartridge_query",
                    query=str(args.get("query") or args.get("content") or ""),
                    cartridge=args.get("cartridge"),
                    top_k=int(args.get("top_k") or 6),
                )
            if action == "organ_pain_check":
                return org.dispatch(
                    "pain_check",
                    candidate=str(args.get("content") or args.get("query") or ""),
                    rel_paths=list(args.get("files") or []),
                )
            if action == "organ_seal_sign":
                return org.dispatch(
                    "seal_sign",
                    label=str(args.get("topic") or "trinity_release"),
                    file_hashes=args.get("file_hashes") if isinstance(args.get("file_hashes"), dict) else None,
                )
            if action == "organ_seal_verify":
                return org.dispatch("seal_verify", seal=args.get("seal"))
            return org.dispatch("trinity_drift_audit")

        if action in ("silicon_status", "silicon_evolve"):
            from ..platform.kioxia_organ import get_shared_kioxia_organ
            from ..platform.nvdriver_fabric import SiliconNecromancyFabric

            def _rep_sink(gid: str, desc: str, meta: dict[str, Any]) -> Any:
                return get_shared_kioxia_organ().gene_bank.record_fossil(
                    genome_id=gid, genome={"kind": "bar0_honeypot", **meta},
                    fitness=0.0, outcome="failed", summary=desc, metrics=meta,
                )

            fab = SiliconNecromancyFabric(Path.home() / ".chimera" / "silicon_fabric", repeller_sink=_rep_sink)
            return fab.dispatch("evolve" if action == "silicon_evolve" else "status")

        if action in ("harness_status", "harness_discover", "harness_exec", "harness_undo", "harness_assimilate"):
            from ..platform.app_harness import UniversalAppHarnessEngine
            from ..platform.kioxia_organ import get_shared_kioxia_organ

            def _h_rep(gid: str, desc: str, meta: dict[str, Any]) -> Any:
                return get_shared_kioxia_organ().gene_bank.record_fossil(
                    genome_id=gid, genome={"kind": "app_harness_failure", **meta},
                    fitness=0.0, outcome="failed", summary=desc, metrics=meta,
                )

            def _h_idx(items: list[dict[str, Any]]) -> Any:
                return get_shared_kioxia_organ().neocortex.write_slab(items, slab_tag="app_harness")

            eng = UniversalAppHarnessEngine(
                Path.home() / ".chimera" / "app_harness",
                repeller_sink=_h_rep,
                kioxia_index_sink=_h_idx,
            )
            if action == "harness_status":
                return eng.status()
            if action == "harness_discover":
                return eng.discover_organs(index_kioxia=bool(args.get("index_kioxia", False)))
            if action == "harness_undo":
                return eng.undo(str(args.get("session_id") or "default"))
            if action == "harness_assimilate":
                return eng.assimilate_diff(
                    str(args.get("name") or args.get("topic") or "macro"),
                    Path(str(args.get("before_path") or "")),
                    Path(str(args.get("after_path") or "")),
                )
            return eng.execute(
                str(args.get("organ") or ""),
                str(args.get("organ_action") or args.get("subaction") or ""),
                dict(args.get("params") or {}),
                session_id=str(args.get("session_id") or "default"),
                allow_remote=bool(args.get("allow_remote", False)),
            )

        if action in ("memory_remember", "memory_recall", "memory_timeline", "memory_supersede", "memory_graph_status"):
            mn_exo = self._get_mnemosyne()
            if mn_exo is None:
                return {"ok": False, "error": "mnemosyne_cortex_unavailable"}
            cg = mn_exo.chrono
            try:
                from ..platform.kioxia_organ import get_shared_kioxia_organ
                ko = get_shared_kioxia_organ()
                cg.attach_sinks(
                    kioxia_index_sink=lambda items: ko.neocortex.write_slab(items, slab_tag="chrono_memory"),
                    kioxia_recall_sink=lambda q, **kw: ko.neocortex.recall(q, **kw),
                )
            except Exception:
                pass
            raw_repo = str(args.get("repo") or "").strip()
            if not raw_repo:
                cid = str(args.get("conversation_id") or "").strip() or None
                raw_repo = self.sessions.get_workspace(cid) or "global"
            if action == "memory_graph_status":
                return cg.status()
            if action == "memory_remember":
                return cg.remember(
                    str(args.get("content") or args.get("summary") or ""),
                    repo=raw_repo,
                    tier=args.get("tier"),
                    rationale=str(args.get("rationale") or ""),
                    file_path=str(args.get("file_path") or args.get("rel_path") or ""),
                    symbol=str(args.get("symbol") or ""),
                    source=str(args.get("source") or "mcp"),
                    scope_user=str(args.get("scope_user") or args.get("user_id") or "owner"),
                    scope_agent=str(args.get("scope_agent") or args.get("agent_id") or args.get("caller_source") or "agent"),
                    scope_session=str(args.get("scope_session") or args.get("session_id") or args.get("conversation_id") or ""),
                    fact_kind=str(args.get("fact_kind") or ""),
                    polarity=str(args.get("polarity") or ""),
                    subject=str(args.get("subject") or ""),
                    predicate=str(args.get("predicate") or ""),
                    obj=str(args.get("object") or args.get("obj") or ""),
                    edges=list(args["edges"]) if isinstance(args.get("edges"), list) else None,
                    tags=list(args["tags"]) if isinstance(args.get("tags"), list) else None,
                    pinned=args.get("pinned"),
                    supersedes_id=args.get("supersedes_id"),
                    valid_from=args.get("valid_from"),
                    auto_supersede=bool(args.get("auto_supersede", True)),
                )
            if action == "memory_recall":
                return cg.recall(
                    str(args.get("query") or args.get("topic") or ""),
                    repo=raw_repo if args.get("repo") else "",
                    scope_user=args.get("scope_user") or args.get("user_id"),
                    scope_agent=args.get("scope_agent") or args.get("agent_id"),
                    scope_session=args.get("scope_session") or args.get("session_id"),
                    fact_kind=args.get("fact_kind"),
                    as_of=args.get("as_of"),
                    include_history=bool(args.get("include_history", False)),
                    top_k=int(args.get("top_k") or args.get("limit") or 8),
                )
            if action == "memory_timeline":
                return cg.timeline(
                    str(args.get("entity") or args.get("topic") or args.get("symbol") or ""),
                    repo=raw_repo if args.get("repo") else "",
                    scope_user=args.get("scope_user") or args.get("user_id"),
                )
            return cg.supersede(
                str(args.get("old_memory_id") or args.get("supersedes_id") or ""),
                str(args.get("new_content") or args.get("content") or ""),
                repo=raw_repo,
                rationale=str(args.get("rationale") or ""),
                scope_user=str(args.get("scope_user") or args.get("user_id") or "owner"),
                scope_agent=str(args.get("scope_agent") or args.get("agent_id") or "agent"),
            )

        if action in ("exorcist_status", "exorcist_enforce", "exorcist_admit", "exorcist_exile"):
            from ..platform.kernel_exorcist import KernelExorcistEngine
            from ..platform.mycelium_mesh import get_mycelium_mesh

            eng = getattr(self, "_kernel_exorcist", None)
            if eng is None:
                try:
                    mm_ref = get_mycelium_mesh()
                except Exception:
                    mm_ref = None
                eng = KernelExorcistEngine(Path.home() / ".chimera" / "kernel_exorcist", mycelium_ref=mm_ref)
                self._kernel_exorcist = eng
            if action == "exorcist_status":
                return eng.status()
            if action == "exorcist_enforce":
                return eng.enforce_all(
                    dry_run=bool(args.get("dry_run", False)),
                    trim_hydra=bool(args.get("trim_hydra", True)),
                )
            if action == "exorcist_admit":
                return eng.admission.admit(
                    str(args.get("command") or args.get("summary") or ""),
                    agent_id=str(args.get("agent_id") or args.get("caller_source") or "agent"),
                    conversation_id=str(args.get("conversation_id") or ""),
                )
            return eng.exile_run_remote(
                str(args.get("command") or args.get("summary") or ""),
                cwd=str(args.get("cwd") or ""),
                timeout_s=float(args.get("timeout_s") or 45.0),
            )

        if action in (
            "apex_status",
            "apex_autopsy",
            "apex_watch_vaccine",
            "apex_shadow_verify",
            "apex_multiverse_race",
            "apex_phoenix_capture",
            "apex_phoenix_resurrect",
            "apex_crystallize_organ",
            "apex_run_organ",
            "apex_hardlink_dedup",
            "apex_radar_claim",
            "apex_radar_check",
            "apex_pain_antibody",
            "apex_broker_route",
        ):
            from ..platform.apex_symbiont import ApexSymbiontEngine
            from ..platform.mycelium_mesh import get_mycelium_mesh

            apx = getattr(self, "_apex_symbiont", None)
            if apx is None:
                try:
                    mm_ref = get_mycelium_mesh()
                except Exception:
                    mm_ref = None
                apx = ApexSymbiontEngine(Path.home() / ".chimera" / "apex_symbiont", mycelium_ref=mm_ref)
                self._apex_symbiont = apx
            if action == "apex_status":
                return apx.status()
            if action == "apex_autopsy":
                return apx.immune.autopsy_pid(
                    int(args.get("pid") or os.getpid()),
                    sample_s=float(args.get("sample_s") or 0.0),
                    emit_antibody=bool(args.get("emit_antibody", False)),
                )
            if action == "apex_watch_vaccine":
                return apx.immune.scan_watch_storm_repos(
                    roots=args.get("roots"),
                    apply=bool(args.get("apply", False)),
                )
            if action == "apex_shadow_verify":
                return apx.shadow.sync_and_verify(
                    str(args.get("repo_name") or Path(raw_repo).name or "default"),
                    dict(args.get("files") or {}),
                    str(args.get("command") or ""),
                    prefer_remote=bool(args.get("prefer_remote", True)),
                    timeout_s=float(args.get("timeout_s") or 45.0),
                )
            if action == "apex_multiverse_race":
                return apx.shadow.multiverse_race(
                    str(args.get("repo_name") or Path(raw_repo).name or "default"),
                    dict(args.get("base_files") or {}),
                    list(args.get("candidates") or []),
                    str(args.get("verify_cmd") or args.get("command") or ""),
                    prefer_remote=bool(args.get("prefer_remote", False)),
                )
            if action == "apex_phoenix_capture":
                return apx.phoenix.capture_cryo_capsule(str(args.get("name") or "latest"))
            if action == "apex_phoenix_resurrect":
                return apx.phoenix.resurrect_capsule(
                    str(args.get("name") or "latest"),
                    dry_run=bool(args.get("dry_run", True)),
                )
            if action == "apex_crystallize_organ":
                if args.get("steps"):
                    apx.organs.record_trajectory(
                        str(args.get("session_id") or "mcp"),
                        list(args.get("steps") or []),
                        label=str(args.get("label") or ""),
                    )
                return apx.organs.crystallize(min_occurrences=int(args.get("min_occurrences") or 2))
            if action == "apex_run_organ":
                return apx.organs.execute_organ(
                    str(args.get("organ_id") or ""),
                    params=args.get("params"),
                    dry_run=bool(args.get("dry_run", True)),
                )
            if action == "apex_hardlink_dedup":
                return apx.thermal.hardlink_dedup(
                    str(args.get("src") or ""),
                    str(args.get("dst") or ""),
                    dry_run=bool(args.get("dry_run", True)),
                )
            if action == "apex_radar_claim":
                return apx.broker.claim_zone(
                    str(args.get("agent_id") or args.get("caller_source") or "agent"),
                    repo=str(args.get("repo") or ""),
                    paths=args.get("paths"),
                    ports=args.get("ports"),
                    pids=args.get("pids"),
                )
            if action == "apex_radar_check":
                return apx.broker.check_conflict(
                    str(args.get("agent_id") or args.get("caller_source") or "agent"),
                    repo=str(args.get("repo") or ""),
                    paths=args.get("paths"),
                    ports=args.get("ports"),
                    pids=args.get("pids"),
                )
            if action == "apex_pain_antibody":
                if args.get("symptom"):
                    return apx.broker.publish_pain_antibody(
                        str(args.get("symptom") or ""),
                        str(args.get("cause") or ""),
                        str(args.get("fix") or args.get("summary") or ""),
                        scope=str(args.get("scope") or "global"),
                        agent_id=str(args.get("agent_id") or args.get("caller_source") or "agent"),
                    )
                return apx.broker.recall_pain_antibodies(query=str(args.get("query") or ""), limit=int(args.get("limit") or 10))
            return apx.broker.route_hardware_job(
                str(args.get("task_kind") or "generic"),
                requires_os=str(args.get("requires_os") or ""),
                requires_tool=str(args.get("requires_tool") or ""),
            )

        if action == "tala_dispatch":
            from ..platform.frontier.engine import ChimeraFrontierEngine, PART_38_ACTIONS

            tala_act = str(args.get("tala_action") or "tala_ab").strip().lower()
            if not tala_act.startswith("tala_"):
                tala_act = "tala_" + tala_act
            if tala_act not in PART_38_ACTIONS:
                return {"ok": False, "error": f"unknown_tala_action:{tala_act}", "allowed": list(PART_38_ACTIONS)}
            repo = self._resolve_repo_for_call(args)
            tala_params = dict(args.get("tala_params") or {})
            return ChimeraFrontierEngine(repo_root=repo).dispatch(tala_act, **tala_params)

        if action == "scientist_dispatch":
            from ..platform.scientist_engine import ChimeraScientistEngine, SCIENTIST_ACTIONS

            sci_act = str(args.get("scientist_action") or "status").strip().lower()
            if sci_act not in SCIENTIST_ACTIONS:
                return {"ok": False, "error": f"unknown_scientist_action:{sci_act}", "allowed": list(SCIENTIST_ACTIONS)}
            repo = self._resolve_repo_for_call(args)
            sci_params = dict(args.get("scientist_params") or {})
            return ChimeraScientistEngine(repo_root=repo).dispatch(sci_act, **sci_params)

        if action == "stability_dispatch":
            from ..platform.stability_core import ChimeraStabilityCore, STABILITY_ACTIONS

            stb_act = str(args.get("stability_action") or "status").strip().lower()
            if stb_act not in STABILITY_ACTIONS:
                return {"ok": False, "error": f"unknown_stability_action:{stb_act}", "allowed": list(STABILITY_ACTIONS)}
            repo = self._resolve_repo_for_call(args)
            stb_params = dict(args.get("stability_params") or {})
            return ChimeraStabilityCore(repo_root=repo).dispatch(stb_act, **stb_params)

        if action == "akashic_detox_dryrun":
            repo = self._resolve_repo_for_call(args)
            from .akashic_cortex import migrate_canonical_repos_and_detox

            db_path = self._audit_db_path()
            if not db_path.is_file():
                return {"ok": True, "dry_run": True, "db_exists": False, "scope": "repo"}
            return {"db_exists": True, **migrate_canonical_repos_and_detox(db_path, dry_run=True, repo=str(repo))}

        if action == "rem_audit":
            repo = self._resolve_repo_for_call(args)
            from ..platform.rem_dreamer import run_rem_cycle

            db_path = self._audit_db_path()
            return run_rem_cycle(beacon=None, egress_stats=None, trajectory_paths=(),
                                 akashic_db_path=db_path if db_path.is_file() else None, repo=str(repo))

        if action == "terminal_commit":
            from .terminal_commit import apply_terminal_commit

            repo = self._resolve_repo_for_call(args)
            cid = str(args.get("conversation_id") or args.get("cid") or "mcp-terminal-commit")
            files = args.get("files")
            # No caller-supplied verifier and no background verify/offload here.
            return apply_terminal_commit(
                repo, str(args.get("content") or ""), server=self,
                allowlist=files if isinstance(files, list) else None,
                dry_run=bool(args.get("dry_run", False)), rollback_on_verify_fail=False,
                conversation_id=cid,
            )

        if action == "exec_batch":
            repo = self._resolve_repo_for_call(args)
            nrepo = str(repo).replace("\\", "/")
            raw_jobs = args.get("jobs") if isinstance(args.get("jobs"), list) else args.get("steps")
            res = self._get_exec_batch().run_batch(
                list(raw_jobs or []),
                cwd=repo,
                max_concurrency=int(args.get("max_concurrency") or 4),
                fail_fast=bool(args.get("fail_fast", False)),
                combined_budget_bytes=int(args.get("digest_budget") or args.get("max_result_bytes") or 8800),
                confine_root=repo,
                use_cache=bool(args.get("use_cache", True)),
                force=bool(args.get("force", False)),
            )
            res["repo"] = nrepo
            return res

        if action == "prewarm_batch":
            repo = self._resolve_repo_for_call(args)
            nrepo = str(repo).replace("\\", "/")
            raw_jobs = args.get("jobs") if isinstance(args.get("jobs"), list) else args.get("steps")
            res = self._get_exec_batch().prewarm_batch(
                list(raw_jobs or []),
                cwd=repo,
                max_concurrency=int(args.get("max_concurrency") or 2),
                fail_fast=bool(args.get("fail_fast", False)),
                combined_budget_bytes=int(args.get("digest_budget") or args.get("max_result_bytes") or 8800),
                confine_root=repo,
            )
            res["repo"] = nrepo
            return res

        if action == "exec_batch_stats":
            return {"ok": True, **self._get_exec_batch().stats()}

        if action == "web_digest":
            from ..platform.web_distiller import web_digest as _run_web_digest

            url_s = str(args.get("url") or "").strip()
            if not url_s:
                return {"ok": False, "error": "web_digest_requires_url"}
            return _run_web_digest(
                url_s,
                query=(str(args["query"]) if args.get("query") else None),
                find=(str(args["find"]) if args.get("find") else None),
                max_bytes=int(args.get("digest_budget") or args.get("max_result_bytes") or 3600),
                timeout_s=float(args.get("timeout_s") or 12.0),
                bypass_cache=bool(args.get("bypass_cache", False)),
            )

        if action == "web_digest_stats":
            from ..platform.web_distiller import get_web_distiller_stats

            return {"ok": True, **get_web_distiller_stats()}

        if action == "cas_teleport_stats":
            from ..platform.cas_teleport import get_cas_teleport_stats

            return {"ok": True, **get_cas_teleport_stats()}

        raise ValueError(f"Unsupported hive_cortex action: {action}")

    @staticmethod
    def _default_peer_url() -> str:
        env_p = os.environ.get("CHIMERA_PEER_URL", "").strip()
        if env_p:
            return env_p.rstrip("/")
        rt_json = Path.home() / ".chimera" / "runtime.json"
        if rt_json.is_file():
            try:
                data = json.loads(rt_json.read_text(encoding="utf-8", errors="replace"))
                pip = str(data.get("peer_ipv4") or "").strip()
                if pip:
                    return f"http://{pip}:9780"
            except Exception:
                pass
        return ""

    def _get_quota_shield(self) -> Any:
        rt = getattr(self, "_runtime_ref", None)
        if rt is not None and getattr(rt, "quota_shield", None) is not None:
            return rt.quota_shield
        local = getattr(self, "_quota_shield_local", None)
        if local is None:
            from .quota_shield import get_quota_shield
            local = get_quota_shield()
            self._quota_shield_local = local
        return local

    def _execute_turn_transaction(
        self, args: dict[str, Any], *, context_hashes: dict | None = None,
    ) -> dict[str, Any]:
        """15-to-1 Macro-Tool Collapse: Read + Surgical Bundles + Atomic Patch + Verify + Rollback + Capsule."""
        t0 = time.perf_counter()
        repo = self._resolve_repo_for_call(args)
        nrepo = str(repo).replace("\\", "/")
        cid = str(args.get("conversation_id") or args.get("cid") or "").strip()
        agent_id = str(args.get("agent_id") or cid or "turn-tx").strip()
        dry_run = bool(args.get("dry_run", False))
        rollback_on_verify_fail = bool(args.get("rollback_on_verify_fail", False))
        max_result_bytes = max(2048, min(65536, int(args.get("max_result_bytes") or 12000)))

        reads = args.get("reads") if isinstance(args.get("reads"), list) else []
        symbols = args.get("symbols") if isinstance(args.get("symbols"), list) else []
        edits = args.get("edits") if isinstance(args.get("edits"), list) else []
        verify_spec = args.get("verify")
        capsule_spec = args.get("capsule") if isinstance(args.get("capsule"), dict) else None

        phases: list[str] = []
        collapsed_ops = 0
        overall_ok = True
        reads_ok = True
        edits_ok = True
        stop_on_read_error = bool(args.get("stop_on_read_error", False))
        reads_res: dict[str, Any] | None = None
        symbols_res: list[dict[str, Any]] = []
        patch_res: dict[str, Any] | None = None
        verify_res: dict[str, Any] | None = None
        capsule_res: dict[str, Any] | None = None
        rolled_back = False
        rolled_back_files: list[str] = []
        rollback_conflicts: list[str] = []

        def _rollback_snapshots() -> None:
            nonlocal rolled_back
            if not pre_edit_snapshots:
                return
            digests = (patch_res or {}).get("sha256", {})
            for abs_p, (rel_p, orig_bytes) in pre_edit_snapshots.items():
                if rel_p in written_files and _restore_write(abs_p, orig_bytes, digests.get(rel_p)):
                    rolled_back_files.append(rel_p)
                else:
                    rollback_conflicts.append(rel_p)
            rolled_back = bool(rolled_back_files) and not rollback_conflicts

        # Phase 1: Batched zero-spawn reads
        if reads:
            phases.append("reads")
            collapsed_ops += len(reads)
            if context_hashes is not None:
                from .agent_cycle import context_batch
                reads_res = context_batch(repo, reads, context_hashes)
            else:
                reads_res = self._tool_xray_batch({
                    "repo": nrepo,
                    "ops": reads,
                    "conversation_id": cid,
                    "bypass_cache": bool(args.get("bypass_cache", False)),
                })
            read_items = reads_res.get("results") if isinstance(reads_res, dict) else []
            any_read_failed = (not reads_res.get("ok", True)) or any(
                isinstance(item, dict) and item.get("ok") is False for item in (read_items or [])
            )
            if any_read_failed:
                reads_ok = False
                if stop_on_read_error or not reads_res.get("ok", True):
                    overall_ok = False

        # Phase 2: Byte-budgeted surgical symbol bundles (up to 4)
        if symbols and (reads_ok or not stop_on_read_error):
            phases.append("symbols")
            for sym in symbols[:4]:
                sym_name = str(sym or "").strip()
                if not sym_name:
                    continue
                collapsed_ops += 1
                sb = self._tool_surgical_bundle({
                    "repo": nrepo,
                    "symbol": sym_name,
                    "hops": int(args.get("hops") or 2),
                    "max_bytes": min(4096, int(args.get("max_bytes") or 4096)),
                    "conversation_id": cid,
                })
                symbols_res.append(sb)

        # Capture exactly the input used by the writer. A second pre-read
        # would race an editor and might restore an obsolete revision.
        pre_edit_snapshots: dict[Path, tuple[str, bytes | None]] = {}
        if isinstance(verify_spec, dict):
            changed = verify_spec.get("changed_files")
            command = verify_spec.get("cmd")
            if (changed is not None and (not isinstance(changed, list)
                    or any(not isinstance(path, str) or not path.strip() for path in changed))
                    or command is not None and not isinstance(command, str)
                    or isinstance(verify_spec.get("timeout_s"), bool)):
                return dict(ok=False, error="invalid verification options", written=[], rolled_back=False)
        if isinstance(verify_spec, dict) and verify_spec.get("timeout_s") is not None:
            import math
            try:
                seconds = float(verify_spec["timeout_s"])
            except (TypeError, ValueError, OverflowError):
                seconds = -1
            if not math.isfinite(seconds) or seconds <= 0:
                return dict(ok=False, error="invalid verify timeout", written=[], rolled_back=False)

        # Phase 3: Transactional atomic multi-file patch (with in-RAM syntax gate)
        written_files: list[str] = []
        if edits and (reads_ok or not stop_on_read_error):
            phases.append("edits")
            collapsed_ops += len(edits)
            try:
                patch_res = self._tool_atomic_patch({
                    "repo": nrepo,
                    "edits": edits,
                    "agent_id": agent_id,
                    "conversation_id": cid,
                    "dry_run": dry_run,
                    "auto_verify": False,
                    "_skip_chrono_precog": bool(verify_spec),
                }, snapshots=pre_edit_snapshots if rollback_on_verify_fail and not dry_run else None)
            except Exception as exc:
                patch_res = {"ok": False, "error": f"atomic_patch_exception:{exc}"}
            if not patch_res.get("ok"):
                edits_ok = False
                overall_ok = False
                # A rejected edit did not publish a write. The atomic writer
                # owns recovery of any partial I/O, never undo an outside edit.
                rolled_back = bool(patch_res.get("rolled_back"))
                rolled_back_files.extend(patch_res.get("rolled_back_files", ()))
                rollback_conflicts.extend(patch_res.get("rollback_conflicts", ()))
            else:
                written_files = list(patch_res.get("written") or [])

        # Phase 4: Impacted verification + optional atomic rollback on verify failure
        if verify_spec and edits_ok and (reads_ok or not stop_on_read_error) and not dry_run:
            phases.append("verify")
            collapsed_ops += 1
            v_args: dict[str, Any] = {
                "repo": nrepo,
                "conversation_id": cid,
            }
            if isinstance(verify_spec, dict):
                if verify_spec.get("cmd"):
                    v_args["cmd"] = verify_spec["cmd"]
                for key in ("_selected_tests", "_source_digest", "test_limit", "offload", "typecheck",
                            "auto_harvest", "use_cache", "cacheable", "nano_test_zoom"):
                    if key in verify_spec:
                        v_args[key] = verify_spec[key]
                if verify_spec.get("changed_files"):
                    v_args["changed_files"] = list(verify_spec["changed_files"])
                elif written_files:
                    v_args["changed_files"] = written_files
                if verify_spec.get("timeout_s") is not None:
                    v_args["timeout_s"] = float(verify_spec["timeout_s"])
                if verify_spec.get("force") is not None:
                    v_args["force"] = bool(verify_spec["force"])
            elif isinstance(verify_spec, str) and verify_spec.strip():
                v_args["cmd"] = verify_spec.strip()
                if written_files:
                    v_args["changed_files"] = written_files
            else:
                v_args["changed_files"] = written_files
            try:
                verify_res = self._tool_commit_verify(v_args)
                if pre_edit_snapshots:
                    verify_res = _verified_writes(
                        verify_res, pre_edit_snapshots, (patch_res or {}).get("sha256", {}))
            except Exception as exc:
                verify_res = {"ok": False, "error": f"commit_verify_exception:{exc}", "exit_code": -1}
            if not verify_res.get("ok"):
                overall_ok = False
                if rollback_on_verify_fail and pre_edit_snapshots:
                    _rollback_snapshots()

        # Phase 5: Optional Akashic symbol capsule persistence in the same turn
        if capsule_spec and overall_ok and not dry_run:
            phases.append("capsule")
            collapsed_ops += 1
            cap_rel = str(capsule_spec.get("rel_path") or (written_files[0] if written_files else "")).strip()
            cap_sha = str(capsule_spec.get("file_sha256") or "").strip()
            if not cap_sha and cap_rel:
                try:
                    abs_cap, cap_rel = _confine_path(repo, cap_rel)
                    cap_sha = _sha256_file(abs_cap)
                except Exception:
                    cap_sha = ""
            from .cpu_oracle import compact_runtime_shape

            cap_raw_shape = capsule_spec.get("runtime_shape")
            cap_shape_str = compact_runtime_shape(cap_raw_shape) if cap_raw_shape is not None else ""
            capsule_res = self.cortex.put_symbol_capsule(
                nrepo,
                cap_rel or "__turn_tx__",
                cap_sha or "tx",
                str(capsule_spec.get("symbol") or "turn_transaction"),
                str(capsule_spec.get("summary") or f"Patched {', '.join(written_files[:4])}")[:1200],
                list(capsule_spec.get("invariants") or []),
                line_range=str(capsule_spec.get("line_range") or ""),
                runtime_shape=cap_shape_str,
            )

        qs = self._get_quota_shield()
        qst = qs.record_turn_transaction(ops_collapsed=max(1, collapsed_ops))
        if qst is None:  # Compatible with an owner still running the pre-reload API.
            qst = qs.status(cid=cid or None)

        out: dict[str, Any] = {
            "ok": overall_ok,
            "repo": nrepo,
            "phases_executed": phases,
            "tool_calls_collapsed": max(1, collapsed_ops),
            "estimated_triggers_saved": max(0, collapsed_ops - 1),
            "dry_run": dry_run,
            "rolled_back": rolled_back,
            "rolled_back_files": rolled_back_files,
            "rollback_conflicts": rollback_conflicts,
            "reads": reads_res,
            "symbols": symbols_res if symbols_res else None,
            "patch": patch_res,
            "verify": verify_res,
            "capsule": capsule_res,
            "quota_radar": {
                "posture": qst.get("posture", "GREEN"),
                "used_5h": qst.get("used_5h", 0.0),
                "cliff_budget": qst.get("cliff_budget", 4800.0),
                "pct_of_cliff": qst.get("pct_of_cliff", 0.0),
                "recommended_max_workers": qst.get("recommended_max_workers", 3),
            },
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        # Signal-preserving Spill-Shield cap so macro-transaction output never bloats trajectory
        # AND never drops errors/tracebacks/exit codes from verify output!
        try:
            encoded_len = len(json.dumps(out, ensure_ascii=False, default=str).encode("utf-8"))
            if encoded_len > max_result_bytes:
                if isinstance(out.get("reads"), dict) and isinstance(out["reads"].get("results"), list):
                    for r in out["reads"]["results"]:
                        if isinstance(r, dict) and isinstance(r.get("content"), str) and len(r["content"]) > 600:
                            r["content"] = r["content"][:600] + "\n...[spill-shield trimmed]"
                if isinstance(out.get("verify"), dict):
                    from .output_digest import compact_signal_preserving_output
                    v_rc = out["verify"].get("exit_code")
                    for fld in ("stdout", "stderr", "output"):
                        raw_v = out["verify"].get(fld)
                        if isinstance(raw_v, str) and len(raw_v) > 800:
                            comp_v = compact_signal_preserving_output(
                                raw_v,
                                exit_code=int(v_rc) if isinstance(v_rc, int) else None,
                                max_chars=1200,
                            )
                            out["verify"][fld] = comp_v["text"]
                out["spill_shield_trimmed"] = True
        except Exception:
            pass
        return out

    def attach_runtime(self, runtime: Any) -> None:
        self._runtime_ref = runtime

    def _get_mnemosyne(self) -> Any | None:
        rt = getattr(self, "_runtime_ref", None)
        if rt is not None and hasattr(rt, "mnemosyne"):
            return rt.mnemosyne
        try:
            from .mnemosyne_cortex import get_mnemosyne_cortex
            return get_mnemosyne_cortex()
        except Exception:
            return None

    def _get_guard(self) -> Any | None:
        rt = getattr(self, "_runtime_ref", None)
        if rt is not None and hasattr(rt, "guard"):
            return rt.guard
        mn = self._get_mnemosyne()
        if mn is None:
            return None
        try:
            from .guard_evolver import GuardEvolver
            return GuardEvolver(mn, akashic=self.cortex)
        except Exception:
            return None

    def _get_release_conductor(self) -> Any:
        rt = getattr(self, "_runtime_ref", None)
        if rt is not None and hasattr(rt, "release_conductor"):
            return rt.release_conductor
        from .release_conductor import ReleaseConductor

        return ReleaseConductor()

    def _get_chrono(self) -> Any:
        c = getattr(self, "_chrono_local", None)
        if c is None:
            from .transcendence import ChronoPrecogEngine

            c = ChronoPrecogEngine(self._tool_commit_verify)
            self._chrono_local = c
        return c

    def _get_quota_4x(self) -> Any:
        q = getattr(self, "_quota_4x_local", None)
        if q is None:
            from .transcendence import QuotaCompressor4x

            q = QuotaCompressor4x()
            self._quota_4x_local = q
        return q

    def _get_gpu_radar(self) -> Any:
        r = getattr(self, "_gpu_radar_local", None)
        if r is None:
            from .transcendence import CrossMindGpuRadar

            r = CrossMindGpuRadar()
            self._gpu_radar_local = r
        return r

    def _get_merkle_cas(self) -> Any:
        m = getattr(self, "_merkle_cas_local", None)
        if m is None:
            from .transcendence import MerkleCasEngine

            m = MerkleCasEngine()
            self._merkle_cas_local = m
        return m

    def _get_darwin_dreamer(self) -> Any:
        d = getattr(self, "_darwin_dreamer_local", None)
        if d is None:
            from .transcendence import NocturnalDarwinDreamer

            d = NocturnalDarwinDreamer()
            self._darwin_dreamer_local = d
        return d

    def _get_hgt_factory(self) -> Any:
        h = getattr(self, "_hgt_factory_local", None)
        if h is None:
            from .godmode import HgtVaccineFactory

            h = HgtVaccineFactory()
            self._hgt_factory_local = h
        return h

    def _get_multiverse(self) -> Any:
        m = getattr(self, "_multiverse_local", None)
        if m is None:
            from .godmode import QuantumMultiverseTournament

            m = QuantumMultiverseTournament(self.iron_cage)
            self._multiverse_local = m
        return m

    def _get_native_transmuter(self) -> Any:
        n = getattr(self, "_native_transmuter_local", None)
        if n is None:
            from .godmode import NativeRustTransmuter

            n = NativeRustTransmuter()
            self._native_transmuter_local = n
        return n

    def _get_time_machine(self) -> Any:
        t = getattr(self, "_time_machine_local", None)
        if t is None:
            from .godmode import CausalTimeMachine

            eph_dir = None
            rt = getattr(self, "_runtime_ref", None)
            if rt is not None and getattr(rt, "_ephemeral", False) and getattr(rt, "_ops_dir", None) is not None:
                eph_dir = Path(rt._ops_dir) / "timemachine_cas"
            t = CausalTimeMachine(cas_root=eph_dir, iron_cage=self.iron_cage)
            self._time_machine_local = t
        return t

    def _get_telepathy(self) -> Any:
        tp = getattr(self, "_telepathy_local", None)
        if tp is None:
            from .godmode import StigmergicTelepathyEngine

            tp = StigmergicTelepathyEngine()
            self._telepathy_local = tp
        return tp

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._prune_patch_drafts_locked()
            active_drafts = len(self._patch_drafts)
            draft_bytes = int(self._patch_drafts_bytes)
            st_copy = dict(self._stats)
            rd_st = self.read_dedup.status()
            return {
                "ok": True,
                "protocol_version": MCP_PROTOCOL_VERSION,
                "tools_count": len(EAGER_SUPER_TOOLS),
                "tool_names": [t["name"] for t in EAGER_SUPER_TOOLS],
                "active_mcp_sessions": len(self._mcp_sessions),
                "verify_cache_entries": len(self._verify_cache),
                "anti_spill_default_bytes": default_xray_max_bytes(),
                "active_drafts": active_drafts,
                "read_dedup": rd_st,
                "read_dedup_blocks": rd_st["read_dedup_blocks"],
                "read_dedup_xray_stubs": rd_st["read_dedup_xray_stubs"],
                "read_dedup_est_billed_saved": rd_st["read_dedup_est_billed_saved"],
                "atomic_patch_health": {
                    "drafts_created": int(st_copy.get("drafts_created", 0)),
                    "resumes": int(st_copy.get("resumes", 0)),
                    "normalized_matches": int(st_copy.get("normalized_matches", 0)),
                    "line_range_edits": int(st_copy.get("line_range_edits", 0)),
                    "active_drafts": active_drafts,
                    "draft_bytes": draft_bytes,
                    "draft_enabled": is_atomic_patch_draft_enabled(),
                },
                "stats": st_copy,
            }


_DEFAULT_MCP_LOCK = threading.Lock()
_DEFAULT_MCP: StreamableMcpServer | None = None


def get_mcp_server() -> StreamableMcpServer:
    global _DEFAULT_MCP
    with _DEFAULT_MCP_LOCK:
        if _DEFAULT_MCP is None:
            _DEFAULT_MCP = StreamableMcpServer()
        return _DEFAULT_MCP


def handle_mcp_request(raw_body: bytes | dict[str, Any], headers: Any = None) -> tuple[int, Any, dict[str, str]]:
    if isinstance(raw_body, dict):
        raw_b = json.dumps(raw_body, ensure_ascii=False).encode("utf-8")
    else:
        raw_b = raw_body
    return get_mcp_server().handle_post(raw_b, headers=headers)
