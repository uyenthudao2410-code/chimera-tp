"""Alternate two trusted snapshot writers on the same tree. No network or source writes."""

from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.util
import json
import math
from pathlib import Path
from statistics import median
import sys
from time import perf_counter, process_time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = Path("chimera_tp/omega_spine/source_blocks.py")


def load_prior(directory: Path):
    path = directory / MODULE
    spec = importlib.util.spec_from_file_location("xray_spill_baseline", path)
    if not spec or not spec.loader:
        raise ValueError("baseline writer is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def measure(root, symbol, source_blocks, writer, xray):
    # Finish all cleanup outside the timer. A tree read must start with no
    # snapshot, no bundle and no previous lexical outlines in either arm.
    xray.trim_xray_caches(force=True)
    gc.collect()
    with patch.object(source_blocks, "SourceBlocks", writer):
        start = perf_counter()
        start_cpu = process_time()
        snap = xray._read_repo_snapshot(root, start)
        captured = perf_counter()
        cpu = process_time() - start_cpu
        bundle = xray.surgical_bundle(root, symbol, _snapshot=snap)
        queried = perf_counter()
        if not bundle["ok"] or not bundle["definitions"]:
            raise ValueError("the requested symbol must have a definition in both arms")
        packet = {k: v for k, v in bundle.items() if k not in ("ms", "bytes")}
        fingerprint = xray.code_tree_fingerprint(root, snapshot=snap)
        total = 0
        # Check the actual retained data, including files outside the symbol's
        # dependency graph. The input fingerprint by itself is insufficient.
        raw = snap["raw"]
        for path in raw:
            data = raw[path]
            total += len(data)
            if raw.version(path)[-1] != hashlib.sha256(data).digest():
                raise ValueError("captured bytes differ from source proof")
        return {
            "capture_ms": round((captured - start) * 1000, 3),
            "capture_cpu_ms": round(cpu * 1000, 3),
            "query_ms": round((queried - captured) * 1000, 3),
            "total_ms": round((queried - start) * 1000, 3),
            "files": len(raw),
            "source_bytes": total,
            "tree": fingerprint,
            "result": hashlib.sha256(json.dumps(packet, sort_keys=True).encode()).hexdigest(),
        }


def stats(values):
    ordered = sorted(values)
    return {
        "median": round(median(ordered), 3),
        "p95": ordered[math.ceil(len(ordered) * .95) - 1],
        "max": ordered[-1],
    }


def compare(baseline, repo, symbol, pairs):
    sys.path.insert(0, str(ROOT))
    from chimera_tp.omega_spine import csharp_xray as xray, source_blocks

    if Path(source_blocks.__file__).resolve() != ROOT / MODULE:
        raise ValueError("unexpected candidate module")
    modules = {"prior": load_prior(baseline), "candidate": source_blocks}
    hashes = {k: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
              for k, m in modules.items()}
    if hashes["prior"] == hashes["candidate"]:
        raise ValueError("identical writers")
    writers = {k: m.SourceBlocks for k, m in modules.items()}
    trials = []
    identity = None
    fields = ("capture_ms", "capture_cpu_ms", "query_ms", "total_ms")
    for i in range(pairs):
        order = ["prior", "candidate"] if i % 2 == 0 else ["candidate", "prior"]
        row = {}
        for name in order:
            result = measure(repo, symbol, source_blocks, writers[name], xray)
            key = {k: v for k, v in result.items() if k not in fields}
            if identity is not None and identity != key:
                raise ValueError("tree or search result changed during measurement")
            identity = key
            row[name] = {k: result[k] for k in fields}
        trials.append(row)
    return {
        "symbol": symbol, "pairs": len(trials), "writers": hashes,
        **identity,
        "summary": {arm: {k: stats(row[arm][k] for row in trials) for k in fields}
                    for arm in writers},
        "candidate_wins": {k: sum(row["candidate"][k] < row["prior"][k] for row in trials)
                           for k in fields},
        "samples": trials,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="trusted earlier release root")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--pairs", type=int, default=6)
    opts = parser.parse_args()
    if not 1 <= opts.pairs <= 100:
        parser.error("use between 1 and 100 pairs")
    report = compare(opts.baseline.resolve(), opts.repo.resolve(), opts.symbol, opts.pairs)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
