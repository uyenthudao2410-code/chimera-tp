"""Negative controls for the isolated xUnit lane. No .NET installation required."""
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as xml

import pytest

from chimera_tp.omega_spine import dotnet_adapter as adapter
from chimera_tp.omega_spine import dotnet_trx as trx
from chimera_tp.omega_spine.dotnet_build import VerificationError

ID = "02ca784f-fcce-4cf2-bc07-c5fd4bb980de"
OTHER = "43d0a4bf-46f3-4e42-971d-ef36fb346a75"


def log(directory, data=None):
    (directory / "adapter.events").write_text(data if data is not None else ID + "\tPassed\n", encoding="ascii")
    return dict(ok=True, exit_code=0, pid=80, caged=dict(pid=80, job_attached=True), singleflight_hit=False,
                stdout="Chimera adapter complete 80 1\n", timed_out=False)


@pytest.mark.parametrize("fault", [
    "missing", "empty", "duplicate", "malformed", "unknown", "unicode", "enormous", "redirected",
    "pid", "uncaged", "different_cage", "wrong_exit", "internal_error", "reused", "truncated", "double", "wrong_count",
])
def test_reject_inconsistent_process_or_events(tmp_path, fault):
    run = log(tmp_path)
    path = tmp_path / "adapter.events"
    if fault == "missing":
        path.rename(tmp_path / "missing")
    elif fault == "empty":
        path.write_bytes(b"")
    elif fault == "duplicate":
        path.write_bytes(path.read_bytes() * 2)
        run["stdout"] = "Chimera adapter complete 80 2"
    elif fault == "malformed":
        path.write_text("no identity\tPassed")
    elif fault == "unknown":
        path.write_text(ID + "\tPending")
    elif fault == "unicode":
        path.write_bytes(b"\xff")
    elif fault == "enormous":
        path.write_bytes(b"0" * 524289)
    elif fault == "redirected":
        original = path.rename(tmp_path / "file")
        try:
            path.symlink_to(original)
        except OSError:
            pytest.skip("symlink permission required")
    elif fault == "pid":
        run["pid"] = run["caged"]["pid"] = 81
    elif fault == "uncaged":
        run["caged"]["job_attached"] = False
    elif fault == "different_cage":
        run["caged"]["pid"] = 81
    elif fault == "wrong_exit":
        run["ok"] = False
    elif fault == "internal_error":
        run.update(exit_code=2, ok=False)
    elif fault == "reused":
        run["singleflight_hit"] = True
    elif fault == "truncated":
        run["stdout"] = ""
    elif fault == "double":
        run["stdout"] *= 2
    else:
        run["stdout"] = "Chimera adapter complete 80 0"
    with pytest.raises(trx.EvidenceError):
        adapter._events(tmp_path, run)


def report(folder, records):
    dll = folder / "Suite.dll"
    root = xml.Element("TestRun")
    results = xml.SubElement(root, "Results")
    entries = xml.SubElement(root, "TestEntries")
    definitions = xml.SubElement(root, "TestDefinitions")
    for key, outcome in records.items():
        attrs = dict(testId=key, executionId="run-" + key)
        xml.SubElement(results, "UnitTestResult", **attrs, outcome=outcome)
        xml.SubElement(entries, "TestEntry", **attrs)
        definition = xml.SubElement(definitions, "UnitTest", id=key, storage=str(dll))
        xml.SubElement(definition, "Execution", id=attrs["executionId"])
        xml.SubElement(definition, "TestMethod", codeBase=str(dll))
    failed = sum(v == "Failed" for v in records.values())
    passed = sum(v == "Passed" for v in records.values())
    summary = xml.SubElement(root, "ResultSummary", outcome="Failed" if failed else "Completed")
    xml.SubElement(summary, "Counters", total=str(len(records)), passed=str(passed), failed=str(failed),
                   executed=str(passed + failed))
    xml.ElementTree(root).write(folder / "report.trx", encoding="utf-8")
    return dll


def seed(folder):
    dll = report(folder, {ID: "Failed", OTHER: "Passed"})
    inventory = {}
    stdout = "Failed! - Failed: 1, Passed: 1, Skipped: 0, Total: 2, Duration: 1 ms - Suite.dll (net10.0)"
    rows = trx.read_suites(folder, {"suite": dll}, 1, stdout, inventory=inventory)
    assert rows["suite"]["error"] == "tests_failed" and len(inventory["suite"]) == 64
    return dll, inventory


def test_inventory_is_independent_of_pass_fail_order_and_execution_ids(tmp_path):
    dll, inventory = seed(tmp_path)
    new = {OTHER: "Passed", ID: "Passed"}
    report(tmp_path, new)
    row = trx.read_adapter(tmp_path, "suite", dll, 0, new, inventory)
    assert row["passed"] == 2 and row["ok"]
    new[OTHER] = "Failed"
    report(tmp_path, new)
    row = trx.read_adapter(tmp_path, "suite", dll, 1, new, inventory)
    assert row["failed"] == 1 and row["error"] == "tests_failed"


@pytest.mark.parametrize("fault", ["both_short", "both_different", "both_skip", "trx", "events", "status", "empty"])
def test_cold_inventory_and_independent_events_must_both_join(tmp_path, fault):
    dll, inventory = seed(tmp_path)
    new = {ID: "Passed", OTHER: "Passed"}
    if fault == "both_short":
        new.pop(ID)
    elif fault == "both_different":
        new["new"] = new.pop(OTHER)
    elif fault == "both_skip":
        new[ID] = "NotExecuted"
    elif fault == "empty":
        inventory.clear()
    report(tmp_path, {ID: "Passed"} if fault == "trx" else new)
    if fault == "events":
        new[ID] = "Failed"
    with pytest.raises(trx.EvidenceError):
        trx.read_adapter(tmp_path, "suite", dll, int(fault == "status"), new, inventory)


@pytest.mark.parametrize("fault", ["missing", "replaced", "skip", "wrong_project", "pass_fail"])
def test_vstest_fallback_rechecks_inventory_even_if_console_matches(tmp_path, fault):
    dll, inventory = seed(tmp_path)
    current = {OTHER: "Passed", ID: "Passed"}
    if fault == "missing":
        current.pop(ID)
    if fault == "replaced":
        current["different"] = current.pop(ID)
    if fault == "skip":
        current[ID] = "NotExecuted"
    if fault == "wrong_project":
        inventory["unrelated"] = inventory.pop("suite")
    report(tmp_path, current)
    count = len(current)
    skipped = int(fault == "skip")
    stdout = (f"Passed! - Failed: 0, Passed: {count - skipped}, Skipped: {skipped}, "
              f"Total: {count}, Duration: 1 ms - Suite.dll (net10.0)")
    prior = inventory.copy()
    if fault == "pass_fail":
        rows = trx.read_suites(tmp_path, {"suite": dll}, 0, stdout, inventory=inventory)
        assert rows["suite"]["passed"] == 2 and rows["suite"]["ok"]
    else:
        with pytest.raises(trx.EvidenceError, match="inventory or skip mask"):
            trx.read_suites(tmp_path, {"suite": dll}, 0, stdout, inventory=inventory)
    assert inventory == prior


def test_skip_is_distinct_from_missing_result(tmp_path):
    run = log(tmp_path, ID + "\tSkipped\n")
    assert adapter._events(tmp_path, run) == {ID: "NotExecuted"}


def test_incomplete_standard_report_does_not_publish_inventory(tmp_path):
    inventory = {}
    dll = report(tmp_path, {ID: "Passed"})
    with pytest.raises(trx.EvidenceError):
        trx.read_suites(tmp_path, {"suite": dll}, 0, "", inventory=inventory)
    assert inventory == {}


@pytest.mark.parametrize("fault", ["", "cold", "disabled", "framework", "version", "sdk", "package",
                                   "configuration", "dll", "toolchain", "unobserved", "environment"])
def test_runner_eligibility_is_closed_by_default(monkeypatch, tmp_path, fault):
    dll = tmp_path / "Suite.dll"
    config = dll.with_suffix(".runtimeconfig.json")
    proof = SimpleNamespace(files={config: adapter._CONFIG_HASH}, inventory={"Suite.csproj": "seed"})
    project = SimpleNamespace(packages=adapter._PACKAGES, dependencies=())
    graph = SimpleNamespace(framework="net10.0", projects={"Suite": project})
    sdk = tmp_path / adapter.SDK
    monkeypatch.setenv("CHIMERA_DOTNET_ADAPTER", "1")
    monkeypatch.setattr(adapter.Plan, "current", lambda self: fault != "toolchain")
    monkeypatch.setattr(adapter, "_PACKAGES_HASH", adapter.digest([]))
    if fault == "cold":
        proof.inventory.clear()
    elif fault == "disabled":
        monkeypatch.setenv("CHIMERA_DOTNET_ADAPTER", "0")
    elif fault == "framework":
        graph.framework = "net8.0"
    elif fault == "sdk":
        sdk = tmp_path / "10.0.103"
    elif fault == "package":
        project.packages += (("nunit", "4.0.0"),)
    elif fault == "version":
        project.packages = (("xunit", "2.9.2"),)
    elif fault == "configuration":
        proof.files[config] = "changed"
    elif fault == "dll":
        proof.files[tmp_path / "extra.dll"] = "unknown"
    elif fault == "unobserved":
        proof.inventory = {"Other.csproj": "seed"}
    elif fault == "environment":
        monkeypatch.setenv("VSTEST_TESTCASE_FILTER", "A")
    assert bool(adapter.select(sdk, graph, proof, {"Suite.csproj": dll})) is (not fault)


@pytest.mark.parametrize("outcome", ["timeout", "incomplete", "ok"])
def test_never_retry_after_starting_a_host(tmp_path, outcome):
    calls = []
    plan = adapter.Plan(tmp_path / "host.dll", tmp_path / "sdk", {"suite": tmp_path / "Suite.dll"})

    def spawn(argv):
        calls.append(argv)
        folder = Path(argv[-1])
        run = log(folder)
        if outcome == "timeout":
            run.update(timed_out=True, ok=False, exit_code=124)
        if outcome == "ok":
            plan.assemblies["suite"] = report(folder, {ID: "Passed"})
        return run

    args = (plan, spawn, "dotnet", {"suite": trx._inventory({ID: "Passed"})}, {}, {})
    if outcome == "ok":
        assert adapter.execute(*args)["suite"]["ok"]
    elif outcome == "timeout":
        with pytest.raises(VerificationError, match="timeout"):
            adapter.execute(*args)
    else:
        with pytest.raises(trx.EvidenceError, match="TRX"):
            adapter.execute(*args)
    assert len(calls) == 1 and calls[0][1] == "exec"
