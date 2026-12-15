"""Measure dependency fan-out when every C# edit follows Roslyn retirement.

The two arms use separate Python processes and restored workspaces. The graph
alternates full and indirect-only verification, preserving size and mtime.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import measure_dotnet_scope as scope
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import measure_dotnet_scope as scope

FIXTURE = Path(__file__).with_name("measure_polyglot_verification.py")
IDLE_SECONDS = .65


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def exercise(root, runtime):
    import psutil

    core, suites = runpy.run_path(str(FIXTURE))["dotnet_case"](root)
    assert suites == [scope.DIRECT, scope.INDIRECT]
    scope.change(core, "=> 2;", "=> 3;")
    api = root / scope.API
    api.write_bytes(api.read_bytes().replace(b"Calc.Value();", b"Calc.Value() + 0;"))
    session = runtime.iron_cage.dotnet_session()
    session._idle_s = IDLE_SECONDS
    rows, previous = [], ""
    for index, (value, offset) in enumerate(scope.SEQUENCE):
        indirect = bool(index % 2)
        changed = [scope.API] if indirect else [scope.CORE] if index else [scope.CORE, scope.API]
        params = dict(action="agent_cycle", goal="verify", previous=previous, changed_files=changed,
                      repo=str(root), auto_harvest=False, offload="local", timeout_s=90)
        started = time.perf_counter()
        if index:
            last, amount = scope.SEQUENCE[index-1]
            if indirect:
                scope.change(api, f"+ {amount};", f"+ {offset};")
            else:
                scope.change(core, f"=> {last};", f"=> {value};")
        result = runtime.mcp.call_tool("chimera_hive_cortex", params)
        end = time.perf_counter()
        previous = result.get("context_id", "")
        tests = result["plan"]["tests"]
        proof = result["verify"]
        info = proof["build"]
        worker = psutil.Process(info["compiler_pid"])
        assert worker.ppid() == os.getpid() and worker.name().lower() == "vbcscompiler.exe"
        launched = worker.create_time()
        worker.wait(timeout=IDLE_SECONDS + 10)
        waited = time.perf_counter() - end
        assert not worker.is_running() and session.verified_state() == (None, None)
        assert info["compiler_reused"] is False and info["sdk_source"] == "cli"
        expected = value + offset == 3
        counts = {s["tests"][0]: s["passed"] for s in proof["suites"]}
        target = {scope.INDIRECT: int(expected)}
        if not indirect:
            target[scope.DIRECT] = 1
        assert sorted(tests) == sorted(target) and len(proof["suites"]) == len(target)
        assert counts == target and result["ok"] is expected and proof["cache_hit"] is False
        assert proof.get("error") == (None if expected else "tests_failed")
        rows.append(dict(i=index, values=[value, offset], changed=changed, tests=tests,
                         ms=round((end - started) * 1000, 3), ok=result["ok"], counts=counts,
                         cache_hit=proof["cache_hit"], build=info, created=launched,
                         idle_exit_s=round(waited, 3), digests=[sha(core), sha(api)],
                         stamps=[p.stat().st_mtime_ns for p in (core, api)]))
    assert len({tuple(row["stamps"]) for row in rows}) == 1
    return rows


def trial(release):
    if os.environ.get("CHIMERA_DOTNET_RETIRED_SCOPE") == "0":
        raise RuntimeError("requires the unmodified policy")
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine import dotnet_build
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    assert Path(dotnet_build.__file__).resolve().parents[2] == release
    with tempfile.TemporaryDirectory(prefix="chimera-retired-scope-") as folder:
        scratch = Path(folder)
        repo = scratch / "local"
        repo.mkdir()
        agent = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            rows = exercise(repo, agent)
        finally:
            agent.close()
    return dict(epoch=release.name, rows=rows, workers=len(rows), workers_closed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-baseline-resume", action="store_true",
                        help="measure a control with CHIMERA_DOTNET_RESUME=0 only in baseline children")
    parser.add_argument("--pairs", type=int, default=4)
    args = parser.parse_args()
    if os.name != "nt" or not __debug__:
        parser.error("requires Windows and assertions")
    if args.probe:
        print(json.dumps(trial(args.probe.resolve()), allow_nan=False))
        return
    if not args.baseline or not args.candidate or not args.out or args.out.exists() or args.pairs < 1:
        parser.error("choose a baseline, a candidate, a positive number of pairs and a fresh output")
    runs = []
    for pair in range(args.pairs):
        for index in (0, 1)[::(-1 if pair % 2 else 1)]:
            arm = ("baseline", "candidate")[index]
            root = getattr(args, arm)
            command = [sys.executable, "-B", str(Path(__file__).resolve()), "--probe", str(root)]
            child_env = os.environ.copy()
            if args.no_baseline_resume:
                if arm == "baseline":
                    child_env["CHIMERA_DOTNET_RESUME"] = "0"
                else:
                    child_env.pop("CHIMERA_DOTNET_RESUME", None)
            run = json.loads(subprocess.check_output(command, timeout=540, env=child_env))
            runs.append(dict(pair=pair, mode=arm, **run))
            print(pair, arm, [row["ms"] for row in run["rows"]], flush=True)
    summary = {arm: scope.summarize(runs, arm) for arm in ("baseline", "candidate")}
    report = dict(pairs=args.pairs, runs=runs, summary=summary, idle_s=IDLE_SECONDS,
                  fixture=sha(FIXTURE), tool=sha(Path(__file__)), scope_tool=sha(Path(scope.__file__)))
    report["disable_baseline_resume"] = args.no_baseline_resume
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(report, stream, allow_nan=False)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
