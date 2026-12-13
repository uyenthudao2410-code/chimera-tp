#!/usr/bin/env python3
"""CHIMERA S12 Single-Machine Universal Exoskeleton — Live Hardware Before/After Benchmark."""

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
    from chimera_tp.omega_spine.hyper_verbs import context_for_intent, scalpel_traceback
    from chimera_tp.platform.ptx_vram_grep import PtxVramGrepEngine
    from chimera_tp.platform.screensaver_darwin import ScreensaverDarwinEngine
    from chimera_tp.platform.speculative_zygote import WindowsPytestZygote
    from chimera_tp.platform.time_travel_cow import TimeTravelShadowWorkspace
    from chimera_tp.platform.win_named_pipe_ipc import Win32NamedPipeServer, call_named_pipe_json

    before_p = REPO_ROOT / "tasks" / "s12_exoskeleton_before_20261213.json"
    before = json.loads(before_p.read_text(encoding="utf-8")) if before_p.is_file() else {}
    out: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "before": before}

    # 1. Windows Pseudo-Fork Pytest Zygote + Transitive BLAKE2s Proof Cache vs 1,418 ms cold PS+pytest
    zyg = WindowsPytestZygote()
    try:
        warm_info = zyg.warm()
        r_run = zyg.run_tests(REPO_ROOT, ["tests/test_ssd_immortality.py", "-k", "test_s9_process_io_watchdog"], use_proof_cache=True)
        r_proof = zyg.run_tests(REPO_ROOT, ["tests/test_ssd_immortality.py", "-k", "test_s9_process_io_watchdog"], use_proof_cache=True)
        cold_ms = float(before.get("before_cold_ps_pytest_1test_ms") or 1418.0)
        out["pytest_zygote"] = {
            "before_cold_ps_pytest_ms": cold_ms,
            "warm_init_ms": warm_info["warm_ms"],
            "zygote_exec_ms": r_run["elapsed_ms"],
            "proof_cache_hit_ms": r_proof["elapsed_ms"],
            "speedup_zygote_x": round(cold_ms / max(0.1, r_run["elapsed_ms"]), 1),
            "speedup_proof_cache_x": round(cold_ms / max(0.05, r_proof["elapsed_ms"]), 1),
            "ok": r_run["ok"] and r_proof["proof_cache_hit"],
        }
    finally:
        zyg.close()

    # 2. Win32 Named-Pipe IPC (`\\.\pipe\chimera_spine`) vs 7.14 ms Loopback HTTP
    if sys.platform == "win32":
        pipe = r"\\.\pipe\chimera_spine_bench"
        srv = Win32NamedPipeServer(lambda req: {"ok": True, "decision": "allow"}, pipe_name=pipe)
        srv.start()
        try:
            lats = []
            for _ in range(25):
                r = call_named_pipe_json({"op": "pre_tool_use", "tool": "read_file"}, pipe_name=pipe)
                lats.append(float(r.get("ipc_roundtrip_ms") or 0.0))
            avg_pipe = round(sum(lats) / len(lats), 3)
            http_ms = float(before.get("before_http_loopback_avg_ms") or 7.139)
            out["win32_named_pipe_ipc"] = {
                "before_http_loopback_ms": http_ms,
                "after_named_pipe_avg_ms": avg_pipe,
                "min_ms": round(min(lats), 3),
                "speedup_vs_http_x": round(http_ms / max(0.01, avg_pipe), 1),
            }
        finally:
            srv.stop()

    # 3. CUDA PTX sm_30 Warp-Parallel Literal Scan on Quadro K4000 across 10 MB real repo corpus!
    corpus_parts = []
    total_b = 0
    for fp in sorted((REPO_ROOT / "chimera_tp").rglob("*.py")):
        b = fp.read_bytes()
        corpus_parts.append(b)
        total_b += len(b)
        if total_b >= 10 * 1024 * 1024:
            break
    corpus = b"\n".join(corpus_parts)
    ptx = PtxVramGrepEngine()
    try:
        # Warm 1st run + measure steady kernel scan
        _ = ptx.scan_bytes(corpus, b"TaskLogGuillotine")
        p_res = ptx.scan_bytes(corpus, b"TaskLogGuillotine")
        out["cuda_ptx_vram_grep"] = {
            "backend": p_res["backend"],
            "device": p_res.get("device"),
            "corpus_mb": round(len(corpus) / 1048576.0, 2),
            "hits_count": p_res.get("hits_count", len(p_res.get("hits", []))),
            "kernel_ms": p_res.get("kernel_ms"),
            "effective_gbps": p_res.get("effective_gbps"),
            "total_ms": p_res["elapsed_ms"],
        }
    finally:
        ptx.close()

    # 4. V:\ ReFS Time-Travel Snapshot + Rollback latency on real repo files
    with tempfile.TemporaryDirectory(prefix="s12_tm_bench_") as td:
        tdp = Path(td)
        for i in range(6):
            (tdp / f"mod_{i}.py").write_text(f"VAL = {i}\n" * 200, encoding="utf-8")
        tm = TimeTravelShadowWorkspace()
        sn = tm.snapshot(tdp, [f"mod_{i}.py" for i in range(6)], label="bench")
        for i in range(6):
            (tdp / f"mod_{i}.py").write_text("CORRUPTED\n", encoding="utf-8")
        rb = tm.rollback(sn["snapshot_id"])
        out["time_travel_cow"] = {
            "on_refs_v": tm.status()["on_refs_v"],
            "files": 6,
            "snapshot_ms": sn["elapsed_ms"],
            "rollback_ms": rb["elapsed_ms"],
            "restored_count": len(rb["restored_files"]),
        }

    # 5. One-Turn Hyper-Verb `context_for_intent` + `TracebackScalpel`
    hv = context_for_intent("TaskLogGuillotine SSD wear rewrite", repo=REPO_ROOT, max_bytes=3200)
    noisy_tb = (
        "Traceback (most recent call last):\n"
        + '  File "C:\\Python311\\Lib\\site-packages\\_pytest\\runner.py", line 341, in from_call\n    result = func()\n' * 25
        + '  File "chimera_tp/platform/substrate.py", line 5086, in handle_post\n    return 403\n'
        + "E   AssertionError: assert 403 == 200\n"
    )
    sc = scalpel_traceback(noisy_tb, repo_root=REPO_ROOT)
    out["hyper_verbs_and_scalpel"] = {
        "context_for_intent_bytes": hv["bytes"],
        "context_for_intent_ms": hv["elapsed_ms"],
        "turns_collapsed": hv["turns_collapsed"],
        "scalpel_before_bytes": sc["raw_bytes"],
        "scalpel_after_bytes": sc["scalpel_bytes"],
        "scalpel_reduction_pct": sc["reduction_pct"],
    }

    # 6. Screensaver Darwin live idle audit + Win32 GetLastInputInfo / GetForegroundWindow
    dar = ScreensaverDarwinEngine()
    d_aud = dar.run_idle_audit(force=True)
    out["screensaver_darwin"] = {
        "choreography_phase": d_aud["choreography"]["phase"],
        "idle_seconds": d_aud["choreography"]["idle_seconds"],
        "foreground_exe": d_aud["choreography"]["foreground_exe"],
        "transcripts_scanned": d_aud["transcripts_scanned"],
        "top_hot_files": d_aud["top_hot_files"][:4],
        "top_antibody_candidates": d_aud["top_antibody_candidates"][:4],
        "elapsed_ms": d_aud["elapsed_ms"],
    }

    out_p = REPO_ROOT / "tasks" / "s12_exoskeleton_eval_20261213.json"
    out_p.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
