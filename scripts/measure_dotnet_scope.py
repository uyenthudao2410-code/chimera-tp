"""Alternate narrow and cumulative edits on a restored graph in fresh workspaces."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import runpy
import statistics
import sys
import tempfile
import time
from pathlib import Path

CORE = "Core/Calc.cs"
API = "Api/Service.cs"
DIRECT = "Direct.Tests/Direct.Tests.csproj"
INDIRECT = "Indirect.Tests/Indirect.Tests.csproj"
ROUTES = ("last_file", "both_files")
SEQUENCE = [(3, 0), (3, 1), (2, 1), (2, 0), (3, 0)]


def change(path, before, after):
    info = path.stat()
    original = path.read_bytes()
    replacement = original.replace(before.encode(), after.encode())
    assert replacement != original and len(original) == len(replacement)
    path.write_bytes(replacement)
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert path.stat().st_mtime_ns == info.st_mtime_ns


def session(release, case, mode, pair):
    import psutil
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    rows, previous, pids = [], "", set()
    with tempfile.TemporaryDirectory(prefix="chimera-scope-ab-") as directory:
        scratch = Path(directory)
        repo = scratch / "local"
        repo.mkdir()
        core, tests = case(repo)
        assert tests == [DIRECT, INDIRECT]
        change(core, "=> 2;", "=> 3;")
        api = repo / API
        api.write_bytes(api.read_bytes().replace(b"Calc.Value();", b"Calc.Value() + 0;"))
        runtime = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            for i, (n, delta) in enumerate(SEQUENCE):
                last = API if i % 2 else CORE
                changed = [CORE, API] if mode == "both_files" or i == 0 else [last]
                params = dict(repo=str(repo), action="agent_cycle", goal="verify", previous=previous,
                              changed_files=changed, offload="local", auto_harvest=False, timeout_s=90)
                started = time.perf_counter()
                if i:
                    old_n, old_delta = SEQUENCE[i - 1]
                    if last == API:
                        change(api, f"+ {old_delta};", f"+ {delta};")
                    else:
                        change(core, f"=> {old_n};", f"=> {n};")
                result = runtime.mcp.call_tool("chimera_hive_cortex", params)
                elapsed = round((time.perf_counter() - started) * 1000, 3)
                previous = result.get("context_id", "")
                proof = result["verify"]
                build = proof.get("build", {})
                tests = result["plan"]["tests"]
                outcomes = {s["tests"][0]: s["passed"] for s in proof["suites"]}
                expected = n + delta == 3
                should = {INDIRECT: int(expected)}
                if CORE in changed:
                    should[DIRECT] = 1
                assert result["ok"] is expected and proof["cache_hit"] is False
                assert proof.get("error") == (None if expected else "tests_failed")
                assert sorted(tests) == sorted(should) and outcomes == should
                assert build.get("compiler_pid") and proof["build_mode"] == "content_graph"
                pids.add(build["compiler_pid"])
                rows.append(dict(i=i, values=[n, delta], changed=changed, ms=elapsed, ok=result["ok"],
                                 tests=tests, counts=outcomes, cache_hit=proof["cache_hit"], build=build,
                                 digests=[hashlib.sha256(file.read_bytes()).hexdigest() for file in (core, api)],
                                 stamps=[file.stat().st_mtime_ns for file in (core, api)]))
                print(pair, mode, i, elapsed, build["compiler_reused"], build["compiled_count"], expected, flush=True)
        finally:
            runtime.close()
    assert len({tuple(row["stamps"]) for row in rows}) == 1
    assert not any(psutil.pid_exists(pid) for pid in pids)
    if "scope_reused" in rows[0]["build"]:
        for row in rows:
            info = row["build"]
            index = row["i"]
            assert info["scope_reused"] == (mode == "last_file" and index % 2 == 1)
            assert info["compiler_reused"] == (index != 0) and len(pids) == 1
            assert info["selected_suites"] == len(row["tests"]) and info["build_suites"] == 2
            if index:
                assert info["compiled"] == ["Api" if index % 2 else "Core"]
                assert info["replay"] == "verified"
    return dict(pair=pair, mode=mode, rows=rows, workers=len(pids), workers_closed=True)


def summarize(runs, mode):
    selected = [s for s in runs if s["mode"] == mode]
    edits = [r for s in selected for r in s["rows"][1:]]
    ordered = sorted(r["ms"] for r in edits)
    return dict(n=len(edits), median=statistics.median(ordered), p95=ordered[math.ceil(len(ordered)*.95)-1],
                max=ordered[-1], under5=sum(t < 5000 for t in ordered),
                compiles=sum(r["build"]["compiled_count"] for r in edits),
                reused=sum(r["build"]["compiler_reused"] for r in edits),
                suites=sum(len(r["tests"]) for r in edits), workers=sum(s["workers"] for s in selected),
                build=statistics.median(r["build"]["build_ms"] for r in edits),
                test_ms=statistics.median(r["build"]["test_ms"] for r in edits))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("fixture", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--pairs", type=int, default=4)
    args = p.parse_args()
    assert __debug__ and args.pairs >= 1 and os.name == "nt" and not args.output.exists()
    release = args.release.resolve()
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine import dotnet_build
    assert Path(dotnet_build.__file__).resolve().parents[2] == release
    case = runpy.run_path(str(args.fixture))["dotnet_case"]
    runs = []
    for pair in range(args.pairs):
        for mode in ROUTES[::(-1 if pair % 2 else 1)]:
            run = session(release, case, mode, pair)
            assert all(r["digests"] == ref["digests"] for r, ref in zip(
                run["rows"], (runs[0] if runs else run)["rows"], strict=True))
            runs.append(run)
    result = dict(epoch=release.name, fixture=hashlib.sha256(args.fixture.read_bytes()).hexdigest(),
                  tool=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), pairs=args.pairs, runs=runs,
                  summary={mode: summarize(runs, mode) for mode in ROUTES})
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, allow_nan=False, indent=2)
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
