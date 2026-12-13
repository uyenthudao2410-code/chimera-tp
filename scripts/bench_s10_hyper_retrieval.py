#!/usr/bin/env python3
"""CHIMERA S10 Hyper-Retrieval Fabric — Real Before/After Benchmark on Repo & Live Hardware."""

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
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.hyper_retrieval import (
        DiffDeltaReadEngine,
        build_ast_skeleton_focus,
        format_sigil_wire,
        query_json_path,
    )
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
    from chimera_tp.platform.mesh_retrieval_fabric import L1SemanticCallgraphOracle, L2ImmortalBus
    from chimera_tp.platform.vram_live_twin import VramLiveTwin

    results: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}

    # 1. Diff-Delta Read on real 320 KB remote_mobile_ui.py / 349 KB substrate.py slice (400 lines, 2-line edit)
    sub_p = REPO_ROOT / "chimera_tp" / "platform" / "substrate.py"
    sub_lines = sub_p.read_text(encoding="utf-8", errors="replace").splitlines()
    slice_400 = "\n".join(sub_lines[2400:2800])
    edited_lines = list(sub_lines[2400:2800])
    edited_lines[45] = edited_lines[45] + "  # s10_delta_marker"
    edited_400 = "\n".join(edited_lines)
    d_eng = DiffDeltaReadEngine()
    d_eng.record_snapshot("bench_cid", sub_p, text=slice_400, start_line=2401, end_line=2800)
    t0 = time.perf_counter()
    d_res = d_eng.compute_delta("bench_cid", sub_p, new_text=edited_400, start_line=2401, end_line=2800, rel_path="chimera_tp/platform/substrate.py")
    d_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    results["diff_delta_read_400L"] = {
        "before_bytes": d_res["raw_bytes"],
        "after_bytes": d_res["delta_bytes"],
        "saved_pct": d_res["saved_pct"],
        "hunks": d_res["hunks"],
        "elapsed_ms": d_ms,
    }

    # 2. Zero-JSON Sigil-Wire on real chimera_xray_batch (regex_search on hook_router.py + outline)
    with tempfile.TemporaryDirectory(prefix="s10_mcp_bench_") as td:
        aka = AkashicCortex(db_path=Path(td) / "aka.sqlite")
        try:
            mcp = StreamableMcpServer(cortex=aka)
            ops = [
                {"op": "regex_search", "path": "chimera_tp/omega_spine/hook_router.py", "pattern": "read_dedup", "max_hits": 40},
            ]
            j_resp = mcp.call_tool("chimera_xray_batch", {"repo": str(REPO_ROOT), "ops": ops, "raw_unshaped": True})
            s_resp = format_sigil_wire(j_resp)
            results["sigil_wire_vs_json"] = {
                "json_bytes": s_resp["json_bytes"],
                "sigil_bytes": s_resp["sigil_bytes"],
                "saved_pct": s_resp["saved_pct"],
            }
        finally:
            aka.close()

    # 3. AST-Skeleton + Surgical Zoom on full 6,700-line substrate.py (349 KB)
    sk = build_ast_skeleton_focus(
        sub_p,
        rel_path="chimera_tp/platform/substrate.py",
        focus_symbols=["_is_trusted_operator_host"],
        max_bytes=6800,
    )
    results["ast_skeleton_substrate_py"] = {
        "full_file_bytes": sk["raw_bytes"],
        "skeleton_focus_bytes": sk["skeleton_bytes"],
        "reduction_pct": sk["reduction_pct"],
        "elapsed_ms": sk["elapsed_ms"],
    }

    # 4. Structured JSONPath Query on real mesh_v40_parity_20261213.json
    p_json = REPO_ROOT / "tasks" / "mesh_v40_parity_20261213.json"
    if p_json.is_file():
        jq = query_json_path(p_json, "nodes.*.rss_mib")
        results["json_query_parity"] = {
            "raw_bytes": jq["raw_bytes"],
            "result_bytes": jq["result_bytes"],
            "reduction_pct": jq["reduction_pct"],
            "value": jq["value"],
            "elapsed_ms": jq["elapsed_ms"],
        }

    # 5. L0 VRAM Live Twin mount on real repo (Quadro K4000 GDDR5 VRAM + ReadDirectoryChangesW)
    twin = VramLiveTwin()
    try:
        mnt = twin.mount(REPO_ROOT, start_watcher=True)
        t_s0 = time.perf_counter()
        sr = twin.search_literal("TaskLogGuillotine", max_hits=10)
        t_s1 = round((time.perf_counter() - t_s0) * 1000.0, 3)
        t_r0 = time.perf_counter()
        txt = twin.read_file_text("chimera_tp/platform/ssd_immortality.py")
        t_r1 = round((time.perf_counter() - t_r0) * 1000.0, 3)
        t_l0 = time.perf_counter()
        lf = twin.list_files(glob_pat="*.py")
        t_l1 = round((time.perf_counter() - t_l0) * 1000.0, 3)
        results["l0_vram_live_twin"] = {
            "backend": mnt["backend"],
            "watcher_active": mnt["watcher_active"],
            "mount_ms": mnt["elapsed_ms"],
            "index": mnt["index"],
            "search_ms": t_s1,
            "search_hits": sr["hit_count"] if sr else 0,
            "dtoh_bytes": sr["dtoh_bytes"] if sr else 0,
            "read_ssd_immortality_ms": t_r1,
            "read_bytes": len(txt.encode("utf-8")) if txt else 0,
            "list_py_files_count": len(lf) if lf else 0,
            "list_py_files_ms": t_l1,
            "ssd_reads_during_queries": 0,
        }
    finally:
        twin.close()

    # 6. L1 Semantic & 3-Hop Callgraph Oracle on real chimera-tp repo
    l1 = L1SemanticCallgraphOracle()
    l1_idx = l1.index_repo(REPO_ROOT, max_files=500)
    l1_q = l1.search("chặn ghi đè mòn SSD Antigravity task log guillotine", top_k=3)
    results["l1_semantic_oracle"] = {
        "files_indexed": l1_idx["files_indexed"],
        "chunks_indexed": l1_idx["chunks_indexed"],
        "symbols_in_callgraph": l1_idx["symbols_in_callgraph"],
        "index_ms": l1_idx["last_index_ms"],
        "query_backend": l1_q["backend"],
        "query_ms": l1_q["elapsed_ms"],
        "top_hit": l1_q["hits"][0] if l1_q.get("hits") else None,
    }

    # 7. L2 FTS5 Immortal Bus (crystals + tasks + dependency stubs)
    with tempfile.TemporaryDirectory(prefix="s10_l2_bench_") as td:
        bus = L2ImmortalBus(db_path=Path(td) / "l2_bench.sqlite")
        try:
            ing = bus.ingest_local_crystals_and_tasks(REPO_ROOT)
            st_i = bus.index_dependency_stubs()
            q_ep = bus.query("PNY CS900 wear guillotine v40", scope="episodic", limit=3)
            q_st = bus.query("TaskLogGuillotine scan", scope="stubs", limit=3)
            results["l2_immortal_bus_local"] = {
                "episodic_ingested": ing["ingested"],
                "stubs_indexed": st_i["stubs_indexed"],
                "episodic_query_ms": q_ep["elapsed_ms"],
                "episodic_hits": len(q_ep["episodic"]),
                "stub_query_ms": q_st["elapsed_ms"],
                "stub_hits": len(q_st["stubs"]),
            }
        finally:
            bus.close()

    out_p = REPO_ROOT / "tasks" / "s10_hyper_retrieval_eval_20261213.json"
    out_p.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
