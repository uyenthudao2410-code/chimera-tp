"""Audit the raw comparison rows before deriving speed ratios. No code execution."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import statistics as stats
from pathlib import Path


def check(condition, label):
    if not condition:
        raise ValueError(label)


def interval(ratios):
    rng = random.Random(20261221)
    population = sorted(stats.median(rng.choices(ratios, k=len(ratios))) for _ in range(5000))
    return [round(population[i], 2) for i in (124, 4874)]


def audit(data):
    mode = data["mode"]
    check(type(data["schema"]) is int and data["schema"] in (1, 2), "schema")
    check(mode in ("edit", "verified_edit", "pinned", "git", "refresh", "subset", "mini"), "mode")
    varying = mode in ("subset", "mini")
    projects = data["projects"]
    n = len(projects)
    check(n in (4, 5) and len({p["name"] for p in projects}) == n, "projects")
    check(all(0 < p["files"] <= 64 and 0 < p["bytes"] <= 2**20 for p in projects), "manifest")
    rows = data["trials"]
    check(5 <= len(rows) == data["pairs"] <= 100, "pair count")
    transport = data["transport"]
    bundled = transport == "loopback_http_batch"
    check(bundled or transport in ("loopback_http_jsonrpc", "mcp_dispatch"), "unknown transport")
    if transport != "mcp_dispatch":
        check(data["tool_calls"] == (len(rows) + 1) * n * (3 if mode == "git" else 2), "call count")
        check(data["sessions"] == n + int(bundled), "session count")
        if bundled:
            check(mode != "git" and data["schema"] == 2, "incompatible batch")
            check(data["v4_posts"] == len(rows) + 1 and data["v3_posts"] == (len(rows) + 1) * n, "post count")
        if data.get("platform", "win32") == "win32":
            check("process_peak_mib" in data, "missing high water mark")
        check(0 < data["rss_end_mib"] <= data.get("process_peak_mib", data["rss_end_mib"]) < 80, "memory")
    editing = mode in ("edit", "verified_edit")
    selections = [set() for _ in projects]
    full = mode in ("refresh", "verified_edit")
    schedule = data["scheduler"]
    check(schedule["active"] == schedule["waiting"] == 0 and
          schedule["submitted"] == schedule["finished"] and not schedule.get("rejected"), "lost job")
    expected = (len(rows) + 1) * n * (8 if mode == "git" else 2) + n
    expected += len(rows) * (n if full else int(editing))
    check(schedule["submitted"] == expected, "unexpected scheduler count")
    durations = {"v3": [], "v4": []}
    previous = [None] * n
    revisions = [None] * n
    hits = checked = analyzed = comparisons = git = 0
    for i, pair in enumerate([data["initial"], *rows], start=-1):
        order = ["v3", "v4"] if i == -1 or i % 2 == 0 else ["v4", "v3"]
        check(pair["index"] == i and pair["order"] == order, "order")
        change = i % n if editing and i >= 0 else None
        check(pair["changed"] == change, "edit sequence")
        for variant in durations:
            sample = pair[variant]
            check(len(sample["projects"]) == n, "project rows")
            check(type(sample["ns"]) is int and sample["ns"] > 0, "duration")
            pressure = sample["pressure"]
            for field in ("cpu_pct", "commit_pct", "free_gib"):
                value = pressure.get(field)
                if value is not None:
                    check(type(value) in (int, float) and math.isfinite(value) and value >= 0
                          and (field == "free_gib" or value <= 100), "pressure sample")
            if i >= 0:
                durations[variant].append(sample["ns"])
        for j, proj in enumerate(projects):
            a, b = pair["v3"]["projects"][j], pair["v4"]["projects"][j]
            check(re.fullmatch(r"[0-9a-f]{64}", a["output"]) and a["output"] == b["output"], "output")
            check(a["git"] == b["git"] == (3 if mode == "git" else 0), "git")
            changed = j == change
            if data["schema"] == 2:
                count = proj["files"] if i < 0 or not varying else 3 if mode == "mini" else proj["files"] - 2
                check(a["files"] == b["files"] == count, "selection count")
                for key in ("content", "symbols", "lf"):
                    check(a[key] == b[key], "analysis mismatch")
                check(re.fullmatch(r"[0-9a-f]{64}", a["content"]) and type(a["lf"]) is int
                      and a["lf"] >= 0 and type(a["symbols"]) is int, "analysis format")
                if mode != "git":
                    payload = json.dumps([a["content"], a["symbols"], a["lf"], []], separators=(",", ":"))
                    check(hashlib.sha256(payload.encode()).hexdigest() == a["output"], "checksum")
                check(re.fullmatch(r"[0-9a-f]{64}", b["revision"]), "invalid revision")
                check((b["revision"] != revisions[j]) == (i == -1 or changed), "revision change")
                revisions[j] = b["revision"]
            if varying:
                check(len(pair["selection"]) == n, "selection rows")
                selection = pair["selection"][j]
                check(re.fullmatch(r"[0-9a-f]{64}", selection) and selection not in selections[j], "subset")
                selections[j].add(selection)
            check((a["output"] != previous[j]) == (i == -1 or changed or varying),
                  "unexpected source change")
            previous[j] = a["output"]
            action = "live" if i < 0 else "refresh" if full else "derive" if changed else "pinned"
            check(b["action"] == action, "incorrect action")
            source = {"live": "disk", "refresh": "disk", "derive": "delta", "pinned": "snapshot"}[action]
            check(b["source"] == source, "version mislabelled")
            check(b["derived"] is (mode == "edit" and i >= j), "lineage")
            check(b["checked"] == (proj["files"] if full or i < 0 else int(changed)), "checks")
            check(b["analyzed"] == (proj["files"] if i < 0 else int(changed)), "analysis")
            check(a["hits"] + a["executed"] == 2, "unexpected v3 cache state")
            check(a["hits"] == (0 if i < 0 or changed or varying else 2),
                  "v3 hits inconsistent with supplied input")
            if i >= 0:
                comparisons += 1
                checked += b["checked"]
                analyzed += b["analyzed"]
                hits += a["hits"]
                git += b["git"]
    ratios = [old / new for old, new in zip(*durations.values(), strict=True)]
    summary = {
        "mode": mode, "projects": n, "pairs": len(rows), "matched": comparisons,
        "v3_hits": hits, "git_calls_per_variant": git,
        "checked_files": checked, "analyzed_files": analyzed,
        "paired_median_x": round(stats.median(ratios), 2),
        "interval_95_x": interval(ratios), "at_least_100x": sum(v >= 100 for v in ratios),
        "wins": sum(v > 1 for v in ratios),
    }
    totals = []
    for name, series in durations.items():
        cold = data["initial"][name]["ns"]
        totals.append(sum(series) + cold)
        summary[name] = {
            "initial_ms": round(cold / 1e6, 4), "median_ms": round(stats.median(series) / 1e6, 4),
            "p95_ms": round(sorted(series)[math.ceil(0.95 * len(series)) - 1] / 1e6, 4),
            "including_initial_ms": round(totals[-1] / 1e6, 3),
        }
    summary["including_initial_x"] = round(totals[0] / totals[1], 2)
    if "summary" in data:
        check(data["summary"] == summary, "summary does not match raw rows")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.reports:
        data = json.loads(path.read_bytes())
        check("summary" in data, "missing summary")
        print(path.name, json.dumps(audit(data)))


if __name__ == "__main__":
    main()
