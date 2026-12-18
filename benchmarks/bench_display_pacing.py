"""Measure copies, encoder CPU and memory with a deterministic Linux producer.

Only the stream controller varies. Both sides load the current trusted native
libraries. Clock and input availability are simulated. CPU, byte counts, frame
hashes and memory are real. Run as a single-threaded, standalone Linux process.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from statistics import median
import sys
import threading
import time
from types import SimpleNamespace

from .display_scene import WIDTH, HEIGHT, make_surfaces, reference
from chimera_tp.platform import linux_pipewire, linux_video_stream, linux_x264
from chimera_tp.platform.remote_video import FrameWindow


def snapshot():
    values = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:")):
            field, size, _ = line.split()
            values[field[:-1]] = int(size)
    return values


class Clock:
    """Hold the scheduled capture times constant across encoder implementations."""

    def __init__(self):
        self.seconds = 0.0
        self.ended = False

    def __call__(self):
        return self.seconds

    def wait(self, delta):
        self.seconds += max(0.0, delta)
        return self.ended

    def is_set(self):
        return self.ended

    def set(self):
        self.ended = True


class Latest:
    mon_left = mon_top = cur_x = cur_y = 0
    mon_count = 1

    def __init__(self, clock, frames):
        self.clock = clock
        self.frames = frames
        self.last = -1
        self.copies = 0

    def pull_frame(self, timeout_ms):
        if self.last == len(self.frames) - 1:
            self.clock.set()
            return None
        available = int(self.clock() * 60 + 1e-6)
        if available <= self.last:
            remaining = (self.last + 1) / 60 - self.clock()
            if remaining > timeout_ms / 1000:
                self.clock.wait(timeout_ms / 1000)
                return None
            self.clock.wait(remaining)
            available = self.last + 1
        self.last = min(available, len(self.frames) - 1)
        self.copies += 1
        return linux_pipewire._copy(self.frames[self.last])


def trial(module, frames):
    clock = Clock()
    module.time = SimpleNamespace(perf_counter=clock)
    # Reproduce the four-logical-CPU target on larger development machines.
    # One slice avoids x264 timing-dependent bit allocation among workers.
    module.os = SimpleNamespace(cpu_count=lambda: 4, getenv=os.getenv)
    producer = Latest(clock, frames)
    window = FrameWindow(clock=clock)
    cfg = dict(max_width=1920, bitrate_kbps=8000, fps=30, chroma444=True,
               desktop=True, adaptive=True, copyrect=True)
    packets = hashlib.sha256()
    sent = []
    video = 0
    size = 0

    def emit(packet):
        nonlocal video, size
        sent.append(producer.last)
        if packet[0] == 0x48:
            video += 1
        packets.update(packet)
        size += len(packet)
        clock.wait(.005)
        return window.acknowledge(int.from_bytes(packet[2:4], "big"))

    initial = snapshot()
    start = time.process_time_ns()
    seq = module.stream_h264(producer, clock, window, cfg, threading.Event(), [None],
                             emit, None, None)
    cpu_ms = (time.process_time_ns() - start) / 1e6
    end = snapshot()
    if sent != list(range(0, len(frames), 2)) or not video or seq != len(sent):
        raise RuntimeError(f"incomplete scheduled frames {sent} video={video}")
    return {
        "copies": producer.copies, "cpu_ms": round(cpu_ms, 4),
        "peak_increment_kib": end["VmHWM"] - initial["VmHWM"],
        "sent": sent, "bytes": size, "avc_frames": video, "sha256": packets.hexdigest(),
    }


def separate_process(module, frames):
    """Share the read-only reference frames, start a fresh allocator per run."""
    rd, wr = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(rd)
        try:
            row = trial(module, frames)
            with os.fdopen(wr, "w") as out:
                json.dump(row, out)
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    os.close(wr)
    with os.fdopen(rd, "r") as source:
        payload = source.read()
    if os.waitpid(pid, 0)[1] != 0:
        raise RuntimeError("pacing trial failed")
    return json.loads(payload)


def module_hash(module):
    return hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()


def measure(baseline, frames, rounds):
    if not sys.platform.startswith("linux") or threading.active_count() != 1:
        raise RuntimeError("requires a single-threaded Linux process")
    if not 4 <= frames <= 50 or not 2 <= rounds <= 40 or rounds % 2:
        raise ValueError("use 4-50 output frames and 2-40 even rounds")
    spec = importlib.util.spec_from_file_location("chimera_tp.platform.pacing_baseline", baseline)
    previous = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(previous)
    modules = {"baseline": previous, "candidate": linux_video_stream}
    codec = linux_x264._library()
    capture = linux_pipewire._library()
    surfaces = make_surfaces(text=False)
    pixels = [bytes(reference(surfaces, 4, n).get_data()) for n in range(2 * frames - 1)]
    native = [linux_pipewire._Frame(ctypes.cast(ctypes.c_char_p(raw), ctypes.c_void_p).value,
                                    WIDTH, HEIGHT, 4 * WIDTH, len(raw)) for raw in pixels]
    rows = {key: [] for key in modules}
    for index in range(rounds):
        for key in (list(modules) if not index % 2 else reversed(modules)):
            rows[key].append(separate_process(modules[key], native))
    equivalent = ("sha256", "sent", "bytes", "avc_frames")
    first = rows["baseline"][0]
    if any(row[k] != first[k] for runs in rows.values() for row in runs for k in equivalent):
        raise RuntimeError("capture schedule or compressed output changed")
    metrics = ("copies", "cpu_ms", "peak_increment_kib")
    medians = {k: {m: median(row[m] for row in values) for m in metrics} for k, values in rows.items()}
    leads = {m: sum(b[m] < a[m] for a, b in zip(rows["baseline"], rows["candidate"])) for m in metrics}
    return {
        "schema": "chimera.capture-pacing.v1", "rounds": rounds,
        "conditions": {
            "producer_hz": 60, "output_hz": 30, "size": [WIDTH, HEIGHT],
            "kbps": 8000, "encoder_threads": 1, "source": "offline Cairo rotation", "seconds_per_ack": .005,
            "clock": "simulated", "cpu": "process_time_ns", "ram": "incremental Linux VmHWM",
            "limits": "Same current helpers, capture and codec. Only the controller varies. No network.",
        },
        "controller_sha256": {k: module_hash(m) for k, m in modules.items()},
        "libraries": {Path(lib._name).name: hashlib.sha256(Path(lib._name).read_bytes()).hexdigest()
                      for lib in (capture, codec)},
        "common_output": {k: first[k] for k in equivalent},
        "median": medians, "lower_candidate_pairs": leads,
        "runs": {key: [{k: row[k] for k in metrics} for row in values] for key, values in rows.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Trusted earlier linux_video_stream.py")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--frames", type=int, default=46)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = measure(args.baseline, args.frames, args.rounds)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "runs"}))


if __name__ == "__main__":
    main()
