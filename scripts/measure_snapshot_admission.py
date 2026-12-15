"""Compare bounded workspace capture on admitted and rejected trees, in paired order.

The fixture uses identical paths for both versions. The optional checkout is
read-only. No environment values, paths or file names leave the observer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import statistics
import tempfile
import time
import tracemalloc

MODULE = Path("chimera_tp/platform/verification_inputs.py")
WIDTH = 32
LENGTH = 32768
COUNT = WIDTH * WIDTH
TOTAL = LENGTH * COUNT
ENTRIES = COUNT + WIDTH


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(root):
    path = root / MODULE
    return runpy.run_path(str(path)), sha(path.read_bytes())


def fixture(root):
    # Non-sparse, deterministic. One root directory with 32 buckets and
    # 1024 files. Both early and late bytes affect the expected manifest.
    for i in range(WIDTH):
        directory = root / f"part{i:02}"
        directory.mkdir()
        for j in range(WIDTH):
            data = hashlib.shake_256(bytes((i, j))).digest(LENGTH)
            (directory / f"input{j:02}").write_bytes(data)


def run(api, folder, options, *, trace=False):
    content = {}
    capture = api["capture"]
    if trace:
        tracemalloc.start()
    cpu = time.process_time_ns()
    start = time.perf_counter_ns()
    result = capture(folder, ["chrono", ["test.py"], "auto"], content_hashes=content, **options)
    elapsed = time.perf_counter_ns() - start
    consumed = time.process_time_ns() - cpu
    peak = tracemalloc.get_traced_memory()[1] if trace else None
    if trace:
        tracemalloc.stop()
    assert result.reusable == bool(content)
    assert result.reusable == (result.reason == "")
    record = dict(ns=elapsed, cpu_ns=consumed, files=result.files, size=result.size,
                  complete=result.reusable, reason=result.reason, peak_bytes=peak)
    if result.reusable:
        assert len(content) == result.files
        record["manifest"] = sha(json.dumps(sorted(content.items()), separators=(",", ":")).encode())
    return record


def summarize(records):
    times = sorted(row["ns"] / 1e6 for row in records)
    return dict(n=len(times), median_ms=statistics.median(times),
                p95_ms=times[math.ceil(len(times) * .95) - 1], max_ms=times[-1],
                cpu_ms=sum(row["cpu_ns"] for row in records) / 1e6,
                bytes_read=sum(row["size"] for row in records),
                files_read=sum(row["files"] for row in records))


def paired(arms, pairs, folder, options, reason):
    rows = []
    for pair in range(pairs):
        order = ["prior", "candidate"][::-1 if pair % 2 else 1]
        for name in order:
            row = run(arms[name], folder, options)
            if reason is None:
                reason = row["reason"]
            assert row["reason"] == reason, row
            if reason and name == "candidate":
                assert row["size"] == row["files"] == 0
            rows.append(dict(pair=pair, arm=name, **row))
    if not reason:
        assert len({row["manifest"] for row in rows}) == 1
        assert len({(row["files"], row["size"]) for row in rows}) == 1
    traced = {name: run(api, folder, options, trace=True) for name, api in arms.items()}
    assert all(row["reason"] == reason for row in traced.values())
    metrics = {name: summarize([row for row in rows if row["arm"] == name]) for name in arms}
    return dict(why=reason, limits=options, runs=rows, metrics=metrics, separate_trace=traced)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.out.exists() or not __debug__ or args.pairs < 2 or args.pairs % 2:
        parser.error("use a new output, assertions, and a positive even number of pairs")
    roots = dict(prior=args.prior, candidate=args.candidate)
    modules = {key: load(path) for key, path in roots.items()}
    arms = {key: module[0] for key, module in modules.items()}
    versions = {key: module[1] for key, module in modules.items()}
    assert versions["prior"] != versions["candidate"]
    cases = {}
    with tempfile.TemporaryDirectory(prefix="chimera-snapshot-pairs-") as tmp:
        root = Path(tmp)
        fixture(root)
        for name, entries, size, reason in (
            ("exact", ENTRIES, TOTAL, ""),
            ("entry_limit", ENTRIES - 1, TOTAL, "entry_limit"),
            ("byte_limit", ENTRIES, TOTAL - 1, "byte_limit"),
        ):
            cases[name] = paired(arms, args.pairs, root, dict(max_entries=entries, max_bytes=size), reason)
        assert cases["exact"]["runs"][0]["files"] == COUNT
        assert cases["exact"]["runs"][0]["size"] == TOTAL
        # Keep input identity and length constant, change only the final byte.
        target = root / "part00/input31"
        before = target.stat()
        raw = target.read_bytes()
        target.write_bytes(raw[:-1] + bytes((raw[-1] ^ 1,)))
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert target.stat().st_size == before.st_size and target.stat().st_mtime_ns == before.st_mtime_ns
        changed = {key: run(api, root, {})["manifest"] for key, api in arms.items()}
        assert len(set(changed.values())) == 1
        assert changed["prior"] != cases["exact"]["runs"][0]["manifest"]
    if args.checkout:
        cases["checkout"] = paired(arms, args.pairs, args.checkout.resolve(), {}, None)
    assert versions == {key: sha((path / MODULE).read_bytes()) for key, path in roots.items()}
    data = dict(versions=versions, changed=changed, cases=cases, pairs=args.pairs,
                observer=sha(Path(__file__).read_bytes()))
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")
    for name, case in cases.items():
        print(name, case["why"], json.dumps(case["metrics"]))


if __name__ == "__main__":
    main()
