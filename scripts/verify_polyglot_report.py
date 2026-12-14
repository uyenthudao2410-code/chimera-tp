"""Recalculate the polyglot worker report from its recorded observations.

This is an offline consistency check. It never imports the measured runtime,
runs a test project or contacts a daemon. The raw evidence comes from the
measurement programs, not from replaying this validator.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from pathlib import Path

if __package__:
    from .measure_agent_residency import summarize
    from .measure_polyglot_verification import proof_matches
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from measure_agent_residency import summarize
    from measure_polyglot_verification import proof_matches


def require(predicate, detail):
    if not predicate:
        raise ValueError(detail)


def check_sample_run(data, host, epoch, receipt):
    linux = host == "linux"
    rows = data["rows"]
    require(data["epoch"] == epoch == receipt["epoch"] and data["pid"] == receipt["pid"],
            f"{host} release or PID mismatch")
    require(len(rows) == 301 and rows[-1]["t"] >= 900, f"{host} short window")
    require(data["criteria"] == dict(epoch=epoch, samples=301, interval=3.0,
                                     rss_below=60 if linux else 80, peak_below=80,
                                     private_below=50 if linux else 100, min_online=6 if linux else 4,
                                     min_files=2818, min_repos=26, require_hits=True, no_swap=linux),
            f"{host} changed measurement criteria")
    require(data["passed"] is True and data["summary"] == summarize(rows), f"{host} summary")
    limits = {"rss": 60 if linux else 80, "peak": 80, "private": 50 if linux else 100}
    require(data["exceeded"] == dict.fromkeys(limits, 0), f"{host} exceeded")
    last_t = -1
    for i, row in enumerate(rows):
        where = f"{host} sample {i}"
        require(row["ok"] is True and row["tools"] == 6, where + " health")
        require(last_t < row["t"] and 0 <= row["t"] - i * 3 < 3, where + " cadence")
        last_t = row["t"]
        require(row["apps"][0] >= (6 if linux else 4), where + " online")
        require(row["files"] >= 2818 and row["repos"] >= 26, where + " index")
        if i % 5 == 0:
            require(isinstance(row["hits"], int) and row["hits"] > 0, where + " search")
        for key, bound in limits.items():
            require(0 < row[key] < bound, where + " " + key)
        require(row["tree"] >= row["rss"] and row["ms"] > 0, where + " telemetry")
        if linux:
            require(row["swap"] == 0, where + " VmSwap")


def metric(left, right):
    a, b = statistics.median(left), statistics.median(right)
    rank = math.ceil(len(left) * .95) - 1
    return dict(before=round(a, 3), after=round(b, 3), pct=round(100 * (b - a) / a, 2) if a else None,
                p95_before=sorted(left)[rank], p95_after=sorted(right)[rank],
                lower_pairs=sum(y < x for x, y in zip(left, right)), pairs=len(left))


def check_pairs(rows, runtimes, count, name):
    require(len(rows) == 2 * count, name + " pair count")
    for i in range(count):
        actual = [r["runtime"] for r in rows[2 * i:2 * i + 2]]
        require(actual == runtimes[::(-1)**i], name + " pair order")


def check_workers(data, host, runtimes, count, digest):
    cases = {"workflow", "syntax", "contract", "patch", "burst"}
    require({r["case"] for r in data["rows"]} == cases, host + " cases")
    for case in cases:
        rows = [r for r in data["rows"] if r["case"] == case]
        check_pairs(rows, runtimes, count, host + " " + case)
        for r in rows:
            require(r["ms"] > 0 and r["process_ms"] > 0, case + " timing")
            if case == "workflow":
                require(r["states"] == [False, True, True] and r["correct"] == 3, "workflow verdict")
            else:
                require(r["ok"] is True and r["input_sha256"] == digest, case + " input")
            if case == "burst":
                require(r["correct"] == len(r["times_ms"]) == 8, "burst verification")
                if r["runtime"] == runtimes[1]:
                    require(r["workers"] == 1, "compiler not reused")
            if host == "linux":
                p = r["peer"]
                require(p["available_ram_mib"] >= 2560 and p["load1"] <= 1.8 and p["temp_c"] < 70,
                        "peer resource threshold")
        metrics = data["metrics"][case]
        require({"ms", "process_ms", "tree_mib", "startup_ms"} <= metrics.keys(), "missing metric")
        for key, observed in metrics.items():
            groups = [[r[key] for r in rows if r["runtime"] == runtime] for runtime in runtimes]
            require(observed == metric(*groups), f"{host} {case} {key}")
        if case in {"syntax", "burst"}:
            require(metrics["ms"]["after"] < metrics["ms"]["before"], case + " slower")


def check_replay(data, runtimes, count):
    check_pairs(data["rows"], runtimes, count, "replay")
    for runtime in runtimes:
        rows = [r for r in data["rows"] if r["runtime"] == runtime]
        require(all(len(r["cached_ms"]) == r["repeats"] == 32 for r in rows), "replay count")
        hits = sorted(t for r in rows for t in r["cached_ms"])
        total = [sum(r["cached_ms"]) + r["failure_ms"] + r["repair_ms"] + r["regression_ms"]
                 for r in rows]
        summary = data["summary"][runtime]
        require(summary["turns"] == 35 * count and summary["hits"] == len(hits), "replay turns")
        require(summary["hit_ms"]["median"] == round(statistics.median(hits), 4), "hit median")
        require(summary["hit_ms"]["p95"] == hits[math.ceil(len(hits) * .95) - 1], "hit P95")
        require(summary["session_ms"] == round(statistics.median(total), 4), "session median")


def check_proofs(rows, kinds):
    require(proof_matches(rows, kinds), "verdict, count or runner mismatch")
    for row in rows:
        kind = row["kind"]
        if kind == "dotnet":
            wanted = ["Direct.Tests/Direct.Tests.csproj", "Indirect.Tests/Indirect.Tests.csproj"]
        elif kind in ("batch", "interpolation"):
            wanted = ["direct.test.cjs", "indirect.test.cjs"]
        else:
            wanted = ["z.test." + kind]
        require(sorted(row["tests"]) == wanted, kind + " suite mismatch")


def check_polyglot(data, host):
    kinds = ["mjs", "mts"] + (["dotnet"] if host == "win" else [])
    for api in ("direct", "cycle"):
        check_proofs(data["core"][api][host], kinds)
        check_proofs(data["node"][api][host], ["mjs", "mts", "js", "ts", "cjs", "cts"])
    before = data["core"]["before"][host]
    require(len(before) == 3 * len(kinds) and sum(r["expected"] == r["ok"] for r in before) == len(kinds),
            "baseline changed")
    batch = data["batch"][host]
    require(len(batch["rows"]) == 8, "batch count")
    for version in ("v46i", "v46j"):
        blocks = [b for b in batch["rows"] if b["version"] == version]
        require([b["round"] for b in blocks] == [1, 2, 3, 4], "batch pair order")
        timings = []
        for block in blocks:
            require(len(block["rows"]) == 6, "incomplete batch")
            check_proofs(block["rows"][:3], ["batch"])
            timings.extend(r["ms"] for r in block["rows"][:3])
            if version == "v46j":
                check_proofs(block["rows"][3:], ["interpolation"])
        reported = batch["summary"][version]
        require(reported["batch"]["median"] == round(statistics.median(timings), 4), "batch median")
        interpolation = [r for b in blocks for r in b["rows"][3:]]
        require(sum(r["expected"] == r["ok"] for r in interpolation) == reported["matched"],
                "interpolation count")


def verify(report):
    release = report["release"]
    runtimes = [release["baseline"], release["epoch"]]
    require(runtimes[0] != runtimes[1], "same release")
    for key, size in (("commit", 40), ("tree", 40), ("package_sha256", 64), ("input_sha256", 64)):
        require(re.fullmatch("[a-f0-9]{%d}" % size, release[key]), key)
    for host, pairs in (("win", 7), ("linux", 5)):
        receipt = release["receipts"][host]
        require(receipt["package"] == release["package_sha256"] and receipt["files"] == 344,
                host + " receipt")
        require(report["residency"]["final"][host]["script_sha256"] ==
                release["artifacts_lf_sha256"]["scripts/measure_agent_residency.py"],
                host + " observer revision")
        check_sample_run(report["residency"]["final"][host], host, runtimes[1], receipt)
        baseline = report["residency"]["baseline"][host]
        require(baseline["epoch"] == runtimes[0] and len(baseline["rows"]) == 41,
                host + " baseline")
        require(baseline["summary"] == summarize(baseline["rows"]), host + " baseline summary")
        check_workers(report["workers"][host], host, runtimes, pairs, release["input_sha256"])
        check_replay(report["replay"][host], runtimes, pairs)
        check_polyglot(report["polyglot"], host)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        verify(report)
    except (KeyError, ValueError, TypeError, OSError, IndexError, ArithmeticError, AttributeError) as exc:
        parser.exit(1, f"Invalid report: {exc}\n")
    print("OK", report["release"]["epoch"], "602 final samples, 120 worker observations,",
          "840 replay turns and dependency checks")


if __name__ == "__main__":
    main()
