"""TAP row, plan, per-file event and aggregate checks with real Node output."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from chimera_tp.omega_spine import node_tap as tap

FILE = "release.test.cjs"
TAP = """TAP version 13
# Subtest: nested
    # Subtest: one
    ok 1 - one
      ---
      duration_ms: 0.6309
      type: 'test'
      ...
    # Subtest: two
    ok 2 - two
      ---
      duration_ms: 0.1394
      type: 'test'
      ...
    1..2
ok 1 - nested
  ---
  duration_ms: 1.8685
  type: 'suite'
  ...
1..1
# tests 2
# suites 1
# pass 2
# fail 0
# cancelled 0
# skipped 0
# todo 0
# duration_ms 86.484
"""


def ledger(tmp_path):
    target = tmp_path / FILE
    counts = dict(tests=2, suites=1, topLevel=1, passed=2, failed=0, skipped=0, cancelled=0, todo=0)
    return [
        ["case", 1, 1, "test", True, "", "one", 2, 1, str(target)],
        ["case", 1, 2, "test", True, "", "two", 3, 1, str(target)],
        ["plan", 1, 2],
        ["case", 0, 1, "suite", True, "", "nested", 1, 0, str(target)],
        ["summary", str(target), True, counts],
        ["plan", 0, 1],
        ["summary", "", True, counts.copy()],
    ]


def count(tmp_path, events, text=TAP):
    path = tmp_path / "rows"
    path.write_text("\n".join(json.dumps(r) for r in events))
    return tap.count(text, FILE, ledger=path, target=tmp_path / FILE)


def test_nested_matches_both_channels(tmp_path):
    assert count(tmp_path, ledger(tmp_path)) == 2


@pytest.mark.parametrize(("old", "new"), [
    ("TAP version 13", ""), ("    # Subtest: two\n", ""), ("    ok 2 - two\n", ""),
    ("ok 2 - two", "not ok 2 - two"), ("ok 2 - two", "ok 1 - two"),
    ("ok 2 - two", "ok 2 - one"), ("ok 2 - two", "ok 2 - two # SKIP"),
    ("ok 2 - two", "ok 2 - two # TODO"), ("    1..2\n", ""), ("1..2", "1..1"),
    ("1..1\n", ""), ("1..1", "1..1\n1..1"), ("1..1", "1..2"),
    ("type: 'suite'", "type: 'test'"), ("type: 'test'", "type: 'unknown'"),
    ("# pass 2", "# pass 2\n# pass 2"), ("# pass 2", "# pass 1"),
    ("# tests 2", "# tests 3"), ("# suites 1", "# suites 2"), ("# fail 0", "# fail 1"),
    ("# skipped 0", "# skipped 1"), ("# todo 0", "# todo 1"), ("# cancelled 0", "# cancelled 1"),
    ("# duration_ms 86.484", ""), ("# duration_ms 86.484", "# duration_ms nan"),
    ("    1..2", "    Bail out!\n    1..2"), ("# pass 2", "garbage\n# pass 2"),
])
def test_partial_or_contradictory_tap_never_proves_success(tmp_path, old, new):
    assert old in TAP
    assert not count(tmp_path, ledger(tmp_path), TAP.replace(old, new, 1))


@pytest.mark.parametrize("index", range(7))
def test_any_missing_runner_event_blocks_success(tmp_path, index):
    events = ledger(tmp_path)
    events.pop(index)
    assert not count(tmp_path, events)


@pytest.mark.parametrize(("row", "field", "value"), [
    (0, 1, 0), (0, 2, 2), (1, 3, "suite"), (1, 4, False), (1, 5, "todo"), (1, 6, "other"),
    (1, 7, 2), (1, 8, 0), (2, 2, 3), (4, 1, "other"), (4, 2, False), (4, 3, {}),
    (5, 2, 0), (6, 1, "other"), (6, 2, False), (6, 3, {}),
])
def test_events_and_file_must_agree(tmp_path, row, field, value):
    events = ledger(tmp_path)
    events[row][field] = value
    assert not count(tmp_path, events)


def test_partial_report_with_self_consistent_counts(tmp_path):
    short = TAP[:TAP.index("    # Subtest: two")] + TAP[TAP.index("    1..2"):]
    short = short.replace("1..2", "1..1").replace("# pass 2", "# pass 1").replace("# tests 2", "# tests 1")
    assert tap.count(short, FILE) == 1
    assert not count(tmp_path, ledger(tmp_path), short)


def test_malformed_stream_is_not_a_success(tmp_path):
    path = tmp_path / "bad"
    for data in (b"", b"\xff", b"[]", b"null", b"[", b"[1]", b"{}"):
        path.write_bytes(data)
        assert not tap.count(TAP, FILE, ledger=path, target=tmp_path / FILE)


@pytest.mark.parametrize(("body", "passed"), [
    ("", 0),
    ("test('release.test.cjs',()=>{});", 1),
    ("test.skip('one',()=>{});test.todo('later');", 0),
    ("test('one',()=>{});test.skip('skipped');test.todo('two');", 1),
    ("test('one',()=>{});test('two',{todo:true},()=>{throw Error()});", 1),
    ("describe('nested',()=>{test('one',()=>{});test('two',()=>{});});", 2),
    ("test('outer',async t=>{await t.test('inner',()=>{});});", 2),
    ("test('hello # world',t=>{console.log('ok 1 - fake');t.diagnostic('diag')});", 1),
    ("test('one',()=>{});test('two',()=>{throw Error()});", 0),
])
def test_live_runner(tmp_path, body, passed):
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    if sys.platform.startswith("linux"):
        from chimera_tp.platform.peer_guard import in_verified_slot
        if not in_verified_slot():
            pytest.skip("requires receiver admission")
    (tmp_path / FILE).write_text("const {test,describe}=require('node:test');" + body, encoding="utf-8")
    commands = []

    def run(argv):
        commands.append(argv)
        cp = subprocess.run(argv, cwd=tmp_path, timeout=10, capture_output=True, text=True)
        return dict(ok=cp.returncode == 0, exit_code=cp.returncode, stdout=cp.stdout, stderr=cp.stderr)

    result, actual = tap.execute(run, node, tmp_path, FILE)
    assert actual == passed, result
    assert len(commands) == 1 and not Path(commands[0][-2].split("=", 1)[1]).exists()


def test_group_boundaries_use_windows_utf16_and_count():
    names = [str(i) for i in range(49)]
    assert list(tap.groups(names)) == [names[:24], names[24:48], names[48:]]
    long = "\U0001f600" * 6142
    assert list(tap.groups([long, long])) == [[long], [long]]
    assert list(tap.groups([])) == []


@pytest.fixture
def runner(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node")
    if sys.platform.startswith("linux"):
        from chimera_tp.platform.peer_guard import in_verified_slot
        if not in_verified_slot():
            pytest.skip("requires receiver admission")
    tests = ["zeta.test.cjs", "alpha.test.cjs"]
    header = "const {test,describe}=require('node:test');"

    def execute(first, second, mutate=None):
        for file, body in zip(tests, [first, second]):
            (tmp_path / file).write_text(header + body, encoding="utf8")
        commands = []

        def run(argv):
            commands.append(argv)
            cp = subprocess.run(argv, cwd=tmp_path, timeout=10, capture_output=True,
                                encoding="utf-8", errors="strict")
            events = Path(argv[-3].split("=", 1)[1])
            if mutate:
                rows = [json.loads(line) for line in events.read_text(encoding="utf8").splitlines()]
                mutate(rows)
                events.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
            return dict(ok=cp.returncode == 0, exit_code=cp.returncode, stdout=cp.stdout, stderr=cp.stderr)

        result, evidence = tap.execute_group(run, node, tmp_path, tests)
        assert len(commands) == 1 and commands[0][-2:] == ["./" + name for name in tests]
        assert not Path(commands[0][-3].split("=", 1)[1]).exists()
        return result, evidence

    return execute


@pytest.mark.parametrize("fail", [False, True])
def test_batch_isolates_files_and_keeps_the_requested_order(runner, fail, tmp_path):
    first = r"""
        const fs = require('node:fs');
        fs.appendFileSync('witness', process.pid + '\n');
        test('one\ntwo\tend \\slash # yes\rdeed',()=>{BODY});
    """.replace("BODY", "throw Error('bad');" if fail else "")
    second = """
        require('node:fs').appendFileSync('witness', process.pid + '\\n');
        describe('nested',()=>{test('one',()=>{});test('two',()=>{});test.skip('skip');});
    """
    result, evidence = runner(first, second)
    pids = (tmp_path / "witness").read_text().splitlines()
    assert len(pids) == len(set(pids)) == 2
    assert result["ok"] is (not fail), result
    assert list(evidence) == ["zeta.test.cjs", "alpha.test.cjs"], result
    assert evidence["zeta.test.cjs"]["failed"] == int(fail)
    assert evidence["zeta.test.cjs"]["passed"] == int(not fail)
    assert evidence["alpha.test.cjs"]["passed"] == 2
    assert evidence["alpha.test.cjs"]["skipped"] == 1


@pytest.mark.parametrize("empty", ["", "test.skip('only');", "test.todo('only');",
                                   "test('pending',{signal:AbortSignal.abort()},()=>{});"])
def test_no_partial_batch_success(runner, empty):
    _, evidence = runner("test('real',()=>{});", empty)
    assert not evidence


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "foreign", "swap", "cancel", "summary", "outcome", "plan"])
def test_batch_requires_a_complete_proof_per_file(runner, mutation):
    def change(rows):
        left, right = [i for i, row in enumerate(rows) if row[0] == "summary" and row[1]]
        if mutation == "missing":
            rows.pop(left)
        elif mutation == "duplicate":
            rows[right][1] = rows[left][1]
        elif mutation == "swap":
            rows[left][1], rows[right][1] = rows[right][1], rows[left][1]
        elif mutation == "foreign":
            rows[right][1] += ".other"
        elif mutation == "cancel":
            rows[left][3]["cancelled"] = 1
        elif mutation == "summary":
            rows.pop()
        elif mutation == "outcome":
            rows[0][4] = False
        elif mutation == "plan":
            rows.pop(-2)

    result, evidence = runner("test('one',()=>{});", "test('two',()=>{});", change)
    assert result["ok"] and not evidence
