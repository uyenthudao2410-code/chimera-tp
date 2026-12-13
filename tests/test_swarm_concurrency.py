"""Verification tests for CHIMERA S5: Multi-Agent Swarm Concurrency Engine (6 breakthroughs)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s5_1_refs_block_clone_and_ast_three_way_merge(tmp_path: Path) -> None:
    from chimera_tp.platform.swarm_concurrency import RefsBlockCloneSwarm, ast_three_way_merge, refs_block_clone_file

    # AST 3-way semantic merge: 2 agents edit DIFFERENT functions in the same Python file
    base = (
        "import math\n\n"
        "def alpha(x):\n"
        "    return x + 1\n\n"
        "def beta(y):\n"
        "    return y * 2\n"
    )
    branch_a = base.replace("return x + 1", "return x + 10")
    branch_b = base.replace("return y * 2", "return y * 20")
    merged = ast_three_way_merge(base, branch_a, branch_b)
    assert merged["ok"] is True
    assert merged["strategy"] == "ast_symbol_3way"
    assert "return x + 10" in merged["merged"]
    assert "return y * 20" in merged["merged"]
    assert merged["conflicts"] == []

    # Same-symbol conflict detection
    branch_c = base.replace("return x + 1", "return x + 99")
    conf = ast_three_way_merge(base, branch_a, branch_c)
    assert conf["ok"] is False
    assert "alpha" in conf["conflicts"]

    # Real ReFS Block-Clone live test on V:\ if ReFS Dev Drive is mounted!
    if os.name == "nt" and Path("V:\\").is_dir():
        sw = RefsBlockCloneSwarm(swarm_root=Path("V:\\.chimera-swarm-test"))
        try:
            src_dir = tmp_path / "mini_repo"
            src_dir.mkdir()
            (src_dir / "big.bin").write_bytes(b"CHIMERA_REFS_COW_" * 4096)  # ~69 KB
            (src_dir / "app.py").write_text(base, encoding="utf-8")
            seed = sw.seed_base(src_dir)
            assert seed["ok"] is True
            cl = sw.spawn_agent_worktree(seed["base_dir"], "agent_test_1")
            assert cl["ok"] is True
            wt = Path(cl["worktree"])
            assert (wt / "big.bin").read_bytes() == (src_dir / "big.bin").read_bytes()
            if sw.is_refs:
                assert cl["refs_cow_files"] == 2
                assert cl["physical_bytes_added"] == 0
                # Verify true Copy-on-Write isolation: mutating clone NEVER mutates base!
                (wt / "app.py").write_text("# modified in clone\n", encoding="utf-8")
                assert (Path(seed["base_dir"]) / "app.py").read_text(encoding="utf-8") == base
            sw.cleanup_worktree(wt)
        finally:
            sw.cleanup_worktree(Path("V:\\.chimera-swarm-test\\_base"))
            import shutil
            shutil.rmtree(Path("V:\\.chimera-swarm-test"), ignore_errors=True)


def test_s5_2_swarm_build_barrier_coalesces_12_concurrent_agents() -> None:
    from chimera_tp.platform.swarm_concurrency import SwarmBuildBarrier

    barrier = SwarmBuildBarrier(window_ms=80.0)
    exec_count = 0
    exec_lock = threading.Lock()

    def _heavy_compiler() -> dict:
        nonlocal exec_count
        time.sleep(0.05)
        with exec_lock:
            exec_count += 1
        return {
            "ok": True,
            "diagnostics": [
                "chimera_tp/a.py:10: warning unused",
                "chimera_tp/b.py:22: warning unused",
            ],
        }

    def _agent_call(i: int) -> dict:
        return barrier.run_coalesced(
            batch_key="repo:fp1234",
            agent_id=f"agent-{i}",
            touched_files=[f"chimera_tp/{'a' if i % 2 == 0 else 'b'}.py"],
            runner=_heavy_compiler,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        results = list(ex.map(_agent_call, range(12)))

    assert len(results) == 12
    assert exec_count == 1, f"Expected exactly 1 coalesced compile, got {exec_count}"
    assert all(r["ok"] is True for r in results)
    assert all(len(r["agent_diagnostics"]) == 1 for r in results)
    assert barrier.stats()["coalesce_ratio_x"] == 12.0


def test_s5_3_canonical_prefix_converger_hits_across_10_agents() -> None:
    from chimera_tp.platform.swarm_concurrency import CanonicalPrefixConverger

    conv = CanonicalPrefixConverger()
    base_rules = "You are a coding agent.\nRepo: chimera-tp\n" + ("Rule line.\n" * 60)
    roots = set()
    hits = 0
    for i in range(10):
        msgs = [
            {
                "role": "system",
                "content": f"{base_rules}\ncurrent_time: 2026-12-13T20:55:{i:02d}+07:00\nagent_id: subagent-{i}\n",
            },
            {"role": "user", "content": f"Fix task #{i}"},
        ]
        res = conv.converge(msgs, swarm_group="chimera-tp")
        roots.add(res["prefix_root"])
        if res["kv_cache_hit"]:
            hits += 1
        # Volatile metadata preserved in user tail, removed from system prefix
        assert "agent_id:" not in res["messages"][0]["content"]
        assert "[swarm_meta]" in res["messages"][1]["content"]

    assert len(roots) == 1
    assert hits == 9
    assert conv.stats()["kv_hit_rate_pct"] == 90.0


def test_s5_4_symbol_micro_lease_coexists_in_same_file_and_blocks_overlap(tmp_path: Path) -> None:
    from chimera_tp.platform.swarm_concurrency import SymbolMicroLeaseRegistry

    reg = SymbolMicroLeaseRegistry(default_ttl_s=30.0)
    r1 = reg.acquire_symbol(agent_id="a1", repo=str(tmp_path), rel_path="substrate.py", symbol="handle_get", start_line=100, end_line=150)
    assert r1["ok"] is True and r1["decision"] == "allow"

    # Sibling edits DIFFERENT symbol in SAME file -> allowed!
    r2 = reg.acquire_symbol(agent_id="a2", repo=str(tmp_path), rel_path="substrate.py", symbol="handle_post", start_line=300, end_line=360)
    assert r2["ok"] is True and r2["decision"] == "allow"
    assert r2["coexisting_siblings_in_file"] == 1

    # Third agent tries overlapping symbol -> warn_redirect!
    r3 = reg.acquire_symbol(agent_id="a3", repo=str(tmp_path), rel_path="substrate.py", symbol="handle_get", start_line=120, end_line=140)
    assert r3["ok"] is False and r3["decision"] == "warn_redirect"
    assert r3["conflict_with"] == "a1"

    # a1 finishes & broadcasts delta -> a2 drains it, a1 does not see its own delta
    reg.release_and_broadcast_delta(agent_id="a1", repo=str(tmp_path), rel_path="substrate.py", symbol="handle_get", delta_summary="Added SWR cache")
    d2 = reg.drain_sibling_deltas(agent_id="a2", repo=str(tmp_path), rel_path="substrate.py")
    assert len(d2) == 1 and "SWR cache" in d2[0]["summary"]
    assert reg.drain_sibling_deltas(agent_id="a2", repo=str(tmp_path), rel_path="substrate.py") == []


def test_s5_5_cross_session_epoch_cache_singleflight_and_targeted_invalidation() -> None:
    from chimera_tp.platform.swarm_concurrency import CrossSessionEpochCache

    cache = CrossSessionEpochCache()
    calls = 0
    lock = threading.Lock()

    def _compute() -> dict:
        nonlocal calls
        time.sleep(0.04)
        with lock:
            calls += 1
        return {"symbols": ["A", "B", "C"]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        res = list(ex.map(lambda _: cache.run_or_join(key="outline:foo.py", deps_files=["foo.py"], compute_fn=_compute), range(16)))

    assert calls == 1
    assert all(v == {"symbols": ["A", "B", "C"]} for v, _ in res)
    # Unrelated file invalidation preserves foo.py cache
    assert cache.invalidate_file("bar.py") == 0
    _, mode = cache.run_or_join(key="outline:foo.py", deps_files=["foo.py"], compute_fn=_compute)
    assert mode == "cache_hit"
    # Targeted invalidation evicts foo.py
    assert cache.invalidate_file("foo.py") == 1


def test_s5_6_commit_thermostat_and_http_e2e(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.platform.swarm_concurrency import CommitThermostatRouter

    th = CommitThermostatRouter()
    r_green = th.evaluate_route(workload="python_test", active_agents=1, commit_override_pct=52.0)
    assert r_green["posture"] == "GREEN" and r_green["target"] == "local_warm_pool"

    r_amber_br = th.evaluate_route(workload="browser", active_agents=2, commit_override_pct=76.0)
    assert r_amber_br["posture"] == "AMBER" and r_amber_br["target"].startswith("svhome_browser_grid@")

    r_red_search = th.evaluate_route(workload="code_search", active_agents=6, commit_override_pct=88.0)
    assert r_red_search["posture"] == "RED" and r_red_search["target"] == "k4000_vram_index"

    r_red_comp = th.evaluate_route(workload="heavy_compile", active_agents=4, commit_override_pct=89.0)
    assert r_red_comp["backpressure_ms"] > 0

    # Loopback HTTP E2E for /v1/turbo/swarm/*
    cfg = OpsConfig(
        role="server", node_name="s5-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[str(tmp_path)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/v1/turbo/swarm/status", timeout=5) as resp:
            st = json.loads(resp.read().decode("utf-8"))
        assert st["ok"] is True and "refs_swarm" in st and "thermostat" in st

        req = urllib.request.Request(
            f"{base}/v1/turbo/swarm/route",
            data=json.dumps({"workload": "browser", "active_agents": 4, "commit_override_pct": 85.0}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=5) as resp:
            rt = json.loads(resp.read().decode("utf-8"))
        assert rt["ok"] is True and rt["target"].startswith("svhome_browser_grid@")
    finally:
        d.close()
