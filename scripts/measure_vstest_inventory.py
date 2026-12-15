"""Exercise VSTest with a dynamic xUnit skip and no changes to any assembly.

The console and TRX are both genuine. The skip is decided by the test assembly
at discovery time, from one byte outside the repo. A second fact records actual
execution. A zero VSTest exit is insufficient when a previously run test vanishes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time

EXTRA = """using System.IO;
using Xunit;

public sealed class ConditionalFactAttribute : FactAttribute
{
    public ConditionalFactAttribute()
    {
        if (OptionalCoverage.Read() == "0")
            Skip = "disabled by external discovery input";
    }
}

public class OptionalCoverage
{
    static string At(string name)
    {
        return Path.GetFullPath("../../../../../" + name, System.AppContext.BaseDirectory);
    }

    public static string Read() => File.ReadAllText(At("mode.txt"));

    [Fact]
    public void AlwaysRuns()
    {
        File.AppendAllText(At("all.txt"), Read());
    }

    [ConditionalFact]
    public void MustNotSilentlyDisappear()
    {
        File.AppendAllText(At("optional.txt"), Read());
    }
}
"""
FIXTURE = "b3668585a0605368f036d8164e8951b6a6f5d758782a981c34cb6f2c6a20df9a"
SUITES = ["Direct.Tests/Direct.Tests.csproj", "Indirect.Tests/Indirect.Tests.csproj"]


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def exercise(runtime, scratch, case, route):
    repo = scratch / "workspace"
    repo.mkdir()
    core, selected = case(repo)
    assert selected == SUITES
    core.write_bytes(core.read_bytes().replace(b"=> 2;", b"=> 3;"))
    path = repo / "Indirect.Tests/OptionalCoverage.cs"
    path.write_bytes(EXTRA.encode())
    external = scratch / "mode.txt"
    external.write_bytes(b"1")
    stamp = external.stat()
    commands = []
    spawn = runtime.iron_cage.spawn_caged

    def trace(argv, **kwargs):
        result = spawn(argv, **kwargs)
        commands.append(dict(name=Path(argv[1]).name.lower(), rc=result["exit_code"], pid=result["pid"],
                             timeout=result.get("timed_out", False), shared=result.get("singleflight_hit", False)))
        return result

    runtime.iron_cage.spawn_caged = trace
    previous = ""
    rows = []
    try:
        for value in "110":
            params = dict(repo=str(repo), changed_files=["Core/Calc.cs"], offload="local",
                          timeout_s=90, auto_harvest=False)
            tool = "chimera_commit_verify"
            if route == "agent":
                tool = "chimera_hive_cortex"
                params.update(action="agent_cycle", goal="verify", previous=previous)
            commands.clear()
            external.write_bytes(value.encode("ascii"))
            os.utime(external, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            start = time.perf_counter_ns()
            answer = runtime.mcp.call_tool(tool, params)
            elapsed = time.perf_counter_ns() - start
            previous = answer.get("context_id", "")
            proof = answer.get("verify") or answer
            scope = answer.get("plan") or answer.get("selection") or {}
            info = proof.get("build", {})
            if not rows:
                import psutil
                worker = psutil.Process(info["compiler_pid"])
                birth = worker.create_time()
                assert worker.name().casefold() == "vbcscompiler.exe" and worker.ppid() == os.getpid()
            elif proof.get("error") != "no_tests_run":
                assert worker.is_running() and worker.pid == info["compiler_pid"]
            assert path.read_bytes() == EXTRA.encode() and external.read_text() == value
            assert external.stat().st_size == 1 and external.stat().st_mtime_ns == stamp.st_mtime_ns
            channel = "diagnostic" if route == "agent" else "stderr"
            rejected = "inventory or skip mask changed" in str(proof.get(channel, ""))
            evidence = answer.get("evidence") if route == "agent" else None
            obligations = None if evidence is None else {
                field: evidence[field] for field in ("outstanding_tests", "pending_files", "task_verified")
            }
            counts = {s["tests"][0]: [s["passed"], s["failed"], s["skipped"]] for s in proof.get("suites", [])}
            row = dict(mode=value, ns=elapsed, mtime_ns=external.stat().st_mtime_ns,
                       all=(scratch / "all.txt").read_text("ascii"),
                       optional=(scratch / "optional.txt").read_text("ascii"),
                       commands=commands.copy(), ok=answer.get("ok"), error=proof.get("error"),
                       stage=proof.get("stage"), cache_hit=proof.get("cache_hit"), rejected=rejected,
                       channel=channel, obligations=obligations,
                       tests=sorted(scope.get("tests", [])), counts=counts, build=info)
            print(route, value, row["ok"], row["error"], row["all"], row["optional"], counts, flush=True)
            rows.append(row)
    finally:
        runtime.iron_cage.spawn_caged = spawn
    return dict(route=route, rows=rows, birth=birth), worker


def verify(data, epoch, *, historical):
    if not __debug__:
        raise RuntimeError("enable Python assertions")
    assert data["epoch"] == epoch and data["fixture"] == FIXTURE and data["test"] == digest(EXTRA.encode())
    assert data["tool_sha256"] == digest(Path(__file__).read_bytes())
    assert data["adapter"] == "0" and len(data["runs"]) == 2
    prior_birth = 0
    for run, route in zip(data["runs"], ("direct", "agent"), strict=True):
        assert run["route"] == route and run["closed"] is True
        assert prior_birth < run["birth"] < run["end_ns"] / 1e9 and type(run["end_ns"]) is int
        prior_birth = run["birth"]
        rows = run["rows"]
        assert len(rows) == 3 and len({r["mtime_ns"] for r in rows}) == 1
        cold = rows[0]["build"]
        assert cold["sdk"] == "10.0.102" and type(cold["compiler_pid"]) is int and cold["compiler_pid"] > 0
        assert all(len(bytes.fromhex(cold[k])) == 32 for k in ("artifacts_sha256", "inventory_sha256"))
        for i, row in enumerate(rows):
            assert type(row["ns"]) is int and 0 < row["ns"] < 90_000_000_000
            assert type(row["mtime_ns"]) is int and row["mtime_ns"] > 0 and row["mode"] == "110"[i]
            assert row["all"] == "110"[:i+1] and row["optional"] == "11"[:i+1]
            assert row["cache_hit"] is False and row["tests"] == SUITES
            commands = row["commands"]
            assert [c["name"] for c in commands] == (
                ["--version", "msbuild.dll", "vstest.console.dll"] if not i else ["vstest.console.dll"])
            assert all(c["rc"] == 0 and c["pid"] > 0 and c["timeout"] is False and c["shared"] is False
                       for c in commands)
            info = row["build"]
            assert info["test_runner"] == "vstest" and info["compiler_reused"] is bool(i)
            assert info["selected_suites"] == info["build_suites"] == 2
            assert info["projects"] == info["requested_projects"] == 4 and info["scope_reused"] is False
            assert info["sdk_source"] == ("verified_layout" if i else "cli")
            assert info["compiled"] == ([] if i else ["Api", "Core", "Direct.Tests", "Indirect.Tests"])
            assert 0 < info["test_ms"] + info["build_ms"] <= row["ns"] / 1e6 + .01
            assert info["compiled_count"] == (0 if i else 4) and info["product_receipt"] is bool(i)
            assert info["compiler_pid"] == cold["compiler_pid"] and info["artifacts_sha256"] == cold["artifacts_sha256"]
            blocked = not historical and i == 2
            assert row["ok"] is (not blocked) and row["rejected"] is blocked
            if route == "agent":
                assert row["channel"] == "diagnostic" and row["obligations"] == dict(
                    pending_files=["Core/Calc.cs"] if blocked else [],
                    task_verified=not blocked,
                    outstanding_tests=SUITES if blocked else [],
                )
            else:
                assert row["channel"] == "stderr" and row["obligations"] is None
            if blocked:
                assert row["error"] == "no_tests_run" and row["stage"] == "test_evidence" and not row["counts"]
            else:
                skipped = int(i == 2)
                assert row["error"] is None and row["counts"] == {
                    SUITES[0]: [1, 0, 0], SUITES[1]: [3 - skipped, 0, skipped]}
                assert (info["inventory_sha256"] != cold["inventory_sha256"]) == bool(skipped)
    return dict(transactions=6, skipped_silently=2 if historical else 0, rejected=0 if historical else 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--fixture", type=Path, default=Path(__file__).with_name("measure_polyglot_verification.py"))
    parser.add_argument("--historical", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "nt" or not __debug__ or args.out.exists():
        parser.error("requires Windows, Python assertions and a new output file")
    release = args.release.resolve()
    sys.path.insert(0, str(release))
    os.environ["CHIMERA_DOTNET_ADAPTER"] = "0"
    from chimera_tp.omega_spine import dotnet_trx
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    assert Path(dotnet_trx.__file__).resolve().parents[2] == release
    assert digest(args.fixture.read_bytes()) == FIXTURE
    fixture = runpy.run_path(str(args.fixture))["dotnet_case"]
    data = dict(epoch=release.name, test=digest(EXTRA.encode()), fixture=FIXTURE, adapter="0",
                tool_sha256=digest(Path(__file__).read_bytes()), runs=[])
    for route in ("direct", "agent"):
        with tempfile.TemporaryDirectory(prefix="chimera-inventory-") as tmp:
            scratch = Path(tmp)
            runtime = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                run, worker = exercise(runtime, scratch, fixture, route)
            finally:
                runtime.close()
            run["closed"] = not worker.is_running()
            run["end_ns"] = time.time_ns()
            data["runs"].append(run)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, separators=(",", ":"), allow_nan=False)
    print(verify(data, release.name, historical=args.historical))


if __name__ == "__main__":
    main()
