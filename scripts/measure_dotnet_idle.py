"""Paired Windows idle-expiry trials with real xUnit, Roslyn and external input.

Idle time is excluded from the foreground latency. The normal timer, private
job, CLI SDK selection, product measurement and test runner are all exercised.
Use --idle-s 45 to measure the unmodified worker lifetime.
"""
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

DIRECT = "Direct.Tests/Direct.Tests.csproj"
INDIRECT = "Indirect.Tests/Indirect.Tests.csproj"
VALUES = [(2, 2), (3, 3), (2, 2), (3, 3), (3, 2), (3, 3), (3, 3), (3, 3)]
PHASES = ("cold", "edit", "edit", "edit", "external", "external", "damaged", "untrusted")
FLAG = "CHIMERA_DOTNET_RESUME"
COPY_FLAG = "CHIMERA_DOTNET_COPY_REPAIR"
ARMS = ("disabled", "enabled", "rebuild")


def order(pair, route):
    # Rotate the starting arm and reverse it on the second route of every pair.
    offset = pair % len(ARMS)
    sequence = ARMS[offset:] + ARMS[:offset]
    return sequence[::-1] if (pair + int(route == "agent")) % 2 else sequence


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replace_bytes(path, content, stamp):
    assert len(content) == stamp.st_size
    path.write_bytes(content)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert path.stat().st_mtime_ns == stamp.st_mtime_ns and path.read_bytes() == content


def damage(file):
    stamp = file.stat()
    original = file.read_bytes()
    corrupt = original[:-1] + bytes([original[-1] ^ 1])
    replace_bytes(file, corrupt, stamp)
    return file, dict(before=sha(original), changed=sha(corrupt), size=len(original), mtime_ns=stamp.st_mtime_ns)


def verify(row, enabled, index, *, repair):
    core, value = VALUES[index]
    build = row["build"]
    success = core == 3 and core == value
    assert row["ok"] is success and row["cache_hit"] is False
    assert row["error"] == (None if success else "tests_failed")
    assert row["counts"] == {DIRECT: 1, INDIRECT: int(core == 3) + int(core == value)}
    assert row["witness"] == "".join(str(v) for _, v in VALUES[:index + 1])
    assert build["sdk_source"] == "cli" and build["compiler_reused"] is False
    resumed = enabled and index > 0
    assert build["product_receipt"] is resumed
    assert (0 < build.get("resumed_receipt_bytes", 0) <= 262144) == resumed
    if row["phase"] in ("damaged", "untrusted"):
        fault = row["damage"]
        assert fault["before"] != fault["changed"] and fault["after"] == fault["before"]
        if row["phase"] == "untrusted":
            assert fault["producer"]["before"] == fault["producer"]["after"] == fault["before"]
            assert fault["producer"]["changed"] == fault["changed"]
        if repair:
            assert build["recovery"] == "verified_dependency_copy"
            assert build["repair"]["sha256"] == fault["before"]
            assert build["repair"]["replaced_sha256"] == fault["changed"]
        elif resumed:
            assert build.get("recovery") == "artifacts_changed"
    if resumed and (row["damage"] is None or repair):
        assert build["test_runner"] == "xunit_adapter" and len(set(build["test_pids"])) == 2
        if row["phase"] == "edit":
            assert build["compiled"] == ["Core"] and build["replay"] == "verified"
        else:
            assert build["compiled_count"] == 0
        return
    if __package__:
        from .verify_adapter_evidence import indexed_cold
    else:
        from verify_adapter_evidence import indexed_cold

    indexed = indexed_cold(build, "external" if not resumed else None)
    assert build["compiled_count"] == 4
    if indexed:
        assert len(set(build["test_pids"])) == 2
    else:
        assert build["test_runner"] == "vstest" and "test_pids" not in build


def exercise(runtime, scratch, case, extra, route, arm, idle_s):
    enabled = arm != "disabled"
    import psutil

    root = scratch / "local"
    root.mkdir()
    source, targets = case(root)
    assert targets == [DIRECT, INDIRECT]
    (root / "Indirect.Tests/Freshness.cs").write_bytes(extra)
    external = scratch / "external.txt"
    witness = scratch / "witness.txt"
    external.write_bytes(b"2")
    source_stamp, data_stamp = source.stat(), external.stat()
    original = source.read_bytes()
    session = runtime.iron_cage.dotnet_session()
    session._idle_s = idle_s
    factory = session._factory
    launches = []

    def observe_start(*args):
        worker = factory(*args)
        launches.append(worker.pid)
        return worker

    session._factory = observe_start
    previous, rows = "", []
    for i, (core, value) in enumerate(VALUES):
        phase = PHASES[i]
        params = dict(repo=str(root), changed_files=["Core/Calc.cs"], offload="local",
                      timeout_s=90, auto_harvest=False)
        name = "chimera_commit_verify"
        if route == "agent":
            name = "chimera_hive_cortex"
            params.update(action="agent_cycle", goal="verify", previous=previous)
        fault = None
        repair = arm == "enabled" and phase == "damaged"
        if phase in ("damaged", "untrusted"):
            file, fault = damage(root / "Indirect.Tests/bin/Debug/net10.0/Core.dll")
            if phase == "untrusted":
                producer, fault["producer"] = damage(root / "Core/obj/Debug/net10.0/Core.dll")
        prior_launches = len(launches)
        content = original.replace(b"=> 2;", f"=> {core};".encode())
        started = time.perf_counter()
        if phase == "edit":
            replace_bytes(source, content, source_stamp)
        if fault is None:
            replace_bytes(external, str(value).encode(), data_stamp)
        result = runtime.mcp.call_tool(name, params)
        end = time.perf_counter()
        previous = result.get("context_id", "")
        proof = result.get("verify") or result
        plan = result.get("plan") or result["selection"]
        build = proof.get("build", {})
        spawned = launches[prior_launches:]
        worker = None
        if (enabled and phase == "external") or repair:
            assert not spawned and session._worker is None
            assert build["compiler_pid"] == 0 and build["compiler_skipped"] == "verified_products"
        else:
            assert spawned == [build["compiler_pid"]], (proof.get("error"), proof.get("stage"), build)
            worker = psutil.Process(build["compiler_pid"])
            assert worker.ppid() == os.getpid() and worker.name().casefold() == "vbcscompiler.exe"
        assert sorted(plan["tests"]) == targets and proof["build_mode"] == "content_graph"
        assert source.read_bytes() == content and source.stat().st_mtime_ns == source_stamp.st_mtime_ns
        assert external.read_bytes() == str(value).encode() and external.stat().st_mtime_ns == data_stamp.st_mtime_ns
        assert len(proof["suites"]) == len(targets)
        if fault:
            fault["after"] = sha(file.read_bytes())
            if phase == "untrusted":
                fault["producer"]["after"] = sha(producer.read_bytes())
        row = dict(i=i, phase=phase, core=core, external=value, ms=round(1000 * (end - started), 3),
                   source_sha256=sha(content), source_ns=source_stamp.st_mtime_ns, data_ns=data_stamp.st_mtime_ns,
                   witness=witness.read_text("ascii"), tests=plan["tests"], ok=result["ok"],
                   cache_hit=proof["cache_hit"], error=proof.get("error"), damage=fault, build=build,
                   counts={s["tests"][0]: s["passed"] for s in proof["suites"]},
                   created=None, worker_rss_mib=None, idle_exit_s=None, closed=None, launches=spawned)
        if worker is not None:
            row.update(created=worker.create_time(), worker_rss_mib=round(worker.memory_info().rss / 2**20, 3))
            worker.wait(timeout=idle_s + 10)
            row["idle_exit_s"] = round(time.perf_counter() - end, 3)
            row["closed"] = not worker.is_running()
            assert row["closed"]
        assert session.verified_state() == (None, None)
        print(route, arm, phase, row["ms"], row["idle_exit_s"], build["compiled"],
              build.get("resumed_receipt_bytes", 0), row["witness"], build.get("recovery", ""), flush=True)
        verify(row, enabled, i, repair=repair)
        if rows:
            assert build["inventory_sha256"] == rows[0]["build"]["inventory_sha256"]
            if worker is not None:
                assert all(row["created"] > r["created"] for r in rows if r["created"] is not None)
        if phase == "external":
            assert build["artifacts_sha256"] == rows[-1]["build"]["artifacts_sha256"]
        rows.append(row)
    return rows


def session(case, extra, pair, route, arm, idle_s):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    old = {name: os.environ.get(name) for name in (FLAG, COPY_FLAG)}
    os.environ[FLAG] = "0" if arm == "disabled" else "1"
    os.environ[COPY_FLAG] = "1" if arm == "enabled" else "0"
    try:
        with tempfile.TemporaryDirectory(prefix="chimera-idle-") as tmp:
            scratch = Path(tmp)
            rt = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                rows = exercise(rt, scratch, case, extra, route, arm, idle_s)
            finally:
                rt.close()
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return dict(pair=pair, route=route, arm=arm, enabled=arm != "disabled",
                repair_enabled=arm == "enabled", rows=rows)


def summarize(runs, arm):
    stats = {}
    # Earlier reports predate the producer-damage control. The verifier checks
    # their exact sequence separately, before computing these distributions.
    for phase in dict.fromkeys(row["phase"] for row in runs[0]["rows"]):
        rows = [row for run in runs if run["arm"] == arm
                for row in run["rows"] if row["phase"] == phase]
        values = sorted(r["ms"] for r in rows)
        stats[phase] = dict(n=len(values), median=statistics.median(values),
                            p95=values[math.ceil(.95 * len(values)) - 1], max=values[-1],
                            compiles=sum(r["build"]["compiled_count"] for r in rows),
                            launches=sum(len(r["launches"]) for r in rows))
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--idle-s", type=float, default=.65)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt" or args.out.exists() or args.pairs < 1 or not .25 <= args.idle_s <= 90:
        parser.error("requires Windows, assertions, a fresh output and a positive trial count")
    release = args.release.resolve()
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine import dotnet_build
    assert Path(dotnet_build.__file__).resolve().parents[2] == release
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    case = runpy.run_path(str(fixture))["dotnet_case"]
    extra = runpy.run_path(str(fixture.with_name("check_dotnet_test_freshness.py")))["EXTRA_TEST"].encode()
    runs = []
    for pair in range(args.pairs):
        for route in ("direct", "agent"):
            for arm in order(pair, route):
                runs.append(session(case, extra, pair, route, arm, args.idle_s))
    stats = {arm: summarize(runs, arm) for arm in ARMS}
    result = dict(epoch=release.name, fixture_sha256=sha(fixture.read_bytes()), test_sha256=sha(extra),
                  tool_sha256=sha(Path(__file__).read_bytes()), pairs=args.pairs, idle_s=args.idle_s,
                  runs=runs, summary=stats)
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(result, f, allow_nan=False, indent=2)
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
