"""Sample an already running Chimera daemon with discovery, MCP and search traffic.

Run on the daemon's host. The observer never purges memory, restarts a
service or executes project code. A different PID invalidates the run.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
import urllib.request
from pathlib import Path


EXPECTED_TOOLS = {
    "chimera_bootstrap", "chimera_xray_batch", "chimera_surgical_bundle",
    "chimera_atomic_patch", "chimera_commit_verify", "chimera_hive_cortex",
}


def request(route, body=None):
    payload = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        "http://127.0.0.1:9780/" + route,
        data=payload, headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.load(response)


def memory(process, beacon):
    import psutil

    if sys.platform.startswith("linux"):
        status = Path(f"/proc/{process.pid}/status").read_text()
        fields = {line.split(":", 1)[0]: int(line.split()[1]) / 1024
                  for line in status.splitlines()
                  if line.startswith(("VmRSS:", "VmHWM:", "VmSwap:", "RssAnon:"))}
        rss, peak = fields["VmRSS"], fields["VmHWM"]
        private, swap = fields["RssAnon"], fields["VmSwap"]
    else:
        info = process.memory_info()
        rss = info.rss / 1048576
        size = beacon["zero_weight"]
        peak = max(getattr(info, "peak_wset", 0), size["daemon_peak_rss_bytes"]) / 1048576
        private = getattr(info, "private", size["daemon_private_bytes"]) / 1048576
        swap = None
    children = 0
    for child in process.children(recursive=True):
        try:
            children += child.memory_info().rss
        except psutil.NoSuchProcess:
            continue
    return dict(rss=round(rss, 3), peak=round(peak, 3), private=round(private, 3),
                swap=swap, tree=round(rss + children / 1048576, 3))


def sample(process, epoch, number, started):
    before = time.perf_counter()
    beacon = request(".well-known/chimera.json")
    elapsed = round((time.perf_counter() - before) * 1000, 3)
    if beacon["pid"] != process.pid or not process.is_running():
        raise RuntimeError("daemon PID changed")
    health = request("api/health")
    tools = request("mcp", dict(jsonrpc="2.0", id=1, method="tools/list"))["result"]["tools"]
    index = request("api/search/stats")
    hits = None
    if number % 5 == 0:
        search = request("api/search", dict(query="chimera", limit=3))
        if (not search.get("ok", True) or search.get("query") != "chimera"
                or not isinstance(search.get("hits"), list)):
            raise RuntimeError("search failed or returned an invalid response")
        hits = len(search["hits"])
    ok = bool(beacon.get("ok") and health.get("ok") and len(tools) == len(EXPECTED_TOOLS)
              and {tool["name"] for tool in tools} == EXPECTED_TOOLS
              and Path(beacon["runtime_source_dir"]).name == epoch)
    apps = beacon["apps_summary"]
    return dict(t=round(time.monotonic() - started, 3), ok=ok, ms=elapsed, tools=len(tools),
                apps=[apps["online"], apps["total"]], files=index["indexed_files"], hits=hits,
                repos=index["repos_count"], **memory(process, beacon))


def observe(epoch, samples, interval):
    import psutil

    started = time.monotonic()
    process = psutil.Process(request(".well-known/chimera.json")["pid"])
    rows = []
    for index in range(samples):
        delay = started + index * interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        rows.append(sample(process, epoch, index, started))
    return dict(epoch=epoch, pid=process.pid, rows=rows)


def summarize(rows):
    result = {}
    for key in ("rss", "peak", "private", "swap", "tree", "ms"):
        values = sorted(row[key] for row in rows if row[key] is not None)
        if values:
            result[key] = dict(min=values[0], median=statistics.median(values),
                               p95=values[math.ceil(len(values) * 0.95) - 1], max=values[-1])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--samples", type=int, default=61)
    parser.add_argument("--interval", type=float, default=3.0)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rss-below", type=float, help="Require every sampled RSS in MiB below this value")
    parser.add_argument("--peak-below", type=float, help="Lifetime peak RSS limit in MiB")
    parser.add_argument("--private-below", type=float, help="Private bytes (Linux RssAnon) limit in MiB")
    parser.add_argument("--min-online", type=int, default=0)
    parser.add_argument("--min-files", type=int, default=0)
    parser.add_argument("--min-repos", type=int, default=0)
    parser.add_argument("--require-hits", action="store_true")
    parser.add_argument("--no-swap", action="store_true", help="Require Linux VmSwap to be zero")
    args = parser.parse_args()
    if min(args.min_online, args.min_files, args.min_repos) < 0:
        parser.error("minimum counts cannot be negative")
    limits = {"rss": args.rss_below, "peak": args.peak_below, "private": args.private_below}
    if any(value is not None and not 0 < value < math.inf for value in limits.values()):
        parser.error("memory limits must be positive and finite")
    if args.no_swap and not sys.platform.startswith("linux"):
        parser.error("--no-swap needs Linux /proc")
    if args.samples < 1 or not math.isfinite(args.interval) or args.interval < 0.25:
        parser.error("provide at least one sample and an interval of at least 0.25 s")
    if args.output and args.output.exists():
        parser.error("output already exists")
    report = observe(args.epoch, args.samples, args.interval)
    report["summary"] = summarize(report["rows"])
    passed = all(row["ok"] and row["apps"][0] >= args.min_online
                 and row["files"] >= args.min_files and row["repos"] >= args.min_repos
                 and (not args.require_hits or row["hits"] is None or row["hits"] > 0)
                 and (not args.no_swap or row["swap"] == 0)
                 for row in report["rows"])
    report["exceeded"] = {
        name: sum(row[name] >= limit for row in report["rows"])
        for name, limit in limits.items() if limit is not None
    }
    passed = passed and not any(report["exceeded"].values())
    report["passed"] = passed
    report["criteria"] = {k: v for k, v in vars(args).items() if k != "output"}
    data = json.dumps(report, ensure_ascii=True, allow_nan=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as dest:
            dest.write(data + "\n")
        print(json.dumps(report["summary"]))
    else:
        print(data)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
