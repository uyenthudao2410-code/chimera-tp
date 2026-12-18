"""Measure the mobile Code-mode JPEG preview on a synthetic desktop.

Run inside a standalone worker with a matching PipeWire sidecar. Does not open
a live display. The Pillow arm is the product's existing full-tile path. Both
arms receive identical, owned, packed BGRX images at the same resolution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time

from benchmarks.display_scene import HEIGHT, WIDTH, make_surfaces, reference
from chimera_tp.platform import linux_pipewire
from chimera_tp.platform.remote_tiles import tile_batches


SCENES = {2: "two-columns", 3: "pan", 4: "rotate"}
QUALITY = 86


def _pillow(raw):
    from PIL import Image

    image = Image.frombuffer("RGB", (WIDTH, HEIGHT), raw, "raw", "BGRX", 0, 1)
    rect = (0, 0, WIDTH, HEIGHT)
    ((flags, tiles),) = tile_batches(image, [rect], flags=0, quality=QUALITY, subsampling=0)
    if flags or len(tiles) != 1 or tiles[0][:4] != rect:
        raise ValueError("expected a single full-size JPEG")
    return tiles[0][4]


def _native(raw):
    data = linux_pipewire.jpeg_preview(raw, WIDTH, HEIGHT, QUALITY)
    if data is None:
        raise RuntimeError("direct JPEG path unavailable or the preview exceeded its budget")
    return data


def _digest(blob):
    return hashlib.sha256(blob).hexdigest()


def analyze(trials, count):
    if count <= 0 or len(trials) < 2 or len(trials) % 2:
        raise ValueError("expected counterbalanced paired samples")
    values = {"pillow": [], "native": []}
    for index, trial in enumerate(trials):
        order = list(values)[::(-1 if index % 2 else 1)]
        if trial["order"] != order:
            raise ValueError("encoder order differs from plan")
        for name in order:
            duration = trial[name]["thread_ns"]
            if type(duration) is not int or duration <= 0:
                raise ValueError("invalid thread CPU time")
            values[name].append(duration / (count * 1_000_000))
    before, after = (statistics.median(samples) for samples in values.values())
    return {
        "pillow_ms_per_frame": round(before, 6),
        "native_ms_per_frame": round(after, 6),
        "cpu_saved_pct": round(100 * (1 - after / before), 3),
        "native_faster_pairs": sum(b < a for a, b in zip(values["pillow"], values["native"])),
    }


def measure(surfaces, mode, count, rounds):
    frames = [bytes(reference(surfaces, mode, 2 * i).get_data()) for i in range(count)]
    # Allocate frames once, warm each implementation and check every byte
    # outside the timers. Do not count copied buffers as zero-cost encodes.
    reference_data = [_pillow(raw) for raw in frames]
    if [_native(raw) for raw in frames] != reference_data:
        raise ValueError("preflight JPEG content mismatch")
    encoders = {"pillow": _pillow, "native": _native}
    trials = []
    for index in range(rounds):
        order = list(encoders)[::(-1 if index % 2 else 1)]
        trial = {"order": order}
        for name in order:
            encode = encoders[name]
            wall = time.perf_counter_ns()
            cpu = time.thread_time_ns()
            encoded = [encode(raw) for raw in frames]
            elapsed = time.thread_time_ns() - cpu
            duration = time.perf_counter_ns() - wall
            if encoded != reference_data:
                raise ValueError(f"JPEG content mismatch at {mode=} {index=} {name=}")
            del encoded
            trial[name] = {"thread_ns": elapsed, "wall_ns": duration}
        trials.append(trial)
    return {
        "source_sha256": [_digest(raw) for raw in frames],
        "jpeg_sha256": [_digest(jpeg) for jpeg in reference_data],
        "jpeg_bytes": [len(jpeg) for jpeg in reference_data],
        "identical_pairs": count * rounds,
        "runs": trials,
        "summary": analyze(trials, count),
    }


def benchmark(frames, rounds):
    import PIL
    from PIL import features

    if not 1 <= frames <= 24 or not 2 <= rounds <= 12 or rounds % 2:
        raise ValueError("use 1–24 frames and an even number of rounds in 2–12")
    if linux_pipewire._preview_encoder() is None:
        raise RuntimeError("build with libjpeg-turbo headers to benchmark direct JPEG")
    library = Path(linux_pipewire._library()._name)
    surfaces = make_surfaces()
    return {
        "schema": 1, "width": WIDTH, "height": HEIGHT, "quality": QUALITY,
        "sampling": "4:4:4", "frames": frames, "rounds": rounds,
        "pillow": PIL.__version__, "pillow_jpeg": features.version_codec("jpg"),
        "python": sys.version.split()[0],
        "library_sha256": _digest(library.read_bytes()),
        "benchmark_sha256": _digest(Path(__file__).read_bytes()),
        "scenes": {
            name: measure(surfaces, mode, frames, rounds)
            for mode, name in SCENES.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=16)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = benchmark(args.frames, args.rounds)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    for name, scene in report["scenes"].items():
        print(name, scene["summary"])


if __name__ == "__main__":
    main()
