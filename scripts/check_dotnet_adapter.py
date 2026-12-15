"""Exercise the real Windows xUnit adapter against cold VSTest and in-flight mutations."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree as xml

EXTRA = r"""using System;
using System.Diagnostics;
using System.IO;
using System.Threading;
using Xunit;

public sealed class Resource : IDisposable {
    public int Value => 3;
    public void Dispose() { }
}
public class Extra : IClassFixture<Resource> {
    private static int started;
    private readonly Resource resource;
    public Extra(Resource fixture) => resource = fixture;

    [Fact(Skip="intentional")] public void DeclaredSkip() { }
    [Theory] [InlineData(1)] [InlineData(2)]
    public void Parameterized(int value) => Assert.True(value < resource.Value);

    [Fact] public void Sentinel() {
        Assert.Equal(1, Interlocked.Increment(ref started));
        var location = Path.GetDirectoryName(typeof(Extra).Assembly.Location);
        Assert.Equal(location, Environment.CurrentDirectory);
        Assert.Equal(location, Path.TrimEndingDirectorySeparator(AppContext.BaseDirectory));
        var outside = Path.GetFullPath("../../../../../", AppContext.BaseDirectory);
        var mode = File.ReadAllText(Path.Combine(outside, "mode"));
        File.AppendAllText(Path.Combine(outside, "witness"), Environment.ProcessId + "\n");
        if (mode == "timeout" || mode == "descendant") {
            var start = new ProcessStartInfo(File.ReadAllText(Path.Combine(outside, "python"))) {
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true
            };
            start.ArgumentList.Add("-I");
            start.ArgumentList.Add("-S");
            start.ArgumentList.Add("-c");
            start.ArgumentList.Add("import time; time.sleep(30)");
            using var child = Process.Start(start);
            File.WriteAllText(Path.Combine(outside, mode + ".pid"), child.Id.ToString());
            if (mode == "timeout") Thread.Sleep(20000);
        }
    }
}
"""

DAMAGES = ("missing_trx", "missing_event", "duplicate_event", "wrong_event", "wrong_exit",
           "truncated", "duplicate_summary", "wrong_pid", "wrong_execution", "partial_both",
           "foreign_assembly", "counter", "changed_skip", "uncaged")


def damage(directory, run, fault):
    report, = directory.glob("*.trx")
    events = directory / "adapter.events"
    lines = events.read_text(encoding="ascii").splitlines()
    assert len(lines) == 5
    if fault == "missing_trx":
        report.rename(directory / "lost")
    elif fault == "missing_event":
        events.write_text("\n".join(lines[1:]))
    elif fault == "duplicate_event":
        events.write_text("\n".join([lines[1], *lines[1:]]))
    elif fault == "wrong_event":
        events.write_text("\n".join(lines).replace("Passed", "Failed", 1))
    elif fault == "wrong_exit":
        run.update(ok=False, exit_code=1)
    elif fault == "uncaged":
        run["caged"] = dict(run["caged"], job_attached=False)
    elif fault == "truncated":
        run["stdout"] = ""
    elif fault == "duplicate_summary":
        run["stdout"] += "\n" + run["stdout"]
    elif fault == "wrong_pid":
        run["stdout"] = run["stdout"].replace(str(run["pid"]), "999999")
    else:
        tree = xml.parse(report)
        counters = tree.find(".//{*}Counters")
        if fault == "counter":
            counters.set("passed", "0")
        elif fault == "foreign_assembly":
            tree.find(".//{*}UnitTest").set("storage", str(directory / "Other.dll"))
        elif fault == "wrong_execution":
            tree.find(".//{*}Execution").set("id", "wrong")
        elif fault in ("partial_both", "changed_skip"):
            results = tree.find("{*}Results")
            row, = [item for item in results if item.get("testName", "").endswith(".Sentinel")]
            key = row.get("testId")
            for field in ("passed", "executed"):
                counters.set(field, str(int(counters.get(field)) - 1))
            lines = [line for line in lines if not line.startswith(key)]
            assert len(lines) == 4
            if fault == "partial_both":
                results.remove(row)
                for tag, field in (("TestEntries", "testId"), ("TestDefinitions", "id")):
                    section = tree.find("{*}" + tag)
                    record, = [rec for rec in section if rec.get(field) == key]
                    section.remove(record)
                counters.set("total", "4")
                run["stdout"], count = re.subn(r"(Chimera adapter complete \d+) 5", r"\1 4", run["stdout"])
                assert count == 1
            else:
                row.set("outcome", "NotExecuted")
                lines.append(key + "\tSkipped")
            events.write_text("\n".join(lines), encoding="ascii")
        else:
            raise AssertionError(fault)
        tree.write(report, encoding="utf-8")


def overwrite(file, old, new):
    stamp = file.stat()
    data = file.read_bytes()
    assert len(old) == len(new) and old in data
    file.write_bytes(data.replace(old, new, 1))
    os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert file.stat().st_mtime_ns == stamp.st_mtime_ns


def experiment(rt, scratch, case):
    import psutil

    root = scratch / "workspace with spaces"
    root.mkdir()
    core, tests = case(root)
    overwrite(core, b"=> 2;", b"=> 3;")
    extra = root / "Indirect.Tests/Extra.cs"
    extra.write_bytes(EXTRA.encode())
    witness = scratch / "witness"
    witness.touch()
    (scratch / "python").write_text(sys.executable, encoding="utf-8")
    cage = rt.iron_cage
    spawn = cage.spawn_caged
    history, rows, commands = [], [], []
    fault = ""

    def intercept(argv, **opts):
        result = spawn(argv, **opts)
        cmd = Path(argv[1]).name.lower()
        commands.append([cmd, result["exit_code"], result["pid"]])
        if cmd == "exec":
            assert opts["bypass_cache"] and not opts["use_singleflight"] and not opts["retain_result"]
            assert result["caged"]["job_attached"] and not result["singleflight_hit"]
            assert not psutil.pid_exists(result["pid"])
            if Path(argv[-3]).name == "Indirect.Tests.dll" and result["ok"]:
                if fault in DAMAGES:
                    damage(Path(argv[-1]), result, fault)
                elif fault == "source_race":
                    overwrite(core, b"=> 3;", b"=> 2;")
                elif fault == "product_race":
                    path = Path(argv[-3]).with_name("Core.dll")
                    overwrite(path, b"MZ", b"MX")
        if cmd == "csc.dll" and result["ok"] and fault == "response_race":
            overwrite(Path(argv[-1][1:]), b"/define:", b"/defiNe:")
        return result

    cage.spawn_caged = intercept

    def verify(label, expected=None, mode=""):
        nonlocal fault
        fault = mode
        (scratch / "mode").write_text(mode)
        commands.clear()
        t0 = time.perf_counter()
        result = rt.mcp.call_tool("chimera_commit_verify", dict(
            repo=str(root), changed_files=["Core/Calc.cs"], offload="local",
            timeout_s=3 if mode == "timeout" else 80, auto_harvest=False))
        info = result.get("build", {})
        elapsed = round(1000 * (time.perf_counter() - t0), 3)
        row = dict(case=label, ms=elapsed, expected=expected, error=result.get("error"),
                   ok=result["ok"], cache_hit=result["cache_hit"], stage=result.get("stage"),
                   commands=list(commands), build=info, suites=result.get("suites"))
        rows.append(row)
        print(label, elapsed, row["error"], info.get("test_runner"), flush=True)
        assert row["ok"] is (expected is None) and row["error"] == expected, (row, result.get("stderr"))
        assert row["cache_hit"] is False
        if mode == "response_race":
            assert row["stage"] == "build" and "response mismatch" in result["stderr"]
            assert [r[0] for r in commands] == ["csc.dll"]
        else:
            fast = label in {"warm", "regression", "repair"} or bool(mode)
            assert info["test_runner"] == ("xunit_adapter" if fast else "vstest")
            assert len([r for r in commands if r[0] in ("exec", "vstest.console.dll")]) == (2 if fast else 1)
            observed = list(map(int, witness.read_text().splitlines()))
            assert observed[:-1] == history and len(observed) == len(history) + 1
            if fast:
                assert observed[-1] in info["test_pids"] and len(set(info["test_pids"])) == 2
            history.append(observed[-1])
            row["witness"] = observed[-1]
        if mode in DAMAGES:
            assert row["stage"] == "test_evidence" and not row["suites"]
            if mode in ("partial_both", "changed_skip"):
                assert "inventory or skip mask" in result["stderr"]
        elif mode in ("timeout", "descendant"):
            child = int((scratch / (mode + ".pid")).read_text())
            if psutil.pid_exists(child):
                psutil.Process(child).wait(3)
            assert not psutil.pid_exists(child)
            row["descendant_closed"] = True
        elif expected in (None, "tests_failed"):
            counts = {s["tests"][0]: [s["passed"], s["failed"], s["skipped"]] for s in row["suites"]}
            assert counts == {tests[0]: [1, 0, 0], tests[1]: [4 - int(bool(expected)), int(bool(expected)), 1]}
        if expected and expected != "tests_failed":
            assert not psutil.pid_exists(info["compiler_pid"])
        return info

    try:
        first = verify("cold")
        warm = verify("warm")
        assert first["inventory_sha256"] == warm["inventory_sha256"]
        overwrite(core, b"=> 3;", b"=> 2;")
        verify("regression", "tests_failed")
        overwrite(core, b"=> 2;", b"=> 3;")
        verify("repair")
        verify("descendant", mode="descendant")
        for fault_name in (*DAMAGES, "source_race", "product_race", "response_race", "timeout"):
            if fault_name == "response_race":
                overwrite(core, b"=> 3;", b"=> 2;")
            error = {"source_race": "inputs_changed", "product_race": "inputs_changed",
                     "response_race": "unverified_build", "timeout": "timeout"}.get(fault_name, "no_tests_run")
            verify(fault_name, error, fault_name)
            if fault_name in ("source_race", "response_race"):
                overwrite(core, b"=> 2;", b"=> 3;")
            recovery = verify("recovered_" + fault_name)
            assert not recovery["compiler_reused"] and recovery["compiled_count"] == 4
        extra.write_bytes(extra.read_bytes() + b"// force a fresh test binary\n")
        changed = verify("test_changed")
        assert "Indirect.Tests" in changed["compiled"]
        assert verify("warm")["inventory_sha256"] == changed["inventory_sha256"]
        return rows, history, changed["compiler_pid"]
    finally:
        cage.spawn_caged = spawn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "win32" or args.out.exists():
        parser.error("requires Windows, assertions and a fresh --out path")
    root = args.release.resolve()
    sys.path.insert(0, str(root))
    import psutil
    from chimera_tp.omega_spine import dotnet_adapter
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    assert Path(dotnet_adapter.__file__).resolve().parents[2] == root
    assert hashlib.sha256(dotnet_adapter.host_path().read_bytes()).hexdigest() == dotnet_adapter.HOST_SHA256
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    case = runpy.run_path(str(fixture))["dotnet_case"]
    with tempfile.TemporaryDirectory(prefix="chimera-adapter-check-") as folder:
        scratch = Path(folder)
        rt = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            rows, history, pid = experiment(rt, scratch, case)
        finally:
            rt.close()
        assert not psutil.pid_exists(pid)
    data = dict(epoch=root.name, host_sha256=dotnet_adapter.HOST_SHA256, controls=rows, history=history,
                fixture_sha256=hashlib.sha256(fixture.read_bytes()).hexdigest(), worker_closed=True)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, allow_nan=False)
    print(json.dumps({"verified": len(rows), "executions": len(history)}))


if __name__ == "__main__":
    main()
