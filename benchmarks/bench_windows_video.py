"""Opt-in local Windows capture smoke test through the actual WebSocket handler.

Uses a private socket pair. Only ACK and close go back to the capture host.
With --chrome, render in an isolated headless Chrome via the loopback fixture.
No persistence of desktop pixels and no control, input or clipboard forwarding.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import select
import socket
import struct
import threading
import time
from types import SimpleNamespace

from chimera_tp.platform import remote_ws


def run(mode: str, *, isolated: bool | None, chrome: bool, monitor: int) -> dict:
    import psutil

    if os.name != "nt":
        raise RuntimeError("Windows capture requires an interactive Windows session")
    env = "CHIMERA_WS_CAPTURE_WORKER"
    before = os.environ.get(env)
    host_policy = isolated is None
    if host_policy:
        from chimera_tp.platform.windows_video_worker import isolate_capture

        isolated = isolate_capture()
    process = psutil.Process()
    errors = []
    client, server = socket.socketpair()
    stop = threading.Event()
    lock = threading.Lock()
    tile = mode == "tile"
    qs = {
        "codec": ["tile" if tile else "h264"], "monitor": [str(monitor)],
        "w": ["960" if mode == "scaled" else "1920"], "fps": ["30"], "br": ["12000"],
        "cursor": ["0"], "adaptive": ["1"], "copyrect": ["1"],
        "lossless": ["1" if tile else "0"], "chroma444": ["1" if mode == "444" else "0"],
    }
    handler = SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})

    def serve():
        try:
            remote_ws.serve_local_ws(handler, qs)
        except Exception as exc:
            errors.append(repr(exc))
        finally:
            server.close()

    thread = threading.Thread(target=serve, name="lab-local-ws", daemon=True)
    watchdog = threading.Timer(18, stop.set)
    if chrome:
        from benchmarks.remote_video_lab import browser_viewer

        browser = browser_viewer(init="window.VideoDecoder = undefined;" if tile else "")
    else:
        browser = nullcontext()
    try:
        with browser as view:
            client.settimeout(0.5)
            if not host_policy:
                os.environ[env] = "1" if isolated else "0"
            rss = process.memory_info().rss
            start = time.perf_counter()
            thread.start()
            watchdog.start()
            headers = bytearray()
            while not headers.endswith(b"\r\n\r\n") and len(headers) < 4096:
                n = remote_ws._recv_exact(client, 1, stop)
                if not n:
                    raise ConnectionError("missing handshake")
                headers.extend(n)
            if not headers.startswith(b"HTTP/1.1 101"):
                raise ConnectionError("upgrade failed")
            first = first_visible = 0.0
            count = total = peak_child = refinements = videos = 0
            dimensions = None
            completed = idle_committed = False
            while not stop.is_set():
                if not tile and first_visible:
                    # The hardware encoder emits no video while a surface is
                    # static. An isolated 4:4:4 session can send PNG bands then.
                    if time.perf_counter() - start > first_visible + 5 or not select.select([client], [], [], 1.2)[0]:
                        completed = bool(videos)
                        break
                frame = remote_ws.ws_recv_frame(client, stop_event=stop)
                if not frame:
                    break
                opcode, data = frame
                if opcode != 2 or not data or data[0] not in (0x48, 0x54):
                    continue
                now = time.perf_counter()
                if not first:
                    first = now - start
                hybrid = data[0] == 0x54 and bool(data[1] & 0x40)
                if hybrid:
                    if not isolated or mode != "444" or not videos:
                        raise AssertionError("unexpected hybrid repaint")
                    refinements += 1
                    idle_committed = not bool(data[1] & 8)
                elif data[0] != (0x54 if tile else 0x48):
                    raise AssertionError(("unexpected in-session fallback", data[0], data[1]))
                elif data[0] == 0x48:
                    videos += 1
                count += 1
                total += len(data)
                dimensions = struct.unpack_from(">HH", data, 4 if data[0] == 0x54 else 8)
                if not all(dimensions):
                    raise AssertionError("invalid frame geometry")
                seq = int.from_bytes(data[2:4], "big")
                if view:
                    page, wire, sessions, page_errors = view
                    wire.send(data)
                    wire.ack(seq, timeout=6)
                remote_ws.ws_send_frame(client, 2, b"\x14" + data[2:4], lock)
                if not first_visible and (not tile or not data[1] & 8):
                    first_visible = time.perf_counter() - start
                if isolated:
                    for child in process.children():
                        try:
                            if child.name().lower().startswith("python"):
                                peak_child = max(peak_child, child.memory_info().peak_wset)
                        except psutil.NoSuchProcess:
                            pass
                if (tile and first_visible) or videos >= 5 or idle_committed:
                    completed = True
                    break
            if not completed:
                raise AssertionError(("capture timed out or closed", errors, count))
            remote_ws.ws_send_frame(client, 8, b"", lock)
            thread.join(timeout=5)
            if thread.is_alive() or errors:
                raise AssertionError((thread.is_alive(), errors))
            if isolated and not peak_child:
                raise AssertionError("Windows capture worker was not observed")
            result = {
                "mode": mode, "isolated": isolated, "host_policy": host_policy,
                "chrome": chrome, "size": dimensions,
                "packets": count, "bytes": total, "first_packet_ms": round(first * 1000, 1),
                "video_packets": videos, "hybrid_packets": refinements, "idle_committed": idle_committed,
                "first_complete_ack_ms": round(first_visible * 1000, 1),
                "parent_start_mib": round(rss / 2**20, 2),
                "parent_peak_mib": round(process.memory_info().peak_wset / 2**20, 2),
                "capture_child_peak_mib": round(peak_child / 2**20, 2) if isolated else None,
            }
            if view:
                page.wait_for_function("window.__chimeraWSStats?.drawn > 0")
                if idle_committed:
                    page.wait_for_function("window.__chimeraWSStats?.codec === 'PNG 1:1'")
                stats = page.evaluate("window.__chimeraWSStats")
                if (stats["width"], stats["height"]) != dimensions:
                    raise AssertionError(("viewer geometry", dimensions, stats["width"], stats["height"]))
                if page_errors or not sessions.empty() or stats["errors"]:
                    raise AssertionError(("Chrome playback failed", page_errors, stats["errors"]))
                result["codec"] = stats["codec"]
                result["browser"] = page.context.browser.version
            return result
    finally:
        stop.set()
        watchdog.cancel()
        client.close()
        if thread.ident is not None:
            thread.join(timeout=5)
        else:
            server.close()
        if before is None:
            os.environ.pop(env, None)
        else:
            os.environ[env] = before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-local", action="store_true", required=True)
    parser.add_argument("--mode", choices=("tile", "444", "scaled"), required=True)
    parser.add_argument("--monitor", type=int, default=1)
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--isolated", action="store_true", help="Force a separate capture process")
    policy.add_argument("--host-policy", action="store_true", help="Use the same decision as the running host")
    parser.add_argument("--chrome", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    result = run(
        args.mode, isolated=None if args.host_policy else args.isolated,
        chrome=args.chrome, monitor=args.monitor,
    )
    print(json.dumps(result))
    if args.json:
        with args.json.open("x", encoding="utf-8") as fp:
            json.dump(result, fp, indent=2)


if __name__ == "__main__":
    main()
