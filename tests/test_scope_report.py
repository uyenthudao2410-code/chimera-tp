"""Tamper with one observation at a time using the published, offline fixtures."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import sys

import pytest

from scripts import verify_scope_report as report


@pytest.fixture(scope="module")
def dataset():
    return report.read()


@pytest.fixture(scope="module")
def evidence(dataset):
    return dataset["evidence"]


@pytest.mark.parametrize("strict", [False, True])
def test_cli_distinguishes_failed_budget_from_bad_evidence(strict, monkeypatch, capsys):
    flags = ["--require-targets"] if strict else []
    monkeypatch.setattr(sys, "argv", ["verify_scope_report.py", *flags])
    assert report.main() == (2 if strict else 0)
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["evidence_verified"] is True
    assert outcome["all_targets_met"] is False
    assert outcome["targets"]["accelerated_retirement_under_5s"] is False
    assert outcome["targets"]["live_resume_under_5s"] is False
    assert outcome["targets"]["live_edit_p95_under_3s"] is False


def test_replay_full_receipts(dataset):
    result = report.verify(dataset)
    assert result["nodes"]["linux"]["62e"]["passive"]["rss"]["n"] == 301
    assert result["rollup"]["shared_ring_kib"]["n"] == 11
    assert result["nodes"]["linux"]["61f"]["passive"]["rss"]["p95"] > 60
    assert result["checks"]["inventory"] == dict(transactions=6, rejected=2, skipped_silently=0)
    assert result["costs"]["startup"]["faster"] == 20
    assert result["costs"]["startup"]["candidate"]["cold_under_5s"] == 23
    assert result["web"] == result["web_linux"] == 27 and result["raw"]["n"] == 12
    assert result["live"]["62e"]["sdk"]["operations"] == 1350
    assert result["live"]["62e"]["dotnet"]["edit"]["p95"] > 3000
    assert result["idle"]["62b"]["deadline_met"] is False
    assert result["idle"]["62b"]["over_or_equal_5s"] == 4
    assert result["idle"]["62e"]["transactions"] == 192
    assert result["idle"]["62e"]["exits"] == 152
    assert result["idle"]["62e"]["over_or_equal_5s"] == 3
    assert result["foreground"]["all"]["edit"]["n"] == 32
    assert result["foreground"]["agent"]["resume"]["n"] == 4


@pytest.mark.parametrize("text", ['{"x":1,"x":2}', '{"x":{"a":1,"a":0}}', '[1e500]', '[NaN]', '[-Infinity]'])
def test_reject_nonportable_json(tmp_path, text):
    path = tmp_path / "measurement.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        report.read(path)


def test_reject_altered_goal_or_observation(dataset):
    summary = deepcopy(dataset["summary"])
    summary["rss_goal_50min"] = not summary["rss_goal_50min"]
    with pytest.raises(ValueError, match="summary"):
        report.verify(dict(dataset, summary=summary))
    # This change satisfies semantic checks but no longer matches the archive.
    code = deepcopy(dataset["evidence"]["code"])
    code["qa"]["linux"]["common"][0]["stdout_sha256"] = "0"*64
    with pytest.raises(ValueError, match="published"):
        report.verify(dict(dataset, evidence=dict(dataset["evidence"], code=code)))


@pytest.mark.parametrize("case", ["no_receipt", "other_pid", "boolean_exit", "twice", "failed_probe", "other_dll"])
def test_vstest_fallback_authenticates_startup(evidence, case):
    data = deepcopy(evidence["adapter"])
    first = data["controls"][0]
    build = first["build"]
    commands = first["commands"]
    startup, = [cmd for cmd in commands if cmd[0] == "csc.dll"]
    assert build["test_runner"] == "vstest" and startup[2] == build["startup_probe"]["pid"]
    if case == "no_receipt":
        del build["startup_probe"]
    elif case == "other_pid":
        startup[2] += 1
    elif case == "boolean_exit":
        startup[1] = False
    elif case == "twice":
        commands.append(startup.copy())
    elif case == "failed_probe":
        startup[1] = 1
    else:
        build["startup_probe"]["sha256"] = "b"*64
    with pytest.raises(ValueError, match="compiler startup"):
        report.check_adapter(data, "qa62b", report.perf.FIXTURE)


@pytest.mark.parametrize("case", ["boolean_exit", "compiler_pid", "adapter_pid", "missing_pid",
                                  "passed", "failed", "skipped", "exit_code"])
def test_warm_replay_validates_pids_and_integer_counts(evidence, case):
    data = deepcopy(evidence["adapter"])
    regression, = [row for row in data["controls"] if row["case"] == "regression"]
    commands = regression["commands"]
    assert commands[0][0] == "csc.dll" and "startup_probe" not in regression["build"]
    if case == "boolean_exit":
        commands[0][1] = False
    elif case == "compiler_pid":
        commands[0][2] = regression["build"]["compiler_pid"]
    elif case == "adapter_pid":
        commands[0][2] = commands[1][2]
    elif case == "missing_pid":
        for command in commands:
            command.pop()
    else:
        suite, = [s for s in regression["suites"] if s["tests"] == [report.graph.DIRECT]]
        suite[case] = bool(suite[case])
    with pytest.raises(ValueError):
        report.check_adapter(data, "qa62b", report.perf.FIXTURE)


def test_reject_boolean_as_fresh_test_count(evidence):
    data = deepcopy(evidence["fresh"])
    data["rows"][1]["suites"][report.graph.DIRECT] = True
    with pytest.raises(ValueError, match="fresh suite evidence"):
        report.check_freshness(data, "qa62b", report.perf.FIXTURE)


def test_cold_cost_journal_and_worker_are_independently_checked(evidence):
    data = deepcopy(evidence["costs"]["startup"])
    run = next(r for r in data["runs"] if r["arm"] == "candidate")
    run["session"]["rows"][0]["cache_hit"] = True
    with pytest.raises(ValueError, match="journal"):
        report._cost(data, "startup")
    raw = b"".join(report._encode(row, sort=False) + b"\n" for row in data["runs"])
    data["journal_sha256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises((AssertionError, ValueError)):
        report._cost(data, "startup")


@pytest.mark.parametrize("case", ["mtime", "witness", "damage", "order", "summary", "cache"])
@pytest.mark.parametrize("tag", ["62b", "62e"])
def test_deadline_miss_cannot_mask_incomplete_trial(evidence, tag, case):
    data = deepcopy(evidence["idle"][tag])
    run = next(r for r in data["runs"] if r["arm"] == "enabled")
    rows = run["rows"]
    if case == "mtime":
        rows[1]["source_ns"] += 1
    elif case == "witness":
        rows[2]["witness"] = rows[1]["witness"]
    elif case == "damage":
        rows[-2]["build"]["repair"]["sha256"] = "0"*64
    elif case == "order":
        data["runs"].reverse()
    elif case == "summary":
        data["summary"]["enabled"]["edit"]["max"] = 1
    else:
        rows[1]["cache_hit"] = True
    with pytest.raises(ValueError):
        report._idle(data, tag)


@pytest.mark.parametrize("field", ["VmSwap", "memory.swap.current", "SwapPss", "other_mapping_swap",
                                   "birth", "ticks", "VmRSS", "pid", "i", "at_ns"])
def test_rollup_uses_same_process_and_balances_each_page(evidence, field):
    rows = deepcopy(evidence["rollup"])
    rows[30][field] += 10_000_000_000 if field == "at_ns" else 1
    with pytest.raises(ValueError):
        report._rollup(rows, evidence["nodes"]["linux"])


@pytest.mark.parametrize("node", ["windows", "linux"])
def test_sample_loss_is_not_a_shorter_success(evidence, node):
    identity = evidence["nodes"][node]
    records = identity["passive"]["62e"]
    with pytest.raises(ValueError, match="incomplete"):
        report._passive(records[:-1], identity, node == "linux", True)
    with pytest.raises(ValueError):
        report._passive(records[:80]+[records[78]]+records[81:], identity, node == "linux", True)
    changed = dict(identity, post_sync=dict(identity["post_sync"], receipt_pid=1))
    with pytest.raises(ValueError, match="receipt"):
        report._deployment(node, changed)


def test_sdk_same_timestamp_is_bound_to_content(evidence):
    trace = deepcopy(evidence["sdk"]["62e"])
    trace["rows"][1]["digest"] = trace["rows"][0]["digest"]
    with pytest.raises(ValueError, match="SDK transaction"):
        report._sdk(trace, evidence["nodes"]["windows"])


def test_raw_result_cannot_replay_previous_version(evidence):
    data = deepcopy(evidence["raw"])
    data["rows"][3]["received"] = data["rows"][2]["received"]
    with pytest.raises(ValueError, match="content"):
        report._raw(data, evidence["nodes"]["linux"])


@pytest.mark.parametrize("kind", ["tests", "build", "race"])
def test_corrupt_evidence_must_not_turn_green(evidence, kind):
    data = deepcopy(evidence["facts"])
    case = {"tests": "both_short", "build": "lost_list", "race": "product_race"}[kind]
    row, = [r for r in data["rows"] if r["case"] == case]
    row.update(ok=True, error=None)
    with pytest.raises(ValueError, match="fact verdict"):
        report._facts(data)


@pytest.mark.parametrize("case", ["wal", "timestamps", "content", "order", "reply", "stream", "output"])
def test_lab_equivalence(evidence, case):
    data = deepcopy(evidence["lab"])
    warm = data["sync"]["trials"][1]["passes"][1]
    if case == "wal":
        warm["wal_bytes"] = 1
    elif case == "timestamps":
        warm["timestamps_sha256"] = "1"*64
    elif case == "content":
        warm["data_sha256"] = "3"*64
    elif case == "order":
        data["reads"][0], data["reads"][1] = data["reads"][1], data["reads"][0]
    elif case == "reply":
        data["reads"][0]["replies"] -= 1
    elif case == "stream":
        data["streaming"]["new"][2]["samples"][3]["at_terminal"] = [0]
    else:
        data["coedit"]["runs"][0]["result"] = "f"*64
    with pytest.raises(ValueError):
        report._lab(data)


@pytest.mark.parametrize("case", ["old_worker", "old_output", "skip", "cache", "unchained", "wrong_tool", "exit"])
def test_live_foreground_binds_actual_worker_and_tests(evidence, case):
    trial = deepcopy(evidence["foreground"][0])
    rows = trial["rows"]
    resumed = rows[-1]
    if case == "old_worker":
        resumed["created"] = rows[0]["created"]
    elif case == "old_output":
        resumed["build"]["artifacts_sha256"] = rows[0]["build"]["artifacts_sha256"]
    elif case == "skip":
        resumed["counts"][report.graph.INDIRECT] = [0, 0, 1]
    elif case == "cache":
        rows[3]["cache_hit"] = True
    elif case == "unchained":
        resumed["chained"] = False
    elif case == "wrong_tool":
        resumed["tool"] = "chimera_commit_verify"
    else:
        resumed["exit_s"] = .65
    with pytest.raises(ValueError):
        report._trial_live(trial, 0)


@pytest.mark.parametrize("node", ["linux", "windows"])
@pytest.mark.parametrize("case", ["loop", "duplicate", "wrong_origin", "discovery"])
def test_gateway_accepts_only_one_delivery(evidence, node, case):
    data = deepcopy(evidence["gateway"])
    cases = data[node]["cases"]
    if case == "loop":
        cases["b-only"]["visits"].append(["a", True, True])
    elif case == "duplicate":
        cases["common"]["delivered"].append(["b", "common"])
    elif case == "wrong_origin":
        cases["common"]["origin"] = "b"
    else:
        cases["returned"]["ids"].append("b-only")
    with pytest.raises(ValueError):
        report._gateway(data)


@pytest.mark.parametrize("case", ["different_package", "missing_guard", "swap", "quota", "old_content", "missing_test"])
def test_peer_web_requires_guard_and_actual_results(evidence, case):
    data = deepcopy(evidence["web_linux"])
    if case == "different_package":
        data["package"] = evidence["nodes"]["windows"]["package"]
    elif case == "missing_guard":
        data["guards"].pop()
    elif case == "swap":
        data["guards"][2]["limits"]["swap_max"] = 1
    elif case == "quota":
        data["admitted"]["limits"]["cpu_quota_pct"] = 200
    elif case == "old_content":
        data["rows"][0][1]["digest"] = data["rows"][0][0]["digest"]
    else:
        data["rows"][0][0]["suites"].pop()
    with pytest.raises((ValueError, AssertionError)):
        report._peer_web(data, evidence["nodes"]["linux"])
