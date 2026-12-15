"""Shared MCP runtime. Construct hook-only services only on first use."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Callable

from .iron_cage import IronCage
from .precog_tournament import PrecogVerifier, ShadowTournament
from .streamable_mcp import (
    OmegaHiveStore,
    OmegaSessionRegistry,
    SessionReadDedupCache,
    StreamableMcpServer,
    resolve_akashic_cortex,
)


class OmegaSpineRuntime:
    """Single clean container uniting IronCage, Precog, Tournament, MCP, Hooks, Akashic, Mnemosyne & Guard."""

    def __init__(
        self,
        *,
        ops_dir: Path | None = None,
        ephemeral: bool = False,
        enable_dotnet_build: bool | None = None,
        on_activity: Callable[[str, bool, int], None] | None = None,
    ) -> None:
        self._scratch = None
        if ephemeral and ops_dir is None:
            from tempfile import TemporaryDirectory
            self._scratch = TemporaryDirectory(prefix="chimera-session-")
            ops_dir = Path(self._scratch.name)
        self._ops_dir = Path(ops_dir) if ops_dir is not None else None
        self._ephemeral = bool(ephemeral)
        if enable_dotnet_build is None:
            enable_dotnet_build = os.environ.get("CHIMERA_PRECOG_DOTNET_BUILD", "0") == "1"
        self.iron_cage = IronCage()
        self.precog = PrecogVerifier(
            iron_cage=self.iron_cage,
            enable_dotnet_build=bool(enable_dotnet_build),
        )
        self.tournament = ShadowTournament(iron_cage=self.iron_cage)
        self.hive = OmegaHiveStore()
        self.sessions = OmegaSessionRegistry()
        self.read_dedup = SessionReadDedupCache()
        self._init_lock = threading.RLock()
        self._hooks = self._speculative_cache = self._quota_shield = None
        self._probe_services = None
        db_path = (Path(ops_dir) / "omega_akashic.sqlite") if (ephemeral and ops_dir is not None) else None
        self._db_path = db_path
        self._cortex: Any = None
        self._release_conductor: Any = None
        self._mn_lock = threading.Lock()
        self._mnemosyne: Any = None
        self._guard: Any = None
        self._hyper_synapse: Any = None
        self._prometheus_zero: Any = None
        self._singularity_zero: Any = None
        self._darwin: Any = None
        self.mcp = StreamableMcpServer(
            iron_cage=self.iron_cage,
            precog=self.precog,
            tournament=self.tournament,
            hive=self.hive,
            sessions=self.sessions,
            read_dedup=self.read_dedup,
            on_activity=on_activity,
        )
        self.mcp.attach_runtime(self)

    @property
    def quota_shield(self):
        with self._init_lock:
            if self._quota_shield is None:
                from .quota_shield import QuotaShieldEngine
                self._quota_shield = QuotaShieldEngine(ephemeral_bios=self._ephemeral)
            return self._quota_shield

    @property
    def speculative_cache(self):
        with self._init_lock:
            if self._speculative_cache is None:
                from .speculative_cache import SpeculativeCache
                self._speculative_cache = SpeculativeCache(max_entries=64, ttl_s=45.0)
            return self._speculative_cache

    @property
    def probe_services(self):
        with self._init_lock:
            if self._probe_services is None:
                from .probe_services import ProbeServices
                self._probe_services = ProbeServices(
                    self.sessions, ephemeral=self._ephemeral,
                    ops_dir=self._ops_dir if self._ephemeral else None,
                )
            return self._probe_services

    @property
    def hooks(self):
        with self._init_lock:
            if self._hooks is None:
                self._hooks = self._build_hooks()
            return self._hooks

    def _build_hooks(self):
        from .hook_router import HookRouter

        return HookRouter(
            iron_cage=self.iron_cage,
            precog=self.precog,
            cortex_provider=lambda: self.cortex,
            ephemeral_ops_dir=self._ops_dir if self._ephemeral else None,
            hive=self.hive,
            sessions=self.sessions,
            mnemosyne_provider=lambda: self.mnemosyne,
            guard_provider=lambda: self.guard,
            speculative_cache=self.speculative_cache,
            probe_services=self.probe_services,
            quota_shield=self.quota_shield,
            read_dedup=self.read_dedup,
            singularity_provider=lambda: self._singularity_zero,
        )

    @property
    def mnemosyne(self) -> Any | None:
        """Lazy-loaded MnemosyneCortex (+0 MB idle RSS until first accessed)."""
        if self._mnemosyne is not None:
            return self._mnemosyne
        with self._mn_lock:
            if self._mnemosyne is not None:
                return self._mnemosyne
            try:
                from .mnemosyne_cortex import MnemosyneCortex, get_mnemosyne_cortex
                if self._ephemeral:
                    mn_path = (self._ops_dir / "mnemosyne.sqlite") if self._ops_dir is not None else None
                    self._mnemosyne = MnemosyneCortex(db_path=mn_path, ephemeral=True)
                else:
                    self._mnemosyne = get_mnemosyne_cortex()
                return self._mnemosyne
            except Exception:
                return None

    @property
    def guard(self) -> Any | None:
        """Lazy-loaded 4D GuardEvolver (+0 MB idle RSS until first accessed)."""
        if self._guard is not None:
            return self._guard
        mn = self.mnemosyne
        if mn is None:
            return None
        with self._mn_lock:
            if self._guard is not None:
                return self._guard
            try:
                from .guard_evolver import GuardEvolver
                rules_p = (
                    (self._ops_dir / "crystallized_reflexes.json")
                    if (self._ephemeral and self._ops_dir is not None)
                    else None
                )
                self._guard = GuardEvolver(mn, akashic=self.cortex, rules_path=rules_p)
                return self._guard
            except Exception:
                return None

    def ingest_speculation(
        self,
        repo: str,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        *,
        sync: bool = False,
    ) -> dict[str, Any]:
        return self.hooks.ingest_speculation(repo, paths=paths, symbols=symbols, sync=sync)

    @property
    def hyper_synapse(self) -> Any:
        if self._hyper_synapse is None:
            with self._mn_lock:
                if self._hyper_synapse is None:
                    from .hyper_synapse import HyperSynapseEngine

                    self._hyper_synapse = HyperSynapseEngine(mcp_server=self.mcp, runtime_ref=self)
        return self._hyper_synapse

    @property
    def prometheus_zero(self) -> Any:
        """Lazy-loaded Wave 1+2+3 PrometheusZeroEngine (+0 B boot RSS until accessed)."""
        if self._prometheus_zero is None:
            with self._mn_lock:
                if self._prometheus_zero is None:
                    from .prometheus_zero import PrometheusZeroEngine

                    c_dir = (self._ops_dir / "cerebellum") if (self._ephemeral and self._ops_dir is not None) else None
                    self._prometheus_zero = PrometheusZeroEngine(
                        mcp_server=self.mcp,
                        runtime_ref=self,
                        cerebellum_dir=c_dir,
                    )
        return self._prometheus_zero

    @property
    def singularity_zero(self) -> Any:
        """Lazy-loaded PROJECT SINGULARITY-ZERO Engine (S2 Crystal/EAGLE + S3 Tier-1 GPU, +0 B boot RSS)."""
        if self._singularity_zero is None:
            with self._mn_lock:
                if self._singularity_zero is None:
                    from .singularity_zero import SingularityZeroEngine

                    self._singularity_zero = SingularityZeroEngine(
                        mcp_server=self.mcp,
                        runtime_ref=self,
                    )
        return self._singularity_zero

    @property
    def darwin(self) -> Any:
        """Lazy-loaded Wave 3.1 CHIMERA-DARWIN PURE UCB1 Evolver (+0 B boot RSS until accessed)."""
        if self._darwin is None:
            with self._mn_lock:
                if self._darwin is None:
                    from .darwin_evolver import ChimeraDarwinEvolver

                    d_path = (self._ops_dir / "darwin_genome.json") if (self._ephemeral and self._ops_dir is not None) else None
                    self._darwin = ChimeraDarwinEvolver(
                        state_path=d_path,
                        mnemosyne=self.mnemosyne,
                    )
        return self._darwin

    @property
    def release_conductor(self) -> Any:
        if self._release_conductor is None:
            from .release_conductor import ReleaseConductor

            self._release_conductor = ReleaseConductor()
        return self._release_conductor

    @property
    def cortex(self) -> Any:
        with self._init_lock:
            if self._cortex is None:
                self._cortex = resolve_akashic_cortex(db_path=self._db_path)
            return self._cortex

    def exocortex_status(self) -> dict[str, Any]:
        """Unified Exocortex telemetry combining hooks, akashic, mnemosyne, guard & speculative_cache."""
        hooks_st = self.hooks.status()
        ak_st = self.cortex.status()
        spec_st = self.speculative_cache.status()
        mn = self.mnemosyne
        gd = self.guard
        mn_st = mn.status() if mn is not None else {"ok": False, "available": False}
        gd_st = gd.status() if gd is not None else {"ok": False, "available": False}
        hstats = hooks_st.get("stats") or {}
        capsule_count = int(ak_st.get("capsule_count") if "capsule_count" in ak_st else (ak_st.get("capsules") or 0))
        return {
            "ok": True,
            "capsule_count": capsule_count,
            "raw_whispers": int(hstats.get("raw_whispers", 0)),
            "raw_tool_captures": int(hstats.get("raw_tool_captures", 0)),
            "speculative_prefetches": int(hstats.get("speculative_prefetches", 0)),
            "speculative_hits": int(hstats.get("speculative_hits", 0)),
            "genesis_injects": int(hstats.get("genesis_injects", 0)),
            "zero_drift_skips": int(hstats.get("zero_drift_skips", 0)),
            "shell_short_circuits": int(hstats.get("shell_short_circuits", 0)),
            "inline_syntax_catches": int(hstats.get("inline_syntax_catches", 0)),
            "hooks": hooks_st,
            "akashic": ak_st,
            "precog": self.precog.status(),
            "mnemosyne": mn_st,
            "guard": gd_st,
            "hyper_synapse": self._hyper_synapse.status() if self._hyper_synapse is not None else {"ok": True, "available": True, "loaded": False},
            "prometheus_zero": self._prometheus_zero.status() if self._prometheus_zero is not None else {"ok": True, "available": True, "loaded": False},
            "singularity_zero": self._singularity_zero.status() if self._singularity_zero is not None else {"ok": True, "available": True, "loaded": False},
            "darwin": self._darwin.status() if self._darwin is not None else {"ok": True, "available": True, "loaded": False},
            "speculative_cache": spec_st,
            "quota_radar": self.quota_shield.status(),
        }

    def status(self) -> dict[str, Any]:
        hooks_st = self.hooks.status()
        rd_st = self.read_dedup.status()
        return {
            "ok": True,
            "mcp": self.mcp.status(),
            "hooks": hooks_st,
            "wave7a_guards": {
                "read_dedup_blocks": int(rd_st.get("read_dedup_blocks", 0)),
                "read_dedup_xray_stubs": int(rd_st.get("read_dedup_xray_stubs", 0)),
                "read_dedup_est_billed_saved": int(rd_st.get("read_dedup_est_billed_saved", 0)),
                "json_digest_blocks": int(hooks_st.get("json_digest_blocks", 0)),
                "json_digest_est_billed_saved": int(hooks_st.get("json_digest_est_billed_saved", 0)),
                "counters_are_estimates": True,
            },
            "read_dedup_blocks": int(rd_st.get("read_dedup_blocks", 0)),
            "read_dedup_xray_stubs": int(rd_st.get("read_dedup_xray_stubs", 0)),
            "read_dedup_est_billed_saved": int(rd_st.get("read_dedup_est_billed_saved", 0)),
            "json_digest_blocks": int(hooks_st.get("json_digest_blocks", 0)),
            "json_digest_est_billed_saved": int(hooks_st.get("json_digest_est_billed_saved", 0)),
            "iron_cage": self.iron_cage.status(),
            "precog": self.precog.status(),
            "tournament": self.tournament.status(),
            "hive": self.hive.status(),
            "akashic": self.cortex.status(),
            "speculative_cache": self.speculative_cache.status(),
            "quota_radar": self.quota_shield.status(),
            "mnemosyne_loaded": self._mnemosyne is not None,
            "guard_loaded": self._guard is not None,
            "hyper_synapse_loaded": self._hyper_synapse is not None,
        }

    def close(self) -> None:
        self.iron_cage.close()
        try:
            import sys as _sys

            rz_mod = _sys.modules.get("chimera_tp.omega_spine.roslyn_zygote")
            if rz_mod is not None and getattr(rz_mod, "_ROSLYN_SINGLETON", None) is not None:
                rz_mod._ROSLYN_SINGLETON.shutdown()
        except Exception:
            pass
        if self._mnemosyne is not None and hasattr(self._mnemosyne, "close"):
            try:
                self._mnemosyne.close()
            except Exception:
                pass
        mn = getattr(self._probe_services, "_mnemosyne_ref", None)
        if mn is not None and hasattr(mn, "close"):
            try:
                mn.close()
            except Exception:
                pass
        prom = getattr(self._hooks, "_prometheus_ref", None)
        if prom is not None and hasattr(prom, "close"):
            try:
                prom.close()
            except Exception:
                pass
        stigm = getattr(self._probe_services, "_stigmergy_ref", None)
        if stigm is not None and hasattr(stigm, "close"):
            try:
                stigm.close()
            except Exception:
                pass
        endo = getattr(self._quota_shield, "_endocrine_ref", None)
        if endo is not None and hasattr(endo, "close"):
            try:
                endo.close()
            except Exception:
                pass
        close_fn = getattr(self._cortex, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
        if self._scratch is not None:
            self._scratch.cleanup()
            self._scratch = None
