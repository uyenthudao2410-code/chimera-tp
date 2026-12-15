"""Recompute daemon and HTTP measurements, keeping cold, loaded and steady windows separate."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

if __package__:
    from . import measure_control_status as status
    from .measure_agent_residency import summarize
    from .verify_dotnet_report import check_admission, require
    from .verify_scope_performance import V47, V56, distribution
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import measure_control_status as status
    from measure_agent_residency import summarize
    from verify_dotnet_report import check_admission, require
    from verify_scope_performance import V47, V56, distribution

ROUTES = ("/api/health", "/api/status", "/.well-known/chimera.json")
MIB = 1 << 20


def check_lease(record):
    require(type(record["exit"]) is int and record["exit"] == 0, "guest lease did not complete")
    for key in ("admitted", "finished"):
        check_admission(record[key], key == "admitted")
        require(len(record[key]["service_ms"]) == 3, "incomplete service coverage")


def _burst(block, count, candidate):
    builders = 1 if candidate else count
    require(block["count"] == count and 0 < block["burst_ms"] < math.inf, "burst size")
    require(len(block["keep_ms"]) == 12 and all(0 < ms < math.inf for ms in block["keep_ms"]),
            "keep-alive samples")
    for key in ("before", "active", "idle", "drained"):
        point = block[key]
        require(all(type(point[k]) is int and point[k] > 0 for k in ("rss", "peak", "private")),
                "server memory sample")
        require(point["inflight"] == (count if key in ("active", "idle") else 0) and point["errors"] == 0,
                "incomplete HTTP drain")
        if key == "before":
            require(point["builds"] == point["compressions"] == point["served"] == 0, "stale counters")
            continue
        repeat = 0 if key == "active" else 12
        require(point["builds"] == builders and point["compressions"] == (1 if candidate else count + repeat)
                and point["served"] == count + repeat + int(repeat > 0), "status work or lost 304")


def check_http(data, epoch, linux):
    rows = data["rows"]
    require(len(rows) == 8 and data["pairs"] == 4 and data["repeats"] == 12, "HTTP coverage")
    raw = json.dumps(status.payload(), ensure_ascii=False).encode("utf-8")
    etag = f'"{hashlib.blake2s(raw, digest_size=8).hexdigest()}"'
    require(len(raw) == 44536 and etag == '"6299c7871d361e07"', "unexpected status fixture")
    require(len({row["pid"] for row in rows}) == 8, "shared HTTP process")
    observations = {"baseline": [], "candidate": []}
    for i, row in enumerate(rows):
        pair, turn = divmod(i, 2)
        candidate = bool((turn + pair) % 2)
        arm = "candidate" if candidate else "baseline"
        expected = epoch if candidate else V47 + ("_svhome" if linux else "")
        require(row["epoch"] == expected and row["arm"] == arm and row["pair"] == pair
                and type(row["pid"]) is int and row["pid"] > 0, "HTTP execution order")
        require(row["etag"] == etag and row["raw_bytes"] == len(raw), "HTTP representation")
        require(len(row["bursts"]) == 4, "missing burst")
        for burst, count in zip(row["bursts"], (1, 8, 32, 48), strict=True):
            _burst(burst, count, candidate)
        observations[arm].append(row["bursts"][-1])
    results = {}
    for arm, trials in observations.items():
        results[arm] = {
            "burst48_ms": distribution([b["burst_ms"] for b in trials]),
            "keep48_ms": distribution([t for b in trials for t in b["keep_ms"]]),
            "peak_mib": distribution([b["drained"]["peak"] / MIB for b in trials]),
            "active_mib": distribution([b["active"]["rss"] / MIB for b in trials]),
            "drained_mib": distribution([b["drained"]["rss"] / MIB for b in trials]),
        }
    for metric in ("keep48_ms", "peak_mib", "drained_mib"):
        require(results["candidate"][metric]["median"] < results["baseline"][metric]["median"],
                "HTTP regression " + metric)
    return results


def check_traffic(data, epoch, pid):
    require(data["epoch"] == epoch and data["pid"] == pid and data["version"] == "18.0.0",
            "live HTTP process")
    rows = data["rows"]
    require(len(rows) == 75, "live sample count")
    results = {path: [] for path in ROUTES}
    for i, row in enumerate(rows):
        group, ordinal = divmod(i, 25)
        require(row["route"] == ROUTES[group] and row["ordinal"] == ordinal and row["code"] == 200
                and row["gzip"] is True and row["bytes"] > 0 and 0 < row["ms"] < math.inf, "live HTTP row")
        if ordinal:
            results[row["route"]].append(row["ms"])
    return {path: distribution(values) for path, values in results.items()}


def _guard(sample):
    require(0 < sample["temp"] < 70 and sample["available"] >= 2560 and 0 <= sample["load"] <= 1.8,
            "host limits")
    for resource, ceiling in (("cpu", 25), ("memory", 1), ("io", 5)):
        require(0 <= sample["psi"][resource] < ceiling, "host pressure")


def check_services(data):
    rows = data["rows"]
    require(len(rows) == 61, "service duration")
    times = [[], [], []]
    for i, row in enumerate(rows):
        require(row["i"] == i and 0 <= row["t"] - i * 3 < 3
                and abs(row["at"] - rows[0]["at"] - 3 * i) < 3, "service clock")
        if i % 10 == 0:
            _guard(row)
        require(len(row["samples"]) == 3, "service count")
        for values, sample in zip(times, row["samples"], strict=True):
            require(sample["status"] == 200 and sample["ok"] is True
                    and 0 < sample["bytes"] <= 262144 and 0 < sample["ms"] < math.inf, "service readiness")
            values.append(sample["ms"])
    results = []
    for values in times:
        stats = distribution(values)
        require(stats["p95"] <= 150, "service latency")
        results.append(dict(ok=61, total=61, median=stats["median"], p95=stats["p95"],
                            p99=stats["max"], maximum=stats["max"]))
    require(results == data["summary"], "service summary")
    return results


def check_observation(data, linux, epoch, pid, *, current):
    rows = data["rows"]
    require(current is (epoch not in (V47, V56)), "incorrect production arm")
    require(data["epoch"] == epoch and data["pid"] == pid > 0, "unexpected observation process")
    require(len(rows) == 201 and 599 < data["end"] - data["start"] < 604, "observation duration")
    require([g["i"] for g in data["guards"]] == (list(range(0, 201, 10)) if linux else []), "guard cadence")
    for point in data["guards"]:
        _guard(point)
        require(len(point["service_ms"]) == (1 if epoch == V47 else 3)
                and all(0 < t <= 150 for t in point["service_ms"]), "guard service threshold")
    for i, row in enumerate(rows):
        require(0 <= row["t"] - 3 * i < 3 and 0 < row["ms"] < math.inf, "observation clock")
        require(row["ok"] is True and row["tools"] == 6 and row["files"] >= 2818 and row["repos"] >= 26,
                "discovery or index")
        require(row["apps"][1] >= row["apps"][0] >= (6 if linux else 4)
                and (i % 5 or (row["hits"] or 0) > 0), "application or search")
        require(0 < row["rss"] <= row["tree"] < math.inf and row["rss"] <= row["peak"] < math.inf
                and 0 < row["private"] < math.inf, "invalid memory counters")
        # The pre-rollout trace records actual outliers, including previous
        # budget violations. A release must still pass the lifetime peak gate.
        if current:
            require(row["peak"] < 80, "daemon budget")
        require(row["swap"] == 0 if linux else row["swap"] is None, "swap")
        if i:
            require(all(row[k] >= rows[i - 1][k] for k in ("cpu", "read", "write")), "process discontinuity")
    computed = summarize(rows)
    require(computed == data["summary"], "observation summary")
    if linux and current:
        require(computed["rss"]["p95"] < 60 and computed["rss"]["median"] < 60, "steady RSS")
    return computed


def check_windows_pressure(data, epoch, pid):
    require(data["pid"] == pid and data["epoch"] == epoch and data["schema"] == [
        "seconds", "rss_bytes", "peak_rss_bytes", "private_bytes", "faults", "cpu_s", "read_bytes",
        "write_bytes"], "pressure identity")
    rows = data["samples"]
    require(len(rows) == 901, "pressure duration")
    for i, point in enumerate(rows):
        require(len(point) == 8 and 0 <= point[0] - i / 5 + .001 < .2 and 0 < point[1] <= point[2]
                and point[3] > 0, "Windows pressure sample")
        if i:
            require(all(point[k] >= rows[i - 1][k] for k in (2, 4, 5, 6, 7)), "Windows counters")
    return dict(rss=distribution([r[1] / MIB for r in rows]), peak=rows[-1][2] / MIB,
                private=distribution([r[3] / MIB for r in rows]),
                faults=rows[-1][4] - rows[0][4], cpu_s=rows[-1][5] - rows[0][5],
                drops=sum(a[1] - b[1] > 15 * MIB for a, b in zip(rows, rows[1:])))


def check_linux_pressure(data, pid):
    rows = data["rows"]
    require(len(rows) == 76 and len({r["start"] for r in rows}) == 1, "Linux pressure duration")
    for i, point in enumerate(rows):
        mem = point["memory"]
        require(point["pid"] == pid and abs(point["time"] - rows[0]["time"] - 2 * i) < 1
                and 0 < mem["rss"] <= mem["peak"] and mem["swap"] == 0, "Linux pressure sample")
        require(point["fds"] > 0 and len(point["threads_short"]) == 3 and point["threads_short"][0] > 0,
                "Linux worker counters")
    return {key: distribution([r["memory"][key] for r in rows]) for key in ("rss", "peak", "private")}
