"""Check a configured peer through the running local relay and this checkout's viewer.

Opens a short-lived viewing session. It accepts only video from the relay and
sends only frame ACKs. It never forwards input, clipboard, or configuration
messages. Results contain timing, geometry and counts, never captured pixels.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from urllib.parse import urlencode

from benchmarks.remote_video_lab import browser_viewer


def check(peer: str, codec: str, monitor: int = 1) -> dict:
    from websockets.sync.client import connect

    query = dict(
        peer=peer, codec=codec, monitor=monitor, w=1920, q=86, fps=30, br=12000,
        cursor=0, copyrect=1,
    )
    if codec == "h264":
        query.update(chroma444=1, adaptive=1)
    else:
        query.update(lossless=1)
    endpoint = "ws://127.0.0.1:9780/remote/ws?" + urlencode(query)
    init = "window.VideoDecoder = undefined;" if codec == "tile" else ""
    with browser_viewer(init=init) as (page, wire, sessions, errors):
        started = time.perf_counter()
        with connect(
            endpoint, origin="http://127.0.0.1:9780", compression=None, proxy=None,
            open_timeout=6, close_timeout=1, ping_interval=None, max_size=6 * 1024 * 1024,
        ) as ws:
            frames = total = packets = 0
            first_rx = first_complete = None
            limit = started + 12
            # Wait for a complete image, including any split PNG. A static
            # desktop may legitimately have nothing further to deliver.
            while time.perf_counter() < limit and frames < 4 and packets < 96:
                try:
                    packet = ws.recv(timeout=max(0.01, min(limit - time.perf_counter(), 1.2 if frames else 8)))
                except TimeoutError:
                    break
                if not isinstance(packet, bytes) or len(packet) < 22 or packet[0] not in (0x54, 0x48):
                    continue
                if first_rx is None:
                    first_rx = time.perf_counter() - started
                packets += 1
                total += len(packet)
                wire.send(packet)
                ack = wire.ack(int.from_bytes(packet[2:4], "big"), 6)
                ws.send(b"\x14" + packet[2:4])
                if packet[0] == 0x48 or not packet[1] & 8:
                    frames += 1
                    if first_complete is None:
                        first_complete = ack - started
                    if codec == "tile":
                        break
            status = ws.response.status_code
        if not frames or first_complete is None or first_rx is None:
            raise RuntimeError("the peer sent no complete image during the observation")
        page.wait_for_function("window.__chimeraWSStats?.drawn > 0")
        page.wait_for_timeout(1250)
        view = page.evaluate("window.__chimeraWSStats")
        if errors or not view or view["errors"] or view["drawn"] != frames or not sessions.empty():
            raise AssertionError(("viewer failed to present all images", len(errors), view, frames))
        return {
            "requested": codec, "http_upgrade": status, "browser": page.context.browser.version,
            "actual": view["codec"], "size": [view["width"], view["height"]],
            "packets": packets, "drawn": view["drawn"], "bytes": total,
            "first_packet_ms": round(first_rx * 1000, 1),
            "first_complete_ack_ms": round(first_complete * 1000, 1),
            "local_draw_p95_ms": view["drawP95Ms"], "host_level": view["level"],
            "js_errors": len(errors), "decode_errors": view["errors"],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", required=True, help="existing authorized peer name")
    parser.add_argument("--monitor", type=int, default=1)
    parser.add_argument("--codec", choices=["h264", "tile", "both"], default="both")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if not args.peer.strip() or not 1 <= args.monitor <= 255:
        parser.error("use a nonempty configured peer and monitor number from 1 to 255")
    rows = []
    for codec in (["h264", "tile"] if args.codec == "both" else [args.codec]):
        row = check(args.peer, codec, args.monitor)
        print(json.dumps(row), flush=True)
        rows.append(row)
    if args.json:
        with args.json.open("x", encoding="utf-8") as dest:
            json.dump(rows, dest, indent=2)


if __name__ == "__main__":
    main()
