"""Paired read-only trials on local Git projects. No project code is imported.

Run from the repository root with python -B -m benchmarks.batch_dispatch ROOT ...
Only code files tracked by Git are read. Raw file names and output are not exported.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from chimera_tp.platform.agent_symbiont import DirectExecEngine
from chimera_tp.platform.batch_policy import HostPressure
from chimera_tp.platform.batch_scheduler import BatchScheduler
from chimera_tp.platform.exec_batch import ExecBatchEngine

SCAN = r"""
import ast, hashlib, json, os, pathlib, re, sys
root = pathlib.Path.cwd().resolve()
files = json.load(sys.stdin)
digest = hashlib.sha256()
count = 0
if sys.argv[1] == 'lines':
    assert os.environ['OUT_repo'].strip() == 'true'
for name in files:
    path = (root / name).resolve(strict=True)
    assert path.is_relative_to(root) and path.is_file()
    with path.open('rb') as f:
        data = f.read(262145)
    assert len(data) <= 262144
    digest.update(hashlib.sha256(data).digest())
    if sys.argv[1] == 'lines':
        count += data.count(b'\n')
    elif path.suffix.lower() == '.py':
        try:
            tree = ast.parse(data)
            count += sum(isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef))
                         for node in ast.walk(tree))
        except (SyntaxError, ValueError, UnicodeError):
            count -= 1
    else:
        count += len(re.findall(rb'\b(?:class|function|const|export|import|interface)\s+', data))
print(digest.hexdigest(), count)
"""


def git(*args):
    return [shutil.which("git") or "git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args]


def select_files(root: Path, byte_limit: int) -> tuple[list[str], int]:
    data = subprocess.check_output(git("ls-files", "-z", "--", "*.py", "*.js", "*.ts", "*.mjs", "*.tsx"),
                                   cwd=root, timeout=15)
    paths = []
    size = 0
    for raw in data.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", "strict")
        if any(part.lower() in {".git", "node_modules", "vendor", "dist", "archive_legacy"}
               for part in Path(rel).parts):
            continue
        path = (root / rel).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            continue
        length = path.stat().st_size
        if 0 < length <= 262144 and size + length <= byte_limit:
            paths.append(rel)
            size += length
        if len(paths) >= 64 or size >= byte_limit * 0.98:
            break
    if not paths:
        raise ValueError(f"no tracked code available for {root.name}")
    return paths, size


def make_jobs(paths, shape, reuse=False, native_git=False):
    def scan(name, after):
        return {"id": name, "argv": [sys.executable, "-I", "-B", "-S", "-W", "ignore", "-c", SCAN, name],
                "after": after, "stdin_text": json.dumps(paths), "use_warm_pool": False,
                **({"cacheable": True, "complete_inputs": paths,
                    "toolchain_id": sys.version} if reuse else {})}

    def probe(name, *args):
        return {"id": name, "argv": git(*args), "use_warm_pool": False, "native_git": native_git}

    base = [scan("symbols", []), probe("repo", "rev-parse", "--is-inside-work-tree"),
            probe("format", "rev-parse", "--show-object-format"),
            probe("docs", "ls-files", "--", "README.md")]
    deps = ["repo"] if shape == "mixed" else ["repo", "symbols", "format", "docs"]
    return [*base, scan("lines", deps)]


def percentile(samples, fraction=0.95):
    return round(sorted(samples)[max(0, math.ceil(len(samples) * fraction) - 1)], 2)


class Meter:
    def __init__(self):
        self.direct = DirectExecEngine()
        self.lock = threading.Lock()
        self.start = {}
        self.fast = []
        self.spawn_ms = []
        self.local = threading.local()
        self.peak = self.active = 0

    def track_spawns(self):
        # Instrument the benchmark process only. The native sidecar, if any,
        # is outside this timer and contributes no local Popen sample.
        original = subprocess.Popen.__init__
        def init(process, *args, **kwargs):
            t0 = time.perf_counter()
            original(process, *args, **kwargs)
            if getattr(self.local, "inside", False):
                elapsed = (time.perf_counter() - t0) * 1000
                with self.lock:
                    self.spawn_ms.append(elapsed)
        subprocess.Popen.__init__ = init
        return original

    def run(self, argv, **kw):
        self.local.inside = True
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            return self.direct.run(argv, **kw)
        finally:
            end = time.perf_counter()
            self.local.inside = False
            with self.lock:
                self.active -= 1
                if Path(argv[0]).stem.lower() == "git":
                    self.fast.append(round(1000 * (end - self.start[kw["cwd"]]), 2))


def trial(engine, meter, projects):
    barrier = threading.Barrier(len(projects) + 1)
    meter.fast.clear()
    meter.spawn_ms.clear()
    meter.peak = 0
    meter.start.clear()
    responses = []

    def project(root, jobs):
        barrier.wait(timeout=20)
        meter.start[root] = time.perf_counter()
        return engine.run_batch(jobs, cwd=root, confine_root=root,
                                use_cache=any("complete_inputs" in j for j in jobs))

    with ThreadPoolExecutor(len(projects)) as clients:
        futures = [clients.submit(project, root, jobs) for root, jobs in projects]
        t0 = time.perf_counter()
        barrier.wait(timeout=20)
        for future in futures:
            responses.append(future.result(timeout=100))
        wall_ms = (time.perf_counter() - t0) * 1000
    outputs = []
    for response in responses:
        if not response["ok"] or response["jobs_ok"] != 5 or response["cache_hit"]:
            failed = [(r["id"], r.get("rc"), r.get("error"), r.get("preview", "")[-150:])
                      for r in response.get("results", ()) if not r.get("ok")]
            raise RuntimeError(f"invalid batch {failed}")
        outputs.append([(r["id"], r["rc"], r["preview"]) for r in response["results"]])
    assert len(meter.fast) == len(projects) * 3
    all_results = [job for r in responses for job in r["results"]]
    return {
        "spawns": len(meter.spawn_ms),
        "native_git_count": sum(r.get("native_git") is True for r in all_results),
        "job_hits": sum(r.get("reuse") == "hit" for r in all_results),
        "spawn_median_ms": round(statistics.median(meter.spawn_ms), 2) if meter.spawn_ms else None,
        "queue_p95_ms": percentile([r["queue_ms"] for r in all_results]) if engine.mode == "lab" else None,
        "exec_p95_ms": percentile([r["elapsed_ms"] for r in all_results]),
        "wall_ms": round(wall_ms, 2), "peak": meter.peak, "git_ms": meter.fast.copy(),
        "project_ms": [r["elapsed_ms"] for r in responses],
        "output_sha256": hashlib.sha256(json.dumps(outputs).encode()).hexdigest(),
    }


def summarize(pairs):
    valid = [pair for pair in pairs if pair["match"]]
    if not valid:
        return {"valid_pairs": 0}
    summary = {"valid_pairs": len(valid), "excluded": len(pairs) - len(valid)}
    for mode in ("legacy", "lab"):
        rows = [p[mode] for p in valid]
        values = [row["wall_ms"] for row in rows]
        summary[mode] = {
            "median_ms": round(statistics.median(values), 2), "p95_ms": percentile(values),
            "git_p95_ms": percentile([v for r in rows for v in r["git_ms"]]),
            "peak_max": max(r["peak"] for r in rows),
            "project_p95_ms": percentile([v for r in rows for v in r["project_ms"]]),
            **{key: round(statistics.median([r[key] for r in rows if r[key] is not None]), 2)
               for key in ("spawns", "job_hits", "spawn_median_ms", "queue_p95_ms", "exec_p95_ms")
               if any(r[key] is not None for r in rows)},
        }
    ratios = [pair["lab"]["wall_ms"] / pair["legacy"]["wall_ms"] for pair in valid]
    summary["paired_reduction_pct"] = round(100 * (1 - statistics.median(ratios)), 2)
    summary["lab_faster"] = sum(ratio < 1 for ratio in ratios)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--pairs", type=int, default=10)
    parser.add_argument("--kib", type=int, default=1024)
    parser.add_argument("--capacity", type=int)
    parser.add_argument("--reuse", action="store_true", help="Declare complete inputs for both pure scans")
    parser.add_argument("--rotate", action="store_true",
                        help="Change one project's scan set per pair without writing in its tree")
    parser.add_argument("--shape", choices=["mixed", "barrier"], default="mixed")
    parser.add_argument("--native-git", action="store_true",
                        help="Opt into direct Git for Windows metadata calls in lab mode only")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    roots = [root.resolve(strict=True) for root in args.roots]
    if not (1 <= args.pairs <= 100 and 1 <= len(roots) <= 8 and 16 <= args.kib <= 8192):
        parser.error("pairs 1..100, roots 1..8, KiB 16..8192")
    if len(roots) != len(set(roots)):
        parser.error("roots must be distinct")
    if args.out and args.out.exists():
        parser.error("use a new output path")
    if os.environ.get("CHIMERA_BATCH_MODE", "legacy").strip().lower() in {"lab", "shadow"}:
        parser.error("The A/B driver needs a neutral host. Remove CHIMERA_BATCH_MODE in this shell.")
    projects, manifests, sets = [], [], []
    for root in roots:
        paths, size = select_files(root, args.kib * 1024)
        projects.append((root, make_jobs(paths, args.shape, args.reuse, args.native_git)))
        sets.append(paths)
        manifests.append({"name": root.name, "files": len(paths), "bytes": size})

    meter = Meter()
    pressure = HostPressure()
    pool = BatchScheduler(capacity=args.capacity, pressure=pressure)
    engines = {mode: ExecBatchEngine(meter, mode=mode, scheduler=pool) for mode in ("legacy", "lab")}
    pairs = []
    report = {"projects": manifests, "shape": args.shape, "capacity": pool.capacity, "reuse": args.reuse,
              "python": sys.version.split()[0], "logical_cpu": os.cpu_count(), "trials": pairs}
    report["native_git"] = args.native_git
    report["rotate"] = args.rotate
    report["kib_limit"] = args.kib
    report["start_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    original = meter.track_spawns()
    try:
        pressure()
        for i in range(-1, args.pairs):
            order = ["legacy", "lab"] if i % 2 == 0 else ["lab", "legacy"]
            pair = {"order": order}
            if args.rotate and i >= 0:
                ix = i % len(roots)
                removed = (i // len(roots)) % len(sets[ix])
                subset = [path for j, path in enumerate(sets[ix]) if j != removed]
                if not subset:
                    raise ValueError("rotation requires at least two files in each project")
                projects[ix] = (roots[ix], make_jobs(subset, args.shape, args.reuse, args.native_git))
                pair["changed_set"] = roots[ix].name
                pair["omitted_index"] = removed
            for mode in order:
                before = pool.stats()
                pair[mode] = {**trial(engines[mode], meter, projects), "pressure": before["sample"]}
                expected = 3 * len(roots) if args.native_git and mode == "lab" else 0
                if pair[mode]["native_git_count"] != expected:
                    raise RuntimeError("unexpected Git route, check standard Git for Windows layout")
            pair["match"] = pair["lab"]["output_sha256"] == pair["legacy"]["output_sha256"]
            if i >= 0:
                pairs.append(pair)
            else:
                report["warmup"] = pair
        report["summary"] = summarize(pairs)
        report["scheduler"] = pool.stats()
        report["end_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        print(json.dumps({k: report[k] for k in ("projects", "shape", "summary", "scheduler")}))
        if args.out:
            with args.out.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        if report["summary"]["valid_pairs"] != args.pairs:
            raise SystemExit(2)
    finally:
        subprocess.Popen.__init__ = original
        pool.close()


if __name__ == "__main__":
    main()
