"""Measure Node CLI batching on the unchanged polyglot correctness fixture.

On Linux call probe() from a peer_guard.reserve context in a verified slot.
The Windows A/B driver starts fresh interpreters for each arm and route.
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
import time
from pathlib import Path
from unittest.mock import patch

FIXTURE = Path(__file__).with_name("measure_polyglot_verification.py")
KINDS = ("mjs", "mts", "js", "ts", "cjs", "cts", "batch", "interpolation")
ROUTES = ("direct", "agent")
ARMS = ("baseline", "candidate", "serial")


def probe(release, route, arm, *, recheck=None):
    import chimera_tp
    from chimera_tp.omega_spine.iron_cage import IronCage

    assert __debug__ and route in ROUTES and arm in ARMS
    assert Path(chimera_tp.__file__).resolve().parents[1] == release
    if sys.platform.startswith("linux"):
        from chimera_tp.platform.peer_guard import in_verified_slot

        assert in_verified_slot() and recheck is not None
    fixture = runpy.run_path(str(FIXTURE))
    launches = []
    original = IronCage.spawn_caged

    def track(cage, argv, **options):
        assert options["bypass_cache"] and not options["use_singleflight"] and not options["retain_result"]
        before = time.perf_counter()
        response = original(cage, argv, **options)
        elapsed = round((time.perf_counter() - before) * 1000, 3)
        status = response.get("caged") or {}
        assert not response["timed_out"] and not response["singleflight_hit"]
        assert response["pid"] > 0 and response["exit_code"] in (0, 1)
        if os.name == "nt" and arm != "baseline":
            assert status["job_attached"] and status["work_conserving"] and status["priority_applied"]
            assert not status["affinity_applied"] and not status["eco_qos_applied"]
        files = [arg[2:] for arg in argv if arg.startswith("./")]
        if "--test" in argv and arm != "baseline":
            assert "--test-concurrency=1" in argv
            assert sum(s.startswith("--test-reporter=") for s in argv) == 2
        launches.append(dict(kind="test" if "--test" in argv else "syntax", files=files, ms=elapsed,
                             pid=response["pid"], exit_code=response["exit_code"],
                             job=status.get("job_attached"), work_conserving=status.get("work_conserving")))
        return response

    kinds = KINDS[-2:] if arm == "serial" else KINDS
    settings = {"CHIMERA_NODE_BATCH": "0" if arm == "serial" else "1"}
    rows = []
    with patch.dict(os.environ, settings), patch.object(IronCage, "spawn_caged", track):
        for kind in kinds:
            if recheck:
                recheck()
            observed = fixture["measure"]([kind], cycle=route == "agent")
            assert fixture["proof_matches"](observed, [kind]), observed
            for row in observed:
                commands = [launches.pop(0)]
                while launches and launches[0]["kind"] == "test":
                    commands.append(launches.pop(0))
                row["commands"] = commands
                rows.append(row)
            assert not launches
    session = dict(release=release.name, route=route, arm=arm, rows=rows,
                   fixture_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
    check(session)
    return session


def check(session):
    fixture = runpy.run_path(str(FIXTURE))
    assert session["fixture_sha256"] == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    arm = session["arm"]
    assert arm in ARMS and session["route"] in ROUTES
    kinds = KINDS[-2:] if arm == "serial" else KINDS
    assert fixture["proof_matches"](session["rows"], kinds)
    for row in session["rows"]:
        commands = row["commands"]
        gate, *runs = commands
        assert gate["kind"] == "syntax" and gate["exit_code"] == 0
        multi = row["kind"] in KINDS[-2:]
        assert len(gate["files"]) == (8 if multi else 1)
        assert len(runs) == (2 if multi and arm != "candidate" else 1)
        assert all(r["kind"] == "test" for r in runs)
        assert sorted(f for r in runs for f in r["files"]) == sorted(row["target"])
        for run in runs:
            should_fail = not row["expected"] and any(f != "direct.test.cjs" for f in run["files"])
            assert run["exit_code"] == int(should_fail)
        assert math.isfinite(row["ms"]) and row["ms"] > 0
        assert all(math.isfinite(c["ms"]) and 0 < c["ms"] <= row["ms"] + 16 and c["pid"] > 0 for c in commands)
        # The original Windows fixture uses monotonic(), whose granularity
        # on CPython 3.11 can be ~15.6 ms. Command clocks use perf_counter().
        assert sum(c["ms"] for c in commands) <= row["ms"] + 16


def summarize(sessions):
    stats = {}
    for arm in ARMS:
        for group, multiple in (("single", False), ("multi", True)):
            selected = [r for s in sessions if s["arm"] == arm for r in s["rows"]
                        if (r["kind"] in KINDS[-2:]) == multiple]
            if not selected:
                continue
            ms = sorted(r["ms"] for r in selected)
            stats[arm + "_" + group] = dict(
                n=len(ms), median=statistics.median(ms), p95=ms[math.ceil(len(ms) * .95) - 1],
                max=max(ms), launches=sum(len(r["commands"]) for r in selected),
                test_files=sum(len(r["tests"]) for r in selected),
            )
    return stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--pairs", type=int, default=4)
    p.add_argument("--probe", nargs=2, help=argparse.SUPPRESS)
    args = p.parse_args()
    if not __debug__ or os.name != "nt" or not 1 <= args.pairs <= 100:
        p.error("requires Windows, assertions and positive pairs")
    if args.probe:
        route, arm = args.probe
        release = (args.baseline if arm == "baseline" else args.candidate).resolve()
        sys.path.insert(0, str(release))
        print(json.dumps(probe(release, route, arm), allow_nan=False))
        return
    if not args.out or args.out.exists():
        p.error("select a fresh --out path")
    sessions = []
    for pair in range(args.pairs):
        for i, route in enumerate(ROUTES):
            order = ARMS[::(-1 if (i + pair) % 2 else 1)]
            for arm in order:
                command = [sys.executable, "-B", __file__, str(args.baseline), str(args.candidate),
                           "--probe", route, arm]
                session = json.loads(subprocess.check_output(command, timeout=180))
                session["pair"] = pair
                check(session)
                sessions.append(session)
                print(pair, route, arm, len(session["rows"]), flush=True)
    report = dict(pairs=args.pairs, sessions=sessions, summary=summarize(sessions))
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(report, stream, allow_nan=False)
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
