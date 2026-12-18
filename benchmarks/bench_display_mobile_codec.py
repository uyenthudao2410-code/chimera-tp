"""Measure the two Linux 4:2:0 encoders on identical synthetic desktop images.

Run in a standalone Linux process with the optional libx264 sidecar, FFmpeg,
Pillow and Pycairo. No display, desktop session or input service is required.
The host CPU figures include the final wait for any FFmpeg child. Timing never
includes preparing source images, decoding them or computing quality scores.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import time

from .display_scene import HEIGHT, WIDTH, make_surfaces, reference

PIXELS = WIDTH * HEIGHT
SCENES = {"two-columns": 2, "pan": 3, "rotate": 4}
ARMS = ("ffmpeg", "direct")


def summary(samples):
    if not samples or any(not math.isfinite(t) or t < 0 for t in samples):
        raise ValueError("empty or invalid duration series")
    values = sorted(samples)
    return {
        "count": len(values),
        "median": round(statistics.median(values), 4),
        "p95": round(values[math.ceil(len(values) * .95) - 1], 4),
        "p99": round(values[math.ceil(len(values) * .99) - 1], 4),
        "max": round(values[-1], 4),
    }


def cpu_ms():
    import resource

    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return 1000 * (time.process_time() + used.ru_utime + used.ru_stime)


def encode(arm, frames, ffmpeg, kbps, fps, threads):
    from chimera_tp.platform.linux_remote_worker import _build_h264_ffmpeg_cmd
    from chimera_tp.platform.linux_video_stream import RawVideoEncoder
    from chimera_tp.platform.linux_x264 import NativeEncoder

    if arm not in ARMS or len(frames) < 2:
        raise ValueError("need two or more frames and a known encoder")
    units = []
    durations = []
    cpu_start = cpu_ms()
    start = previous = time.perf_counter_ns()
    if arm == "direct":
        encoder = NativeEncoder(WIDTH, HEIGHT, kbps, fps, chroma444=False, threads=threads)
    else:
        command = _build_h264_ffmpeg_cmd(
            ffmpeg, WIDTH, HEIGHT, WIDTH, HEIGHT, kbps, fps, chroma444=False,
        )
        encoder = RawVideoEncoder(command)
    try:
        for raw in frames:
            unit, key = encoder.encode(raw)
            stamp = time.perf_counter_ns()
            if not unit or (not units and not key):
                raise ValueError("empty or dependent first access unit")
            units.append((unit, key))
            durations.append((stamp - previous) / 1e6)
            previous = stamp
    finally:
        encoder.close()
    cpu = cpu_ms() - cpu_start
    return {
        "arm": arm,
        "frames": len(units),
        "first_ms": durations[0],
        "subsequent_ms": durations[1:],
        "cpu_ms": round(cpu, 3),
        "elapsed_ms": round((previous - start) / 1e6, 3),
        "bytes": sum(len(data) for data, _ in units),
        "keyframes": [i for i, entry in enumerate(units) if entry[1]],
    }, units


def marker(image):
    """Check both rows to distinguish a stale or torn update from a new one."""
    if image.size != (WIDTH, HEIGHT):
        raise ValueError("wrong decoded geometry")
    code = 0
    for i in range(16):
        a, b = (image.getpixel((40 + i * 16, y))[1] for y in (40, 56))
        if a > 173 and b < 82:
            code |= 1 << i
        elif a >= 82 or b <= 173:
            raise ValueError("torn frame")
    if code & 0xF000 != 0xA000 and code & 0xFC00 != 0xB000:
        raise ValueError("invalid preamble")
    return code


def measure_quality(frames, units, ffmpeg):
    """Reject a lost or duplicated AU. Never resize a decoded picture to fit."""
    from PIL import Image, ImageChops, ImageStat

    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-xerror", "-loglevel", "error",
        "-threads", "1", "-f", "h264", "-i", "pipe:0", "-fps_mode", "passthrough",
        "-filter_threads", "1", "-vf", "scale=in_color_matrix=bt709:in_range=tv",
        "-f", "image2pipe", "-c:v", "ppm", "-pix_fmt", "rgb24", "pipe:1",
    ]
    encoded = b"".join(data for data, _ in units)
    result = subprocess.run(cmd, input=encoded, stdout=subprocess.PIPE, check=True, timeout=45)
    header = f"P6\n{WIDTH} {HEIGHT}\n255\n".encode("ascii")
    stride = PIXELS * 3 + len(header)
    if len(units) != len(frames) or len(result.stdout) != len(frames) * stride:
        raise ValueError("frame count or geometry mismatch")
    seen = set()
    pixels = hashlib.sha256()
    absolute = squared = 0
    for i, raw in enumerate(frames):
        source = Image.frombytes("RGB", (WIDTH, HEIGHT), raw, "raw", "BGRX")
        if not result.stdout.startswith(header, i * stride):
            raise ValueError("non-native image size")
        rgb = result.stdout[i * stride + len(header):(i + 1) * stride]
        pixels.update(rgb)
        image = Image.frombytes("RGB", (WIDTH, HEIGHT), rgb)
        code = marker(image)
        if code in seen or code != marker(source):
            raise ValueError("reordered or duplicate picture")
        seen.add(code)
        stats = ImageStat.Stat(ImageChops.difference(source, image))
        absolute += sum(stats.sum)
        squared += sum(stats.sum2)
    count = len(frames) * PIXELS * 3
    return {
        "frames": len(frames),
        "mae": round(absolute / count, 6),
        "psnr_db": round(10 * math.log10(255**2 * count / squared), 4) if squared else None,
        "unique_markers": len(seen),
        "decoded_sha256": pixels.hexdigest(),
    }


def analyze(rows, qualities):
    if not rows or any(row["arm"] not in ARMS for row in rows):
        raise ValueError("invalid codec observations")
    results = {}
    for arm in ARMS:
        selected = [r for r in rows if r["arm"] == arm]
        if len(selected) * 2 != len(rows) or not selected:
            raise ValueError("unpaired runs")
        quality = []
        times = []
        for index, r in enumerate(selected):
            if (r["round"] != index + 1 or r["frames"] != rows[0]["frames"]
                    or r["frames"] < 2 or len(r["subsequent_ms"]) != r["frames"] - 1
                    or not r["keyframes"] or r["keyframes"][0] != 0):
                raise ValueError("incomplete codec run")
            q = qualities[r["sha256"]]
            if q["frames"] != r["frames"] or q["unique_markers"] != r["frames"]:
                raise ValueError("incomplete decode")
            quality.append(q)
            times.extend(r["subsequent_ms"])
        results[arm] = {
            "runs": len(selected),
            "frames": sum(r["frames"] for r in selected),
            "first_ms": summary([r["first_ms"] for r in selected]),
            "subsequent_ms": summary(times),
            "cpu_ms": summary([r["cpu_ms"] for r in selected]),
            "bytes": summary([r["bytes"] for r in selected]),
            "mae": summary([q["mae"] for q in quality]),
            "psnr_db": summary([q["psnr_db"] for q in quality]) if all(
                q["psnr_db"] is not None for q in quality
            ) else None,
        }
    return results


def export_exact(path, frames):
    """Write complete native stills for the no-AVC and ordered recovery cases.

    The viewer test deliberately uses independent PNGs. Its goal is to catch
    a stale video layer or wrong handoff, not to benchmark tile compression.
    """
    from io import BytesIO
    from PIL import Image

    from chimera_tp.platform.remote_damage import desktop_png
    from chimera_tp.platform.remote_tiles import encode_tile_packet

    digest = hashlib.sha256()
    with path.open("xb") as sink:
        for seq, raw in enumerate(frames, 1):
            regions = desktop_png(raw, WIDTH, HEIGHT, 8000, columns=True)
            if not regions:
                png = BytesIO()
                Image.frombytes("RGB", (WIDTH, HEIGHT), raw, "raw", "BGRX").save(
                    png, format="PNG", compress_level=1,
                )
                regions = [(0, 0, WIDTH, HEIGHT, png.getvalue())]
            packet = encode_tile_packet(
                seq=seq, flags=7, full_w=WIDTH, full_h=HEIGHT, mon_left=0, mon_top=0,
                mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0, mon_count=1, tiles=regions,
            )
            record = struct.pack("!I", len(packet)) + packet
            digest.update(record)
            sink.write(record)
    return digest.hexdigest()


def trial(scene, args, ffmpeg):
    mode = SCENES[scene]
    sources = make_surfaces(text=mode == 2)
    frames = [bytes(reference(sources, mode, i * 2).get_data()) for i in range(args.frames)]
    digest = hashlib.sha256()
    for raw in frames:
        if len(raw) != PIXELS * 4:
            raise ValueError("unexpected Cairo pixel layout")
        digest.update(raw)
    rows = []
    qualities = {}
    for i in range(args.rounds):
        for arm in (ARMS if i % 2 == 0 else ARMS[::-1]):
            row, units = encode(arm, frames, ffmpeg, args.bitrate, args.fps, args.threads)
            sha = hashlib.sha256(b"".join(data for data, _ in units)).hexdigest()
            if sha not in qualities:
                qualities[sha] = measure_quality(frames, units, ffmpeg)
            row.update(round=i + 1, sha256=sha)
            rows.append(row)
            if args.packet_dir is not None and not i:
                # Synthetic access units for the independent browser receipt.
                with (args.packet_dir / f"{scene}-{arm}.bin").open("xb") as stream:
                    for data, key in units:
                        stream.write(struct.pack("!BI", int(key), len(data)))
                        stream.write(data)
    stills = export_exact(args.packet_dir / f"{scene}-exact.bin", frames) if args.packet_dir else None
    return {
        "exact_sha256": stills,
        "source_sha256": digest.hexdigest(), "runs": rows,
        "decode": qualities, "summary": analyze(rows, qualities),
    }


def main():
    from chimera_tp.platform.h264_stream import find_ffmpeg_exe
    from chimera_tp.platform import linux_x264

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, choices=range(6, 49), default=24)
    parser.add_argument("--rounds", type=int, choices=(2, 4, 6, 8), default=4)
    parser.add_argument("--bitrate", type=int, default=8000, help="4,000 to 12,000 kbps")
    parser.add_argument("--threads", type=int, choices=(1, 2), default=1)
    parser.add_argument("--fps", type=int, choices=(30, 60), default=60)
    parser.add_argument("--scenes", choices=SCENES, nargs="+", default=list(SCENES))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--packet-dir", type=Path)
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or sys.byteorder != "little":
        parser.error("run on a little-endian Linux host")
    if not 4000 <= args.bitrate <= 12000:
        parser.error("bitrate outside the negotiated range")
    if args.out.exists() or len(set(args.scenes)) != len(args.scenes):
        parser.error("select unique scenes and a new report path")
    if args.packet_dir:
        args.packet_dir.mkdir(mode=0o700, exist_ok=False)
    ffmpeg = find_ffmpeg_exe()
    if not ffmpeg:
        parser.error("need FFmpeg for the baseline and independent decoding")
    dll = linux_x264._library()
    exe = subprocess.check_output([ffmpeg, "-version"], text=True, timeout=10).splitlines()[0]
    report = {
        "schema": "chimera.mobile.codec.v1",
        "scope": "Offline BGRX to AVC, no capture, network, presentation or device timing",
        "size": [WIDTH, HEIGHT], "fps": args.fps, "kbps": args.bitrate,
        "frames": args.frames, "rounds": args.rounds, "direct_threads": args.threads,
        "logical_cpus": os.cpu_count(), "ffmpeg": exe,
        "ffmpeg_sha256": hashlib.sha256(Path(ffmpeg).read_bytes()).hexdigest(),
        "library_sha256": hashlib.sha256(Path(dll._name).read_bytes()).hexdigest(),
        "scenes": {s: trial(s, args, ffmpeg) for s in args.scenes},
    }
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")
    for name, scene in report["scenes"].items():
        for arm, result in scene["summary"].items():
            print(name, arm, {
                k: v["median"] for k, v in result.items() if isinstance(v, dict)
            })


if __name__ == "__main__":
    main()
