"""Join VSTest results to the exact assemblies selected by the build graph."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as xml


class EvidenceError(ValueError):
    """A process exit code alone cannot attest a test run."""


def _require(condition, message):
    if not condition:
        raise EvidenceError(message)


def _parse(path, owners, records=None, *, declared=None):
    definitions, entries, results = {}, {}, {}
    methods_seen = set()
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
                if declared is not None:
                    method = methods[0]
                    full = method.get("className", "") + "." + method.get("name", "")
                    _require(method.get("adapterTypeName") == "executor://xunit/VsTestRunner3/netcore/"
                             and node.get("name") == full and full in declared and full not in methods_seen,
                             "unexpected or repeated fact declaration")
                    methods_seen.add(full)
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
        owner, declared_execution = definitions[test]
        _require(declared_execution == entries[test] == execution, "execution mismatch")
        if records is not None:
            records[owner][test] = outcome
        suites[owner][outcome] += 1
        totals[outcome] += 1
    if declared is not None:
        _require(declared and methods_seen == declared and totals["NotExecuted"] == 0,
                 "missing or skipped fact declaration")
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
    r".*? - (.+?\.dll) \(([^()]*)\)\s*$"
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


def _inventory(events):
    """Keep only membership and the declared skip mask. Never cache a verdict."""
    rows = sorted((key, outcome == "NotExecuted") for key, outcome in events.items())
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def _read(directory, assemblies, exit_code, stdout, ledger=None, known=None, *, declared=None):
    owners = {dll: test for test, dll in assemblies.items()}
    _require(owners and len(owners) == len(assemblies), "ambiguous assemblies")
    records = {test: {} for test in assemblies}
    try:
        reports = directory.glob("*.trx")
        path = next(reports, None)
        _require(path is not None and next(reports, None) is None, "expected one TRX")
        counts, failed = _parse(path, owners, records, declared=declared)
        if ledger is None:
            _check_console(stdout, assemblies, counts)
        else:
            _require(records == ledger, "adapter and TRX events disagree")
    except EvidenceError:
        raise
    except (OSError, ValueError, xml.ParseError, LookupError, OverflowError) as exc:
        raise EvidenceError("invalid TRX") from exc
    _require(exit_code == int(failed), "runner status mismatch")
    suites, inventories = {}, {}
    for test, outcomes in counts.items():
        passed, failures = outcomes["Passed"], outcomes["Failed"]
        error = "tests_failed" if failures else ("" if passed else "no_tests_run")
        suites[test] = dict(tests=[test], passed=passed, failed=failures, skipped=outcomes["NotExecuted"],
                            ok=not error, exit_code=int(bool(failures)), error=error)
        inventories[test] = _inventory(records[test])
        if known is not None:
            _require(known.get(test) == inventories[test], "test inventory or skip mask changed")
    return suites, inventories


def read_suites(directory: Path, assemblies: dict[str, Path], exit_code: int, stdout="", *, inventory=None):
    """Seed a fresh build once. A verified build must retain its suite membership.

    A console summary can agree with a shortened TRX. Falling back from the
    adapter must still enforce the same inventory and skip mask on reuse.
    """
    suites, observed = _read(directory, assemblies, exit_code, stdout, known=inventory or None)
    if inventory is not None:
        inventory.update(observed)
    return suites


def read_adapter(directory, test, assembly, exit_code, events, inventory, *, declared=None):
    """Join fresh adapter events to TRX plus a known inventory or the compiled facts."""
    if declared is not None:
        _require(test not in inventory and isinstance(declared, frozenset) and declared,
                 "invalid initial fact inventory")
        suites, observed = _read(directory, {test: assembly}, exit_code, "", {test: events}, declared=declared)
        inventory.update(observed)
    else:
        suites, _ = _read(directory, {test: assembly}, exit_code, "", {test: events}, inventory)
    return suites[test]


# Ordinary 'dotnet test' can run several target frameworks and writes one
# report per testhost. Bind each one to a target from this invocation's
# full build, instead of accepting arbitrary reports in the result folder.
_BUILD_TARGET = re.compile(r"^\s*(.+?)\s+->\s+(.+?\.dll)\s*$", re.I)
_RUN_TARGET = re.compile(r"^\s*Test run for (.+?\.dll) \([^\r\n]+\)\s*$", re.I)


def project_outputs(project: Path, stdout: str):
    """Extract the built assembly set. Ambiguous or truncated output is not proof."""
    try:
        root = xml.fromstring(project.read_bytes())
        declared = set()
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1] in {"TargetFramework", "TargetFrameworks"}:
                declared.update(part.strip().casefold() for part in (node.text or "").split(";")
                                if part.strip() and "$" not in part)
        targets = {}
        for line in stdout.splitlines():
            match = _BUILD_TARGET.fullmatch(line)
            if not match or match[1] != project.stem:
                continue
            path = Path(match[2])
            _require(path.is_absolute() and path.is_relative_to(project.parent)
                     and path.resolve(strict=True) == path and path.is_file(), "unexpected project output")
            tfms = declared.intersection(part.casefold() for part in path.parts)
            _require(len(tfms) <= 1, "ambiguous target framework")
            key = next(iter(tfms), "")
            _require(key not in targets and path not in targets.values(), "duplicate project output")
            targets[key] = path
        _require(targets and len(targets) <= 24, "missing or excessive project outputs")
        if declared and (len(declared) > 1 or "" not in targets):
            _require(declared == targets.keys(), "missing target framework")
        elif len(declared) == 1:
            targets = {next(iter(declared)): targets[""]}
        return targets
    except EvidenceError:
        raise
    except (OSError, ValueError, RuntimeError, xml.ParseError, LookupError) as exc:
        raise EvidenceError("invalid project output") from exc


def read_project(directory: Path, project: str, targets: dict[str, Path], exit_code: int, stdout: str):
    """Validate the independent build, runner and testhost manifests as a set."""
    owners = {path: tfm for tfm, path in targets.items()}
    _require(owners and len(owners) == len(targets), "ambiguous project assemblies")
    started, summaries, outcomes = set(), {}, {}
    try:
        for line in stdout.splitlines():
            run = _RUN_TARGET.fullmatch(line)
            if run:
                path = Path(run[1])
                _require(path in owners and path not in started, "unexpected testhost target")
                started.add(path)
            summary = _SUMMARY.fullmatch(line)
            if summary:
                tfm = summary[6].casefold() if "" not in targets else ""
                _require(tfm in targets and tfm not in summaries, "unexpected console framework")
                summaries[tfm] = line
        _require(started == owners.keys(), "testhost target missing")
        _require(summaries.keys() == targets.keys(), "console framework missing")
        for i, report in enumerate(directory.glob("*.trx")):
            _require(i < len(targets), "extra test report")
            counts, _ = _parse(report, owners)
            observed = [key for key, values in counts.items() if values]
            _require(len(observed) == 1 and observed[0] not in outcomes, "missing or duplicate testhost")
            tfm = observed[0]
            outcomes[tfm] = counts[tfm]
            _check_console(summaries[tfm], {tfm: targets[tfm]}, {tfm: counts[tfm]})
        _require(outcomes.keys() == targets.keys(), "missing test report")
        total = sum(outcomes.values(), Counter())
        _require(exit_code == int(bool(total["Failed"])), "runner status mismatch")
        _require(all(row["Passed"] or row["Failed"] for row in outcomes.values()), "empty framework")
        failed = total["Failed"]
        return dict(tests=[project], passed=total["Passed"], failed=failed, skipped=total["NotExecuted"],
                    frameworks=sorted(outcomes), ok=not failed, exit_code=exit_code,
                    error="tests_failed" if failed else "")
    except EvidenceError:
        raise
    except (OSError, ValueError, xml.ParseError, LookupError, OverflowError) as exc:
        raise EvidenceError("invalid project TRX") from exc
