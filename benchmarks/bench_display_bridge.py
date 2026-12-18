"""Compare complete Linux worker records over OS pipes and a local socket pair.

The reference below preserves the separate header/body writes and bytearray
assembly used before the direct wire buffer. This measures transport CPU, not
network latency, capture time or presentation. No live desktop is opened.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import statistics
import struct
import sys
import threading
import time
import tracemalloc

from chimera_tp.platform import remote_video as video, remote_ws as ws


def reference_write(stream, lock, data):
    with lock:
        for part in (struct.pack("!I", len(data)), data):
            rest = memoryview(part)
            while rest:
                written = stream.write(rest)
                if not written or written < 0 or written > len(rest):
                    return False
                rest = rest[written:]
        stream.flush()
    return True


def reference_read(stream, n):
    out = bytearray()
    while len(out) < n:
        data = stream.read(n - len(out))
        if not data:
            return None
        out.extend(data)
    return bytes(out)


def reference_bridge(stream, sock, lock, stop):
    prefix = reference_read(stream, 4)
    if not prefix:
        return False
    size = struct.unpack("!I", prefix)[0]
    if not 0 < size <= 6 * 1024 * 1024:
        return False
    data = reference_read(stream, size)
    return bool(data) and ws.ws_send_frame(sock, 2, data, lock, stop_event=stop)


def direct_bridge(stream, sock, lock, stop):
    wire = ws._worker_wire(stream)
    if wire is None:
        return False
    with lock:
        return not stop.is_set() and ws._sendall_resilient(sock, wire)


ARMS = {
    "reference": (reference_write, reference_bridge),
    "direct": (video.write_worker_message, direct_bridge),
}


class Chunked(io.BytesIO):
    """Bound each input read to simulate a small OS pipe in allocation tests."""

    def read(self, size):
        return super().read(min(size, 8192))

    def readinto(self, view):
        return super().readinto(view[:8192])


class Sink:
    def send(self, data):
        return len(data)


def wire_peak(bridge, data):
    stream = Chunked(len(data).to_bytes(4, "big") + data)
    args = stream, Sink(), threading.Lock(), threading.Event()
    tracemalloc.start()
    try:
        if not bridge(*args):
            raise RuntimeError("allocation test failed")
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def wire_header(size):
    if size < 126:
        return bytes((0x82, size))
    if size <= 0xFFFF:
        return b"\x82\x7e" + size.to_bytes(2, "big")
    return b"\x82\x7f" + size.to_bytes(8, "big")


def run(arm, payload, frames, buffering):
    write, bridge = ARMS[arm]
    prefix = wire_header(len(payload))
    expected = hashlib.sha256()
    for _ in range(frames):
        expected.update(prefix)
        expected.update(payload)
    counters = {}
    errors = []
    stop = threading.Event()
    output_lock = threading.Lock()
    input_lock = threading.Lock()
    left, right = socket.socketpair()
    left.settimeout(10)
    right.settimeout(10)
    read_fd, write_fd = os.pipe()
    source = os.fdopen(read_fd, "rb", buffering=0)
    # Normal child stdout is buffered. The standalone Python -u worker
    # and the parent writing to a subprocess with bufsize=0 use raw I/O.
    target = os.fdopen(write_fd, "wb", buffering=buffering)

    def produce():
        try:
            with target:
                start = time.thread_time_ns()
                for _ in range(frames):
                    if not write(target, input_lock, payload):
                        raise OSError("short write")
                counters["worker_ns"] = time.thread_time_ns() - start
        except Exception as exc:
            errors.append(exc)

    def receive():
        observed = hashlib.sha256()
        try:
            with right:
                while chunk := right.recv(65536):
                    observed.update(chunk)
                if observed.digest() != expected.digest():
                    raise ValueError("raw socket data differs from the independent RFC 6455 oracle")
                counters["wire_sha256"] = observed.hexdigest()
        except Exception as exc:
            errors.append(exc)

    sender = threading.Thread(target=produce, daemon=True)
    reader = threading.Thread(target=receive, daemon=True)
    reader.start()
    begin = time.perf_counter_ns()
    sender.start()
    try:
        start = time.thread_time_ns()
        for _ in range(frames):
            if not bridge(source, left, output_lock, stop):
                raise RuntimeError("incomplete transfer")
        counters["bridge_ns"] = time.thread_time_ns() - start
        if source.read(1):
            raise ValueError("trailing data")
    finally:
        source.close()
        left.close()
        sender.join(timeout=10)
        reader.join(timeout=10)
    if sender.is_alive() or reader.is_alive():
        raise TimeoutError("worker or observer did not exit")
    if errors:
        raise errors[0]
    counters["elapsed_ns"] = time.perf_counter_ns() - begin
    return counters


def analyze(trials, frames):
    if len(trials) < 2 or len(trials) % 2 or frames < 1:
        raise ValueError("expected paired, counterbalanced rounds")
    digests = set()
    costs = {arm: [] for arm in ARMS}
    for i, trial in enumerate(trials):
        if trial["order"] != list(ARMS)[::(-1 if i % 2 else 1)]:
            raise ValueError("unexpected arm order")
        for arm in ARMS:
            row = trial[arm]
            digests.add(row["wire_sha256"])
            cpu = row["worker_ns"] + row["bridge_ns"]
            if min(row["worker_ns"], row["bridge_ns"]) <= 0:
                raise ValueError("missing CPU samples")
            costs[arm].append(cpu / (1000 * frames))
    if len(digests) != 1:
        raise ValueError("wire hash mismatch")
    before, after = map(statistics.median, costs.values())
    return {
        "reference_us_per_frame": round(before, 3),
        "direct_us_per_frame": round(after, 3),
        "cpu_saved_pct": round(100 * (1 - after / before), 2),
        "faster_pairs": sum(b < a for a, b in zip(*costs.values())),
    }


def measure(size, frames, rounds, buffering=-1):
    payload = (bytes(range(251)) * (size // 251 + 1))[:size]
    for arm in ARMS:
        run(arm, payload, min(frames, 12), buffering)
    peaks = {arm: wire_peak(bridge, payload) for arm, (_, bridge) in ARMS.items()}
    trials = []
    for i in range(rounds):
        order = list(ARMS)[::(-1 if i % 2 else 1)]
        trials.append({"order": order, **{arm: run(arm, payload, frames, buffering) for arm in order}})
    return {
        "size": size, "frames": frames, "peak_bridge_bytes_chunked": peaks,
        "worker_output": "raw" if buffering == 0 else "buffered",
        "summary": analyze(trials, frames), "runs": trials,
    }


def benchmark(rounds=6):
    if rounds < 2 or rounds > 12 or rounds % 2:
        raise ValueError("use an even round count from 2 to 12")
    cases = [
        (3, 4000), (240, 4000), (4092, 2000), (4093, 2000), (8192, 1500),
        (8193, 1500), (16380, 900), (16381, 900), (32768, 600),
        (180000, 120), (1048576, 24),
    ]
    return {
        "schema": 1, "python": sys.version.split()[0], "platform": sys.platform,
        "rounds": rounds, "transport": "os.pipe -> socketpair",
        "sources": {Path(f).name: hashlib.sha256(Path(f).read_bytes()).hexdigest()
                    for f in (__file__, video.__file__, ws.__file__)},
        "cases": [measure(n, count, rounds, b) for b in (-1, 0) for n, count in cases],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = benchmark(args.rounds)
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, allow_nan=False)
        out.write("\n")
    for item in result["cases"]:
        print(item["worker_output"], item["size"], item["summary"]["cpu_saved_pct"],
              item["summary"]["faster_pairs"], item["peak_bridge_bytes_chunked"])


if __name__ == "__main__":
    main()
