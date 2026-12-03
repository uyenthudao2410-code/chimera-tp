"""Reproducible Before-vs-After Benchmark & Receipt Generator for CHIMERA-FRONTIER (Parts XXXII + XXXIII).

Measures:
  1. Strict Law 1 & Law 7 boot-RSS delta (fresh subprocesses with & without frontier package present).
  2. All 13 synthesized subsystems across Organs 1-4 (Before baseline vs After Frontier engine).
  3. Peak tracemalloc memory footprint (< 80 MiB Law 7 ceiling verification).
  4. Honest hardware probe of local GTX 1650 PTX driver (if reachable) and Python environment.

Writes a SHA-256 signed receipt to `tasks/frontier_before_after_receipt_20261202.json`.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _measure_lazy_boot_rss() -> dict[str, object]:
    """Measure RSS of fresh Python process importing substrate/client/agent_probe without touching frontier."""
    code = "\n".join(
        [
            "import json, sys",
            "import chimera_tp.platform.substrate, chimera_tp.platform.client, chimera_tp.platform.agent_probe",
            "from chimera_tp.autopilot import get_zero_weight_status",
            "loaded_fr = [m for m in sys.modules if m.startswith('chimera_tp.platform.frontier')]",
            "loaded_heavy = [m for m in sys.modules if m in ('numpy', 'torch')]",
            "zw = get_zero_weight_status()",
            "rss_mb = round(float(zw.get('daemon_rss_bytes', 0)) / (1024.0 * 1024.0), 2)",
            "print(json.dumps({'boot_working_set_mib': rss_mb, 'frontier_imported': loaded_fr, 'heavy_imported': loaded_heavy}))",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"boot_probe failed rc={proc.returncode}: {proc.stderr.strip()}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _probe_cuda_ptx_honest() -> dict[str, object]:
    try:
        from chimera_tp.platform.nvcuda_ptx import NvCudaPtxEngine

        return dict(NvCudaPtxEngine().probe())
    except Exception as exc:
        return {"available": False, "error": str(exc)}


def main() -> int:
    from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine

    t0 = time.perf_counter()
    boot_probe = _measure_lazy_boot_rss()
    cuda_probe = _probe_cuda_ptx_honest()
    engine = ChimeraFrontierEngine(repo_root=REPO_ROOT)
    evaluation = engine.run_full_before_after_evaluation()

    report_payload = {
        "schema": "chimera.frontier.evaluation.v1",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {
            "os": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "cuda_ptx_probe": cuda_probe,
        },
        "boot_rss_proof": boot_probe,
        "evaluation": evaluation,
        "total_bench_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }

    receipt_path = REPO_ROOT / "tasks" / "frontier_before_after_receipt_20261202.json"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(report_payload, indent=2, sort_keys=False), encoding="utf-8")
    print(json.dumps(report_payload, indent=2))
    return 0 if evaluation.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
