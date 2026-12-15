"""Bind Node's TAP to independent runner events for each isolated file."""
from __future__ import annotations

import base64
import json
import math
import re
import tempfile
from pathlib import Path

# Use Node's built-in multi-reporter stream. The default file harness reports a
# synthetic pass for an empty file, but never emits that file's test:summary.
# Keep only structural evidence. No stack traces, user output or test values.
_REPORTER = r"""
export default async function* evidence(source) {
    for await (const {type, data} of source) {
        let row;
        if (type === 'test:pass' || type === 'test:fail') {
            row = ['case', data.nesting, data.testNumber, data.details.type,
                   type === 'test:pass', data.skip ? 'skip' : data.todo ? 'todo' : '',
                   data.name, data.testId, data.parentId, data.file ?? ''];
        } else if (type === 'test:plan') {
            row = ['plan', data.nesting, data.count];
        } else if (type === 'test:summary') {
            row = ['summary', data.file ?? '', data.success, data.counts];
        }
        if (row) yield JSON.stringify(row) + '\n';
    }
}
"""
_URI = "data:text/javascript;base64," + base64.b64encode(_REPORTER.encode()).decode("ascii")
_SUB = re.compile(r"( *)# Subtest: (.*)")
_RESULT = re.compile(r"( *)(not )?ok ([0-9]{1,5}) - (.*?)(?: # (TODO|SKIP)(?: .*)?)?")
_PLAN = re.compile(r"( *)1\.\.([0-9]{1,5})")
_TYPE = re.compile(r"( *)type: '(test|suite)'")
_TOTAL = re.compile(r"# (tests|suites|pass|fail|cancelled|skipped|todo) ([0-9]{1,5})")
_TIME = re.compile(r"# duration_ms ([0-9]+(?:\.[0-9]+)?)")
_FIELDS = ("tests", "suites", "pass", "fail", "cancelled", "skipped", "todo")


def _require(value):
    if not value:
        raise ValueError("incomplete Node test evidence")


def _parse(text):
    _require(len(text) <= 8 << 20)
    lines = text.splitlines()
    _require(lines and lines[0] == "TAP version 13")
    pending = []
    children = [0]
    rows, totals = [], {}
    current = None
    in_block = done = False
    for line in lines[1:]:
        _require(not done and len(rows) <= 16384)
        if current:
            indent = current[1] * 4 + 2
            if not in_block:
                _require(line == " " * indent + "---")
                in_block = True
            elif line == " " * indent + "...":
                _require(current[3])
                rows.append(current)
                current, in_block = None, False
            elif match := _TYPE.fullmatch(line):
                if len(match[1]) == indent:
                    _require(not current[3])
                    current[3] = match[2]
            else:
                _require(not line.strip() or line.startswith(" " * indent))
            continue
        if match := _SUB.fullmatch(line):
            level = len(pending)
            _require(len(match[1]) == level * 4 and level < 64 and len(children) == level + 1)
            pending.append(match[2])
            children.append(0)
        elif match := _RESULT.fullmatch(line):
            _require(pending and pending.pop() == match[4])
            level = len(pending)
            if len(children) == level + 2:
                _require(children.pop() == 0)
            _require(len(children) == level + 1 and len(match[1]) == level * 4)
            children[-1] += 1
            _require(int(match[3]) == children[-1] and not (match[2] and match[5] == "SKIP"))
            current = ["case", level, children[-1], "", not match[2], (match[5] or "").lower(), match[4]]
        elif match := _PLAN.fullmatch(line):
            level = len(pending)
            _require(len(children) == level + 1 and len(match[1]) == level * 4)
            _require(children.pop() == int(match[2]))
            rows.append(["plan", level, int(match[2])])
        elif match := _TOTAL.fullmatch(line):
            _require(not children and not pending and len(totals) < len(_FIELDS))
            _require(match[1] == _FIELDS[len(totals)])
            totals[match[1]] = int(match[2])
        elif match := _TIME.fullmatch(line):
            _require(len(totals) == len(_FIELDS) and math.isfinite(float(match[1])))
            done = True
        else:
            _require(not line or (line.lstrip().startswith("#") and not totals))
    _require(done and not current and not pending and not children and rows and rows[-1][:2] == ["plan", 0])
    _require(totals["cancelled"] == 0)
    return rows, totals


def _counts(cases):
    tests = [event for event in cases if event[3] == "test"]
    return dict(tests=len(tests), suites=len(cases) - len(tests),
                topLevel=sum(r[1] == 0 for r in cases),
                passed=sum(not r[5] and r[4] for r in tests),
                failed=sum(not r[5] and not r[4] for r in tests),
                skipped=sum(r[5] == "skip" for r in tests),
                todo=sum(r[5] == "todo" for r in tests), cancelled=0)


def _match_summary(row, counts):
    _require(type(row[2]) is bool and row[2] == (counts["failed"] == 0))
    _require(row[3] == counts and all(type(n) is int for n in row[3].values()))


def _tap_totals(rows, totals):
    cases = [r for r in rows if r[0] == "case"]
    counts = _counts(cases)
    _require(totals == dict(tests=counts["tests"], suites=counts["suites"], cancelled=0,
                            skipped=counts["skipped"], todo=counts["todo"],
                            **{"pass": counts["passed"], "fail": counts["failed"]}))
    _require(counts["topLevel"] == rows[-1][2] and counts["failed"] + counts["passed"] > 0)
    if not counts["failed"]:
        _require(all(r[4] or r[5] == "todo" for r in cases))
    return counts


def _match_cases(cases):
    # The native reporter emits children before their parent. Walk backwards
    # to check ancestry, restarting the ID namespace in each isolated process.
    parents = [0]
    identities = set()
    for event in reversed(cases):
        level = event[1]
        _require(0 <= level < len(parents) and event[8] == parents[level])
        _require(event[7] > 0 and event[7] not in identities)
        identities.add(event[7])
        parents[level + 1:] = [event[7]]


def _ledger(path, targets, rows, total):
    _require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size <= 8 << 20)
    cases, summaries = [], {}
    index = 0
    done = False
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            _require(not done and isinstance(row, list) and row)
            if row[0] == "summary":
                _require(len(row) == 4)
                if not row[1]:
                    _require(row[1] == "" and not cases and index == len(rows))
                    _match_summary(row, total)
                    done = True
                else:
                    file = Path(row[1])
                    _require(file in targets and file not in summaries and cases)
                    _match_cases(cases)
                    # Helpers can register tests from other modules. An
                    # event attributed to another requested file, however,
                    # cannot be transferred to this file's summary.
                    for case in cases:
                        source = Path(case[9])
                        _require(source not in targets or source == file)
                    counts = _counts(cases)
                    _match_summary(row, counts)
                    _require(counts["passed"] + counts["failed"] > 0)
                    _require(counts["failed"] or all(r[4] or r[5] == "todo" for r in cases))
                    summaries[file] = counts
                    cases = []
                continue
            _require(index < len(rows))
            tap = rows[index]
            index += 1
            if row[0] == "plan":
                _require(len(row) == 3 and all(type(n) is int for n in row[1:]) and row == tap)
                if row[1] == 0:
                    _require(not cases and summaries.keys() == targets)
            else:
                _require(len(row) == 10 and row[0] == "case" and row[:6] == tap[:6])
                _require(type(row[4]) is bool and all(type(row[i]) is int for i in (1, 2, 7, 8)))
                _require(isinstance(row[6], str) and isinstance(row[9], str))
                name = row[6].replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
                _require(name.replace("\\", "\\\\").replace("#", "\\#") == tap[6])
                cases.append(row)
    _require(done and summaries.keys() == targets and not cases)
    return summaries


def count(text, test, *, ledger=None, target=None):
    """Return zero on missing evidence, including a truncated but self-consistent TAP."""
    try:
        rows, totals = _parse(text)
        total = _tap_totals(rows, totals)
        _require(not total["failed"])
        if ledger is not None:
            _ledger(ledger, {target}, rows, total)
        else:
            # A textual sample alone cannot distinguish an empty file from a
            # single real test with that same name. Require runner evidence.
            names = [row[6] for row in rows if row[0] == "case"]
            if len(names) == 1:
                name = names[0].replace("\\", "/").removeprefix("./")
                if name == test or name.endswith("/" + test):
                    return 0
        return totals["pass"]
    except (OSError, TypeError, ValueError, IndexError, RecursionError, RuntimeError):
        return 0


def groups(tests):
    """Amortize CLI startup while keeping Node's process isolation per file."""
    batch, units = [], 0
    for test in tests:
        cost = len(test.encode("utf-16-le")) // 2 + 6
        if batch and (units + cost > 24576 or len(batch) == 24):
            yield batch
            batch, units = [], 0
        batch.append(test)
        units += cost
    if batch:
        yield batch


def execute_group(spawn, exe, repo, tests):
    with tempfile.TemporaryDirectory(prefix="chimera-node-") as scratch:
        path = Path(scratch) / "events.ndjson"
        argv = [exe, "--test", "--test-concurrency=1", "--test-reporter=tap", "--test-reporter-destination=stdout",
                "--test-reporter=" + _URI, "--test-reporter-destination=" + str(path),
                *["./" + test for test in tests]]
        result = spawn(argv)
        try:
            targets = {repo / test for test in tests}
            _require(len(targets) == len(tests) and not result.get("timed_out"))
            rows, totals = _parse(result.get("stdout") or "")
            counts = _tap_totals(rows, totals)
            observed = _ledger(path, targets, rows, counts)
            rc = int(bool(counts["failed"]))
            _require(result.get("exit_code") == rc and result.get("ok") is (rc == 0))
            return result, {test: observed[repo / test] for test in tests}
        except (OSError, TypeError, ValueError, IndexError, RecursionError, RuntimeError):
            return result, {}


def execute(spawn, exe, repo, test):
    result, evidence = execute_group(spawn, exe, repo, [test])
    count = evidence.get(test, {}).get("passed", 0) if result.get("ok") else 0
    return result, count
