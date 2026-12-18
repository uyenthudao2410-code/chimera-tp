"""Loopback-only WebSocket test peer. No desktop, clipboard, or input access."""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import queue
import socket
import struct
import threading
import time
from typing import Iterator
from urllib.parse import urlsplit, parse_qs

from chimera_tp.platform import remote_ws, remote_mobile_ui


from .display_transport import browser_server


class Wire:
    def __init__(self, sock: socket.socket, url: str):
        self.socket = sock
        self.query = parse_qs(urlsplit(url).query)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.closing = threading.Event()
        self.inbox: queue.Queue[tuple[float, bytes]] = queue.Queue()

    def send(self, packet: bytes) -> None:
        if not remote_ws.ws_send_frame(self.socket, 2, packet, self.lock, self.closed):
            raise ConnectionError("viewer closed")

    def wait(self, tag: int, timeout: float = 4) -> tuple[float, bytes]:
        deadline = time.perf_counter() + timeout
        while True:
            when, data = self.inbox.get(timeout=max(0, deadline - time.perf_counter()))
            if data and data[0] == tag:
                return when, data

    def ack(self, seq: int, timeout: float = 4) -> float:
        when, data = self.wait(0x14, timeout)
        assert data == struct.pack(">BH", 0x14, seq), (seq, data)
        return when

    def close(self, code: int, reason: str) -> None:
        """Deliver one close frame and let the reader drain the peer's reply."""
        packet = struct.pack(">H", code) + reason.encode("utf-8")
        if len(packet) > 125:
            raise ValueError("oversized close reason")
        self.closing.set()
        if not remote_ws.ws_send_frame(self.socket, 8, packet, self.lock):
            raise ConnectionError("close frame failed")

    def read(self) -> None:
        try:
            while not self.closed.is_set():
                packet = remote_ws.ws_recv_frame(self.socket, stop_event=self.closed)
                if packet is None:
                    break
                opcode, data = packet
                if opcode == 8:
                    if not self.closing.is_set():
                        remote_ws.ws_send_frame(self.socket, 8, b"", self.lock)
                    break
                if self.closing.is_set():
                    continue
                if opcode == 9:
                    remote_ws.ws_send_frame(self.socket, 10, data, self.lock)
                elif opcode == 2 and data:
                    if data[0] == 0x12:
                        self.send(b"\x13" + data[1:9])
                    elif data == b"\xf9":
                        # Private FIFO barrier for touch measurements. Only
                        # handled by this loopback fixture, never by a host.
                        self.inbox.put((time.perf_counter(), data))
                    elif data[0] in (0x01, 0x02, 0x03, 0x04, 0x05, 0x10, 0x11, 0x14, 0x15, 0x18):
                        # In-memory events for the synthetic desktop only. The
                        # test peer never dispatches commands to the host OS.
                        self.inbox.put((time.perf_counter(), data))
        except OSError:
            pass
        finally:
            self.closed.set()


def make_handler(sessions: queue.Queue[Wire], html: bytes):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data: bytes, mime: str):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def do_POST(self):
            self.reply(b'{"ok":false}', "application/json")

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/remote":
                self.reply(html, "text/html;charset=utf-8")
            elif path == "/remote/ws" and self.headers.get("Sec-WebSocket-Key"):
                self.close_connection = True
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                # WebKit rejects an HTTP/1.0 WebSocket upgrade. The production
                # handler already uses 1.1. Do not parse HTTP after the stream.
                self.protocol_version = "HTTP/1.1"
                self.close_connection = True
                self.send_response_only(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                key = self.headers["Sec-WebSocket-Key"]
                self.send_header("Sec-WebSocket-Accept", remote_ws.ws_accept_key(key))
                self.end_headers()
                self.wfile.flush()
                wire = Wire(self.connection, self.path)
                sessions.put(wire)
                wire.read()
            else:
                self.reply(b'{"ok":false}', "application/json")

    return Handler


# Instrument only the isolated test document. Leave the actual VideoDecoder,
# renderer, protocol and native WebSocket in the production page intact.
INIT = r"""
  window.RTCPeerConnection = undefined;
  localStorage.setItem('ch_tv_clipsync', '0');
  localStorage.setItem('ch_tv_crystal1x', '0');
  localStorage.setItem('ch_tv_local_cur', '1');
  window.labLog = [];
  const draw = (proto, name, canvas) => {
    const original = proto[name];
    proto[name] = function(...args) {
      const result = original.apply(this, args);
      if (this.canvas.id === canvas) labLog.push(['draw', performance.now(), canvas]);
      return result;
    };
  };
  draw(CanvasRenderingContext2D.prototype, 'drawImage', 'tvCanvas');
  if (window.WebGL2RenderingContext) draw(WebGL2RenderingContext.prototype, 'drawArrays', 'tvGlCanvas');
  const originalSend = WebSocket.prototype.send;
  WebSocket.prototype.send = function(data) {
    if (data instanceof ArrayBuffer && data.byteLength === 3 && new Uint8Array(data)[0] === 20) {
      labLog.push(['ack', performance.now(), new DataView(data).getUint16(1)]);
    }
    return originalSend.call(this, data);
  };
  window.labPixels = () => {
    const gl = document.getElementById('tvGlCanvas');
    const src = gl.classList.contains('hidden') ? document.getElementById('tvCanvas') : gl;
    const copy = document.createElement('canvas');
    copy.width = src.width;
    copy.height = src.height;
    const ctx = copy.getContext('2d', {willReadFrequently: true});
    ctx.drawImage(src, 0, 0);
    return ctx.getImageData(0, 0, src.width, src.height).data;
  };
"""


@contextmanager
def browser_viewer(
    *, html: bytes | None = None, init: str = "", size: tuple[int, int] = (1366, 768),
    mobile: bool = False, video_lab: bool | None = None, engine: str = "chromium",
) -> Iterator[tuple]:
    from playwright.sync_api import sync_playwright

    if engine not in ("chromium", "webkit"):
        raise ValueError("unknown synthetic browser")
    sessions: queue.Queue[Wire] = queue.Queue()
    if html is None:
        html = remote_mobile_ui.render_remote_html(default_peer="fixture", peers=["fixture"])
    handler = make_handler(sessions, html)
    with browser_server(handler) as server, sync_playwright() as pw:
        chrome = os.getenv("CHIMERA_LAB_CHROME")
        if not chrome and os.name == "nt":
            path = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            if path.is_file():
                chrome = str(path)
        if engine == "webkit":
            browser = pw.webkit.launch(headless=True)
        else:
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            page = browser.new_page(
                viewport={"width": size[0], "height": size[1]}, is_mobile=mobile, has_touch=mobile,
                service_workers="block",
            )
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(INIT + "\n" + init)
            # Most cases exercise the ordinary URL. Explicit arms preserve
            # coverage for bookmarked lab links and the legacy fallback.
            suffix = {None: "", True: "&video=lab", False: "&video=legacy"}[video_lab]
            # WebKit's cold document load can exceed five seconds on a
            # busy host. Allow only bootstrap the same deadline as the live
            # check. Wire, gesture and presentation deadlines stay unchanged.
            page.goto(f"http://127.0.0.1:{server.server_port}/remote?tab=live&peer=fixture{suffix}",
                      timeout=15000)
            try:
                wire = sessions.get(timeout=5)
            except queue.Empty:
                page.wait_for_timeout(10)
                raise AssertionError(f"viewer did not open a WebSocket: {errors}") from None
            yield page, wire, sessions, errors
        finally:
            browser.close()
            server.shutdown()
            thread.join(timeout=1)
