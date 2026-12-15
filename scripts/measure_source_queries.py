"""Profile definition, caller and related-test lookups on an identical code tree."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

SYMBOLS = (
    "_trim_memory_if_needed", "_sample_frame", "get_cached_status", "_get_repo_snapshot",
    "code_tree_fingerprint", "surgical_bundle", "_find_related_types", "get_zero_weight_status",
    "dotnet_case", "check_sdk", "probe_nvidia_gpu", "purge_process_memory", "_trim_memory_if_needed",
)
CAP = 7600


def _memory():
    if sys.platform == "win32":
        # Probe children intentionally disable the per-user site directory.
        # The native counter needs no optional packages in that interpreter.
        if __package__:
            from .measure_daemon_working_set import process_memory
        else:
            from measure_daemon_working_set import process_memory

        sample = process_memory()
        return sample["rss_bytes"], sample["peak_bytes"]
    info = {line.split(":")[0]: int(line.split()[1]) * 1024
            for line in Path("/proc/self/status").read_text().splitlines()
            if line.startswith(("VmRSS:", "VmHWM:"))}
    return info["VmRSS"], info["VmHWM"]


def _tree(repo, xray):
    fingerprint = hashlib.sha256()
    files = sorted(xray._iter_code_files(repo))
    for file in files:
        fingerprint.update(file.relative_to(repo).as_posix().encode() + b"\0")
        with file.open("rb") as stream:
            fingerprint.update(hashlib.file_digest(stream, "sha256").digest())
    return len(files), fingerprint.hexdigest()


def probe(root, repo):
    sys.path.insert(0, str(root))
    from chimera_tp.omega_spine import csharp_xray as xray

    assert Path(xray.__file__).resolve().parents[2] == root
    count, tree = _tree(repo, xray)
    rows = []
    start_rss = _memory()[0]
    for symbol in SYMBOLS:
        start = time.perf_counter()
        reply = xray.surgical_bundle(repo, symbol, max_bytes=CAP, hops=2)
        elapsed = round((time.perf_counter() - start) * 1000, 3)
        assert reply["ok"] and reply["bytes"] <= CAP, symbol
        size = reply.pop("bytes")
        reply.pop("ms")
        canonical = json.dumps(reply, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        rss, peak = _memory()
        rows.append(dict(symbol=symbol, sha256=hashlib.sha256(canonical).hexdigest(), ms=elapsed,
                         size=size, definitions=len(reply["definitions"]), rss=rss, peak=peak))
    if (count, tree) != _tree(repo, xray):
        raise ValueError("repository changed while measuring")
    return dict(epoch=root.name, files=count, sha256=tree, start_rss=start_rss, rows=rows)


def check(data, prior, candidate):
    runs = data["runs"]
    if data["pairs"] < 4 or len(runs) != data["pairs"] * 2 or prior == candidate:
        raise ValueError("invalid query pairs")
    first = runs[0]
    for i, trial in enumerate(runs):
        pair, turn = divmod(i, 2)
        epoch = (prior, candidate)[(pair + turn) % 2]
        if (trial["epoch"] != epoch or trial["pair"] != pair or trial["files"] < 600
                or trial["files"] != first["files"] or trial["sha256"] != first["sha256"]):
            raise ValueError("source identity mismatch")
        rows = trial["rows"]
        if len(rows) != len(SYMBOLS) or not 0 < trial["start_rss"] <= rows[0]["peak"]:
            raise ValueError("invalid query session")
        if rows[0]["sha256"] != rows[-1]["sha256"]:
            raise ValueError("repeated query changed")
        for row, expected, symbol in zip(rows, first["rows"], SYMBOLS, strict=True):
            if (row["symbol"] != symbol or row["sha256"] != expected["sha256"]
                    or len(bytes.fromhex(row["sha256"])) != 32 or row["definitions"] <= 0
                    or not 0 < row["size"] <= CAP or not 0 < row["ms"] < math.inf
                    or not 0 < row["rss"] <= row["peak"]):
                raise ValueError(f"query content or measurement mismatch for {symbol}")
    summary = {}
    for name, release in (("baseline", prior), ("candidate", candidate)):
        rows = [run["rows"] for run in runs if run["epoch"] == release]
        times = sorted(r["ms"] for trial in rows for r in trial[1:-1])
        summary[name] = dict(
            cold=statistics.median(t[0]["ms"] for t in rows),
            distinct=statistics.median(times),
            p95=times[math.ceil(.95 * len(times)) - 1],
            repeat=statistics.median(t[-1]["ms"] for t in rows),
            # Python's built-in float sum differs across the two recording
            # interpreters. Keep the result exactly reproducible on both.
            total=statistics.median(math.fsum(r["ms"] for r in t) for t in rows),
            peak=max(r["peak"] for t in rows for r in t),
        )
    if "summary" in data and data["summary"] != summary:
        raise ValueError("incorrect query summary")
    return summary


def benchmark(prior, candidate, repo, pairs, recheck):
    runs = []
    for pair in range(pairs):
        for release in (prior, candidate)[::(-1 if pair % 2 else 1)]:
            recheck()
            command = [sys.executable, "-B", str(Path(__file__).resolve()), "--probe", str(release),
                       "--repo", str(repo)]
            env = dict(os.environ, PYTHONHASHSEED="37", PYTHONNOUSERSITE="1")
            result = json.loads(subprocess.check_output(command, timeout=100, env=env))
            runs.append(dict(pair=pair, **result))
    recheck()
    report = dict(pairs=pairs, runs=runs)
    report["summary"] = check(report, prior.name, candidate.name)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("requires Python assertions")
    if args.probe:
        print(json.dumps(probe(args.probe.resolve(), args.repo.resolve()), allow_nan=False))
        return
    if args.pairs < 4 or not args.out or args.out.exists() or not args.baseline or not args.candidate:
        parser.error("use four or more pairs, a baseline, candidate and fresh output")
    report = benchmark(args.baseline.resolve(), args.candidate.resolve(), args.repo.resolve(),
                       args.pairs, lambda: None)
    with args.out.open("x", encoding="utf8") as output:
        json.dump(report, output, allow_nan=False)
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
