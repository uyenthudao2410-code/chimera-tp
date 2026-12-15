"""Recompute graph and mixed-scope benchmarks without launching a compiler."""
from __future__ import annotations

import hashlib
import math
import statistics
import sys
from pathlib import Path

if __package__:
    from . import measure_dotnet_graph as graph
    from . import measure_dotnet_scope as scope
    from .verify_adapter_evidence import FULL, check_runner, indexed_cold
    from .verify_dotnet_report import DIRECT, INDIRECT, check_sdk, require
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import measure_dotnet_graph as graph
    import measure_dotnet_scope as scope
    from verify_adapter_evidence import FULL, check_runner, indexed_cold
    from verify_dotnet_report import DIRECT, INDIRECT, check_sdk, require

FIXTURE = "b3668585a0605368f036d8164e8951b6a6f5d758782a981c34cb6f2c6a20df9a"
V46 = "infra_polyglot_worker_20261214_v46j"
V47 = "infra_dotnet_graph_20261214_v47e"
V56 = "infra_omega_tail_20261214_v56c"
V60 = "infra_verified_catalog_20261215_v60a"
V61 = "infra_verified_catalog_20261215_v61f"
ADAPTER_BASELINES = (V56, V60, "qa60a", V61, "qa61f")
INPUTS = {
    2: "28a3b3873c8c6a534b26ea8022267d0144cdf15d2ee90ed0f47439ebd33148a3",
    3: "74777d6ba2f2ce7d5da1e52b1e9f233c2e9e22b2c4586e9be104e168200fa756",
}
API = {
    0: "be78ce90af364b208bc0ac96a3034a9f03d23124ee8eb0ad202d4040626e915e",
    1: "abb5e2778b1e3f0f6bdf0ba94daf8a89a0ab35392fdbb0fe326ca45a0f2fc2c5",
}


def script_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _check_timing(row):
    info = row["build"]
    require(0 < info["build_ms"] < row["ms"] < math.inf and
            0 < info["test_ms"] <= row["ms"] - info["build_ms"] + .01, "phase timing")


def _check_run(session, candidate, baseline):
    """Check each raw event and the two permitted pairs of concurrent subprocesses."""
    try:
        graph.check_session(session, 4)
    except AssertionError as exc:
        raise ValueError("inconsistent graph evidence") from exc
    has_adapter = candidate or baseline in ADAPTER_BASELINES
    graph_mode = has_adapter or baseline == V47
    require(session["graph_baseline"] is (not candidate and graph_mode), "baseline mode")
    for index, row in enumerate(session["rows"]):
        require(type(row["mtime_ns"]) is int and row["mtime_ns"] > 0 and row["bytes"] == 55
                and row["source_sha256"] == INPUTS[row["value"]], "different C# fixture")
        commands = row["commands"]
        for command in commands:
            start, end = command["start_ms"], command["end_ms"]
            require(row["edit_ms"] <= start < end <= row["ms"] < math.inf
                    and abs(end - start - command["ms"]) < .002, "invalid wall clock")
            require(type(command["pid"]) is int and command["pid"] > 0
                    and command["singleflight_hit"] is False and command["timed_out"] is False,
                    "fresh process required")
        commands = graph.project_commands(row["build"], commands)
        accepts_facts = candidate or baseline in (V61, "qa61f")
        indexed = indexed_cold(row["build"], "graph" if accepts_facts and not index else None) if has_adapter else False
        if indexed:
            require(commands[0]["end_ms"] <= commands[1]["start_ms"]
                    and commands[1]["end_ms"] <= min(c["start_ms"] for c in commands[2:]),
                    "invalid build interval")
        if not has_adapter or (not index and not indexed):
            require(all(a["end_ms"] <= b["start_ms"] for a, b in zip(commands, commands[1:])),
                    "serial command order")
        if graph_mode:
            info = row["build"]
            check_sdk(info, not index)
            _check_timing(row)
            require(info["sdk"] == "10.0.102", "unexpected SDK")
        if has_adapter:
            check_runner(info, adapter=bool(index) or indexed, inventory=session["rows"][0]["build"]["inventory_sha256"])
            require(info["scope_reused"] is False and info["product_receipt"] is bool(index)
                    and info["requested_projects"] == 4, "graph scope")
            if index or indexed:
                tests = commands[-2:]
                require(max(c["end_ms"] for c in tests) - min(c["start_ms"] for c in tests)
                        <= info["test_ms"] + .01, "invalid test interval")


def _latencies(sessions, arm, phase, pair=None):
    return [row["ms"] for session in sessions
            if session["arm"] == arm and (pair is None or pair == session["pair"])
            for row in session["rows"] if row["phase"] == phase]


def distribution(times):
    values = sorted(times)
    return dict(n=len(values), median=statistics.median(values),
                p95=values[math.ceil(len(values) * .95) - 1], max=values[-1])


def speedup(sessions, phase):
    """Keep direct and agent observations together when comparing each paired block."""
    def ratio(pair):
        return statistics.median(_latencies(sessions, "baseline", phase, pair)) / statistics.median(
            _latencies(sessions, "candidate", phase, pair))

    return dict(baseline=distribution(_latencies(sessions, "baseline", phase)),
                candidate=distribution(_latencies(sessions, "candidate", phase)),
                ratio=ratio(None), pair_ratios=[ratio(i) for i in range(4)])


def check_ab(data, baseline, epoch):
    earlier = (V46, V47, V56)
    known = earlier
    if epoch != V60:
        known = (*known, V60, "qa60a")
    if epoch not in (V60, V61, "qa61f", "qa61d"):
        known = (*known, V61, "qa61f")
    require(__debug__ and baseline in known and epoch not in known, "expected release pair")
    sessions = data["sessions"]
    require(data["pairs"] == data["edits"] == 4 and len(sessions) == 16, "incomplete A/B")
    for index, session in enumerate(sessions):
        pair, offset = divmod(index, 4)
        candidate = bool((pair + offset // 2 + offset % 2) % 2)
        require(session["pair"] == pair and session["route"] == ("agent" if offset >= 2 else "direct")
                and session["arm"] == ("candidate" if candidate else "baseline")
                and session["release"] == (epoch if candidate else baseline), "order or release")
        require(0 < session["restore_ms"] < math.inf and session["fixture_sha256"] == FIXTURE, "fixture")
        _check_run(session, candidate, baseline)
    summary = graph.summarize(sessions)
    require(summary == data["summary"], "inconsistent A/B summary")
    for route in ("agent", "direct"):
        after = summary[route + "_candidate"]["edit"]
        before = summary[route + "_baseline"]["edit"]
        require(after["n"] == after["under_5s"] == 16, "edit deadline or sample count")
        # v56c already ships the adapter. Compare the two equivalent hot paths
        # without selecting a run by the sign of their measurement noise.
        if baseline not in ADAPTER_BASELINES:
            require(after["median_ms"] < before["median_ms"], "edit regression")
    result = {phase: speedup(sessions, phase) for phase in ("cold", "edit", "repeat")}
    require(result["edit"]["candidate"]["p95"] < 3000, "P95 edit deadline")
    return result


def _scope_row(row, i, mode, current, inventories, *, retired=False):
    n, delta = scope.SEQUENCE[i]
    narrow = mode == "last_file" and i % 2 == 1
    changed = [scope.CORE, scope.API] if not i or mode == "both_files" else [scope.API if narrow else scope.CORE]
    require(row["i"] == i and row["changed"] == changed and row["values"] == [n, delta]
            and row["digests"] == [INPUTS[n], API[delta]], "unexpected scope edit")
    require(len(row["stamps"]) == 2 and all(type(t) is int and t > 0 for t in row["stamps"]), "scope times")
    ok = n + delta == 3
    counts = {INDIRECT: int(ok)}
    if not narrow:
        counts[DIRECT] = 1
    require(row["ok"] is ok and row["counts"] == counts and row["cache_hit"] is False
            and sorted(row["tests"]) == sorted(counts), "scope coverage")
    b = row["build"]
    _check_timing(row)
    is_cold = not i or (not current and mode == "last_file")
    check_sdk(b, is_cold or retired)
    projects = ["Api", "Core", "Indirect.Tests"] if narrow and not current else FULL
    compiled = projects if is_cold else ["Api" if i % 2 else "Core"]
    require(b["projects"] == len(projects) and b["forced"] == b["compiled"] == compiled
            and b["compiled_count"] == len(compiled) == len(projects) - b["reused_count"], "scope build")
    if current:
        key = tuple(sorted(counts))
        inventory = inventories.setdefault(key, b["inventory_sha256"])
        indexed = indexed_cold(b, None if i else "graph")
        check_runner(b, adapter=bool(i) or indexed, count=len(counts), inventory=inventory)
        require(b["requested_projects"] == (3 if narrow else 4) and b["scope_reused"] is narrow
                and b["product_receipt"] is bool(i) and (b.get("replay") == "verified") == bool(i),
                "scope reuse")
        require(not i or row["ms"] < 5000, "scope edit deadline")


def check_scope(data, epoch):
    current = epoch != V47
    runs = data["runs"]
    require(len(runs) == 8 and data["pairs"] == 4 and data["epoch"] == epoch and data["fixture"] == FIXTURE
            and data["tool"] == script_hash(scope.__file__), "scope provenance")
    for index, run in enumerate(runs):
        pair, turn = divmod(index, 2)
        mode = scope.ROUTES[(turn + pair) % 2]
        require(run["pair"] == pair and run["mode"] == mode and run["workers_closed"] is True, "scope order")
        rows = run["rows"]
        require(len(rows) == len(scope.SEQUENCE) and len({tuple(r["stamps"]) for r in rows}) == 1,
                "unmatched scope timestamps")
        inventory = {}
        for i, row in enumerate(rows):
            _scope_row(row, i, mode, current, inventory)
        pids = {r["build"]["compiler_pid"] for r in rows}
        require(min(pids) > 0 and len(pids) == run["workers"] ==
                (1 if current or mode == "both_files" else 5), "worker reuse")
        if current:
            require(rows[0]["build"]["artifacts_sha256"] == rows[-1]["build"]["artifacts_sha256"],
                    "inconsistent same-input build")
    summary = {mode: scope.summarize(runs, mode) for mode in scope.ROUTES}
    require(data["summary"] == summary, "scope summary")
    return summary


def check_retired_scope(data, baseline, epoch):
    """Separate an observed process exit from a hot superset reuse."""
    if __package__:
        from . import measure_retired_scope as retired
    else:
        import measure_retired_scope as retired

    runs = data["runs"]
    historical = (epoch in (V60, "infra_verified_catalog_20261215_v59b")
                  and baseline == "infra_verified_scope_20261214_v57a")
    expected = ("e425da14e715722ce8fc0f07175d8c2271bbb2d37fbc96506d0f74d9bbbfb4d9" if historical
                else script_hash(retired.__file__))
    require(baseline != epoch and data["fixture"] == FIXTURE and data["tool"] == expected
            and data["scope_tool"] == script_hash(scope.__file__), "retired scope provenance")
    if historical:
        require("disable_baseline_resume" not in data, "unexpected historical control")
    else:
        require(data["disable_baseline_resume"] is (baseline in ("qa60a", V60)),
                "unexpected resume control")
    require(len(runs) == 8 and data["pairs"] == 4 and data["idle_s"] == .65, "retired scope coverage")
    inventory = {}
    for index, run in enumerate(runs):
        pair, turn = divmod(index, 2)
        current = bool((turn + pair) % 2)
        require(run["pair"] == pair and run["mode"] == ("candidate" if current else "baseline")
                and run["epoch"] == (epoch if current else baseline), "retired scope order")
        rows = run["rows"]
        require(len(rows) == len(scope.SEQUENCE) == run["workers"] and run["workers_closed"] is True
                and len({tuple(r["stamps"]) for r in rows}) == 1, "retired scope workers")
        last = 0.0
        for i, row in enumerate(rows):
            _scope_row(row, i, "last_file", current, inventory, retired=True)
            b = row["build"]
            require(last < row["created"] < math.inf and .45 <= row["idle_exit_s"] <= 10.65
                    and type(b["compiler_pid"]) is int and b["compiler_pid"] > 0,
                    "retired identity or timing")
            last = row["created"]
            size = b.get("resumed_receipt_bytes", 0)
            if i and current:
                require(type(size) is int and 0 < size <= 262144, "missing restored graph")
            else:
                require(not size and b["product_receipt"] is False and not b["scope_reused"],
                        "unexpected cold reuse")
                tests = tuple(sorted(row["tests"]))
                expected = inventory.setdefault(tests, b["inventory_sha256"])
                # The old worker discards the wider build on retirement.
                # Its narrow run builds exactly the requested test project.
                require(b["requested_projects"] == b["projects"], "unexpected retired build scope")
                indexed = indexed_cold(b, "indirect" if len(tests) == 1 else "graph")
                check_runner(b, adapter=indexed, count=len(tests), built=len(tests), inventory=expected)
        require(rows[0]["build"]["artifacts_sha256"] == rows[-1]["build"]["artifacts_sha256"],
                "retired graph output drift")
    summary = {arm: scope.summarize(runs, arm) for arm in ("baseline", "candidate")}
    require(data["summary"] == summary, "retired scope summary")
    require(summary["candidate"]["median"] < summary["baseline"]["median"]
            and summary["candidate"]["under5"] == 16, "retired scope latency")
    return summary
