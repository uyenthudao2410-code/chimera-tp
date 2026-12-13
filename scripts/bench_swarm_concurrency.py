#!/usr/bin/env python3
"""CHIMERA S5 Live Stress Benchmark: 12 Concurrent Coding Agents (Before vs After).

Measures real wall-clock time, physical disk bytes, redundant executions, KV-Cache prefix
hit rates, symbol conflict prevention, and ReFS FSCTL_DUPLICATE_EXTENTS_TO_FILE CoW cloning
directly on DaoChienThang (`V:\\` ReFS Dev Drive + Quadro K4000 + svhome LAN).
Writes receipt to `tasks/swarm_concurrency_eval_20261213.json`.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def run_benchmark(num_agents: int = 12) -> dict:
    from chimera_tp.platform.swarm_concurrency import (
        CanonicalPrefixConverger,
        CommitThermostatRouter,
        CrossSessionEpochCache,
        RefsBlockCloneSwarm,
        SwarmBuildBarrier,
        SymbolMicroLeaseRegistry,
        ast_three_way_merge,
    )

    out: dict = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "num_agents": num_agents,
        "benchmarks": {},
    }

    # --- 1. ReFS Block-Clone Zero-Copy Worktree Swarm (8 agents x ~31 files / 1.8 MB = ~14.5 MB virtual) ---
    n_wt = 8
    src_subset = REPO_ROOT / "chimera_tp" / "omega_spine"
    # BEFORE: naive full copy x 8 agents on NTFS temp
    t0 = time.perf_counter()
    ntfs_bytes = 0
    with tempfile.TemporaryDirectory() as td:
        for i in range(n_wt):
            dst = Path(td) / f"wt_{i}"
            dst.mkdir()
            for fp in src_subset.glob("*.py"):
                shutil.copy2(fp, dst / fp.name)
                ntfs_bytes += fp.stat().st_size
    before_wt_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    # AFTER: ReFS V:\ FSCTL_DUPLICATE_EXTENTS_TO_FILE CoW clone x 8 agents
    sw_root = Path("V:\\.chimera-swarm-bench") if Path("V:\\").is_dir() else (Path(tempfile.gettempdir()) / ".chimera-swarm-bench")
    sw = RefsBlockCloneSwarm(swarm_root=sw_root)
    try:
        seed = sw.seed_base(src_subset, max_files=200)
        t0 = time.perf_counter()
        clones = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=n_wt) as ex:
            clones = list(ex.map(lambda i: sw.spawn_agent_worktree(seed["base_dir"], f"agent_{i}"), range(n_wt)))
        after_wt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        cow_files_total = sum(c["refs_cow_files"] for c in clones)
        virt_mb_total = round(sum(c["virtual_mb"] for c in clones), 2)
        phys_bytes_total = sum(c["physical_bytes_added"] for c in clones)
        for c in clones:
            sw.cleanup_worktree(c["worktree"])
    finally:
        shutil.rmtree(sw_root, ignore_errors=True)

    out["benchmarks"]["1_refs_cow_worktrees"] = {
        "agents": n_wt,
        "fs": sw.fs_name,
        "is_refs": sw.is_refs,
        "before_ntfs_copy_ms": before_wt_ms,
        "before_physical_mb": round(ntfs_bytes / 1048576.0, 2),
        "after_refs_cow_ms": after_wt_ms,
        "after_virtual_mb": virt_mb_total,
        "after_physical_mb_added": round(phys_bytes_total / 1048576.0, 2),
        "refs_cow_files_cloned": cow_files_total,
        "speedup_x": round(before_wt_ms / max(0.1, after_wt_ms), 2),
    }

    # --- 2. Swarm Build-Barrier (12 agents trigger build/test simultaneously; each compile ~180 ms) ---
    def _sim_compile() -> dict:
        time.sleep(0.18)
        return {"ok": True, "diagnostics": [f"mod_{k}.py:12: warn" for k in range(num_agents)]}

    # BEFORE: serialized / contended 12 builds (e.g. target/.cargo-lock or 12 redundant runs)
    t0 = time.perf_counter()
    before_runs = 0
    for _ in range(num_agents):
        _sim_compile()
        before_runs += 1
    before_build_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    # AFTER: SwarmBuildBarrier coalesces all 12 into 1 execution
    barrier = SwarmBuildBarrier(window_ms=80.0)
    after_runs = 0
    run_lk = threading.Lock()
    def _counted_compile() -> dict:
        nonlocal after_runs
        r = _sim_compile()
        with run_lk:
            after_runs += 1
        return r

    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=num_agents) as ex:
        b_res = list(ex.map(lambda i: barrier.run_coalesced(batch_key="repo:e1", agent_id=f"a{i}", touched_files=[f"mod_{i}.py"], runner=_counted_compile), range(num_agents)))
    after_build_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    out["benchmarks"]["2_swarm_build_barrier"] = {
        "agents": num_agents,
        "before_executions": before_runs,
        "before_wall_ms": before_build_ms,
        "after_executions": after_runs,
        "after_wall_ms": after_build_ms,
        "speedup_x": round(before_build_ms / max(0.1, after_build_ms), 1),
        "all_received_filtered_diags": all(len(r.get("agent_diagnostics", [])) == 1 for r in b_res),
    }

    # --- 3. Canonical Swarm KV-Prefix Convergence (12 agents with timestamps/agent_ids in system prompt) ---
    conv = CanonicalPrefixConverger()
    shared_sys = "CHIMERA Omega-Spine Rules\n" + ("Repository symbol map entry.\n" * 400)  # ~10.8 KB (~2700 tok)
    raw_hashes = set()
    conv_hashes = set()
    for i in range(num_agents):
        raw_sys = f"{shared_sys}\ncurrent_time: 2026-12-13T20:56:{i:02d}+07:00\nagent_id: worker-{i}\n"
        raw_hashes.add(hash(raw_sys))
        cv = conv.converge([{"role": "system", "content": raw_sys}, {"role": "user", "content": f"task {i}"}], swarm_group="chimera-tp")
        conv_hashes.add(cv["prefix_root"])
    out["benchmarks"]["3_kv_prefix_convergence"] = {
        "agents": num_agents,
        "before_unique_prefixes": len(raw_hashes),
        "before_kv_hit_pct": 0.0,
        "after_unique_prefixes": len(conv_hashes),
        "after_kv_hit_pct": conv.stats()["kv_hit_rate_pct"],
        "est_prefill_tokens_saved": conv.stats()["estimated_prefill_tokens_saved"],
    }

    # --- 4. Symbol-Level Micro-Lease + AST 3-Way Merge (12 agents touching same 6k-line file) ---
    reg = SymbolMicroLeaseRegistry()
    allowed_same_file = 0
    conflicts_caught = 0
    for i in range(10):
        r = reg.acquire_symbol(agent_id=f"a{i}", repo=str(REPO_ROOT), rel_path="substrate.py", symbol=f"route_{i}", start_line=i*100+1, end_line=i*100+50)
        if r["ok"]:
            allowed_same_file += 1
    for i in range(2):
        r = reg.acquire_symbol(agent_id=f"dup_{i}", repo=str(REPO_ROOT), rel_path="substrate.py", symbol="route_0", start_line=10, end_line=40)
        if r["decision"] == "warn_redirect":
            conflicts_caught += 1
    out["benchmarks"]["4_symbol_micro_lease"] = {
        "before_whole_file_lock_parallelism": 1,
        "after_same_file_symbol_parallelism": allowed_same_file,
        "overlap_conflicts_prevented_pre_edit": conflicts_caught,
    }

    # --- 5. Cross-Session Epoch Singleflight Read-Plane (16 concurrent scans of omega_spine/*.py) ---
    n_read = 16
    def _scan_disk() -> int:
        hits = 0
        for fp in src_subset.glob("*.py"):
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            hits += txt.count("def ")
        return hits

    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=n_read) as ex:
        list(ex.map(lambda _: _scan_disk(), range(n_read)))
    before_read_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    ec = CrossSessionEpochCache()
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=n_read) as ex:
        r_ec = list(ex.map(lambda _: ec.run_or_join(key="scan:omega_spine", deps_files=["omega_spine"], compute_fn=_scan_disk), range(n_read)))
    after_read_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    out["benchmarks"]["5_cross_session_epoch_cache"] = {
        "concurrent_agents": n_read,
        "before_disk_scans": n_read,
        "before_wall_ms": before_read_ms,
        "after_disk_scans": ec.stats()["executions"],
        "after_wall_ms": after_read_ms,
        "dedup_hit_pct": ec.stats()["dedup_hit_pct"],
        "speedup_x": round(before_read_ms / max(0.1, after_read_ms), 1),
    }

    # --- 6. Dynamic Commit-Thermostat Live Routing Decision Matrix ---
    th = CommitThermostatRouter()
    routes = {
        "live_browser_4agents": th.evaluate_route(workload="browser", active_agents=4),
        "live_pytest_4agents": th.evaluate_route(workload="python_test", active_agents=4),
        "live_search_8agents": th.evaluate_route(workload="code_search", active_agents=8),
        "red_compile_6agents": th.evaluate_route(workload="heavy_compile", active_agents=6, commit_override_pct=88.0),
    }
    out["benchmarks"]["6_commit_thermostat_routes"] = routes

    receipt = REPO_ROOT / "tasks" / "swarm_concurrency_eval_20261213.json"
    receipt.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    print(json.dumps(run_benchmark(12), indent=2))
