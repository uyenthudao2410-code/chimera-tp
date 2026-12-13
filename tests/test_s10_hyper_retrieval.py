"""Comprehensive verification tests for CHIMERA S10: Hyper-Retrieval Fabric (S10A + S10B + S10C)."""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s10a_diff_delta_read_and_windows_normcase(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.hyper_retrieval import DiffDeltaReadEngine, norm_win_key

    if os.name == "nt":
        assert norm_win_key(r"e:\Github\chimera-tp\foo.py") == norm_win_key(r"E:\github\chimera-tp\foo.py")

    eng = DiffDeltaReadEngine(min_slice_bytes=800)
    f = tmp_path / "big_module.py"
    lines = [f"def helper_{i}(x: int) -> int:\n    return x + {i}\n" for i in range(180)]
    old_txt = "".join(lines)
    f.write_text(old_txt, encoding="utf-8")

    ok = eng.record_snapshot("cid_test_delta", f, text=old_txt, start_line=1, end_line=len(old_txt.splitlines()))
    assert ok is True

    # Small 1-line edit inside a ~7 KB file -> unified diff must save > 85% bytes!
    lines[90] = "def helper_90(x: int) -> int:\n    return x * 9001  # edited\n"
    new_txt = "".join(lines)
    delta = eng.compute_delta("cid_test_delta", f, new_text=new_txt, start_line=1, end_line=len(new_txt.splitlines()), rel_path="big_module.py")
    assert delta is not None
    assert delta["delta_mode"] == "unified_diff"
    assert delta["hunks"] == 1
    assert delta["saved_pct"] >= 85.0
    assert "9001" in delta["content"]

    # Immediate identical re-read -> unchanged stub (-95%+)
    same = eng.compute_delta("cid_test_delta", f, new_text=new_txt, start_line=1, end_line=len(new_txt.splitlines()), rel_path="big_module.py")
    assert same is not None and same["delta_mode"] == "unchanged" and same["saved_pct"] >= 95.0


def test_s10a_sigil_wire_ast_skeleton_grep_fusion_and_json_query(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.hyper_retrieval import (
        build_ast_skeleton_focus,
        enrich_grep_slice_fusion,
        format_sigil_wire,
        query_json_path,
    )

    # 1. Sigil-Wire on realistic multi-hit batch
    batch = {
        "ok": True,
        "repo": "E:/Github/chimera-tp",
        "count": 1,
        "elapsed_ms": 4.2,
        "results": [{
            "index": 0,
            "op": "regex_search",
            "ok": True,
            "pattern": "read_dedup",
            "files_scanned": 30,
            "hit_count": 12,
            "hits": [
                {"file": "chimera_tp/omega_spine/hook_router.py", "line": 4200 + i, "text": f"self.read_dedup.check_item_{i}(cid, key)"}
                for i in range(12)
            ],
        }],
    }
    sig = format_sigil_wire(batch)
    assert sig["ok"] is True and sig["wire"] == "sigil"
    assert sig["saved_pct"] >= 45.0
    assert "@chimera_tp/omega_spine/hook_router.py" in sig["sigil"]

    # 2. AST-Skeleton + Surgical Zoom on real 6,700-line substrate.py
    sub = REPO_ROOT / "chimera_tp" / "platform" / "substrate.py"
    sk = build_ast_skeleton_focus(sub, rel_path="chimera_tp/platform/substrate.py", focus_symbols=["_is_trusted_operator_host"], max_bytes=6800)
    assert sk["ok"] is True
    assert sk["reduction_pct"] >= 95.0
    assert "SKELETON @" in sk["skeleton"]

    # 3. Speculative Grep-Slice Fusion
    sample_py = tmp_path / "demo.py"
    sample_py.write_text(
        "class Engine:\n"
        "    def run_pipeline(self, x):\n"
        "        a = x + 1\n"
        "        target_marker = a * 2\n"
        "        return target_marker\n",
        encoding="utf-8",
    )
    fused = enrich_grep_slice_fusion(
        tmp_path,
        {"ok": True, "hit_count": 1, "hits": [{"file": "demo.py", "line": 4, "text": "target_marker = a * 2"}]},
        context_lines=2,
    )
    assert fused["grep_slice_fused"] is True
    assert fused["hits"][0]["enclosing"].startswith("run_pipeline@L2")
    assert len(fused["hits"][0]["ctx"]) >= 3

    # 4. Structured JSONPath Query
    jf = tmp_path / "metrics.json"
    jf.write_text(json.dumps({"nodes": {"a": {"rss_mib": 41.2, "blob": "x" * 4000}, "b": {"rss_mib": 52.1, "blob": "y" * 4000}}}), encoding="utf-8")
    jq = query_json_path(jf, "nodes.*.rss_mib")
    assert jq["ok"] is True and jq["reduction_pct"] >= 95.0
    assert jq["value"] == {"a": 41.2, "b": 52.1}


def test_s10b_vram_live_twin_mount_o1_overlay_and_search(tmp_path: Path) -> None:
    from chimera_tp.platform.vram_live_twin import VramLiveTwin

    (tmp_path / "alpha.py").write_text("def alpha_fn():\n    return 'unique_alpha_token_123'\n", encoding="utf-8")
    (tmp_path / "beta.py").write_text("def beta_fn():\n    return 'beta_val'\n", encoding="utf-8")

    twin = VramLiveTwin()
    try:
        mnt = twin.mount(tmp_path, start_watcher=False)
        assert mnt["ok"] is True
        assert twin.is_mounted_for(tmp_path) is True

        files = twin.list_files()
        assert files == ["alpha.py", "beta.py"]
        assert "unique_alpha_token_123" in (twin.read_file_text("alpha.py") or "")

        sr = twin.search_literal("unique_alpha_token")
        assert sr is not None and sr["hit_count"] == 1 and sr["hits"][0]["file"] == "alpha.py"

        # O(1) dirty overlay update without full re-index
        (tmp_path / "alpha.py").write_text("def alpha_fn():\n    return 'fresh_edited_token_999'\n", encoding="utf-8")
        assert twin.notify_file_changed(tmp_path, "alpha.py") is True
        assert "fresh_edited_token_999" in (twin.read_file_text("alpha.py") or "")
        sr2 = twin.search_literal("fresh_edited_token_999")
        assert sr2 is not None and sr2["hit_count"] == 1
    finally:
        twin.close()


def test_s10c_l1_semantic_bilingual_callgraph_and_l2_fts5_bus(tmp_path: Path) -> None:
    from chimera_tp.platform.mesh_retrieval_fabric import L1SemanticCallgraphOracle, L2ImmortalBus

    # 1. L1 Semantic + Bilingual + 3-Hop Callgraph + BLAKE2s Delta Sync
    (tmp_path / "net_peer.py").write_text(
        "def replicate_via_ssh_loopback(peer):\n"
        "    '''Bypass Windows Firewall block on port 9780 when replicating release to win-desktop.'''\n"
        "    return push_payload(peer)\n\n"
        "def push_payload(peer):\n"
        "    return send_wire_http(peer)\n\n"
        "def send_wire_http(peer):\n"
        "    return True\n",
        encoding="utf-8",
    )
    (tmp_path / "math_util.py").write_text("def add_numbers(a, b):\n    return a + b\n", encoding="utf-8")

    l1 = L1SemanticCallgraphOracle()
    idx_res = l1.index_repo(tmp_path)
    assert idx_res["ok"] is True and idx_res["chunks_indexed"] >= 4

    # Vietnamese conceptual query must hit English firewall/replicate function on Turn 1!
    sem = l1.search("chặn tường lửa Windows Firewall đồng bộ win-desktop", top_k=3)
    assert sem["ok"] is True and sem["hit_count"] >= 1
    assert sem["hits"][0]["symbol"] == "replicate_via_ssh_loopback"

    cg = l1.callgraph_hops("replicate_via_ssh_loopback", hops=2)
    assert "push_payload" in cg["callees_by_hop"][0]
    assert "send_wire_http" in cg["callees_by_hop"][1]

    # Delta sync skips unchanged and updates modified
    d1 = l1.sync_delta([{"rel": "math_util.py", "text": "def add_numbers(a, b):\n    return a + b\n"}])
    assert d1["skipped_unchanged"] == 1 and d1["updated"] == 0
    d2 = l1.sync_delta([{"rel": "math_util.py", "text": "def multiply_matrix(a, b):\n    return a * b\n"}])
    assert d2["updated"] == 1

    # 2. L2 Immortal Bus (SQLite FTS5 episodic + dependency stubs + web doc cache)
    bus = L2ImmortalBus(db_path=tmp_path / "l2_test.sqlite")
    try:
        ing = bus.ingest_episodic([
            {"id": "c1", "kind": "phoenix_crystal", "source_node": "win-desktop", "title": "ssd_guillotine_fix", "body": "Antigravity task log full file rewrite wear capped at 5MB"},
        ])
        assert ing["ok"] is True and ing["ingested"] == 1
        st_idx = bus.index_dependency_stubs(["json", "pathlib"])
        assert st_idx["ok"] is True and st_idx["stubs_indexed"] >= 5

        q_res = bus.query("Antigravity rewrite wear", scope="episodic")
        assert q_res["ok"] is True and len(q_res["episodic"]) >= 1
        q_stub = bus.query("json loads", scope="stubs")
        assert q_stub["ok"] is True and len(q_stub["stubs"]) >= 1

        bus.put_web_doc("https://example.test/docs", title="Docs", distilled_text="FastAPI dependency injection guide")
        wh = bus.get_web_doc("https://example.test/docs")
        assert wh is not None and wh["cache_hit"] is True and "FastAPI" in wh["text"]
    finally:
        bus.close()


def test_s10_mcp_6tool_invariant_xray_ops_and_http_e2e(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    # Create sample repo for MCP tests
    repo = tmp_path / "repo"
    repo.mkdir()
    mod = repo / "engine.py"
    mod.write_text(
        "class CoreEngine:\n"
        "    def compute_score(self, x: int) -> int:\n"
        "        return x * 42\n\n"
        + "".join(f"def pad_{i}():\n    return {i}\n" for i in range(60)),
        encoding="utf-8",
    )
    (repo / "data.json").write_text(json.dumps({"meta": {"version": "v41", "ok": True}, "big": "z" * 3000}), encoding="utf-8")

    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        mcp = StreamableMcpServer(cortex=aka)
        # Strict 6 Super-Tools invariant!
        code, tools_res, _ = mcp.handle_post(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode())
        assert code == 200 and len(tools_res["result"]["tools"]) == 6

        # Test new xray ops + sigil wire
        res_sig = mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(repo),
                "wire": "sigil",
                "ops": [
                    {"op": "skeleton_focus", "path": "engine.py", "focus_symbols": ["compute_score"]},
                    {"op": "json_query", "path": "data.json", "query": "meta.version"},
                ],
            },
        )
        assert res_sig["ok"] is True and res_sig["wire"] == "sigil"
        assert "return x * 42" in res_sig["sigil"]
        assert "v41" in res_sig["sigil"]

        # Test semantic_search via xray_batch
        res_sem = mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(repo), "ops": [{"op": "semantic_search", "query": "compute score engine"}]},
        )
        assert res_sem["ok"] is True and res_sem["results"][0]["ok"] is True

        # Test retrieval_status via chimera_hive_cortex
        rst = mcp.call_tool("chimera_hive_cortex", {"action": "retrieval_status"})
        assert rst["ok"] is True and rst["schema"] == "chimera.hyper_retrieval_fabric.v1"
    finally:
        aka.close()

    # Live HTTP E2E: /v1/turbo/vram/status (NO LONGER 404!), /v1/retrieval/status, /v1/autopoiesis/deck
    cfg = OpsConfig(
        role="server", node_name="s10-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(repo)], search_roots=[str(repo)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        vr_st = json.loads(op.open(f"{base}/v1/turbo/vram/status", timeout=5).read())
        assert vr_st["ok"] is True and "backend" in vr_st

        ret_st = json.loads(op.open(f"{base}/v1/retrieval/status", timeout=5).read())
        assert ret_st["ok"] is True and "l0_vram_twin" in ret_st and "l1_semantic_oracle" in ret_st and "l2_immortal_bus" in ret_st

        deck = json.loads(op.open(f"{base}/v1/autopoiesis/deck", timeout=5).read())
        assert deck["ok"] is True and "retrieval_fabric" in deck and "l2_in_ram_shm" in deck["retrieval_fabric"]
    finally:
        d.close()
