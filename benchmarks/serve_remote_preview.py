"""Run the working-tree Remote viewer against an existing loopback relay.

    python -m benchmarks.serve_remote_preview --peer svhome --port 19780

Bind only to 127.0.0.1. The operator selects one configured peer at startup.
The browser cannot choose a backend or send OS input, clipboard or file data.
This is a local foreground test server, never an installed service.
"""
from __future__ import annotations

import argparse
import base64
import binascii
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socket
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from benchmarks.remote_preview_page import preview_html
from benchmarks.standby_video import PreviewDeferred, mode_status
from chimera_tp.platform import remote_mobile_ui, remote_ws


def video_request(peer: str, qs: dict[str, list[str]]) -> str:
    """Rebuild an allowlisted video request instead of passing through query data."""
    def field(key: str, default: str) -> str:
        (value,) = qs.get(key, [default])
        return value

    def number(key: str, low: int, high: int, default: int) -> int:
        return min(high, max(low, int(field(key, str(default)))))

    codec = field("codec", "h264")
    if field("peer", "") != peer or codec not in {"h264", "tile"}:
        raise ValueError("unsupported preview target or codec")
    query = {
        "peer": peer, "monitor": 1, "codec": codec, "cursor": 0,
        "w": number("w", 480, 3840, 1920), "q": number("q", 35, 94, 80),
        "fps": number("fps", 5, 60, 30), "br": number("br", 800, 24000, 12000),
    }
    for flag in (
        "lossless", "chroma444", "adaptive", "copyrect", "desktop", "switch",
        "tiles420", "columns", "repeat", "surface", "atlas", "avcinit",
    ):
        if field(flag, "") == "1":
            query[flag] = 1
    return "ws://127.0.0.1:9780/remote/ws?" + urlencode(query)


class LocalPreview(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, peer: str, port: int, *, standby=None):
        self.standby = standby
        self.peer = peer
        self.page = preview_html(peer)
        self.slots = threading.BoundedSemaphore(3)
        self.mutex = threading.Lock()
        self.counts = Counter(
            active=0, sessions=0, video=0, ack=0, blocked=0, video_written=0, video_unsent=0,
        )
        super().__init__(("127.0.0.1", port), PreviewHandler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.host
        self.route = "/remote?" + urlencode({"tab": "live", "peer": peer, "video": "lab"})

    def upstream(self, url):
        if self.standby is not None:
            return self.standby.open(url)
        return connect(
            url, compression=None, max_size=6 * 1024 * 1024, max_queue=3,
            open_timeout=8, close_timeout=1, ping_interval=None, proxy=None,
        )

    def count(self, *keys: str, delta: int = 1):
        with self.mutex:
            for key in keys:
                self.counts[key] += delta


class PreviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: LocalPreview
    timeout = 6

    def log_message(self, *_):
        # Do not record query parameters, browser input or desktop data.
        pass

    def local_request(self) -> bool:
        if self.headers.get_all("Host") != [self.server.host]:
            return False
        # A user may follow the preview link from another desktop application.
        # Only the HTML navigation can come from outside this origin.
        if (self.command == "GET" and self.headers.get("Sec-Fetch-Dest") == "document"
                and self.headers.get("Sec-Fetch-Mode") == "navigate"
                and self.headers.get("Sec-Fetch-User") == "?1"
                and urlsplit(self.path).path in {"/", "/remote", "/remote/"}):
            return True
        return (
            self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin")
            and self.headers.get("Origin", self.server.origin) == self.server.origin
        )

    def reply(self, status: int, data: bytes = b"", content_type: str = "text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "clipboard-read=(), clipboard-write=(), camera=(), microphone=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            f"connect-src 'self' ws://{self.server.host}; object-src 'none'; base-uri 'none'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; frame-ancestors 'none'; form-action 'none'",
        )
        if status == 302:
            self.send_header("Location", self.server.route)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_POST(self):
        # The real UI polls optional session/status APIs. No request is proxied.
        self.close_connection = True
        if not self.local_request():
            return self.reply(403)
        self.server.count("http_ignored")
        return self.reply(200, b'{"ok":false,"error":"view_only"}', "application/json")

    def do_GET(self):
        if not self.local_request():
            return self.reply(403)
        url = urlsplit(self.path)
        if url.path == "/health":
            with self.server.mutex:
                state = dict(self.server.counts)
            body = {"mode": "view-only", "peer": self.server.peer, "pid": os.getpid(), **state}
            if self.server.standby:
                body["standby"] = self.server.standby.epoch
            return self.reply(200, json.dumps(body).encode(), "application/json")
        if url.path == "/remote/ws":
            return self.open_video(url.query)
        if url.path in {"/", "/remote", "/remote/"}:
            if self.path != self.server.route:
                return self.reply(302)
            return self.reply(200, self.server.page, "text/html; charset=utf-8")
        if url.path == "/remote/manifest.webmanifest":
            return self.reply(200, remote_mobile_ui.render_manifest_json(), "application/manifest+json")
        if url.path == "/remote/icon.svg":
            return self.reply(200, remote_mobile_ui.render_icon_svg(), "image/svg+xml")
        if url.path == "/remote/apple-touch-icon.png":
            return self.reply(200, remote_mobile_ui.render_apple_touch_icon_png(), "image/png")
        if url.path in {"/favicon.ico", "/remote/roi"}:
            return self.reply(204)
        return self.reply(404)

    def open_video(self, query: str):
        if self.headers.get_all("Origin") != [self.server.origin]:
            return self.reply(403)
        if self.headers.get("Upgrade", "").lower() != "websocket" or self.headers.get("Sec-WebSocket-Version") != "13":
            return self.reply(400)
        key = self.headers.get("Sec-WebSocket-Key", "")
        try:
            if len(base64.b64decode(key, validate=True)) != 16:
                raise ValueError()
            upstream = video_request(self.server.peer, parse_qs(query, max_num_fields=24))
        except (ValueError, binascii.Error):
            return self.reply(400)
        if not self.server.slots.acquire(blocking=False):
            return self.reply(503)
        self.close_connection = True
        try:
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Accept", remote_ws.ws_accept_key(key))
            self.end_headers()
            self.connection.settimeout(1.0)
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self.server.upstream(upstream) as upstream_ws:
                self.server.count("sessions", "active")
                try:
                    flags = parse_qs(urlsplit(upstream).query, max_num_fields=24)
                    self.stream(upstream_ws, early_avc=remote_ws._wants_avc_config(flags))
                finally:
                    self.server.count("active", delta=-1)
        except PreviewDeferred as exc:
            self.server.count("deferred_" + exc.category)
            self.close_video(1013, exc.category)
        except (OSError, WebSocketException, EOFError):
            self.server.count("closed_transport")
            self.close_video(1011, "upstream")
        finally:
            self.server.slots.release()

    def close_video(self, code, reason="", lock=None):
        packet = code.to_bytes(2, "big") + reason.encode("ascii")
        try:
            if not remote_ws.ws_send_frame(self.connection, 8, packet, lock or threading.Lock()):
                return
            # Chrome sends a ping on open, before the upstream admission
            # check finishes. Closing both halves with unread data can turn
            # the Close frame into a TCP reset (1006 on Windows). Send a FIN
            # and discard the peer's reply locally. Never forward these bytes.
            self.connection.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + .35
            remaining = 16 * 1024
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                data = self.connection.recv(min(4096, remaining))
                if not data:
                    break
                remaining -= len(data)
        except OSError:
            pass

    def stream(self, upstream, *, early_avc=False):
        stop = threading.Event()
        lock = threading.Lock()
        sock = self.connection

        def receive():
            try:
                while not stop.is_set():
                    frame = remote_ws.ws_recv_frame(sock, max_bytes=4096, stop_event=stop)
                    if not frame or frame[0] == 8:
                        break
                    opcode, payload = frame
                    if opcode == 9:
                        remote_ws.ws_send_frame(sock, 10, payload[:125], lock)
                        continue
                    if opcode != 2 or not payload:
                        continue
                    if payload[0] == 0x14 and len(payload) == 3:
                        upstream.send(payload)
                        self.server.count("ack")
                    elif payload[0] == 0x12 and len(payload) == 9:
                        upstream.send(payload)
                        self.server.count("ping")
                    elif payload == b'\x17{"type":"enable","enabled":false}':
                        # stopLive's disable notification never leaves this process.
                        self.server.count("disabled_sync")
                    elif payload == b"\x15":
                        upstream.send(payload)
                        self.server.count("key_request")
                    elif (self.server.standby is not None and getattr(upstream, "switchable", False)
                          and payload in (b"\x18\x00", b"\x18\x01")):
                        upstream.send(payload)
                        self.server.count("mode_updates")
                    elif payload[0] == 0x11:
                        # Translate validated settings into the view-only pipe
                        # format. Legacy endpoints still require a fresh URL.
                        try:
                            cfg = json.loads(payload[1:])
                        except (ValueError, RecursionError):
                            cfg = None
                        if isinstance(cfg, dict) and cfg.get("force_full") is True and "max_width" in cfg:
                            if self.server.standby is not None and getattr(upstream, "profiles", False):
                                try:
                                    upstream.send_profile(cfg)
                                except ValueError:
                                    self.server.count("blocked")
                                else:
                                    self.server.count("profile_updates")
                                continue
                            self.server.count("renegotiate")
                            break
                    else:
                        self.server.count("blocked")
            except (WebSocketException, OSError, EOFError):
                pass
            finally:
                stop.set()

        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        finished = False
        try:
            while not stop.is_set():
                try:
                    packet = upstream.recv(timeout=0.25)
                except TimeoutError:
                    continue
                if not isinstance(packet, bytes) or not packet:
                    continue
                video = packet[0] in (0x48, 0x54)
                if early_avc and packet[0] == 0x48:
                    early_avc = False
                    # The pinned SSH connection ends at the worker. Mirror
                    # its missing WS bridge here, with the same IDR parser.
                    if self.server.standby is not None:
                        hint = remote_ws.avc_decoder_config(packet)
                        if hint:
                            if not remote_ws.ws_send_frame(sock, 2, hint, lock, stop):
                                break
                            self.server.count("avc_config")
                if video:
                    # Keep the historical upstream packet count. A client
                    # Close can race recv() before the downstream write.
                    self.server.count("video")
                elif (early_avc and self.server.standby is None and packet[:2] == b"\x58\x01"
                      and 17 <= len(packet) <= 778):
                    early_avc = False
                    self.server.count("avc_config")
                elif (self.server.standby is not None and
                      ((getattr(upstream, "switchable", False) and mode_status(packet))
                       or (getattr(upstream, "surface", False) and packet == bytes((0x56, 1, 1, 0, 0))))):
                    self.server.count("mode_status")
                elif packet[0] != 0x13 or len(packet) != 9:
                    continue
                written = remote_ws.ws_send_frame(sock, 2, packet, lock, stop)
                if video:
                    self.server.count("video_written" if written else "video_unsent")
                if not written:
                    break
            finished = True
        finally:
            stop.set()
            # On upstream failure the context manager first obtains the
            # worker's exit status. Only then can we select 1011 or 1013.
            if finished:
                self.close_video(1000, lock=lock)
            reader.join(1.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--standby", help="pinned, verified Linux standby epoch")
    parser.add_argument("--receipt", help="SHA-256 of that epoch's release manifest")
    parser.add_argument("--port", type=int, default=19780)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.peer):
        parser.error("choose one configured peer name")
    if bool(args.standby) != bool(args.receipt):
        parser.error("--standby and --receipt are required together")
    standby = None
    if args.standby:
        from benchmarks.standby_video import Standby
        standby = Standby(args.peer, args.standby, args.receipt)
    with LocalPreview(args.peer, args.port, standby=standby) as httpd:
        print(httpd.origin + httpd.route, flush=True)
        try:
            httpd.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
