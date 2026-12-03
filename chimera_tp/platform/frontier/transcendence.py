"""JSON adapters behind the existing /v1/frontier/dispatch surface. Imports are action-local."""

from __future__ import annotations

from pathlib import Path


def dispatch(action, params, *, repo_root):
    p = dict(params)
    try:
        return _run(action.removeprefix("xxxiv_"), p, repo_root)
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError) as exc:
        return dict(ok=False, error="invalid_transcendence_request", detail=str(exc))


def _run(action, p, repo_root):
    if action in ("sheaf", "diffuse"):
        from .sheaf_cohomology import GraphSheaf
        graph = GraphSheaf(p.pop("nodes"), p.pop("edges"), p.pop("faces", ()))
        return graph.analyze(**p) if action == "sheaf" else graph.diffuse(**p)
    if action == "transport":
        from .wasserstein_fluid import sinkhorn, telemetry_costs
        if "telemetry" in p:
            if "costs" in p:
                raise ValueError("choose explicit costs or guarded telemetry")
            p["costs"] = telemetry_costs(p.pop("telemetry"), p.pop("weights"))
        return sinkhorn(**p)
    if action == "proximal":
        from .wasserstein_fluid import proximal_step
        return proximal_step(**p)
    if action == "drift":
        from .wasserstein_fluid import drift_monitor, fisher_rao
        if "calibration" in p:
            return drift_monitor(**p)
        return dict(ok=True, distance_rad=fisher_rao(**p))
    if action.startswith("invariant_"):
        from .noether_invariant import discover, discover_from_exports, inspect_frames
        return {"invariant_fit": discover, "invariant_exports": discover_from_exports,
                "invariant_check": inspect_frames}[action](**p)
    if action in ("padic", "basins"):
        from .padic_cortex import PadicIndex
        builders = {"paths": PadicIndex, "parents": PadicIndex.from_parents, "python_source": PadicIndex.from_python}
        keys = builders.keys() & p.keys()
        if len(keys) != 1:
            raise ValueError("supply exactly one path map, parent map or Python source")
        key, = keys
        index = builders[key](p.pop(key))
        return index.describe_pair(**p) if action == "padic" else index.basins(**p)
    if action == "propagate":
        from .propagator_mind import PropagatorNetwork
        return PropagatorNetwork(p.pop("facts"), p.pop("rules")).solve(**p)
    if action == "reuse":
        from .maxwell_demon import reuse_build_step
        raw = p.pop("input_hex")
        if not isinstance(raw, str) or len(raw) > 2**21:
            raise ValueError("expected hex input up to 1 MiB")
        include = p.pop("return_result", False)
        if type(include) is not bool:
            raise ValueError("return_result must be boolean")
        result, stats = reuse_build_step(Path(repo_root)/".chimera"/"landauer", payload=bytes.fromhex(raw), **p)
        if include:
            stats["output_hex"] = result.hex()
        return dict(ok=True, **stats)
    if action == "reconcile":
        from .maxwell_demon import reconcile
        return reconcile(**p)
    if action == "energy":
        from .maxwell_demon import energy_accounting
        return energy_accounting(**p)
    if action == "propose":
        from .godel_engine import propose
        return propose(**p)
    if action == "verify":
        from .godel_engine import verify
        return dict(ok=verify(**p))
    if action.startswith("functor_"):
        from .functor_os import adjunction, audit_proposal, compile_adapter, naturality
        return {"functor_naturality": naturality, "functor_adjunction": adjunction,
                "functor_adapter": compile_adapter, "functor_audit": audit_proposal}[action](**p)
    if action == "ab":
        from .transcendence_bench import benchmark
        return benchmark(**p)
    return dict(ok=False, error="unknown_transcendence_action")
