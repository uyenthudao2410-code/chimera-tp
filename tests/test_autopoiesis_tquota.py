"""Verification tests for CHIMERA S6A (Autopoiesis) + S6B (Outer-Ring Tquota Accelerator)."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s6b_ab01_fault_classifier_and_ab03_jitter() -> None:
    from chimera_tp.platform.tquota_outer_ring import apply_ab03_retry_jitter, classify_tquota_fault

    assert classify_tquota_fault(200, "", elapsed_s=45.0)["fault"] == "fake_empty_200"
    assert classify_tquota_fault(400, "tool_generation_timeout_retry_blocked")["fault"] == "retry_blocked"
    assert classify_tquota_fault(403, "entitlement denied")["fault"] == "entitlement_denied"
    assert classify_tquota_fault(503, "upstream maintenance")["fault"] == "relay_maintenance"
    assert classify_tquota_fault(429, "rate limit exceeded")["fault"] == "rate_limited"
    assert classify_tquota_fault(200, "I'm sorry, but I cannot assist with that.")["fault"] == "hard_refusal"
    assert classify_tquota_fault(200, "| a | [Reference] |\n| b | [REDACTED] |\n| c | [PLACEHOLDER] |")["fault"] == "template_refusal"
    assert classify_tquota_fault(200, "def foo(): return 42")["fault"] == "ok"

    j = apply_ab03_retry_jitter({"model": "gpt-6.2-sol", "temperature": 0.7})
    assert j["temperature"] == 0.66
    j_floor = apply_ab03_retry_jitter({"temperature": 0.06})
    assert j_floor["temperature"] == 0.05


def test_s6b_tquota_mesh_failover_circuit_breaker() -> None:
    from chimera_tp.platform.tquota_outer_ring import TquotaMeshFailoverPool

    pool = TquotaMeshFailoverPool(
        endpoints=[
            {"name": "local_tquota", "base_url": "http://127.0.0.1:12500", "priority": 1},
            {"name": "svhome_conduit", "base_url": "http://192.168.1.2:9780/v1/openai", "priority": 2},
        ]
    )
    assert pool.select_ordered_candidates()[0]["name"] == "local_tquota"

    # Two consecutive faults trip local circuit -> automatic failover to svhome_conduit
    pool.record_outcome("local_tquota", ok=False, fault="fake_empty_200", cooldown_s=30.0)
    pool.record_outcome("local_tquota", ok=False, fault="relay_maintenance", cooldown_s=30.0)
    ordered = pool.select_ordered_candidates()
    assert ordered[0]["name"] == "svhome_conduit"
    assert ordered[1]["name"] == "local_tquota" and ordered[1]["circuit_state"] == "OPEN"

    # Recovery restores local_tquota to first choice
    pool.record_outcome("local_tquota", ok=True, latency_ms=25.0, tok_per_s=60.0)
    assert pool.select_ordered_candidates()[0]["name"] == "local_tquota"
    assert pool.status()["stats"]["recoveries"] == 1


def test_s6b_outbound_payload_diet_and_lossless_recall() -> None:
    from chimera_tp.platform.tquota_outer_ring import OutboundPayloadDiet

    diet = OutboundPayloadDiet(threshold_bytes=2000, digest_budget_bytes=800)
    huge_log = "\n".join([f"tests/test_mod_{i%10}.py::test_case_{i} ... ok" for i in range(400)] + ["ERROR: AssertionError at line 99"])
    recent_log = "\n".join([f"tests/test_new_{i%10}.py::test_run_{i} ... ok" for i in range(400)] + ["ALL PASSED"])
    msgs = [
        {"role": "system", "content": "Immutable system rules."},
        {"role": "user", "content": "Run tests"},
        {"role": "tool", "content": huge_log},  # stale bloated tool output (>2 turns old)
        {"role": "assistant", "content": "Saw error at line 99."},
        {"role": "user", "content": "Fix line 99"},
        {"role": "tool", "content": recent_log},  # recent tail -> MUST remain verbatim!
        {"role": "assistant", "content": "Applying patch"},
        {"role": "user", "content": "Verify"},
    ]
    res = diet.compact_messages(msgs, keep_tail=4)
    assert res["ok"] is True
    assert res["compacted_count"] == 1
    assert res["reduction_pct"] >= 70.0
    # System prefix untouched (KV-Cache safe!) & recent tail untouched!
    assert res["messages"][0]["content"] == "Immutable system rules."
    assert res["messages"][5]["content"] == recent_log
    assert "[chimera_diet_ref=" in res["messages"][2]["content"]
    # Lossless recall from RAM stash
    ref_id = res["messages"][2]["content"].split("[chimera_diet_ref=")[1].split(" ")[0]
    assert diet.recall_raw(ref_id) == huge_log


def test_s6b_micro_memo_pacer_and_pareto_advisor() -> None:
    from chimera_tp.platform.tquota_outer_ring import (
        DeterministicMicroMemo,
        SwarmRateLimitPacer,
        advise_pareto_tquota_effort,
    )

    memo = DeterministicMicroMemo()
    req_det = {"model": "gpt-6.2-sol", "temperature": 0.0, "messages": [{"role": "user", "content": "classify: OK"}]}
    req_creative = {"model": "gpt-6.2-sol", "temperature": 0.7, "messages": [{"role": "user", "content": "story"}]}
    assert memo.get(req_det) is None
    assert memo.put(req_det, {"choices": [{"message": {"content": "OK"}}]}) is True
    assert memo.put(req_creative, {"choices": []}) is False  # high-temp never memoized
    assert memo.get(req_det)["choices"][0]["message"]["content"] == "OK"
    assert memo.stats()["hits"] == 1

    pacer = SwarmRateLimitPacer(max_burst=3, refill_per_sec=10.0)
    slots = [pacer.acquire_slot(max_wait_s=1.0) for _ in range(4)]
    assert all(s["ok"] for s in slots)
    assert slots[3]["waited_ms"] > 0.0  # 4th call paced after burst=3!
    for _ in range(4):
        pacer.release_slot()

    adv_micro = advise_pareto_tquota_effort({"messages": [{"role": "user", "content": "hi"}]})
    assert adv_micro["recommended_effort"] == "low" and adv_micro["force_upstream_sse"] is True
    adv_deep = advise_pareto_tquota_effort({"messages": [{"role": "user", "content": "x" * 120000}], "tools": [{"name": "edit"}]})
    assert adv_deep["lane"] == "deep_coding_lane"


def test_s6a_silicon_morph_darwin_4oracle_mesh_akashic_and_http_deck(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.platform.autopoiesis_engine import (
        MeshAkashicSync,
        NightlyAutopoieticLoop,
        SiliconMorphGovernor,
    )

    # 1. Silicon Morph switches to CAD_GFX & triggers immediate VRAM yield!
    yielded = {"called": False}
    class _FakeVram:
        def yield_vram(self):
            yielded["called"] = True
            return {"ok": True, "released_mb": 12.5, "yield_ms": 2.1}

    morph = SiliconMorphGovernor()
    m_cad = morph.evaluate_and_morph(app_override="acad", vram_index=_FakeVram(), apply_actions=True)
    assert m_cad["mode"] == "CAD_GFX"
    assert yielded["called"] is True
    m_code = morph.evaluate_and_morph(app_override="Antigravity", apply_actions=False)
    assert m_code["mode"] == "CODE_SWARM"

    # 2. Nightly Autopoietic 4-Oracle Gate (strict Law 6: auto_activated=False)
    loop = NightlyAutopoieticLoop(chimera_home=tmp_path)
    p_ok = loop.evaluate_proposal(
        proposal_id="evo_1", target_organ="tquota_conduit", pain_metric="p95_ttft",
        tests_100pct=True, rss_mib=42.0, speedup_pct=35.0, law2_zero_choke=True, summary="SWR + Diet",
    )
    assert p_ok["card"]["all_4_oracles_passed"] is True
    assert p_ok["card"]["status"] == "awaiting_operator_approval"
    assert p_ok["card"]["auto_activated"] is False

    p_bad = loop.evaluate_proposal(
        proposal_id="evo_2", target_organ="bad_mut", pain_metric="ram",
        tests_100pct=True, rss_mib=95.0, speedup_pct=40.0, law2_zero_choke=True,
    )
    assert p_bad["card"]["all_4_oracles_passed"] is False
    assert p_bad["card"]["status"] == "rejected_by_oracle"

    # 3. Mesh Akashic Sync merges peer crystal bounded <= 1.5 KB
    sync = MeshAkashicSync(chimera_home=tmp_path)
    m_res = sync.merge_remote_crystal(
        {"findings": [{"id": "wd_01", "agent": "codex", "repo": "HR", "topic": "fix_sql", "summary": "Indexed HR query", "ts": 1797170000}]},
        source_node="win-desktop",
    )
    assert m_res["ok"] is True and m_res["added"] == 1 and m_res["bytes"] <= 1500

    # 4. Full HTTP E2E for /v1/autopoiesis/deck & /v1/tquota/status & /v1/tquota/diet
    cfg = OpsConfig(
        role="server", node_name="s6-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[str(tmp_path)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deck = json.loads(op.open(f"{base}/v1/autopoiesis/deck", timeout=5).read())
        assert deck["ok"] is True and deck["schema"] == "chimera.sovereign_deck.v1"
        tq_st = json.loads(op.open(f"{base}/v1/tquota/status", timeout=5).read())
        assert tq_st["ok"] is True and "mesh_pool" in tq_st
        tq_sv = json.loads(op.open(f"{base}/v1/tquota/savings", timeout=5).read())
        assert tq_sv["ok"] is True and "total_tokens_saved" in tq_sv
    finally:
        d.close()


def test_s7_stale_duplicate_collapse_adaptive_posture_and_tool_slimmer() -> None:
    from chimera_tp.platform.tquota_outer_ring import OutboundPayloadDiet, TquotaOuterRingHub, slim_tool_definitions

    # 1. Lossless duplicate collapse: identical file read repeated in turn 1 and turn 5
    repeated_file = "def kernel_x():\n" + ("    x += 1\n" * 180)
    msgs = [
        {"role": "system", "content": "Immutable rules"},
        {"role": "tool", "content": repeated_file},  # older duplicate -> collapses to 72B pointer!
        {"role": "assistant", "content": "Read once"},
        {"role": "user", "content": "Read again"},
        {"role": "tool", "content": repeated_file},  # latest copy inside tail -> kept verbatim!
        {"role": "assistant", "content": "Read twice"},
        {"role": "user", "content": "Now patch"},
    ]
    diet = OutboundPayloadDiet(threshold_bytes=4096, digest_budget_bytes=1200)
    r = diet.compact_messages(msgs, keep_tail=4, quota_posture="GREEN")
    assert r["duplicates_collapsed"] == 1
    assert "[chimera_dedup_ref=" in r["messages"][1]["content"]
    assert r["messages"][4]["content"] == repeated_file
    assert r["est_tokens_saved"] > 400
    # Lossless recall of collapsed duplicate
    ref = r["messages"][1]["content"].split("[chimera_dedup_ref=")[1].split(" ")[0]
    assert diet.recall_raw(ref) == repeated_file

    # 2. Adaptive RED posture tightens threshold & keep_tail automatically
    med_log = "\n".join([f"line_{i} ok" for i in range(250)])  # ~2.7 KB (below 4KB GREEN, above 2KB RED!)
    msgs_red = [
        {"role": "system", "content": "Rules"},
        {"role": "tool", "content": med_log},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "next"},
    ]
    r_green = diet.compact_messages(msgs_red, keep_tail=4, quota_posture="GREEN")
    r_red = diet.compact_messages(msgs_red, keep_tail=4, quota_posture="RED")
    assert r_green["compacted_count"] == 0
    assert r_red["compacted_count"] == 1

    # 3. Deterministic Tool-Schema Slimmer preserves parameter schema while trimming verbose prose
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Reads a file from disk. " + ("Very long repetitive prose explanation. " * 25),
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            },
        }
    ]
    slimmed, saved_b = slim_tool_definitions(tools, max_desc_chars=120)
    assert saved_b > 700
    assert slimmed[0]["function"]["parameters"] == tools[0]["function"]["parameters"]

    # 4. Token Savings Ledger totals all savings sources
    hub = TquotaOuterRingHub()
    hub.record_savings(diet_tokens=1500, dedup_tokens=800, memo_tokens=200, tool_slim_tokens=300, kv_prefix_tokens=2000, calls_avoided=1)
    rep = hub.savings_report()
    assert rep["total_tokens_saved"] == 4800
    assert rep["tquota_calls_avoided"] == 1
