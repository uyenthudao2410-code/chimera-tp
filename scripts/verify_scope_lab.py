"""Reconstruct the graph, worker, source-query and cross-platform experiment summaries.

The recording machine owns the original timestamps and floating-point totals.
Never round timestamps or recalculate a recorded total with a different algorithm.
"""
from __future__ import annotations

import math
import statistics
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import measure_mcp_catalog as catalog
from scripts import measure_node_groups as node
from scripts import measure_read_delivery as delivery
from scripts import measure_peer_refresh as peers
from scripts import measure_resident_demand as demand
from scripts import measure_source_queries as queries
from scripts import measure_source_rewrites as rewrites
from scripts import verify_control_evidence as control
from scripts import verify_node_and_tree as web
from scripts.verify_adapter_evidence import check_adapter, check_freshness, valid_hash
from scripts.verify_dotnet_report import check_controls, check_fallback, require
from scripts.verify_idle_evidence import check_idle
from scripts.verify_scope_performance import (
    FIXTURE, V46, V47, V56, check_ab, check_retired_scope, check_scope, distribution,
)

if __package__:
    from . import measure_vstest_inventory as vstest
else:
    import measure_vstest_inventory as vstest

V54B = "infra_hypercrisp_converged_20261214_v54b"
V57A = "infra_verified_scope_20261214_v57a"
V58B = "infra_verified_scope_20261215_v58b"
V59A = "infra_verified_catalog_20261215_v59a"
V59B = "infra_verified_catalog_20261215_v59b"


def _guest(receipt):
    control.check_lease(receipt)
    return receipt["probe"]


def _sequential(times):
    total = 0.0
    for value in times:
        total += value
    return total


def check_hooks(records, epoch):
    """All cold workers are independent and run the same unprofiled HTTP fixture."""
    tags = ("58b", "59a", epoch.rsplit("_v", 1)[-1])
    require(set(records) == set(tags) and len(tags) == 3, "missing hook arm")
    results = {}
    for tag in tags:
        record = records[tag]
        runs = record["runs"]
        require(record["tag"] == tag and record["profile"] is False and len(runs) == 8,
                "hook fixture")
        require(len({run["pid"] for run in runs}) == len(runs), "hook process reused")
        for run in runs:
            values = run["samples"]
            require(type(run["pid"]) is int and run["pid"] > 0 and not run["traces"]
                    and len(values) == 5 and all(type(v) in (int, float) and 0 < v < 1000 for v in values)
                    and run["passed"] is (max(values) < 5), "unproved hook timing")
        first = [run["samples"][0] for run in runs]
        samples = [v for run in runs for v in run["samples"]]
        results[tag] = dict(first=distribution(first), all=distribution(samples),
                            over=sum(v >= 5 for v in samples), cold_over=sum(v >= 5 for v in first))
    require(results["58b"]["cold_over"] == 8 and results[tags[-1]]["over"] == 0,
            "hook deadline")
    return results


def check_discovery(record, epoch, *, linux):
    require("summary" in record and len(record["runs"]) == 12, "catalog workers")
    if linux:
        require(len({r["pid"] for r in record["runs"]}) == 12, "guest worker identity")
    else:
        births = record["processes"]
        require(len(births) == len({(r["pid"], r["birth"]) for r in births}) == 12
                and record["driver_sha256"] == "1cf7e2fd68a38f1f72fd6221d56f62b93316b507c5016d0107308ca83566ede2",
                "independent discovery processes")
        end = 0
        for process, run in zip(births, record["runs"], strict=True):
            start, stop = process["start_ns"], process["end_ns"]
            require(type(start) is type(stop) is int and end <= start < stop
                    and process["exit"] == 0 and process["pid"] == run["pid"] and process["launcher"] > 0
                    and start / 1e9 - .02 <= process["launcher_birth"] <= process["birth"] <= stop / 1e9,
                    "wrong process or interpreter creation time")
            end = stop
    result = catalog.check(record, V58B, epoch, linux=linux)
    for metric in ("discovery_us", "discovery_rss_growth", "discovery_private_growth"):
        require(result["candidate"][metric] < result["baseline"][metric], "catalog regression")
    return result


def check_delivery(record, epoch):
    require("summary" in record and len({r["pid"] for r in record["runs"]}) == 8, "delivery workers")
    result = delivery.check(record, V59A, epoch)
    require(result["candidate"]["median_ms"] < result["baseline"]["median_ms"], "shaper regression")
    return result


def check_queries(data, epoch, *, linux):
    """Check original Python 3.11 / 3.14 sums exactly, then report portable totals."""
    require(data["pairs"] == 4 and len(data["runs"]) == 8, "query coverage")
    recomputed = queries.check({"pairs": data["pairs"], "runs": data["runs"]}, V56, epoch)
    for name, release in (("baseline", V56), ("candidate", epoch)):
        group = [r["rows"] for r in data["runs"] if r["epoch"] == release]
        samples = [[row["ms"] for row in rows] for rows in group]
        require(len(samples) == 4 and all(len(rows) == 13 for rows in samples), "query sequence")
        add = _sequential if not linux and epoch == V58B else math.fsum
        original = statistics.median(map(add, samples))
        require(data["summary"][name] == dict(recomputed[name], total=original), "query summary")
        recomputed[name]["total"] = statistics.median(map(math.fsum, samples))
    require(set(data["summary"]) == set(recomputed), "unknown query arm")
    first = data["runs"][0]
    require(valid_hash(first["sha256"]) and first["files"] >= 600, "query source tree")
    return dict(metrics=recomputed, files=first["files"], source=first["sha256"])


def check_rewrites(data, epoch, *, live_pid=None, reference=False):
    live = live_pid is not None
    require(type(data["pid"]) is int and (not live or data["pid"] == live_pid), "X-Ray process")
    require(len(data["rows"]) == 520 and "summary" in data, "X-Ray count")
    require(all(type(row["mtime_ns"]) is int and type(row["i"]) is int for row in data["rows"]),
            "X-Ray precision")
    summary = rewrites.summary(data, epoch, live=live, reference=reference)
    if reference:
        require(epoch == V56 and not live and summary["errors"]["slice"] > 0
                and summary["errors"]["sha256"] > 0, "missing stale-read control")
    else:
        require(len({row["written"] for row in data["rows"]}) == 520
                and all(row["written"] == row["sha256"] for row in data["rows"]),
                "unverified content")
    return summary


def _linux_node(data, epoch):
    sessions = data["sessions"]
    require(len(sessions) == 6, "guest Node coverage")
    for index, session in enumerate(sessions):
        route, turn = divmod(index, 3)
        arm = node.ARMS[::-1 if route else 1][turn]
        name = V47 + "_svhome" if arm == "baseline" else epoch
        web.check_node_session(session, node.ROUTES[route], arm, name, windows=False)
        control.check_lease(session["guard"])
    stats = node.summarize(sessions)
    require(data["summary"] == stats and sum(len(s["rows"]) for s in sessions) == 108,
            "guest Node summary")
    for arm in node.ARMS:
        result = stats[arm + "_multi"]
        require(result["n"] == 12 and result["test_files"] == 24
                and result["launches"] == (24 if arm == "candidate" else 36), "guest Node scope")
    return stats


def check_allocator(data):
    """Recreate five rotated Linux allocator trials without modifying the service."""
    control.check_lease(data)
    arms = ("current", "tcache0", "ranges", "malloc", "mimalloc")
    rows = data["runs"]
    require(not data["unavailable"] and len(rows) == len(arms) ** 2
            and len({r["pid"] for r in rows}) == len(rows), "allocator process count")
    profile = "712be88b573514d764408b98cc2586c921fa3452abad5afd84572e544174cd62"
    for i, row in enumerate(rows):
        block, offset = divmod(i, len(arms))
        arm = arms[(block + offset) % len(arms)]
        require(row["order"] == block and row["arm"] == arm and row["columns"] is (arm != "ranges")
                and row["profile"] == profile and type(row["pid"]) is int and row["pid"] > 0,
                "allocator identity")
        times = row["times"]
        require(len(row["loaded"]) == 4 and row["n"] == len(times) == 96 and sorted(times) == times
                and all(type(t) is int and t > 0 for t in times), "incomplete allocator load")
        previous = 0
        for point in (row["boot"], row["control"], *row["loaded"], row["after"], row["full"]):
            require(0 < point["RssAnon"] <= point["VmRSS"] <= point["VmHWM"] < 80 * 1024
                    and point["VmSwap"] == 0 and point["Threads"] > 0
                    and previous < point["ms"] < 40000, "allocator process sample")
            previous = point["ms"]
    results = {}
    for arm in arms:
        runs = [r for r in rows if r["arm"] == arm]
        results[arm] = dict(
            boot_kib=statistics.median(r["boot"]["VmRSS"] for r in runs),
            full_kib=statistics.median(r["full"]["VmRSS"] for r in runs),
            peak_kib=max(p["VmHWM"] for r in runs
                         for p in (r["boot"], r["control"], *r["loaded"], r["after"], r["full"])),
            p95_ns=statistics.median(r["times"][91] for r in runs),
            columns=arm != "ranges",
        )
    return results


def check_mixed_agent(record, epoch):
    """Measure the same symbol requests twice with the control plane and agent resident."""
    control.check_lease(record)
    runs = record["runs"]
    require(len(runs) == 8 and len({r["pid"] for r in runs}) == 8
            and record["harness"] == "37cefb89c608e8f7b8817f4169acb1fd006d3914c3a12ec72b8512c922e288d6",
            "mixed workload provenance")
    signatures = {}
    arms = {"baseline": [], "candidate": []}
    expected = list(queries.SYMBOLS) * 2
    for index, run in enumerate(runs):
        pair, order = divmod(index, 2)
        current = bool((pair + order) % 2)
        arm = "candidate" if current else "baseline"
        require(run["pair"] == pair and run["epoch"] == (epoch if current else V56)
                and run["arm"] == arm and run["passive"] is current
                and run["schema"] == catalog.SCHEMA_SHA256, "mixed workload identity")
        samples = run["samples"]
        require([s["query"] for s in samples] == expected, "mixed workload coverage")
        peak = 0
        for snap in (run["before"], run["setup"], *samples, run["after"]):
            require(0 < snap["RssAnon"] <= snap["VmRSS"] <= snap["VmHWM"] < 81920
                    and snap["Threads"] > 0 and snap["VmSwap"] == 0
                    and snap["VmHWM"] >= peak, "mixed process memory")
            peak = snap["VmHWM"]
        for s in samples:
            require(type(s["ns"]) is int and s["ns"] > 0 and valid_hash(s["digest"])
                    and signatures.setdefault(s["query"], s["digest"]) == s["digest"],
                    "mixed workload answer drift")
        times = [s["ns"] for s in samples]
        arms[arm].append(dict(first_ms=sum(times[:13]) / 1e6, repeat_ms=sum(times[13:]) / 1e6,
                              total_ms=sum(times) / 1e6, peak_mib=peak / 1024,
                              before_mib=run["before"]["VmRSS"] / 1024,
                              after_mib=run["after"]["VmRSS"] / 1024))
    return {arm: {k: distribution([r[k] for r in trials]) for k in trials[0]}
            for arm, trials in arms.items()}


def check_linux(data, epoch):
    require(set(data) == {"http", "demand", "ts", "node", "queries", "rewrites", "prior_rewrites",
                          "catalog", "delivery", "allocator", "mixed"},
            "guest experiments")
    ts = _guest(data["ts"])
    typecheck = web.check_guest(ts)
    require(typecheck == ts["summary"] and ts["quota_pct"] == 100, "guest compiler summary")
    raw = _guest(data["demand"])
    require(raw["version"] == "3.14.4" and raw["allocator"] == "pymalloc"
            and raw["pairs"] == 6, "memory trial")
    demand_stats = demand.check(raw, V56, epoch)
    require(raw["summary"] == demand_stats, "memory trial summary")
    http = _guest(data["http"])
    require(http["python"] == "3.14.4", "Linux HTTP version")
    return dict(
        http=control.check_http(http, epoch, True),
        catalog=check_discovery(_guest(data["catalog"]), epoch, linux=True),
        delivery=check_delivery(_guest(data["delivery"]), epoch),
        demand=demand_stats,
        allocator=check_allocator(data["allocator"]),
        mixed=check_mixed_agent(data["mixed"], epoch),
        typecheck=typecheck,
        node=_linux_node(data["node"], epoch),
        queries=check_queries(_guest(data["queries"]), epoch, linux=True),
        rewrites=check_rewrites(_guest(data["rewrites"]), epoch),
        prior_rewrites=check_rewrites(_guest(data["prior_rewrites"]), V56, reference=True),
    )


def check_dotnet(data, epoch):
    require(set(data) == {"ab46", "ab47", "ab56", "idle", "retired", "scope", "prior_scope", "prior_idle",
                          "reference", "adapter", "fallback", "fresh", "inventory", "prior_inventory"},
            "C# experiments")
    ab = {}
    for key, old in (("ab46", V46), ("ab47", V47), ("ab56", V56)):
        ab[key] = check_ab(data[key], old, epoch)
        for session in data[key]["sessions"]:
            stamps = {r["mtime_ns"] for r in session["rows"]}
            require(len(stamps) == 1 and len(session["rows"]) == 6, "inconsistent fixture")
    check_controls(data["reference"], epoch)
    check_adapter(data["adapter"], epoch, FIXTURE)
    check_freshness(data["fresh"], epoch, FIXTURE)
    check_fallback(data["fallback"], epoch, data["ab46"])
    membership = vstest.verify(data["inventory"], epoch, historical=False)
    prior_membership = vstest.verify(data["prior_inventory"], V59B, historical=True)
    idle = check_idle(data["idle"], epoch)
    prior_idle = check_idle(data["prior_idle"], V59B)
    scope = check_scope(data["scope"], epoch)
    prior_scope = check_scope(data["prior_scope"], V47)
    retired = check_retired_scope(data["retired"], V57A, epoch)
    require(idle["transactions"] == 192 and idle["exits"] == 152, "idle coverage")
    require(prior_idle["transactions"] == 112 and prior_idle["exits"] == 96, "previous idle coverage")
    require(scope["last_file"]["suites"] == prior_scope["last_file"]["suites"] == 24,
            "mixed-scope coverage")
    return dict(
        **ab, idle=idle, prior_idle=prior_idle, retired=retired, scope=scope, prior_scope=prior_scope,
        inventory=membership, prior_inventory=prior_membership,
        reference=len(data["reference"]["controls"]),
        adapter=len(data["adapter"]["controls"]), freshness=len(data["fresh"]["rows"]),
        fallback=sum(len(data["fallback"][k]) for k in ("optout", "custom_targets")),
    )


def check_windows(data, epoch):
    require(set(data) == {"http", "node", "queries", "rewrites", "prior_rewrites", "tree", "peer",
                          "catalog", "first_catalog", "delivery", "hooks"},
            "Windows experiments")
    require(data["http"]["python"] == "3.11.7", "Windows HTTP version")
    first = data["first_catalog"]
    require(len({r["pid"] for r in first["runs"]}) == 11, "recycled PID diagnostic")
    return dict(
        http=control.check_http(data["http"], epoch, False),
        catalog=check_discovery(data["catalog"], epoch, linux=False),
        first_catalog=catalog.check(first, V58B, epoch, linux=False),
        delivery=check_delivery(data["delivery"], epoch),
        hooks=check_hooks(data["hooks"], epoch),
        node=web.check_node(data["node"], epoch),
        tree=web.check_tree(data["tree"]),
        peer=peers.verify(data["peer"], V54B, epoch),
        queries=check_queries(data["queries"], epoch, linux=False),
        rewrites=check_rewrites(data["rewrites"], epoch),
        prior_rewrites=check_rewrites(data["prior_rewrites"], V56, reference=True),
    )


def check_lab(data, epoch):
    require(__debug__ and set(data) == {"dotnet", "windows", "linux"}, "unverified lab")
    return dict(dotnet=check_dotnet(data["dotnet"], epoch),
                linux=check_linux(data["linux"], epoch),
                windows=check_windows(data["windows"], epoch))
