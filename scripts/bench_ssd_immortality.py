#!/usr/bin/env python3
"""CHIMERA S9 SSD-Immortality Shield — Live Before/After Evaluation & Stress Benchmark."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def main() -> int:
    from chimera_tp.platform.ssd_immortality import (
        TaskLogGuillotine,
        get_ssd_immortality_hub,
    )

    hub = get_ssd_immortality_hub()

    # 1. Measure ProcessIoWatchdog zero-spawn latency & live Antigravity vs CHIMERA ratio
    io_samples = []
    for _ in range(3):
        io_samples.append(hub.watchdog.poll())
        time.sleep(0.05)
    io_latencies = [s["sample_elapsed_ms"] for s in io_samples]

    # 2. Simulate Antigravity O(N^2) 10 MiB runaway task-*.log -> measure Guillotine cap + latency
    with tempfile.TemporaryDirectory(prefix="chimera_s9_bench_") as td:
        tdp = Path(td)
        log_dir = tdp / "brain" / "sim_o_n2" / ".system_generated" / "tasks"
        log_dir.mkdir(parents=True)
        log_f = log_dir / "task-bench.log"
        # 10 MiB synthetic runaway log
        chunk = (b"INFO background dev server tick 1234567890 steady state ok\n" * 180000)
        raw_log = b"START_SENTINEL\n" + chunk + b"ERROR: simulated_db_timeout\nEND_SENTINEL\n"
        log_f.write_bytes(raw_log)
        before_log_bytes = log_f.stat().st_size

        # Theoretical O(N^2) rewrite cost over 600s (10 min at 1s full-file rewrite) if uncapped:
        # sum_{t=1..600} (before_log_bytes * t / 600) = ~300.5 * before_log_bytes
        uncapped_10m_rewrite_mb = round((300.5 * before_log_bytes) / 1048576.0, 2)

        g = TaskLogGuillotine(brain_root=tdp / "brain", snapshot_dir=tdp / "snaps", max_log_bytes=5 * 1024 * 1024)
        g_res = g.scan(apply=True)
        after_log_bytes = log_f.stat().st_size
        capped_10m_rewrite_mb = round((600 * after_log_bytes) / 1048576.0, 2)
        guillotine_reduction_pct = round((1.0 - (after_log_bytes / before_log_bytes)) * 100.0, 3)

    # 3. Benchmark chimera_ring_tee.py on ~10 MiB noisy child stdout
    ring_script = REPO_ROOT / "scripts" / "chimera_ring_tee.py"
    child_code = (
        "for i in range(160000):\n"
        "    if i in (1000, 80000, 159990):\n"
        "        print(f'ERROR: bench_err_{i}')\n"
        "    else:\n"
        "        print(f'INFO noisy_stream_line_{i:06d} abcdefghijklmnopqrstuvwxyz0123456789')\n"
    )
    t_rt0 = time.perf_counter()
    p_rt = subprocess.run(
        [sys.executable, str(ring_script), "--heartbeat-s", "2.0", "--max-ring-kb", "64", "--label", "bench10m", "--", sys.executable, "-c", child_code],
        capture_output=True,
        text=True,
        timeout=60,
    )
    rt_ms = round((time.perf_counter() - t_rt0) * 1000.0, 2)
    raw_stream_bytes = 160000 * 65  # ~10.4 MB
    capped_stream_bytes = len(p_rt.stdout.encode("utf-8"))
    ring_tee_reduction_pct = round((1.0 - (capped_stream_bytes / raw_stream_bytes)) * 100.0, 3)
    errors_preserved = all(f"bench_err_{k}" in p_rt.stdout for k in (1000, 80000, 159990))

    # 4. Live Wear Mirage audit AFTER migration
    mir_audit = hub.mirage.audit(include_chrome=True)
    live_status = hub.status(include_mirage=False, apply_guillotine=False)

    report = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "node": live_status["node"],
        "live_process_io": {
            "backend": io_samples[-1]["backend"],
            "avg_poll_ms": round(sum(io_latencies) / len(io_latencies), 3),
            "cumulative_mb": io_samples[-1]["cumulative_mb"],
            "efficiency_ratio_vs_agy": io_samples[-1]["efficiency_ratio_vs_agy"],
            "wear_posture": live_status["wear_posture"],
        },
        "guillotine_10mb_stress": {
            "before_bytes": before_log_bytes,
            "after_bytes": after_log_bytes,
            "size_reduction_pct": guillotine_reduction_pct,
            "scan_and_cap_ms": g_res["elapsed_ms"],
            "uncapped_10min_o_n2_writes_mb": uncapped_10m_rewrite_mb,
            "capped_10min_writes_mb": capped_10m_rewrite_mb,
            "ssd_write_savings_factor": round(uncapped_10m_rewrite_mb / max(capped_10m_rewrite_mb, 0.01), 1),
        },
        "ring_tee_10mb_stream": {
            "raw_est_bytes": raw_stream_bytes,
            "emitted_stdout_bytes": capped_stream_bytes,
            "reduction_pct": ring_tee_reduction_pct,
            "errors_preserved_100pct": errors_preserved,
            "elapsed_ms": rt_ms,
        },
        "wear_mirage_live": {
            "sink_root": mir_audit["sink_root"],
            "sink_free_gb": mir_audit["sink_free_gb"],
            "shielded_count": mir_audit["shielded_count"],
            "shielded_mb": mir_audit["shielded_mb"],
            "unshielded_count": mir_audit["unshielded_count"],
            "unshielded_mb": mir_audit["unshielded_mb"],
        },
        "disks_free_gb": live_status["disks_free_gb"],
    }

    out_path = REPO_ROOT / "tasks" / "ssd_immortality_eval_20261213.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
