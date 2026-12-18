"""Repeatable network transitions for the Chrome remote desktop benchmark.

Only synthetic test patterns are generated in memory. Timestamps in the
per-phase summary refer to the source tick that produced the displayed image.
"""
from __future__ import annotations

import hashlib
import math
import statistics
import subprocess
import time
from typing import Any

from PIL import Image


class VideoClip:
    """A moving FFmpeg test pattern inside a static editor, without external files."""

    size = (960, 540)
    frames = 30

    def __init__(self, ffmpeg: str):
        w, h = self.size
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", f"testsrc2=size={w}x{h}:rate=30", "-frames:v", str(self.frames),
            "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
        ]
        self.pixels = subprocess.run(command, timeout=12, capture_output=True, check=True).stdout
        self.stride = w * h * 3
        if len(self.pixels) != self.frames * self.stride:
            raise RuntimeError("incomplete testsrc2 clip")
        self.digest = hashlib.sha256(self.pixels).hexdigest()

    def draw(self, index: int, canvas: Image.Image) -> None:
        offset = index % self.frames * self.stride
        image = Image.frombytes("RGB", self.size, self.pixels[offset:offset + self.stride])
        canvas.paste(image, ((canvas.width - image.width) // 2, (canvas.height - image.height) // 2))


class VariableLink:
    """Serial transport model with a temporary stop and a change in link capacity.

    Delivery time integrates the piecewise rate, even if a packet spans a
    boundary. An ACK adds its own delay in the benchmark's independent reader.
    This is a TCP-like delivery pause. It does not simulate TCP retransmission.
    """

    segments = ((6.0, 15.8), (12.0, 3.0), (12.45, 0.0), (18.0, 3.0), (math.inf, 15.8))
    phases = (
        ("before", 0, 6),
        ("limited", 6, 12),
        ("pause_and_catchup", 12, 13.5),
        ("limited_steady", 13.5, 18),
        ("after", 18, 36),
        ("final", 36, 44),
    )
    duration = 44

    def __init__(self):
        self.packets: dict[int, tuple[float, int, int, int]] = {}
        self.samples: list[tuple[float, float, int]] = []
        self.levels: list[dict[str, Any]] = []

    @classmethod
    def transfer_seconds(cls, start: float, length: int) -> float:
        if start < 0 or length < 0:
            raise ValueError("negative timestamp or payload")
        now = start
        remaining = length * 8 / 1_000_000
        if not remaining:
            return 0.0
        for end, mbps in cls.segments:
            if end <= now:
                continue
            capacity = (end - now) * mbps
            if mbps and remaining <= capacity:
                return now - start + remaining / mbps
            remaining -= capacity
            now = end
        raise AssertionError("unreachable, final link must have nonzero throughput")

    def deliver(self, started: float, length: int) -> None:
        time.sleep(self.transfer_seconds(max(0.0, time.perf_counter() - started), length))

    def submitted(self, seq: int, tick: float, packet: bytes) -> None:
        if packet[0] == 0x48:
            width = int.from_bytes(packet[8:10], "big")
            level = (packet[1] >> 5) & 3
        else:
            width = int.from_bytes(packet[4:6], "big")
            level = self.levels[-1]["level"] if self.levels else 0
        self.packets[seq] = (tick, level, width, len(packet))
        if not self.levels or (level, width) != (self.levels[-1]["level"], self.levels[-1]["width"]):
            self.levels.append({"source_s": round(tick, 3), "level": level, "width": width})

    def displayed(self, seq: int, elapsed: float) -> None:
        tick, level, width, _ = self.packets[seq]
        self.samples.append((tick, elapsed, width))

    def report(self) -> dict:
        data = []
        for name, start, end in self.phases:
            visible = [(t, dt, w) for t, dt, w in self.samples if start <= t < end]
            sent = [size for t, _, _, size in self.packets.values() if start <= t < end]
            if not visible:
                data.append({"name": name, "draws": 0})
                continue
            latency = sorted(dt for _, dt, _ in visible)
            data.append({
                "name": name, "start_s": start, "end_s": end, "draws": len(visible),
                "fps": round(len(visible) / (end - start), 1),
                "offered_mbps": round(sum(sent) * 8 / (end - start) / 1_000_000, 2),
                "widths": sorted({w for _, _, w in visible}),
                "median_ms": round(statistics.median(latency), 1),
                "p95_ms": round(latency[math.ceil(0.95 * len(latency)) - 1], 1),
                "max_ms": round(max(latency), 1),
            })
        first_new = [t + dt / 1000 for t, dt, _ in self.samples if t >= 12.45]
        return {
            "segments": [{"until_s": min(end, self.duration), "mbps": rate} for end, rate in self.segments],
            "changes": self.levels,
            "fresh_after_pause_ms": round(1000 * (min(first_new) - 12.45), 1) if first_new else None,
            "phases": data,
        }
