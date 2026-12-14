"""Join VSTest results to the exact assemblies selected by the build graph."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from xml.etree import ElementTree as xml


class EvidenceError(ValueError):
    """A process exit code alone cannot attest a test run."""


def _require(condition, message):
    if not condition:
        raise EvidenceError(message)


def _parse(path, owners):
    definitions, entries, results = {}, {}, {}
    executions = set()
    summary = counters = None
    # Parse a bounded, fresh report without retaining test output or stack traces.
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 16 << 20,
             "unexpected TRX file")
    sections = {
        "UnitTest": "TestDefinitions", "TestEntry": "TestEntries", "UnitTestResult": "Results",
        "Counters": "ResultSummary",
    }
    stack = []
    with path.open("rb") as stream:
        for event, node in xml.iterparse(stream, events=("start", "end")):
            tag = node.tag.rsplit("}", 1)[-1]
            if event == "start":
                if not stack:
                    _require(tag == "TestRun", "unexpected TRX root")
                stack.append(tag)
                continue
            stack.pop()
            if tag in sections:
                _require(stack == ["TestRun", sections[tag]], "misplaced test record")
            if tag == "ResultSummary":
                _require(stack == ["TestRun"], "misplaced summary")
            if tag == "UnitTest":
                test = node.get("id")
                storage = Path(node.get("storage", ""))
                _require(test and test not in definitions and storage in owners,
                         "missing, duplicate or foreign test definition")
                executions_for_test = node.findall("{*}Execution")
                methods = node.findall("{*}TestMethod")
                _require(len(executions_for_test) == len(methods) == 1 and
                         Path(methods[0].get("codeBase", "")) == storage, "invalid test method")
                definitions[test] = owners[storage], executions_for_test[0].get("id")
            elif tag in ("TestEntry", "UnitTestResult"):
                test, execution = node.get("testId"), node.get("executionId")
                _require(test and execution, "missing execution identity")
                if tag == "TestEntry":
                    _require(test not in entries, "duplicate entry")
                    entries[test] = execution
                else:
                    outcome = node.get("outcome")
                    _require(outcome in ("Passed", "Failed", "NotExecuted"), "unknown outcome")
                    _require(test not in results and execution not in executions, "duplicate result")
                    results[test] = (execution, outcome)
                    executions.add(execution)
            elif tag == "Counters":
                _require(counters is None, "ambiguous counters")
                counters = {k: int(v) for k, v in node.attrib.items()}
            elif tag == "ResultSummary":
                _require(summary is None, "ambiguous summary")
                summary = node.get("outcome", "")
            # Keep only the two definition children until their parent is read.
            if tag not in ("Execution", "TestMethod") or not stack or stack[-1] != "UnitTest":
                node.clear()
            _require(max(len(entries), len(definitions), len(results)) <= 8192, "test limit")
    _require(definitions.keys() == entries.keys() == results.keys(), "missing test result")
    _require(counters is not None and summary is not None, "missing summary")
    totals = Counter()
    suites = {test: Counter() for test in owners.values()}
    for test, (execution, outcome) in results.items():
        owner, declared = definitions[test]
        _require(declared == entries[test] == execution, "execution mismatch")
        suites[owner][outcome] += 1
        totals[outcome] += 1
    failed, passed = totals["Failed"], totals["Passed"]
    expected = dict(total=len(results), executed=passed + failed, passed=passed, failed=failed)
    _require(all(counters.get(k) == v for k, v in expected.items()), "counter mismatch")
    # VSTest 18 can leave notExecuted at 0 even with explicit skipped rows.
    _require(counters.get("notExecuted", 0) in (0, totals["NotExecuted"]) and
             not any(v for k, v in counters.items() if k not in expected and k != "notExecuted"),
             "incomplete run")
    _require(summary in (("Failed",) if failed else ("Completed", "Passed")), "summary mismatch")
    return suites, bool(failed)


_SUMMARY = re.compile(
    r"^.*? - Failed:\s*(\d+),\s*Passed:\s*(\d+),\s*Skipped:\s*(\d+),\s*Total:\s*(\d+),"
    r".*? - (.+?\.dll) \([^()]*\)\s*$"
)


def _check_console(stdout, assemblies, counts):
    # VSTest's independent per-DLL summary catches a missing row even if
    # entries, definitions AND counters were all shortened together. Never
    # certify an executed suite whose independent summary was cut off.
    owners = {dll.name.casefold(): test for test, dll in assemblies.items()}
    _require(len(owners) == len(assemblies), "ambiguous console suite")
    observed = set()
    for line in stdout.splitlines():
        match = _SUMMARY.fullmatch(line)
        if not match:
            continue
        test = owners.get(match[5].casefold())
        _require(test is not None and test not in observed, "unexpected or duplicate console suite")
        observed.add(test)
        row = counts[test]
        expected = (row["Failed"], row["Passed"], row["NotExecuted"], sum(row.values()))
        _require(tuple(map(int, match.groups()[:4])) == expected, "console and TRX counts disagree")
    for test, row in counts.items():
        if row["Passed"] or row["Failed"]:
            _require(test in observed, "missing VSTest console summary")


def read_suites(directory: Path, assemblies: dict[str, Path], exit_code: int, stdout=""):
    """Require a single complete TRX. Each project must execute at least one test."""
    owners = {dll: test for test, dll in assemblies.items()}
    _require(owners and len(owners) == len(assemblies), "ambiguous assemblies")
    try:
        reports = directory.glob("*.trx")
        path = next(reports, None)
        _require(path is not None and next(reports, None) is None, "expected one TRX")
        counts, failed = _parse(path, owners)
        _check_console(stdout, assemblies, counts)
    except EvidenceError:
        raise
    except (OSError, ValueError, xml.ParseError, LookupError, OverflowError) as exc:
        raise EvidenceError("invalid TRX") from exc
    _require(exit_code == int(failed), "runner status mismatch")
    suites = {}
    for test, outcomes in counts.items():
        passed, failures = outcomes["Passed"], outcomes["Failed"]
        error = "tests_failed" if failures else ("" if passed else "no_tests_run")
        suites[test] = dict(tests=[test], passed=passed, failed=failures, skipped=outcomes["NotExecuted"],
                            ok=not error, exit_code=int(bool(failures)), error=error)
    return suites
