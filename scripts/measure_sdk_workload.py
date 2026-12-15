"""One independent SDK client exercising content identity under concurrent daemon load.

Run for the length of a residency trace. Each cycle updates equal-length sources at
unchanged timestamps, then checks every hash and read returned by the live HTTP API.
The SDK registers this process under its own name, never as a linked user application.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.request

CLIENT = "chimera-scope-probe"
ANCHOR = "http://127.0.0.1:9780"
FILES = {
    "Value.cs": "internal static class Value { public const int A = %d; }",
    "one.js": "export function current() { return %d; }",
    "two.ts": "export function next(): number { return %d; }",
}


def contents(index):
    return {k: (s % (10000 + index) + "\n").encode("ascii") for k, s in FILES.items()}


def fetch(path):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ANCHOR + path, timeout=5) as response:
        return json.load(response)


def verify_registration(pid):
    apps = fetch("/v1/apps/list?view=registry")["apps"]
    me, = [app for app in apps if app["app"] == CLIENT]
    if me["pid"] != pid or not me["online"] or me["attach_mode"] != "sdk" or me["linked"]:
        raise ValueError("SDK client was not registered")
    return sum(app["online"] for app in apps if app["app"] != CLIENT)


def transaction(client, root, stamp, index):
    expected = contents(index)
    ops = []
    mode = "replace" if index % 2 else "edit"
    for name, data in expected.items():
        target = root / name
        out = target.with_suffix(".new") if index % 2 else target
        out.write_bytes(data)
        os.utime(out, ns=(stamp, stamp))
        if out != target:
            os.replace(out, target)
        ops.extend([dict(op="file_hash", path=name), dict(op="file_slice", path=name, start_line=1, end_line=1)])
    start = time.perf_counter_ns()
    response = client.xray_batch(ops, cwd=str(root), compact=False, agent_id=CLIENT)
    duration = time.perf_counter_ns() - start
    if (response.get("via") == "in_process_fallback" or response["ok"] is not True
            or response["ok_count"] != len(ops) or len(response["results"]) != len(ops)
            or response["powershell_spawns"] != 0):
        raise ValueError("incomplete SDK response or local fallback")
    proof = hashlib.sha256()
    for n, (name, data) in enumerate(expected.items()):
        stat = (root / name).stat()
        if stat.st_size != len(data) or stat.st_mtime_ns != stamp:
            raise ValueError("source metadata drift")
        hash_row, read_row = response["results"][n*2:n*2+2]
        observed = hash_row["hashes"][name]
        digest = observed["sha256"]
        if (observed["bytes"] != len(data) or digest != hashlib.sha256(data).hexdigest()
                or read_row["text"] != "1: " + data.decode().rstrip()):
            raise ValueError(f"stale SDK result at cycle {index}, file {name}")
        proof.update(bytes.fromhex(digest))
    return dict(i=index, ns=duration, digest=proof.hexdigest(), operations=len(ops), mode=mode)


def run(release, pid, count, interval):
    if not 2 <= count < 10000 or not 0.05 <= interval <= 30:
        raise ValueError("invalid measurement length")
    registry = fetch("/v1/apps/list?view=registry")["apps"]
    others = [app for app in registry if app["app"] != CLIENT]
    if any(app["app"] == CLIENT and (app["online"] or app["linked"]) for app in registry):
        raise ValueError("another SDK probe is already active")
    sys.path.insert(0, str(release))
    from chimera_tp.platform import client as sdk

    if Path(sdk.__file__).resolve().parents[2] != release:
        raise ValueError("unexpected SDK location")

    def api():
        beacon = fetch("/.well-known/chimera.json")
        if beacon["pid"] != pid or Path(beacon["runtime_source_dir"]).resolve() != release:
            raise ValueError("active release changed")
        client = sdk.connect(app=CLIENT, anchor_url=ANCHOR)
        if not client.available:
            raise ValueError("offline path")
        return client

    rows, checks = [], []
    with tempfile.TemporaryDirectory(prefix="scope-transaction-") as path:
        root = Path(path)
        clock = root / "stamp"
        clock.touch()
        stamp = clock.stat().st_mtime_ns
        client = api()
        refresh = time.perf_counter()
        started = time.time_ns()
        first = refresh
        for index in range(count):
            time.sleep(max(0, first + index * interval - time.perf_counter()))
            if time.perf_counter() - refresh >= 60:
                client = api()
                refresh = time.perf_counter()
            row = transaction(client, root, stamp, index)
            row["at"] = time.time_ns()
            rows.append(row)
            if index == 1 or index % 20 == 19 or index == count - 1:
                checks.append([index, verify_registration(os.getpid())])
                print(index, row["digest"][:12], row["ns"], flush=True)
    return dict(pid=pid, epoch=release.name, client_pid=os.getpid(), period=interval, first_ns=started,
                source_mtime_ns=stamp, before=[sum(app["online"] for app in others), len(others)],
                checks=checks, rows=rows, script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--count", type=int, default=225)
    parser.add_argument("--interval", type=float, default=3)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("choose a new output file")
    result = run(args.release.resolve(strict=True), args.pid, args.count, args.interval)
    with args.out.open("x", encoding="utf8") as handle:
        json.dump(result, handle, allow_nan=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
