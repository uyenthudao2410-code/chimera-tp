"""Alternate two installed releases on the original restored xUnit fixture.

Each arm uses a fresh Python runtime, compiler lifetime and checkout. Report
wall time including the edit and MCP call. Keep restore and cold costs visible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import runpy
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from .verify_compiler_start import project_commands
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_compiler_start import project_commands


def millis(start):
    return round((time.perf_counter() - start) * 1000, 3)


def metrics(rows):
    ordered = sorted(row["ms"] for row in rows)
    return dict(n=len(ordered), median_ms=round(statistics.median(ordered), 3),
                p95_ms=ordered[math.ceil(len(ordered) * .95) - 1], max_ms=ordered[-1],
                under_5s=sum(n < 5000 for n in ordered))


def summarize(sessions):
    result = {}
    for route in ("direct", "agent"):
        for arm in ("baseline", "candidate"):
            selected = [s for s in sessions if s["route"] == route and s["arm"] == arm]
            result[route + "_" + arm] = {
                phase: metrics([r for s in selected for r in s["rows"] if r["phase"] == phase])
                for phase in ("cold", "edit", "repeat")
            }
    return result


def measure(release, route, arm, edits):
    import psutil
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine import polyglot_verify
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    assert Path(polyglot_verify.__file__).resolve().parents[2] == release
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    case = runpy.run_path(str(fixture))
    pid = 0
    rows = []
    commands = []

    def trace(argv, **kwargs):
        t0 = time.perf_counter()
        result = spawn(argv, **kwargs)
        status = result.get("caged") or {}
        stopped = time.perf_counter()
        commands.append(dict(command=Path(argv[1]).name.lower(), ms=round(1000 * (stopped - t0), 3),
                             start_ms=round(1000 * (t0 - origin), 3), end_ms=round(1000 * (stopped - origin), 3),
                             pid=result.get("pid"), singleflight_hit=result.get("singleflight_hit"),
                             assembly=Path(argv[-3]).name if argv[1] == "exec" else "",
                             exit_code=result["exit_code"], timed_out=result["timed_out"],
                             detached_stdio=result.get("detached_stdio", False),
                             job=status.get("job_attached"), work_conserving=status.get("work_conserving"),
                             priority=status.get("priority_applied"),
                             affinity=status.get("affinity_applied"), eco=status.get("eco_qos_applied")))
        return result

    with tempfile.TemporaryDirectory(prefix="chimera-dotnet-ab-") as directory:
        scratch = Path(directory)
        repo = scratch / "dotnet"
        repo.mkdir()
        rt = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            spawn = rt.iron_cage.spawn_caged
            rt.iron_cage.spawn_caged = trace
            t0 = time.perf_counter()
            core, target = case["dotnet_case"](repo)
            restore_ms = millis(t0)
            original = core.read_bytes()
            stat = core.stat()
            previous = ""
            values = [2] + [3 if i % 2 == 0 else 2 for i in range(edits)]
            values.append(values[-1])
            for i, value in enumerate(values):
                phase = "cold" if not i else "repeat" if i == len(values) - 1 else "edit"
                commands.clear()
                args = dict(repo=str(repo), changed_files=["Core/Calc.cs"],
                            timeout_s=90, offload="local", auto_harvest=False)
                tool = "chimera_commit_verify"
                if route == "agent":
                    tool = "chimera_hive_cortex"
                    args.update(action="agent_cycle", goal="verify", previous=previous)
                data = original.replace(b"2", str(value).encode())
                origin = t0 = time.perf_counter()
                core.write_bytes(data)
                os.utime(core, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                st = core.stat()
                assert st.st_size == stat.st_size and st.st_mtime_ns == stat.st_mtime_ns
                edit_ms = millis(t0)
                result = rt.mcp.call_tool(tool, args)
                elapsed = millis(t0)
                previous = result.get("context_id", "")
                proof = result.get("verify") or result
                plan = result.get("plan") or result.get("selection") or {}
                suites = proof.get("suites", [])
                info = proof.get("build", {})
                row = dict(kind="dotnet", phase=phase, value=value, expected=value == 3,
                           ok=result.get("ok"), runner=proof.get("runner"), cache_hit=proof.get("cache_hit"),
                           error=proof.get("error"), edit_ms=edit_ms, ms=elapsed, tests=plan.get("tests", []),
                           target=target, passed=[s["passed"] for s in suites], commands=list(commands),
                           files_read=result.get("files_read"), build=info, mode=proof.get("build_mode"),
                           source_sha256=hashlib.sha256(data).hexdigest(), bytes=st.st_size,
                           mtime_ns=st.st_mtime_ns)
                if arm == "candidate":
                    pid = info.get("compiler_pid")
                    assert pid, (row, str(proof.get("stderr", ""))[-320:])
                    worker = psutil.Process(pid)
                    row.update(compiler_rss_mib=round(worker.memory_info().rss / (1 << 20), 3),
                               compiler_cpu_s=round(sum(worker.cpu_times()[:2]), 4),
                               compiler_priority=int(worker.nice()))
                assert [s["tests"][0] for s in suites] == row["tests"]
                rows.append(row)
        finally:
            rt.close()
    assert case["proof_matches"](rows[:3], ["dotnet"])
    return dict(arm=arm, route=route, release=release.name, restore_ms=restore_ms, rows=rows,
                worker_closed=None if not pid else not psutil.pid_exists(pid),
                fixture_sha256=hashlib.sha256(fixture.read_bytes()).hexdigest())


def check_session(session, edits):
    rows = session["rows"]
    candidate = session["arm"] == "candidate" or session.get("graph_baseline") is True
    assert len(rows) == edits + 2 and len({r["mtime_ns"] for r in rows}) == 1
    assert len({r["bytes"] for r in rows}) == 1 and len({r["source_sha256"] for r in rows}) == 2
    stamps, inputs = {}, {}
    for i, row in enumerate(rows):
        value = 2 + min(i, edits) % 2
        expected = value == 3
        phase = "cold" if i == 0 else "repeat" if i > edits else "edit"
        assert row["phase"] == phase and row["value"] == value
        assert row["source_sha256"] == inputs.setdefault(value, row["source_sha256"])
        assert row["ok"] is row["expected"] is expected
        assert row["runner"] == "dotnet_test" and row["cache_hit"] is False
        assert row["error"] == (None if expected else "tests_failed")
        assert row["target"] == ["Direct.Tests/Direct.Tests.csproj", "Indirect.Tests/Indirect.Tests.csproj"]
        assert sorted(row["tests"]) == row["target"] and len(row["passed"]) == 2
        assert dict(zip(row["tests"], row["passed"])) == dict(zip(row["target"], [1, int(expected)]))
        assert math.isfinite(row["ms"]) and row["ms"] > row["edit_ms"] >= 0
        raw = row["commands"]
        assert not any(r["timed_out"] for r in raw)
        commands = project_commands(row["build"], raw)
        if commands is not raw:
            assert candidate and not i and row["build"]["fact_index"] == "verified"
        parallel = row["build"].get("test_runner") == "xunit_adapter"
        indexed = not i and parallel
        if indexed:
            # These IDs came from an independent standard VSTest run of this exact fixture.
            assert row["build"]["fact_index"] == "verified" and row["build"]["declared_facts"] == 2
            assert row["build"]["declarations_sha256"] == "f19acdf501fb6ab4872df34fc295bbd166864f1d558c207bf3054f1e6b08f0be"
            assert row["build"]["inventory_sha256"] == "3d54b84fd9859e90e8aa84e96973a1ab6fd1b14056ec9617f370531a28b8dc69"
        if i:
            assert "fact_index" not in row["build"]
        if parallel:
            assert candidate and len(commands) >= 2
            assert all(0 <= c["start_ms"] < c["end_ms"] <= row["ms"] and
                       abs(c["ms"] - (c["end_ms"] - c["start_ms"])) < .002 for c in raw)
            assert all(a["end_ms"] <= b["start_ms"] for a, b in zip(commands[:-2], commands[1:-1]))
            assert min(c["start_ms"] for c in commands[-2:]) >= max((c["end_ms"] for c in commands[:-2]), default=0)
        else:
            assert 0 < sum(c["ms"] for c in commands) <= row["ms"] + .01
        if candidate:
            info = row["build"]
            assert row["mode"] == "content_graph" and info["projects"] == 4
            assert info["compiler_reused"] is bool(i)
            assert info["compiler_pid"] == rows[0]["build"]["compiler_pid"] > 0
            assert info["artifacts_sha256"] == stamps.setdefault(value, info["artifacts_sha256"])
            assert info["compiled"] == (
                ["Api", "Core", "Direct.Tests", "Indirect.Tests"] if not i else [] if i > edits else ["Core"])
            assert info["compiled_count"] == len(info["compiled"]) == 4 - info["reused_count"]
            assert info["forced"] == info["compiled"] and row["compiler_rss_mib"] > 0
            assert all(c["job"] and c["work_conserving"] and not c["affinity"] and not c["eco"]
                       for c in commands)
            assert (info.get("replay") == "verified") == (phase == "edit")
            builds = [] if i > edits else ["csc.dll"] if i else ["msbuild.dll"]
            source = info.get("sdk_source", "cli")
            if "sdk_source" in info:
                assert row["compiler_priority"] == 0x4000 and all(c["priority"] for c in commands)
            assert source == "cli" or (source == "verified_layout" and i and info["compiler_reused"])
            probe = ["--version"] if source == "cli" else []
            if parallel:
                assert [c["command"] for c in commands] == [*probe, *builds, "exec", "exec"]
                assert all(c["exit_code"] == 0 for c in commands[:-2])
                assert {c["assembly"]: c["exit_code"] for c in commands[-2:]} == {
                    "Direct.Tests.dll": 0, "Indirect.Tests.dll": int(not expected)}
                assert all(c["pid"] > 0 and c["singleflight_hit"] is False for c in commands)
                assert len(set(info["test_pids"])) == 2
                assert set(info["test_pids"]) == {c["pid"] for c in commands[-2:]}
                assert info["inventory_sha256"] == rows[0]["build"]["inventory_sha256"]
                assert info["test_ms"] >= max(c["ms"] for c in commands[-2:]) - .01
            else:
                assert [c["command"] for c in commands] == [*probe, *builds, "vstest.console.dll"]
                assert [c["exit_code"] for c in commands] == [0] * (len(probe) + len(builds)) + [int(not expected)]
        else:
            assert [c["command"] for c in commands] == ["--version", "build", "test", "test"]
            assert [c["exit_code"] for c in commands] == [
                0, 0, *(int(not expected and f == row["target"][1]) for f in row["tests"])]
    if candidate:
        assert stamps[2] != stamps[3] and session["worker_closed"] is True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--edits", type=int, default=4)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--probe", nargs=2, metavar=("ROUTE", "ARM"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != "nt" or not __debug__ or args.pairs < 1 or args.edits < 2:
        parser.error("requires Windows, Python assertions, positive pairs and at least two edits")
    if args.probe:
        route, arm = args.probe
        session = measure(getattr(args, arm).resolve(), route, arm, args.edits)
        check_session(session, args.edits)
        print(json.dumps(session, allow_nan=False))
        return
    if not args.out or args.out.exists():
        parser.error("choose a fresh --out path")
    sessions = []
    for pair in range(args.pairs):
        for i, route in enumerate(("direct", "agent")):
            order = ["baseline", "candidate"]
            if (i + pair) % 2:
                order.reverse()
            for arm in order:
                # A graph-capable baseline (v47+) must satisfy the same
                # compiler/assembly assertions as the candidate.
                graph = (getattr(args, arm) / "chimera_tp/omega_spine/dotnet_build.py").is_file()
                subject = getattr(args, arm)
                command = [sys.executable, "-B", __file__, str(subject), str(subject),
                           "--edits", str(args.edits), "--probe", route, "candidate" if graph else arm]
                output = subprocess.check_output(command, timeout=120 + 100 * (args.edits + 2))
                session = json.loads(output)
                session["pair"] = pair
                session["arm"] = arm
                session["graph_baseline"] = arm == "baseline" and graph
                sessions.append(session)
                print(pair, route, arm, [r["ms"] for r in session["rows"]], flush=True)
    summary = summarize(sessions)
    payload = dict(pairs=args.pairs, edits=args.edits, sessions=sessions, summary=summary)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, allow_nan=False)
    print(json.dumps(summary))
    if any(summary[k]["edit"]["max_ms"] >= 5000 for k in summary if k.endswith("_candidate")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
