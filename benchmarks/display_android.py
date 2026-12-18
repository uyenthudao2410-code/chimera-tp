"""Android WebView observer for a single isolated GTK guest.

The HTML and the guest WebSocket have separate loopback ports with
per-session tickets. No browser debugging port or Android JS bridge.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import json
import queue
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from chimera_tp.platform.remote_mobile_ui import render_remote_html

from .display_clients import INIT
from .display_transport import browser_server


OBSERVER = r"""
(() => {
  'use strict';
  const ticket = new URLSearchParams(location.search).get('ticket');
  const failures = [];
  const positions = [];
  const packets = [];
  const headers = {'X-Lab': ticket};
  pair.annotateDraws();
  // Keep input, receive, draw acknowledgement and marker times on the
  // same WebView clock. The control arm omits one optional query field.
  window.WebSocket = class extends window.WebSocket {
    constructor(address, ...args) {
      const url = new URL(address);
      if ('__REPAIR_ATLAS__' === '0') url.searchParams.delete('atlas');
      super(url.href, ...args);
      this.addEventListener('message', e => {
        if (!(e.data instanceof ArrayBuffer) || e.data.byteLength < 4) return;
        const v = new DataView(e.data);
        const tag = v.getUint8(0);
        if (tag === 0x54 || tag === 0x48) {
          packets.push([pair.clock(), 'receive', v.getUint16(2), tag, v.getUint8(1), v.byteLength]);
        }
      });
    }
    send(data) {
      if (data instanceof ArrayBuffer && data.byteLength === 3) {
        const v = new DataView(data);
        if (v.getUint8(0) === 0x14) packets.push([pair.clock(), 'ack', v.getUint16(1)]);
      }
      return super.send(data);
    }
  };
  for (const kind of ['touchstart', 'touchend', 'touchcancel']) {
    document.addEventListener(kind, ev => {
      const t = ev.changedTouches[0];
      if (t) positions.push([kind, t.clientX, t.clientY, ev.isTrusted]);
    }, {capture:true, passive:true});
  }
  window.addEventListener('error', e => failures.push((e.message || 'error').slice(0, 95)));
  window.addEventListener('unhandledrejection', () => failures.push('promise'));
  const view = () => {
    const stage = document.getElementById('tvStage').getBoundingClientRect();
    const x = stage.left + stage.width/2, y = stage.top + stage.height/2;
    const unobstructed = [-32, 0, 32].every(dx => [-48, 0, 48].every(dy =>
      !!document.elementFromPoint(x+dx, y+dy)?.closest('#tvZoomLayer')));
    return {
      width: innerWidth, height: innerHeight,
      viewport: [visualViewport.width, visualViewport.height, visualViewport.scale],
      dpr: devicePixelRatio, agent: navigator.userAgent,
      unobstructed, stage: [stage.left, stage.top, stage.width, stage.height],
      direct: document.getElementById('liveInputMode').value === 'touch',
      scroll: document.getElementById('btnCapScrollMode').getAttribute('aria-pressed')
    };
  };
  async function collect() {
    while (true) {
      const response = await fetch('/next', {headers, cache:'no-store'});
      if (!response.ok) return;
      const task = await response.text();
      if (task === 'close') return;
      if (task === 'wait') continue;
      if (task !== 'poll' && task !== 'picture') throw Error('unexpected observation');
      const report = {
        events:pair.collect(), stats:pair.stats(), view:view(), positions:positions.splice(0),
        packets:packets.splice(0),
        errors:failures.splice(0), image:task === 'picture' ? pair.snapshot() : null
      };
      const done = await fetch('/snapshot', {method:'POST', headers, body:JSON.stringify(report)});
      if (!done.ok) return;
    }
  }
  window.addEventListener('DOMContentLoaded', () => collect().catch(() => failures.push('report')));
})();
"""


def document(channel, *, atlas=True):
    if not channel.touch or channel.protocol != "web":
        raise ValueError("requires an isolated web touch channel")
    script = INIT.replace("__CHANNEL_NONCE__", channel.nonce).replace("__CHANNEL_PORT__", str(channel.port))
    script = script.replace("__POLL_MS__", "4").replace("__AVC_ONLY__", "0").replace("__WEB_INPUT__", "touch")
    html = render_remote_html(default_peer="fixture", peers=["fixture"])
    if html.count(b"</head>") != 1:
        raise ValueError("unexpected document structure")
    observer = OBSERVER.replace("__REPAIR_ATLAS__", "1" if atlas else "0")
    return html.replace(b"</head>", b"<script>" + (script + observer).encode() + b"</script></head>")


class Observer:
    def __init__(self, channel, *, atlas=True):
        self.channel = channel
        self.atlas = atlas
        self.packets = []
        self.ticket = secrets.token_hex(16)
        self.requests = queue.Queue(maxsize=2)
        self.reports = queue.Queue(maxsize=2)
        self.events = []
        self.positions = []
        self.errors = []
        self.stats = {}
        self.view = None

    def handler(self):
        observer = self
        page = document(self.channel, atlas=self.atlas)

        class Document(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, data, mime="text/plain"):
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorized(self):
                return (self.headers.get("Host") == observer.host
                        and self.headers.get("X-Lab") == observer.ticket)

            def do_GET(self):
                url = urlsplit(self.path)
                if (url.path == "/remote" and self.headers.get("Host") == observer.host
                        and parse_qs(url.query) == {"tab": ["live"], "peer": ["fixture"],
                                                    "video": ["lab"], "ticket": [observer.ticket]}):
                    return self.reply(page, "text/html;charset=utf-8")
                if self.path != "/next" or not self.authorized():
                    return self.send_error(403)
                try:
                    item = observer.requests.get(timeout=3)
                except queue.Empty:
                    item = b"wait"
                try:
                    self.reply(item)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_POST(self):
                if (self.path != "/snapshot" or not self.authorized()
                        or self.headers.get("Origin") != "http://" + observer.host):
                    return self.send_error(403)
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 6 * 1024 * 1024:
                        raise ValueError("invalid snapshot size")
                    observer.reports.put_nowait(json.loads(self.rfile.read(size)))
                except (ValueError, queue.Full):
                    return self.send_error(400)
                return self.reply(b"ok")

        return Document

    def active(self):
        proc = self.channel.proc
        if not self.channel.touch or not proc or proc.poll() is not None:
            raise RuntimeError("private GTK channel stopped")

    def poll(self, *, image=False):
        self.active()
        self.requests.put_nowait(b"picture" if image else b"poll")
        try:
            rec = self.reports.get(timeout=8)
        except queue.Empty as exc:
            raise TimeoutError("no WebView observations") from exc
        self.events.extend(rec["events"])
        self.positions.extend(rec["positions"])
        self.packets.extend(rec["packets"])
        self.errors.extend(rec["errors"])
        self.stats = rec["stats"]
        if self.errors or any(e[1] == "disconnect" for e in self.events):
            raise RuntimeError("Android page error or disconnect")
        if self.view is not None and rec["view"] != self.view:
            raise ValueError("viewport changed during measurement")
        if image:
            self.view = rec["view"]
            return base64.b64decode(rec["image"], validate=True)

    def wait_marker(self, code):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.poll()
            frames = [e for e in self.events if e[1] == "frame"]
            if frames and frames[-1][2] == code:
                return
            time.sleep(.07)
        raise TimeoutError("no Android marker " + hex(code))

    def connect(self):
        self.wait_marker(0xa000)
        time.sleep(.55)


@contextmanager
def observe_android(channel, device, *, wide, atlas=True):
    lab = Observer(channel, atlas=atlas)
    with browser_server(lab.handler()) as server:
        lab.port = server.server_port
        lab.host = f"127.0.0.1:{lab.port}"
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            with device.forward_loopback(channel.port), device.connect(lab, wide=wide):
                yield lab
        finally:
            try:
                lab.requests.put_nowait(b"close")
            except queue.Full:
                pass
            server.shutdown()
            thread.join(timeout=1)
