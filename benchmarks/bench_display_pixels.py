"""Compare native and Python motion detection on identical packed RGB images.

Run on Linux with the optional capture sidecar installed alongside linux_pipewire.
No live screen, keyboard, or display server is used. Pixel verification runs
outside the measured CPU interval. This is not an end-to-end throughput test.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import time

from .display_analysis import dist
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference

from chimera_tp.platform import linux_pipewire, remote_pan, remote_panes, remote_scroll


@contextmanager
def motion_enabled(enabled):
    flag = "CHIMERA_MOTION_NATIVE"
    saved = os.environ.get(flag)
    os.environ[flag] = "1" if enabled else "0"
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop(flag, None)
        else:
            os.environ[flag] = saved


def replay(previous, tiles, width, height):
    """Apply every wire rectangle in order, including overlapping copies."""
    from PIL import Image

    result = Image.frombytes("RGB", (width, height), previous, "raw", "BGRX")
    for x, y, w, h, data in tiles:
        if min(x, y) < 0 or min(w, h) < 1 or x + w > width or y + h > height:
            raise ValueError("invalid tile extent")
        if len(data) == 4:
            sx, sy = struct.unpack(">HH", data)
            if sx + w > width or sy + h > height:
                raise ValueError("copy outside reference")
            patch = result.crop((sx, sy, sx + w, sy + h))
        else:
            with Image.open(BytesIO(data)) as image:
                if image.size != (w, h) or image.format != "PNG":
                    raise ValueError("invalid lossless repair")
                patch = image.convert("RGB")
        result.paste(patch, (x, y))
    return result.tobytes()


def plan(mode, current, previous):
    pitch = WIDTH * 4
    if mode == 1:
        return remote_scroll.scroll_tiles(current, previous, WIDTH, HEIGHT, pitch)
    if mode == 2:
        return remote_panes.pane_tiles(current, previous, WIDTH, HEIGHT, pitch)
    if mode == 3:
        return remote_pan.pan_tiles(current, previous, WIDTH, HEIGHT, max_bytes=65536)
    if mode == 4:
        return (plan(3, current, previous) or plan(1, current, previous) or plan(2, current, previous))
    raise ValueError("unknown motion")


def compare_scene(surfaces, mode, frames):
    from PIL import Image

    durations = [[], []]
    hits = [0, 0]
    payload = [0, 0]
    differences = 0
    source = hashlib.sha256()
    for step in (1, 2, 3, 5):
        previous = bytes(reference(surfaces, mode, 10).get_data())
        for index in range(1, frames + 1):
            current = bytes(reference(surfaces, mode, 10 + index * step).get_data())
            source.update(current)
            outputs = [None, None]
            first = len(durations[0]) % 2
            for side in (first, 1 - first):
                with motion_enabled(side):
                    start = time.process_time_ns()
                    tiles = plan(mode, current, previous)
                    elapsed = time.process_time_ns() - start
                durations[side].append(elapsed / 1e6)
                outputs[side] = tiles
                if tiles:
                    hits[side] += 1
                    payload[side] += sum(len(tile[-1]) + 12 for tile in tiles)
            differences += int(outputs[0] != outputs[1])
            if outputs[0] or outputs[1]:
                expected = Image.frombytes("RGB", (WIDTH, HEIGHT), current, "raw", "BGRX").tobytes()
                for side, tiles in enumerate(outputs):
                    if tiles and replay(previous, tiles, WIDTH, HEIGHT) != expected:
                        raise ValueError(f"RGB mismatch mode={mode} step={step} frame={index} side={side}")
                if outputs[0] and not outputs[1]:
                    raise ValueError(f"lost motion match mode={mode} step={step} frame={index}")
            previous = current
    return {
        "source_sha256": source.hexdigest(),
        "packets_different": differences,
        "pairs": len(durations[0]),
        "native_faster_count": sum(b < a for a, b in zip(*durations, strict=True)),
        "implementations": {
            key: {"matched_and_replayed": hits[i], "tile_bytes": payload[i],
                  "cpu_ms": dist(durations[i])}
            for i, key in enumerate(("python", "native"))
        },
    }


def benchmark(frames):
    if type(frames) is not int or not 1 <= frames <= 120:
        raise ValueError("frames outside replay limits")
    if os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0" or not linux_pipewire._motion_tools():
        raise RuntimeError("the native PipeWire motion functions must be installed and enabled")
    with motion_enabled(True):
        if linux_pipewire.changed_spans(b"BGRX", b"BGRX", 4, 0, 0, 1, 1) != []:
            raise RuntimeError("native byte comparison unavailable")
    surfaces = make_surfaces()
    return {
        "schema": "chimera.pixel-replay.v1",
        "size": [WIDTH, HEIGHT],
        "scope": "CPU for motion search and tile encoding only. No socket, browser or capture.",
        "byte_scope": "Tile descriptors and payloads, excluding the common packet header.",
        "steps": [1, 2, 3, 5],
        "frames_per_step": frames,
        "scenes": {key: compare_scene(surfaces, i, frames)
                   for i, key in enumerate(("scroll", "split", "pan", "rotate"), 1)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=15)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("use a fresh result path")
    data = benchmark(args.frames)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, allow_nan=False)
        output.write("\n")
    for name, scene in data["scenes"].items():
        print(name, scene["pairs"], "pairs", scene["implementations"])


if __name__ == "__main__":
    main()
