"""Measure a real viewer keydown through a synthetic, identifiable pixel change.

The test peer only paints memory. It has no connection to either real computer.
The clock stays in Chrome from keydown to a verified readback of the new marker.
It measures no OS input injection, monitor scan-out or physical display latency.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import threading
import time

from PIL import ImageDraw

from benchmarks.bench_remote_video import WIDTH, HEIGHT, desktop, quantile
from benchmarks.remote_video_lab import browser_viewer
from chimera_tp.platform import h264_stream, linux_remote_worker
from chimera_tp.platform.linux_video_stream import stream_h264
from chimera_tp.platform.remote_video import FrameWindow


# Use the actual displayed surface. Every key produces a distinct eight-bit
# marker. A still frame, unrelated repaint, or an ACK alone cannot pass.
MARKER_JS = """
  window.keySamples = [];
  const rawSend = WebSocket.prototype.send;
  WebSocket.prototype.send = function(message) {
    const row = keySamples[keySamples.length - 1];
    if (row && row.sent === undefined && typeof message !== 'string' &&
        new Uint8Array(message.buffer || message)[0] === 0x10) {
      row.sent = performance.now() - row.start;
    }
    return rawSend.call(this, message);
  };
  const rawDispatch = Object.getOwnPropertyDescriptor(WebSocket.prototype, 'onmessage');
  Object.defineProperty(WebSocket.prototype, 'onmessage', {
    ...rawDispatch,
    set(listener) {
      if (!listener) return rawDispatch.set.call(this, listener);
      return rawDispatch.set.call(this, function(e) {
        const row = keySamples[keySamples.length - 1];
        if (row && row.read === undefined && e.data instanceof ArrayBuffer &&
            [0x54, 0x48].includes(new Uint8Array(e.data)[0])) {
          row.received = performance.now() - row.start;
        }
        return listener.call(this, e);
      });
    }
  });
  window.addEventListener('keydown', e => {
    window.keySamples.push({key: e.key, start: performance.now()});
  }, true);
  const drawFrame = CanvasRenderingContext2D.prototype.drawImage;
  CanvasRenderingContext2D.prototype.drawImage = function(...args) {
    const begin = performance.now();
    const output = drawFrame.apply(this, args);
    const done = performance.now();
    const row = keySamples[keySamples.length - 1];
    if (!row || row.read !== undefined || this.canvas.id !== 'tvCanvas') return output;
    let value = 0;
    const pixels = this.getImageData(32, 48, 128, 1).data;
    for (let bit = 0; bit < 8; bit++) {
      const offset = (bit * 16 + 8) * 4;
      if (pixels[offset] > 127) value |= 1 << bit;
    }
    if (value === keySamples.length) {
      row.read = performance.now() - row.start;
      row.beginDraw = begin - row.start;
      row.drawEnd = done - row.start;
      row.value = value;
      requestAnimationFrame(() => { row.nextRaf = performance.now() - row.start; });
    }
    return output;
  };
"""


def summary(samples: list[float]) -> dict:
    return {
        "p50": round(statistics.median(samples), 1),
        "p95": quantile(samples, 0.95), "max": round(max(samples), 1),
    }


def measure(count: int, rate: float, rtt: float, hybrid: bool) -> dict:
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        raise RuntimeError("FFmpeg with libx264 is required")
    cfg = {
        "fps": 30, "max_width": 1920, "bitrate_kbps": 12000,
        "chroma444": True, "adaptive": hybrid, "copyrect": hybrid,
    }
    window = FrameWindow(adaptive=hybrid)
    stop, pli = threading.Event(), threading.Event()
    target = desktop().crop((0, 0, WIDTH, HEIGHT))
    draw = ImageDraw.Draw(target)
    sizes = []
    strings = []
    with browser_viewer(init=MARKER_JS) as (page, wire, sessions, errors):
        if "chroma444" not in wire.query:
            raise RuntimeError("use desktop Chrome with high 4:4:4 WebCodecs")

        class Source:
            mon_left = mon_top = cur_x = cur_y = 0
            mon_count = 1
            initialized = False

            def pull_frame(self, timeout_ms):
                if not timeout_ms:
                    return None
                if not self.initialized:
                    self.initialized = True
                    return WIDTH, HEIGHT, target.tobytes("raw", "BGRX")
                n = len(strings) + 1
                if n > count:
                    stop.set()
                    return None
                key = chr(97 + (n - 1) % 26)
                # Playwright input is restricted to the local, unsigned test page.
                page.keyboard.press(key)
                _, packet = wire.wait(0x10, 3)
                command = json.loads(packet[1:])
                if command.get("op") != "type_text" or command.get("text") != key:
                    raise AssertionError("viewer key did not reach the test peer intact")
                time.sleep(rtt / 2000)
                strings.append(key)
                draw.rectangle((24, 32, 506, 67), fill=(28, 38, 42))
                for bit in range(8):
                    left = 32 + 16 * bit
                    color = "white" if n & (1 << bit) else "black"
                    draw.rectangle((left, 40, left + 15, 55), fill=color)
                draw.text((178, 40), "".join(strings[-38:]), fill=(255, 175, 42))
                return WIDTH, HEIGHT, target.tobytes("raw", "BGRX")

        def emit(packet):
            seq = int.from_bytes(packet[2:4], "big")
            if strings:
                sizes.append(len(packet))
                time.sleep(rtt / 2000 + len(packet) * 8 / (rate * 1_000_000))
            wire.send(packet)
            wire.ack(seq, 6)
            assert window.acknowledge(seq)
            if not strings:
                # Exclude page initialization, first keyframe, and autofocus.
                page.wait_for_timeout(250)
            else:
                idx = len(strings) - 1
                page.wait_for_function(
                    "i => keySamples[i]?.nextRaf !== undefined", arg=idx, timeout=2500,
                )
                # Spaced typing. Do not queue the next event behind a stalled key.
                page.wait_for_timeout(24)
            return True

        stream_h264(
            Source(), stop, window, cfg, pli, [None], emit, ff,
            linux_remote_worker._build_h264_ffmpeg_cmd,
        )
        samples = page.evaluate("window.keySamples")
        if errors or not sessions.empty() or len(samples) != count or len(sizes) != count:
            raise AssertionError((errors, len(samples), len(sizes)))
        if any(row["key"] != strings[i] or row.get("value") != i + 1 for i, row in enumerate(samples)):
            raise AssertionError("stale or incorrect pixel marker")
        stages = ("sent", "received", "beginDraw", "drawEnd", "read")
        if any(any(field not in row for field in stages) for row in samples):
            raise AssertionError("not all presentation stages observed")
        worst = max(samples, key=lambda s: s["read"])
        return {
            "browser": page.context.browser.version, "verified_keys": len(samples),
            "hybrid": hybrid, "resolution": [WIDTH, HEIGHT], "mbps": rate, "rtt_ms": rtt,
            "keydown_to_draw_ms": summary([s["drawEnd"] for s in samples]),
            "keydown_to_pixel_ms": summary([s["read"] for s in samples]),
            "after_first_key_pixel_ms": summary([s["read"] for s in samples[1:]]),
            "keydown_to_next_raf_ms": summary([s["nextRaf"] for s in samples]),
            "mean_update_bytes": round(statistics.mean(sizes)), "max_update_bytes": max(sizes),
            "errors": len(errors),
            "slowest_key_index": worst["value"],
            "slowest_key_cumulative_ms": {stage: round(worst[stage], 1) for stage in stages},
            "stage_p95_ms": {
                stage: quantile(
                    [s[stage] - (s[stages[i - 1]] if i else 0) for s in samples], 0.95,
                )
                for i, stage in enumerate(stages)
            },
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--mbps", type=float, nargs="+", default=[3, 15.8])
    parser.add_argument("--rtt-ms", type=float, default=8)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if not 2 <= args.count <= 255 or not 0 <= args.rtt_ms <= 500 or not all(0.5 <= v <= 1000 for v in args.mbps):
        parser.error("use 2 to 255 keys, RTT 0 to 500 ms and 0.5 to 1000 Mb/s")
    results = []
    for rate in args.mbps:
        for hybrid in (False, True):
            result = measure(args.count, rate, args.rtt_ms, hybrid)
            results.append(result)
            print(json.dumps(result), flush=True)
    if args.json:
        with args.json.open("x", encoding="utf-8") as output:
            json.dump(results, output, indent=2)


if __name__ == "__main__":
    main()
