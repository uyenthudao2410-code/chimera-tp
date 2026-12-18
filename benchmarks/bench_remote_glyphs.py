"""Compare two embedded viewers on identical small PNG packets over loopback.

Use fresh Chrome processes and alternate which viewer runs first. The negative
control never repeats any tile. Only the embedded VideoSession code changes.
Timings include send, receipt, decode, canvas submission and the returning ACK.
"""
from __future__ import annotations

import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path
import random
import statistics
import time

from PIL import Image, ImageDraw, ImageFont, __version__ as pillow_version

from chimera_tp.platform import remote_mobile_ui, remote_video_ui
from chimera_tp.platform.remote_damage import desktop_png, small_png
from chimera_tp.platform.remote_tiles import encode_tile_packet
from .bench_remote_video import snapshot
from .display_analysis import dist
from .remote_video_lab import browser_viewer

WIDTH, HEIGHT = 640, 360
PAPER = (13, 28, 47)
SOURCE = (
    "def refresh(image, count):\n    for index in range(count):\n"
    "        value = image[index] + 1\n        update(index, value)\n"
)


def viewer_documents(baseline):
    module = ast.parse(baseline.read_text(encoding="utf-8"))
    values = [ast.literal_eval(node.value) for node in module.body if isinstance(node, ast.Assign)
              and any(isinstance(n, ast.Name) and n.id == "VIDEO_SESSION_JS" for n in node.targets)]
    if len(values) != 1 or not isinstance(values[0], str):
        raise ValueError("missing baseline viewer")
    html = remote_mobile_ui.render_remote_html(default_peer="fixture", peers=["fixture"])
    current = remote_video_ui.VIDEO_SESSION_JS.encode()
    if html.count(current) != 1:
        raise ValueError("expected one embedded viewer")
    return {"baseline": html.replace(current, values[0].encode()), "candidate": html}


def packet(seq, flags, tiles):
    return encode_tile_packet(
        seq=seq, flags=flags, full_w=WIDTH, full_h=HEIGHT, mon_left=0, mon_top=0,
        mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0, mon_count=1, tiles=tiles,
    )


def samples():
    rng = random.Random(98301)
    font = ImageFont.load_default()
    pattern = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    base = desktop_png(pattern.tobytes("raw", "BGRX"), WIDTH, HEIGHT, 12000)
    if not base:
        raise RuntimeError("failed to create initial PNG")
    seq = 0
    for kind in ("repeated", "source", "unique"):
        target = pattern.copy()
        seq += 1
        opening = packet(seq, 0xc7, base)
        emitted = []
        ids = set()
        for n in range(120):
            if kind == "unique":
                image = Image.frombytes("RGB", (14, 20), rng.randbytes(14 * 20 * 3))
            else:
                value = "a" if kind == "repeated" else SOURCE[n % len(SOURCE)]
                image = Image.new("RGB", (14, 20), PAPER)
                draw = ImageDraw.Draw(image)
                draw.text((1, 2), value.replace("\n", " "), font=font, fill=(196, 220, 255))
                draw.line((12, 1, 12, 17), fill=(58, 180, 244))
            x, y = 16 + (n % 40) * 15, 24 + (n // 40) * 25
            target.paste(image, (x, y))
            tile = small_png(image.tobytes("raw", "BGRX"), 56, (0, 0, 14, 20))
            ids.add(tile)
            seq += 1
            emitted.append(packet(seq, 0xc6, [(x, y, 14, 20, tile)]))
        if kind == "unique" and len(ids) != len(emitted):
            raise ValueError("negative control has duplicate content")
        yield kind, (opening, emitted, target.tobytes(), len(ids))


def measure(html, cases):
    instrument = """
      const originalDecode = window.createImageBitmap.bind(window);
      window.bitmapCalls = 0;
      window.createImageBitmap = (...args) => {
        window.bitmapCalls++;
        return originalDecode(...args);
      };
    """
    rows = {}
    with browser_viewer(html=html, init=instrument) as (page, wire, sessions, errors):
        chrome = page.context.browser.version
        for name, (opening, edits, expected, count) in cases.items():
            wire.send(opening)
            wire.ack(int.from_bytes(opening[2:4], "big"))
            calls = page.evaluate("bitmapCalls")
            before = page.evaluate("__chimeraWSStats.tileCacheHits || 0")
            elapsed = []
            for payload in edits:
                seq = int.from_bytes(payload[2:4], "big")
                start = time.perf_counter()
                wire.send(payload)
                elapsed.append((wire.ack(seq) - start) * 1000)
            stats = page.evaluate("__chimeraWSStats")
            reuse = stats.get("tileCacheHits", 0) - before
            decoded = page.evaluate("bitmapCalls") - calls
            if (decoded + reuse != len(edits) or decoded < count or stats["errors"] or stats["dropped"]
                    or not sessions.empty() or errors or stats["lastAck"] != seq
                    or snapshot(page).convert("RGB").tobytes() != expected):
                raise RuntimeError(f"inconsistent result for {name}")
            rows[name] = {"calls": decoded, "hits": reuse, "ack_ms": dist(elapsed)}
    return chrome, rows


def compare(baseline, rounds):
    if not 2 <= rounds <= 20 or rounds % 2:
        raise ValueError("use 2-20 even rounds")
    documents = viewer_documents(baseline)
    cases = dict(samples())
    chrome = set()
    series = {key: [] for key in documents}
    for index in range(rounds):
        for side in (list(documents) if not index % 2 else reversed(documents)):
            version, rows = measure(documents[side], cases)
            series[side].append(rows)
            chrome.add(version)
    if len(chrome) != 1:
        raise ValueError("browser changed")
    by_case = {}
    for name, (opening, edits, expected, count) in cases.items():
        item = {
            "distinct": count, "edits": len(edits),
            "wire_sha256": sha256(opening + b"".join(edits)).hexdigest(),
            "final_rgb_sha256": sha256(expected).hexdigest(),
        }
        for side, values in series.items():
            item[side] = {
                "decode_calls": sum(row[name]["calls"] for row in values),
                "cache_hits": sum(row[name]["hits"] for row in values),
                "median_of_runs_ms": {q: statistics.median(row[name]["ack_ms"][q] for row in values)
                                      for q in ("p50", "p95", "p99")},
            }
        item["lower_candidate_pairs"] = {
            q: sum(b[name]["ack_ms"][q] < a[name]["ack_ms"][q]
                   for a, b in zip(series["baseline"], series["candidate"]))
            for q in ("p50", "p95", "p99")
        }
        by_case[name] = item
    return {
        "schema": "chimera.desktop-glyphs.v1",
        "conditions": {
            "chrome": chrome.pop(), "pillow": pillow_version, "rounds": rounds,
            "order": "alternating", "frame": [WIDTH, HEIGHT], "tile": [14, 20],
            "limits": "Loopback with a synthetic sender. No remote screen, OS key input or physical scanout.",
        },
        "viewer_sha256": {
            "baseline": sha256(baseline.read_bytes()).hexdigest(),
            "candidate": sha256(Path(remote_video_ui.__file__).read_bytes()).hexdigest(),
        },
        "cases": by_case, "runs": series,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Trusted earlier remote_video_ui.py")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = compare(args.baseline, args.rounds)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, allow_nan=False)
        output.write("\n")
    print(data["conditions"])
    for key, case in data["cases"].items():
        print(key, case["baseline"], case["candidate"], case["lower_candidate_pairs"])


if __name__ == "__main__":
    main()
