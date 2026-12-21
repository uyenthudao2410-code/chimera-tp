"""Check raw paired evidence independently of the benchmark driver's summary.

No shell commands, network, mutation of the input reports, or promotion of lab mode.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from pathlib import Path


def require(predicate, label):
    if not predicate:
        raise ValueError(label)


def sample_median_ci(data, resamples=5000):
    """Paired percentile bootstrap, diagnostic only for a changing shared host."""
    rng = random.Random(20261221)
    medians = sorted(statistics.median(rng.choices(data, k=len(data))) for _ in range(resamples))
    return [round(medians[int(q * resamples)], 2) for q in (0.025, 0.975)]


def p95(samples):
    ordered = sorted(samples)
    return ordered[math.ceil(len(ordered) * .95) - 1]


def read(path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def inspect(report):
    projects = report["projects"]
    n = len(projects)
    require(n in (4, 5) and len({p["name"] for p in projects}) == n, "expected four or five distinct projects")
    trials = report["trials"]
    require(len(trials) >= 5, "at least five pairs required")
    total = {key: [] for key in ("legacy", "lab")}
    git = {key: [] for key in total}
    pairs = []
    commit_samples = {key: [] for key in total}
    wins = avoided = 0
    hit_counts = []
    for i, pair in enumerate([report["warmup"], *trials], -1):
        expected = ["legacy", "lab"] if i % 2 == 0 else ["lab", "legacy"]
        require(pair["order"] == expected, f"pair {i} order")
        reference = pair["legacy"]["output_sha256"]
        require(len(bytes.fromhex(reference)) == 32, "bad output hash")
        require(pair["match"] and pair["lab"]["output_sha256"] == reference, f"pair {i} output")
        for mode in total:
            native = report.get("native_git") and mode == "lab"
            expected = 3 * n if native else 0
            require(pair[mode].get("native_git_count", 0) == expected, "wrong Git route")
        if i == -1:
            continue
        for mode in total:
            row = pair[mode]
            require(len(row["git_ms"]) == 3 * n, "Git probe count")
            require(len(row["project_ms"]) == n, "project count")
            require(0 < row["peak"] <= (4 * n if mode == "legacy" else report["capacity"]), "peak")
            require(all(x >= 0 and math.isfinite(x) for x in [
                *row["git_ms"], *row["project_ms"], row["wall_ms"],
            ]), "negative or non-finite duration")
            total[mode].append(row["wall_ms"])
            git[mode].extend(row["git_ms"])
            commit = row["pressure"]["commit_pct"]
            if commit is not None:
                commit_samples[mode].append(commit)
        hit_counts.append(pair["lab"]["job_hits"])
        require(pair["legacy"]["job_hits"] == 0, "baseline reused a task")
        max_hits = 2 * (n - int(report["rotate"])) if report["reuse"] else 0
        require(0 <= hit_counts[-1] <= max_hits, f"stale result at pair {i}")
        avoided += pair["legacy"]["spawns"] - pair["lab"]["spawns"]
        pairs.append(100 * (1 - total["lab"][-1] / total["legacy"][-1]))
        wins += int(pairs[-1] > 0)

    for mode in total:
        metrics = report["summary"][mode]
        require(round(statistics.median(total[mode]), 2) == metrics["median_ms"], "wrong median")
        require(round(p95(git[mode]), 2) == metrics["git_p95_ms"], "wrong git p95")
        require(round(p95(total[mode]), 2) == metrics["p95_ms"], "wrong wall p95")
        projects = [t for row in trials for t in row[mode]["project_ms"]]
        require(round(p95(projects), 2) == metrics["project_p95_ms"], "wrong project p95")
        require(max(row[mode]["peak"] for row in trials) == metrics["peak_max"], "wrong peak")
    elapsed = statistics.median(pairs)
    latency = 100 * (1 - p95(git["lab"]) / p95(git["legacy"]))
    require(abs(elapsed - report["summary"]["paired_reduction_pct"]) < 0.006, "wrong ratios")
    require(wins == report["summary"]["lab_faster"], "wrong win count")
    require(report["scheduler"]["waiting"] == report["scheduler"]["active"] == 0, "not drained")
    require(report["scheduler"]["finished"] == report["scheduler"]["submitted"] ==
            5 * n * (len(trials) + 1), "incomplete task count")
    return {
        "pairs": len(pairs), "matched_jobs": 5 * n * len(pairs), "lab_faster": wins,
        "paired_reduction_pct": round(elapsed, 2), "bootstrap_interval_pct": sample_median_ci(pairs),
        "git_p95_reduction_pct": round(latency, 2), "spawns_avoided": avoided,
        "total_hits": sum(hit_counts), "hit_range": [min(hit_counts), max(hit_counts)],
        "commit_samples_above_90": {
            key: sum(v > 90 for v in readings) for key, readings in commit_samples.items()
        },
        "elapsed_goal": elapsed >= 20, "git_latency_goal": latency >= 30,
    }


def audit_daemon(report):
    require(report["scheduler"]["active"] == report["scheduler"]["waiting"] == 0, "daemon not drained")
    count = report["scheduler"]["finished"]
    require(report["scheduler"]["submitted"] == count == sum(report["calls"].values()) * 3, "lost task")
    require(not any(report["scheduler"].get("aux", {}).values()), "leaked auxiliary permit")
    require(report["samples"] > 0 and 0 < report["sampled_peak_mib"] < 80, "memory limit")
    if "process_peak_mib" in report:
        require(report["sampled_peak_mib"] <= report["process_peak_mib"] < 80, "process memory limit")
    if "browser" in report:
        browser = report["browser"]
        require(browser.get("check") == "passed", "browser state")
        require(browser["remaining"] == 0 and browser["launches"] == 1, "browser cleanup")
    return {"jobs": count, "peak_mib": report.get("process_peak_mib", report["sampled_peak_mib"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.reports:
        report = read(path)
        result = inspect(report) if "trials" in report else audit_daemon(report)
        print(path.name, json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
