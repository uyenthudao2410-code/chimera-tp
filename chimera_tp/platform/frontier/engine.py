"""CHIMERA-FRONTIER unified lazy facade for Parts XXXII through XXXVII.

The original numerical primitives of Parts XXXII (CHIMERA-OZAKI) and XXXIII (CHIMERA-FRONTIER) combine
into a single lazy-loaded organ extension mapped cleanly onto CHIMERA-ONE Organs 1-4:
  1. ozaki_rns        — OzakiCombinatorialSolver, OzakiRnsGemmEngine, RnsBlindSwarm, ExactPredicates, CrossoverGate (Organ 1/2)
  2. rns_vsa_wire     — RnsVsaMemory (12B carry-free 64-bit VSA), CombinatorialWireOptimizer, AsymmetricRnsWireCodec (Organ 1/4)
  3. coprime_kv_swarm — CoprimeCognitionPlanner, CanonicalKvPrefixCompiler, PrefixGravityScheduler (Organ 3)
  4. egraph_optimizer — Equality Saturation E-Graph Tool/Refactor/Karatsuba Superoptimizer (Organ 3/4)
  5. tropical_calculus— Min-Plus Semiring Network Calculus Zero-Violation 120Hz Admission Controller (Organ 2)
  6. causal_koopman   — Pearl Backdoor Do-Calculus Engine & Koopman EDMD Thermal/Resonance Predictor (Organ 2/4)
  7. sketch_iblt_proof— 1-RTT IBLT Sync, <512KB DDSketch+CountMin, Constant-Size IVC Folding Receipt & Noosphere Gate (Organ 1/2/4)
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import tracemalloc
from pathlib import Path
from typing import Any


PART_34_ACTIONS = (
    "xxxiv_sheaf", "xxxiv_diffuse", "xxxiv_transport", "xxxiv_proximal", "xxxiv_drift",
    "xxxiv_invariant_fit", "xxxiv_invariant_exports", "xxxiv_invariant_check",
    "xxxiv_padic", "xxxiv_basins", "xxxiv_propagate", "xxxiv_reuse", "xxxiv_reconcile",
    "xxxiv_energy", "xxxiv_propose", "xxxiv_verify", "xxxiv_functor_naturality",
    "xxxiv_functor_adjunction", "xxxiv_functor_adapter", "xxxiv_functor_audit", "xxxiv_ab",
)


PART_39_ACTIONS = ("ouroboros_status", "ouroboros_policy")


def _lab_extensions():
    return {
        "XXXVIII": {"subsystems": 7, "promotion": "shadow_ready", "actions": list(PART_38_ACTIONS)},
        "XXXIX": {"subsystems": 7, "promotion": "lab", "actions": list(PART_39_ACTIONS)},
    }


PART_38_ACTIONS = (
    "tala_spine", "tala_object", "tala_facts", "tala_exchange", "tala_search", "tala_scores",
    "tala_cache_budget", "tala_infer", "tala_ab",
)


PART_37_ACTIONS = (
    "axiom_silicon", "axiom_cbf", "axiom_conformal", "axiom_oram", "axiom_session",
    "axiom_vdf", "axiom_lrc", "axiom_concolic", "axiom_ab",
)


FRONTIER_PROMOTION_TIERS: dict[str, tuple[str, ...]] = {
    "tier_a_active_candidates": (
        "gpu_reservation",
        "nvcuda_ptx_yield",
        "guarded_cas",
        "silicon_forge_native_dll",
        "cbf_governor",
        "conformal_shield",
        "oram_store_wal",
    ),
    "tier_b_opt_in_only": (
        "sheaf_cohomology",
        "wasserstein_fluid",
        "noether_invariant",
        "padic_cortex",
        "propagator_mind",
        "maxwell_demon",
        "godel_engine",
        "functor_os",
        "session_pi",
        "vdf_chronos",
        "lrc_diamond",
        "concolic_prover",
        "ptx_reactor",
    ),
}

FRONTIER_PARTS_32_36_ENGINES: tuple[str, ...] = (
    "ozaki_rns",
    "rns_vsa_memory",
    "combinatorial_wire",
    "coprime_cognition",
    "canonical_kv_compiler",
    "egraph_optimizer",
    "tropical_calculus",
    "pearl_causal",
    "koopman_thermal",
    "sketch_iblt_proof",
    "dixon_exact_solver",
    "gfni_crypto_alu",
    "video_asic_delta",
    "rt_core_bvh",
    "prefill_hijack",
    "ntt_wildcard_qmc",
    "live_dp4a_ptx",
    "vcg_truthful_auction",
    "polar_code_wire",
    "succinct_wavelet_tree",
    "fugue_tree_crdt",
    "fiedler_spectral_partition",
)

FRONTIER_ALL_TIERS: dict[str, tuple[str, ...]] = {
    "tier_a_active_candidates": FRONTIER_PROMOTION_TIERS["tier_a_active_candidates"],
    "tier_b_opt_in_only": FRONTIER_PROMOTION_TIERS["tier_b_opt_in_only"],
    "parts_32_36_engines": FRONTIER_PARTS_32_36_ENGINES,
}

FRONTIER_TIER_ALIASES: dict[str, str] = {
    "tier_a": "tier_a",
    "tier_a_active_candidates": "tier_a",
    "tier_b": "tier_b",
    "tier_b_opt_in_only": "tier_b",
    "parts_32_36": "parts_32_36",
    "parts_32_36_engines": "parts_32_36",
}

FRONTIER_TIER_TO_CATALOG_KEY: dict[str, str] = {
    "tier_a": "tier_a_active_candidates",
    "tier_b": "tier_b_opt_in_only",
    "parts_32_36": "parts_32_36_engines",
}

CANONICAL_TIER_ORDER: tuple[str, ...] = ("tier_a", "tier_b", "parts_32_36")
VALID_ACTIVATION_MODES: tuple[str, ...] = ("shadow", "tier_a", "full_active")
LAW6_AUTO_ROLLBACK_RSS_MIB: float = 78.0

IMMUTABLE_SAFETY_FUSES: dict[str, bool] = {
    "gpu_reservation_autocad_yield": True,
    "nvcuda_ptx_autocad_yield": True,
    "peer_guard_hard_fuse": True,
    "wx_disabled_native_dll": True,
    "godel_proof_review_gate": True,
    "law6_rss_auto_rollback": True,
    "law7_lazy_zero_boot_rss": True,
}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    raw = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(raw)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _normalize_tier_names(tiers: list[str] | tuple[str, ...] | None) -> tuple[list[str], str | None]:
    if tiers is None:
        return [], None
    if isinstance(tiers, (str, bytes)) or not isinstance(tiers, (list, tuple, set)):
        return [], "invalid_tiers_type"
    seen: set[str] = set()
    for raw in tiers:
        key = FRONTIER_TIER_ALIASES.get(str(raw or "").strip().lower())
        if key is None:
            return [], f"unknown_frontier_tier:{raw}"
        seen.add(key)
    ordered = [t for t in CANONICAL_TIER_ORDER if t in seen]
    return ordered, None


class ChimeraFrontierEngine:
    """Lazy coordinator shared by the HTTP, MCP probe and in-process client entry points."""

    def __init__(
        self,
        *,
        repo_root: str | Path | None = None,
        state_path: str | Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._repo_root = str(Path(repo_root).expanduser().resolve()) if repo_root else str(Path.cwd())
        self._state_path: Path | None = Path(state_path).expanduser() if state_path else None
        self._created_at = time.time()
        self._activation_mode: str = "shadow"
        self._operator_authorized: bool = False
        self._active_tiers: list[str] = []
        self._activation_reason: str = "default_shadow"
        self._activation_updated_at: float | None = None
        self._rollback_history: list[dict[str, Any]] = []
        self._ozaki_solver: Any = None
        self._ozaki_gemm: Any = None
        self._blind_swarm: Any = None
        self._predicates: Any = None
        self._crossover: Any = None
        self._rns_vsa: Any = None
        self._wire_opt: Any = None
        self._asym_wire: Any = None
        self._coprime: Any = None
        self._kv_compiler: Any = None
        self._egraph: Any = None
        self._tropical: Any = None
        self._pearl: Any = None
        self._koopman: Any = None
        self._noosphere: Any = None
        self._dixon: Any = None
        self._video_delta: Any = None
        self._rt_bvh: Any = None
        self._load_initial_activation_state()

    def _load_initial_activation_state(self) -> None:
        """Load persisted operator activation policy or env override without importing submodules."""
        if self._state_path is not None and self._state_path.is_file():
            try:
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    mode = str(raw.get("activation_mode") or raw.get("mode") or "shadow").strip().lower()
                    auth = raw.get("operator_authorized") is True
                    raw_tiers = raw.get("active_tiers")
                    tiers, err = _normalize_tier_names(raw_tiers if isinstance(raw_tiers, list) else [])
                    if err is None and mode in VALID_ACTIVATION_MODES:
                        if mode == "full_active":
                            if auth:
                                self._activation_mode = "full_active"
                                self._operator_authorized = True
                                self._active_tiers = tiers or list(CANONICAL_TIER_ORDER)
                                self._activation_reason = str(raw.get("reason") or "persisted_operator_policy")
                                self._activation_updated_at = raw.get("updated_at")
                        elif mode == "tier_a":
                            if "tier_b" not in tiers:
                                self._activation_mode = "tier_a"
                                self._operator_authorized = auth
                                self._active_tiers = tiers or ["tier_a"]
                                self._activation_reason = str(raw.get("reason") or "persisted_operator_policy")
                                self._activation_updated_at = raw.get("updated_at")
                        else:
                            self._activation_mode = "shadow"
                            self._operator_authorized = False
                            self._active_tiers = []
                            self._activation_reason = str(raw.get("reason") or "default_shadow")
                            self._activation_updated_at = raw.get("updated_at")
                        hist = raw.get("rollback_history")
                        if isinstance(hist, list):
                            self._rollback_history = [h for h in hist[-16:] if isinstance(h, dict)]
                    return
            except Exception:
                return

        env_mode = os.environ.get("CHIMERA_FRONTIER_ACTIVATION_MODE", "").strip().lower()
        if not env_mode or env_mode == "shadow":
            return
        if env_mode == "tier_a":
            self._activation_mode = "tier_a"
            self._operator_authorized = True
            self._active_tiers = ["tier_a"]
            self._activation_reason = "env_CHIMERA_FRONTIER_ACTIVATION_MODE"
            self._activation_updated_at = time.time()
        elif env_mode == "full_active":
            auth_env = os.environ.get("CHIMERA_FRONTIER_OPERATOR_AUTHORIZED", "1").strip().lower()
            if auth_env not in ("0", "false", "no"):
                self._activation_mode = "full_active"
                self._operator_authorized = True
                self._active_tiers = list(CANONICAL_TIER_ORDER)
                self._activation_reason = "env_CHIMERA_FRONTIER_ACTIVATION_MODE"
                self._activation_updated_at = time.time()

    def _active_subsystem_names(self) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        for tier in self._active_tiers:
            cat_key = FRONTIER_TIER_TO_CATALOG_KEY.get(tier)
            if not cat_key:
                continue
            for item in FRONTIER_ALL_TIERS.get(cat_key, ()):
                if item not in seen:
                    seen.add(item)
                    names.append(item)
        return names

    def _is_all_tiers_open(self) -> bool:
        return (
            self._activation_mode == "full_active"
            and self._operator_authorized is True
            and set(self._active_tiers) == set(CANONICAL_TIER_ORDER)
        )

    def _persist_activation_state(self) -> bool:
        if self._state_path is None:
            return False
        payload = {
            "schema": "chimera.frontier.activation.v1",
            "activation_mode": self._activation_mode,
            "operator_authorized": self._operator_authorized,
            "active_tiers": list(self._active_tiers),
            "all_tiers_open": self._is_all_tiers_open(),
            "active_subsystems": len(self._active_subsystem_names()),
            "reason": self._activation_reason,
            "updated_at": self._activation_updated_at,
            "safety_fuses": dict(IMMUTABLE_SAFETY_FUSES),
            "law6_auto_rollback_rss_mib": LAW6_AUTO_ROLLBACK_RSS_MIB,
            "rollback_history": list(self._rollback_history[-16:]),
        }
        _atomic_write_json(self._state_path, payload)
        return True

    def activation_status(self) -> dict[str, Any]:
        with self._lock:
            active_names = self._active_subsystem_names()
            all_open = self._is_all_tiers_open()
            tier_b_active = "tier_b" in self._active_tiers and self._operator_authorized is True
            return {
                "ok": True,
                "activation_mode": self._activation_mode,
                "operator_authorized": self._operator_authorized,
                "auto_activated": False,
                "tier_b_auto_activate_forbidden": True,
                "tier_b_operator_activated": tier_b_active,
                "active_tiers": list(self._active_tiers),
                "all_tiers_open": all_open,
                "active_subsystems": len(active_names),
                "active_subsystem_names": active_names,
                "subsystems_total": 42,
                "all_tiers": {k: list(v) for k, v in FRONTIER_ALL_TIERS.items()},
                "tier_counts": {
                    "tier_a": len(FRONTIER_ALL_TIERS["tier_a_active_candidates"]),
                    "tier_b": len(FRONTIER_ALL_TIERS["tier_b_opt_in_only"]),
                    "parts_32_36": len(FRONTIER_ALL_TIERS["parts_32_36_engines"]),
                    "total": sum(len(v) for v in FRONTIER_ALL_TIERS.values()),
                },
                "safety_fuses": dict(IMMUTABLE_SAFETY_FUSES),
                "law6_auto_rollback_rss_mib": LAW6_AUTO_ROLLBACK_RSS_MIB,
                "reason": self._activation_reason,
                "updated_at": self._activation_updated_at,
                "state_path": str(self._state_path) if self._state_path is not None else None,
                "persisted": bool(self._state_path is not None and self._state_path.is_file()),
                "rollback_count": len(self._rollback_history),
                "last_rollback": dict(self._rollback_history[-1]) if self._rollback_history else None,
            }

    def set_activation(
        self,
        *,
        mode: str,
        operator_authorized: bool = False,
        tiers: list[str] | tuple[str, ...] | None = None,
        reason: str = "operator_request",
    ) -> dict[str, Any]:
        mode_norm = str(mode or "").strip().lower()
        if mode_norm not in VALID_ACTIVATION_MODES:
            return {
                "ok": False,
                "error": f"invalid_activation_mode:{mode_norm}",
                "valid_modes": list(VALID_ACTIVATION_MODES),
            }
        norm_tiers, tier_err = _normalize_tier_names(tiers)
        if tier_err is not None:
            return {"ok": False, "error": tier_err}

        auth = operator_authorized is True
        with self._lock:
            if mode_norm == "full_active":
                if not auth:
                    return {
                        "ok": False,
                        "error": "operator_authorization_required",
                        "detail": "full_active activation requires explicit operator_authorized=True",
                        "activation_mode": self._activation_mode,
                        "all_tiers_open": self._is_all_tiers_open(),
                        "tier_b_auto_activate_forbidden": True,
                    }
                resolved_tiers = norm_tiers if norm_tiers else list(CANONICAL_TIER_ORDER)
                self._activation_mode = "full_active"
                self._operator_authorized = True
                self._active_tiers = resolved_tiers
                self._activation_reason = str(reason or "operator_request")
                self._activation_updated_at = time.time()
            elif mode_norm == "tier_a":
                if "tier_b" in norm_tiers:
                    return {
                        "ok": False,
                        "error": "operator_authorization_required",
                        "detail": "Tier B cannot be activated under mode='tier_a'; use mode='full_active' with operator_authorized=True",
                        "activation_mode": self._activation_mode,
                        "all_tiers_open": self._is_all_tiers_open(),
                        "tier_b_auto_activate_forbidden": True,
                    }
                resolved_tiers = norm_tiers if norm_tiers else ["tier_a"]
                self._activation_mode = "tier_a"
                self._operator_authorized = auth
                self._active_tiers = resolved_tiers
                self._activation_reason = str(reason or "operator_request")
                self._activation_updated_at = time.time()
            else:
                self._activation_mode = "shadow"
                self._operator_authorized = False
                self._active_tiers = []
                self._activation_reason = str(reason or "operator_request")
                self._activation_updated_at = time.time()

            self._persist_activation_state()
            return self.activation_status()

    def check_law6_rss_guard(
        self,
        rss_mib: float | None = None,
        ceiling_mib: float = LAW6_AUTO_ROLLBACK_RSS_MIB,
    ) -> dict[str, Any]:
        if rss_mib is None:
            from ..zygote_worker import current_rss_mib

            rss_val = float(current_rss_mib() or 0.0)
        else:
            rss_val = float(rss_mib)
        ceiling = float(ceiling_mib)
        with self._lock:
            previous_mode = self._activation_mode
            if previous_mode != "shadow" and rss_val >= ceiling:
                now = time.time()
                event = {
                    "ts": now,
                    "previous_mode": previous_mode,
                    "previous_tiers": list(self._active_tiers),
                    "rss_mib": round(rss_val, 3),
                    "ceiling_mib": ceiling,
                    "reason": "law6_rss_auto_rollback",
                }
                self._rollback_history.append(event)
                if len(self._rollback_history) > 16:
                    self._rollback_history = self._rollback_history[-16:]
                self._activation_mode = "shadow"
                self._operator_authorized = False
                self._active_tiers = []
                self._activation_reason = "law6_rss_auto_rollback"
                self._activation_updated_at = now
                self._persist_activation_state()
                snap = self.activation_status()
                return {
                    **snap,
                    "rolled_back": True,
                    "previous_mode": previous_mode,
                    "rss_mib": round(rss_val, 3),
                    "ceiling_mib": ceiling,
                }
            snap = self.activation_status()
            return {
                **snap,
                "rolled_back": False,
                "previous_mode": previous_mode,
                "rss_mib": round(rss_val, 3),
                "ceiling_mib": ceiling,
            }

    @property
    def ozaki_solver(self) -> Any:
        if self._ozaki_solver is None:
            with self._lock:
                if self._ozaki_solver is None:
                    from .ozaki_rns import OzakiCombinatorialSolver
                    self._ozaki_solver = OzakiCombinatorialSolver()
        return self._ozaki_solver

    @property
    def ozaki_gemm(self) -> Any:
        if self._ozaki_gemm is None:
            with self._lock:
                if self._ozaki_gemm is None:
                    from .ozaki_rns import OzakiRnsGemmEngine
                    self._ozaki_gemm = OzakiRnsGemmEngine()
        return self._ozaki_gemm

    @property
    def blind_swarm(self) -> Any:
        if self._blind_swarm is None:
            with self._lock:
                if self._blind_swarm is None:
                    from .ozaki_rns import RnsBlindSwarm
                    self._blind_swarm = RnsBlindSwarm()
        return self._blind_swarm

    @property
    def predicates(self) -> Any:
        if self._predicates is None:
            with self._lock:
                if self._predicates is None:
                    from .ozaki_rns import ExactGeometricPredicateEngine
                    self._predicates = ExactGeometricPredicateEngine()
        return self._predicates

    @property
    def crossover(self) -> Any:
        if self._crossover is None:
            with self._lock:
                if self._crossover is None:
                    from .ozaki_rns import OzakiCrossoverGate
                    self._crossover = OzakiCrossoverGate()
        return self._crossover

    @property
    def rns_vsa(self) -> Any:
        if self._rns_vsa is None:
            with self._lock:
                if self._rns_vsa is None:
                    from .rns_vsa_wire import RnsVsaMemory
                    self._rns_vsa = RnsVsaMemory()
        return self._rns_vsa

    @property
    def wire_opt(self) -> Any:
        if self._wire_opt is None:
            with self._lock:
                if self._wire_opt is None:
                    from .rns_vsa_wire import CombinatorialWireOptimizer
                    self._wire_opt = CombinatorialWireOptimizer()
        return self._wire_opt

    @property
    def asym_wire(self) -> Any:
        if self._asym_wire is None:
            with self._lock:
                if self._asym_wire is None:
                    from .rns_vsa_wire import AsymmetricRnsWireCodec
                    self._asym_wire = AsymmetricRnsWireCodec()
        return self._asym_wire

    @property
    def coprime(self) -> Any:
        if self._coprime is None:
            with self._lock:
                if self._coprime is None:
                    from .coprime_kv_swarm import CoprimeCognitionPlanner
                    self._coprime = CoprimeCognitionPlanner()
        return self._coprime

    @property
    def kv_compiler(self) -> Any:
        if self._kv_compiler is None:
            with self._lock:
                if self._kv_compiler is None:
                    from .coprime_kv_swarm import CanonicalKvPrefixCompiler
                    self._kv_compiler = CanonicalKvPrefixCompiler()
        return self._kv_compiler

    @property
    def egraph(self) -> Any:
        if self._egraph is None:
            with self._lock:
                if self._egraph is None:
                    from .egraph_optimizer import ChimeraEGraphOptimizer
                    self._egraph = ChimeraEGraphOptimizer()
        return self._egraph

    @property
    def tropical(self) -> Any:
        if self._tropical is None:
            with self._lock:
                if self._tropical is None:
                    from .tropical_calculus import ZeroViolationAdmissionController
                    self._tropical = ZeroViolationAdmissionController()
        return self._tropical

    @property
    def pearl(self) -> Any:
        if self._pearl is None:
            with self._lock:
                if self._pearl is None:
                    from .causal_koopman import PearlCausalEngine
                    self._pearl = PearlCausalEngine()
        return self._pearl

    @property
    def koopman(self) -> Any:
        if self._koopman is None:
            with self._lock:
                if self._koopman is None:
                    from .causal_koopman import KoopmanThermalPredictor
                    self._koopman = KoopmanThermalPredictor()
        return self._koopman

    @property
    def noosphere(self) -> Any:
        if self._noosphere is None:
            with self._lock:
                if self._noosphere is None:
                    from .sketch_iblt_proof import NoosphereBarterExchange
                    self._noosphere = NoosphereBarterExchange()
        return self._noosphere

    @property
    def dixon(self) -> Any:
        if self._dixon is None:
            with self._lock:
                if self._dixon is None:
                    from .hijack_engines import DixonExactLinearSolver
                    self._dixon = DixonExactLinearSolver()
        return self._dixon

    @property
    def video_delta(self) -> Any:
        if self._video_delta is None:
            with self._lock:
                if self._video_delta is None:
                    from .hijack_engines import VideoAsicDeltaEngine
                    self._video_delta = VideoAsicDeltaEngine()
        return self._video_delta

    @property
    def rt_bvh(self) -> Any:
        if self._rt_bvh is None:
            with self._lock:
                if self._rt_bvh is None:
                    from .hijack_engines import RtCoreBvhIndex
                    self._rt_bvh = RtCoreBvhIndex()
        return self._rt_bvh

    def status(self) -> dict[str, Any]:
        loaded = [
            name
            for name, obj in (
                ("ozaki_solver", self._ozaki_solver),
                ("ozaki_gemm", self._ozaki_gemm),
                ("blind_swarm", self._blind_swarm),
                ("predicates", self._predicates),
                ("crossover", self._crossover),
                ("rns_vsa", self._rns_vsa),
                ("wire_opt", self._wire_opt),
                ("asym_wire", self._asym_wire),
                ("coprime", self._coprime),
                ("kv_compiler", self._kv_compiler),
                ("egraph", self._egraph),
                ("tropical", self._tropical),
                ("pearl", self._pearl),
                ("koopman", self._koopman),
                ("noosphere", self._noosphere),
                ("dixon", self._dixon),
                ("video_delta", self._video_delta),
                ("rt_bvh", self._rt_bvh),
            )
            if obj is not None
        ]
        act = self.activation_status()
        return {
            "ok": True,
            "engine": "CHIMERA-FRONTIER",
            "parts": [
                "XXXII_CHIMERA_OZAKI",
                "XXXIII_CHIMERA_FRONTIER",
                "XXXIV_CHIMERA_TRANSCENDENCE",
                "XXXV_CHIMERA_HIJACK",
                "XXXVI_CHIMERA_HYPERSTRUCTURES",
                "XXXVII_CHIMERA_AXIOM_ZERO",
                "XXXVIII_CHIMERA_TALA",
                "XXXIX_CHIMERA_OUROBOROS",
            ],
            "lab_extensions": _lab_extensions(),
            "subsystems_total": 42,
            "modules_total": sum(1 for f in Path(__file__).parent.glob("*.py") if f.name != "__init__.py"),
            "loaded_components": loaded,
            "xxxiv_imported_modules": [m for m in (
                "sheaf_cohomology", "wasserstein_fluid", "noether_invariant", "padic_cortex",
                "propagator_mind", "maxwell_demon", "godel_engine", "functor_os"
            ) if f"{__package__}.{m}" in sys.modules],
            "boot_rss_delta_bytes": None,
            "auto_activated": False,
            "promotion_tiers": {k: list(v) for k, v in FRONTIER_PROMOTION_TIERS.items()},
            "all_tiers": act["all_tiers"],
            "tier_b_auto_activate_forbidden": True,
            "tier_b_operator_activated": act["tier_b_operator_activated"],
            "activation_mode": act["activation_mode"],
            "operator_authorized": act["operator_authorized"],
            "active_tiers": act["active_tiers"],
            "active_subsystems": act["active_subsystems"],
            "all_tiers_open": act["all_tiers_open"],
            "safety_fuses": act["safety_fuses"],
            "law6_auto_rollback_rss_mib": LAW6_AUTO_ROLLBACK_RSS_MIB,
            "uptime_s": round(time.time() - self._created_at, 2),
        }

    def open_abi_manifest(self, *, anchor_url: str = "http://127.0.0.1:9780") -> dict[str, Any]:
        base = str(anchor_url).rstrip("/")
        act = self.activation_status()
        return {
            "ok": True,
            "schema": "chimera.frontier.abi.v1",
            "parts": ["XXXII", "XXXIII", "XXXIV", "XXXV", "XXXVI", "XXXVII", "XXXVIII", "XXXIX"],
            "lab_extensions": _lab_extensions(),
            "subsystems_count": 42,
            "subsystems_total": 42,
            "boot_rss_bytes": None,
            "laws_enforced": [1, 2, 3, 4, 5, 6, 7],
            "auto_activated": False,
            "promotion_tiers": {k: list(v) for k, v in FRONTIER_PROMOTION_TIERS.items()},
            "all_tiers": act["all_tiers"],
            "tier_b_auto_activate_forbidden": True,
            "tier_b_operator_activated": act["tier_b_operator_activated"],
            "activation_mode": act["activation_mode"],
            "operator_authorized": act["operator_authorized"],
            "active_tiers": act["active_tiers"],
            "active_subsystems": act["active_subsystems"],
            "all_tiers_open": act["all_tiers_open"],
            "safety_fuses": act["safety_fuses"],
            "law6_auto_rollback_rss_mib": LAW6_AUTO_ROLLBACK_RSS_MIB,
            "endpoints": {
                "status": f"{base}/v1/frontier/status",
                "abi": f"{base}/v1/frontier/abi",
                "activation": f"{base}/v1/frontier/activation",
                "dispatch": f"{base}/v1/frontier/dispatch",
                "evaluate": f"{base}/v1/frontier/evaluate",
                "ozaki_solve": f"{base}/v1/frontier/ozaki-solve",
                "egraph_opt": f"{base}/v1/frontier/egraph",
                "tropical_admit": f"{base}/v1/frontier/tropical",
                "tala_status": f"{base}/v1/frontier/tala/status",
                "tala_ab": f"{base}/v1/frontier/tala/ab",
                "tala_spine": f"{base}/v1/frontier/tala/spine",
                "tala_facts": f"{base}/v1/frontier/tala/facts",
                "tala_scores": f"{base}/v1/frontier/tala/scores",
                "tala_search": f"{base}/v1/frontier/tala/search",
                "tala_exchange": f"{base}/v1/frontier/tala/exchange",
                "tala_infer": f"{base}/v1/frontier/tala/infer",
            },
            "actions": [
                "status",
                "abi",
                "activation_status",
                "set_activation",
                "law6_rss_guard",
                "ozaki_solve",
                "ozaki_matmul",
                "blind_swarm",
                "crossover_decide",
                "exact_predicates_ab",
                "rns_vsa_ab",
                "wire_optimize_ab",
                "coprime_ab",
                "kv_compiler_ab",
                "egraph_ab",
                "tropical_ab",
                "pearl_causal_ab",
                "koopman_ab",
                "sketch_iblt_proof_ab",
                "noosphere_gate",
                "dixon_solve",
                "hijack_ab",
                "hyperstructures_ab",
                "dp4a_live_ab",
                *PART_34_ACTIONS,
                *PART_37_ACTIONS,
                *PART_38_ACTIONS,
                *PART_39_ACTIONS,
                "evaluate_all",
            ],
        }

    def run_full_before_after_evaluation(self) -> dict[str, Any]:
        """Evaluate Parts XXXII–XXXVI. Timing-sensitive XXXIV runs after the legacy traced suite."""
        t0 = time.perf_counter()
        started_tm = not tracemalloc.is_tracing()
        if started_tm:
            tracemalloc.start()

        from .causal_koopman import benchmark_causal_koopman_suite
        from .coprime_kv_swarm import benchmark_coprime_kv_suite
        from .egraph_optimizer import ChimeraEGraphOptimizer
        from .hijack_engines import benchmark_hijack_suite
        from .hyperstructures import benchmark_hyperstructures_suite
        from .ozaki_rns import benchmark_ozaki_suite
        from .rns_vsa_wire import benchmark_rns_vsa_wire_suite
        from .sketch_iblt_proof import benchmark_sketch_iblt_proof_suite
        from .tropical_calculus import ZeroViolationAdmissionController

        ozaki = benchmark_ozaki_suite()
        rns_wire = benchmark_rns_vsa_wire_suite()
        coprime_kv = benchmark_coprime_kv_suite()
        egraph = ChimeraEGraphOptimizer().benchmark_before_after()
        tropical = ZeroViolationAdmissionController().benchmark_before_after()
        causal_koopman = benchmark_causal_koopman_suite()
        sketch_proof = benchmark_sketch_iblt_proof_suite()
        hijack = benchmark_hijack_suite()
        hyperstructures = benchmark_hyperstructures_suite()

        cur_mem, peak_mem = tracemalloc.get_traced_memory()
        if started_tm:
            tracemalloc.stop()

        from .transcendence_bench import benchmark
        from ..zygote_worker import current_rss_mib
        xxxiv = benchmark(repeats=3)
        from .axiom_bench import benchmark as benchmark_axiom
        axiom = benchmark_axiom(steps=512)
        evaluator_rss = current_rss_mib()
        results = {
            "transcendence": xxxiv,
            "axiom_zero": axiom,
            "ozaki_rns": ozaki,
            "rns_vsa_wire": rns_wire,
            "coprime_kv": coprime_kv,
            "egraph": egraph,
            "tropical_calculus": tropical,
            "causal_koopman": causal_koopman,
            "sketch_iblt_proof": sketch_proof,
            "hijack": hijack,
            "hyperstructures": hyperstructures,
        }
        all_ok = all(bool(v.get("ok")) for v in results.values())
        digest = hashlib.sha256(json.dumps(results, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        return {
            "ok": all_ok,
            "engine": "CHIMERA-FRONTIER",
            "subsystems_verified": self.status()["subsystems_total"] if all_ok else None,
            "tracemalloc_scope": "legacy_groups_only",
            "tracemalloc_current_kib": round(cur_mem / 1024.0, 2),
            "tracemalloc_peak_kib": round(peak_mem / 1024.0, 2),
            "tracemalloc_peak_mib": round(peak_mem / (1024.0 * 1024.0), 3),
            "evaluator_rss_mib": evaluator_rss or None,
            "under_80mib_law7_ceiling": evaluator_rss < 80 if evaluator_rss else None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "receipt_sha256": digest,
            "auto_activated": False,
            "results": results,
        }

    def dispatch(self, action: str, **kwargs: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "ouroboros_status":
            from .ouroboros import status
            return status()
        if act == "ouroboros_policy":
            # The public dispatcher never accepts caller-specified paths or starts a model.
            from .ouroboros.policy import read_policy
            return read_policy()
        if act in PART_38_ACTIONS:
            from .tala_lab import dispatch
            return dispatch(act, kwargs, repo_root=self._repo_root)
        if act in PART_37_ACTIONS:
            from .axiom_zero import dispatch as dispatch_axiom
            return dispatch_axiom(act,kwargs)
        if act in PART_34_ACTIONS:
            from .transcendence import dispatch
            return dispatch(act, kwargs, repo_root=self._repo_root)
        if act == "status":
            return self.status()
        if act == "abi":
            return self.open_abi_manifest(anchor_url=str(kwargs.get("anchor_url") or "http://127.0.0.1:9780"))
        if act == "activation_status":
            return self.activation_status()
        if act == "set_activation":
            return self.set_activation(
                mode=str(kwargs.get("mode") or ""),
                operator_authorized=kwargs.get("operator_authorized", False) is True,
                tiers=kwargs.get("tiers"),
                reason=str(kwargs.get("reason") or "operator_request"),
            )
        if act == "law6_rss_guard":
            rss_raw = kwargs.get("rss_mib")
            ceil_raw = kwargs.get("ceiling_mib", LAW6_AUTO_ROLLBACK_RSS_MIB)
            return self.check_law6_rss_guard(
                rss_mib=None if rss_raw is None else float(rss_raw),
                ceiling_mib=float(ceil_raw),
            )
        if act == "ozaki_solve":
            return self.ozaki_solver.solve(
                fmt=str(kwargs.get("fmt") or "int8"),
                k_dim=int(kwargs.get("k_dim") or 16384),
                precision=str(kwargs.get("precision") or "fp64"),
                redundant_moduli=int(kwargs.get("redundant_moduli") or 0),
                use_karatsuba=bool(kwargs.get("use_karatsuba", True)),
            )
        if act == "ozaki_matmul":
            return self.ozaki_gemm.matmul_fp64(
                kwargs["a"],
                kwargs["b"],
                fmt=str(kwargs.get("fmt") or "int8"),
                precision=str(kwargs.get("precision") or "fp64"),
                redundant_moduli=int(kwargs.get("redundant_moduli") or 0),
            )
        if act == "blind_swarm":
            return self.blind_swarm.execute_blind_matmul(
                kwargs["a"],
                kwargs["b"],
                precision=str(kwargs.get("precision") or "fp64"),
                redundant_moduli=int(kwargs.get("redundant_moduli") or 2),
                inject_tamper_slice=kwargs.get("inject_tamper_slice"),
                drop_slow_slice=kwargs.get("drop_slow_slice"),
                requested_nodes=kwargs.get("requested_nodes"),
            )
        if act == "crossover_decide":
            return self.crossover.decide(
                m=int(kwargs.get("m") or 64),
                n=int(kwargs.get("n") or 64),
                k=int(kwargs.get("k") or 64),
                exponent_spread=int(kwargs.get("exponent_spread") or 12),
                autocad_focused=bool(kwargs.get("autocad_focused", False)),
                colab_cu_available=float(kwargs.get("colab_cu_available", 100.0)),
            )
        if act == "exact_predicates_ab":
            return self.predicates.benchmark_before_after(trials=int(kwargs.get("trials") or 500))
        if act == "rns_vsa_ab":
            return self.rns_vsa.benchmark_before_after(count=int(kwargs.get("count") or 1000))
        if act == "wire_optimize_ab":
            return self.wire_opt.optimize_for_channel(trials_per_candidate=int(kwargs.get("trials") or 20))
        if act == "coprime_ab":
            return self.coprime.benchmark_before_after()
        if act == "kv_compiler_ab":
            return self.kv_compiler.benchmark_before_after()
        if act == "egraph_ab":
            return self.egraph.benchmark_before_after()
        if act == "tropical_ab":
            return self.tropical.benchmark_before_after()
        if act == "pearl_causal_ab":
            return self.pearl.benchmark_before_after(n_samples=int(kwargs.get("n_samples") or 1200))
        if act == "koopman_ab":
            return self.koopman.benchmark_before_after(
                train_steps=int(kwargs.get("train_steps") or 96),
                horizon=int(kwargs.get("horizon") or 20),
            )
        if act == "sketch_iblt_proof_ab":
            from .sketch_iblt_proof import benchmark_sketch_iblt_proof_suite
            return benchmark_sketch_iblt_proof_suite()
        if act == "noosphere_gate":
            return self.noosphere.evaluate_exchange(
                sovereignty_mode=str(kwargs.get("sovereignty_mode") or "island"),
                action=str(kwargs.get("exchange_action") or "plasmid_pull"),
                egraph_verified=bool(kwargs.get("egraph_verified", True)),
                folding_receipt_valid=bool(kwargs.get("folding_receipt_valid", True)),
                contains_pii=bool(kwargs.get("contains_pii", False)),
            )
        if act == "dixon_solve":
            res_dx = self.dixon.solve_exact(kwargs["a"], kwargs["b"])
            if "solution_values" in res_dx:
                res_dx = {k: v for k, v in res_dx.items() if k != "solution_values"}
            return res_dx
        if act == "hijack_ab":
            from .hijack_engines import benchmark_hijack_suite
            return benchmark_hijack_suite()
        if act == "hyperstructures_ab":
            from .hyperstructures import benchmark_hyperstructures_suite
            return benchmark_hyperstructures_suite()
        if act == "dp4a_live_ab":
            from .hyperstructures import LiveDp4aPtxEngine
            return LiveDp4aPtxEngine().benchmark_before_after(
                rows=int(kwargs.get("rows") or 512),
                cols=int(kwargs.get("cols") or 512),
                modulus=int(kwargs.get("modulus") or 251),
            )
        if act in ("evaluate_all", "evaluate", "benchmark_all"):
            return self.run_full_before_after_evaluation()
        return {"ok": False, "error": f"unknown_frontier_action:{act}"}


_DEFAULT_FRONTIER: ChimeraFrontierEngine | None = None
_DEFAULT_LOCK = threading.Lock()


def get_default_frontier(
    *,
    repo_root: str | Path | None = None,
    state_path: str | Path | None = None,
) -> ChimeraFrontierEngine:
    global _DEFAULT_FRONTIER
    resolved_state = Path(state_path).expanduser() if state_path is not None else None
    with _DEFAULT_LOCK:
        if _DEFAULT_FRONTIER is None:
            _DEFAULT_FRONTIER = ChimeraFrontierEngine(repo_root=repo_root, state_path=resolved_state)
        elif resolved_state is not None and _DEFAULT_FRONTIER._state_path != resolved_state:
            _DEFAULT_FRONTIER = ChimeraFrontierEngine(repo_root=repo_root, state_path=resolved_state)
        return _DEFAULT_FRONTIER
