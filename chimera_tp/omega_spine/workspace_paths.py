"""Resolve the workspace without importing parsers or building an X-Ray index."""
from __future__ import annotations

import os
from pathlib import Path


def _is_chimera_release_dir(path: Path) -> bool:
    """Detect whether path sits inside Chimera's own install/release directory."""
    norm = str(path).replace("\\", "/").lower().rstrip("/")
    markers = (
        "/appdata/local/chimera/releases",
        "/.local/share/chimera/releases",
    )
    for marker in markers:
        idx = norm.find(marker)
        if idx != -1:
            after = idx + len(marker)
            if after == len(norm) or norm[after] == "/":
                return True
    return False


def resolve_safe_repo(repo: str | None, fallback_cwd: str | None = None) -> Path:
    """Resolve a workspace repository safely, rejecting accidental fallback to Chimera's install/release dir."""
    raw_repo = (repo or "").strip()
    raw_fallback = (fallback_cwd or "").strip()

    if not raw_repo or raw_repo in (".", "./", ".\\"):
        base_str = raw_fallback if raw_fallback else os.getcwd()
        base_path = Path(base_str).expanduser()
        try:
            resolved = base_path.resolve()
        except OSError:
            resolved = base_path
        if _is_chimera_release_dir(resolved) or _is_chimera_release_dir(base_path):
            raise ValueError(
                f"Refusing to resolve workspace to Chimera's own install/release directory ({resolved}). "
                "Pass an explicit `repo` path (e.g. repo='E:/dev/your-project') instead of relying on the daemon CWD."
            )
        if not resolved.exists() or not resolved.is_dir():
            raise ValueError(f"Repository path does not exist or is not a directory: {resolved}")
        return resolved

    p = Path(raw_repo).expanduser()
    if p.is_absolute():
        try:
            resolved = p.resolve()
        except OSError:
            resolved = p
        if not resolved.exists() or not resolved.is_dir():
            raise ValueError(f"Repository path does not exist or is not a directory: {resolved}")
        return resolved

    anchor_str = raw_fallback if raw_fallback else os.getcwd()
    anchor = Path(anchor_str).expanduser()
    try:
        anchor_resolved = anchor.resolve()
    except OSError:
        anchor_resolved = anchor

    candidate = anchor_resolved / p
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate

    if _is_chimera_release_dir(anchor_resolved) or _is_chimera_release_dir(resolved):
        raise ValueError(
            f"Refusing to resolve relative repo '{raw_repo}' inside Chimera's own install/release directory ({resolved}). "
            "Pass an explicit absolute `repo` path for your workspace."
        )
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"Repository path does not exist or is not a directory: {resolved}")
    return resolved
