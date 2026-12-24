"""CHIMERA Omega-Spine: Zero-Shell Self-Converging Release Conductor.

Eliminates ad-hoc agent shell deployment (`taskkill`, `Start-ScheduledTask`,
`tar | ssh ... systemctl restart`) via a Two-Phase Transactional Release model:
  1. Stage immutable release tree + deterministic tree SHA-256 manifest.
  2. Out-of-band standby verification (`py_compile` + isolated import dry-run)
     BEFORE modifying any desired-state pointer (NEVER kill before verify!).
  3. Push-over-PHANTOM replication (`POST /v1/omega/release/receive`) with
     SHA-256 + optional HMAC-SHA256 verification and strict tar traversal guard,
     preserving platform-native binaries (`_chimera_core.so`/`.dll`, `chimera-hook`).
  4. Atomic `DESIRED_RELEASE.json` write consumed by OS supervisors (`systemd.path`
     on Linux / Scheduled Task watcher on Windows) with automatic dead-man rollback.

100% Python stdlib, lazy-loaded (Laws 1-7 compliant; +0 MB idle RSS).
"""

from __future__ import annotations

import base64
import compileall
import hashlib
import hmac
import io
import json
import os
import py_compile
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

_EPOCH_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_SKIP_DIR_NAMES = frozenset({"__pycache__", ".git", ".pytest_cache", "node_modules", ".mypy_cache"})
_SKIP_SUFFIXES = frozenset({".pyc", ".pyo", ".prev", ".pdb", ".lib", ".exp"})
_PACK_EXCLUDE_SUFFIXES = frozenset({".pyc", ".pyo", ".dll", ".pyd", ".so", ".dylib", ".exe", ".prev", ".pdb", ".lib", ".exp"})
_NEUTRAL_SIDECAR_RELPATHS = ("chimera_tp/platform/frontier/axiom_reactor.ptx",)
# Versioned build hooks travel with their Python code. Never source them from a native donor.
_DOTNET_RECEIPT = "chimera_tp/omega_spine/dotnet_receipt.targets"
_RELEASE_DATA = (*_NEUTRAL_SIDECAR_RELPATHS, _DOTNET_RECEIPT)
_ROOT_ENTRYPOINTS = ("chimera_genesis.py",)
_MAX_ARCHIVE_BYTES = 24 * 1024 * 1024  # 24 MiB hard cap for gzipped source release


def _host_is_windows() -> bool:
    return os.name == "nt"


def _cross_os_binary_suffixes() -> frozenset[str]:
    if _host_is_windows():
        return frozenset({".so", ".dylib"})
    if sys.platform == "darwin":
        return frozenset({".dll", ".pyd", ".exe", ".so"})
    return frozenset({".dll", ".pyd", ".exe", ".dylib"})


def _host_native_relpaths() -> tuple[str, ...]:
    if _host_is_windows():
        return (
            "chimera_tp/_chimera_core.dll",
            "chimera_tp/_chimera_core.pyd",
            "chimera_tp/platform/frontier/_axiom_numeric.dll",
            "chimera_tp/platform/_silicon_stream.dll",
            "chimera_tp/_bin/chimera-rtc.exe",
            "chimera_tp/_bin/chimera_nvenc.dll",
        )
    return (
        "chimera_tp/_chimera_core.so",
        "chimera_tp/platform/frontier/_axiom_numeric.so",
        "chimera_tp/platform/_silicon_stream.so",
        "chimera_tp/platform/_chimera_pipewire.so",
        "chimera_tp/platform/_chimera_x264.so",
        "chimera_tp/_bin/chimera-rtc",
    )


def _foreign_rtc(name: str) -> bool:
    path = name.replace("\\", "/").casefold()
    return path == ("chimera_tp/_bin/chimera-rtc" if _host_is_windows() else "chimera_tp/_bin/chimera-rtc.exe")


def _is_host_hook_name(filename: str) -> bool:
    low = filename.lower()
    if not low.startswith("chimera-hook"):
        return False
    if _host_is_windows():
        return low.endswith(".exe")
    return Path(low).suffix not in (".exe", ".dll", ".pyd")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _publish_new_epoch(staged: Path, target: Path) -> bool:
    """Publish once. A contender must never displace a live or rollback directory."""
    if os.path.lexists(target):
        return False
    try:
        # A complete epoch is always nonempty. rename cannot replace that
        # directory even if another publisher wins between the two calls.
        staged.rename(target)
    except OSError:
        if os.path.lexists(target):
            return False
        raise
    return True


def _collect_binary_receipts(release_dir: Path) -> dict[str, str]:
    """Compute SHA-256 receipts for native binaries, sidecars, hooks and entrypoints."""
    receipts: dict[str, str] = {}
    for rel in (*_host_native_relpaths(), *_RELEASE_DATA, *_ROOT_ENTRYPOINTS):
        fp = release_dir / rel
        if fp.is_file():
            receipts[rel] = _sha256_file(fp)
    bin_dir = release_dir / "bin"
    if bin_dir.is_dir():
        for fp in sorted(bin_dir.iterdir(), key=lambda p: p.name):
            if fp.is_file() and _is_host_hook_name(fp.name):
                receipts[f"bin/{fp.name}"] = _sha256_file(fp)
    return dict(sorted(receipts.items()))


def _is_loopback_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _wheel_tag_compatible(tag: str) -> bool:
    parts = [p.strip().lower() for p in tag.strip().split("-") if p.strip()]
    if len(parts) < 3:
        return False
    plat = parts[-1]
    if plat == "any":
        return True
    if _host_is_windows():
        return plat.startswith("win")
    if sys.platform == "darwin":
        return plat.startswith("macosx")
    return "linux" in plat

# Read-only hygiene audit markers known to cause pre-tool safety classifier false positives
_HYGIENE_TRIGGER_PHRASES = (
    "reverse shell",
    "credential harvester",
    "exploit",
    "backdoor",
    "operating policy",
    "non-con",
)


def default_releases_root() -> Path:
    env_override = os.environ.get("CHIMERA_RELEASES_ROOT", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "chimera" / "releases"
    xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg_data) / "chimera" / "releases"


def sanitize_epoch(epoch: str) -> str:
    ep = str(epoch or "").strip()
    if not _EPOCH_RE.fullmatch(ep) or ep in (".", "..") or ".." in ep:
        raise ValueError(f"Invalid release epoch name: {epoch!r}")
    return ep


def _compute_tree_manifest(root: Path) -> tuple[str, int, dict[str, str]]:
    """Compute deterministic SHA-256 manifest of all .py files under `root`."""
    entries: dict[str, str] = {}
    acc = hashlib.sha256()
    if not root.is_dir():
        return acc.hexdigest(), 0, entries
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                files.append(Path(dirpath) / fn)
    for fp in files:
        rel = fp.relative_to(root).as_posix()
        digest = hashlib.sha256(fp.read_bytes()).hexdigest()
        entries[rel] = digest
        acc.update(rel.encode("utf-8"))
        acc.update(b":")
        acc.update(digest.encode("ascii"))
        acc.update(b"\n")
    return acc.hexdigest(), len(entries), entries


def _staged_identity(folder: Path, epoch: str) -> tuple[str, int, str]:
    """Recompute the tree and hook digests before a standby probe or promotion."""
    path = folder / "RELEASE_MANIFEST.json"

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("ambiguous manifest")
        return obj

    def finite(token):
        import math
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("invalid number in manifest")
        return value

    raw = path.read_bytes()
    staged = json.loads(raw.decode("utf8"), object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
    tree_sha, py_count, _ = _compute_tree_manifest(folder / "chimera_tp")
    if (staged["schema"] != "chimera.release.manifest.v1" or staged["epoch"] != epoch
            or type(staged["py_files"]) is not int or staged["py_files"] != py_count or not py_count
            or staged["tree_sha256"] != tree_sha or staged["binary_sha256"] != _collect_binary_receipts(folder)
            or path.read_bytes() != raw):
        raise ValueError("staged release changed")
    return tree_sha, py_count, hashlib.sha256(raw).hexdigest()


def _compile_tree_py(pkg_root: Path, extra_files: list[Path] | None = None) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(pkg_root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            fp = Path(dirpath) / fn
            try:
                py_compile.compile(str(fp), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
            except py_compile.PyCompileError as exc:
                errors.append({"file": fp.relative_to(pkg_root).as_posix(), "error": str(exc)[:300]})
    for extra in extra_files or []:
        if extra.is_file():
            try:
                py_compile.compile(str(extra), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
            except py_compile.PyCompileError as exc:
                errors.append({"file": extra.name, "error": str(exc)[:300]})
    return errors


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    tmp.write_bytes(payload)
    os.replace(tmp, target)


def _hmac_key() -> bytes:
    raw = os.environ.get("CHIMERA_RELEASE_HMAC_KEY", "").strip()
    return raw.encode("utf-8") if raw else b""


def _sign_digest(archive_sha256: str, epoch: str) -> str:
    key = _hmac_key()
    if not key:
        return ""
    msg = f"{epoch}:{archive_sha256}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _verify_hmac(archive_sha256: str, epoch: str, provided_sig: str) -> bool:
    key = _hmac_key()
    if not key:
        return True
    expected = _sign_digest(archive_sha256, epoch)
    return bool(provided_sig) and hmac.compare_digest(expected, str(provided_sig).strip())


def _safe_extract_tar_gz(archive_bytes: bytes, dest_dir: Path, *, reject_cross_os_binaries: bool = True) -> int:
    """Strictly extract gzipped tar into `dest_dir`, blocking traversal, symlinks, absolute paths & cross-OS binaries."""
    dest_resolved = dest_dir.resolve()
    cross_suffixes = _cross_os_binary_suffixes()
    extracted = 0
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            if (
                not name
                or "\x00" in name
                or name.startswith("/")
                or _DRIVE_PREFIX_RE.match(name)
                or ".." in PurePosixPath(name).parts
            ):
                raise ValueError(f"Unsafe tar member path rejected: {member.name!r}")
            if member.issym() or member.islnk() or member.isdev():
                raise ValueError(f"Unsafe tar member link/device rejected: {member.name!r}")
            if reject_cross_os_binaries and member.isfile() and (
                    Path(name).suffix.lower() in cross_suffixes or _foreign_rtc(name)):
                raise ValueError(f"Cross-OS native binary rejected in archive: {member.name!r}")
            target = (dest_resolved / name).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(f"Tar member escapes destination: {member.name!r}") from exc
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src_f = tf.extractfile(member)
                if src_f is not None:
                    with src_f, open(target, "wb") as out_f:
                        shutil.copyfileobj(src_f, out_f)
                    extracted += 1
    return extracted


def _parse_wheel_tags(zf: zipfile.ZipFile, wheel_path: Path) -> list[str]:
    tags: list[str] = []
    for info in zf.infolist():
        norm = info.filename.replace("\\", "/")
        if norm.endswith(".dist-info/WHEEL") and "/" in norm and norm.count("/") == 1:
            raw = zf.read(info).decode("utf-8", errors="replace")
            for line in raw.splitlines():
                if line.lower().startswith("tag:"):
                    tag_val = line.split(":", 1)[1].strip()
                    if tag_val:
                        tags.append(tag_val)
    if not tags and wheel_path.name.lower().endswith(".whl"):
        stem = wheel_path.name[:-4]
        parts = stem.split("-")
        if len(parts) >= 5:
            tags.append("-".join(parts[-3:]))
    return tags


def _safe_extract_wheel(wheel_path: Path, dest_dir: Path) -> tuple[int, list[str]]:
    """Verify wheel platform tags, block traversal/symlinks/cross-OS binaries, and extract chimera_tp/ + chimera_genesis.py."""
    dest_resolved = dest_dir.resolve()
    cross_suffixes = _cross_os_binary_suffixes()
    extracted = 0
    with zipfile.ZipFile(wheel_path, "r") as zf:
        wheel_tags = _parse_wheel_tags(zf, wheel_path)
        for tag in wheel_tags:
            if not _wheel_tag_compatible(tag):
                raise ValueError(f"Incompatible wheel platform tag for host OS: {tag!r}")

        for info in zf.infolist():
            raw_name = info.filename
            if "\x00" in raw_name:
                raise ValueError(f"Unsafe wheel member path rejected: {raw_name!r}")
            name = raw_name.replace("\\", "/")
            if (
                not name
                or name.startswith("/")
                or _DRIVE_PREFIX_RE.match(name)
                or ".." in PurePosixPath(name).parts
            ):
                raise ValueError(f"Unsafe wheel member path rejected: {raw_name!r}")
            unix_mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(unix_mode):
                raise ValueError(f"Unsafe wheel symlink rejected: {raw_name!r}")
            if info.is_dir():
                continue

            parts = PurePosixPath(name).parts
            suffix = Path(name).suffix.lower()
            if suffix in cross_suffixes or _foreign_rtc(name):
                raise ValueError(f"Cross-OS native binary rejected in wheel: {raw_name!r}")

            if parts[0] == "chimera_tp":
                if any(p in _SKIP_DIR_NAMES for p in parts) or suffix in _SKIP_SUFFIXES:
                    continue
            elif name in _ROOT_ENTRYPOINTS:
                pass
            else:
                continue

            target = (dest_resolved / name).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(f"Wheel member escapes destination: {raw_name!r}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_f, open(target, "wb") as out_f:
                shutil.copyfileobj(src_f, out_f)
            extracted += 1
    return extracted, wheel_tags


def context_hygiene_audit(workspace_paths: list[str] | None = None) -> dict[str, Any]:
    """Read-only diagnostic auditing GEMINI.md files for bloat or false-positive trigger keywords."""
    candidates: list[Path] = [Path.home() / ".gemini" / "GEMINI.md"]
    for wp in workspace_paths or []:
        p = Path(wp)
        if p.is_dir():
            candidates.append(p / "GEMINI.md")
    seen: set[str] = set()
    findings: list[dict[str, Any]] = []
    for fp in candidates:
        key = str(fp).lower()
        if key in seen or not fp.is_file():
            continue
        seen.add(key)
        try:
            txt = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        low = txt.lower()
        hits = [kw for kw in _HYGIENE_TRIGGER_PHRASES if kw in low]
        bloated = len(txt) > 16384
        if hits or bloated:
            findings.append({
                "path": str(fp),
                "chars": len(txt),
                "est_tokens": len(txt) // 4,
                "bloated": bloated,
                "trigger_hits": hits,
                "advisory": (
                    "Separate non-coding policy text from coding GEMINI.md to prevent "
                    "pre-tool classifier false positives and reduce per-turn token overhead."
                ),
            })
    return {
        "ok": True,
        "clean": len(findings) == 0,
        "findings_count": len(findings),
        "findings": findings,
    }


class ReleaseConductor:
    """Two-Phase Self-Converging Release Conductor for win-desktop <-> svhome."""

    def __init__(
        self,
        *,
        releases_root: Path | None = None,
        active_release_dir: Path | None = None,
    ) -> None:
        self.releases_root = Path(releases_root) if releases_root is not None else default_releases_root()
        self._active_release_dir = Path(active_release_dir) if active_release_dir is not None else None
        self._lock = threading.Lock()
        self._stats: dict[str, Any] = {
            "staged": 0,
            "received": 0,
            "replicated": 0,
            "verified": 0,
            "rejected": 0,
            "desired_writes": 0,
        }

    @property
    def desired_manifest_path(self) -> Path:
        return self.releases_root / "DESIRED_RELEASE.json"

    @property
    def receipt_path(self) -> Path:
        return self.releases_root / "RELEASE_RECEIPT.json"

    def active_epoch(self) -> str:
        if self._active_release_dir is not None:
            return self._active_release_dir.name
        try:
            pkg_parent = Path(__file__).resolve().parents[2]
            if pkg_parent.parent.resolve() == self.releases_root.resolve():
                return pkg_parent.name
        except Exception:
            pass
        return ""

    def _find_native_donor(self, exclude_epoch: str = "") -> Path | None:
        """Locate an existing release carrying host-native `_chimera_core`, `_axiom_numeric`, PTX, or `chimera-hook*`."""
        native_relpaths = (*_host_native_relpaths(), *_NEUTRAL_SIDECAR_RELPATHS)
        candidates: list[Path] = []
        active = self.active_epoch()
        if active and active != exclude_epoch:
            candidates.append(self.releases_root / active)
        if self.releases_root.is_dir():
            for d in sorted(self.releases_root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if d.is_dir() and not d.name.startswith(".") and d.name != exclude_epoch and d not in candidates:
                    candidates.append(d)
        for cand in candidates:
            if any((cand / rel).is_file() for rel in native_relpaths):
                return cand
            bin_dir = cand / "bin"
            if bin_dir.is_dir() and any(fp.is_file() and _is_host_hook_name(fp.name) for fp in bin_dir.iterdir()):
                return cand
        return None

    def _preserve_platform_binaries(self, target_release: Path, donor: Path | None) -> list[str]:
        """Copy missing host-OS native sidecars, platform-neutral PTX, and host `bin/chimera-hook*` from `donor`."""
        preserved: list[str] = []
        if donor is None or not donor.is_dir():
            return preserved
        for rel in (*_host_native_relpaths(), *_NEUTRAL_SIDECAR_RELPATHS):
            src = donor / rel
            dst = target_release / rel
            if src.is_file() and not dst.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                preserved.append(rel)
        donor_bin = donor / "bin"
        if donor_bin.is_dir():
            for src_h in sorted(donor_bin.iterdir(), key=lambda p: p.name):
                if not src_h.is_file() or not _is_host_hook_name(src_h.name):
                    continue
                dst_h = target_release / "bin" / src_h.name
                if not dst_h.is_file():
                    dst_h.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_h, dst_h)
                    preserved.append(f"bin/{src_h.name}")
        return preserved

    def stage_release(
        self,
        source_dir: str | Path,
        *,
        epoch: str | None = None,
        verify: bool = True,
        write_desired: bool = False,
    ) -> dict[str, Any]:
        src = Path(source_dir).expanduser().resolve()
        src_pkg = src / "chimera_tp"
        if not src_pkg.is_dir():
            raise ValueError(f"Source directory missing chimera_tp package: {src}")

        tree_sha, py_count, _ = _compute_tree_manifest(src_pkg)
        source_binaries = _collect_binary_receipts(src)
        ep = sanitize_epoch(epoch or f"omega_{tree_sha[:12]}")
        self.releases_root.mkdir(parents=True, exist_ok=True)
        dest = self.releases_root / ep
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".stage-{ep}-", dir=str(self.releases_root)))
        cross_suffixes = _cross_os_binary_suffixes()
        try:
            def _ignore(_d: str, names: list[str]) -> set[str]:
                skip: set[str] = set()
                for n in names:
                    suf = Path(n).suffix.lower()
                    if (n in _SKIP_DIR_NAMES or suf in _SKIP_SUFFIXES or suf in cross_suffixes
                            or _foreign_rtc((Path(_d) / n).relative_to(src).as_posix())):
                        skip.add(n)
                return skip

            # A hardlinked release shares later writes with every other epoch
            # AND with the content-addressed blob itself. Materialize independent
            # files. copy2 may still share physical blocks via filesystem CoW.
            shutil.copytree(src_pkg, tmp_dir / "chimera_tp", ignore=_ignore)
            for root_ep in _ROOT_ENTRYPOINTS:
                src_ep = src / root_ep
                if src_ep.is_file():
                    shutil.copy2(src_ep, tmp_dir / root_ep)
            src_bin = src / "bin"
            if src_bin.is_dir():
                def _ignore_bin(_d: str, names: list[str]) -> set[str]:
                    skip: set[str] = set()
                    for n in names:
                        suf = Path(n).suffix.lower()
                        if n in _SKIP_DIR_NAMES or suf in _SKIP_SUFFIXES or suf in cross_suffixes:
                            skip.add(n)
                        elif not _is_host_hook_name(n):
                            skip.add(n)
                    return skip

                shutil.copytree(src_bin, tmp_dir / "bin", ignore=_ignore_bin)
            preserved = self._preserve_platform_binaries(tmp_dir, self._find_native_donor(exclude_epoch=ep))
            preserved_sha256 = {rel: _sha256_file(tmp_dir / rel) for rel in preserved if (tmp_dir / rel).is_file()}

            extra_py = [tmp_dir / rp for rp in _ROOT_ENTRYPOINTS if (tmp_dir / rp).is_file()]
            compile_errors = _compile_tree_py(tmp_dir / "chimera_tp", extra_files=extra_py)
            if compile_errors:
                with self._lock:
                    self._stats["rejected"] += 1
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {"ok": False, "epoch": ep, "error": "py_compile_failed", "compile_errors": compile_errors[:10]}

            staged_sha, staged_count, _ = _compute_tree_manifest(tmp_dir / "chimera_tp")
            binary_sha256 = _collect_binary_receipts(tmp_dir)
            if ((staged_sha, staged_count) != (tree_sha, py_count)
                    or _compute_tree_manifest(src_pkg)[:2] != (tree_sha, py_count)
                    or _collect_binary_receipts(src) != source_binaries
                    or any(binary_sha256.get(key) != sha for key, sha in source_binaries.items())):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                with self._lock:
                    self._stats["rejected"] += 1
                return {"ok": False, "epoch": ep, "error": "source_changed"}
            has_genesis = (tmp_dir / "chimera_genesis.py").is_file()
            manifest = {
                "schema": "chimera.release.manifest.v1",
                "epoch": ep,
                "tree_sha256": staged_sha,
                "py_files": staged_count,
                "staged_at": round(time.time(), 3),
                "source_dir": str(src),
                "has_chimera_genesis": has_genesis,
                "preserved_binaries": preserved,
                "preserved_binary_sha256": preserved_sha256,
                "binary_sha256": binary_sha256,
            }
            _atomic_write_json(tmp_dir / "RELEASE_MANIFEST.json", manifest)

            if not _publish_new_epoch(tmp_dir, dest):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                with self._lock:
                    self._stats["rejected"] += 1
                return {"ok": False, "epoch": ep, "error": "epoch_exists"}
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise

        with self._lock:
            self._stats["staged"] += 1

        ver_res = self.verify_standby(ep) if verify else {"ok": True, "skipped": True}
        if not ver_res.get("ok"):
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "staged_dir": str(dest), "verify": ver_res}

        desired_res = None
        if write_desired:
            desired_res = self.write_desired_manifest(ep, verify_first=False)
            if not desired_res.get("ok"):
                return {**desired_res, "staged_dir": str(dest), "desired": desired_res}

        return {
            "ok": True,
            "epoch": ep,
            "staged_dir": str(dest),
            "tree_sha256": staged_sha,
            "py_files": staged_count,
            "has_chimera_genesis": has_genesis,
            "preserved_binaries": preserved,
            "preserved_binary_sha256": preserved_sha256,
            "binary_sha256": binary_sha256,
            "cas_hardlinked": False,
            "verify": ver_res,
            "desired": desired_res,
        }

    def deduplicate_releases(self) -> dict[str, Any]:
        """Deduplicate legacy archives only. Runnable releases never share writable inodes."""
        cas_root = self.releases_root / ".cas"
        cas_root.mkdir(parents=True, exist_ok=True)
        files_scanned = 0
        hardlinked = 0
        bytes_reclaimed = 0
        epochs_scanned: list[str] = []
        if not self.releases_root.is_dir():
            return {"ok": True, "epochs": [], "files_scanned": 0, "hardlinked": 0, "bytes_reclaimed": 0}
        for entry in sorted(self.releases_root.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_dir() or entry.name.startswith("."):
                continue
            if (entry / "RELEASE_MANIFEST.json").exists() or (entry / "chimera_tp").exists():
                continue
            epochs_scanned.append(entry.name)
            for fp in entry.rglob("*"):
                if fp.is_symlink() or not fp.is_file():
                    continue
                if fp.name in ("RELEASE_MANIFEST.json",):
                    continue
                files_scanned += 1
                try:
                    st = fp.stat()
                    if st.st_size == 0:
                        continue
                    digest = _sha256_file(fp)
                    blob = cas_root / digest[:2] / digest
                    if not blob.is_file():
                        blob.parent.mkdir(parents=True, exist_ok=True)
                        tmp = blob.with_name(f".{digest}.{os.getpid()}.{time.time_ns()}.tmp")
                        try:
                            os.link(fp, tmp)
                        except OSError:
                            shutil.copy2(fp, tmp)
                        try:
                            os.replace(tmp, blob)
                        except OSError:
                            tmp.unlink(missing_ok=True)
                        continue
                    if blob.is_symlink() or _sha256_file(blob) != digest:
                        continue
                    bst = blob.stat()
                    if st.st_ino == bst.st_ino and st.st_dev == bst.st_dev:
                        continue
                    # Atomic same-dir link + replace so live readers never see missing file
                    tmp_dst = fp.with_name(f".dedup.{fp.name}.{os.getpid()}.tmp")
                    try:
                        os.link(blob, tmp_dst)
                        os.replace(tmp_dst, fp)
                        hardlinked += 1
                        bytes_reclaimed += int(st.st_size)
                    except OSError:
                        tmp_dst.unlink(missing_ok=True)
                except OSError:
                    continue
        return {
            "ok": True,
            "epochs": epochs_scanned,
            "files_scanned": files_scanned,
            "hardlinked": hardlinked,
            "bytes_reclaimed": bytes_reclaimed,
            "mb_reclaimed": round(bytes_reclaimed / (1024.0 * 1024.0), 2),
        }

    def stage_from_wheel(
        self,
        wheel_path: str | Path,
        *,
        epoch: str | None = None,
        expected_sha256: str | None = None,
        verify: bool = True,
        write_desired: bool = False,
    ) -> dict[str, Any]:
        """Verify and stage a platform wheel into an immutable release dir, then atomically publish it."""
        whl = Path(wheel_path).expanduser().resolve()
        ep_requested = sanitize_epoch(epoch) if epoch is not None else None
        if not whl.is_file():
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep_requested or "", "wheel_path": str(whl), "error": f"wheel_not_found:{whl}"}

        wheel_sha256 = _sha256_file(whl)
        if expected_sha256 is not None:
            exp_sha = str(expected_sha256).strip().lower()
            if not exp_sha or not hmac.compare_digest(wheel_sha256, exp_sha):
                with self._lock:
                    self._stats["rejected"] += 1
                return {
                    "ok": False,
                    "epoch": ep_requested or "",
                    "wheel_path": str(whl),
                    "wheel_sha256": wheel_sha256,
                    "expected_sha256": exp_sha,
                    "error": "wheel_sha256_mismatch",
                }

        self.releases_root.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".wheel-{ep_requested or wheel_sha256[:12]}-", dir=str(self.releases_root)))
        try:
            try:
                extracted_files, wheel_tags = _safe_extract_wheel(whl, tmp_dir)
            except zipfile.BadZipFile as exc:
                raise ValueError(f"invalid_wheel_zip:{exc}") from exc

            pkg_dir = tmp_dir / "chimera_tp"
            if not pkg_dir.is_dir():
                raise ValueError("Wheel missing chimera_tp package directory")

            if _sha256_file(whl) != wheel_sha256:
                raise ValueError("wheel_changed")
            staged_sha, staged_count, _ = _compute_tree_manifest(pkg_dir)
            ep = ep_requested or sanitize_epoch(f"wheel_{staged_sha[:12]}")
            preserved = self._preserve_platform_binaries(tmp_dir, self._find_native_donor(exclude_epoch=ep))
            preserved_sha256 = {rel: _sha256_file(tmp_dir / rel) for rel in preserved if (tmp_dir / rel).is_file()}

            extra_py = [tmp_dir / rp for rp in _ROOT_ENTRYPOINTS if (tmp_dir / rp).is_file()]
            compile_errors = _compile_tree_py(pkg_dir, extra_files=extra_py)
            if compile_errors:
                with self._lock:
                    self._stats["rejected"] += 1
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {
                    "ok": False,
                    "epoch": ep,
                    "wheel_path": str(whl),
                    "wheel_sha256": wheel_sha256,
                    "error": "py_compile_failed",
                    "compile_errors": compile_errors[:10],
                }
            pyc_ok = bool(compileall.compile_dir(str(pkg_dir), quiet=1))
            for ep_file in extra_py:
                pyc_ok = bool(compileall.compile_file(str(ep_file), quiet=1)) and pyc_ok
            if not pyc_ok:
                raise ValueError("compileall_failed")

            binary_sha256 = _collect_binary_receipts(tmp_dir)
            has_genesis = (tmp_dir / "chimera_genesis.py").is_file()
            manifest = {
                "schema": "chimera.release.manifest.v1",
                "epoch": ep,
                "tree_sha256": staged_sha,
                "py_files": staged_count,
                "staged_at": round(time.time(), 3),
                "source_wheel": str(whl),
                "wheel_sha256": wheel_sha256,
                "wheel_tags": wheel_tags,
                "has_chimera_genesis": has_genesis,
                "preserved_binaries": preserved,
                "preserved_binary_sha256": preserved_sha256,
                "binary_sha256": binary_sha256,
            }
            _atomic_write_json(tmp_dir / "RELEASE_MANIFEST.json", manifest)

            ver_res = self._verify_release_dir(tmp_dir, ep) if verify else {"ok": True, "skipped": True}
            if not ver_res.get("ok"):
                with self._lock:
                    self._stats["rejected"] += 1
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {
                    "ok": False,
                    "epoch": ep,
                    "wheel_path": str(whl),
                    "wheel_sha256": wheel_sha256,
                    "error": "standby_verification_failed",
                    "verify": ver_res,
                }

            dest = self.releases_root / ep
            if not _publish_new_epoch(tmp_dir, dest):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                with self._lock:
                    self._stats["rejected"] += 1
                return {"ok": False, "epoch": ep, "error": "epoch_exists"}
        except Exception as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            with self._lock:
                self._stats["rejected"] += 1
            return {
                "ok": False,
                "epoch": ep_requested or "",
                "wheel_path": str(whl),
                "wheel_sha256": wheel_sha256,
                "error": str(exc),
            }

        with self._lock:
            self._stats["staged"] += 1

        desired_res = None
        if write_desired:
            desired_res = self.write_desired_manifest(ep, verify_first=False)
            if not desired_res.get("ok"):
                return {**desired_res, "staged_dir": str(dest), "desired": desired_res}

        return {
            "ok": True,
            "epoch": ep,
            "staged_dir": str(dest),
            "wheel_path": str(whl),
            "wheel_sha256": wheel_sha256,
            "wheel_tags": wheel_tags,
            "extracted_files": extracted_files,
            "tree_sha256": staged_sha,
            "py_files": staged_count,
            "pyc_compiled": pyc_ok,
            "has_chimera_genesis": has_genesis,
            "preserved_binaries": preserved,
            "preserved_binary_sha256": preserved_sha256,
            "binary_sha256": binary_sha256,
            "verify": ver_res,
            "desired": desired_res,
        }

    def _verify_release_dir(self, rel_dir: Path, epoch: str, timeout_s: float = 12.0) -> dict[str, Any]:
        """Run py_compile + isolated import & MCP invariant probe against `rel_dir`."""
        pkg_dir = rel_dir / "chimera_tp"
        if not pkg_dir.is_dir():
            return {"ok": False, "epoch": epoch, "error": f"release_not_found:{epoch}"}

        # The Python tree digest excludes MSBuild data. Check the receipt
        # separately before promotion, while keeping earlier releases valid.
        if (pkg_dir / "omega_spine" / "dotnet_build.py").is_file():
            hook = rel_dir / _DOTNET_RECEIPT
            try:
                manifest = json.loads((rel_dir / "RELEASE_MANIFEST.json").read_bytes())
                expected = manifest["binary_sha256"][_DOTNET_RECEIPT]
                valid = (not hook.is_symlink() and hook.is_file()
                         and hmac.compare_digest(_sha256_file(hook), expected))
            except (OSError, ValueError, TypeError, KeyError):
                valid = False
            if not valid:
                return {"ok": False, "epoch": epoch, "error": "dotnet_receipt_mismatch"}

        try:
            before = _staged_identity(rel_dir, epoch)
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            return {"ok": False, "epoch": epoch, "error": "release_integrity"}
        extra_py = [rel_dir / rp for rp in _ROOT_ENTRYPOINTS if (rel_dir / rp).is_file()]
        compile_errors = _compile_tree_py(pkg_dir, extra_files=extra_py)
        if compile_errors:
            return {"ok": False, "epoch": epoch, "error": "py_compile_failed", "compile_errors": compile_errors[:10]}

        # Isolated subprocess import probe (confirms zero SyntaxError/ImportError in standby,
        # strictly imports ONLY from `rel_dir` with stdlib, and enforces exact 6 MCP tools when present!)
        probe_code = (
            "import sys, json, importlib\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "mods = ['chimera_tp.omega_spine', 'chimera_tp.omega_spine.streamable_mcp', "
            "'chimera_tp.omega_spine.hook_router', 'chimera_tp.omega_spine.release_conductor']\n"
            "loaded = [m for m in mods if importlib.import_module(m) is not None]\n"
            "mcp_mod = importlib.import_module('chimera_tp.omega_spine.streamable_mcp')\n"
            "tools = getattr(mcp_mod, 'EAGER_SUPER_TOOLS', None)\n"
            "tools_n = len(tools) if tools is not None else None\n"
            "if tools_n is not None and tools_n != 6:\n"
            "    raise SystemExit(f'invalid_mcp_tools_count:{tools_n}')\n"
            "print(json.dumps({'ok': True, 'loaded': loaded, 'mcp_tools_count': tools_n}))\n"
        )
        creation_flags = 0x08000000 if os.name == "nt" else 0
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", probe_code, str(rel_dir)],
                cwd=str(rel_dir),
                capture_output=True,
                text=True,
                timeout=max(3.0, float(timeout_s)),
                creationflags=creation_flags,
            )
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "epoch": epoch,
                    "error": "standby_import_failed",
                    "stderr": (proc.stderr or "")[-600:],
                    "ms": ms,
                }
            parsed = json.loads((proc.stdout or "{}").strip().splitlines()[-1])
        except Exception as exc:
            return {"ok": False, "epoch": epoch, "error": f"standby_probe_error:{exc}"}

        try:
            if _staged_identity(rel_dir, epoch) != before:
                raise ValueError("changed while probing")
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            return {"ok": False, "epoch": epoch, "error": "release_integrity"}
        tree_sha, py_count, _ = before
        with self._lock:
            self._stats["verified"] += 1
        return {
            "ok": bool(parsed.get("ok")),
            "epoch": epoch,
            "tree_sha256": tree_sha,
            "py_files": py_count,
            "loaded": parsed.get("loaded", []),
            "mcp_tools_count": parsed.get("mcp_tools_count"),
            "ms": ms,
        }

    def verify_standby(self, epoch: str, timeout_s: float = 12.0) -> dict[str, Any]:
        """Verify a staged release out-of-band WITHOUT stopping the active daemon."""
        ep = sanitize_epoch(epoch)
        return self._verify_release_dir(self.releases_root / ep, ep, timeout_s=timeout_s)

    def write_desired_manifest(
        self,
        epoch: str,
        *,
        rollback_epoch: str | None = None,
        verify_first: bool = True,
    ) -> dict[str, Any]:
        """Atomically write DESIRED_RELEASE.json after standby verification passes."""
        ep = sanitize_epoch(epoch)
        rel_dir = self.releases_root / ep
        if verify_first:
            vr = self.verify_standby(ep)
            if not vr.get("ok"):
                with self._lock:
                    self._stats["rejected"] += 1
                return {"ok": False, "epoch": ep, "error": "refused_unverified_release", "verify": vr}
        try:
            tree_sha, py_count, manifest_digest = _staged_identity(rel_dir, ep)
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": "release_integrity"}
        rb = sanitize_epoch(rollback_epoch) if rollback_epoch else self.active_epoch()
        if rb == ep:
            rb = ""
        manifest = {
            "schema": "chimera.desired_release.v1",
            "epoch": ep,
            "rollback_epoch": rb,
            "tree_sha256": tree_sha,
            "manifest_sha256": manifest_digest,
            "py_files": py_count,
            "requested_at": round(time.time(), 3),
            # Windows restart verification also probes the remote UI and RTC.
            # Record the actual protocol so a reboot can revalidate this epoch.
            "health_endpoints": ["/.well-known/chimera.json", "/mcp"] + (
                ["/remote", "/remote/rtc/status"] if os.name == "nt" else []
            ),
        }
        _atomic_write_json(self.desired_manifest_path, manifest)
        with self._lock:
            self._stats["desired_writes"] += 1
        return {"ok": True, "desired_manifest": str(self.desired_manifest_path), "manifest": manifest}

    def pack_release_payload(self, epoch: str) -> dict[str, Any]:
        ep = sanitize_epoch(epoch)
        rel_dir = self.releases_root / ep
        pkg_dir = rel_dir / "chimera_tp"
        if not pkg_dir.is_dir():
            raise ValueError(f"Release not found: {rel_dir}")
        identity = _staged_identity(rel_dir, ep)
        tree_sha, py_count, _ = identity
        buf = io.BytesIO()
        packed_artifacts: dict[str, str] = {}
        def _add_regular_file(tf_obj: tarfile.TarFile, fp: Path, arcname: str) -> None:
            # Always emit REGTYPE (never LNKTYPE) even when `.cas` hardlinks share an inode.
            data = fp.read_bytes()
            ti = tarfile.TarInfo(name=arcname)
            ti.size = len(data)
            ti.mode = 0o644
            try:
                ti.mtime = int(fp.stat().st_mtime)
            except OSError:
                ti.mtime = 0
            tf_obj.addfile(ti, io.BytesIO(data))

        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
            for dirpath, dirnames, filenames in os.walk(pkg_dir):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
                for fn in sorted(filenames):
                    # Do NOT ship OS-specific binaries across peers (each peer preserves its own or stages its wheel!)
                    if Path(fn).suffix.lower() in _PACK_EXCLUDE_SUFFIXES:
                        continue
                    fp = Path(dirpath) / fn
                    arcname = fp.relative_to(rel_dir).as_posix()
                    if arcname.casefold() == "chimera_tp/_bin/chimera-rtc":
                        continue
                    _add_regular_file(tf, fp, arcname)
                    if arcname in _RELEASE_DATA:
                        packed_artifacts[arcname] = _sha256_file(fp)
            for root_ep in _ROOT_ENTRYPOINTS:
                ep_fp = rel_dir / root_ep
                if ep_fp.is_file():
                    _add_regular_file(tf, ep_fp, root_ep)
                    packed_artifacts[root_ep] = _sha256_file(ep_fp)
        if _staged_identity(rel_dir, ep) != identity:
            raise ValueError("staged release changed during packing")
        archive_bytes = buf.getvalue()
        if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
            raise ValueError(f"Release archive exceeds limit ({len(archive_bytes)} > {_MAX_ARCHIVE_BYTES})")
        archive_sha = hashlib.sha256(archive_bytes).hexdigest()
        return {
            "schema": "chimera.release.wire.v1",
            "epoch": ep,
            "tree_sha256": tree_sha,
            "py_files": py_count,
            "has_chimera_genesis": "chimera_genesis.py" in packed_artifacts,
            "packed_artifacts_sha256": dict(sorted(packed_artifacts.items())),
            "archive_sha256": archive_sha,
            "archive_bytes": len(archive_bytes),
            "hmac_sha256": _sign_digest(archive_sha, ep),
            "archive_b64": base64.b64encode(archive_bytes).decode("ascii"),
        }

    def receive_release(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Receive, verify, extract & standby-test a peer-replicated release (zero SSH!)."""
        ep = sanitize_epoch(str(payload.get("epoch") or ""))
        expected_sha = str(payload.get("archive_sha256") or "").strip().lower()
        b64 = str(payload.get("archive_b64") or "")
        if not b64 or not expected_sha:
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": "missing_archive_or_sha256"}

        try:
            archive_bytes = base64.b64decode(b64.encode("ascii"), validate=True)
        except Exception as exc:
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": f"invalid_base64:{exc}"}

        if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": "archive_too_large"}

        actual_sha = hashlib.sha256(archive_bytes).hexdigest()
        if not hmac.compare_digest(actual_sha, expected_sha):
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": "archive_sha256_mismatch"}

        if not _verify_hmac(actual_sha, ep, str(payload.get("hmac_sha256") or "")):
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": "hmac_verification_failed"}

        self.releases_root.mkdir(parents=True, exist_ok=True)
        dest = self.releases_root / ep
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".recv-{ep}-", dir=str(self.releases_root)))
        try:
            extracted_files = _safe_extract_tar_gz(archive_bytes, tmp_dir, reject_cross_os_binaries=True)
            if not (tmp_dir / "chimera_tp").is_dir():
                raise ValueError("Archive missing chimera_tp root directory")
            preserved = self._preserve_platform_binaries(tmp_dir, self._find_native_donor(exclude_epoch=ep))
            preserved_sha256 = {rel: _sha256_file(tmp_dir / rel) for rel in preserved if (tmp_dir / rel).is_file()}
            tree_sha, py_count, _ = _compute_tree_manifest(tmp_dir / "chimera_tp")
            expected_tree = str(payload.get("tree_sha256") or "").strip().lower()
            if expected_tree and not hmac.compare_digest(tree_sha, expected_tree):
                raise ValueError(f"tree_sha256 mismatch: {tree_sha} != {expected_tree}")
            binary_sha256 = _collect_binary_receipts(tmp_dir)
            has_genesis = (tmp_dir / "chimera_genesis.py").is_file()
            _atomic_write_json(
                tmp_dir / "RELEASE_MANIFEST.json",
                {
                    "schema": "chimera.release.manifest.v1",
                    "epoch": ep,
                    "tree_sha256": tree_sha,
                    "py_files": py_count,
                    "received_at": round(time.time(), 3),
                    "has_chimera_genesis": has_genesis,
                    "preserved_binaries": preserved,
                    "preserved_binary_sha256": preserved_sha256,
                    "binary_sha256": binary_sha256,
                },
            )
            if not _publish_new_epoch(tmp_dir, dest):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                with self._lock:
                    self._stats["rejected"] += 1
                return {"ok": False, "epoch": ep, "error": "epoch_exists"}
        except Exception as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": str(exc)}

        verify_res = self.verify_standby(ep)
        if not verify_res.get("ok"):
            with self._lock:
                self._stats["rejected"] += 1
            return {"ok": False, "epoch": ep, "error": "standby_verification_failed", "verify": verify_res}

        with self._lock:
            self._stats["received"] += 1

        desired_res = None
        if bool(payload.get("write_desired", False)):
            desired_res = self.write_desired_manifest(ep, verify_first=False)
            if not desired_res.get("ok"):
                return {**desired_res, "staged_dir": str(dest), "desired": desired_res}

        return {
            "ok": True,
            "epoch": ep,
            "extracted_files": extracted_files,
            "tree_sha256": tree_sha,
            "py_files": py_count,
            "has_chimera_genesis": has_genesis,
            "preserved_binaries": preserved,
            "preserved_binary_sha256": preserved_sha256,
            "binary_sha256": binary_sha256,
            "verify": verify_res,
            "desired": desired_res,
        }

    def replicate_to_peer(
        self,
        epoch: str,
        peer_url: str,
        *,
        write_desired: bool = True,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        """Push a staged release to a peer daemon via HTTP `/v1/omega/release/receive` (PHANTOM-ready)."""
        wire = self.pack_release_payload(epoch)
        wire["write_desired"] = bool(write_desired)
        url = peer_url.rstrip("/") + "/v1/omega/release/receive"
        req = urllib.request.Request(
            url,
            data=json.dumps(wire).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if not _is_loopback_url(url):
            try:
                from ..platform.peer_guard import authenticate_peer_request

                authenticate_peer_request(req, peer_url.rstrip("/"))
            except Exception:
                pass
        t0 = time.perf_counter()
        opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if _is_loopback_url(url)
            else urllib.request.build_opener()
        )
        try:
            with opener.open(req, timeout=max(5.0, float(timeout_s))) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                peer_res = json.loads(raw)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:400]
            return {"ok": False, "epoch": wire["epoch"], "peer_url": url, "http_status": exc.code, "error": err_body}
        except Exception as exc:
            return {"ok": False, "epoch": wire["epoch"], "peer_url": url, "error": str(exc)}

        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if peer_res.get("ok"):
            with self._lock:
                self._stats["replicated"] += 1
        return {
            "ok": bool(peer_res.get("ok")),
            "epoch": wire["epoch"],
            "peer_url": url,
            "archive_bytes": wire["archive_bytes"],
            "ms": ms,
            "peer_response": peer_res,
        }

    def render_os_watcher_units(self, watcher_script: str | Path | None = None) -> dict[str, Any]:
        """Return ready-to-install Linux systemd.path + service units for OS-driven zero-shell convergence."""
        rel_root_posix = self.releases_root.as_posix()
        script_posix = str(watcher_script or "/home/svhome/DEV/chimera-tp/scripts/chimera_release_watcher.py")
        path_unit = (
            "[Unit]\n"
            "Description=Watch CHIMERA DESIRED_RELEASE.json for atomic self-converging updates\n\n"
            "[Path]\n"
            f"PathChanged={rel_root_posix}/DESIRED_RELEASE.json\n"
            "Unit=chimera-release-watcher.service\n\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )
        service_unit = (
            "[Unit]\n"
            "Description=CHIMERA Atomic Release Convergence & Dead-Man Rollback\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart=/usr/bin/python3 {script_posix} --converge --releases-root {rel_root_posix}\n"
        )
        return {
            "ok": True,
            "systemd_path_unit": path_unit,
            "systemd_service_unit": service_unit,
            "desired_manifest_path": str(self.desired_manifest_path),
        }

    def status(self) -> dict[str, Any]:
        staged: list[str] = []
        if self.releases_root.is_dir():
            for d in sorted(self.releases_root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if d.is_dir() and not d.name.startswith(".") and (d / "chimera_tp").is_dir():
                    staged.append(d.name)
        desired = None
        if self.desired_manifest_path.is_file():
            try:
                desired = json.loads(self.desired_manifest_path.read_text(encoding="utf-8"))
            except Exception:
                desired = {"error": "unreadable"}
        receipt = None
        if self.receipt_path.is_file():
            try:
                receipt = json.loads(self.receipt_path.read_text(encoding="utf-8"))
            except Exception:
                receipt = {"error": "unreadable"}
        with self._lock:
            stats = dict(self._stats)
        return {
            "ok": True,
            "releases_root": str(self.releases_root),
            "active_epoch": self.active_epoch(),
            "staged_epochs": staged[:12],
            "desired": desired,
            "last_receipt": receipt,
            "hmac_enabled": bool(_hmac_key()),
            "stats": stats,
        }
