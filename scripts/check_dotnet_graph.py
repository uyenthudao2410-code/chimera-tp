"""Real Windows xUnit controls for graph verification. Uses disposable workspaces."""
from __future__ import annotations

import argparse
import json
import os
import runpy
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree as xml


def overwrite(path, content):
    """Mutate bytes without signalling a change through size or write time."""
    stat = path.stat()
    assert len(content) == stat.st_size
    path.write_bytes(content)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)


def damage_report(directory, mutation):
    report, = directory.glob("*.trx")
    tree = xml.parse(report)
    if mutation == "omit_result":
        results = tree.find("{*}Results")
        results.remove(results[0])
    elif mutation == "foreign_assembly":
        tree.find(".//{*}UnitTest").set("storage", str(directory / "other.dll"))
    elif mutation == "bad_counter":
        tree.find(".//{*}Counters").set("executed", "0")
    elif mutation == "wrong_execution":
        tree.find(".//{*}UnitTest/{*}Execution").set("id", "another-execution")
    elif mutation == "partial_consistent":
        results = tree.find("{*}Results")
        extra, = [r for r in results if r.get("testName", "").endswith(".ExtraCheck")]
        test_id = extra.get("testId")
        results.remove(extra)
        for tag, field in (("TestDefinitions", "id"), ("TestEntries", "testId")):
            section = tree.find("{*}" + tag)
            record, = [row for row in section if row.get(field) == test_id]
            section.remove(record)
        counters = tree.find(".//{*}Counters")
        for key in ("passed", "executed", "total"):
            assert counters.get(key) == "3"
            counters.set(key, "2")
    else:
        raise AssertionError(mutation)
    tree.write(report, encoding="utf-8")


def experiment(runtime, scratch, rows):
    import psutil
    case = runpy.run_path(str(Path(__file__).with_name("measure_polyglot_verification.py")))["dotnet_case"]
    repo = scratch / "graph with spaces"
    repo.mkdir()
    source, tests = case(repo)
    api = repo / "Api/Service.cs"
    test = repo / "Indirect.Tests/FeatureTests.cs"
    original, test_body = source.read_bytes(), test.read_bytes()
    direct, indirect = tests
    cage = runtime.iron_cage
    real_spawn = cage.spawn_caged
    commands = []
    mutation = ""
    damage = ("omit_result", "foreign_assembly", "bad_counter", "wrong_execution", "partial_consistent")

    def observe(argv, **kwargs):
        result = real_spawn(argv, **kwargs)
        name = Path(argv[1]).name.lower()
        commands.append([name, result["exit_code"]])
        if name == "vstest.console.dll" and result.get("ok"):
            if mutation in damage:
                arg = next(value for value in argv if value.startswith("--ResultsDirectory:"))
                damage_report(Path(arg.split(":", 1)[1]), mutation)
            elif mutation == "source_race":
                overwrite(source, source.read_bytes().replace(b"= 3;", b"= 2;"))
            elif mutation == "output_race":
                overwrite(local_copy, bad_bytes)
        return result

    cage.spawn_caged = observe

    def verify(label, expected_error=None, *, files=None, fault="", timeout=60, options=None):
        nonlocal mutation
        commands.clear()
        mutation = fault
        args = dict(repo=str(repo), changed_files=files or ["Core/Calc.cs"],
                    offload="local", timeout_s=timeout, auto_harvest=False, **(options or {}))
        t0 = time.perf_counter()
        result = runtime.mcp.call_tool("chimera_commit_verify", args)
        elapsed = round((time.perf_counter() - t0) * 1000, 3)
        suites = {r["tests"][0]: r["passed"] for r in result.get("suites", [])}
        info = result.get("build") or {}
        row = dict(control=label, expected_error=expected_error, ms=elapsed, ok=result.get("ok"),
                   error=result.get("error"), stage=result.get("stage"), suites=suites,
                   cache_hit=result.get("cache_hit"), commands=list(commands), build=info,
                   retryable=bool(result.get("retryable")))
        rows.append(row)
        print(label, row["error"] or "pass", elapsed, info.get("compiled"), info.get("recovery"),
              file=sys.stderr, flush=True)
        assert row["ok"] is (expected_error is None) and row["error"] == expected_error, (
            label, row, str(result.get("stderr", ""))[-450:])
        assert row["cache_hit"] is False
        if expected_error in (None, "tests_failed") and not fault:
            assert result.get("build_mode") == "content_graph"
            assert suites == {direct: 1, indirect: int(not expected_error)}
        if fault in damage:
            assert result["stage"] == "test_evidence" and not suites
            if fault == "partial_consistent":
                assert "console and TRX counts disagree" in result["stderr"]
        if expected_error == "inputs_changed":
            assert result["retryable"]
        assert sum(command == "vstest.console.dll" for command, _ in commands) <= 1
        return info

    first = verify("cold_indirect", "tests_failed")
    assert first["compiled_count"] == 4
    local_copy, = (repo / "Indirect.Tests/bin").glob("**/Core.dll")
    bad_bytes = local_copy.read_bytes()
    overwrite(source, original.replace(b"2", b"3"))
    fixed = verify("repair_same_timestamp")
    assert fixed["compiled"] == ["Core"] and fixed["compiler_pid"] == first["compiler_pid"]
    good_bytes = local_copy.read_bytes()
    assert good_bytes != bad_bytes and len(good_bytes) == len(bad_bytes)
    same = verify("same_content_runs_tests")
    assert same["compiled_count"] == 0
    assert [name for name, _ in commands] == ["--version", "vstest.console.dll"]

    overwrite(source, original)
    verify("regression_same_timestamp", "tests_failed")
    overwrite(local_copy, good_bytes)
    recovered = verify("stale_passing_copy", "tests_failed")
    assert recovered["recovery"] == "artifacts_changed" and recovered["compiled_count"] == 4
    assert local_copy.read_bytes() == bad_bytes
    reference, = (repo / "Core/obj").glob("**/ref/Core.dll")
    reference.rename(scratch / "saved-reference.dll")
    missing = verify("missing_reference", "tests_failed")
    assert missing["recovery"] == "artifacts_changed" and reference.is_file()
    verify("selection_truncated", "incomplete_selection", options={"test_limit": 1})
    assert not commands
    verify("selection_omitted", "inputs_changed", options={"_selected_tests": [direct]})
    assert not commands

    project = repo / direct
    declared = project.read_bytes()
    overwrite(project, declared.replace(b"2.9.3", b"2.9.2"))
    verify("stale_restore", "restore_required", files=["Core/Calc.cs", direct])
    assert commands == [["--version", 0]]
    overwrite(project, declared)

    const = b"public class Calc { public const int Number = 3; public static int Value() => Number; }\n"
    source.write_bytes(const)
    api.write_text("public class Service { public static int Total() => Calc.Number; }\n", encoding="utf-8")
    verify("public_api", files=["Core/Calc.cs", "Api/Service.cs"])
    overwrite(source, const.replace(b"= 3;", b"= 2;"))
    inlined = verify("public_constant", "tests_failed")
    assert {"Core", "Api"} <= set(inlined["compiled"])
    overwrite(source, const)
    verify("public_repair")
    verify("output_race", "inputs_changed", fault="output_race")
    verify("repair_after_output_race")
    verify("source_race", "inputs_changed", fault="source_race")
    verify("race_regression", "tests_failed")
    overwrite(source, const)
    verify("repaired_again")

    for fault in damage:
        if fault == "partial_consistent":
            test.write_bytes(test_body + b"public class Extra { [Fact] public void ExtraCheck() {} }\n")
        verify(fault, "no_tests_run", fault=fault)
        assert commands[-1] == ["vstest.console.dll", 0]
    test.write_bytes(test_body.replace(b"[Fact]", b'[Fact(Skip="control")]'))
    verify("skipped_only_suite", "no_tests_run")
    test.write_bytes(b"public class NoTests { }\n")
    verify("empty_suite", "no_tests_run")
    test.write_bytes(test_body)
    overwrite(source, const.replace(b"= 3;", b"= ?;"))
    verify("compile_error", "build_failed")
    assert all(name != "vstest.console.dll" for name, _ in commands)
    overwrite(source, const)
    assert verify("recovery_after_build_error")["compiled_count"] == 4

    test.write_text("""using Xunit;
public class SlowTests {
    [Fact] public void Bounded() { System.Threading.Thread.Sleep(20000); }
}
""", encoding="utf-8")
    stopped = verify("real_runner_timeout", "timeout", timeout=8)
    assert commands[-1] == ["vstest.console.dll", 124]
    assert not psutil.pid_exists(stopped["compiler_pid"])
    test.write_bytes(test_body)
    last = verify("after_timeout")
    assert last["compiled_count"] == 4 and not last["compiler_reused"]
    return last["compiler_pid"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt":
        parser.error("requires Windows, Python assertions and an installed .NET 10 SDK")
    root = args.release.resolve()
    sys.path.insert(0, str(root))
    import psutil
    from chimera_tp.omega_spine import dotnet_build
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    assert Path(dotnet_build.__file__).resolve().parents[2] == root
    rows = []
    with tempfile.TemporaryDirectory(prefix="chimera-graph-controls-") as directory:
        scratch = Path(directory)
        runtime = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            pid = experiment(runtime, scratch, rows)
        finally:
            runtime.close()
        assert not psutil.pid_exists(pid)
    data = dict(release=root.name, controls=rows, worker_closed=True)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
    print(json.dumps(dict(verified=len(rows), worker_closed=True)))


if __name__ == "__main__":
    main()
