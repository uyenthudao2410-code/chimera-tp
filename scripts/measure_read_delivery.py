"""Check source delivery across a capped MCP reply, a new read and a narrower request.

Use a fresh process per arm. Time only the shaper on identical in-memory
input, separate from filesystem access, agent dispatch and process startup.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

LIMITS = (512, 1024, 3800, 7600)
FILES = 64
PAIRS = 4


def _wire(obj):
    return json.dumps(obj, ensure_ascii=False).encode()


def _payload():
    return dict(ok=True, count=40, repo="test", results=[
        dict(index=i, op="file_slice", ok=True, path="nguồn-" + "đ" * 74 + ".txt",
             start_line=1, end_line=160, total_lines=160, content=("nội dung\n" * 160).rstrip("\n"))
        for i in range(40)
    ])


def _trial(release):
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine import read_delta, streamable_mcp as mcp

    for module in (read_delta, mcp):
        if Path(module.__file__).resolve().parents[2] != release:
            raise RuntimeError("unexpected import root")
    server = mcp.StreamableMcpServer()
    root = Path.cwd()
    path = root / "sample.py"
    before = "".join(f"item_{i:04d} = {i:04d}\n" for i in range(420))
    path.write_bytes(before.encode())
    stamp = path.stat()
    edits = [(99, "9999"), (100, "8888")]

    def edit(number):
        index, replacement = edits[number]
        text = path.read_bytes().decode().replace(f"item_{index:04d} = {index:04d}",
                                                 f"item_{index:04d} = {replacement}")
        path.write_bytes(text.encode())
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if path.stat().st_mtime_ns != stamp.st_mtime_ns or path.stat().st_size != stamp.st_size:
            raise RuntimeError("failed same-size, same-timestamp control")

    def read(cap, end=420):
        args = dict(repo=str(root), conversation_id="proof", max_bytes=cap,
                    ops=[dict(op="file_slice", path=path.name, start_line=1, end_line=end)])
        result = server.call_tool("chimera_xray_batch", args)
        if not result["ok"] or result["count"] != 1:
            raise ValueError("read failed")
        return result

    initial = read(64000)["results"][0]
    if initial.get("content") != before.rstrip("\n"):
        raise ValueError("incomplete initial context")
    edit(0)
    cut = read(512)
    retry = read(64000)["results"][0]
    edit(1)
    narrow = read(64000, 360)["results"][0]
    history = read_delta.DiffDeltaReadEngine()
    random_bytes = random.Random(3527)
    for index in range(FILES):
        content = base64.b64encode(random_bytes.randbytes(49152)).decode()
        if not history.record_snapshot("budget", root / f"source{index}", text=content, start_line=1, end_line=1):
            raise ValueError("history write")
    total = sum(len(r["comp"]) for rows in history._snaps.values() for r in rows.values())
    stats = history.stats()
    if total != stats.get("compressed_bytes", total):
        raise ValueError("compressed byte accounting")

    raw = _payload()
    payload = _wire(raw)
    rows = []
    for _ in range(3):
        for cap in LIMITS:
            start = time.perf_counter_ns()
            result = mcp._shape_xray_batch_response(raw, max_inline_bytes=cap)
            ns = time.perf_counter_ns() - start
            recalled = mcp.get_xray_overflow_raw(result["overflow_raw_ref"])
            rows.append(dict(
                cap=cap, bytes=len(_wire(result)), reported=result["wire_bytes_after"], ns=ns,
                retained=len(result["results"]), omitted=result.get("results_omitted", 0),
                recovered=hashlib.sha256(recalled.encode()).hexdigest(),
            ))
    return dict(
        epoch=release.name, pid=os.getpid(), mtime_ns=stamp.st_mtime_ns, size=stamp.st_size,
        cut=cut.get("wire_shaped", False) and b"9999" not in _wire(cut.get("results")),
        retry=retry.get("delta_mode"), visible="+item_0099 = 9999" in retry.get("content", ""),
        removed=narrow["content"].count("-item_"), changed="+item_0100 = 8888" in narrow["content"],
        files=stats["tracked_files"], compressed=total, sha256=hashlib.sha256(payload).hexdigest(), rows=rows,
    )


def check(data, prior, candidate):
    digest = hashlib.sha256(_wire(_payload())).hexdigest()
    if len(data["runs"]) != PAIRS * 2 or prior == candidate:
        raise ValueError("read trial count")
    for pos, item in enumerate(data["runs"]):
        pair, turn = divmod(pos, 2)
        new = bool((pair + turn) % 2)
        if (item["epoch"] != (candidate if new else prior) or item["sha256"] != digest
                or item["pid"] <= 0 or item["size"] != 7140 or item["cut"] is not True
                or type(item["mtime_ns"]) is not int or item["mtime_ns"] <= 0
                or item["retry"] != ("unified_diff" if new else "unchanged")
                or item["visible"] is not new or item["removed"] != (1 if new else 21)
                or item["changed"] is not True or not 0 < item["files"] <= FILES
                or not 0 < item["compressed"] <= FILES * 70000
                or (item["compressed"] <= 2 << 20) != new or (item["files"] < FILES) != new):
            raise ValueError("read delivery proof")
        if len(item["rows"]) != len(LIMITS) * 3:
            raise ValueError("cap samples")
        for index, row in enumerate(item["rows"]):
            if (row["cap"] != LIMITS[index % len(LIMITS)] or row["recovered"] != digest
                    or row["retained"] + row["omitted"] != 40 or min(row["retained"], row["omitted"]) < 0
                    or row["reported"] != row["bytes"] or row["bytes"] <= 0
                    or (row["bytes"] <= row["cap"]) != new or type(row["ns"]) is not int
                    or not 0 < row["ns"] < 10_000_000_000):
                raise ValueError("spill proof")
    summary = {}
    for label, epoch in (("baseline", prior), ("candidate", candidate)):
        runs = [s for s in data["runs"] if s["epoch"] == epoch]
        rows = [r for s in runs for r in s["rows"]]
        times = sorted(r["ns"] * 1e-6 for r in rows)
        summary[label] = dict(
            n=len(rows), median_ms=statistics.median(times), p95_ms=times[45],
            too_large=sum(r["bytes"] > r["cap"] for r in rows),
            max_bytes=max(r["bytes"] for r in rows), compressed=max(s["compressed"] for s in runs),
            visible=sum(s["visible"] for s in runs), deletions=runs[0]["removed"],
        )
    if "summary" in data and data["summary"] != summary:
        raise ValueError("spill summary")
    return summary


def benchmark(prior, candidate, recheck=lambda: None):
    runs = []
    for pair in range(PAIRS):
        for path in (prior, candidate)[::(-1 if pair % 2 else 1)]:
            recheck()
            with tempfile.TemporaryDirectory(prefix="chimera-delivery-") as tmp:
                env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, CHIMERA_READ_DEDUP_GUARD="1",
                           CHIMERA_DIFF_DELTA_READ="1", CHIMERA_XRAY_ANTISPILL="1",
                           CHIMERA_PSYCHIC_TRAILER="0", PYTHONHASHSEED="37")
                env.pop("PYTHONPATH", None)
                cmd = [sys.executable, "-B", "-s", str(Path(__file__).resolve()), "--probe", str(path.resolve())]
                runs.append(json.loads(subprocess.check_output(cmd, cwd=tmp, env=env, timeout=45)))
    recheck()
    data = dict(runs=runs)
    data["summary"] = check(data, prior.name, candidate.name)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("probe", "baseline", "candidate", "out"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    if args.probe:
        print(json.dumps(_trial(args.probe.resolve()), allow_nan=False))
        return
    if not args.baseline or not args.candidate or not args.out or args.out.exists():
        parser.error("supply two release roots and an unused output path")
    data = benchmark(args.baseline, args.candidate)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(data, stream, allow_nan=False)
    print(json.dumps(data["summary"]))


if __name__ == "__main__":
    main()
