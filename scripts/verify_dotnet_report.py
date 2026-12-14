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
    from .check_dotnet_test_freshness import EXTRA_TEST
    from .measure_agent_residency import summarize as memory_summary
    from .measure_dotnet_graph import check_session, summarize
    from .measure_polyglot_verification import proof_matches
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_dotnet_test_freshness import EXTRA_TEST
    from measure_agent_residency import summarize as memory_summary
    from measure_dotnet_graph import check_session, summarize
    from measure_polyglot_verification import proof_matches


DIRECT = "Direct.Tests/Direct.Tests.csproj"
INDIRECT = "Indirect.Tests/Indirect.Tests.csproj"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _audit_pairs(data, baseline, candidate):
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
    summary = summarize(rows)
    require(data["summary"] == summary, "summary differs from raw samples")
    for route in ("direct", "agent"):
        for phase in ("edit", "repeat", "cold"):
            before = summary[route + "_baseline"][phase]["median_ms"]
            after = summary[route + "_candidate"][phase]["median_ms"]
            require(after < before, route + " " + phase + " regressed")
    return summary


def check_ab(data, baseline, candidate):
    summary = _audit_pairs(data, baseline, candidate)
    for session in data["sessions"]:
        if session["arm"] == "candidate":
            for row in session["rows"]:
                require(row["phase"] != "edit" or row["ms"] < 5000, "edit deadline")
                check_sdk(row["build"], row["phase"] == "cold")
    return summary


def check_sdk(info, cold):
    require(info.get("sdk_source") == ("cli" if cold else "verified_layout"), "SDK selection")
    require(info.get("compiler_reused") is (not cold), "SDK worker proof")


def check_history(history, baseline, candidate):
    """A rejected release is evidence of misses, never a promotion candidate."""
    prior = history["epoch"]
    ab = history["ab"]
    require(prior not in {baseline, candidate} and ab["pairs"] == ab["edits"] == 4, "prior run")
    _audit_pairs(ab, baseline, prior)
    misses = []
    for session in ab["sessions"]:
        if session["arm"] != "candidate":
            continue
        for i, row in enumerate(session["rows"]):
            require("sdk_source" not in row["build"] and row["commands"][0]["command"] == "--version",
                    "prior SDK protocol")
            if row["phase"] != "cold" and row["ms"] >= 5000:
                misses.append([session["pair"], session["route"], i, row["phase"], row["ms"]])
    require(history["misses"] == misses and sum(m[3] == "edit" for m in misses) == 2
            and sum(m[3] == "repeat" for m in misses) == 1, "prior deadline evidence")
    require(re.fullmatch(r"[0-9a-f]{64}", history["package_sha256"]), "prior package")
    probe = history["probe"]
    require(len(probe) >= 2 and probe[0][0] == 0 and probe[-1][0] >= 30 and
            all(row["job"] and row["nice"] == 0x4000 and row["weight"] == 2 and row["flags"] == 3
                and row["cores"] > 0 and not row["eco"] and not row["control"] for _, row in probe),
            "compiler scheduling observation")
    trials = history["scheduler"]
    require([t["mode"] for t in trials] ==
            ["current", "inherited", "inherited", "current", "inherited", "current"], "scheduler order")
    for trial in trials:
        session = trial["results"]
        require(session["release"] == prior and session["route"] == "agent" and session["arm"] == "candidate"
                and session["fixture_sha256"] == ab["sessions"][0]["fixture_sha256"], "scheduler run")
        try:
            check_session(session, 4)
        except AssertionError as exc:
            raise ValueError("scheduler evidence") from exc


def check_controls(data, epoch):
    expected = {
        None: {"repair_same_timestamp", "same_content_runs_tests", "public_api", "public_repair",
               "repair_after_output_race", "repaired_again", "recovery_after_build_error", "after_timeout",
               "recover_stale_dll_pair", "recover_stale_pdb", "recover_pdb_bitflip", "recover_during_compile",
               "full_build_equivalence", "add_source", "remove_source", "disabled_replay_seed",
               "recover_replay", "recover_stale_msbuild_pair", "recover_stale_command",
               "external_path_added", "external_content_only", "after_external_race",
               "pinned_sdk", "pinned_sdk_repeat", "unpinned_sdk"},
        "tests_failed": {"cold_indirect", "regression_same_timestamp", "stale_passing_copy",
                         "missing_reference", "public_constant", "race_regression", "disabled_replay_edit"},
        "inputs_changed": {"selection_omitted", "source_race", "output_race", "during_compile", "external_race", "sdk_race"},
        "unverified_build": {"stale_dll_pair", "stale_pdb", "pdb_bitflip", "stale_msbuild_pair",
                             "stale_command"},
        "incomplete_selection": {"selection_truncated"},
        "restore_required": {"stale_restore"},
        "no_tests_run": {"omit_result", "foreign_assembly", "bad_counter", "skipped_only_suite",
                         "empty_suite", "wrong_execution", "partial_consistent", "partial_truncated",
                         "duplicate_summary"},
        "timeout": {"real_runner_timeout"},
        "build_failed": {"compile_error"},
    }
    controls = {case: error for error, cases in expected.items() for case in cases}
    rows = data["controls"]
    require(data["release"] == epoch and data["worker_closed"] is True, "controls lifetime")
    require(len(rows) == len(controls) and {r["control"] for r in rows} == controls.keys(), "controls missing")
    proofs = {row["control"]: row["build"] for row in rows}
    for row in rows:
        case = row["control"]
        error, commands = controls[case], row["commands"]
        require(row["error"] == row["expected_error"] == error and row["ok"] is (error is None), case)
        require(row["cache_hit"] is False and row["ms"] > 0, case)
        if proofs[case]:
            pinned = case in ("pinned_sdk", "pinned_sdk_repeat")
            probe = pinned or not proofs[case].get("compiler_reused")
            require(proofs[case]["sdk_source"] == ("cli" if probe else "verified_layout"), case)
            require([cmd for cmd in commands if cmd[0] == "--version"] == (
                [["--version", 0]] if probe else []), case)
            if probe:
                require(commands[0] == ["--version", 0], case)
                commands = commands[1:]
        tests = [cmd[1] for cmd in commands if cmd[0] == "vstest.console.dll"]
        if error in (None, "tests_failed"):
            require(tests == [int(error is not None)] and
                    row["suites"] == {DIRECT: 1, INDIRECT: int(error is None)}, case)
        if error == "inputs_changed":
            no_run = case in ("selection_omitted", "during_compile")
            require(row["retryable"] and tests == ([] if no_run else [0]), case)
        if error == "unverified_build" or case == "during_compile":
            msbuild = case in ("stale_msbuild_pair", "stale_command")
            builds = [["msbuild.dll", 0]] * 2 if msbuild else [["csc.dll", 0]]
            require(commands == builds and row["stage"] == "build"
                    and not row["suites"], case)
        if case == "disabled_replay_edit":
            require(commands[0] == ["msbuild.dll", 0] and "replay" not in proofs[case]
                    and proofs[case]["compiler_reused"] and proofs[case]["compiled"] == ["Core"], case)
        if case == "full_build_equivalence" or case.startswith("recover_"):
            require(proofs[case]["compiled_count"] == 4 and not proofs[case]["compiler_reused"]
                    and commands[0] == ["msbuild.dll", 0] and proofs[case]["artifacts_sha256"] ==
                    proofs["repair_same_timestamp"]["artifacts_sha256"], case)
        if case in ("repair_same_timestamp", "regression_same_timestamp"):
            require(proofs[case]["replay"] == "verified" and proofs[case]["compiled"] == ["Core"]
                    and commands[0] == ["csc.dll", 0], case)
        if case == "regression_same_timestamp":
            require(proofs[case]["artifacts_sha256"] == proofs["cold_indirect"]["artifacts_sha256"], case)
        if case in ("add_source", "remove_source"):
            require(proofs[case]["replay"] == "input_shape" and commands[0] == ["msbuild.dll", 0], case)
        if case in ("stale_passing_copy", "missing_reference"):
            require(row["build"]["recovery"] == "artifacts_changed" and
                    row["build"]["compiled_count"] == 4, case)
        if case == "public_constant":
            require({"Core", "Api"} <= set(row["build"]["compiled"])
                    and row["build"]["replay"] == "reference_changed"
                    and commands[:2] == [["csc.dll", 0], ["msbuild.dll", 0]], case)
        if case in ("selection_truncated", "selection_omitted"):
            require(not commands, case)
        if case == "stale_restore":
            require(row["commands"] == [["--version", 0]] and not commands, case)
        if case in ("pinned_sdk", "unpinned_sdk"):
            require(proofs[case]["compiled_count"] == 4 and not proofs[case]["compiler_reused"]
                    and commands == [["msbuild.dll", 0], ["vstest.console.dll", 0]], case)
        if case in ("pinned_sdk_repeat", "sdk_race"):
            require(proofs[case]["compiler_reused"] and proofs[case]["compiled"] == []
                    and commands == [["vstest.console.dll", 0]], case)
        if case in ("same_content_runs_tests", "external_content_only", "external_race"):
            require(row["build"]["compiled_count"] == 0 and row["build"]["compiler_reused"]
                    and commands == [["vstest.console.dll", 0]], case)
            if case != "same_content_runs_tests":
                require(proofs[case]["compiler_pid"] == proofs["external_path_added"]["compiler_pid"], case)
        if error == "no_tests_run":
            require(tests == [0], case)
            if case in ("skipped_only_suite", "empty_suite"):
                require(row["suites"] == {DIRECT: 1, INDIRECT: 0}, case)
            else:
                require(row["stage"] == "test_evidence" and not row["suites"], case)
        if case == "compile_error":
            require(not tests and commands[-1] in (["msbuild.dll", 1], ["csc.dll", 1]), case)
        if case == "real_runner_timeout":
            require(tests == [124] and row["stage"] == "test", case)
        if case in ("after_timeout", "recovery_after_build_error", "external_path_added", "after_external_race"):
            require(row["build"]["compiled_count"] == 4 and not row["build"]["compiler_reused"], case)


def check_mixed(data, epoch, *, optimized):
    sequence = [(2, 2), (3, 2), (3, 3), (2, 3), (3, 3), (2, 2)]
    rows = data["rows"]
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    require(data["fixture_sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest(), "mixed fixture")
    require(data["epoch"] == epoch and len(rows) == 12 and data["workers_closed"] is True, "mixed run")
    require(len({tuple(r["mtime_ns"]) for r in rows}) == 1 and len(rows[0]["mtime_ns"]) == 2,
            "mixed timestamp")
    workers, stamps = set(), {}
    sources = [{}, {}]
    for i, (row, values) in enumerate(zip(rows, sequence * 2)):
        value, module = values
        expected = value == module == 3
        require((row["value"], row["module"]) == values and row["ok"] is expected, "mixed inputs")
        require(row["error"] == (None if expected else "tests_failed"), "mixed status")
        require(row["runner"] == "polyglot" and row["cache_hit"] is False and
                row["mode"] == "content_graph" and row["route"] == ("direct" if i < 6 else "agent"),
                "mixed runner")
        require(row["suites"] == {DIRECT: 1, INDIRECT: int(value == 3), "direct.test.cjs": 1,
                                  "indirect.test.cjs": int(module == 3)}, "mixed suite missing")
        require(0 < row["ms"] < math.inf and (not optimized or not i or row["ms"] < 5000), "mixed deadline")
        info = row["build"]
        pid = info["compiler_pid"]
        workers.add(pid)
        previous = rows[i - 1] if i else None
        cold = not i or (not optimized and previous["module"] != module)
        if optimized:
            check_sdk(info, cold)
        leaf = not cold and value != previous["value"]
        compiled = ["Api", "Core", "Direct.Tests", "Indirect.Tests"] if cold else ["Core"] if leaf else []
        require(info["compiled"] == compiled and info["compiled_count"] == len(compiled)
                and (info.get("replay") == "verified") == leaf, "mixed build scope")
        require(pid > 0 and info["compiler_reused"] is (not cold)
                and (cold or pid == previous["build"]["compiler_pid"]), "mixed compiler")
        require(stamps.setdefault(value, info["artifacts_sha256"]) == info["artifacts_sha256"], "mixed artifact")
        require(len(row["source_sha256"]) == 2, "mixed source")
        for index, stamp in enumerate(row["source_sha256"]):
            require(sources[index].setdefault(values[index], stamp) == stamp, "mixed source identity")
    require(len(workers) == data["workers"] == (1 if optimized else 5), "mixed worker count")
    require(stamps[2] != stamps[3] and all(h[2] != h[3] for h in sources), "mixed mutation")
    return sources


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
        check_sdk(info, not index)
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
            require((row["build"].get("replay") == "verified") == (phase == "edit"), "live replay")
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
    require(data["criteria"] == dict(epoch=epoch, samples=301, interval=3.0,
                                     rss_below=60 if linux else 80, private_below=50 if linux else 100,
                                     peak_below=80 if pid is not None else None, min_online=6 if linux else 4,
                                     min_files=2818, min_repos=26, require_hits=True, no_swap=linux)
            and not any(data["exceeded"].values()), "measurement limits")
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
    require(release["receiver_exact_files"] == host["extracted"] == host["py_files"] + 3
            and host["mcp_tools"] == 6 and host["native_and_data_verified"] == 7, "receiver parity")
    require(release["wire_bytes"] > 0 and all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in
            (release["wire_sha256"], release["wheel"]["sha256"], host["archive_sha256"])), "archive identity")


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
            for row in proof[route]:
                kind = row["kind"]
                target = [f"z.test.{kind}"]
                if kind == "dotnet":
                    target = [DIRECT, INDIRECT]
                elif kind in ("batch", "interpolation"):
                    target = ["direct.test.cjs", "indirect.test.cjs"]
                require(row["target"] == target and 0 < row["ms"] < math.inf, "polyglot fixture suite")
            if host == "win":
                require(all(0 < row["ms"] < 5000 for row in proof[route][-2:]), "post-Node edit deadline")


def check_freshness(data, epoch, ab):
    """Test-side writes must advance even when no output file changes."""
    rows = data["rows"]
    values = "323323"
    require(data["epoch"] == epoch and data["worker_closed"] is True
            and len(rows) == len(values), "fresh test run")
    require(data["fixture_sha256"] == ab["sessions"][0]["fixture_sha256"]
            and data["test_sha256"] == hashlib.sha256(EXTRA_TEST.encode()).hexdigest(), "witness test")
    require(len({row["mtime_ns"] for row in rows}) == 1
            and type(rows[0]["mtime_ns"]) is int, "witness input timestamp")
    first = rows[0]["build"]
    require(first["compiler_pid"] > 0 and re.fullmatch(r"[0-9a-f]{64}", first["artifacts_sha256"]),
            "witness build")
    for i, (row, value) in enumerate(zip(rows, values)):
        info = row["build"]
        check_sdk(info, not i)
        passed = value == "3"
        require(row["value"] == value and row["witness"] == values[:i + 1], "fresh execution witness")
        require(row["route"] == ("direct" if i < 3 else "agent") and row["mode"] == "content_graph"
                and row["cache_hit"] is False and 0 < row["ms"] < math.inf, "fresh run mode")
        require(row["ok"] is passed and row["error"] == (None if passed else "tests_failed")
                and sorted(row["tests"]) == [DIRECT, INDIRECT]
                and row["suites"] == {DIRECT: 1, INDIRECT: 1 + int(passed)}, "fresh suite evidence")
        compiled = [] if i else ["Api", "Core", "Direct.Tests", "Indirect.Tests"]
        require(info["compiled"] == info["forced"] == compiled and info["projects"] == 4
                and info["compiled_count"] == len(compiled) == 4 - info["reused_count"]
                and info["artifacts_sha256"] == first["artifacts_sha256"]
                and info["compiler_pid"] == first["compiler_pid"], "identical tested products")
        setup = [] if i else [["--version", 0], ["msbuild.dll", 0]]
        require(row["commands"] == [*setup, ["vstest.console.dll", int(not passed)]]
                and 0 < info["test_ms"] <= row["ms"], "fresh VSTest invocation")


def check_startup(data, host):
    """Report app registration separately from the steady-state window."""
    node = data["nodes"][host]
    history = data["warm_apps"][host]
    samples = list(history["samples"])
    if host == "linux":
        samples.append(history["ready"])
    expected, total = data["preflight"][host]["apps"]
    require(len(samples) >= 2 and 0 <= history["first"] < expected <= total
            and node["status"]["apps"] == [expected, total], "app coverage")
    age = 0
    for i, sample in enumerate(samples):
        require(sample["pid"] == node["pid"] and age < sample["age_s"] < math.inf, "startup identity")
        require(0 <= sample["apps"] <= total and (sample["apps"] == expected) == (i == len(samples) - 1),
                "first observed recovery")
        age = sample["age_s"]


def check_stability(data, epoch, ab):
    references = {row["value"]: row["source_sha256"] for row in ab["sessions"][0]["rows"]}
    require(set(data) == {"direct", "agent"}, "missing sustained edit run")
    for route, run in data.items():
        require(run["release"] == epoch and run["arm"] == "candidate" and run["route"] == route
                and run["fixture_sha256"] == ab["sessions"][0]["fixture_sha256"], "sustained session")
        try:
            check_session(run, 12)
        except AssertionError as exc:
            raise ValueError("invalid sustained session") from exc
        for row in run["rows"]:
            require(row["source_sha256"] == references[row["value"]], "sustained content mismatch")
            require(row["phase"] != "edit" or row["ms"] < 5000, "sustained edit deadline")
            check_sdk(row["build"], row["phase"] == "cold")


def check_admission(health, starting):
    limits = health["limits"]
    require(limits["memory_max"] == 536870912 and limits["memory_high"] == 429494272
            and limits["swap_max"] == 0 and limits["tasks_max"] == 128 and limits["cpu_quota_pct"] == 100,
            "svhome worker limits")
    ram = 2560 + (512 if starting else 0)
    disk = math.ceil(15_000_000_000 / (1 << 20)) + (128 if starting else 0)
    require(health["available_ram_mib"] >= ram and 0 <= health["load1"] <= 1.8 and
            0 < health["temp_c"] < 70 and health["available_disk_mib"] >= disk, "svhome admission")
    ceiling = {"cpu": 25, "memory": 1, "io": 5}
    require(health["service_ms"] and all(0 < ms <= 150 for ms in health["service_ms"])
            and all(0 <= health["psi"][k] < ceiling[k] for k in ceiling), "health measurements")


def check_observer(data):
    """The 900 second Linux observation spans two bounded guest leases."""
    windows = data["windows"]
    require(len(windows) == 2, "observer leases")
    started = windows[0]["interval"]["started"]
    require(math.isfinite(started) and started > 0, "observer clock")
    for window, (first, stop) in zip(windows, ((0, 151), (151, 301))):
        block = window["interval"]
        require((block["first"], block["stop"], block["started"]) == (first, stop, started),
                "observer continuity")
        checks = block["rechecks"]
        require(len(checks) == stop // 20 - first // 20, "observer health coverage")
        check_admission(window["admitted"], True)
        for sample in [*checks, window["finished"]]:
            check_admission(sample, False)


def check_fallback(data, epoch, ab):
    require(data["epoch"] == epoch and data["fixture_sha256"] == ab["sessions"][0]["fixture_sha256"],
            "fallback release")
    hashes = {row["value"]: row["source_sha256"] for row in ab["sessions"][0]["rows"]}
    stamps = set()
    for key, route in (("optout", "direct"), ("custom_targets", "agent")):
        rows = data[key]
        require(len(rows) == 3 and proof_matches(rows, ["dotnet"]), "fallback proof")
        for row, value in zip(rows, (2, 3, 2)):
            require(row["value"] == value and row["expected"] is (value == 3)
                    and row["route"] == route and row["mode"] == "solution"
                    and row["target"] == [DIRECT, INDIRECT] and row["cache_hit"] is False,
                    "fallback mode")
            require(row["source_sha256"] == hashes[value] and row["bytes"] == 55
                    and type(row["mtime_ns"]) is int and 0 < row["ms"] < math.inf, "fallback input")
            stamps.add(row["mtime_ns"])
            expected = [["--version", 0], ["build", 0]]
            expected.extend(["test", int(value == 2 and name == INDIRECT)] for name in row["tests"])
            require(row["commands"] == expected, "fallback commands")
    require(len(stamps) == 1, "fallback timestamp")


def check_transfer(data):
    transfer = data["transfer"]
    release = data["release"]
    require(transfer["initial_exit"] == 75 and transfer["deferral"] == "io_pressure"
            and transfer["recheck_exit"] == 0, "transfer status")
    require(transfer["received_sha256"] == release["wire_sha256"]
            and transfer["received_files"] == transfer["rechecked_files"] == release["receiver_exact_files"]
            and transfer["package_sha256"] == release["package_sha256"], "transfer contents")
    require(re.fullmatch(r"[0-9a-f]{64}", transfer["recheck_wire_sha256"]), "transfer recheck")
    check_admission(transfer["initial_admission"], True)
    common = data["linux_common"]
    require(common["epoch"] == release["epoch"] and common["exit"] == 0
            and common["passed"] > 0 and common["skipped"] >= 0 and common["subtests"] >= 0,
            "Linux common release")
    check_admission(common["admitted"], True)
    check_admission(common["finished"], False)


def check_provenance(data):
    """Join the fixture bytes across independent Windows processes and protocols."""
    ab = data["ab"]
    require(ab["pairs"] == 4 and ab["edits"] == 4, "incomplete recorded experiment")
    expected = {}
    modules = {}
    for value in (2, 3):
        source = f"public class Calc {{ public static int Value() => {value}; }}\r\n".encode()
        expected[value] = hashlib.sha256(source).hexdigest()
        modules[value] = hashlib.sha256(f"module.exports = {value};\r\n".encode()).hexdigest()
    prior_runs = data["history"]["ab"]["sessions"]
    scheduler_runs = [trial["results"] for trial in data["history"]["scheduler"]]
    for session in (*ab["sessions"], *prior_runs, *scheduler_runs, *data["stability"].values()):
        for row in session["rows"]:
            require(row["bytes"] == len(source) and row["source_sha256"] == expected[row["value"]]
                    and type(row["mtime_ns"]) is int, "C# fixture bytes")
    for row in data["live"]["rows"]:
        require(row["source_sha256"] == expected[row["value"]] and type(row["mtime_ns"]) is int,
                "live fixture bytes")
    for label in ("before", "after"):
        for row in data["mixed"][label]["rows"]:
            require(row["source_sha256"] == [expected[row["value"]], modules[row["module"]]],
                    "mixed fixture bytes")

    prior = data["intermediate"]
    require(prior["epoch"] != data["release"]["epoch"] and
            prior["ab"]["summary"] == summarize(prior["ab"]["sessions"]), "intermediate results")
    require(len(prior["ab"]["sessions"]) == 12 and len(prior["controls"]["controls"]) == 28 and
            prior["controls"]["release"] == prior["replays"]["epoch"] == prior["epoch"], "intermediate coverage")
    for route in ("direct", "agent"):
        require(proof_matches(prior["replays"][route], prior["replays"]["kinds"]), "intermediate suites")
    require(all(row["release"] == (prior["epoch"] if row["arm"] == "candidate" else data["baseline"]["epoch"])
                and len(row["rows"]) == 6 for row in prior["ab"]["sessions"]), "intermediate build")


def verify(data):
    require(data["schema"] == "chimera.dotnet-graph.v1", "report schema")
    release = data["release"]
    epoch, baseline = release["epoch"], data["baseline"]["epoch"]
    require(epoch != baseline and re.fullmatch(r"[0-9a-f]{40}", release["commit"]), "release identity")
    require(re.fullmatch(r"[0-9a-f]{64}", release["package_sha256"]) and
            re.fullmatch(r"[0-9a-f]{64}", release["hook_sha256"]), "package identity")
    check_packages(data)
    check_replays(data)
    mixed = data["mixed"]
    first = check_mixed(mixed["before"], mixed["prior_epoch"], optimized=False)
    require(mixed["prior_epoch"] != epoch and
            first == check_mixed(mixed["after"], epoch, optimized=True), "mixed fixture changed")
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
        check_startup(data, host)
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
    check_history(data["history"], baseline, epoch)
    summary = check_ab(data["ab"], baseline, epoch)
    check_stability(data["stability"], epoch, data["ab"])
    check_provenance(data)
    check_fallback(data["fallback"], epoch, data["ab"])
    check_freshness(data["freshness"], epoch, data["ab"])
    check_transfer(data)
    check_observer(data["after"]["linux"])
    require(set(data["admissions"]) == {"received", "customized", "checkout", "promote", "active"},
            "guarded operations")
    for operation in (data["checks"]["linux"], data["replays"]["linux"], *data["admissions"].values()):
        check_admission(operation["admitted"], True)
        check_admission(operation["finished"], False)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    data = json.loads(args.report.read_text("utf-8"))
    result = verify(data)
    print(json.dumps(dict(ok=True, summary=result, controls=len(data["controls"]["controls"]))))


if __name__ == "__main__":
    main()
