"""Compare one- and four-round Gödel search under equal process CPU and RSS budgets."""

import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chimera_tp.platform.frontier import tala_godel


CPU_BUDGET_NS = 500_000_000
RSS_BUDGET_BYTES = 64 * 1024 * 1024
BRANCHES = 4
CANDIDATES_PER_SEARCH = 64


def peak_process_rss():
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def measure(rounds):
    """Only credit replay-verified results completed inside the CPU window."""
    peak_process_rss()  # Load accounting before timing. RSS includes the interpreter.
    completed = candidates = last_accepted_ns = 0
    best = None
    start = time.process_time_ns()
    while time.process_time_ns() - start < CPU_BUDGET_NS:
        result = tala_godel.search(rounds=rounds, branches=BRANCHES, trials=CANDIDATES_PER_SEARCH)
        if not tala_godel.verify(result):
            raise RuntimeError("rewrite receipt failed replay")
        elapsed_ns = time.process_time_ns() - start
        if elapsed_ns > CPU_BUDGET_NS:
            break
        completed += 1
        candidates += result["candidates"]
        last_accepted_ns = elapsed_ns
        if best is None or result["work_after"] < best["work_after"]:
            best = result
    elapsed_ns = time.process_time_ns() - start
    peak_rss = peak_process_rss()
    if best is None or peak_rss > RSS_BUDGET_BYTES:
        raise RuntimeError(f"no admissible arm: {completed} on-time searches, {peak_rss} peak RSS bytes")
    return {
        "rounds": rounds,
        "completed_searches": completed,
        "candidate_evaluations": candidates,
        "last_accepted_cpu_ns": last_accepted_ns,
        "elapsed_cpu_ns": elapsed_ns,
        "peak_process_rss_bytes": peak_rss,
        "base_sha256": best["base_sha256"],
        "work_before": best["work_before"],
        "best_work_after": best["work_after"],
        "best_grid_points": best["grid_points"],
        "best_moves": best["moves"],
    }


def compare():
    arms = []
    for rounds in (1, 4, 4, 1):
        # Fresh interpreters give each arm its own working-set high-water mark.
        output = subprocess.check_output(
            [sys.executable, str(Path(__file__).resolve()), "--arm", str(rounds)],
            cwd=ROOT, text=True, timeout=60,
        )
        arms.append(json.loads(output))
    if len({arm["base_sha256"] for arm in arms}) != 1:
        raise RuntimeError("arms used different base expressions")
    single = [arm["best_work_after"] for arm in arms if arm["rounds"] == 1]
    multi = [arm["best_work_after"] for arm in arms if arm["rounds"] == 4]
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_budget_ns_per_arm": CPU_BUDGET_NS,
        "rss_budget_bytes_per_arm": RSS_BUDGET_BYTES,
        "branches": BRANCHES,
        "candidate_ceiling_per_search": CANDIDATES_PER_SEARCH,
        "arms": arms,
        "four_rounds_improve_in_both_orders": max(multi) < min(single),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--arm", type=int, choices=(1, 4), help=argparse.SUPPRESS)
    mode.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    measurement = measure(args.arm) if args.arm is not None else compare()
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as stream:
            json.dump(measurement, stream, indent=2, allow_nan=False)
            stream.write("\n")
    print(json.dumps(measurement, allow_nan=False))
