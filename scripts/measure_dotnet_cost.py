"""Measure fresh C# verification in a Windows Job Object with paired, alternating arms."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import statistics
import sys
import time
from unittest.mock import patch

if __package__:
    from .verify_compiler_start import startup_pid
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_compiler_start import startup_pid

FIXTURE = "b3668585a0605368f036d8164e8951b6a6f5d758782a981c34cb6f2c6a20df9a"
INVENTORY = "3d54b84fd9859e90e8aa84e96973a1ab6fd1b14056ec9617f370531a28b8dc69"
ARMS = ("baseline", "candidate")
ROUTES = ("direct", "agent")
TASK = "3e2d675146f73e41ff0a21a864957d5b62be7d9951ebb6407c96b02a3b756ce9"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sources(root):
    """Hash actual verifier inputs, including the MSBuild target and installed native hosts."""
    spine = root / "chimera_tp" / "omega_spine"
    files = [*spine.glob("dotnet_*.py"), spine / "dotnet_receipt.targets",
             *(spine / name for name in ("iron_cage.py", "polyglot_verify.py", "streamable_mcp.py", "agent_cycle.py"))]
    return {file.name: digest(file.read_bytes()) for file in sorted(files)}


def harness():
    return {name: digest(Path(__file__).with_name(name).read_bytes()) for name in (
        "measure_dotnet_cost.py", "measure_dotnet_graph.py", "measure_polyglot_verification.py",
        "verify_compiler_start.py", "windows_job_cost.py",
    )}


def one(arm, route, release, contrast="facts"):
    from chimera_tp.omega_spine import dotnet_adapter

    assert Path(dotnet_adapter.__file__).resolve().parents[2] == release
    tools = {"adapter": digest(dotnet_adapter.host_path().read_bytes())}
    if arm == "candidate" or contrast == "startup":
        from chimera_tp.omega_spine import dotnet_facts
        tools["task"] = digest(dotnet_facts.task_path().read_bytes())
        assert tools["task"] == dotnet_facts.TASK_SHA256 == TASK
    measure = runpy.run_path(str(Path(__file__).with_name("measure_dotnet_graph.py")))
    session = measure["measure"](release, route, "candidate", 2)
    measure["check_session"](session, 2)
    return dict(arm=arm, route=route, session=session, tools=tools)


def plan(pairs):
    if type(pairs) is not int or not 1 <= pairs <= 100:
        raise ValueError("choose 1..100 paired blocks")
    for pair in range(pairs):
        for i, route in enumerate(ROUTES):
            for arm in ARMS[::-1 if (pair + i) % 2 else 1]:
                yield pair, route, arm


def distribution(values):
    data = sorted(values)
    assert data and all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in data)
    return {"n": len(data), "median": statistics.median(data), "p95": data[math.ceil(.95 * len(data)) - 1],
            "max": data[-1]}


def cold_ms(record):
    # Time the actual tool call. Waiting on the outer observer's two pipe
    # handshakes belongs to the harness and remains visible in rows[0].ms.
    return record["timed"]["call_ns"] / 1e6


def marker(name):
    print(json.dumps({"marker": name, "pid": os.getpid()}), flush=True)
    if sys.stdin.readline().strip() != name:
        raise RuntimeError("observer synchronization failed")


def child(arm, route, release, contrast="facts"):
    assert arm in ARMS and route in ROUTES
    os.environ["CHIMERA_DOTNET_ADAPTER"] = "1"
    assert contrast in ("facts", "startup")
    for option in ("CHIMERA_DOTNET_FACTS", "CHIMERA_DOTNET_DETACHED"):
        os.environ[option] = "1" if arm == "candidate" or contrast == "startup" else "0"
    os.environ["CHIMERA_DOTNET_STARTUP_PROBE"] = "1" if contrast == "startup" and arm == "candidate" else "0"
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    inner = StreamableMcpServer.call_tool
    timing = {}

    def measured(self, name, args):
        if timing or name not in ("chimera_commit_verify", "chimera_hive_cortex"):
            return inner(self, name, args)
        timing["tool"] = name
        marker("begin")
        start = time.perf_counter_ns()
        result = inner(self, name, args)
        timing["call_ns"] = time.perf_counter_ns() - start
        marker("end")
        return result

    with patch.object(StreamableMcpServer, "call_tool", measured):
        record = one(arm, route, release, contrast)
    assert timing["call_ns"] > 0
    print(json.dumps(dict(**record, timed=timing), allow_nan=False), flush=True)


def validate(result, contrast="facts"):
    session = result["session"]
    assert session["route"] == result["route"] and result["route"] in ROUTES
    assert session["arm"] == "candidate" and session["worker_closed"] is True
    assert session["fixture_sha256"] == FIXTURE and result["arm"] in ARMS
    indexed = result["arm"] == "candidate" or contrast == "startup"
    first = session["rows"][0]
    startup = startup_pid(first["build"])
    assert (startup is not None) is (contrast == "startup" and result["arm"] == "candidate")
    assert all(startup_pid(row["build"]) is None for row in session["rows"][1:])
    if startup is not None:
        probe, = [c for c in first["commands"] if c["command"] == "csc.dll"]
        build, = [c for c in first["commands"] if c["command"] == "msbuild.dll"]
        assert probe["pid"] == startup and probe["detached_stdio"] is True
        assert max(probe["start_ms"], build["start_ms"]) < min(probe["end_ms"], build["end_ms"])
    assert first["build"]["test_runner"] == ("xunit_adapter" if indexed else "vstest")
    assert (result["tools"].get("task") == TASK) is indexed
    for row in session["rows"]:
        assert row["build"]["inventory_sha256"] == INVENTORY
        assert all(c["detached_stdio"] is indexed for c in row["commands"])
        assert all(c["singleflight_hit"] is False and c["pid"] > 0 for c in row["commands"])
        assert row["cache_hit"] is False
    assert all(r["build"]["test_runner"] == "xunit_adapter" for r in session["rows"][1:])
    job, timed = result["job"], result["timed"]
    assert timed["tool"] == ("chimera_commit_verify" if result["route"] == "direct" else "chimera_hive_cortex")
    assert 0 < timed["call_ns"] / 1e6 <= first["ms"] + 1
    assert timed["call_ns"] / 1e6 <= job["observed_ms"] + 1
    assert job["user_100ns"] > 0 and job["kernel_100ns"] > 0
    assert (job["user_100ns"] + job["kernel_100ns"]) / 1e7 >= first["compiler_cpu_s"] - .002
    expected = {c["pid"] for c in first["commands"]} | {job["pid"], first["build"]["compiler_pid"]}
    assert len(expected) == len(first["commands"]) + 2
    if startup is not None:
        assert job["names"][str(startup)] == "dotnet.exe"
    assert expected.issubset(job["seen"]), (expected, job["seen"])
    assert len(expected) <= len(job["seen"]) <= job["total"] and job["after_close"] == 0
    assert len(job["remaining"]) == job["active"] and set(job["remaining"]) <= set(job["seen"])
    worker = first["build"]["compiler_pid"]
    assert job["names"][str(worker)] == "vbcscompiler.exe"
    assert list(job["names"].values()).count("vbcscompiler.exe") == 1
    assert set(job["names"]) == {str(pid) for pid in job["seen"]} and len(job["seen"]) == len(set(job["seen"]))
    assert {worker, job["pid"]} <= set(job["remaining"])
    extra = set(job["remaining"]) - {worker, job["pid"]}
    assert all(job["names"][str(pid)] == "conhost.exe" for pid in extra)
    assert job["samples"] > 10 and job["peak_commit"] >= job["peak_single_commit"] > 0
    assert job["sampled_peak_rss"] > job["initial_rss"] > 0 and job["sampled_peak_private"] > 0


def costs(records):
    reports = {}
    for arm in ARMS:
        selected = [r for r in records if r["arm"] == arm]
        jobs = [r["job"] for r in selected]
        cpu = [(j["user_100ns"] + j["kernel_100ns"]) / 1e7 for j in jobs]
        cold = [cold_ms(r) for r in selected]
        sessions = [r["session"]["rows"] for r in selected]
        edits = [row["ms"] for rows in sessions for row in rows[1:-1]]
        reports[arm] = dict(
            cold_ms=distribution(cold), cold_under_5s=sum(v < 5000 for v in cold),
            edit_ms=distribution(edits), edits_under_5s=sum(v < 5000 for v in edits),
            repeat_ms=distribution(rows[-1]["ms"] for rows in sessions),
            restore_ms=distribution(r["session"]["restore_ms"] for r in selected),
            build_ms=distribution(rows[0]["build"]["build_ms"] for rows in sessions),
            test_ms=distribution(rows[0]["build"]["test_ms"] for rows in sessions),
            by_route={route: distribution(cold_ms(r) for r in selected if r["route"] == route) for route in ROUTES},
            cpu_s=distribution(cpu), cpu_total_s=sum(cpu), processes=distribution(j["total"] for j in jobs),
            sample_gap_max_ms=max(j["max_gap_ms"] for j in jobs),
            **{key + "_mib": distribution(j[key] / 2**20 for j in jobs)
               for key in ("peak_commit", "sampled_peak_rss", "sampled_peak_private")},
        )
    return reports


def verify(record):
    runs = record["runs"]
    contrast = record.get("contrast", "facts")
    assert contrast in ("facts", "startup")
    assert (record["schema"] == 1 and "contrast" not in record) or (
        record["schema"] == 2 and "contrast" in record and "verify_compiler_start.py" in record["harness"])
    assert record["harness"]["measure_polyglot_verification.py"] == FIXTURE
    assert len(runs) == record["pairs"] * 4
    assert len({r["tools"]["adapter"] for r in runs}) == 1
    graph = runpy.run_path(str(Path(__file__).with_name("measure_dotnet_graph.py")))
    for index, (pair, route, arm) in enumerate(plan(record["pairs"])):
        result = runs[index]
        assert (result["pair"], result["route"], result["arm"]) == (pair, route, arm)
        assert result["session"]["release"] == record["releases"][arm]
        graph["check_session"](result["session"], 2)
        validate(result, contrast)
    assert record["summary"] == costs(runs)


def series(path, pairs, release, baseline, contrast="facts"):
    from windows_job_cost import observe
    from chimera_tp.omega_spine.iron_cage import _JobExtendedLimitInfo

    partial = path.with_suffix(".jsonl")
    if path.exists() or partial.exists() or path == partial:
        raise ValueError("choose an unused JSON output and adjacent JSONL log")
    roots = {"baseline": baseline, "candidate": release}
    initial = {arm: sources(root) for arm, root in roots.items()}
    scripts = harness()
    assert scripts["measure_polyglot_verification.py"] == FIXTURE
    runs = []
    with partial.open("x", encoding="utf8", newline="\n") as stream:
        for pair, route, arm in plan(pairs):
            root = roots[arm]
            cmd = [sys.executable, "-B", "-X", "utf8", __file__, "--release", str(root),
                   "--child", arm, route, "--contrast", contrast]
            result = observe(cmd, _JobExtendedLimitInfo)
            assert (result["arm"], result["route"]) == (arm, route)
            validate(result, contrast)
            part = dict(pair=pair, **result)
            runs.append(part)
            stream.write(json.dumps(part, allow_nan=False, separators=(",", ":")) + "\n")
            stream.flush()
            print(pair, route, arm, round(cold_ms(part), 3), result["job"]["total"], flush=True)
    assert scripts == harness() and initial == {arm: sources(root) for arm, root in roots.items()}
    record = dict(schema=2, contrast=contrast, releases={arm: root.name for arm, root in roots.items()}, harness=scripts, runtime=initial,
                  pairs=pairs, runs=runs, summary=costs(runs), journal_sha256=digest(partial.read_bytes()))
    verify(record)
    with path.open("x", encoding="utf8") as stream:
        json.dump(record, stream, allow_nan=False, separators=(",", ":"))
    print(json.dumps(record["summary"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="previous package root, defaults to the same code with both flags off")
    parser.add_argument("--contrast", choices=("facts", "startup"), default="facts",
                        help="startup keeps facts and detached pipes enabled in BOTH arms")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--child", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != "nt" or not __debug__:
        parser.error("use Windows and an interpreter with assertions enabled")
    release = args.release.resolve(strict=True)
    sys.path.insert(0, str(release))
    if args.child:
        child(*args.child, release, args.contrast)
    elif args.out:
        series(args.out, args.pairs, release, (args.baseline or release).resolve(strict=True), args.contrast)
    else:
        parser.error("specify --out PATH")


if __name__ == "__main__":
    main()
