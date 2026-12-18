"""Compare full PNG and strip repaints after a still period on synthetic desktops.

Both use the same strip encoder, approved packet limits and native libraries.
Only the all-at-once repair decision and compressor differ. Excludes capture,
network backpressure and decode from CPU time. Require exact pixel reconstruction.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
from statistics import median
import time
import tracemalloc

from PIL import Image

from chimera_tp.platform import linux_pipewire, remote_damage
from chimera_tp.platform.remote_tiles import idle_bands
from .bench_display_zoom import sha
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference

SCENES = {
    "desktop": (0, (0,)),
    "scroll": (1, (90, 180)),
    "split": (2, (90, 180)),
    "pan": (3, (90, 180)),
    "rotation": (4, tuple(range(0, 241, 10))),
}
METRICS = ("cpu_ms", "bytes", "packets")


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("chimera_tp.platform.repaint_baseline", path)
    if not spec or not spec.loader:
        raise ValueError("expected a trusted remote_damage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def assemble(module, current, kbps, newer):
    options = {"idle": True} if newer else {}
    complete = module.desktop_png(current, WIDTH, HEIGHT, kbps, **options)
    limit = min(256 * 1024, kbps * 22)
    if complete:
        size = len(complete[0][-1])
        if newer and size > limit:
            raise ValueError("repaint exceeds full-packet allowance")
        if size <= limit:
            return complete
    return [tiles[0] for _, tiles in idle_bands(current, WIDTH, HEIGHT, fast_png=True)]


def verify(packets, expected):
    y = 0
    image = Image.new("RGB", (WIDTH, HEIGHT))
    for x, top, w, h, png in packets:
        if x or top != y or w != WIDTH or not 0 < h <= HEIGHT - y:
            raise ValueError("unexpected rectangle, overlap or missing rows")
        if len(packets) > 1 and len(png) > 32 * 1024:
            raise ValueError("oversized strip")
        with Image.open(io.BytesIO(png)) as tile:
            if tile.format != "PNG" or tile.size != (w, h):
                raise ValueError("invalid repair packet")
            image.paste(tile, (x, top))
        y += h
    if y != HEIGHT or image.tobytes() != expected:
        raise ValueError("repaired pixels do not match the source")
    wire = sum(34 + len(packet[-1]) for packet in packets)
    if wire > 640 * 1024:
        raise ValueError("repaint exceeds total budget")
    return wire


def trial(modules, current, kbps, rounds):
    expected = Image.frombytes("RGB", (WIDTH, HEIGHT), current, "raw", "BGRX").tobytes()
    timings = {key: [] for key in modules}
    costs = {}
    for index in range(rounds):
        for key in (list(modules) if not index % 2 else reversed(modules)):
            t = time.process_time_ns()
            packets = assemble(modules[key], current, kbps, key == "candidate")
            timings[key].append((time.process_time_ns() - t) / 1e6)
            wire = verify(packets, expected)
            size = {"bytes": wire, "packets": len(packets)}
            if costs.setdefault(key, size) != size:
                raise ValueError("unstable packet size")
            del packets
    return {
        "source_sha256": sha256(expected).hexdigest(),
        **{k: {**costs[k], "cpu_ms": median(samples), "times_ms": samples} for k, samples in timings.items()},
    }


def png_copies(modules):
    """Isolate repeated copying during IDAT framing, outside the timing runs."""
    if tracemalloc.is_tracing():
        raise RuntimeError("requires an independent allocation tracer")
    import zlib
    import random

    w, h = 1024, 320
    rand = random.Random(531038)
    scan = bytearray(b"".join(b"\0" + rand.randbytes(w * 3) for _ in range(h)))
    payload = zlib.compress(scan, 1)
    result = {}
    for key, module in modules.items():
        saved = module._compress_png
        module._compress_png = lambda *args, **kwargs: payload
        try:
            tracemalloc.start()
            data = module._make_png(scan, w, h)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
            module._compress_png = saved
        with Image.open(io.BytesIO(data)) as png:
            png.verify()
        result[key] = {"peak_traced_bytes": peak, "sha256": sha256(data).hexdigest()}
        del data
    if result["baseline"]["sha256"] != result["candidate"]["sha256"]:
        raise ValueError("IDAT framing changed the content")
    return {"payload_bytes": len(payload), **result}


def summarize(rows):
    if not rows:
        raise ValueError("empty scene")
    return {
        "cases": len(rows),
        "sums": {
            side: {metric: round(sum(row[side][metric] for row in rows), 5) for metric in METRICS}
            for side in ("baseline", "candidate")
        },
        "lower_candidate_cases": {
            metric: sum(row["candidate"][metric] < row["baseline"][metric] for row in rows)
            for metric in METRICS
        },
        "higher_candidate_cases": {
            metric: sum(row["candidate"][metric] > row["baseline"][metric] for row in rows)
            for metric in METRICS
        },
    }


def measure(baseline, rounds, kbps):
    if not 2 <= rounds <= 20 or rounds % 2 or not 4000 <= kbps <= 24000:
        raise ValueError("use 2-20 even rounds and 4000-24000 kbps")
    modules = {"baseline": load_baseline(baseline), "candidate": remote_damage}
    library = linux_pipewire._library()
    if not remote_damage._deflate_library() or not linux_pipewire._packer():
        raise RuntimeError("requires native libdeflate and RGB packer")
    page = make_surfaces()
    rows = []
    for label, (scene, ticks) in SCENES.items():
        for tick in ticks:
            raw = bytes(reference(page, scene, tick).get_data())
            rows.append({"scene": label, "tick": tick, **trial(modules, raw, kbps, rounds)})
    return {
        "schema": "chimera.display-repaint.v1", "rounds": rounds,
        "conditions": {
            "kbps": kbps, "size": [WIDTH, HEIGHT], "order": "alternating",
            "limits": "Single stopped frames. Common strip encoder. No socket. CPU sums use per-image medians.",
        },
        "verified_rgb": len(rows) * rounds * len(modules),
        "source_sha256": {key: sha(module.__file__) for key, module in modules.items()},
        "capture_sha256": sha(library._name),
        "png_framing": png_copies(modules),
        "groups": {key: summarize([row for row in rows if row["scene"] == key]) for key in SCENES},
        "total": summarize(rows),
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Trusted earlier remote_damage.py")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--kbps", type=int, default=12000)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = measure(args.baseline, args.rounds, args.kbps)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(data, output, allow_nan=False, indent=2)
        output.write("\n")
    print("verified RGB", data["verified_rgb"], "IDAT", data["png_framing"])
    print("all", data["total"])
    for key, group in data["groups"].items():
        print(key, group["sums"])


if __name__ == "__main__":
    main()
