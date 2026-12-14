"""Recompute the evidence gates for the C# graph rollout without building .NET."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

if __package__:
    from .measure_agent_residency import summarize as memory_summary
    from .measure_dotnet_graph import check_session, summarize
    from .measure_polyglot_verification import proof_matches
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from measure_agent_residency import summarize as memory_summary
    from measure_dotnet_graph import check_session, summarize
    from measure_polyglot_verification import proof_matches


DIRECT = "Direct.Tests/Direct.Tests.csproj"
INDIRECT = "Indirect.Tests/Indirect.Tests.csproj"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def check_ab(data, baseline, candidate):
    require(__debug__, "run with assertions enabled")
    pairs, edits = data["pairs"], data["edits"]
    rows = data["sessions"]
    require(pairs >= 3 and edits >= 4 and len(rows) == 4 * pairs, "incomplete A/B")
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    fixture_hash = hashlib.sha256(fixture.read_bytes()).hexdigest()
    hashes = {}
    for index, session in enumerate(rows):
        pair, offset = divmod(index, 4)
        route = "agent" if offset >= 2 else "direct"
        candidate_turn = bool((pair + offset // 2 + offset % 2) % 2)
        arm = "candidate" if candidate_turn else "baseline"
        where = f"{pair} {route} {arm}"
        require(session["pair"] == pair and session["route"] == route and session["arm"] == arm, where)
        require(session["release"] == (candidate if candidate_turn else baseline), "release mismatch")
        require(session["fixture_sha256"] == fixture_hash and session["restore_ms"] > 0, "fixture")
        try:
            check_session(session, edits)
        except AssertionError as exc:
            raise ValueError("invalid run " + where) from exc
        for row in session["rows"]:
            value, stamp = row["value"], row["source_sha256"]
            require(hashes.setdefault(value, stamp) == stamp, "nonidentical fixture content")
            if candidate_turn:
                info = row["build"]
                require(0 < info["test_ms"] <= row["ms"] and
                        0 < info["build_ms"] < row["ms"] and
                        info["build_ms"] + info["test_ms"] <= row["ms"] + .01, "phase time")
                require(row["phase"] != "edit" or row["ms"] < 5000, "edit deadline")
    summary = summarize(rows)
    require(data["summary"] == summary, "summary differs from raw samples")
    for route in ("direct", "agent"):
        for phase in ("edit", "repeat", "cold"):
            before = summary[route + "_baseline"][phase]["median_ms"]
            after = summary[route + "_candidate"][phase]["median_ms"]
            require(after < before, route + " " + phase + " regressed")
    return summary


def check_controls(data, epoch):
    expected = {
        None: {"repair_same_timestamp", "same_content_runs_tests", "public_api", "public_repair",
               "repair_after_output_race", "repaired_again", "recovery_after_build_error", "after_timeout"},
        "tests_failed": {"cold_indirect", "regression_same_timestamp", "stale_passing_copy",
                         "missing_reference", "public_constant", "race_regression"},
        "inputs_changed": {"selection_omitted", "source_race", "output_race"},
        "incomplete_selection": {"selection_truncated"},
        "restore_required": {"stale_restore"},
        "no_tests_run": {"omit_result", "foreign_assembly", "bad_counter", "skipped_only_suite",
                         "empty_suite", "wrong_execution", "partial_consistent"},
        "timeout": {"real_runner_timeout"},
        "build_failed": {"compile_error"},
    }
    controls = {case: error for error, cases in expected.items() for case in cases}
    rows = data["controls"]
    require(data["release"] == epoch and data["worker_closed"] is True, "controls lifetime")
    require(len(rows) == len(controls) and {r["control"] for r in rows} == controls.keys(), "controls missing")
    for row in rows:
        case = row["control"]
        error, commands = controls[case], row["commands"]
        require(row["error"] == row["expected_error"] == error and row["ok"] is (error is None), case)
        require(row["cache_hit"] is False and row["ms"] > 0, case)
        tests = [cmd[1] for cmd in commands if cmd[0] == "vstest.console.dll"]
        if error in (None, "tests_failed"):
            require(tests == [int(error is not None)] and
                    row["suites"] == {DIRECT: 1, INDIRECT: int(error is None)}, case)
        if error == "inputs_changed":
            require(row["retryable"] and tests == ([] if case == "selection_omitted" else [0]), case)
        if case in ("stale_passing_copy", "missing_reference"):
            require(row["build"]["recovery"] == "artifacts_changed" and
                    row["build"]["compiled_count"] == 4, case)
        if case == "public_constant":
            require({"Core", "Api"} <= set(row["build"]["compiled"]), case)
        if case in ("selection_truncated", "selection_omitted"):
            require(not commands, case)
        if case == "stale_restore":
            require(commands == [["--version", 0]], case)
        if case == "same_content_runs_tests":
            require(row["build"]["compiled_count"] == 0 and len(commands) == 2, case)
        if error == "no_tests_run":
            require(tests == [0], case)
            if case in ("skipped_only_suite", "empty_suite"):
                require(row["suites"] == {DIRECT: 1, INDIRECT: 0}, case)
            else:
                require(row["stage"] == "test_evidence" and not row["suites"], case)
        if case == "compile_error":
            require(not tests and commands[-1] == ["msbuild.dll", 1], case)
        if case == "real_runner_timeout":
            require(tests == [124] and row["stage"] == "test", case)
        if case in ("after_timeout", "recovery_after_build_error"):
            require(row["build"]["compiled_count"] == 4 and not row["build"]["compiler_reused"], case)


def check_live(live, epoch, pid):
    rows = live["rows"]
    require(live["epoch"] == epoch and live["pid"] == pid, "live process")
    require(live["worker_closed"] and 0 < live["idle_exit_s"] <= 60, "idle compiler")
    require(len(rows) == 6 and len({r["mtime_ns"] for r in rows}) == 1, "live timestamp")
    require(len({r["build"]["compiler_pid"] for r in rows}) == 1 and
            rows[0]["build"]["compiler_pid"] > 0, "compiler reuse")
    hashes, outputs = {}, {}
    for index, row in enumerate(rows):
        value = (2, 3, 2)[index % 3]
        info = row["build"]
        require(row["value"] == value and info["compiler_reused"] is bool(index), "live sequence")
        require(hashes.setdefault(value, row["source_sha256"]) == row["source_sha256"], "live source")
        require(outputs.setdefault(value, info["artifacts_sha256"]) == info["artifacts_sha256"],
                "live outputs")
    require(hashes[2] != hashes[3] and outputs[2] != outputs[3], "live mutation")
    for i, group in enumerate((rows[:3], rows[3:])):
        require(proof_matches(group, ["dotnet"]), "live xUnit proof")
        for j, row in enumerate(group):
            require(row["target"] == [DIRECT, INDIRECT], "live suites")
            require(row["route"] == ("agent" if i else "direct"), "live route")
            phase = "edit" if j else "repeat" if i else "cold"
            require(row["phase"] == phase and 0 < row["ms"] and
                    (phase != "edit" or row["ms"] < 5000), "live edit deadline")
            expected = 1 if j else 0 if i else 4
            compiled = ["Core"] if j else [] if i else ["Api", "Core", "Direct.Tests", "Indirect.Tests"]
            require(row["build"]["compiled_count"] == expected and row["worker_rss_mib"] > 0
                    and row["build"]["compiled"] == compiled, "live build scope")
            require(0 < row["daemon"]["rss"] < 80, "live daemon budget")


def check_memory(data, linux, epoch, pid=None):
    rows = data["rows"]
    require(len(rows) == 301 and rows[-1]["t"] >= 900 and data["epoch"] == epoch, "observation window")
    if pid is not None:
        require(data["pid"] == pid, "observation PID")
    require(data["passed"] is True and memory_summary(rows) == data["summary"], "memory summary")
    for i, row in enumerate(rows):
        require(0 <= row["t"] - 3 * i < 3, "sample interval")
        require(row["ok"] and row["tools"] == 6 and row["apps"][0] >= (6 if linux else 4), "availability")
        require(row["files"] >= 2818 and row["repos"] >= 26 and (i % 5 or (row["hits"] or 0) > 0), "index")
        require(0 < row["rss"] < (60 if linux else 80) and
                0 < row["private"] < (50 if linux else 100) and row["tree"] >= row["rss"], "daemon memory")
        require(row["peak"] >= row["rss"] and (pid is None or row["peak"] < 80), "daemon peak")
        require(math.isfinite(row["ms"]) and row["ms"] > 0 and (not linux or row["swap"] == 0), "service")


def _tree_digest(rows, overrides):
    """Recompute ReleaseConductor's ordered tree hash, including host-local files."""
    files = dict(rows)
    require(len(files) == len(rows) and overrides.keys() <= files.keys(), "manifest entries")
    files.update(overrides)
    tree = hashlib.sha256()
    for name, digest in files.items():
        require(name.endswith(".py") and re.fullmatch(r"[0-9a-f]{64}", digest), "file digest")
        tree.update(f"{name}:{digest}\n".encode())
    return tree.hexdigest()


def check_packages(data):
    release, baseline = data["release"], data["baseline"]
    host = data["svhome_package"]
    require(host["base"] == release["epoch"] and host["epoch"] == release["epoch"] + "_svhome",
            "host epoch")
    paths = {"chimera_tp/apex_synergy.py", "chimera_tp/omega_spine/quota_shield.py",
             "chimera_tp/platform/aeon_dynamo.py", "chimera_tp/platform/egress_membrane.py"}
    require(host["unchanged_overrides"].keys() == host["base_file_hashes"].keys() == paths,
            "host file set")
    overrides = {k.removeprefix("chimera_tp/"): v for k, v in host["unchanged_overrides"].items()}
    for stage, common, observed in ((baseline, host["old_recorded"], host["old_observed"]),
                                    (release, host["common_sha256"], host["package_sha256"])):
        rows = stage["manifest"]
        require(_tree_digest(rows, {}) == common == stage["package_sha256"], "common tree")
        require(_tree_digest(rows, overrides) == observed != common, "preserved host tree")
        for name, digest in host["base_file_hashes"].items():
            require(dict(rows)[name.removeprefix("chimera_tp/")] == digest
                    and digest != host["unchanged_overrides"][name], "host digest")
    require(len(release["manifest"]) == host["py_files"] == host["shared_files"] + len(paths),
            "host parity")
    require(release["wheel"]["hook_sha256"] == release["hook_sha256"]
            and release["wheel"]["matching"] == host["py_files"] + 1, "wheel parity")


def check_replays(data):
    for host in ("win", "linux"):
        kinds = ["mjs", "mts", "js", "ts", "cjs", "cts", "batch", "interpolation"]
        if host == "win":
            kinds.append("dotnet")
        proof = data["replays"][host]
        require(proof["epoch"] == data["nodes"][host]["epoch"] and proof["kinds"] == kinds,
                "polyglot scope")
        for route in ("direct", "agent"):
            require(proof_matches(proof[route], kinds), "polyglot replay")


def verify(data):
    require(data["schema"] == "chimera.dotnet-graph.v1", "report schema")
    release = data["release"]
    epoch, baseline = release["epoch"], data["baseline"]["epoch"]
    require(epoch != baseline and re.fullmatch(r"[0-9a-f]{40}", release["commit"]), "release identity")
    require(re.fullmatch(r"[0-9a-f]{64}", release["package_sha256"]) and
            re.fullmatch(r"[0-9a-f]{64}", release["hook_sha256"]), "package identity")
    check_packages(data)
    check_replays(data)
    for host in ("win", "linux"):
        node = data["nodes"][host]
        package = release if host == "win" else data["svhome_package"]
        require(node["epoch"] == package["epoch"] and node["rollback_epoch"] == baseline, "rollout")
        require(node["receipt_pid"] == node["pid"] and node["git_head"] == release["commit"], "node identity")
        require(node["package_sha256"] == package["package_sha256"] and
                node["hook_sha256"] == release["hook_sha256"], "node content")
        require(node["tools"] == 6 and node["compact_bytes"] == 9923 and node["default_bytes"] == 10676,
                "tool surface")
        require(node["ok"] and not node["rolled_back"] and
                node["pid"] != data["before"][host]["pid"], "rollout receipt")
        check_memory(data["before"][host], host == "linux", baseline)
        check_memory(data["after"][host], host == "linux", node["epoch"], node["pid"])
        suite = data["checks"][host]
        groups = suite["groups"]
        require(suite["exit"] == 0 and suite["passed"] > 0 and groups
                and all(group["exit"] == 0 for group in groups.values())
                and all(suite[key] == sum(group[key] for group in groups.values())
                        for key in ("passed", "skipped", "subtests")), "regression " + host)
    linux = data["nodes"]["linux"]
    require(linux["allocator_active"] and linux["restarts"] == 0 and linux["service"] == "active"
            and linux["current_link"] == linux["epoch"], "svhome service")
    require(data["nodes"]["win"]["session_parity"] and data["nodes"]["win"]["task_no_limit"],
            "Windows task")
    check_live(data["live"], epoch, data["nodes"]["win"]["pid"])
    check_controls(data["controls"], epoch)
    return check_ab(data["ab"], baseline, epoch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    data = json.loads(args.report.read_text("utf-8"))
    result = verify(data)
    print(json.dumps(dict(ok=True, summary=result, controls=len(data["controls"]["controls"]))))


if __name__ == "__main__":
    main()
