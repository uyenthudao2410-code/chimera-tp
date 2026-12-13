"""Comprehensive verification tests for CHIMERA S11: 4-Tier Autonomy Ladder (S11A + S11B)."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s11a_reflex_trajectory_compiler_auto_promotes_and_runs_0_llm(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.reflex_autonomy import ReflexTrajectoryCompiler

    demo_py = tmp_path / "good.py"
    demo_py.write_text("def ok():\n    return 42\n", encoding="utf-8")

    comp = ReflexTrajectoryCompiler(store_path=tmp_path / "macros.json", promote_threshold=2)
    steps = [{"op": "py_ast_check", "target": "good.py"}]

    r1 = comp.record_trajectory("check_good", steps, succeeded=True)
    assert r1["ok"] is True and r1["promoted_to_macro"] is False

    r2 = comp.record_trajectory("check_good", steps, succeeded=True)
    assert r2["ok"] is True and r2["promoted_to_macro"] is True and r2["llm_tokens_needed_next_run"] == 0

    run_res = comp.run_macro("check_good", repo=str(tmp_path))
    assert run_res["ok"] is True and run_res["cloud_tokens_used"] == 0 and run_res["tier"] == "T0_reflex_0_llm"

    builtin_res = comp.run_macro("repo_health_and_ssd_audit", repo=str(tmp_path))
    assert builtin_res["ok"] is True and builtin_res["cloud_tokens_used"] == 0


def test_s11a_pre_llm_micro_doctor_heals_import_encoding_and_ps51(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.reflex_autonomy import PreLlmMicroDoctor

    doc = PreLlmMicroDoctor()

    # 1. PowerShell 5.1 && / || detector + safe rewrite
    ps = doc.diagnose_shell_cmd("pytest -q && echo all_green")
    assert ps["hazard"] is True
    assert "if ($?)" in ps["suggested_cmd"]
    assert doc.diagnose_shell_cmd("pytest -q; if ($?) { echo ok }")["hazard"] is False

    # 2. Missing stdlib import (`NameError: name 'json' is not defined`) -> healed + verified GREEN with 0 LLM!
    broken = tmp_path / "broken_imp.py"
    broken.write_text('"""Demo module."""\n\nprint(json.dumps({"ok": True}))\n', encoding="utf-8")
    heal = doc.heal_file(
        broken,
        "Traceback...\nNameError: name 'json' is not defined",
        verify_cmd=[sys.executable, str(broken)],
    )
    assert heal["ok"] is True and heal["healed"] is True and heal["cloud_tokens_used"] == 0
    assert "import json" in broken.read_text(encoding="utf-8")

    # 3. Verify atomic rollback if verify_cmd still fails
    still_bad = tmp_path / "still_bad.py"
    orig_txt = 'print(json.dumps({"ok": True}))\nraise RuntimeError("boom")\n'
    still_bad.write_text(orig_txt, encoding="utf-8")
    rb = doc.heal_file(
        still_bad,
        "NameError: name 'json' is not defined",
        verify_cmd=[sys.executable, str(still_bad)],
    )
    assert rb["healed"] is False and rb["rolled_back"] is True
    assert still_bad.read_text(encoding="utf-8") == orig_txt


def test_s11a_zero_llm_synthetic_subagent_2kb_packet(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.reflex_autonomy import ZeroLlmSyntheticSubagent
    from chimera_tp.platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric

    (tmp_path / "core_router.py").write_text(
        "def dispatch_lane(lane, payload):\n    '''Route task directly to isolated Tquota lane.'''\n    return helper_send(lane, payload)\n\n"
        "def helper_send(lane, payload):\n    return True\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_core_router.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    # Index temp repo cleanly in L1 for deterministic scout test
    get_mesh_retrieval_fabric().l1.index_repo(tmp_path)
    scout = ZeroLlmSyntheticSubagent()
    res = scout.scout("dispatch_lane isolated Tquota lane", repo=tmp_path, max_bytes=2048, include_l2=False)
    assert res["ok"] is True
    assert res["cloud_tokens_used"] == 0 and res["vision_tokens_used"] == 0
    assert res["packet_bytes"] <= 2048
    assert "core_router.py" in res["context_packet"]
    assert "tests/test_core_router.py" in res["related_tests"]


def test_s11b_tquota_switchboard_kv_pinning_and_429_isolation() -> None:
    from chimera_tp.platform.autonomy_ladder import PerSystemTquotaSwitchboard

    sw = PerSystemTquotaSwitchboard()
    st = sw.status()
    assert set(st["lanes"].keys()) == {"scout", "worker", "verifier", "architect"}
    hashes = {v["kv_prefix_hash"] for v in st["lanes"].values()}
    assert len(hashes) == 4  # every lane has its own immutable KV prefix!

    r1 = sw.dispatch("scout", "find foo", dry_run=True)
    r2 = sw.dispatch("scout", "find bar", dry_run=True)
    assert r1["ok"] is True and r2["ok"] is True
    assert r1["kv_prefix_hash"] == r2["kv_prefix_hash"]
    assert r2["kv_prefix_hit_pct"] == 100.0

    # 429 on `worker` MUST NOT impact `scout`, `verifier`, or `architect`!
    iso = sw.record_lane_429("worker", cooldown_s=30.0)
    assert iso["ok"] is True
    assert set(iso["unaffected_lanes"]) == {"scout", "verifier", "architect"}
    assert sw.dispatch("worker", "code", dry_run=True)["ok"] is False
    assert sw.dispatch("verifier", "review", dry_run=True)["ok"] is True


def test_s11b_cognitive_frame_cow_arena_and_reverse_escalation(tmp_path: Path) -> None:
    from chimera_tp.platform.autonomy_ladder import (
        AutonomyLadderHub,
        SpeculativeCoWArena,
        ZeroCopyCognitiveFrameStore,
    )

    # 1. Zero-Copy Cognitive Frame: <=120B pointer, horizontal sibling note, <=600B Mutation Capsule
    fs = ZeroCopyCognitiveFrameStore()
    fr = fs.create_frame(goal="Optimize S11", repo=str(tmp_path), pinned_symbols=["dispatch_lane"], parent_context_tokens=42000)
    assert fr["ok"] is True and fr["handoff_bytes"] <= 120 and fr["parent_budget_ok"] is True

    sib = fs.post_sibling_note(fr["frame_id"], agent="worker_1", kind="discovery", note="line 42 uses RLock")
    assert sib["ok"] is True and sib["parent_tokens_used"] == 0

    cap = fs.seal_mutation_capsule(
        fr["frame_id"],
        lane="worker",
        tier_used="T1",
        files_changed=["chimera_tp/platform/autonomy_ladder.py"],
        tests_passed=True,
        git_diff_text="+def fast(): return 1",
        findings=["Passed 100% pytest", "RSS 52 MiB < 80 MiB"],
        raw_child_transcript_bytes=18000,
    )
    assert cap["ok"] is True and cap["under_600b_contract"] is True and cap["saved_vs_raw_pct"] >= 95.0

    # 2. Speculative CoW Arena: rejects syntax error, picks cheaper passing tier (T1 over T2), attempts AST 3-way merge!
    base_f = tmp_path / "calc.py"
    base_f.write_text("def add(a, b):\n    return a - b\n\ndef mul(a, b):\n    return a * b\n", encoding="utf-8")
    arena = SpeculativeCoWArena()
    race = arena.race_candidates(
        base_file_path=base_f,
        candidates=[
            {"name": "t0_broken", "tier": "T0", "code": "def add(a, b):\n    return ("},
            {"name": "t1_local_gpu", "tier": "T1", "code": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n"},
            {"name": "t2_tquota_worker", "tier": "T2", "code": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return int(a) * int(b)\n"},
        ],
        test_code="import calc\nassert calc.add(2, 3) == 5\nassert calc.mul(3, 4) == 12\n",
    )
    assert race["ok"] is True
    assert race["winner"]["name"] == "t1_local_gpu"  # cheaper passing T1 beats T2!
    assert race["passing_count"] == 2

    # 3. Reverse Escalation Ladder: T0 resolves reflex + T1 resolves trace + T2 resolves dry-run lane
    hub = AutonomyLadderHub()
    e0 = hub.escalate(kind="reflex", query_or_error="", macro_name="repo_health_and_ssd_audit", repo=str(tmp_path))
    assert e0["ok"] is True and e0["resolved_at"] == "T0" and e0["cloud_tokens_used"] == 0

    e1 = hub.escalate(kind="distill_trace", query_or_error="INFO noise\n" * 400 + "ValueError: bad_port_9780\n")
    assert e1["ok"] is True and e1["resolved_at"] == "T1" and e1["cloud_tokens_used"] == 0

    e2 = hub.escalate(kind="architect_plan", query_or_error="design sharded WAL", lane="verifier", allow_t2_live=False)
    assert e2["ok"] is True and e2["resolved_at"] == "T2"


def test_s11_mcp_6tool_invariant_and_http_e2e(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        mcp = StreamableMcpServer(cortex=aka)
        # Strict 6 MCP Super-Tools invariant!
        code, tools_res, _ = mcp.handle_post(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode())
        assert code == 200 and len(tools_res["result"]["tools"]) == 6

        st = mcp.call_tool("chimera_hive_cortex", {"action": "autonomy_status"})
        assert st["ok"] is True and st["schema"] == "chimera.autonomy_ladder.v1"

        cf = mcp.call_tool("chimera_hive_cortex", {"action": "cognitive_frame", "op": "create", "goal": "ship v42", "repo": str(tmp_path)})
        assert cf["ok"] is True and cf["handoff_bytes"] <= 120
    finally:
        aka.close()

    cfg = OpsConfig(
        role="server", node_name="s11-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[str(tmp_path)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        ast_res = json.loads(op.open(f"{base}/v1/autonomy/status", timeout=5).read())
        assert ast_res["ok"] is True and "t2_tquota_switchboard" in ast_res

        req_esc = urllib.request.Request(
            f"{base}/v1/autonomy/escalate",
            data=json.dumps({"kind": "reflex", "macro_name": "repo_health_and_ssd_audit", "repo": str(tmp_path)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        esc = json.loads(op.open(req_esc, timeout=5).read())
        assert esc["ok"] is True and esc["resolved_at"] == "T0"

        deck = json.loads(op.open(f"{base}/v1/autopoiesis/deck", timeout=5).read())
        assert deck["ok"] is True and "autonomy_ladder" in deck and deck["autonomy_ladder"]["t2_lanes"] == 4
    finally:
        d.close()
