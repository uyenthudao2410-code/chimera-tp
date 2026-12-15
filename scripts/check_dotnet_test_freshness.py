"""Prove that an unchanged build still executes xUnit against fresh external data.

The original two suites stay in place. One extra test in Indirect.Tests reads
one byte outside the checkout and appends it to an independent execution log.
Only the external input changes between requests. All build hashes must match.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from .verify_compiler_start import project_exits
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_compiler_start import project_exits


EXTRA_TEST = """using System.IO;
using Xunit;

public class Freshness
{
    [Fact]
    public void ExternalInputWasRead()
    {
        var outside = Path.GetFullPath("../../../../../", System.AppContext.BaseDirectory);
        var value = File.ReadAllText(Path.Combine(outside, "external.txt"));
        File.AppendAllText(Path.Combine(outside, "witness.txt"), value);
        Assert.Equal(Calc.Value().ToString(), value);
    }
}
"""


def exercise(runtime, scratch, case):
    root = scratch / "project"
    root.mkdir()
    core, targets = case(root)
    core.write_bytes(core.read_bytes().replace(b"2", b"3"))
    test = root / "Indirect.Tests" / "Freshness.cs"
    test.write_bytes(EXTRA_TEST.encode())
    source = scratch / "external.txt"
    witness = scratch / "witness.txt"
    source.write_bytes(b"3")
    stamp = source.stat()
    cage = runtime.iron_cage
    spawn = cage.spawn_caged
    commands = []

    def trace(argv, **kwargs):
        result = spawn(argv, **kwargs)
        commands.append([Path(argv[1]).name.lower(), result["exit_code"], result["pid"]])
        return result

    cage.spawn_caged = trace
    rows = []
    try:
        for route in ("direct", "agent"):
            previous = ""
            for value in "323":
                args = dict(repo=str(root), changed_files=["Core/Calc.cs"], offload="local",
                            timeout_s=90, auto_harvest=False)
                tool = "chimera_commit_verify"
                if route == "agent":
                    tool = "chimera_hive_cortex"
                    args.update(action="agent_cycle", goal="verify", previous=previous)
                commands.clear()
                started = time.perf_counter()
                source.write_bytes(value.encode("ascii"))
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                result = runtime.mcp.call_tool(tool, args)
                elapsed = round(1000 * (time.perf_counter() - started), 3)
                previous = result.get("context_id", "")
                proof = result.get("verify") or result
                plan = result.get("plan") or result.get("selection") or {}
                after = source.stat()
                assert after.st_size == 1 and after.st_mtime_ns == stamp.st_mtime_ns
                assert source.read_bytes() == value.encode("ascii")
                suites = {s["tests"][0]: s["passed"] for s in proof.get("suites", [])}
                row = dict(route=route, value=value, ms=elapsed, mtime_ns=after.st_mtime_ns,
                           witness=witness.read_text(encoding="ascii") if witness.is_file() else "",
                           ok=result.get("ok"), error=proof.get("error"), cache_hit=proof.get("cache_hit"),
                           tests=plan.get("tests", []), suites=suites, mode=proof.get("build_mode"),
                           build=proof.get("build", {}), commands=list(commands))
                rows.append(row)
                print(route, elapsed, row["witness"], row["error"], suites, commands, flush=True)
                assert row["witness"] == "323323"[:len(rows)]
                assert row["ok"] is (value == "3") and row["cache_hit"] is False
                assert row["error"] == (None if value == "3" else "tests_failed")
                assert sorted(row["tests"]) == targets
                assert suites == {targets[0]: 1, targets[1]: 1 + int(value == "3")}
                assert row["mode"] == "content_graph"
                assert row["build"]["compiled_count"] == (4 if len(rows) == 1 else 0)
                assert row["build"]["compiler_reused"] is (len(rows) != 1)
                exits = project_exits(row["build"], commands)
                if row["build"].get("test_runner") == "xunit_adapter":
                    from verify_adapter_evidence import indexed_cold

                    cold = len(rows) == 1
                    assert indexed_cold(row["build"], "external" if cold else None) is cold
                    assert exits[:-2] == ([["--version", 0], ["msbuild.dll", 0]] if cold else [])
                    assert sorted(exits[-2:]) == [["exec", 0], ["exec", int(value == "2")]]
                    assert len(set(row["build"]["test_pids"])) == 2
                    assert row["build"]["inventory_sha256"] == rows[0]["build"]["inventory_sha256"]
                else:
                    assert exits[-1] == ["vstest.console.dll", int(value == "2")]
                    if len(rows) == 1:
                        assert exits[:-1] == [["--version", 0], ["msbuild.dll", 0]]
                    if len(rows) > 1:
                        assert all(cmd in ("--version", "vstest.console.dll") for cmd, _ in exits)
                if len(rows) > 1:
                    for key in ("artifacts_sha256", "compiler_pid"):
                        assert row["build"][key] == rows[0]["build"][key]
    finally:
        cage.spawn_caged = spawn
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt" or args.out.exists():
        parser.error("requires Windows, enabled assertions and a fresh --out path")
    release = args.release.resolve()
    sys.path.insert(0, str(release))
    import psutil
    from chimera_tp.omega_spine import dotnet_build
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    assert Path(dotnet_build.__file__).resolve().parents[2] == release
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    case = runpy.run_path(str(fixture))["dotnet_case"]
    with tempfile.TemporaryDirectory(prefix="chimera-fresh-") as directory:
        scratch = Path(directory)
        runtime = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            rows = exercise(runtime, scratch, case)
            pid = rows[0]["build"]["compiler_pid"]
            assert pid and psutil.pid_exists(pid)
        finally:
            runtime.close()
        assert not psutil.pid_exists(pid)
    data = dict(epoch=release.name, fixture_sha256=hashlib.sha256(fixture.read_bytes()).hexdigest(),
                test_sha256=hashlib.sha256(EXTRA_TEST.encode()).hexdigest(), rows=rows, worker_closed=True)
    with args.out.open("x", encoding="utf-8") as dest:
        json.dump(data, dest, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
