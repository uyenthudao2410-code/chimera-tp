"""CHIMERA-NCM: Next-Concept Modeling Evolution Suite (Waves 1-3, 100% lazy-loaded, 0 B boot RSS).

Adapts the core mathematical invariants of Stanford Hazy Research's Next-Concept Modeling
(arXiv:2610.14162) — Multiscale Residual Hierarchies, Nested-Dropout Self-Sufficiency,
and Coarse Global Planning before Parallel Fine Execution — into CHIMERA-TP's 5 Unified
Organs while strictly obeying all 7 Invariant Laws (0 B boot RSS, 100% Python stdlib,
0 NumPy, 0 banned OS-choke APIs, Law-6 human-gated evolution).

Importing this package does NOT eagerly import any submodule; symbols resolve lazily
via PEP 562 ``__getattr__``.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_MODULE_EXPORTS: dict[str, tuple[str, ...]] = {
    "pyramid_context": (
        "ConceptPyramidBuilder",
        "PYRAMID_LEVELS",
        "build_concept_pyramid",
        "estimate_tokens_fast",
    ),
    "concept_precog": (
        "CoarseToFineStreamTap",
        "ConceptPrecogEngine",
        "PRECOG_STAGES",
    ),
    "vsa_rvq": (
        "RVQ_CODE_BYTES",
        "RVQ_LEVEL_SIZES",
        "VsaResidualQuantizer",
        "pack_rvq_6b",
        "unpack_rvq_6b",
    ),
    "concept_wire": (
        "CONCEPT_WIRE_MAGIC",
        "ConceptWireCodec",
        "ConceptWirePacket",
        "simulate_lossy_channel",
    ),
    "macro_swarm": (
        "CoarseConceptBlueprint",
        "MacroNcmSwarmOrchestrator",
        "ResidualCoherenceOracle",
    ),
    "adaptive_ncm": (
        "AdaptiveNcmGate",
        "AdaptiveNcmSimulator",
        "FristonDepthPolicy",
    ),
    "ncm_artillery": (
        "NcmArtilleryBridge",
        "NocturnalConceptDistiller",
        "SpeculativeConceptDrafter",
    ),
    "engine": (
        "ChimeraNcmEngine",
        "get_default_ncm",
    ),
}

_EXPORTS: dict[str, str] = {
    name: mod for mod, names in _MODULE_EXPORTS.items() for name in names
}
_SUBMODULES: set[str] = set(_MODULE_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        return import_module(f".{name}", __name__)
    mod_name = _EXPORTS.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(import_module(f".{mod_name}", __name__), name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | _EXPORTS.keys() | _SUBMODULES)


__all__ = sorted(_EXPORTS.keys())
