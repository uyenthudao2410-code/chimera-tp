"""Lazy discovery of the numerical worker stack. The substrate itself needs none of it."""

from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def numeric_status():
    try:
        import numpy
        import torch
    except (ImportError, OSError) as exc:
        return None, str(exc)
    return (numpy, torch), None


def numeric():
    packages, reason = numeric_status()
    if packages is None:
        raise RuntimeError("TALA worker needs NumPy and PyTorch: " + reason)
    return packages


@lru_cache(maxsize=1)
def upstream_status():
    try:
        from tala.config import TALAConfig
        from tala.models.components import apply_rope, attention, causal_document_mask
        from tala.models.loop_transformer import LoopedTransformer
    except (ImportError, OSError) as exc:
        return None, str(exc)
    return (TALAConfig, LoopedTransformer, apply_rope, attention, causal_document_mask), None


def upstream():
    api, reason = upstream_status()
    if api is None:
        raise RuntimeError("TALA worker needs the pinned upstream implementation: " + reason)
    return api
