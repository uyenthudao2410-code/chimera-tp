"""CHIMERA-FRONTIER — lazy package exports for the numerical engines."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ChimeraFrontierEngine",
    "get_default_frontier",
]


def __getattr__(name: str) -> Any:
    if name in ("ChimeraFrontierEngine", "get_default_frontier"):
        from . import engine

        return getattr(engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
