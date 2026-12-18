"""Replay the same synthetic scroll with and without the optional PNG atlas.

Every proposed update is decoded independently. Only the motion search and
encoder are timed. There is no live capture, GUI, transport or input.
"""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import time
import zlib

from .bench_display_pixels import replay
from .display_analysis import dist
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference
from chimera_tp.platform import linux_pipewire, remote_scroll


def unpack(tiles):
    """Recover the original repair rectangles without calling the encoder."""
    from PIL import Image

    if len(tiles) < 3 or tiles[-1][:2] != (65535, 65535):
        return tiles
    if len(tiles) != 3 or any(len(t[-1]) != 4 for t in tiles[:2]):
        raise ValueError("atlas without ordered copies")
    _, _, width, height, data = tiles[-1]
    if (not 1 <= width <= 512 or not 1 <= height <= 512 or width * height > 32768
            or data[:3] != b"AR\x01" or len(data) < 8 or not 3 <= data[3] <= 16):
        raise ValueError("invalid repair atlas dimensions")
    end = 4 + data[3]*12
    if end + 4 >= len(data) or zlib.crc32(data[:end]) != struct.unpack_from(">I", data, end)[0]:
        raise ValueError("corrupt repair descriptor")
    rects = tiles[:2]
    with Image.open(BytesIO(data[end+4:])) as png:
        if png.format != "PNG" or png.size != (width, height) or png.mode != "RGB":
            raise ValueError("unexpected atlas image")
        occupied = Image.new("1", png.size)
        for x, y, w, h, sx, sy in struct.iter_unpack(">HHHHHH", data[4:end]):
            box = sx, sy, sx+w, sy+h
            if not w or not h or sx+w > width or sy+h > height or occupied.crop(box).getbbox():
                raise ValueError("invalid repair origin")
            occupied.paste(1, box)
            out = BytesIO()
            png.crop(box).save(out, format="PNG", compress_level=0)
            rects.append((x, y, w, h, out.getvalue()))
        clean = Image.new("RGB", png.size)
        clean.paste(png, mask=occupied)
        if clean.tobytes() != png.tobytes():
            raise ValueError("nonblack padding in a private bitmap")
    return rects


def measure(surfaces, step, count):
    from PIL import Image

    cpu = [[], []]
    sizes = [[], []]
    bitmaps = [0, 0]
    matches = [0, 0]
    source = hashlib.sha256()
    previous = bytes(reference(surfaces, 1, 9).get_data())
    source.update(previous)
    packed = 0
    fallback = []
    for i in range(1, count + 1):
        current = bytes(reference(surfaces, 1, 9 + step*i).get_data())
        source.update(current)
        expected = Image.frombytes("RGB", (WIDTH, HEIGHT), current, "raw", "BGRX").tobytes()
        first = i % 2
        declined = []
        for arm in (first, 1-first):
            start = time.thread_time_ns()
            tiles = remote_scroll.scroll_tiles(
                current, previous, WIDTH, HEIGHT, WIDTH*4, repeat_rows=True, atlas=bool(arm),
            )
            cpu[arm].append(time.thread_time_ns()-start)
            if not tiles:
                # The synthetic scroll wraps to the top of the document.
                # Both arms must explicitly defer such a scene change to
                # the enclosing video path. Keep failed probes in CPU time.
                declined.append(arm)
                continue
            size = 22 + sum(12 + len(t[-1]) for t in tiles)
            if size > 65536:
                raise ValueError("packet too large")
            sizes[arm].append(size)
            bitmaps[arm] += sum(len(t[-1]) != 4 for t in tiles)
            is_atlas = tiles[-1][:2] == (65535, 65535)
            if not arm and is_atlas:
                raise ValueError("unnegotiated atlas")
            packed += int(is_atlas)
            if replay(previous, unpack(tiles), WIDTH, HEIGHT) != expected:
                raise ValueError(f"mismatched RGB at step {step} frame {i} arm {arm}")
            matches[arm] += 1
        if declined:
            prior, now = 9 + (i-1)*step, 9 + i*step
            if len(declined) != 2 or (now*11 % 3090) >= (prior*11 % 3090):
                raise ValueError(f"unexpected fallback at step {step} frame {i} for {declined}")
            fallback.append(i)
        previous = current
    return {
        "step": step, "frames": count, "packed": packed, "both_deferred_at_wrap": fallback,
        "source_sha256": source.hexdigest(),
        "atlas_faster": sum(b < a for a, b in zip(*cpu, strict=True)),
        "implementations": {
            name: {"exact": matches[i], "bytes": sum(sizes[i]), "images": bitmaps[i],
                   "total_cpu_ms": round(sum(cpu[i])/1e6, 3),
                   "cpu_us": dist([n/1e3 for n in cpu[i]])}
            for i, name in enumerate(("separate", "atlas"))
        },
    }


def benchmark(frames):
    if type(frames) is not int or not 1 <= frames <= 120:
        raise ValueError("frames outside replay limits")
    if (os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0" or not linux_pipewire._motion_tools()
            or linux_pipewire.changed_spans(b"BGRX", b"BGRX", 4, 0, 0, 1, 1) != []):
        raise RuntimeError("enable the native Linux comparison functions")
    surfaces = make_surfaces()
    paths = [Path(__file__), Path(remote_scroll.__file__), Path(linux_pipewire.__file__).with_name(
        "_chimera_pipewire.so")]
    return {
        "schema": "chimera.display.repairs.v1", "size": [WIDTH, HEIGHT],
        "scope": "CPU for all scroll_tiles calls, bytes for matched pairs only. "
                 "No socket, fallback encoding, browser or capture.",
        "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
        "cases": [measure(surfaces, step, frames) for step in (1, 2, 3, 5)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--frames", type=int, default=60)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("use a fresh report path")
    result = benchmark(args.frames)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2, allow_nan=False)
        output.write("\n")
    for case in result["cases"]:
        print(case["step"], case["packed"], case["implementations"])


if __name__ == "__main__":
    main()
