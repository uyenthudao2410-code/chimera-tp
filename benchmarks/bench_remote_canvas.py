"""Compare Canvas2D options or desktop compositing effects in real Chrome.

Drive both viewers from exactly the same prepared PNG or AVC stream. Do not
read a single canvas pixel until all ACKs have arrived. Include first paint
and the first second of drawing. No interaction with a physical desktop.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
from statistics import median
import struct
import time

import psutil

from chimera_tp.platform import h264_stream, linux_remote_worker, remote_mobile_ui
from chimera_tp.platform.linux_video_stream import RawVideoEncoder
from chimera_tp.platform.remote_tiles import encode_tile_packet
from .bench_remote_video import WIDTH, HEIGHT, desktop, snapshot, compare
from .display_analysis import dist
from .remote_video_lab import browser_viewer

INIT = r"""
  const originalContext = HTMLCanvasElement.prototype.getContext;
  const canvasMode = "__MODE__";
  window.canvasOptions = null;
  HTMLCanvasElement.prototype.getContext = function(name, options, ...args) {
    if (this.id !== 'tvCanvas' || name !== '2d') {
      return originalContext.call(this, name, options, ...args);
    }
    const requested = {...options};
    if (canvasMode === 'default') delete requested.willReadFrequently;
    if (canvasMode === 'readback') requested.willReadFrequently = true;
    if (canvasMode === 'low-latency') requested.desynchronized = true;
    const context = originalContext.call(this, name, requested, ...args);
    window.canvasOptions = context.getContextAttributes();
    return context;
  };
  window.canvasTasks = [];
  window.canvasTicks = [];
  requestAnimationFrame(function tick() {
    canvasTicks.push(performance.now());
    requestAnimationFrame(tick);
  });
  new PerformanceObserver(entries => {
    for (const e of entries.getEntries()) {
      canvasTasks.push([e.startTime, e.duration]);
    }
  }).observe({type: 'longtask', buffered: true});
"""


def tile(seq, image, step):
    first = seq == 1
    y = 0 if first else HEIGHT - step
    band = image if first else image.crop((0, y, WIDTH, HEIGHT))
    encoded = io.BytesIO()
    band.save(encoded, format="PNG", compress_level=1)
    parts = [] if first else [(0, 0, WIDTH, HEIGHT - step, struct.pack(">HH", 0, step))]
    parts.append((0, y, WIDTH, band.height, encoded.getvalue()))
    return encode_tile_packet(
        seq=seq, flags=0xc7 if first else 0xe6, full_w=WIDTH, full_h=HEIGHT,
        mon_left=0, mon_top=0, mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0, mon_count=1, tiles=parts,
    )


def streams(seconds, *, png_only=False):
    sheet = desktop()
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        raise RuntimeError("requires FFmpeg with libx264")
    for kind, rate, step in (("png", 60, 7), ("avc", 30, 14)):
        if png_only and kind != "png":
            continue
        packets = []
        encoder = None
        if kind == "avc":
            args = linux_remote_worker._build_h264_ffmpeg_cmd(
                ff, WIDTH, HEIGHT, WIDTH, HEIGHT, 12000, rate, chroma444=True,
            )
            encoder = RawVideoEncoder(args)
        try:
            for i in range(rate * seconds):
                y = step * i
                image = sheet.crop((0, y, WIDTH, HEIGHT + y))
                if encoder:
                    unit, key = encoder.encode(image.tobytes("raw", "BGRX"))
                    pkt = h264_stream.encode_h264_packet(
                        seq=i + 1, is_key=key, pts_ms=round(i * 1000 / rate), full_w=WIDTH, full_h=HEIGHT,
                        mon_left=0, mon_top=0, mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0, mon_count=1,
                        au_bytes=unit, adaptive_level=0,
                    )
                else:
                    pkt = tile(i + 1, image, step)
                packets.append(pkt)
        finally:
            if encoder:
                encoder.close()
        yield kind, (rate, packets, image)


def browser_cpu():
    """Only Chrome processes belonging to this isolated test driver."""
    times = {}
    for process in psutil.Process().children(recursive=True):
        try:
            if process.name().lower() not in {"chrome.exe", "chrome", "chromium", "headless_shell"}:
                continue
            t = process.cpu_times()
            times[(process.pid, process.create_time())] = t.user + t.system
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return times


AXES = {
    "readback": ("default", "readback"),
    "effects": ("decorated", "live"),
    "synchronization": ("synchronized", "low-latency"),
}


def viewer_html(mode):
    """Change only the class assignment for the decorated control."""
    html = remote_mobile_ui.render_remote_html(default_peer="fixture", peers=["fixture"])
    if mode == "decorated":
        change = b"document.body.classList.toggle('video-lab-desktop', videoLab && !isTouchDevice);"
        if html.count(change) != 1:
            raise RuntimeError("expected exactly one desktop opt-in")
        html = html.replace(change, b"")
    return html


VIEWPORTS = {"desktop": (1366, 768), "portrait": (390, 844), "landscape": (844, 390)}


def trial(mode, kind, prepared, viewport="desktop"):
    rate, packets, final = prepared
    html = viewer_html(mode)
    mobile = viewport != "desktop"
    with browser_viewer(
        html=html, init=INIT.replace("__MODE__", mode), mobile=mobile, size=VIEWPORTS[viewport],
    ) as (page, wire, sessions, errors):
        if wire.query.get("tiles420" if mobile else "desktop") != ["1"]:
            raise RuntimeError("requested display profile unavailable")
        if mobile:
            if wire.query.get("switch") != ["1"]:
                raise RuntimeError("mobile desktop requires the switch handshake")
            wire.send(bytes((0x56, 1, 0, 0, 0)))
        before = browser_cpu()
        started = issued = time.perf_counter()
        elapsed = []
        for seq, packet in enumerate(packets, 1):
            # Pace after actual submission, never catch up by bursting or
            # discarding dependent video frames after an expensive draw.
            if elapsed:
                remaining = 1 / rate - (time.perf_counter() - issued)
                if remaining > 0:
                    time.sleep(remaining)
            issued = time.perf_counter()
            wire.send(packet)
            end = wire.ack(seq, timeout=10)
            elapsed.append((end - issued) * 1000)
        after = browser_cpu()
        cpu = sum(after[p] - before[p] for p in after.keys() & before.keys())
        page.wait_for_function("() => canvasTicks.at(-1) > labLog.at(-1)[1]")
        page.wait_for_timeout(100)
        stats, options, tasks, gaps, waits, flat, first_ack = page.evaluate("""() => {
          const acks = labLog.filter(row => row[0] === 'ack');
          const t0 = acks[0][1], t1 = acks[acks.length - 1][1];
          const ticks = [t0, ...canvasTicks.filter(at => at > t0)];
          const intervals = [];
          for (let i = 1; i < ticks.length && ticks[i-1] <= t1; i++) {
            intervals.push(ticks[i] - ticks[i-1]);
          }
          const delays = acks.map(([,at]) => ticks.find(t => t > at) - at);
          const flat = document.body.classList.contains('video-lab-desktop') &&
                       getComputedStyle(document.body, '::before').display === 'none';
          return [__chimeraWSStats, canvasOptions,
                  canvasTasks.filter(([at]) => at >= t0 && at < t1).map(row => row[1]),
                  intervals, delays, flat, t0];
        }""")
        if (not stats or errors or not sessions.empty() or stats["received"] != len(packets)
                or stats["drawn"] != len(packets) or stats["errors"] or stats["dropped"]
                or stats["queue"] or stats["lastAck"] != len(packets)
                or options["willReadFrequently"] != (mode != "default")
                or (mode in AXES["synchronization"] and options["desynchronized"] != (mode == "low-latency"))
                or not gaps or len(waits) != len(packets) or None in waits
                or flat != (not mobile and mode != "decorated")):
            raise RuntimeError(f"invalid viewer state {stats} {options} {errors}")
        rendered = snapshot(page)
        psnr = compare(final, rendered)
        if (final.size != rendered.size or (kind == "png" and final.tobytes() != rendered.tobytes())
                or (psnr is not None and psnr < 20)):
            raise ValueError("image validation failed")
        return {
            "chrome": page.context.browser.version, "ack_ms": dist(elapsed),
            "opening_ms": round(elapsed[0], 2), "steady_ms": dist(elapsed[len(packets) // 2:]),
            "seconds": end - started, "fps": round(len(elapsed) / (end - started), 2),
            "chrome_cpu_s": round(cpu, 5) if before.keys() & after.keys() else None,
            "navigation_to_ack_ms": round(first_ack, 2),
            "navigation_to_next_raf_ms": round(first_ack + waits[0], 2),
            "post_first_tasks_ms": tasks, "raf_gaps_ms": dist(gaps),
            "ack_to_next_raf_ms": dist(waits), "html_sha256": sha256(html).hexdigest(),
            "final_rgb_sha256": sha256(rendered.tobytes()).hexdigest(), "psnr_db": psnr,
        }


def benchmark(rounds, seconds, axis="readback", viewport="desktop"):
    if viewport not in VIEWPORTS or (viewport != "desktop" and axis != "readback"):
        raise ValueError("mobile readback test requires a portrait or landscape viewport")
    if not 2 <= rounds <= 16 or rounds % 2 or not 1 <= seconds <= 3:
        raise ValueError("use 2-16 even rounds and 1-3 seconds")
    report = {}
    versions = set()
    # Mobile AVC uses a separate WebGL surface. Exercise the affected
    # Canvas2D path without sampling rendered pixels during timed playback.
    for kind, prepared in streams(seconds, png_only=viewport != "desktop"):
        rate, packets, source = prepared
        runs = {name: [] for name in AXES[axis]}
        for turn in range(rounds):
            for mode in (list(runs) if not turn % 2 else reversed(runs)):
                row = trial(mode, kind, prepared, viewport)
                runs[mode].append(row)
                versions.add(row["chrome"])
        if len({r["final_rgb_sha256"] for rows in runs.values() for r in rows}) != 1:
            raise RuntimeError("different decoded RGB")
        summary = {}
        for side, rows in runs.items():
            summary[side] = {
                "frames": sum(row["ack_ms"]["n"] for row in rows),
                "navigation_to_next_raf_median_ms": median(row["navigation_to_next_raf_ms"] for row in rows),
                "opening_median_ms": median(row["opening_ms"] for row in rows),
                "fps_median": median(row["fps"] for row in rows),
                "long_tasks": sum(len(row["post_first_tasks_ms"]) for row in rows),
                "max_raf_gap_median_ms": median(row["raf_gaps_ms"]["max"] for row in rows),
                "ack_to_next_raf_p95_median_ms": median(row["ack_to_next_raf_ms"]["p95"] for row in rows),
                "chrome_cpu_median_s": (median(row["chrome_cpu_s"] for row in rows)
                                        if all(r["chrome_cpu_s"] is not None for r in rows) else None),
                "median_of_runs_ms": {q: median(row["ack_ms"][q] for row in rows)
                                      for q in ("p50", "p95", "p99", "max")},
            }
        report[kind] = {
            "rate_cap": rate, "packets_sha256": sha256(b"".join(packets)).hexdigest(),
            "source_sha256": sha256(source.tobytes()).hexdigest(), "summary": summary, "runs": runs,
        }
    if len(versions) != 1:
        raise ValueError("mixed browsers")
    return {
        "schema": "chimera.canvas-backing.v2", "chrome": versions.pop(), "axis": axis,
        "conditions": {
            "viewport": viewport, "css_size": VIEWPORTS[viewport], "emulated_touch": viewport != "desktop",
            "rounds": rounds, "order": "alternating", "source_seconds": seconds, "size": [WIDTH, HEIGHT],
            "limits": [
                "Prepared loopback packets, one at a time. Includes scheduling. No physical scanout.",
                "Chrome CPU covers only child processes alive at both boundaries.",
                "rAF is the next animation callback, not evidence that pixels reached the monitor.",
                "Intervals begin at the initial ACK and include the first callback after the last ACK.",
                "The readback hint requests a canvas policy. Browser graphics implementation is not inferred.",
            ],
        },
        "cases": report,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--axis", choices=tuple(AXES), default="readback")
    parser.add_argument("--viewport", choices=tuple(VIEWPORTS), default="desktop")
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--seconds", type=int, default=2)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = benchmark(args.rounds, args.seconds, args.axis, args.viewport)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")
    for key, case in data["cases"].items():
        print(key, case["summary"])


if __name__ == "__main__":
    main()
