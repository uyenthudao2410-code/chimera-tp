"""Offline cross-check of fresh per-assembly executions, including failed trials."""
from __future__ import annotations

import hashlib
import math
import re
import sys
from pathlib import Path

if __package__:
    from .check_dotnet_adapter import DAMAGES
    from .verify_compiler_start import project_exits
    from .verify_dotnet_report import DIRECT, EXTRA_TEST, INDIRECT, check_sdk, require
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_dotnet_adapter import DAMAGES
    from verify_compiler_start import project_exits
    from verify_dotnet_report import DIRECT, EXTRA_TEST, INDIRECT, check_sdk, require

HOST = "90ad05c7f319f7e7b9732007b1af7fee48c7bea45c595f23bc71854674ad93b0"
FULL = ["Api", "Core", "Direct.Tests", "Indirect.Tests"]
RACES = dict(source_race="inputs_changed", product_race="inputs_changed",
             response_race="unverified_build", timeout="timeout")


def valid_hash(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


# ECMA-335 method declarations and observed VSTest inventories are independent
# evidence. Both must match the fixture. A receipt from an earlier assembly
# cannot authorize adapter execution in a later transaction.
_INDEXED_FIXTURES = {
    "graph": (
        2, "f19acdf501fb6ab4872df34fc295bbd166864f1d558c207bf3054f1e6b08f0be",
        "3d54b84fd9859e90e8aa84e96973a1ab6fd1b14056ec9617f370531a28b8dc69",
    ),
    "indirect": (
        1, "4b15bd76bb87ea11b29f0f7bc72132cf14bf81ef237aa0a7b3431a2e481ab23e",
        "1d1d745477c169cc9fedd767f33bc47ed684e219c9f0b6c6122d75c7734bdf21",
    ),
    "external": (
        3, "62b07fe01bf32e7fec0c95c17878ffe1ca7c879bf8bf4c6cc2ec8b952986eb72",
        "40a94ccefa27fea83b1a9a777b4135655047cde26c6c10ab97e5b759f4b9910b",
    ),
}


def indexed_cold(info, fixture):
    """Validate a first build against its concrete declarations and test inventory."""
    if not {"fact_index", "declared_facts", "declarations_sha256"}.intersection(info):
        return False
    require(fixture in _INDEXED_FIXTURES and info.get("fact_index") == "verified", "unexpected fact index")
    size, facts, inventory = _INDEXED_FIXTURES[fixture]
    require(type(info.get("declared_facts")) is int and info["declared_facts"] == size
            and info.get("declarations_sha256") == facts and info.get("inventory_sha256") == inventory,
            "fact declarations or inventory")
    require(info.get("test_runner") == "xunit_adapter" and info.get("compiler_reused") is False
            and info.get("product_receipt") is False and info.get("sdk_source") == "cli"
            and info.get("compiled_count") == (3 if fixture == "indirect" else 4),
            "fact index without a fresh build")
    return True


def check_runner(info, *, adapter, count=2, inventory=None, built=2):
    require(info["test_runner"] == ("xunit_adapter" if adapter else "vstest"), "runner")
    require(type(info["selected_suites"]) is type(info["build_suites"]) is int
            and 1 <= count <= built <= 2 and info["selected_suites"] == count
            and info["build_suites"] == built, "suite count")
    require(valid_hash(info["artifacts_sha256"]) and valid_hash(info["inventory_sha256"]), "build receipt")
    if inventory is not None:
        require(info["inventory_sha256"] == inventory, "changed inventory")
    if adapter:
        pids = info["test_pids"]
        require(len(set(pids)) == len(pids) == count and all(type(p) is int and p > 0 for p in pids)
                and info["compiler_pid"] not in pids, "test process identity")
    else:
        require("test_pids" not in info, "unexpected adapter pids")


def check_freshness(data, epoch, fixture):
    values = "323323"
    rows = data["rows"]
    require(data["epoch"] == epoch and data["worker_closed"] is True and len(rows) == len(values),
            "fresh execution run")
    require(data["fixture_sha256"] == fixture and
            data["test_sha256"] == hashlib.sha256(EXTRA_TEST.encode()).hexdigest(), "test witness")
    first = rows[0]["build"]
    stamp = rows[0]["mtime_ns"]
    require(type(stamp) is int and stamp > 0, "witness timestamp")
    for i, (row, value) in enumerate(zip(rows, values, strict=True)):
        info = row["build"]
        check_sdk(info, i == 0)
        indexed = indexed_cold(info, None if i else "external")
        check_runner(info, adapter=bool(i) or indexed, inventory=first["inventory_sha256"])
        passed = value == "3"
        require(row["value"] == value and row["witness"] == values[:i + 1], "fresh execution witness")
        require(row["route"] == ("direct" if i < 3 else "agent") and row["mode"] == "content_graph"
                and row["cache_hit"] is False and row["mtime_ns"] == stamp
                and 0 < info["test_ms"] <= row["ms"] < math.inf, "fresh run mode")
        require(row["ok"] is passed and row["error"] == (None if passed else "tests_failed")
                and sorted(row["tests"]) == [DIRECT, INDIRECT]
                and all(type(n) is int for n in row["suites"].values())
                and row["suites"] == {DIRECT: 1, INDIRECT: 1 + int(passed)}, "fresh suite evidence")
        compiled = [] if i else FULL
        require(info["compiled"] == info["forced"] == compiled and info["projects"] == 4
                and info["compiled_count"] == len(compiled) == 4 - info["reused_count"]
                and info["product_receipt"] is bool(i)
                and info["artifacts_sha256"] == first["artifacts_sha256"]
                and info["compiler_pid"] == first["compiler_pid"] > 0, "identical tested products")
        exits = project_exits(info, row["commands"])
        if i or indexed:
            setup = [] if i else [["--version", 0], ["msbuild.dll", 0]]
            require(exits[:-2] == setup and sorted(exits[-2:]) ==
                    [["exec", 0], ["exec", int(not passed)]], "fresh host")
        else:
            require(exits == [["--version", 0], ["msbuild.dll", 0], ["vstest.console.dll", 0]],
                    "cold inventory")


def _controls():
    yield "cold", None
    yield "warm", None
    yield "regression", "tests_failed"
    yield "repair", None
    yield "descendant", None
    for name in (*DAMAGES, *RACES):
        yield name, RACES.get(name, "no_tests_run")
        yield "recovered_" + name, None
    yield "test_changed", None
    yield "warm", None


def _counts(suites, failed):
    target = {DIRECT: (1, 0, 0), INDIRECT: (4 - int(failed), int(failed), 1)}
    require(len(suites) == 2 and sorted(s["tests"] for s in suites) == [[DIRECT], [INDIRECT]], "fixture suites")
    for suite in suites:
        path, = suite["tests"]
        error = failed and path == INDIRECT
        require(all(type(suite[k]) is int for k in ("passed", "failed", "skipped", "exit_code"))
                and (suite["passed"], suite["failed"], suite["skipped"]) == target[path], "skip or count")
        require(suite["ok"] is (not error) and suite["exit_code"] == int(error)
                and suite["error"] == ("tests_failed" if error else ""), "suite verdict")


def check_adapter(data, epoch, fixture):
    rows = data["controls"]
    require(data["epoch"] == epoch and data["host_sha256"] == HOST and data["fixture_sha256"] == fixture,
            "host identity")
    require(data["worker_closed"] is True and len(rows) == len(list(_controls())) == 43, "adapter coverage")
    history = []
    inventory = rows[0]["build"]["inventory_sha256"]
    previous = None
    for row, (name, error) in zip(rows, _controls(), strict=True):
        require(row["case"] == name and row["error"] == row["expected"] == error
                and row["ok"] is (error is None) and row["cache_hit"] is False
                and 0 < row["ms"] < math.inf, "adapter verdict " + name)
        info, commands = row["build"], row["commands"]
        # Authenticate the optional cold-start probe before comparing project
        # commands. Warm replay must preserve every command and its own PID.
        require(all(type(c) is list and len(c) == 3 for c in commands), "missing command PID")
        exits = project_exits(info, commands)
        cold = name == "cold" or name.startswith("recovered_")
        check_sdk(info, cold)
        require(type(info["compiler_pid"]) is int and info["compiler_pid"] > 0
                and info["product_receipt"] is (not cold), "worker")
        if not cold:
            require(info["compiler_pid"] == previous, "compiler continuity")
        previous = info["compiler_pid"]
        if name == "response_race":
            require(row["stage"] == "build" and exits == [["csc.dll", 0]]
                    and not row["suites"] and "witness" not in row, "response race")
            continue
        fast = not cold and name != "test_changed"
        edits = name in {"regression", "repair"}
        compiled = FULL if cold else ["Indirect.Tests"] if name == "test_changed" else ["Core"] if edits else []
        require(info["compiled"] == compiled and info["compiled_count"] == len(compiled)
                and info["reused_count"] == 4 - len(compiled), "compiler scope " + name)
        require(0 < info["test_ms"] < row["ms"] and info["test_runner"] ==
                ("xunit_adapter" if fast else "vstest"), "adapter mode " + name)
        history.append(row["witness"])
        require(type(row["witness"]) is int and row["witness"] > 0, "missing witness")
        if fast:
            expected = ["csc.dll"] if edits else []
            require([c[0] for c in exits] == [*expected, "exec", "exec"], "unexpected retry")
            require((not edits or exits[0][1] == 0) and sorted(c[1] for c in exits[-2:]) ==
                    [0, 124 if name == "timeout" else int(name == "regression")], "adapter exit")
            require(len(set(info["test_pids"])) == len(info["test_pids"]) == 2 and
                    sorted(info["test_pids"]) == sorted(c[2] for c in commands[-2:]) and
                    row["witness"] in info["test_pids"], "missing adapter process")
        else:
            expected = [["--version", 0]] if cold else []
            require(exits == [*expected, ["msbuild.dll", 0], ["vstest.console.dll", 0]], "VSTest manifest")
        if name in DAMAGES or name == "timeout":
            require(row["stage"] == ("test" if name == "timeout" else "test_evidence")
                    and not row["suites"] and "inventory_sha256" not in info, "incomplete execution")
        else:
            if name == "test_changed":
                inventory = info["inventory_sha256"]
            check_runner(info, adapter=fast, inventory=inventory)
            _counts(row["suites"], name == "regression")
        if name in {"timeout", "descendant"}:
            require(row["descendant_closed"] is True, "test descendant survived")
    require(data["history"] == history and len(history) == 42, "incomplete witness history")
