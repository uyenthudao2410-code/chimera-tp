"""Compare zoom CPU and bytes on identical synthetic pixels without a network.

The baseline supplies only a trusted linux_remote_worker.py. Both implementations
use the same installed support modules. Decoding and validation are not timed.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
from statistics import median
import struct
import time

from PIL import Image

from chimera_tp.platform import linux_pipewire, linux_remote_worker, remote_damage
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference

DIMENSIONS = ((320, 180), (980, 588), (WIDTH, HEIGHT))
METRICS = ("encode_cpu_ms", "repeat_cpu_ms", "packet_bytes")


def sha(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def previous_module(path):
    spec = importlib.util.spec_from_file_location("chimera_tp.platform.zoom_baseline", path)
    if not spec or not spec.loader:
        raise ValueError("expected a trusted linux_remote_worker.py source file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify(packet, expected_header, expected_rgb):
    if not packet or packet[:10] != expected_header:
        raise ValueError("wrong region or encoding")
    with Image.open(io.BytesIO(packet[10:])) as decoded:
        if decoded.format != "PNG" or decoded.mode != "RGB":
            raise ValueError("lossless RGB PNG required")
        if decoded.size != struct.unpack(">HH", expected_header[5:9]) or decoded.tobytes() != expected_rgb:
            raise ValueError("decoded pixels do not match the crop")


def time_pair(encode, raw, geometry, header, rgb):
    t0 = time.process_time_ns()
    packet, token = encode(WIDTH, HEIGHT, raw, **geometry, prev_hash=0)
    t1 = time.process_time_ns()
    repeated, untouched = encode(WIDTH, HEIGHT, raw, **geometry, prev_hash=token)
    t2 = time.process_time_ns()
    if repeated is not None or token != untouched:
        raise ValueError("identical region was not suppressed")
    verify(packet, header, rgb)
    return {
        "encode_cpu_ms": (t1 - t0) / 1e6,
        "repeat_cpu_ms": (t2 - t1) / 1e6,
        "packet_bytes": len(packet),
    }


def compare_region(raw, width, height, modules, rounds):
    x, y = (WIDTH - width) // 2, (HEIGHT - height) // 2
    geometry = dict(mon_left=-120, mon_top=-5, rx=x - 120, ry=y - 5, rw=width, rh=height, force_f=0)
    header = struct.pack(">BhhHHB", 0x49, x - 120, y - 5, width, height, 2)
    full = Image.frombytes("RGB", (WIDTH, HEIGHT), raw, "raw", "BGRX")
    rgb = full.crop((x, y, x + width, y + height)).tobytes()
    runs = {name: [] for name in modules}
    for index in range(rounds):
        for name in (list(modules) if index % 2 == 0 else reversed(modules)):
            encode = modules[name]._encode_roi_packet
            runs[name].append(time_pair(encode, raw, geometry, header, rgb))
    return {
        "dimensions": [width, height],
        "rgb_sha256": sha256(rgb).hexdigest(),
        "median": {
            name: {m: median(row[m] for row in series) for m in METRICS}
            for name, series in runs.items()
        },
        "lower_candidate_pairs": {
            m: sum(b[m] < a[m] for a, b in zip(runs["baseline"], runs["candidate"]))
            for m in METRICS
        },
        "runs": runs,
    }


def measure(baseline, rounds):
    if not 2 <= rounds <= 40 or rounds % 2:
        raise ValueError("use 2-40 even rounds")
    modules = {"baseline": previous_module(baseline), "candidate": linux_remote_worker}
    packer = linux_pipewire._library()
    if not linux_pipewire._packer():
        raise RuntimeError("requires the native RGB packer")
    surfaces = make_surfaces()
    comparisons = []
    for label, scene, tick in (("rotation", 4, 17), ("text", 1, 23)):
        raw = bytes(reference(surfaces, scene, tick).get_data())
        for width, height in DIMENSIONS:
            comparisons.append({"scene": label, **compare_region(raw, width, height, modules, rounds)})
    return {
        "schema": "chimera.display-zoom.v1",
        "rounds": rounds,
        "verified_rgb": rounds * len(modules) * len(comparisons),
        "verified_suppressed": rounds * len(modules) * len(comparisons),
        "worker_sha256": {k: sha(m.__file__) for k, m in modules.items()},
        "damage_sha256": sha(remote_damage.__file__),
        "capture_sha256": sha(packer._name),
        "conditions": {
            "time": "process_time_ns", "order": "alternating", "origin": [-120, -5],
            "limits": "Offline Cairo pixels. Decode and comparison are outside the timer. No network.",
        },
        "results": comparisons,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Trusted earlier linux_remote_worker.py")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = measure(args.baseline, args.rounds)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print("verified", result["verified_rgb"], "repeated", result["verified_suppressed"])
    for entry in result["results"]:
        print(entry["scene"], entry["dimensions"], entry["median"], entry["lower_candidate_pairs"])


if __name__ == "__main__":
    main()
