"""Measure trusted WebKit taps on an isolated 1366x768 Wayland session.

Playwright WebKit exposes single-touch tap, not Chromium's multi-touch CDP.
These samples are reported separately from the Chrome and Microsoft pair.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from urllib.parse import parse_qs

from .bench_display_pair import observe, wait_frame
from .bench_display_touch import touch_source
from .display_analysis import dist, picture_quality
from .display_clients import WebClient
from .display_pointer import SIZES, TAPS, validate_viewer
from .display_transport import Channel, stage
from .display_swipe import scroll_format
from .run_display_matrix import digest, wait_capacity, write_json


def verify(row):
    if row["arm"] != "webkit" or row["orientation"] not in SIZES:
        raise ValueError("expected the WebKit touch fixture")
    validate_viewer(row, min_reads=1 + TAPS)
    viewer = row["observer"]["viewer"]
    if (viewer["width"] != 1366 or viewer["height"] != 768 or viewer["lastAck"] is None
            or viewer["drawn"] != viewer["received"] or viewer["drawn"] < 1 + TAPS
            or row["observer"]["captures"] < 1 + TAPS or row["observer"]["key_packets"]):
        raise ValueError("incomplete or mixed viewer observations")
    if (viewer["mode"] != "tile" or viewer["codec"] != "PNG 1:1" or viewer["dropped"]
            or viewer["queue"] or viewer["switchPending"] or viewer["repaintPending"]):
        raise ValueError("not a completed PNG stream")
    if not row["initial_quality"]["exact_rgb"] or not row["final_quality"]["exact_rgb"]:
        raise ValueError("unexpected RGB output")
    events = row["events"]
    if [e[1] for e in events[:2]] != ["start", "connected"] or events[0][0] != 0:
        raise ValueError("unexpected session start")
    axis = scroll_format(events, require_motion=False) == 5
    if axis != row.get("axis", False):
        raise ValueError("unexpected WebKit pixel protocol")
    if axis and (events[2][1] != "axis-format" or not events[1][0] <= events[2][0] <= events[3][5]):
        raise ValueError("late WebKit axis hello")
    relevant = events[3:] if axis else events[2:]
    if [e[1] for e in relevant] != ["frame"] + ["touchstart", "touchend", "pointer", "frame"] * TAPS:
        raise ValueError("missing, extra or out of order response")
    received = row["guest"]["inputs"]["pointer"]
    if len(received) != TAPS or relevant[0][2:5] != [0xa000, 1366, 768]:
        raise ValueError("unexpected guest or initial frame")
    query = parse_qs(next(e[2] for e in events if e[1] == "start").lstrip("?"))
    if (query.get("codec") != ["tile"] or query.get("peer") != ["fixture"]
            or query.get("monitor") != ["1"] or query.get("cursor") != ["0"]
            or {"desktop", "switch", "chroma444", "tiles420"}.intersection(query)
            or any(query.get(k) != ["1"] for k in ("copyrect", "lossless", "surface", "repeat", "columns"))):
        raise ValueError("missing surface capability")
    if (not all(math.isfinite(e[0]) for e in events)
            or not 0 <= events[1][0] <= relevant[0][5] <= relevant[0][0]):
        raise ValueError("invalid beginning of viewer timeline")
    prior = relevant[0][0]
    target_x, target_y = row["targets"]
    expected = (567, 799) if row["orientation"] == "portrait" else (609, 759)
    if (len(target_x) != 2 or not all(math.isfinite(v) for v in (*target_x, target_y))
            or any(abs(x - ref) > 3 for x, ref in zip(target_x, expected)) or abs(target_y - 384) > 3):
        raise ValueError("bad center")
    samples = []
    for i, gtk in enumerate(received):
        start, end, command, frame = relevant[1 + 4*i:5 + 4*i]
        x, y = command[3:5]
        if (start[2] != 1 or end[2] or command[2] != 3 or command[5]
                or frame[2:5] != [0xa001 + i, 1366, 768]
                or gtk[:2] != ["release-1", i+1] or (i and received[i-1][4] >= gtk[4])):
            raise ValueError("incorrect tap, command, release or marker")
        if (not all(math.isfinite(v) for v in (x, y, *gtk[2:5]))
                or abs(x - target_x[1 - i % 2]) > 2 or abs(y - target_y) > 2
                or abs(gtk[2] - x) > 2 or abs(gtk[3] - y) > 2):
            raise ValueError("tap position changed")
        if not prior <= start[0] <= end[0] <= command[0] <= frame[5] <= frame[0]:
            raise ValueError("inconsistent viewer timeline")
        prior = frame[0]
        samples.append({
            "release_ms": round(frame[0] - end[0], 3),
            "command_ms": round(frame[0] - command[0], 3),
            "to_packet_ms": round(frame[5] - command[0], 3),
            "decode_and_poll_ms": round(frame[0] - frame[5], 3),
        })
    return samples


def exercise(client, row):
    client.start()
    wait_frame(client, 0xa000, 0, 15)
    observe(client, .45)
    page = client.page
    center = page.evaluate("""() => {
      if (typeof VideoDecoder === 'function') throw Error('expected native WebKit tile path');
      const r = document.getElementById('tvStage').getBoundingClientRect();
      const cx = Math.round(r.left + r.width/2), cy = Math.round(r.top + r.height/2);
      for (const dx of [-32,32]) {
        if (!document.elementFromPoint(cx+dx, cy)?.closest('#tvZoomLayer'))
          throw Error('tap target obstructed');
      }
      const scale = Math.min(r.width/1366, r.height/768);
      const xs = [-32,32].map(dx => 683 + (cx+dx-r.left-r.width/2)/scale);
      return {cx, cy, targets: [xs, 384 + (cy-r.top-r.height/2)/scale]};
    }""")
    row["targets"] = center["targets"]
    first = client.snapshot()
    for i in range(TAPS):
        if not client.channel.touch or client.channel.proc.poll() is not None:
            raise RuntimeError("isolated guest has stopped")
        index = len(client.events)
        page.touchscreen.tap(center["cx"] + (-32 if i % 2 else 32), center["cy"])
        wait_frame(client, 0xa001 + i, index)
        observe(client, .062)
    observe(client, .32)
    return first, client.snapshot()


def trial(browser, peer, archive, row):
    channel = Channel(peer, archive, "web", 30, 3, touch=True, guest_start="quiet")
    client = WebClient(channel, browser, "touch", touch_size=SIZES[row["orientation"]], poll_ms=4)
    try:
        channel.start()
        try:
            first, last = exercise(client, row)
        finally:
            client.close()
    finally:
        channel.close()
        row.update(events=client.events, errors=client.errors, observer=client.stats, guest=channel.metadata,
                   rx=channel.rx, tx=channel.tx, exit_code=channel.proc.returncode if channel.proc else None,
                   admission=[s for s in channel.messages if s.startswith(("admission", "capacity", "deferred"))])
    row["initial_quality"] = picture_quality(first, channel.reference)
    row["final_quality"] = picture_quality(last, channel.final_reference, full=True)
    row["samples"] = verify(row)


def sources():
    return {**touch_source(), "benchmarks/bench_display_webkit.py": digest(__file__)}


def run(args):
    from playwright.sync_api import sync_playwright

    args.out.mkdir(parents=True, exist_ok=False)
    before = sources()
    wait_capacity(args.peer, args.admission_timeout)
    archive = stage(args.peer, native=args.native, codec=args.codec)
    with sync_playwright() as player:
        browser = player.webkit.launch(headless=True)
        try:
            meta = dict(schema="chimera.mobile-webkit.v1", browser=browser.version,
                        scope="Trusted WebKit touchend and WS dispatch to canvas marker. "
                              "Private GTK, SSH TCP, native 1366x768, 4 ms polling. No physical device.",
                        bundle_sha256=Path(archive).stem, peer=args.peer, sources=before,
                        rounds=args.rounds, taps=TAPS)
            write_json(args.out / "manifest.json", meta)
            rows = []
            for turn in range(args.rounds):
                for name in list(SIZES)[::(-1 if turn % 2 else 1)]:
                    status = wait_capacity(args.peer, args.admission_timeout)
                    if sources() != before:
                        raise RuntimeError("sources changed")
                    row = dict(arm="webkit", orientation=name, turn=turn+1, ok=False, axis=True,
                               at=datetime.now(timezone.utc).isoformat(), capacity=status)
                    try:
                        trial(browser, args.peer, archive, row)
                        if sources() != before:
                            raise RuntimeError("sources changed")
                        row["ok"] = True
                    except Exception as exc:
                        row["failure"] = f"{type(exc).__name__}: {str(exc)[:420]}"
                        raise
                    finally:
                        write_json(args.out / f"{turn+1:03d}-{name}.json", row)
                    rows.append(row)
                    print(turn+1, name, dist([s["release_ms"] for s in row["samples"]]), flush=True)
        finally:
            browser.close()
    samples = [r for row in rows for r in verify(row)]
    summary = {k: dist([r[k] for r in samples]) for k in samples[0]}
    for row in rows:
        viewer = row["observer"]["viewer"]
        row["rgb_patches"] = viewer.get("rgbPatches", 0)
        row["cached_patches"] = viewer.get("tileCacheHits", 0)
        row["exact_rgb"] = row["initial_quality"]["exact_rgb"] and row["final_quality"]["exact_rgb"]
    raw = {p.name: digest(p) for p in sorted(args.out.glob("[0-9]*.json"))}
    fields = ("at", "orientation", "turn", "rx", "tx", "samples", "rgb_patches", "cached_patches", "exact_rgb")
    report = dict(**meta, records=len(rows), summary=summary, raw_sha256=raw,
                  trials=[{k: row[k] for k in fields} for row in rows])
    write_json(args.out / "complete.json", report)
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", default="svhome")
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--codec", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--admission-timeout", type=int, default=900)
    parser.add_argument("--rounds", choices=range(1, 6), type=int, default=2)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
