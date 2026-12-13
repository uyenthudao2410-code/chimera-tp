#!/usr/bin/env python3
"""CHIMERA S11 4-Tier Autonomy Ladder — Live Before/After Evaluation Benchmark."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def main() -> int:
    from chimera_tp.omega_spine.reflex_autonomy import (
        PreLlmMicroDoctor,
        ReflexTrajectoryCompiler,
        ZeroLlmSyntheticSubagent,
    )
    from chimera_tp.platform.autonomy_ladder import (
        AutonomyLadderHub,
        PerSystemTquotaSwitchboard,
        SpeculativeCoWArena,
        ZeroCopyCognitiveFrameStore,
    )
    from chimera_tp.platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric

    out: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}

    # 1. T0 Reflex Macro vs 4-turn Parent LLM audit (~160k cached + 6k new tokens -> 0 tokens!)
    ref = ReflexTrajectoryCompiler()
    r0 = ref.run_macro("repo_health_and_ssd_audit", repo=str(REPO_ROOT))
    out["t0_reflex_macro"] = {
        "before_llm_turns": 4,
        "after_llm_turns": 0,
        "cloud_tokens_used": r0["cloud_tokens_used"],
        "receipt_bytes": len(json.dumps(r0).encode("utf-8")),
        "elapsed_ms": r0["elapsed_ms"],
    }

    # 2. T0 Pre-LLM Micro-Doctor healing a real NameError + verifying exit 0 without waking LLM
    with tempfile.TemporaryDirectory(prefix="s11_doc_") as td:
        f = Path(td) / "need_hashlib.py"
        f.write_text('print(hashlib.sha256(b"chimera").hexdigest()[:12])\n', encoding="utf-8")
        doc = PreLlmMicroDoctor()
        h = doc.heal_file(f, "NameError: name 'hashlib' is not defined", verify_cmd=[sys.executable, str(f)])
        out["t0_micro_doctor_heal"] = {
            "before_llm_repair_turns": 2,
            "after_llm_repair_turns": 0,
            "healed": h["healed"],
            "cloud_tokens_used": h["cloud_tokens_used"],
            "elapsed_ms": h["elapsed_ms"],
        }

    # 3. T0 Zero-LLM Synthetic Subagent on real chimera-tp repo (vs 32k-tok research subagent)
    fab = get_mesh_retrieval_fabric()
    if fab.l1._stats["chunks_indexed"] == 0:
        fab.l1.index_repo(REPO_ROOT, max_files=350)
    sc = ZeroLlmSyntheticSubagent().scout("TaskLogGuillotine SSD wear rewrite", repo=REPO_ROOT, max_bytes=2048, include_l2=True)
    out["t0_synthetic_subagent"] = {
        "before_subagent_est_tokens": 32000,
        "after_cloud_tokens": sc["cloud_tokens_used"],
        "packet_bytes": sc["packet_bytes"],
        "l1_hits": sc["l1_hits"],
        "l2_via": sc["l2_via"],
        "related_tests": sc["related_tests"],
        "elapsed_ms": sc["elapsed_ms"],
    }

    # 4. T1 Trace Distillation (50 KB traceback -> <= 320 B with 0 cloud quota)
    big_trace = ("2026-12-13 INFO steady worker heartbeat line ok\n" * 1100) + "Traceback (most recent call last):\n  File 'substrate.py', line 5086\nPermissionError: peer_auth_denied\n"
    t1 = AutonomyLadderHub().t1_slm.distill_trace(big_trace, max_bytes=320)
    out["t1_trace_distill"] = {
        "before_bytes": t1["raw_bytes"],
        "after_bytes": t1["distilled_bytes"],
        "reduction_pct": round((1.0 - t1["distilled_bytes"] / max(1, t1["raw_bytes"])) * 100.0, 2),
        "tier": t1["tier"],
        "cloud_tokens_used": t1["cloud_tokens_used"],
        "elapsed_ms": t1["elapsed_ms"],
    }

    # 5. T2 Per-System Direct Tquota Switchboard (KV-Pinning + 429 Lane Isolation)
    sw = PerSystemTquotaSwitchboard()
    for _ in range(10):
        sw.dispatch("scout", "q", dry_run=True)
    last_sc = sw.dispatch("scout", "q_final", dry_run=True)
    iso = sw.record_lane_429("worker", cooldown_s=15.0)
    out["t2_tquota_switchboard"] = {
        "lanes": 4,
        "kv_prefix_hit_pct": last_sc["kv_prefix_hit_pct"],
        "worker_429_isolated_unaffected_lanes": iso["unaffected_lanes"],
    }

    # 6. Zero-Copy Cognitive Frame (Parent -> Child <=120B, Child -> Parent <=600B vs 18 KB prose)
    fs = ZeroCopyCognitiveFrameStore()
    fr = fs.create_frame(goal="Verify S11 handoff", repo=str(REPO_ROOT), pinned_symbols=["AutonomyLadderHub"])
    cap = fs.seal_mutation_capsule(
        fr["frame_id"],
        lane="worker",
        tier_used="T0",
        files_changed=["chimera_tp/platform/autonomy_ladder.py"],
        tests_passed=True,
        git_diff_text="+ok",
        findings=["55+ tests green", "RSS < 80 MiB"],
        raw_child_transcript_bytes=18400,
    )
    out["zero_copy_cognitive_frame"] = {
        "parent_to_child_bytes": fr["handoff_bytes"],
        "child_raw_bytes": 18400,
        "child_capsule_bytes": cap["capsule_bytes"],
        "parent_context_saved_pct": cap["saved_vs_raw_pct"],
    }

    # 7. Speculative CoW Arena on V:\ ReFS Dev Drive
    with tempfile.TemporaryDirectory(prefix="s11_arena_") as td:
        bf = Path(td) / "mod_arena.py"
        bf.write_text("def f(x):\n    return x\n", encoding="utf-8")
        ar = SpeculativeCoWArena().race_candidates(
            base_file_path=bf,
            candidates=[
                {"name": "t0_fail", "tier": "T0", "code": "def f(x):\n    return x - 1\n"},
                {"name": "t1_win", "tier": "T1", "code": "def f(x):\n    return x * 2\n"},
                {"name": "t2_also_ok", "tier": "T2", "code": "def f(x):\n    return x + x\n"},
            ],
            test_code="import mod_arena\nassert mod_arena.f(21) == 42\n",
        )
        out["speculative_cow_arena"] = {
            "arena_on_refs_v": ar["arena_on_refs_v"],
            "candidates_tested": ar["candidates_tested"],
            "winner": ar["winner"]["name"] if ar["winner"] else None,
            "winner_tier": ar["winner"]["tier"] if ar["winner"] else None,
            "elapsed_ms": ar["elapsed_ms"],
        }

    p_out = REPO_ROOT / "tasks" / "s11_autonomy_ladder_eval_20261213.json"
    p_out.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
