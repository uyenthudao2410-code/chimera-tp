"""A/B the recent vertical displacement probe on paired synthetic frames.

Run from a Linux build with the capture sidecar. Both arms use the same
encoder, settings, verified pane detection and PNG atlas support. Reset
only the vertical hints for the control arm, outside the measured span.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import time

from chimera_tp.platform import linux_pipewire, linux_video_stream, remote_scroll

from .bench_display_pixels import replay
from .bench_display_repairs import unpack
from .display_analysis import dist
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference


def cases(frames):
    for step in (1, 2, 3, 5):
        yield f"steady-{step}", [(1, 8 + i * step) for i in range(frames + 1)]
    varying = (8, 9, 11, 14, 15, 17, 20, 21, 24, 25, 27, 29, 30, 28, 26,
               24, 19, 15, 12, 11, 9, 8, 5, 3, 4, 5, 6, 9, 12, 14)
    yield "reverse-and-vary", [(1, i) for i in varying]
    yield "change-scenes", [(m, n) for m in (1, 2, 1, 3, 1, 4) for n in range(9, 17)]
    for mode, name in [(2, "two-panes"), (3, "pan"), (4, "rotation")]:
        yield name, [(mode, i+8) for i in range(frames + 1)]


def measure(surfaces, timeline):
    from PIL import Image

    first, *rest = timeline
    previous = bytes(reference(surfaces, *first).get_data())
    prior_mode = first[0]
    digest = hashlib.sha256(previous)
    history = [remote_scroll.MotionHistory(), remote_scroll.MotionHistory()]
    cpu = [[], []]
    deferred = []
    size = 0
    for index, (mode, seq) in enumerate(rest, 1):
        current = bytes(reference(surfaces, mode, seq).get_data())
        digest.update(current)
        plans = [None, None]
        history[0].shifts = ()
        for arm in (index % 2, 1 - index % 2):
            start = time.thread_time_ns()
            plans[arm] = linux_video_stream.motion_tiles(
                current, previous, WIDTH, HEIGHT, desktop=True, history=history[arm],
                budget=65536, repeat_rows=True, atlas=True,
            )
            cpu[arm].append(time.thread_time_ns() - start)
        if plans[0] != plans[1] or history[0].panes != history[1].panes:
            raise ValueError(f"changed wire plan at frame {index}, mode {mode}, seq {seq}")
        tiles = plans[0]
        if tiles:
            length = 22 + sum(12 + len(t[-1]) for t in tiles)
            if length > 65536:
                raise ValueError("wire budget exceeded")
            expected = Image.frombytes("RGB", (WIDTH, HEIGHT), current, "raw", "BGRX").tobytes()
            if replay(previous, unpack(tiles), WIDTH, HEIGHT) != expected:
                raise ValueError(f"incorrect pixels at frame {index}")
            size += length
        elif mode != prior_mode or mode == 4:
            # Dense rotation and transitions are handled by another codec.
            # These unsuccessful probes still contribute to both CPU totals.
            deferred.append(index)
        else:
            raise ValueError(f"unexpected fallback at frame {index}, mode {mode}, seq {seq}")
        previous, prior_mode = current, mode
    return {
        "source_sha256": digest.hexdigest(), "pairs": len(rest), "fallback": deferred,
        "identical_rgb": len(rest) - len(deferred), "bytes_per_arm": size,
        "hint_faster": sum(a > b for a, b in zip(*cpu, strict=True)),
        "arms": {
            label: {"cpu_us": dist([v / 1000 for v in timings]),
                    "total_cpu_ms": round(sum(timings)/1e6, 3)}
            for label, timings in zip(("control", "hint"), cpu, strict=True)
        },
    }


def benchmark(frames):
    if type(frames) is not int or not 8 <= frames <= 48:
        raise ValueError("choose 8 to 48 frames per steady scene")
    if (os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0" or not linux_pipewire._motion_tools()
            or linux_pipewire.changed_spans(b"BGRX", b"BGRX", 4, 0, 0, 1, 1) != []):
        raise RuntimeError("enable the native Linux comparison functions")
    surfaces = make_surfaces()
    paths = [
        Path(__file__), Path(linux_video_stream.__file__), Path(remote_scroll.__file__),
        Path(linux_pipewire.__file__).with_name("_chimera_pipewire.so"),
        *(Path(__file__).with_name(name) for name in
          ("display_scene.py", "bench_display_repairs.py", "bench_display_pixels.py")),
    ]
    return {
        "schema": "chimera.display.motion.v1", "size": [WIDTH, HEIGHT], "frames": frames,
        "scope": "Thread CPU time for motion_tiles only. Same images, pane state and byte budget. "
                 "No socket, capture, fallback video or display timing.",
        "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
        "cases": {name: measure(surfaces, timeline) for name, timeline in cases(frames)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--frames", type=int, default=48)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("use a fresh output filename")
    report = benchmark(args.frames)
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, allow_nan=False)
        out.write("\n")
    for name, case in report["cases"].items():
        print(name, case["pairs"], case["identical_rgb"],
              {k: v["total_cpu_ms"] for k, v in case["arms"].items()})


if __name__ == "__main__":
    main()
