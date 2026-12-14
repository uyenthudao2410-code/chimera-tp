"""CHIMERA Omega-Spine: Polyglot X-Ray, Akashic Cortex, Iron Cage, Precog, Streamable MCP & Hooks."""

from __future__ import annotations

from importlib import import_module

# Resolve symbols at the point of use. Do not memoize them on the package:
# the dashboard can reload individual sibling modules in a running process.
_MODULES = {
    "akashic_cortex": ("AkashicCortex", "get_akashic_cortex"),
    "csharp_xray": (
        "outline_file", "callgraph_slice", "surgical_bundle", "syntax_gate_csharp",
        "impacted_dotnet_tests",
    ),
    "workspace_paths": ("resolve_safe_repo",),
    "iron_cage": (
        "apply_royal_ui_tier", "cage_worker_pid", "spawn_caged", "SingleflightCommandCache",
        "cage_sweep_agent_children",
    ),
    "precog_tournament": (
        "PrecogVerifier", "ShadowTournament", "get_precog_verifier", "get_shadow_tournament",
    ),
    "streamable_mcp": ("StreamableMcpServer", "handle_mcp_request", "get_mcp_server"),
    "runtime": ("OmegaSpineRuntime",),
    "hook_router": (
        "HookRouter", "SpeculativeCache", "ANTIGRAVITY_PROTOJSON_FIELDS",
        "project_antigravity_wire", "handle_hook_event", "get_hook_router",
    ),
    "release_conductor": ("ReleaseConductor", "context_hygiene_audit", "default_releases_root"),
    "mnemosyne_cortex": (
        "MnemosyneCortex", "get_mnemosyne_cortex", "TIER_SOVEREIGN_VETO",
        "TIER_ARCHITECTURAL_DECISION", "TIER_PROVEN_DEAD_END", "TIER_CAUSAL_CHAIN",
        "TIER_EPISODIC_TRACE",
    ),
    "guard_evolver": ("GuardEvolver", "get_guard_evolver"),
    "hyper_synapse": ("HyperSynapseEngine", "compute_thermal_posture"),
    "quota_shield": (
        "QuotaShieldEngine", "get_quota_shield", "detect_shell_chain",
        "detect_reverse_oauth_violation", "check_network_timezone_alignment",
        "classify_tool_weight", "is_clean_single_readonly_command",
    ),
}
_EXPORTS = {name: module for module, names in _MODULES.items() for name in names}
__all__ = list(_EXPORTS)


def __getattr__(name: str):
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{_EXPORTS[name]}", __name__), name)


def __dir__():
    return sorted(set(globals()).union(__all__))
