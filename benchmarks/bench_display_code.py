"""Compare Code 1:1 capture costs through the real Linux worker in isolation.

Only the worker module varies. Use real capture copying, mode negotiation,
framed control input, credits and PNG encoding against in-memory pixels.
No keyboard, graphical session, network or physical screen is accessed.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import signal
from statistics import median
import struct
import sys
import threading
import time
from types import SimpleNamespace

from PIL import Image

from chimera_tp.platform import linux_pipewire, linux_remote_worker
from chimera_tp.platform.remote_damage import FrameBand
from .bench_display_pacing import snapshot
from .bench_display_zoom import previous_module, sha
from .display_scene import WIDTH, HEIGHT

BACKGROUND = (15, 31, 46)
INK = (181, 205, 244)
METRICS = ("cpu_ms", "peak_increment_kib", "owned_pixel_bytes")


def glyph(index):
    return 40 + index * 11, 140 + index % 2, 7, 14


class Desktop:
    mon_left = mon_top = cur_x = cur_y = 0
    mon_count = 1
    mon_w, mon_h = WIDTH, HEIGHT

    def __init__(self, count):
        self.count = count
        self.index = -1
        self.packets = []
        self.owned = 0
        self.deadline = time.monotonic() + 8
        self.start = self.end = self.initial = self.peak = None
        raw = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND).tobytes("raw", "BGRX")
        self.data = ctypes.create_string_buffer(raw, len(raw))
        self.frame = linux_pipewire._Frame(ctypes.addressof(self.data), WIDTH, HEIGHT, WIDTH * 4, len(raw))

    def move(self, *_):
        raise AssertionError("unexpected input")

    def close(self):
        pass

    def pull_frame(self, timeout_ms):
        return self.pull_update(timeout_ms, None)

    def pull_update(self, timeout_ms, previous):
        if time.monotonic() > self.deadline:
            raise TimeoutError("Code stream stalled")
        if self.index == -1:
            self.index = 0
            return linux_pipewire._copy(self.frame)
        if len(self.packets) < 2 or self.index == self.count:
            time.sleep(min(.002, timeout_ms / 1000))
            return None
        x, y, w, h = glyph(self.index)
        row = bytes((*reversed(INK), 0)) * w
        for yy in range(y, y + h):
            offset = (yy * WIDTH + x) * 4
            self.data[offset:offset + len(row)] = row
        self.index += 1
        result = linux_pipewire._copy(self.frame, previous)
        current = result[2]
        self.owned += len(current.rows) if isinstance(current, FrameBand) else len(current)
        return result

    def emit(self, out, lock, packet):
        if packet[0] == 0x56:
            return True
        seq = len(self.packets) + 1
        flags = 0xc7 if seq == 1 else 0x07 if seq == 2 else 0x06
        if packet[:4] != struct.pack(">BBH", 0x54, flags, seq) or packet[21] != 1:
            raise ValueError("unexpected sequence, tile count or lossless flag")
        self.packets.append(packet)
        os.write(self.control, struct.pack(">IBH", 3, 0x14, seq))
        if seq == 1:
            os.write(self.control, struct.pack(">IBB", 2, 0x18, 1))
        if seq == 2:
            self.initial = snapshot()
            self.start = time.process_time_ns()
        if seq == self.count + 2:
            self.end = time.process_time_ns()
            self.peak = snapshot()
            os.close(self.control)
            self.control = None
        return True

    def result(self):
        if self.index != self.count or len(self.packets) != self.count + 2 or self.end is None:
            raise ValueError("incomplete Code sequence")
        shown = Image.new("RGB", (WIDTH, HEIGHT))
        expected = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
        for i, packet in enumerate(self.packets):
            x, y, w, h, size = struct.unpack_from(">HHHHI", packet, 22)
            if size != len(packet) - 34:
                raise ValueError("size mismatch")
            if i >= 2:
                gx, gy, gw, gh = glyph(i - 2)
                expected.paste(INK, (gx, gy, gx + gw, gy + gh))
            with Image.open(io.BytesIO(packet[34:])) as tile:
                if tile.size != (w, h) or tile.format != "PNG":
                    raise ValueError("invalid tile")
                shown.paste(tile, (x, y))
            if shown.tobytes() != expected.tobytes():
                raise ValueError(f"pixel mismatch at frame {i}")
        return {
            "cpu_ms": (self.end - self.start) / 1e6,
            "peak_increment_kib": self.peak["VmHWM"] - self.initial["VmHWM"],
            "owned_pixel_bytes": self.owned,
            "sha256": hashlib.sha256(b"".join(self.packets)).hexdigest(),
            "edit_bytes": sum(map(len, self.packets[2:])),
        }


def trial(module, count):
    desktop = Desktop(count)
    source, desktop.control = os.pipe()
    module._MutterSession = lambda **kwargs: desktop
    module._write_framed = desktop.emit
    with os.fdopen(source, "rb") as stream:
        sys.stdin = SimpleNamespace(buffer=stream)
        try:
            status = module.main([
                "--codec", "h264", "--switch", "1", "--desktop", "1", "--adaptive", "1",
                "--chroma444", "1", "--copyrect", "1", "--bitrate", "8000", "--fps", "60",
            ])
        finally:
            # Unblock the worker's reader before closing its buffered stdin
            # on the main thread, including when an invariant failed.
            if desktop.control is not None:
                os.close(desktop.control)
        if status != 0:
            raise RuntimeError("worker failed")
    return desktop.result()


def isolated(module, count):
    rd, wr = os.pipe()
    pid = os.fork()
    if not pid:
        os.close(rd)
        signal.alarm(15)
        try:
            result = trial(module, count)
            with os.fdopen(wr, "w") as out:
                json.dump(result, out)
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    os.close(wr)
    with os.fdopen(rd, "r") as source:
        payload = source.read()
    if os.waitpid(pid, 0)[1] != 0:
        raise RuntimeError("isolated Code trial failed")
    return json.loads(payload)


def measure(baseline, count, rounds):
    if not sys.platform.startswith("linux") or threading.active_count() != 1:
        raise RuntimeError("run from a single-threaded Linux process")
    if not 2 <= rounds <= 40 or rounds % 2 or not 3 <= count <= 100:
        raise ValueError("use 3-100 edits and 2-40 even rounds")
    modules = {"baseline": previous_module(baseline), "candidate": linux_remote_worker}
    library = linux_pipewire._library()
    rows = {key: [] for key in modules}
    for turn in range(rounds):
        for key in (list(modules) if not turn % 2 else reversed(modules)):
            rows[key].append(isolated(modules[key], count))
    common = ("edit_bytes", "sha256")
    first = rows["baseline"][0]
    if any(item[k] != first[k] for values in rows.values() for item in values for k in common):
        raise ValueError("the encoded output differs")
    return {
        "schema": "chimera.display-code.v1",
        "conditions": {
            "rounds": rounds, "edits": count, "dimensions": [WIDTH, HEIGHT],
            "order": "alternating", "clock": "process_time_ns", "input": "owned BGRX test pixels",
            "limits": "CPU and additional peak after mode switch. Common helpers. No socket or monitor.",
        },
        "worker_sha256": {k: sha(m.__file__) for k, m in modules.items()},
        "capture_sha256": sha(library._name),
        "verified_rgb": (count + 2) * rounds * len(modules),
        "common_output": {k: first[k] for k in common},
        "median": {k: {m: median(row[m] for row in series) for m in METRICS} for k, series in rows.items()},
        "lower_candidate_pairs": {m: sum(b[m] < a[m] for a, b in zip(rows["baseline"], rows["candidate"]))
                                  for m in METRICS},
        "runs": {key: [{m: row[m] for m in METRICS} for row in values] for key, values in rows.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Trusted earlier linux_remote_worker.py")
    parser.add_argument("--edits", type=int, default=40)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = measure(args.baseline, args.edits, args.rounds)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, allow_nan=False)
        output.write("\n")
    print(json.dumps({k: v for k, v in data.items() if k != "runs"}))


if __name__ == "__main__":
    main()
