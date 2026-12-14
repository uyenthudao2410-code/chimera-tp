"""Time repeated proof hits in one agent session with equal-metadata mutations.

Launch on the target host. A Linux run needs the receiver's normal verified
systemd slot. Only a private, generated Python project is changed or executed.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def replay(runtime: Path, repeats: int) -> dict:
    sys.path.insert(0, str(runtime))
    sys.path.insert(1, str(Path(__file__).resolve().parent))
    import chimera_tp
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    from measure_agent_cycle import fixture

    if Path(chimera_tp.__file__).resolve().parents[1] != runtime:
        raise RuntimeError("wrong runtime")
    if sys.platform.startswith("linux"):
        from chimera_tp.platform import peer_guard
        lease = peer_guard.reserve(peer_guard.DEFAULT_ROOT)
    else:
        lease = contextlib.nullcontext()
    with lease as ticket, tempfile.TemporaryDirectory(prefix="agent-replay-") as tmp:
        if ticket and not ticket["limits_verified"]:
            raise RuntimeError("unverified slot")
        work = Path(tmp) / "work"
        work.mkdir()
        fixture(work)
        source = work / "pkg/core.py"
        metadata = source.stat()
        runtime_api = OmegaSpineRuntime(ops_dir=Path(tmp) / "ops", ephemeral=True)
        previous, durations = "", []
        try:
            for index, delta in enumerate(["-1", "+1"] + ["+1"] * repeats + ["+2"]):
                reuse = 2 <= index < repeats + 2
                if not reuse:
                    source.write_text("def calc(x):\n    return x" + delta + "\n")
                    os.utime(source, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
                    if (source.stat().st_size != metadata.st_size
                            or source.stat().st_mtime_ns != metadata.st_mtime_ns):
                        raise RuntimeError("mutation changed metadata")
                start = time.perf_counter_ns()
                result = runtime_api.mcp.call_tool("chimera_hive_cortex", dict(
                    repo=str(work), action="agent_cycle", goal="verify",
                    previous=previous, conversation_id="replay", changed_files=["pkg/core.py"]))
                durations.append(round((time.perf_counter_ns() - start) / 1e6, 4))
                proof = result["verify"]
                if (result["ok"] != (delta == "+1") or proof["runner"] != "unittest"
                        or proof["cache_hit"] != reuse or result["plan"]["tests"] != ["tests/test_z.py"]
                        or (reuse and (result["files_read"] or result["context"]))):
                    raise RuntimeError(f"invalid proof at turn {index}: {proof.get('error')}")
                previous = result["context_id"]
                if ticket and index % 8 == 0:
                    peer_guard.recheck_running(peer_guard.DEFAULT_ROOT, ticket["effective_policy"])
        finally:
            runtime_api.close()
        if ticket:
            peer_guard.recheck_running(peer_guard.DEFAULT_ROOT, ticket["effective_policy"])
    return dict(runtime=runtime.name, repeats=repeats, failure_ms=durations[0],
                repair_ms=durations[1], cached_ms=durations[2:-1], regression_ms=durations[-1])


def measure(reference, candidate, pairs, repeats):
    linux = sys.platform.startswith("linux")
    if linux:
        sys.path.insert(0, str(candidate))
        from chimera_tp.platform import peer_guard
    rows = []
    for index in range(pairs):
        for runtime in (reference, candidate)[::(-1)**index]:
            command = [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()),
                       str(reference), str(runtime), "--probe", "--repeats", str(repeats)]
            if linux:
                admission = peer_guard.assess()
                if not admission["accepted"]:
                    raise RuntimeError(f"admission deferred: {admission.get('reason')}")
                command = peer_guard.limited_command(command, peer_guard.launch_policy(peer_guard.DEFAULT_ROOT))
            result = subprocess.run(command, timeout=120, text=True, stdout=subprocess.PIPE, check=True)
            row = json.loads(result.stdout.strip().splitlines()[-1])
            if row["runtime"] != runtime.name or len(row["cached_ms"]) != repeats:
                raise RuntimeError("incomplete replay")
            rows.append(dict(pair=index + 1, **row))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=32)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--probe", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not (1 <= args.pairs <= 50 and 1 <= args.repeats <= 256):
        parser.error("use 1-50 pairs and 1-256 repeats")
    baseline, candidate = (p.resolve(strict=True) for p in (args.reference, args.candidate))
    if args.probe:
        print(json.dumps(replay(candidate, args.repeats)))
        return
    if baseline.name == candidate.name:
        parser.error("use two distinct release names")
    if args.output and args.output.exists():
        parser.error("output already exists")
    rows = measure(baseline, candidate, args.pairs, args.repeats)
    if args.output:
        with args.output.open("x", encoding="utf-8") as dest:
            json.dump(rows, dest, allow_nan=False)
            dest.write("\n")
        for runtime in (baseline, candidate):
            times = [v for row in rows if row["runtime"] == runtime.name for v in row["cached_ms"]]
            print(runtime.name, len(times), "hit median (ms)", statistics.median(times))
    else:
        print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    main()
