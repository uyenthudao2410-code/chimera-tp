"""Compare WS desktop delivery over a reproducible, rate-limited loopback link.

Run python -m benchmarks.bench_remote_video --seconds 8 --mbps 3 15.8
Dependencies: Pillow, Playwright, Chrome/Chromium with WebCodecs, FFmpeg with libx264.
No live screens, input, clipboard, accounts or deployed services are involved.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import queue
import statistics
import struct
import threading
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

from benchmarks.remote_variable_link import VariableLink, VideoClip
from benchmarks.remote_video_lab import browser_viewer
from chimera_tp.platform import h264_stream, linux_remote_worker
from chimera_tp.platform.linux_video_stream import stream_h264
from chimera_tp.platform.remote_video import FrameWindow

WIDTH, HEIGHT = 1366, 768


def desktop() -> Image.Image:
    """Text, colored single-pixel strokes, alternating backgrounds and a scrolling ruler."""
    canvas = Image.new("RGB", (WIDTH, HEIGHT * 3), (23, 27, 37))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("consola.ttf", 15)
    except OSError:
        try:
            font = ImageFont.truetype("DejaVuSansMono.ttf", 15)
        except OSError:
            font = ImageFont.load_default()
    colors = ["#8de1ff", "#ee8f94", "#e7ebef", "#eac078", "#64d5b4"]
    for row in range(canvas.height // 20):
        y = row * 20
        if row % 2:
            draw.rectangle((0, y, WIDTH, y + 19), fill=(31, 38, 50))
        for col in range(3):
            value = row * 421 + col * 83
            text = f"{row:04}  buffer[{value:05}] = render(0x{value:04x})   # layer {col}"
            draw.text((8 + 428 * col, y + 1), text, font=font, fill=colors[(row + col) % 5])
    for x in range(1290, 1330):
        draw.line((x, 0, x, canvas.height), fill="red" if x % 2 else "blue")
    return canvas


def snapshot(page) -> Image.Image:
    data = page.evaluate("""() => {
      const gl = document.getElementById('tvGlCanvas');
      const cv = gl.classList.contains('hidden') ? document.getElementById('tvCanvas') : gl;
      return cv.toDataURL('image/png').split(',')[1];
    }""")
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")


def compare(source: Image.Image, result: Image.Image) -> float | None:
    if result.size != source.size:
        result = result.resize(source.size, Image.Resampling.BILINEAR)
    diff = ImageChops.difference(source, result)
    mse = sum(ImageStat.Stat(diff).sum2) / (3 * WIDTH * HEIGHT)
    return round(10 * math.log10(255**2 / mse), 2) if mse else None


def quantile(items: list[float], q: float) -> float:
    return round(sorted(items)[math.ceil(q * len(items)) - 1], 1)


class ScrollingDesktop:
    mon_left = mon_top = cur_x = cur_y = 0
    mon_count = 1

    def __init__(
        self, stop: threading.Event, seconds: float, workload: str, settle: bool, clip: VideoClip | None = None,
    ):
        self.clip = clip
        self.stop = stop
        self.seconds = seconds
        self.workload = workload
        self.settle = settle
        self.doc = desktop()
        self.frame = self.doc.crop((0, 0, WIDTH, HEIGHT))
        self.started = self.grabbed = 0.0
        self.index = -1

    def pull_frame(self, timeout_ms):
        if not self.started:
            self.started = time.perf_counter()
        now = time.perf_counter()
        if now - self.started >= self.seconds:
            if self.settle and now - self.started < self.seconds + 5:
                self.stop.wait(timeout_ms / 1000)
                return None
            self.stop.set()
            return None
        # Wait only to the next 30 Hz source tick, not a whole frame period
        # after the previous encode. Elapsed ticks are coalesced like an appsink.
        index = max(0, int((now - self.started) * 30))
        if index <= self.index and timeout_ms:
            due = self.started + (self.index + 1) / 30
            self.stop.wait(max(0, min(timeout_ms / 1000, due - now)))
            index = int((time.perf_counter() - self.started) * 30)
        if index <= self.index or index >= 30 * self.seconds:
            return None
        self.grabbed = self.started + index / 30
        self.index = index
        offset = 0 if self.clip else (index * 19) % (2 * HEIGHT)
        self.frame = self.doc.crop((0, offset, WIDTH, HEIGHT + offset))
        if self.clip:
            self.clip.draw(index, self.frame)
        elif self.workload == "pan":
            # A single editor panning on both axes.
            self.frame = ImageChops.offset(self.frame, index * 11, 0)
        elif self.workload == "split":
            # Two independently moving views. No one displacement can explain
            # the whole surface. This exercises sustained inter-frame encoding.
            other = (2 * HEIGHT - 13 * index) % (2 * HEIGHT)
            right = self.doc.crop((WIDTH // 2, other, WIDTH, other + HEIGHT))
            self.frame.paste(right, (WIDTH // 2, 0))
        return WIDTH, HEIGHT, self.frame.tobytes("raw", "BGRX")


def measure(
    mbps: float, seconds: float, delay_ms: float, adaptive: bool, *,
    copies: bool = True, workload: str = "scroll", settle: bool = True, variable: bool = False,
) -> dict:
    ffmpeg = h264_stream.find_ffmpeg_exe()
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required")
    stop, pli = threading.Event(), threading.Event()
    link = VariableLink() if variable else None
    if link:
        seconds, settle = link.duration, False
    clip = VideoClip(ffmpeg) if workload == "video" else None
    source = ScrollingDesktop(stop, seconds, workload, adaptive and copies and settle, clip)
    window = FrameWindow(adaptive=adaptive)
    cfg = dict(
        max_width=1920, fps=30, bitrate_kbps=12000, chroma444=True, adaptive=adaptive,
        copyrect=adaptive and copies,
    )
    packets: queue.Queue = queue.Queue()
    issued: dict[int, tuple[float, bool, bool]] = {}
    delivery, steady, sizes, levels, errors = [], [], [], [], []
    first = peak = 0
    tx_count = copy_count = 0
    active_render = last_emitted = None
    last_motion_ack = idle_completed = snapshot_ms = 0.0
    idle_bytes = idle_packets = video_keys = 0
    certified = False
    with browser_viewer() as (page, wire, _, js_errors):
        if wire.query.get("codec") != ["h264"]:
            raise RuntimeError("select a Chrome build with H.264 WebCodecs")

        def send(packet):
            nonlocal peak, tx_count, first, copy_count, active_render, last_emitted
            nonlocal idle_bytes, idle_packets, snapshot_ms, video_keys, certified
            seq = int.from_bytes(packet[2:4], "big")
            repaint = bool(packet[0] == 0x54 and packet[1] & 0x40 and packet[1] & 0x19)
            issued[seq] = (source.grabbed, repaint, not packet[1] & 8)
            if repaint:
                if active_render is None:
                    # The server drained outstanding video credits. Save the
                    # last moving image before the idle repaint is delivered.
                    t0 = time.perf_counter()
                    active_render = snapshot(page)
                    snapshot_ms = (time.perf_counter() - t0) * 1000
                idle_bytes += len(packet)
                idle_packets += 1
            else:
                last_emitted = source.frame
                certified = bool(packet[0] == 0x54 and packet[1] & 0x80)
                source.settle = adaptive and copies and settle and not certified
                if packet[0] == 0x48 and packet[1] & 1:
                    video_keys += 1
            peak = max(peak, window.in_flight)
            tx_count += 1
            if packet[0] == 0x54 and packet[1] & 0x20:
                copy_count += 1
            if not levels or levels[-1] != window.level:
                levels.append(window.level)
            if seq == 1:
                # Exclude Chrome setup and initial keyframe from the scroll interval.
                wire.send(packet)
                first = round((wire.ack(seq, 8) - source.started) * 1000, 1)
                window.acknowledge(seq)
                time.sleep(0.25)
                source.started = time.perf_counter()
            else:
                if not repaint:
                    sizes.append(len(packet))
                    if link:
                        link.submitted(seq, source.grabbed - source.started, packet)
                packets.put((seq, packet))
            return True

        def transport():
            try:
                while True:
                    item = packets.get(timeout=10)
                    if item is None:
                        break
                    seq, packet = item
                    # Serialize packets at the chosen application rate. Simulated delay
                    # is added on the ACK path separately so it can overlap the next send.
                    if link:
                        link.deliver(source.started, len(packet))
                    else:
                        time.sleep(len(packet) * 8 / (mbps * 1_000_000))
                    wire.send(packet)
            except Exception as exc:
                errors.append(repr(exc))
                stop.set()

        def acknowledge():
            nonlocal last_motion_ack, idle_completed
            try:
                while not stop.is_set() or window.in_flight:
                    try:
                        when, data = wire.wait(0x14, 0.25)
                    except queue.Empty:
                        if stop.is_set() and time.perf_counter() - source.started > seconds + 5:
                            raise TimeoutError("no final ACK")
                        continue
                    seq = struct.unpack(">BH", data)[1]
                    sampled, repaint, last = issued[seq]
                    if not repaint:
                        last_motion_ack = when
                        delivery.append((when - sampled) * 1000)
                        if link:
                            link.displayed(seq, delivery[-1])
                        if sampled >= source.started + seconds / 2:
                            steady.append(delivery[-1])
                    elif last:
                        idle_completed = when
                        stop.set()
                    time.sleep(max(0, when + delay_ms / 1000 - time.perf_counter()))
                    if not window.acknowledge(seq):
                        raise AssertionError(f"unexpected ACK {seq}")
            except Exception as exc:
                errors.append(repr(exc))
                stop.set()

        thread = threading.Thread(target=transport, daemon=True)
        reader = threading.Thread(target=acknowledge, daemon=True)
        thread.start()
        # Start the independent ACK reader after handling the synchronous warm-up.
        def emit(packet):
            ok = send(packet)
            if tx_count == 1:
                reader.start()
            return ok

        try:
            stream_h264(
                source, stop, window, cfg, pli, [None], emit, ffmpeg,
                linux_remote_worker._build_h264_ffmpeg_cmd,
            )
        finally:
            stop.set()
            packets.put(None)
            thread.join(timeout=8)
            if reader.ident is not None:
                reader.join(timeout=8)
        elapsed = max(seconds, last_motion_ack - source.started)
        if errors or not delivery or window.in_flight or thread.is_alive() or reader.is_alive():
            raise RuntimeError((errors, window.in_flight, len(delivery)))
        # Verify the final pixels, independently of the ACK and reported network RTT.
        assert last_emitted is not None
        rendered = snapshot(page)
        motion = active_render or rendered
        psnr = compare(last_emitted, motion)
        exact = last_emitted.size == rendered.size and last_emitted.tobytes() == rendered.tobytes()
        if js_errors or ((idle_completed or certified) and not exact) or (psnr is not None and psnr < 10):
            raise AssertionError((js_errors, psnr, exact))
        idle_ms = (idle_completed - source.started - seconds) * 1000 if idle_completed else None
        return {
            "mbps": None if link else mbps, "ack_extra_ms": delay_ms, "adaptive": adaptive, "workload": workload,
            **({"link": link.report()} if link else {}),
            **({"clip_sha256": clip.digest} if clip else {}),
            "first_local_ms": first, "seconds": round(elapsed, 2), "wire_frames": len(sizes),
            "render_acks": len(delivery), "draw_fps": round(len(delivery) / elapsed, 1),
            "copy_packets": copy_count, "copy_enabled": cfg["copyrect"],
            "payload_mbps": round(sum(sizes) * 8 / elapsed / 1e6, 2), "peak_outstanding": peak,
            "sample_to_ack_ms": {
                "p50": round(statistics.median(delivery), 1), "p95": quantile(delivery, 0.95),
                "max": round(max(delivery), 1),
            },
            "second_half_ms": {
                "samples": len(steady), "p50": round(statistics.median(steady), 1),
                "p95": quantile(steady, 0.95), "max": round(max(steady), 1),
            } if steady else None,
            "levels": levels, "video_keys": video_keys, "motion_size": motion.size,
            "motion_rgb_psnr_db": psnr,
            "motion_rgb_exact": motion.size == last_emitted.size and motion.tobytes() == last_emitted.tobytes(),
            "final_size": rendered.size, "final_rgb_exact": exact,
            "motion_exact_by_coverage": certified,
            "idle": {
                "requested": source.settle, "packets": idle_packets, "bytes": idle_bytes,
                "complete_ms": round(idle_ms, 1) if idle_ms is not None else None,
                "included_snapshot_ms": round(snapshot_ms, 1),
            },
            "browser": page.context.browser.version, "source_sha256": hashlib.sha256(source.doc.tobytes()).hexdigest(),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=8)
    parser.add_argument("--mbps", type=float, nargs="+", default=[3.0, 15.8])
    parser.add_argument("--delay-ms", type=float, default=8)
    parser.add_argument("--no-copy", action="store_true", help="Test ACK-based adaptation in isolation")
    parser.add_argument("--workload", nargs="+", choices=("scroll", "pan", "split", "video"), default=["scroll"])
    parser.add_argument(
        "--variable", action="store_true",
        help="44 s link at 15.8, then 3, pause 450 ms, 3 and 15.8 Mbps. Overrides --seconds, --mbps, --no-settle.",
    )
    parser.add_argument("--no-settle", action="store_true", help="End immediately after motion")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if not 2 <= args.seconds <= 300 or not 0 <= args.delay_ms <= 500 or not all(0.5 <= v <= 1000 for v in args.mbps):
        parser.error("use 2-300 seconds, 0-500 ms ACK delay and 0.5-1000 Mbps")
    rows = []
    for workload in args.workload:
        for rate in ([15.8] if args.variable else args.mbps):
            for adaptive in (False, True):
                result = measure(
                    rate, args.seconds, args.delay_ms, adaptive, copies=not args.no_copy,
                    workload=workload, settle=not args.no_settle, variable=args.variable,
                )
                print(json.dumps(result), flush=True)
                rows.append(result)
    if args.json:
        with args.json.open("x", encoding="utf-8") as fp:
            json.dump(rows, fp, indent=2)


if __name__ == "__main__":
    main()
