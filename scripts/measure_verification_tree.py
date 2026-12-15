"""Pair full-byte verification snapshots, including dirty and untracked inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import runpy
import statistics
import tempfile
import time
from pathlib import Path

GENERATED = frozenset({"bin", "obj", "TestResults", "node_modules"})
MODULE = Path("chimera_tp/platform/verification_inputs.py")


def read(root):
    path = root / MODULE
    return runpy.run_path(str(path)), hashlib.sha256(path.read_bytes()).hexdigest()


def measure(api, checkout, mode, index=None):
    manifest = {}
    options = dict(generated_dirs=GENERATED, content_hashes=manifest)
    if mode == "raised":
        options["max_bytes"] = 128 << 20
    if index is not None:
        options["tree"] = index
    start = time.perf_counter_ns()
    snapshot = api["capture"](checkout, ["measure"], **options)
    duration = round((time.perf_counter_ns() - start) / 1e6, 3)
    if snapshot.reusable:
        assert len(manifest) == snapshot.files
        marker = hashlib.sha256(json.dumps(sorted(manifest.items())).encode()).hexdigest()
    else:
        assert not manifest
        marker = None
    return dict(mode=mode, ms=duration, reason=snapshot.reason, complete=snapshot.reusable,
                bytes=snapshot.size, files=snapshot.files, manifest=marker, digest=snapshot.sha256,
                directories=index.scanned if index else None, reused=index.reused if index else None)


def controls(api):
    tree = api["VerificationTree"]()
    with tempfile.TemporaryDirectory(prefix="chimera-tree-proof-") as scratch:
        root = Path(scratch)
        for name in ("dist", "build", "src"):
            folder = root / name
            folder.mkdir()
            with (folder / "input").open("wb") as handle:
                handle.truncate(28 << 20)
        path = root / "dist/input"
        stamp = path.stat()
        old = bytes([0])
        records = []
        for action in ("initial", "repeat", "tail", "original", "new", "moved", "removed"):
            if action in ("tail", "original"):
                with path.open("r+b") as stream:
                    stream.seek(-1, os.SEEK_END)
                    stream.write(b"!" if action == "tail" else old)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                assert path.stat().st_mtime_ns == stamp.st_mtime_ns and path.stat().st_size == stamp.st_size
            elif action == "new":
                (root / "src/new").write_bytes(b"new")
            elif action == "moved":
                (root / "src/new").rename(root / "build/new")
            elif action == "removed":
                (root / "build/new").unlink()
            row = measure(api, root, action, tree)
            fresh = measure(api, root, "oracle")
            assert row["complete"] and fresh["complete"]
            assert row["digest"] == fresh["digest"] and row["manifest"] == fresh["manifest"]
            row.update(oracle=fresh["digest"], mtime_ns=path.stat().st_mtime_ns, size=path.stat().st_size)
            records.append(row)
        same = {records[i]["digest"] for i in (0, 1, 3, 6)}
        assert len(same) == 1 and len({row["digest"] for row in records}) == 4
        assert records[1]["reused"] == 4 and records[2]["reused"] == 2
        return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.out.exists() or not __debug__ or args.pairs < 2:
        parser.error("need an unused report path, assertions and at least two pairs")
    old, old_sha = read(args.before.resolve())
    new, new_sha = read(args.after.resolve())
    root = args.checkout.resolve()
    tree = new["VerificationTree"]()
    original = measure(old, root, "original")
    modes = ["raised", "fresh", "incremental"]
    rows = []
    for pair in range(args.pairs):
        order = modes[pair % 3:] + modes[:pair % 3]
        for mode in order[::(-1 if pair % 2 else 1)]:
            row = measure(old if mode == "raised" else new, root, mode,
                          tree if mode == "incremental" else None)
            row["pair"] = pair
            rows.append(row)
            assert row["complete"], row
    assert len({(r["manifest"], r["bytes"], r["files"]) for r in rows}) == 1, "checkout changed"
    assert len({r["digest"] for r in rows if r["mode"] != "raised"}) == 1
    summary = {}
    for mode in modes:
        times = sorted(r["ms"] for r in rows if r["mode"] == mode)
        summary[mode] = dict(n=len(times), median=statistics.median(times),
                             p95=times[math.ceil(len(times)*.95)-1], max=times[-1])
    result = dict(before=old_sha, after=new_sha, original=original, rows=rows, summary=summary,
                  controls=controls(new), tool=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    print(json.dumps(dict(summary=summary, original=original["reason"], files=rows[0]["files"],
                          size=rows[0]["bytes"], reuse=tree.reused, scanned=tree.scanned)))
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(result, stream, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
