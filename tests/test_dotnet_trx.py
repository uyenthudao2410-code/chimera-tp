"""Per-assembly VSTest proof even when a combined process exits successfully."""
from xml.etree import ElementTree as xml

import pytest

from chimera_tp.omega_spine.dotnet_trx import EvidenceError, read_suites


def report(folder, outcomes=("Passed", "Passed"), ids=("A", "B")):
    assemblies = {project: folder / project / (project + ".dll") for project in ("A", "B")}
    root = xml.Element("TestRun", xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010")
    results = xml.SubElement(root, "Results")
    defs = xml.SubElement(root, "TestDefinitions")
    entries = xml.SubElement(root, "TestEntries")
    for i, (project, outcome) in enumerate(zip(ids, outcomes)):
        attrs = dict(testId=str(i), executionId=f"exec-{i}")
        xml.SubElement(results, "UnitTestResult", **attrs, outcome=outcome)
        xml.SubElement(entries, "TestEntry", **attrs)
        definition = xml.SubElement(defs, "UnitTest", id=str(i), storage=str(assemblies[project]))
        xml.SubElement(definition, "Execution", id=attrs["executionId"])
        xml.SubElement(definition, "TestMethod", codeBase=str(assemblies[project]))
    passed, failed = outcomes.count("Passed"), outcomes.count("Failed")
    summary = xml.SubElement(root, "ResultSummary", outcome="Failed" if failed else "Completed")
    xml.SubElement(summary, "Counters", total=str(len(outcomes)), executed=str(passed + failed),
                   passed=str(passed), failed=str(failed), notExecuted="0", aborted="0")
    return assemblies, root


def read(folder, assemblies, tree, rc=0):
    xml.ElementTree(tree).write(folder / "batch.trx", encoding="utf-8")
    names = {d.get("id"): d.get("storage") for d in tree.findall("TestDefinitions/UnitTest")}
    lines = []
    for path in assemblies.values():
        results = [r.get("outcome") for r in tree.findall("Results/UnitTestResult")
                   if names.get(r.get("testId")) == str(path)]
        if results:
            lines.append(f"Summary - Failed: {results.count('Failed')}, Passed: {results.count('Passed')}, "
                         f"Skipped: {results.count('NotExecuted')}, Total: {len(results)}, "
                         f"Duration: 12 ms - {path.name} (net10.0)")
    return read_suites(folder, assemblies, rc, "\n".join(lines))


def test_failure_preserves_other_project_and_partial_pass(tmp_path):
    assemblies, root = report(tmp_path, ("Failed", "Passed", "Passed"), ("B", "A", "B"))
    rows = read(tmp_path, assemblies, root, 1)
    assert rows["A"]["ok"] and rows["A"]["passed"] == 1
    assert not rows["B"]["ok"] and rows["B"]["passed"] == rows["B"]["failed"] == 1
    assert rows["B"]["error"] == "tests_failed"
    with pytest.raises(EvidenceError, match="status"):
        read(tmp_path, assemblies, root)


def test_skips_are_never_executions(tmp_path):
    assemblies, root = report(tmp_path, ("Passed", "NotExecuted", "NotExecuted"), ("A", "A", "B"))
    rows = read(tmp_path, assemblies, root)
    assert rows["A"]["ok"] and rows["A"]["skipped"] == rows["A"]["passed"] == 1
    assert rows["B"]["error"] == "no_tests_run" and not rows["B"]["passed"]


@pytest.mark.parametrize("ids", [(), ("A",), ("B", "B")])
def test_omitted_suite_is_not_success(tmp_path, ids):
    assemblies, root = report(tmp_path, ("Passed",) * len(ids), ids)
    rows = read(tmp_path, assemblies, root)
    for project in set(assemblies) - set(ids):
        assert rows[project]["error"] == "no_tests_run"


@pytest.mark.parametrize(("location", "attribute", "value"), [
    ("TestDefinitions/UnitTest", "storage", "other/suite.dll"),
    ("TestDefinitions/UnitTest", "id", "1"),
    ("TestDefinitions/UnitTest", "id", "unknown"),
    ("TestDefinitions/UnitTest/Execution", "id", "exec-1"),
    ("TestDefinitions/UnitTest/TestMethod", "codeBase", "other.dll"),
    ("TestEntries/TestEntry", "executionId", "foreign"),
    ("TestEntries/TestEntry", "testId", "1"),
    ("Results/UnitTestResult", "executionId", "exec-1"),
    ("Results/UnitTestResult", "testId", "1"),
    ("Results/UnitTestResult", "outcome", "Inconclusive"),
    ("ResultSummary/Counters", "aborted", "1"),
    ("ResultSummary/Counters", "total", "1"),
    ("ResultSummary/Counters", "passed", "NaN"),
    ("ResultSummary/Counters", "executed", "1"),
    ("ResultSummary", "outcome", "Failed"),
])
def test_contradictory_evidence(tmp_path, location, attribute, value):
    assemblies, root = report(tmp_path)
    root.find(location).set(attribute, value)
    with pytest.raises(EvidenceError):
        read(tmp_path, assemblies, root)


@pytest.mark.parametrize("location", ["Results", "TestDefinitions", "TestEntries", "ResultSummary"])
def test_missing_entry(tmp_path, location):
    assemblies, root = report(tmp_path)
    section = root.find(location)
    section.remove(section[0])
    with pytest.raises(EvidenceError):
        read(tmp_path, assemblies, root)


def test_consistent_but_partial_run_contradicts_console(tmp_path):
    assemblies, root = report(tmp_path)
    read(tmp_path, assemblies, root)
    summary = ("Passed!  - Failed:     0, Passed:     1, Skipped:     0, Total:     1, "
               "Duration: 12 ms - A.dll (net10.0)")
    other = summary.replace("A.dll", "B.dll")
    complete = summary + "\n" + other
    assert read_suites(tmp_path, assemblies, 0, complete)["A"]["passed"] == 1
    for truncated in ("", summary, other, complete[:-5], complete + "\n" + other):
        with pytest.raises(EvidenceError, match="console"):
            read_suites(tmp_path, assemblies, 0, truncated)
    # A deleted row, definition and entry could leave a self-consistent TRX.
    with pytest.raises(EvidenceError, match="console"):
        read_suites(tmp_path, assemblies, 0, summary.replace("     1,", "     2,"))
    with pytest.raises(EvidenceError, match="console"):
        read_suites(tmp_path, assemblies, 0, summary.replace("A.dll", "Other.dll"))


@pytest.mark.parametrize("section", ["Results", "TestDefinitions", "TestEntries", "ResultSummary"])
def test_misplaced_evidence_is_rejected(tmp_path, section):
    assemblies, root = report(tmp_path)
    root.find(section).tag = "Output"
    with pytest.raises(EvidenceError):
        read(tmp_path, assemblies, root)


def test_missing_malformed_extra_or_oversized(tmp_path):
    assemblies, root = report(tmp_path)
    with pytest.raises(EvidenceError):
        read_suites(tmp_path, assemblies, 0)
    extra = tmp_path / "extra.trx"
    extra.write_text("<broken>")
    with pytest.raises(EvidenceError):
        read_suites(tmp_path, assemblies, 0)
    with extra.open("wb") as stream:
        stream.truncate((16 << 20) + 1)
    with pytest.raises(EvidenceError, match="unexpected TRX"):
        read_suites(tmp_path, assemblies, 0)
    with pytest.raises(EvidenceError, match="one TRX"):
        read(tmp_path, assemblies, root)


def test_wrong_exit_or_duplicate_assembly(tmp_path):
    assemblies, root = report(tmp_path)
    assert all(row["ok"] for row in read(tmp_path, assemblies, root).values())
    with pytest.raises(EvidenceError):
        read(tmp_path, assemblies, root, 1)
    assemblies["B"] = assemblies["A"]
    with pytest.raises(EvidenceError):
        read(tmp_path, assemblies, root)
