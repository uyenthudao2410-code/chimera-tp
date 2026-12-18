"""Replay identical scrolls through the mobile stream across a rate reduction.

This is an encoder experiment. It injects a known controller level at capture
time, acknowledges each complete packet and never opens a desktop or socket.
No wall-clock measurement from this script represents a network delay.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import threading
from types import SimpleNamespace

from chimera_tp.platform import linux_video_stream as stream
from chimera_tp.platform.h264_stream import find_ffmpeg_exe
from chimera_tp.platform.linux_remote_worker import _build_h264_ffmpeg_cmd
from chimera_tp.platform.remote_video import FrameWindow, stream_profile

from .bench_display_pixels import replay
from .bench_display_repairs import unpack
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference


LEVELS = (0, 0, 1, 1, 1, 2, 2, 2, 1, 1, 0, 0)
STEPS = (8, 9, 11, 12, 14, 15, 16, 17, 16, 14, 13, 12)
FLAG = "CHIMERA_KEEP_PATCH_BASE"


@contextmanager
def keep_base(enabled):
    before = os.environ.get(FLAG)
    try:
        os.environ[FLAG] = "1" if enabled else "0"
        yield
    finally:
        if before is None:
            os.environ.pop(FLAG, None)
        else:
            os.environ[FLAG] = before


def rectangles(packet):
    """Read the actual serialized wire data independently of the encoder."""
    if len(packet) < 22 or packet[0] != 0x54 or not packet[21] or packet[1] not in (0xc6, 0xc7, 0xe6):
        raise ValueError("expected a complete exact image")
    cursor = 22
    parts = []
    for _ in range(packet[21]):
        if cursor + 12 > len(packet):
            raise ValueError("missing tile header")
        x, y, w, h, count = struct.unpack_from(">HHHHI", packet, cursor)
        cursor += 12
        if not count or cursor + count > len(packet):
            raise ValueError("invalid tile length")
        parts.append((x, y, w, h, packet[cursor:cursor+count]))
        cursor += count
    if cursor != len(packet):
        raise ValueError("unexpected trailing bytes")
    return unpack(parts)


def run(frames, enabled, ffmpeg):
    from PIL import Image

    stop = threading.Event()
    window = FrameWindow(adaptive=True)
    config = dict(max_width=1920, fps=60, bitrate_kbps=5500, chroma444=False,
                  tiles420=True, adaptive=True, copyrect=True, columns=True, repeat_rows=True, atlas=True)
    index = 0
    sent = []
    chain = None
    wire = sha256()
    ffmpeg_opens = []

    def pull(timeout_ms):
        nonlocal index
        if not timeout_ms:
            return None
        if index >= len(LEVELS) or index != len(sent):
            raise ValueError("a scheduled frame was not issued")
        window.level = LEVELS[index]
        index += 1
        return WIDTH, HEIGHT, frames[index-1]

    def build(executable, fw, fh, out_w, out_h, bitrate, fps, **kwargs):
        ffmpeg_opens.append([index, bitrate, fps])
        return _build_h264_ffmpeg_cmd(executable, fw, fh, out_w, out_h, bitrate, fps, **kwargs)

    def emit(packet):
        nonlocal chain
        if len(packet) < 22 or int.from_bytes(packet[2:4], "big") != index or index != len(sent) + 1:
            raise ValueError("incorrect wire sequence")
        offset = 8 if packet[0] == 0x48 else 4
        if struct.unpack_from(">HH", packet, offset) != (WIDTH, HEIGHT):
            raise ValueError("unexpected resize")
        level = LEVELS[index-1]
        profile = stream_profile(config, level)
        if packet[0] == 0x48:
            # Raw H.264 includes a non-deterministic capture timestamp.
            wire.update(packet[:4] + bytes(4) + packet[8:])
        else:
            wire.update(packet)
        if packet[0] == 0x54:
            exact = rectangles(packet)
            if packet[1] & 1:
                chain = bytes(WIDTH * HEIGHT * 4)
            elif chain is None:
                raise ValueError("lossless patch requiring an unknown base")
            if level and len(packet) > min(65536, max(4096, profile.bitrate_kbps * 150 // profile.fps)):
                raise ValueError("reduced patch exceeds the agreed budget")
            result = replay(chain, exact, WIDTH, HEIGHT)
            decoded = Image.frombytes("RGB", (WIDTH, HEIGHT), result)
            expected = Image.frombytes("RGB", (WIDTH, HEIGHT), frames[index-1], "raw", "BGRX")
            if decoded.tobytes() != expected.tobytes():
                raise ValueError(f"pixel mismatch in frame {index}")
            chain = decoded.tobytes("raw", "BGRX")
            kind = "png" if packet[1] & 1 else "edit"
        elif packet[0] == 0x48:
            kind = "key" if packet[1] & 1 else "delta"
            if (packet[1] >> 5 & 3) != level or len(packet) <= 25:
                raise ValueError("invalid adaptive AVC")
            if kind == "delta" and (not sent or sent[-1][1] not in ("key", "delta")):
                raise ValueError("orphan delta")
            chain = None
        else:
            raise ValueError("unknown wire type")
        sent.append([level, kind, len(packet)])
        if not window.acknowledge(index):
            raise ValueError("missing acknowledgement")
        if index == len(LEVELS):
            stop.set()
        return True

    session = SimpleNamespace(cur_x=0, cur_y=0, mon_left=0, mon_top=0, mon_count=1, pull_frame=pull)
    with keep_base(enabled):
        seq = stream.stream_h264(session, stop, window, config, threading.Event(), [None], emit, ffmpeg, build)
    if seq != len(LEVELS) or len(sent) != seq or sent[0][1] != "png" or window.in_flight:
        raise ValueError("incomplete stream")
    return {
        "packets": sent, "wire_without_pts_sha256": wire.hexdigest(), "ffmpeg_opens": ffmpeg_opens,
        "bytes": sum(n for _, _, n in sent), "exact_frames": sum(t in ("png", "edit") for _, t, _ in sent),
        "keyframes": sum(t == "key" for _, t, _ in sent),
    }


def benchmark():
    ffmpeg = find_ffmpeg_exe()
    if not ffmpeg:
        raise RuntimeError("requires FFmpeg with libx264")
    surfaces = make_surfaces()
    result = {}
    for mode, name in ((1, "scroll"), (2, "columns"), (3, "pan")):
        frames = [bytes(reference(surfaces, mode, pos).get_data()) for pos in STEPS]
        digest = sha256()
        for pixels in frames:
            digest.update(pixels)
        arms = {}
        for enabled in (mode % 2 == 0, mode % 2 != 0):
            arms["keep" if enabled else "restart"] = run(frames, enabled, ffmpeg)
        if arms["restart"]["packets"][0] != arms["keep"]["packets"][0]:
            raise ValueError("different starting image")
        result[name] = {"source_sha256": digest.hexdigest(), **arms}
        del frames
    return {
        "schema": 1, "scope": "Cairo desktop replay with forced adaptation and immediate ACKs",
        "stream_sha256": sha256(Path(stream.__file__).read_bytes()).hexdigest(),
        "benchmark_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "ffmpeg_sha256": sha256(Path(ffmpeg).read_bytes()).hexdigest(),
        "levels": list(LEVELS), "positions": list(STEPS), "scenes": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = benchmark()
    with args.out.open("x", encoding="utf-8") as dst:
        json.dump(result, dst, indent=2, allow_nan=False)
        dst.write("\n")
    for name, scene in result["scenes"].items():
        for arm in ("restart", "keep"):
            case = scene[arm]
            print(name, arm, case["bytes"], case["keyframes"], case["exact_frames"])


if __name__ == "__main__":
    main()
