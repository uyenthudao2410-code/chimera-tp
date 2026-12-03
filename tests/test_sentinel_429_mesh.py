from __future__ import annotations

import json
from pathlib import Path

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.sentinel_mesh import SentinelMeshStore
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


def test_sentinel_mesh_sync_recall_gate_and_build_drift_decay(tmp_path: Path) -> None:
    store = SentinelMeshStore(db_path=tmp_path / "sentinel_mesh.sqlite")
    try:
        res1 = store.sync_from_node(
            source_node="win-desktop-relay",
            model_build_tag="gemini-4-carbon|agy/2.0.1",
            antibodies=[
                {
                    "id": "ab_good_skill",
                    "targetBlockId": "skill:loki-mode",
                    "surface": "system_skill_frontmatter",
                    "recallScore": 0.95,
                    "appliedRules": ["ab_builtin_claude_code"],
                    "evidence": "200_ok_after_self_heal",
                    "modelBuildTag": "gemini-4-carbon|agy/2.0.1",
                },
                {
                    # Must be rejected by >= 0.90 (18/20) recall gate!
                    "id": "ab_bad_low_recall",
                    "targetBlockId": "skill:broken",
                    "surface": "system_skill_frontmatter",
                    "recallScore": 0.55,
                    "evidence": "rejected",
                },
            ],
            metrics={
                "bare429Observed": 10,
                "payloadFaultStaticCount": 7,
                "payloadFaultTailCount": 2,
                "payloadFaultConfirmedCrossAccount": 1,
                "wastedCooldownsRescinded": 3,
                "warmCacheBreaksPrevented": 4,
            },
            replicate_to_peers=False,
        )
        assert res1["ok"] is True
        assert res1["upserted"] == 1
        assert res1["total_active"] == 1
        assert res1["effortMutationAllowed"] is False
        assert res1["cacheBreakOnHealRatePct"] == 0.0

        st = store.status()
        assert st["active_antibodies_count"] == 1
        assert st["mesh_kpis"]["payload_fault_rate_pct"] == 100.0
        assert st["mesh_kpis"]["wasted_cooldowns_rescinded"] == 3
        assert st["mesh_kpis"]["warm_cache_breaks_prevented"] == 4
        assert st["mesh_kpis"]["effort_mutation_allowed"] is False

        # Upstream build drift expires stale model-pinned antibodies automatically!
        res2 = store.sync_from_node(
            source_node="svhome-relay",
            model_build_tag="gemini-4-carbon-next|agy/2.1.0",
            antibodies=[],
            metrics={"bare429Observed": 2, "payloadFaultStaticCount": 2},
            replicate_to_peers=False,
        )
        assert res2["expired_by_drift"] == 1
        assert res2["total_active"] == 0
        st2 = store.status()
        assert st2["active_antibodies_count"] == 0
        assert st2["expired_antibodies_count"] == 1
        assert len(st2["nodes"]) == 2
    finally:
        store.close()


def test_mcp_6_supertools_and_sentinel_hive_cortex_actions(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CHIMERA_HOME", str(tmp_path))
    import chimera_tp.omega_spine.sentinel_mesh as sm_mod

    sm_mod._SENTINEL_SINGLETON = None
    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        mcp = StreamableMcpServer(cortex=aka)
        code_list, res_list, _ = mcp.handle_post(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
        )
        assert code_list == 200
        tools = res_list["result"]["tools"]
        assert len(tools) == 6

        code_sync, res_sync, _ = mcp.handle_post(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "chimera_hive_cortex",
                        "arguments": {
                            "action": "sentinel_sync",
                            "repo": str(tmp_path),
                            "caller_source": "test-node",
                            "model": "gemini-4-carbon|agy/2.0.1",
                        },
                    },
                }
            ).encode("utf-8")
        )
        assert code_sync == 200
        sc_sync = res_sync["result"]["structuredContent"]
        assert sc_sync["ok"] is True
        assert sc_sync["effortMutationAllowed"] is False

        code_st, res_st, _ = mcp.handle_post(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "chimera_hive_cortex",
                        "arguments": {"action": "sentinel_status", "repo": str(tmp_path)},
                    },
                }
            ).encode("utf-8")
        )
        assert code_st == 200
        sc_st = res_st["result"]["structuredContent"]
        assert sc_st["ok"] is True
        assert sc_st["mesh_kpis"]["cache_break_on_heal_rate_pct"] == 0.0
    finally:
        if sm_mod._SENTINEL_SINGLETON is not None:
            sm_mod._SENTINEL_SINGLETON.close()
            sm_mod._SENTINEL_SINGLETON = None
        aka.close()
