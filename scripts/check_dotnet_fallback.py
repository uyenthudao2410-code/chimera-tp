"""Exercise the two full-build fallbacks on the same restored xUnit fixture."""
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


def exercise(runtime, root, fixture):
    source, targets = fixture["dotnet_case"](root)
    original, stamp = source.read_bytes(), source.stat()
    commands = []
    spawn = runtime.iron_cage.spawn_caged

    def trace(argv, **kw):
        result = spawn(argv, **kw)
        command = Path(argv[1]).name
        if command == "build":
            assert "--no-incremental" in argv and "--no-restore" in argv
        if command == "test":
            assert "--no-build" in argv and "--logger" in argv and "trx" in argv
        commands.append([command, result["exit_code"]])
        return result

    runtime.iron_cage.spawn_caged = trace
    runs = {}
    switch = "CHIMERA_DOTNET_INCREMENTAL"
    initial = os.environ.get(switch)
    try:
        for name, route in (("optout", "direct"), ("custom_targets", "agent")):
            if name == "optout":
                os.environ[switch] = "0"
            else:
                os.environ.pop(switch, None)
                (root / "Directory.Build.targets").write_text("<Project />", encoding="utf-8")
            rows = []
            previous = ""
            for value in (2, 3, 2):
                data = original.replace(b"2", str(value).encode())
                tool = "chimera_commit_verify"
                args = dict(repo=str(root), changed_files=["Core/Calc.cs"], timeout_s=90,
                            auto_harvest=False, offload="local")
                if route == "agent":
                    tool = "chimera_hive_cortex"
                    args.update(action="agent_cycle", goal="verify", previous=previous)
                commands.clear()
                started = time.perf_counter()
                source.write_bytes(data)
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                invocation = runtime.mcp.call_tool(tool, args)
                elapsed = round(1000 * (time.perf_counter() - started), 3)
                previous = invocation.get("context_id", "")
                proof = invocation.get("verify") or invocation
                plan = invocation.get("plan") or invocation.get("selection") or {}
                after = source.stat()
                assert after.st_mtime_ns == stamp.st_mtime_ns and after.st_size == stamp.st_size
                assert source.read_bytes() == data
                row = dict(kind="dotnet", route=route, value=value, expected=value == 3, ms=elapsed,
                           ok=invocation["ok"], runner=proof["runner"], error=proof.get("error"),
                           mode=proof.get("build_mode"), commands=list(commands), tests=plan["tests"],
                           target=targets, passed=[s["passed"] for s in proof["suites"]],
                           cache_hit=proof.get("cache_hit"), mtime_ns=stamp.st_mtime_ns,
                           bytes=after.st_size, source_sha256=hashlib.sha256(data).hexdigest())
                print(name, value, elapsed, row["mode"], row["error"], row["passed"], commands, flush=True)
                assert row["mode"] == "solution" and row["cache_hit"] is False
                assert [entry[0] for entry in commands] == ["--version", "build", "test", "test"]
                assert [entry[1] for entry in commands] == [
                    0, 0, *(int(value == 2 and test == targets[1]) for test in row["tests"])]
                rows.append(row)
            assert fixture["proof_matches"](rows, ["dotnet"])
            runs[name] = rows
    finally:
        runtime.iron_cage.spawn_caged = spawn
        if initial is None:
            os.environ.pop(switch, None)
        else:
            os.environ[switch] = initial
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt" or args.out.exists():
        parser.error("requires Windows, enabled Python assertions and an unused output path")
    release = args.release.resolve()
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine import polyglot_verify
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    assert Path(polyglot_verify.__file__).resolve().parents[2] == release
    path = Path(__file__).with_name("measure_polyglot_verification.py")
    result = dict(epoch=release.name, fixture_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory(prefix="chimera-sdk-fallback-") as folder:
        root = Path(folder) / "repo"
        root.mkdir()
        runtime = OmegaSpineRuntime(ops_dir=Path(folder) / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            result.update(exercise(runtime, root, runpy.run_path(str(path))))
        finally:
            runtime.close()
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, allow_nan=False)


if __name__ == "__main__":
    main()
