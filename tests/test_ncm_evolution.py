"""End-to-end verification & A/B proof suite for CHIMERA-NCM (Waves 1-3).

Validates all 7 Next-Concept Modeling subsystems against CHIMERA-ONE Laws 1-7:
- Law 1: 0 B boot RSS (strict lazy loading, zero numpy/torch dependency)
- Law 2: Zero-Choke CPU budgets
- Law 3: svhome 15W hard fuse (NCM Artillery refuses GPU/NCM offload on svhome)
- Law 4: SHA-256 content-addressed lossless pointers (Raw-RAG intact)
- Law 6: A/B evidence + auto_activated=False safety invariant
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Law 1: Zero-Boot-RSS & Zero-Heavy-Dependency Proof
# ---------------------------------------------------------------------------


def test_law1_zero_boot_rss_and_lazy_import() -> None:
    """Importing substrate/client/bios must NOT eagerly import chimera_tp.platform.ncm or numpy/torch."""
    code = (
        "import sys, chimera_tp.platform.substrate, chimera_tp.platform.client, "
        "chimera_tp.platform.bios.friston, chimera_tp.platform.bios.soul; "
        "bad = [m for m in sys.modules if m.startswith('chimera_tp.platform.ncm') "
        "or m in ('numpy', 'torch')]; "
        "assert not bad, f'Eager import violation: {bad}'; "
        "print('LAZY_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "LAZY_OK" in proc.stdout


# ---------------------------------------------------------------------------
# Wave 1A: CHIMERA-PYRAMID-CONTEXT
# ---------------------------------------------------------------------------


def test_wave1a_pyramid_context_5_levels_and_lossless_zoom() -> None:
    from chimera_tp.platform.ncm.pyramid_context import ConceptPyramidBuilder

    eng = ConceptPyramidBuilder()
    target_rel = "chimera_tp/platform/ncm/vsa_rvq.py"
    target_abs = REPO_ROOT / target_rel

    # Build at L0..L4 via build_file and verify monotonic emitted token growth
    tok_counts: list[int] = []
    for lvl in range(5):
        item = eng.build_file(REPO_ROOT, target_rel, max_level=lvl)
        assert item["max_level"] == lvl
        assert item["kv_append_only_safe"] is True
        assert len(item["raw_sha256"]) == 64
        assert f"L{lvl}" in item["levels"]
        tok_counts.append(int(item["emitted_tokens_est"]))

    assert tok_counts[0] < tok_counts[1] < tok_counts[4]

    # Package-wide L1 coarse survey achieves >80% token savings vs raw
    pkg_survey = eng.survey(REPO_ROOT, subdir="chimera_tp/platform/ncm", max_level=1, max_files=20)
    assert pkg_survey["ok"] is True
    assert pkg_survey["files_count"] >= 7
    assert pkg_survey["token_savings_pct"] >= 80.0
    assert pkg_survey["compression_factor"] >= 5.0

    # Lossless L4 zoom matches exact on-disk SHA-256
    zoom = eng.zoom(REPO_ROOT, targets=[{"path": target_rel, "level": 4}])
    assert zoom["ok"] is True
    z0 = zoom["results"][0]
    assert z0["ok"] is True
    assert z0["levels"]["L4"]["lossless"] is True
    disk_sha = hashlib.sha256(target_abs.read_bytes()).hexdigest()
    assert z0["levels"]["L4"]["file_sha256"] == disk_sha

    ver = eng.verify_lossless(REPO_ROOT, target_rel)
    assert ver["ok"] is True
    assert ver["bit_exact"] is True


# ---------------------------------------------------------------------------
# Wave 1B: CHIMERA-CONCEPT-PRECOG
# ---------------------------------------------------------------------------


def test_wave1b_concept_precog_3stage_speculation() -> None:
    from chimera_tp.platform.ncm.concept_precog import ConceptPrecogEngine

    eng = ConceptPrecogEngine()
    res = eng.speculate_from_stream(
        REPO_ROOT,
        "fix residual vector quantization 6 byte friston multiscale surprise in vsa_rvq",
        top_k_domains=3,
        top_k_files=5,
        warm_pyramid=True,
    )
    assert res["ok"] is True
    assert res["shell_spawns"] == 0
    assert res["top_domains"]
    assert res["top_files"]
    top_paths = [m["rel_path"] for m in res["top_files"]]
    assert any("vsa_rvq.py" in p for p in top_paths), f"Expected vsa_rvq.py in {top_paths}"
    assert len(res["warmed"]) >= 1
    assert res["elapsed_ms"] < 5000.0

    # Hit rate tracking
    rec = eng.resolve_actual_access(REPO_ROOT, "chimera_tp/platform/ncm/vsa_rvq.py")
    assert rec["ok"] is True
    assert rec["coarse_domain_hit"] is True
    assert rec["mid_file_hit"] is True
    assert rec["served_from_warm_cache"] is True
    assert eng.stats()["mid_hit_rate"] == 1.0


# ---------------------------------------------------------------------------
# Wave 2A: CHIMERA-VSA-RVQ (6-Byte Compression + 3-Scale Friston Surprise)
# ---------------------------------------------------------------------------


def test_wave2a_vsa_rvq_6b_compression_and_multiscale_surprise(tmp_path: Path) -> None:
    from chimera_tp.platform.bios.friston import ActiveInferenceBrain
    from chimera_tp.platform.bios.soul import AutobiographicalSoul
    from chimera_tp.platform.ncm.vsa_rvq import VsaResidualQuantizer

    rvq = VsaResidualQuantizer()
    enc_a = rvq.encode_text("friston active inference variational free energy surprise")
    enc_b = rvq.encode_text("friston active inference free energy belief surprise")
    enc_c = rvq.encode_text("quantum chromium shader texture vulkan mipmap")

    assert enc_a["raw_bytes"] == 1280
    assert enc_a["code_bytes"] == 6
    assert enc_a["compression_ratio"] > 213.0
    assert len(enc_a["code_6b"]) == 6
    assert len(enc_a["hex"]) == 12

    # Multiscale similarity: semantically closer pair scores >= unrelated pair
    sim_ab = rvq.multiscale_similarity(enc_a["code_6b"], enc_b["code_6b"])
    sim_ac = rvq.multiscale_similarity(enc_a["code_6b"], enc_c["code_6b"])
    assert sim_ab["ok"] is True and sim_ac["ok"] is True
    assert sim_ab["multiscale_score"] >= sim_ac["multiscale_score"]

    # 10K-bit reconstruction roundtrip
    hv_10k = rvq.decode_to_10k(enc_a["code_6b"])
    assert isinstance(hv_10k, int) and hv_10k > 0

    # 3-scale surprise: repeated equilibrium vs sudden novel paradigm shift
    rvq.observe_multiscale_surprise(enc_a["code_6b"], learn=True)
    rvq.observe_multiscale_surprise(enc_a["code_6b"], learn=True)
    ms_repeat = rvq.observe_multiscale_surprise(enc_a["code_6b"], learn=True)
    ms_novel = rvq.observe_multiscale_surprise(enc_c["code_6b"], learn=False)
    assert ms_novel["surprise_l0"] >= ms_repeat["surprise_l0"]

    # BIOS Friston & Soul cross-organ hook integration
    brain = ActiveInferenceBrain()
    fr = brain.observe_multiscale_rvq_surprise("rlnc fec packet loss recovery", context="net")
    assert fr["ok"] is True
    assert "multiscale" in fr and "friston" in fr
    assert "surprise_l0" in fr["multiscale"]

    soul = AutobiographicalSoul(ops_dir=tmp_path, ephemeral=True)
    try:
        s6 = soul.encode_rvq_6b("never mutate gemini prompt prefix or cache hit cliffs")
        assert s6["ok"] is True
        assert s6["code_bytes"] == 6
        assert s6["compression_ratio"] > 213.0
    finally:
        soul.close()


# ---------------------------------------------------------------------------
# Wave 2B: CHIMERA-CONCEPT-WIRE (PH-NCM x UEP-RLNC over GF(256))
# ---------------------------------------------------------------------------


def test_wave2b_concept_wire_uep_rlnc_progressive_degradation() -> None:
    from chimera_tp.platform.ncm.concept_wire import ConceptWireCodec, simulate_lossy_channel

    payload = "CHIMERA-CONCEPT-WIRE-PAYLOAD::" * 40  # 1,200 chars

    # 0% loss -> bit-exact lossless L2 reconstruction
    sim0 = simulate_lossy_channel(payload, loss_rate=0.0, seed=42)
    assert sim0["ok"] is True
    assert sim0["l0_ready"] is True
    assert sim0["l1_ready"] is True
    assert sim0["l2_verified"] is True
    assert sim0["bit_exact"] is True

    # 45% harsh cellular loss -> L0 Concept Header survives at 1st packet, faster than flat all-or-nothing
    sim45 = simulate_lossy_channel(payload, loss_rate=0.45, seed=7)
    assert sim45["ok"] is True
    assert sim45["l0_ready"] is True
    assert sim45["first_gist_speedup_x"] >= 2.0
    assert sim45["l0_first_gist_ms"] < sim45["flat_all_or_nothing_ms"]

    # Direct codec sanity check
    codec = ConceptWireCodec()
    encoded = codec.encode(payload)
    assert encoded["ok"] is True
    l0_pkts = [p for p in encoded["packets"] if p.layer == 0]
    l1_pkts = [p for p in encoded["packets"] if p.layer == 1]
    assert len(l0_pkts) == 3
    assert all(p.size() <= 64 for p in l0_pkts)
    assert len(l1_pkts) >= 2


# ---------------------------------------------------------------------------
# Wave 3A: CHIMERA-MACRO-NCM SWARM (3-Phase Sudoku Refactor)
# ---------------------------------------------------------------------------


def test_wave3a_macro_ncm_swarm_3phase_and_oracle_catches_drift() -> None:
    from chimera_tp.platform.ncm.macro_swarm import (
        CoarseConceptBlueprint,
        MacroNcmSwarmOrchestrator,
        ModuleContract,
        ResidualCoherenceOracle,
    )

    orch = MacroNcmSwarmOrchestrator()

    # 1. Built-in 6-module A/B Sudoku refactor: Sequential AR fails with drift; Macro-NCM 3-phase passes
    ab = orch.run_sudoku_refactor_ab()
    assert ab["ok"] is True
    assert ab["sequential_ar_baseline"]["coherent"] is False
    assert ab["sequential_ar_baseline"]["contradictions"] >= 1
    assert ab["macro_ncm_swarm"]["coherent"] is True
    assert ab["macro_ncm_swarm"]["contradictions"] == 0
    assert ab["macro_ncm_swarm"]["oracle_passed"] is True
    assert ab["macro_ncm_swarm"]["blueprint_within_400_budget"] is True
    assert ab["macro_ncm_swarm"]["turn_reduction_x"] >= 2.0
    assert ab["macro_ncm_swarm"]["auto_activated"] is False

    # 2. Direct ResidualCoherenceOracle check catches broken syntax & missing exports
    bp = CoarseConceptBlueprint(
        goal="Cache core + API",
        modules=[
            ModuleContract(
                rel_path="cache_core.py",
                exports=[{"name": "get_key", "args": ["k"], "kind": "function"}],
            ),
        ],
    )
    oracle = ResidualCoherenceOracle()
    bad_verdict = oracle.verify(bp, {"cache_core.py": "def wrong_fn(:\n    pass\n"})
    assert bad_verdict["coherent"] is False
    assert len(bad_verdict["contradictions"]) >= 1


# ---------------------------------------------------------------------------
# Wave 3B: CHIMERA-ADAPTIVE-NCM (Friston Early-Exit + Micro-Backtrack)
# ---------------------------------------------------------------------------


def test_wave3b_adaptive_ncm_early_exit_and_micro_backtrack() -> None:
    from chimera_tp.platform.ncm.adaptive_ncm import AdaptiveNcmSimulator

    sim = AdaptiveNcmSimulator()
    ab = sim.run_ab_galileo_benchmark(samples_per_stratum=25, base_seed=20261129)
    assert ab["ok"] is True
    summary = ab["summary"]
    assert summary["total_paired_samples"] == 100
    assert summary["overall_nfe_speedup_x"] >= 1.5
    assert summary["overall_flops_speedup_x"] >= 10.0
    assert summary["overall_quality_delta"] > 0.05
    assert summary["adaptive_unresolved_contradictions"] < summary["fixed_unresolved_contradictions"]
    assert summary["contradiction_recovery_rate"] >= 0.85
    assert ab["auto_activated"] is False


# ---------------------------------------------------------------------------
# Wave 3C: CHIMERA-NCM-ARTILLERY (Law 3 svhome Fuse + Nocturnal Distiller)
# ---------------------------------------------------------------------------


def test_wave3c_ncm_artillery_distiller_draft_and_law3_svhome_fuse() -> None:
    from chimera_tp.platform.ncm.ncm_artillery import NcmArtilleryBridge

    art = NcmArtilleryBridge()

    # 1. Nocturnal Distiller preserves lossless akashic://sha256/... Raw-RAG pointer
    dist = art.distiller.distill_batch(
        [
            {
                "doc_id": "ep_cache_cliff_01",
                "text": (
                    "Incident root cause: prefix mutation caused KV cache hit cliff from 72.7% down to 41.7%. "
                    "Fix: keep contents[] append-only and freeze effortMutationAllowed=false across all turns. "
                    "Verified across 50 replay turns with zero regression."
                ),
            }
        ]
    )
    assert dist["ok"] is True
    entry = dist["entries"][0]
    assert entry["lossless_raw_pointer"].startswith("akashic://sha256/")
    assert len(entry["rvq_hex"]) == 12
    assert entry["compression_ratio"] > 1.0

    # 2. MBR / Oracle Speculative Drafter picks consensus/valid candidate
    mbr = art.drafter.select_mbr_or_oracle(
        [
            "def solve(x): return x + 1",
            "def solve(x): return x + 1",
            "totally unrelated broken text",
        ]
    )
    assert mbr["ok"] is True
    assert mbr["winner_index"] in (0, 1)
    assert "solve" in mbr["winner_text"]

    # 3. Law 3 HARD FUSE: svhome 15W MUST ALWAYS BE REFUSED
    sv_refuse = art.plan_colab_artillery_job(task="xsum_distill", target_host="svhome")
    assert sv_refuse["ok"] is False
    assert sv_refuse["blocked_by"] == "Law3_PeerGuard_svhome_15W_fuse"
    assert sv_refuse["auto_activated"] is False

    # 4. Colab T4 CU-budgeted plan succeeds with 0 daemon RSS & auto_activated=False
    colab_plan = art.plan_colab_artillery_job(task="xsum_distill", target_host="colab", max_cu_budget=0.50)
    assert colab_plan["ok"] is True
    assert colab_plan["auto_activated"] is False
    assert colab_plan["spec"]["placement"]["daemon_rss_delta_bytes"] == 0
    assert colab_plan["spec"]["placement"]["within_cu_budget"] is True


# ---------------------------------------------------------------------------
# End-to-End Integration: Substrate HTTP, X-Ray Batch, Zero-Lock-In Client
# ---------------------------------------------------------------------------


def test_end_to_end_substrate_http_xray_batch_and_client(tmp_path: Path) -> None:
    import json
    import urllib.parse

    from chimera_tp.platform.agent_probe import OmniProbeBatchEngine, TokenDietCompactor
    from chimera_tp.platform.client import ChimeraClient
    from chimera_tp.platform.substrate import PlatformSubstrate

    class _DummyCfg:
        node_name = "win-desktop"
        role = "workstation"
        peer_name = ""
        peer_ipv4 = ""
        listen_host = "127.0.0.1"
        listen_port = 9780

    class _DummyDaemon:
        def __init__(self, ops_dir: Path) -> None:
            self._ephemeral_mode = True
            self.ops_dir = str(ops_dir)
            self.config = _DummyCfg()
            self.node_name = "win-desktop"
            self.host = "127.0.0.1"
            self.port = 9780
            self.http_addr = ("127.0.0.1", 9780)

        def record_flow(self, *args, **kwargs) -> None:
            return None

        def authenticate_peer_request(self, *args, **kwargs) -> bool:
            return False

        def active_edge_peer_base(self) -> str:
            return ""

        def peer_http_base(self) -> str:
            return ""

        def peer_base_url(self) -> str:
            return ""

    sub = PlatformSubstrate(_DummyDaemon(tmp_path))

    # Before first NCM call, cartridge reports lazy_ready + lazy_loaded=True
    caps_before = sub.capabilities()
    ncm_cap_before = caps_before["cartridges"]["ncm"]
    assert ncm_cap_before["status"] == "lazy_ready"
    assert ncm_cap_before["lazy_loaded"] is True
    assert ncm_cap_before["subsystems_count"] == 7

    # GET /v1/ncm/status activates lazily
    res_st = sub.handle_get(urllib.parse.urlparse("/v1/ncm/status"), {})
    assert res_st is not None
    code_st, body_st = res_st
    assert code_st == 200
    assert body_st["ok"] is True
    assert body_st["schema"] == "chimera.ncm.status.v1"
    assert body_st["subsystems_total"] == 7

    # GET /v1/ncm/abi
    res_abi = sub.handle_get(urllib.parse.urlparse("/v1/ncm/abi"), {})
    assert res_abi is not None
    code_abi, body_abi = res_abi
    assert code_abi == 200
    assert body_abi["schema"] == "chimera.ncm.abi.v1"
    assert body_abi["law_guarantees"]["law7_zero_boot_rss"] is True

    # POST /v1/ncm/vsa-rvq
    res_rvq = sub.handle_post(
        urllib.parse.urlparse("/v1/ncm/vsa-rvq"),
        json.dumps({"text": "next concept modeling", "observe_surprise": True}).encode("utf-8"),
        {},
    )
    assert res_rvq is not None
    code_rvq, body_rvq = res_rvq
    assert code_rvq == 200
    assert body_rvq["code_bytes"] == 6
    assert "multiscale_surprise" in body_rvq

    # POST /v1/ncm/dispatch -> adaptive_ab
    res_ab = sub.handle_post(
        urllib.parse.urlparse("/v1/ncm/dispatch"),
        json.dumps({"action": "adaptive_ab", "samples_per_stratum": 10}).encode("utf-8"),
        {},
    )
    assert res_ab is not None
    code_ab, body_ab = res_ab
    assert code_ab == 200
    assert body_ab["ok"] is True

    # After activation, capabilities reports active + lazy_loaded=False
    caps_after = sub.capabilities()
    ncm_cap_after = caps_after["cartridges"]["ncm"]
    assert ncm_cap_after["status"] == "active"
    assert ncm_cap_after["lazy_loaded"] is False

    # OmniProbeBatchEngine xray_batch executes all NCM ops in 1 zero-spawn batch
    probe = OmniProbeBatchEngine(TokenDietCompactor())
    batch = probe.run_batch(
        [
            {"op": "pyramid_survey", "subdir": "chimera_tp/platform/ncm", "max_level": 1, "max_files": 10},
            {"op": "ncm_precog", "chunk": "friston adaptive early exit surprise", "top_k_files": 3},
            {"op": "ncm_rvq", "text": "concept wire uep rlnc", "observe_surprise": True},
            {"op": "ncm_dispatch", "action": "macro_swarm_ab"},
        ],
        cwd=str(REPO_ROOT),
    )
    assert batch["ok"] is True
    assert len(batch["results"]) == 4
    for r in batch["results"]:
        assert r["ok"] is True, f"X-Ray NCM op failed: {r}"

    # ChimeraClient zero-lock-in offline fallback (no running daemon needed)
    cli = ChimeraClient(app="ncm-test", anchor_url="http://127.0.0.1:1")
    cli.available = False
    c_st = cli.ncm_status()
    assert c_st["ok"] is True
    assert c_st["via"] == "in_process_fallback"
    c_abi = cli.ncm_abi()
    assert c_abi["ok"] is True
    c_wire = cli.ncm_dispatch("wire_simulate", payload_text="chimera concept wire", loss_rate=0.35)
    assert c_wire["ok"] is True
    assert c_wire["l0_ready"] is True


def test_lazy_property_reentrancy_no_deadlock() -> None:
    """Accessing dependent lazy properties (precog before pyramid, wire before rvq) must never deadlock."""
    from chimera_tp.platform.ncm.engine import ChimeraNcmEngine

    eng_precog_first = ChimeraNcmEngine(repo_root=REPO_ROOT)
    assert eng_precog_first.precog is not None
    assert eng_precog_first.pyramid is not None

    eng_wire_first = ChimeraNcmEngine(repo_root=REPO_ROOT)
    assert eng_wire_first.wire is not None
    assert eng_wire_first.rvq is not None
