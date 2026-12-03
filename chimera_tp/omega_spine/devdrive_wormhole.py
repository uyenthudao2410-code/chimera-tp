"""CHIMERA-OMEGA Mutation 1: ReFS Dev-Drive (`V:\\`) Zero-Copy Build Wormhole.

Redirects compiler/test transient staging (`TEMP`/`TMP`) and C# `obj/` intermediate trees
onto Windows ReFS Dev Drive (`V:\\.chimera-forge`) via transparent NTFS Directory Junctions:
- `0` source files moved off `E:\\DEV\\...`
- `0` untracked files added to `git status` (`obj/` is gitignored)
- `0%` synchronous Windows Defender NTFS filter-driver tax on `.dll`/`.pdb`/`.rsp` writes
- Atomic backup + rollback if junction creation ever fails.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

_IS_WIN = os.name == "nt"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if _IS_WIN else 0
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_SKIP_DIRS = frozenset({
    "bin", "obj", ".git", "node_modules", "__pycache__",
    ".vs", ".idea", ".venv", "venv", "TestResults",
})

_FORGE_LOCK = threading.Lock()
_PREPARED_FORGE_ROOTS: set[str] = set()


def is_reparse_dir(path: Path) -> bool:
    """Return True when `path` is an NTFS junction or directory symlink."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        attrs = int(getattr(st, "st_file_attributes", 0) or 0)
        return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def detect_dev_drive(preferred: str | Path | None = None, min_free_gb: float = 2.0) -> Path | None:
    """Detect available Windows Dev Drive (`V:/` by default or `CHIMERA_DEV_DRIVE`)."""
    raw = str(preferred or os.environ.get("CHIMERA_DEV_DRIVE") or ("V:/" if _IS_WIN else "")).strip()
    if not raw:
        return None
    if os.environ.get("CHIMERA_DISABLE_DEVDRIVE") == "1":
        return None
    root = Path(raw)
    try:
        if not root.is_dir():
            return None
        free_gb = shutil.disk_usage(root).free / (1024 ** 3)
        if free_gb < min_free_gb:
            return None
        return root
    except OSError:
        return None


def prepare_devdrive_build_env(
    base_env: dict[str, str] | None = None,
    *,
    dev_drive: str | Path | None = None,
) -> dict[str, str] | None:
    """Return environment routing compiler/test `TEMP`/`TMP` onto `V:\\.chimera-forge\\tmp`."""
    dd = detect_dev_drive(dev_drive)
    if dd is None:
        return base_env
    forge_root = dd / ".chimera-forge"
    tmp_dir = forge_root / "tmp"
    key = str(tmp_dir)
    if key not in _PREPARED_FORGE_ROOTS:
        with _FORGE_LOCK:
            if key not in _PREPARED_FORGE_ROOTS:
                try:
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    (forge_root / "obj").mkdir(parents=True, exist_ok=True)
                    _PREPARED_FORGE_ROOTS.add(key)
                except OSError:
                    return base_env
    env = dict(base_env if base_env is not None else os.environ)
    env["TEMP"] = key
    env["TMP"] = key
    env["TMPDIR"] = key
    return env


def _iter_repo_csprojs(repo_root: Path, max_projects: int = 120) -> list[Path]:
    found: list[Path] = []
    stack = [repo_root]
    while stack and len(found) < max_projects:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for de in it:
                    if de.is_dir(follow_symlinks=False):
                        if de.name not in _SKIP_DIRS and not de.name.startswith("."):
                            stack.append(Path(de.path))
                    elif de.is_file(follow_symlinks=False) and de.name.lower().endswith(".csproj"):
                        found.append(Path(de.path))
        except OSError:
            continue
    found.sort()
    return found


def _create_junction(link_path: Path, target_path: Path) -> tuple[bool, str]:
    target_path.mkdir(parents=True, exist_ok=True)
    if _IS_WIN:
        proc = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            timeout=10.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and link_path.exists():
            return True, ""
        return False, (proc.stderr or proc.stdout or f"mklink_rc_{proc.returncode}").strip()
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return True, ""
    except OSError as exc:
        return False, str(exc)


def _remove_junction_only(link_path: Path) -> bool:
    """Remove directory junction/symlink WITHOUT deleting target contents."""
    try:
        if link_path.is_symlink():
            link_path.unlink()
            return True
        if _IS_WIN and is_reparse_dir(link_path):
            os.rmdir(link_path)
            return True
    except OSError:
        return False
    return False


def mount_csharp_obj_wormhole(
    repo: str | Path,
    *,
    dev_drive: str | Path | None = None,
    max_projects: int = 120,
) -> dict[str, Any]:
    """Atomically bridge all C# `obj/` directories in `repo` onto ReFS Dev Drive (`V:\\.chimera-forge\\obj`)."""
    repo_root = Path(repo).resolve()
    if not repo_root.is_dir():
        return {"ok": False, "error": f"repo_not_found:{repo_root}"}
    dd = detect_dev_drive(dev_drive)
    if dd is None:
        return {"ok": False, "error": "dev_drive_unavailable", "repo": str(repo_root)}

    slug_hash = hashlib.blake2s(str(repo_root).lower().encode("utf-8"), digest_size=6).hexdigest()
    forge_repo_root = dd / ".chimera-forge" / "obj" / f"{repo_root.name}_{slug_hash}"
    csprojs = _iter_repo_csprojs(repo_root, max_projects=max_projects)

    mounted: list[str] = []
    already_linked: list[str] = []
    errors: list[dict[str, str]] = []

    for cp in csprojs:
        proj_dir = cp.parent
        rel_proj = proj_dir.relative_to(repo_root)
        obj_dir = proj_dir / "obj"
        bak_dir = proj_dir / "obj._chimera_bak"
        v_obj = forge_repo_root / rel_proj / "obj"

        if obj_dir.exists() and is_reparse_dir(obj_dir):
            already_linked.append(rel_proj.as_posix())
            continue

        try:
            v_obj.mkdir(parents=True, exist_ok=True)
            had_existing = obj_dir.exists()
            if had_existing:
                shutil.copytree(obj_dir, v_obj, dirs_exist_ok=True)
                if bak_dir.exists():
                    shutil.rmtree(bak_dir, ignore_errors=True)
                obj_dir.rename(bak_dir)

            ok_j, err_j = _create_junction(obj_dir, v_obj)
            if not ok_j:
                if had_existing and bak_dir.exists() and not obj_dir.exists():
                    bak_dir.rename(obj_dir)
                errors.append({"project": rel_proj.as_posix(), "error": err_j})
                continue

            if had_existing and bak_dir.exists():
                shutil.rmtree(bak_dir, ignore_errors=True)
            mounted.append(rel_proj.as_posix())
        except Exception as exc:
            if bak_dir.exists() and not obj_dir.exists():
                try:
                    bak_dir.rename(obj_dir)
                except OSError:
                    pass
            errors.append({"project": rel_proj.as_posix(), "error": str(exc)})

    return {
        "ok": len(errors) == 0,
        "repo": str(repo_root),
        "forge_root": str(forge_repo_root),
        "csproj_total": len(csprojs),
        "mounted_count": len(mounted),
        "already_linked_count": len(already_linked),
        "mounted": mounted[:40],
        "errors": errors[:10],
    }


def unmount_csharp_obj_wormhole(repo: str | Path, *, restore_files: bool = True) -> dict[str, Any]:
    """Restore Dev-Drive `obj/` junctions back into regular directories inside `repo`."""
    repo_root = Path(repo).resolve()
    if not repo_root.is_dir():
        return {"ok": False, "error": f"repo_not_found:{repo_root}"}
    csprojs = _iter_repo_csprojs(repo_root, max_projects=200)
    unmounted: list[str] = []
    errors: list[dict[str, str]] = []

    for cp in csprojs:
        proj_dir = cp.parent
        rel_proj = proj_dir.relative_to(repo_root).as_posix()
        obj_dir = proj_dir / "obj"
        if not obj_dir.exists() or not is_reparse_dir(obj_dir):
            continue
        try:
            resolved_target = obj_dir.resolve()
            if not _remove_junction_only(obj_dir):
                errors.append({"project": rel_proj, "error": "remove_junction_failed"})
                continue
            if restore_files and resolved_target.is_dir():
                shutil.copytree(resolved_target, obj_dir, dirs_exist_ok=True)
            unmounted.append(rel_proj)
        except Exception as exc:
            errors.append({"project": rel_proj, "error": str(exc)})

    return {
        "ok": len(errors) == 0,
        "repo": str(repo_root),
        "unmounted_count": len(unmounted),
        "unmounted": unmounted,
        "errors": errors,
    }
