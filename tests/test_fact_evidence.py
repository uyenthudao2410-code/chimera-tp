"""Recompute supported cold declarations from test names, then corrupt one field."""
from __future__ import annotations

import pytest

from chimera_tp.omega_spine.dotnet_graph import digest
from scripts.measure_dotnet_cost import distribution, plan
from scripts.verify_adapter_evidence import DIRECT, INDIRECT, check_runner, indexed_cold
from scripts.verify_compiler_start import ASSEMBLY, project_commands, project_exits

INVENTORY = {
    "graph": "3d54b84fd9859e90e8aa84e96973a1ab6fd1b14056ec9617f370531a28b8dc69",
    "indirect": "1d1d745477c169cc9fedd767f33bc47ed684e219c9f0b6c6122d75c7734bdf21",
    "external": "40a94ccefa27fea83b1a9a777b4135655047cde26c6c10ab97e5b759f4b9910b",
}


def build(kind):
    declarations = {INDIRECT: ["FeatureTests.Total"]}
    if kind != "indirect":
        declarations[DIRECT] = ["CalcTests.Nonnegative"]
    if kind == "external":
        declarations[INDIRECT].append("Freshness.ExternalInputWasRead")
    n = len(declarations)
    return dict(fact_index="verified", declared_facts=sum(map(len, declarations.values())),
                declarations_sha256=digest(sorted(declarations.items())), inventory_sha256=INVENTORY[kind],
                test_runner="xunit_adapter", compiler_reused=False, product_receipt=False,
                selected_suites=n, build_suites=n, sdk_source="cli", compiler_pid=42, test_pids=[43, 44][:n],
                compiled_count=n + 2, artifacts_sha256="7" * 64)


@pytest.mark.parametrize("kind", list(INVENTORY))
def test_declared_plain_facts_match_known_vstest_inventory(kind):
    info = build(kind)
    count = info["selected_suites"]
    assert indexed_cold(info, kind) is True
    check_runner(info, adapter=True, count=count, built=count, inventory=INVENTORY[kind])
    with pytest.raises(ValueError, match="fact index"):
        indexed_cold(info, None)
    with pytest.raises(ValueError, match="inventory"):
        indexed_cold(info, "graph" if kind != "graph" else "external")


@pytest.mark.parametrize("key,value", [
    ("fact_index", "unsupported"), ("declared_facts", 1), ("declared_facts", 2.0),
    ("declarations_sha256", "e" * 64), ("inventory_sha256", "d" * 64),
    ("test_runner", "vstest"), ("product_receipt", True), ("compiler_reused", True),
    ("sdk_source", "verified_layout"), ("compiled_count", 3),
])
def test_contradictory_or_partial_metadata_rejected(key, value):
    info = build("graph")
    info[key] = value
    with pytest.raises(ValueError):
        indexed_cold(info, "graph")
    del info[key]
    with pytest.raises(ValueError):
        indexed_cold(info, "graph")


def test_absent_metadata_cannot_authorize_cold_adapter():
    info = build("graph")
    for key in ("fact_index", "declarations_sha256", "declared_facts"):
        del info[key]
    with pytest.raises(ValueError, match="runner"):
        check_runner(info, adapter=indexed_cold(info, "graph"))
    info["test_runner"] = "vstest"
    del info["test_pids"]
    check_runner(info, adapter=indexed_cold(info, "graph"))


def startup_trace():
    info = build("graph")
    info.update(sdk="10.0.102", startup_probe={"pid": 5, "sha256": ASSEMBLY})

    def event(command, pid, start, end):
        return dict(command=command, pid=pid, start_ms=start, end_ms=end, ms=end-start,
                    job=True, priority=True, work_conserving=True, singleflight_hit=False,
                    affinity=False, eco=False, timed_out=False, exit_code=0, detached_stdio=True)

    return info, [event("--version", 3, 0, 100), event("csc.dll", 5, 203, 810),
                  event("msbuild.dll", 4, 118, 2150), event("exec", 43, 2160, 2390),
                  event("exec", 44, 2170, 2450)]


@pytest.mark.parametrize("last", [False, True])
def test_project_trace_preserves_overlap_and_full_cost(last):
    info, events = startup_trace()
    if last:
        events[1].update(end_ms=2155, ms=1952)
        events[1], events[2] = events[2], events[1]
    raw = [dict(e) for e in events]
    assert [e["pid"] for e in project_commands(info, events)] == [3, 4, 43, 44]
    assert events == raw
    compact = [[e["command"], e["exit_code"], e["pid"]] for e in events]
    assert project_exits(info, compact) == [["--version", 0], ["msbuild.dll", 0], ["exec", 0], ["exec", 0]]
    with pytest.raises(ValueError, match="PID"):
        project_commands(info, [c[:2] for c in compact])
    compact[-1][-1] = 43
    with pytest.raises(ValueError, match="PID"):
        project_exits(info, compact)


@pytest.mark.parametrize("change", [
    "missing_receipt", "missing_event", "duplicate", "duplicate_pid", "bad_hash", "unexpected",
    "compiler", "test", "reused", "products", "other_sdk", "order", "after_test",
    "duration", "non_finite", "exit", "timeout", "job", "cached", "priority", "eco", "affinity",
])
def test_altered_startup_transcript_rejected(change):
    info, events = startup_trace()
    record = info["startup_probe"]
    probe = events[1]
    if change == "missing_receipt":
        del info["startup_probe"]
    elif change == "missing_event":
        events.pop(1)
    elif change == "duplicate":
        events.insert(3, dict(probe, pid=10))
    elif change == "duplicate_pid":
        events[2]["pid"] = record["pid"]
    elif change == "bad_hash":
        record["sha256"] = "0" * 64
    elif change == "unexpected":
        record["verdict"] = "pass"
    elif change in ("compiler", "test"):
        record["pid"] = probe["pid"] = 42 if change == "compiler" else 43
    elif change == "reused":
        info["compiler_reused"] = True
    elif change == "products":
        info["product_receipt"] = True
    elif change == "other_sdk":
        info["sdk"] = "10.0.101"
    elif change == "order":
        probe.update(start_ms=99, ms=711)
    elif change == "after_test":
        probe.update(end_ms=2161, ms=1958)
    elif change == "duration":
        probe["ms"] -= 1
    elif change == "non_finite":
        probe.update(end_ms=float("inf"), ms=float("inf"))
    else:
        probe.update(dict(exit={"exit_code": 1}, timeout={"timed_out": True},
                          job={"job": False}, cached={"singleflight_hit": True},
                          priority={"priority": False}, eco={"eco": True},
                          affinity={"affinity": True})[change])
    with pytest.raises(ValueError):
        project_commands(info, events)


def test_counterbalanced_cold_measurement_and_nearest_rank():
    order = list(plan(2))
    assert [r[2] for r in order] == ["baseline", "candidate", "candidate", "baseline",
                                      "candidate", "baseline", "baseline", "candidate"]
    assert [r[1] for r in order] == ["direct", "direct", "agent", "agent"] * 2
    assert distribution(range(1, 21)) == {"n": 20, "median": 10.5, "p95": 19, "max": 20}
    with pytest.raises(ValueError):
        list(plan(False))
