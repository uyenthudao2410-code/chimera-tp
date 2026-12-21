"""Measure two complete, uninterrupted sequences with the initial scan included.

Use one separate loopback daemon per variant so the second arm never inherits
server caches, connections, workers or memory from the first. No production
daemon is reused and no token is renewed during the sequence.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .source_audit import check
from .source_loopback import Loopback
from .source_trials import CID, Project, checksum, trial


def choices(size, count):
    """Seeded, unique three-file omissions, without building the full power set."""
    if not 5 <= count <= 400 or size < 5 or math.comb(size, 3) < count:
        raise ValueError("insufficient different selections")
    seen = set()
    rng = random.Random(20261221 + size)
    while len(seen) < count:
        skip = tuple(sorted(rng.sample(range(size), k=3)))
        if skip not in seen:
            seen.add(skip)
            yield skip


def update_scan_inputs(project):
    """Only change the declared inputs. Resolve executables once per project."""
    encoded = json.dumps(project.selection)
    for job in project.jobs:
        job["complete_inputs"] = project.selection
        job["stdin_text"] = encoded


def invoke(roots, count, variant):
    import psutil

    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon
    from chimera_tp.platform.batch_scheduler import shared_scheduler
    from chimera_tp.platform.syntax_worker import shutdown

    process = psutil.Process()
    with tempfile.TemporaryDirectory(prefix="chimera-sequence-") as temp:
        cfg = OpsConfig(
            node_name="source-sequence", role="controller", dashboard_bind="127.0.0.1:0",
            daily_time="24:00", beam_port=0, rpc_v4_port=0, rpc_v6_port=-1,
            query_port=0, warp_port=-1, edge_proxy_port=-1,
            allowed_query_roots=[str(p) for p in roots], search_roots=[temp],
            edge_targets={}, phantom_enabled=False,
        )
        daemon = ChimeraDaemon(config=cfg, ops_dir=Path(temp) / "ops", auto_seed_on_empty=False).start()
        try:
            endpoint = Loopback(daemon.platform.anchor_url)
            views = None
            try:
                if variant == "v4":
                    from chimera_tp.platform.source_views import SourceViews
                    views = SourceViews(daemon.platform.anchor_url, conversation_id=CID)
                scheduler = shared_scheduler()
                started = time.perf_counter_ns()
                projects = [Project(p, None, "subset") for p in roots]
                patterns = [choices(len(p.paths), count) for p in projects]
                rows = []
                with ThreadPoolExecutor(len(projects)) as pool:
                    for i in range(-1, count):
                        skip = []
                        if i >= 0:
                            for project, pattern in zip(projects, patterns, strict=True):
                                exclude = next(pattern)
                                skip.append(list(exclude))
                                project.selection = [p for k, p in enumerate(project.paths) if k not in exclude]
                                if variant == "v3":
                                    update_scan_inputs(project)
                        row = trial(pool, endpoint, projects, variant, None, i < 0, views)
                        row.update(index=i, excluded=skip, selection=[checksum(p.selection) for p in projects])
                        row["elapsed_ns"] = time.perf_counter_ns() - started
                        rows.append(row)
                elapsed = time.perf_counter_ns() - started
                stats = process.memory_info()
                result = dict(variant=variant, setup="reuse_command", queries=count, wall_ns=elapsed,
                              projects=[p.info for p in projects], rows=rows,
                              sessions=len(endpoint.all) + int(views is not None),
                              posts=views.posts if views is not None else endpoint.calls,
                              scheduler=scheduler.stats(), platform=sys.platform,
                              python=sys.version.split()[0], rss_end_mib=round(stats.rss / 2**20, 3))
                if hasattr(stats, "peak_wset"):
                    result["process_peak_mib"] = round(stats.peak_wset / 2**20, 3)
                verify_arm(result)
            finally:
                if views is not None:
                    views.close()
                endpoint.close()
        finally:
            shutdown()
            daemon.platform.agent_bus.close()
            daemon.close()
    return result


def verify_arm(arm):
    n = len(arm["projects"])
    check(n in (4, 5) and len({p["name"] for p in arm["projects"]}) == n, "project list")
    count = arm["queries"]
    check(5 <= count <= 400 and len(arm["rows"]) == count + 1, "query count")
    check(arm["variant"] in ("v3", "v4"), "unknown variant")
    current = arm["variant"] == "v4"
    check(arm["sessions"] == (1 if current else n), "session count")
    check(arm["posts"] == arm["sessions"] * (1 + count), "HTTP calls")
    peak = arm.get("process_peak_mib") if arm["platform"] == "win32" else arm["rss_end_mib"]
    check(peak and 0 < arm["rss_end_mib"] <= peak < 80, f"daemon peak {peak} MiB")
    check(arm["wall_ns"] >= sum(row["ns"] for row in arm["rows"]), "inconsistent time")
    stats = arm["scheduler"]
    expected = n if current else 2 * n * (count + 1)
    check(stats["submitted"] == stats["finished"] == expected and not stats.get("rejected")
          and stats["active"] == stats["waiting"] == 0, "schedule")
    plans = [choices(p["files"], count) for p in arm["projects"]]
    queried = [set() for _ in plans]
    revisions = [None] * n
    previous = 0
    check(arm.get("setup") in (None, "reuse_command"), "unknown setup")
    for i, row in enumerate(arm["rows"], start=-1):
        if arm.get("setup") == "reuse_command":
            check(previous + row["ns"] <= row["elapsed_ns"] <= arm["wall_ns"], "query timestamps")
            previous = row["elapsed_ns"]
        check(row["index"] == i and row["ns"] > 0, "query number or timing")
        check(len(row["projects"]) == len(row["selection"]) == n, "row count")
        check(row["excluded"] == ([] if i == -1 else [list(next(p)) for p in plans]), "omissions")
        for j, cell in enumerate(row["projects"]):
            paths = arm["projects"][j]["files"]
            selected = row["selection"][j]
            check(selected not in queried[j] and len(selected) == 64, "repeated selection")
            queried[j].add(selected)
            check(cell["files"] == paths - (0 if i == -1 else 3), "selected file count")
            check(cell["output"] == checksum([cell["content"], cell["symbols"], cell["lf"], []])
                  and cell["git"] == 0, "digest")
            if current:
                if i == -1:
                    revisions[j] = cell["revision"]
                check(len(cell["revision"]) == 64 and revisions[j] == cell["revision"]
                      and not cell["derived"], "different revision")
                check(cell["action"] == ("live" if i == -1 else "pinned")
                      and cell["source"] == ("disk" if i == -1 else "snapshot"), "action")
                check(cell["checked"] == cell["analyzed"] == (paths if i == -1 else 0), "rescan")
            else:
                check(cell["hits"] == 0 and cell["executed"] == 2, "baseline")


def compare(first, second):
    for arm in (first, second):
        verify_arm(arm)
    arms = {arm["variant"]: arm for arm in (first, second)}
    check(set(arms) == {"v3", "v4"}, "two different variants are required")
    a, b = arms["v3"], arms["v4"]
    check(a["projects"] == b["projects"] and a["queries"] == b["queries"]
          and a["platform"] == b["platform"] and a["python"] == b["python"], "different fixtures")
    check(a.get("setup") == b.get("setup"), "different client setup")
    for old, new in zip(a["rows"], b["rows"], strict=True):
        check(old["selection"] == new["selection"], "different inputs")
        for left, right in zip(old["projects"], new["projects"], strict=True):
            check(left["output"] == right["output"], "different outputs")
    summary = dict(projects=len(a["projects"]), queries=a["queries"],
                   matched_including_initial=(a["queries"] + 1) * len(a["projects"]),
                   wall_x=round(a["wall_ns"] / b["wall_ns"], 2))
    if a.get("setup") == "reuse_command":
        ratios = [x["elapsed_ns"] / y["elapsed_ns"] for x, y in zip(a["rows"], b["rows"], strict=True)]
        summary["cumulative_x"] = {str(i): round(ratios[i], 2)
                                   for i in (0, 10, 30, 100, 200, 300, 400) if i < len(ratios)}
        summary["first_100x"] = next((i for i, v in enumerate(ratios) if v >= 100), None)
        stable = max((i + 1 for i, v in enumerate(ratios) if v < 100), default=0)
        summary["sustained_100x"] = stable if stable < len(ratios) and summary["wall_x"] >= 100 else None
    for label, arm in arms.items():
        samples = [row["ns"] / 1e6 for row in arm["rows"]]
        summary[label] = dict(wall_ms=round(arm["wall_ns"] / 1e6, 3),
                              initial_ms=round(samples[0], 3),
                              median_ms=round(statistics.median(samples[1:]), 4),
                              posts=arm["posts"], peak_mib=arm.get("process_peak_mib"))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="*")
    parser.add_argument("--variant", choices=("v3", "v4"))
    parser.add_argument("--queries", type=int, default=240)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--compare", type=Path, nargs=2)
    args = parser.parse_args()
    if args.compare:
        if args.roots or args.variant or args.out:
            parser.error("compare only takes two result filenames")
        print(json.dumps(compare(*(json.loads(path.read_bytes()) for path in args.compare))))
        return
    roots = [p.resolve(strict=True) for p in args.roots]
    if (not args.variant or not args.out or args.out.exists() or len(set(roots)) != len(roots)
            or len(roots) not in (4, 5) or not 5 <= args.queries <= 400):
        parser.error("supply four or five different roots, --variant, --queries 5..400 and a new --out")
    os.environ["CHIMERA_BATCH_MODE"] = "lab"
    report = invoke(roots, args.queries, args.variant)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps({k: report.get(k) for k in (
        "variant", "queries", "wall_ns", "posts", "sessions", "process_peak_mib")}))


if __name__ == "__main__":
    main()
