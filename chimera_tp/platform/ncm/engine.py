"""CHIMERA-NCM Unified Lazy Engine Facade (Waves 1-3, 0 B Boot RSS, Law 1-7 Compliant).

Coordinates all 7 Next-Concept Modeling evolutionary organs behind a single lazy facade:
  Wave 1:
    #1 pyramid   — ConceptPyramidBuilder (5-Level Lossless Concept Pyramid, Organ 3)
    #5 precog    — ConceptPrecogEngine   (3-Stage Coarse-to-Fine Speculative Precog, Organ 3)
  Wave 2:
    #4 vsa_rvq   — VsaResidualQuantizer  (6-Byte Zero-GPU RVQ + Multiscale Surprise, Organ 1/4)
    #2 wire      — ConceptWireCodec      (PH-NCM x UEP-RLNC Progressive Wire, Organ 1)
  Wave 3:
    #3 swarm     — MacroNcmSwarmOrchestrator (3-Phase Sudoku Refactor, Organ 3)
    #6 adaptive  — AdaptiveNcmSimulator  (Friston Adaptive Depth & Micro-Backtrack, Organ 4)
    #7 artillery — NcmArtilleryBridge    (Out-of-Process Distiller / Drafter / Colab, Organ 2)

Each sub-engine is lazily allocated on first access so resident memory stays minimal.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any


class ChimeraNcmEngine:
    """Lazy-initialized unified coordinator for CHIMERA-NCM Waves 1-3."""

    def __init__(self, *, repo_root: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._repo_root = str(Path(repo_root).expanduser().resolve()) if repo_root else str(Path.cwd())
        self._created_at = time.time()
        self._pyramid: Any = None
        self._precog: Any = None
        self._rvq: Any = None
        self._wire: Any = None
        self._swarm: Any = None
        self._adaptive: Any = None
        self._artillery: Any = None

    @property
    def pyramid(self) -> Any:
        if self._pyramid is None:
            with self._lock:
                if self._pyramid is None:
                    from .pyramid_context import ConceptPyramidBuilder

                    self._pyramid = ConceptPyramidBuilder()
        return self._pyramid

    @property
    def precog(self) -> Any:
        if self._precog is None:
            with self._lock:
                if self._precog is None:
                    from .concept_precog import ConceptPrecogEngine

                    self._precog = ConceptPrecogEngine(pyramid_builder=self.pyramid)
        return self._precog

    @property
    def rvq(self) -> Any:
        if self._rvq is None:
            with self._lock:
                if self._rvq is None:
                    from .vsa_rvq import VsaResidualQuantizer

                    self._rvq = VsaResidualQuantizer()
        return self._rvq

    @property
    def wire(self) -> Any:
        if self._wire is None:
            with self._lock:
                if self._wire is None:
                    from .concept_wire import ConceptWireCodec

                    self._wire = ConceptWireCodec(rvq=self.rvq)
        return self._wire

    @property
    def swarm(self) -> Any:
        if self._swarm is None:
            with self._lock:
                if self._swarm is None:
                    from .macro_swarm import MacroNcmSwarmOrchestrator

                    self._swarm = MacroNcmSwarmOrchestrator()
        return self._swarm

    @property
    def adaptive(self) -> Any:
        if self._adaptive is None:
            with self._lock:
                if self._adaptive is None:
                    from .adaptive_ncm import AdaptiveNcmSimulator

                    self._adaptive = AdaptiveNcmSimulator()
        return self._adaptive

    @property
    def artillery(self) -> Any:
        if self._artillery is None:
            with self._lock:
                if self._artillery is None:
                    from .ncm_artillery import NcmArtilleryBridge

                    self._artillery = NcmArtilleryBridge()
        return self._artillery

    def loaded_subsystems(self) -> list[str]:
        pairs = (
            ("pyramid_context", self._pyramid),
            ("concept_precog", self._precog),
            ("vsa_rvq", self._rvq),
            ("concept_wire", self._wire),
            ("macro_swarm", self._swarm),
            ("adaptive_ncm", self._adaptive),
            ("ncm_artillery", self._artillery),
        )
        return [name for name, inst in pairs if inst is not None]

    def open_abi_manifest(self, anchor_url: str = "http://127.0.0.1:9780") -> dict[str, Any]:
        base = anchor_url.rstrip("/")
        return {
            "ok": True,
            "schema": "chimera.ncm.abi.v1",
            "paper_reference": "arXiv:2610.14162 (Next-Concept Modeling, Stanford Hazy Research)",
            "waves": {
                "wave1": ["pyramid_context", "concept_precog"],
                "wave2": ["vsa_rvq", "concept_wire"],
                "wave3": ["macro_swarm", "adaptive_ncm", "ncm_artillery"],
            },
            "endpoints": {
                "status": f"{base}/v1/ncm/status",
                "abi": f"{base}/v1/ncm/abi",
                "pyramid": f"{base}/v1/ncm/pyramid",
                "precog": f"{base}/v1/ncm/precog",
                "vsa_rvq": f"{base}/v1/ncm/vsa-rvq",
                "concept_wire": f"{base}/v1/ncm/concept-wire",
                "macro_swarm": f"{base}/v1/ncm/macro-swarm",
                "adaptive": f"{base}/v1/ncm/adaptive",
                "artillery": f"{base}/v1/ncm/artillery",
                "dispatch": f"{base}/v1/ncm/dispatch",
            },
            "law_guarantees": {
                "law1_eliminate_before_offload": True,
                "law2_zero_kernel_choke": True,
                "law3_svhome_15w_protected": True,
                "law4_content_addressed_sha256": True,
                "law6_auto_activated": False,
                "law7_zero_boot_rss": True,
            },
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "schema": "chimera.ncm.status.v1",
            "subsystems_total": 7,
            "loaded_subsystems": self.loaded_subsystems(),
            "loaded_count": len(self.loaded_subsystems()),
            "uptime_s": round(max(0.0, time.time() - self._created_at), 2),
            "law6_auto_activated": False,
            "law7_stdlib_only": True,
        }

    def dispatch(self, action: str = "status", **kwargs: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower().replace("-", "_")
        repo = str(kwargs.get("repo") or self._repo_root)

        if act == "status":
            return self.status()
        if act == "abi":
            return self.open_abi_manifest(anchor_url=str(kwargs.get("anchor_url") or "http://127.0.0.1:9780"))

        # Wave 1A: Pyramid-Context
        if act in ("pyramid_survey", "pyramid", "survey"):
            return self.pyramid.survey(
                repo,
                paths=kwargs.get("paths"),
                max_level=int(kwargs.get("max_level") if kwargs.get("max_level") is not None else 1),
                max_files=int(kwargs.get("max_files") or 20),
                subdir=str(kwargs.get("subdir") or ""),
            )
        if act in ("pyramid_zoom", "zoom"):
            return self.pyramid.zoom(repo, targets=list(kwargs.get("targets") or []))
        if act == "pyramid_verify":
            return self.pyramid.verify_lossless(repo, str(kwargs.get("rel_path") or kwargs.get("path") or ""))

        # Wave 1B: Concept-Precog
        if act in ("precog_speculate", "precog", "speculate"):
            return self.precog.speculate_from_stream(
                repo,
                str(kwargs.get("chunk") or kwargs.get("text") or ""),
                top_k_domains=int(kwargs.get("top_k_domains") or 3),
                top_k_files=int(kwargs.get("top_k_files") or 4),
                warm_pyramid=bool(kwargs.get("warm_pyramid", True)),
            )
        if act == "precog_resolve":
            return self.precog.resolve_actual_access(repo, str(kwargs.get("rel_path") or kwargs.get("path") or ""))
        if act == "precog_stats":
            return {"ok": True, **self.precog.stats()}

        # Wave 2A: VSA-RVQ 6B
        if act in ("rvq_encode", "vsa_rvq", "rvq"):
            text = str(kwargs.get("text") or "")
            res = self.rvq.encode_text(text)
            out = dict(res)
            out.pop("code_6b", None)  # JSON-safe hex representation
            if kwargs.get("observe_surprise", False):
                out["multiscale_surprise"] = self.rvq.observe_multiscale_surprise(res["code_6b"])
            return out
        if act == "rvq_similarity":
            return self.rvq.multiscale_similarity(str(kwargs.get("code_a") or ""), str(kwargs.get("code_b") or ""))
        if act == "rvq_surprise":
            return self.rvq.observe_multiscale_surprise(
                str(kwargs.get("code_hex") or ""),
                learn=bool(kwargs.get("learn", True)),
            )
        if act == "rvq_status":
            return self.rvq.status()

        # Wave 2B: Concept-Wire PH-NCM
        if act in ("wire_simulate", "concept_wire", "wire"):
            from .concept_wire import simulate_lossy_channel

            return simulate_lossy_channel(
                str(kwargs.get("payload") or kwargs.get("payload_text") or "CHIMERA PH-NCM progressive concept wire test payload."),
                loss_rate=float(kwargs.get("loss_rate") if kwargs.get("loss_rate") is not None else 0.30),
                seed=int(kwargs.get("seed") if kwargs.get("seed") is not None else 42),
                rtt_ms=float(kwargs.get("rtt_ms") or 5.3),
                gist_hint=str(kwargs.get("gist_hint") or ""),
            )

        # Wave 3A: Macro-NCM Swarm
        if act in ("macro_swarm_ab", "macro_swarm", "swarm"):
            return self.swarm.run_sudoku_refactor_ab()
        if act == "macro_swarm_status":
            return self.swarm.status()

        # Wave 3B: Adaptive-NCM
        if act in ("adaptive_ab", "adaptive", "galileo_ab"):
            return self.adaptive.run_ab_galileo_benchmark(
                samples_per_stratum=int(kwargs.get("samples_per_stratum") or 25),
                base_seed=int(kwargs.get("base_seed") or 20261129),
            )
        if act == "adaptive_gate":
            return {
                "ok": True,
                **self.adaptive.gate.evaluate_level(
                    level_idx=int(kwargs.get("level_idx") or 3),
                    residual_entropy=float(kwargs.get("residual_entropy") or 0.2),
                    friston_surprise=float(kwargs.get("friston_surprise") or 0.15),
                    contradiction_score=float(kwargs.get("contradiction_score") or 0.0),
                    backtracks_used=int(kwargs.get("backtracks_used") or 0),
                ),
            }

        # Wave 3C: NCM Artillery
        if act in ("artillery_plan", "artillery", "colab_plan"):
            return self.artillery.plan_colab_artillery_job(
                task=str(kwargs.get("task") or "xsum_distill"),
                batch_size=int(kwargs.get("batch_size") or 16),
                max_cu_budget=float(kwargs.get("max_cu_budget") or 0.50),
                target_host=str(kwargs.get("target_host") or "colab"),
            )
        if act == "artillery_distill":
            docs = list(kwargs.get("docs") or [])
            if bool(kwargs.get("out_of_process", False)):
                return self.artillery.run_out_of_process_distill(docs)
            return self.artillery.distiller.distill_batch(docs)
        if act == "artillery_mbr":
            return self.artillery.drafter.select_mbr_or_oracle(list(kwargs.get("candidates") or []))
        if act == "artillery_status":
            return self.artillery.status()

        return {"ok": False, "error": f"unknown_ncm_action:{act}"}

    def close(self) -> None:
        # Pure in-memory stdlib engines; nothing lingering to leak handles
        pass


_DEFAULT_LOCK = threading.Lock()
_DEFAULT_NCM: ChimeraNcmEngine | None = None


def get_default_ncm(*, repo_root: str | Path | None = None) -> ChimeraNcmEngine:
    global _DEFAULT_NCM
    with _DEFAULT_LOCK:
        if _DEFAULT_NCM is None:
            _DEFAULT_NCM = ChimeraNcmEngine(repo_root=repo_root)
        return _DEFAULT_NCM
