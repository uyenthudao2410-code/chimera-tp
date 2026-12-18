"""Private Android/desktop test origin, with no desktop backend or network peer."""
from __future__ import annotations

from contextlib import contextmanager
import json
import queue
import secrets
import struct
import threading
import time
from urllib.parse import parse_qs, urlsplit

from chimera_tp.platform.remote_mobile_ui import render_remote_html
from chimera_tp.platform.remote_tiles import encode_tile_packet

from .remote_touch_lab import INIT, FORMATS, commands, still
from .display_transport import browser_server
from .remote_video_lab import make_handler


OBSERVER = r"""
(() => {
  if (location.hostname !== '127.0.0.1') throw Error('loopback only');
  const ticket = new URLSearchParams(location.search).get('ticket');
  const events = [];
  const failures = [];
  let frame = 0;
  let queued = false;
  const geometry = el => {
    if (!el || !el.offsetHeight) return null;
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
    return [r.x, r.y, r.width, r.height, !!hit && el.contains(hit)];
  };
  // Sample only callbacks the viewer already requested. A background
  // animation loop would change the contact timing being investigated.
  const raf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = callback => {
    if (callback.name !== 'physicsFrame') return raf(callback);
    return raf(timestamp => {
      events.push([performance.now(), 'physics', timestamp]);
      callback(timestamp);
    });
  };
  document.addEventListener('touchend', event => {
    if (event.changedTouches.length !== 1) return;
    const t = event.changedTouches[0];
    events.push([performance.now(), 'lift', event.timeStamp, t.clientX, t.clientY]);
  }, {capture:true, passive:true});
  for (const type of ['compositionstart','compositionupdate','compositionend','input']) {
    document.addEventListener(type, event => {
      if (event.target?.id === 'tvKeyInp') {
        events.push([performance.now(), type, event.isTrusted, !!event.isComposing]);
      }
    }, {capture:true, passive:true});
  }
  function patchRGB() {
    const probe = document.createElement('canvas');
    probe.width = probe.height = 1;
    const ctx = probe.getContext('2d', {willReadFrequently:true});
    ctx.drawImage(document.getElementById('tvCanvas'), 520, 365, 1, 1, 0, 0, 1, 1);
    return Array.from(ctx.getImageData(0, 0, 1, 1).data).slice(0,3);
  }
  const Native = window.WebSocket;
  window.WebSocket = class extends Native {
    constructor(url, ...args) {
      const u = new URL(url, location.href);
      if (u.host !== location.host || u.pathname !== '/remote/ws') throw Error('unexpected socket');
      u.searchParams.set('ticket', ticket);
      super(u, ...args);
      this.addEventListener('message', e => {
        if (!(e.data instanceof ArrayBuffer)) return;
        const view = new DataView(e.data);
        if (view.byteLength === 1 && view.getUint8(0) === 0xfa) {
          e.stopImmediatePropagation();
          const controls = {};
          for (const name of ['tvStage','tvFloatBar','tvMouseCapsule','btnCapScrollMode',
                             'btnFloatZoom','btnCapKey','tvKeyInp','btnTvDrawerClose',
                             'btnFloatFull','tvContextBar','btnLiveFull','btnFloatMode','tvKeyDrawer']) {
            controls[name] = geometry(document.getElementById(name));
          }
          const stats = window.__chimeraWSStats || {};
          const report = {
            width: innerWidth, height: innerHeight, dpr: devicePixelRatio,
            viewport: [visualViewport?.width, visualViewport?.height, visualViewport?.scale],
            state: labTouch.visual(), controls, input: document.getElementById('liveInputMode').value,
            scroll: document.getElementById('btnCapScrollMode').getAttribute('aria-pressed'),
            events: labTouch.snapshot(), response: events.splice(0), failures: failures.splice(0),
            errors: stats.errors, dropped: stats.dropped, frame, agent: navigator.userAgent,
            rgb: patchRGB(), keyboardFocus: document.activeElement?.id === 'tvKeyInp',
            toolbarOffset: document.getElementById('tvContextBar').scrollLeft
          };
          fetch('/observe', {method:'POST', headers:{'X-Lab':ticket},
                             body:JSON.stringify(report)}).catch(() => failures.push('observe'));
          return;
        }
        if (view.byteLength >= 22 && view.getUint8(0) === 0x54) {
          events.push([performance.now(), 'receive', view.getUint16(2)]);
        }
      });
    }
    send(data) {
      if (data instanceof ArrayBuffer && data.byteLength === 3 && new Uint8Array(data)[0] === 0x14) {
        frame = new DataView(data).getUint16(1);
        events.push([performance.now(), 'ack', frame]);
        if (!queued) {
          queued = true;
          requestAnimationFrame(() => {
            queued = false;
            events.push([performance.now(), 'raf', frame]);
          });
        }
      }
      if (data instanceof ArrayBuffer && new Uint8Array(data)[0] === 0x10) {
        events.push([performance.now(), 'keyboard']);
      }
      return super.send(data);
    }
  };
  window.addEventListener('error', e => failures.push((e.message || 'error').slice(0,120)));
  window.addEventListener('unhandledrejection', () => failures.push('promise'));
})();
"""


def instrument(html):
    """Use the same first-use defaults as a new touch session."""
    setup = INIT.replace("__MODE__", "touch").replace("__CAPSULE__", "1")
    setup += """
      localStorage.removeItem('ch_tv_mode');
      localStorage.removeItem('ch_tv_finger_scroll');
      localStorage.setItem('ch_tv_clipsync','0');
      localStorage.setItem('ch_tv_local_cur','1');
      localStorage.setItem('ch_tv_crystal1x','0');
      window.RTCPeerConnection = undefined;
    """
    if html.count(b"</head>") != 1:
        raise ValueError("expected a document with one head")
    return html.replace(b"</head>", b"<script>" + (setup + OBSERVER).encode() + b"</script></head>")


def fixed_key_action(raw: bytes) -> str:
    """Match only the offline keyboard's three known outputs. Never record typed content."""
    if not raw or raw[0] != 0x10 or len(raw) > 256:
        raise ValueError("unexpected keyboard packet")
    message = json.loads(raw[1:])
    for action, count, content in (("commit", 0, "Tiếng Việt"), ("suffix", 0, "!"),
                                   ("backspace", 1, "")):
        if message == dict(op="type_text", backspaces=count, text=content, press_enter=False):
            return action
    raise ValueError("unexpected keyboard action")


class Fixture:
    """Collect real input bytes and acknowledge them with a changing test patch.

    The echo is a local round trip. It excludes GNOME, the network to svhome
    and scanout. No command is forwarded to a real pointer or keyboard.
    """

    def __init__(self, *, keyboard=False):
        self.keyboard = keyboard
        self.ticket = secrets.token_hex(16)
        self.reports = queue.Queue(maxsize=2)
        self.sessions = queue.Queue(maxsize=2)
        self.snapshots = queue.Queue(maxsize=2)
        self.errors = []
        self.stop = threading.Event()
        self.origin = ""
        self.wire = None
        self.seq = 1
        self.ack = 0
        self.pending = False
        self.inputs = 0
        self.worker = None

    def document(self):
        return instrument(render_remote_html(default_peer="fixture", peers=["fixture"]))

    def handler(self):
        lab = self
        html = self.document()

        class Handler(make_handler(self.sessions, html)):
            def do_GET(self):
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                if self.headers.get("Host") != lab.origin[7:]:
                    return self.send_error(403)
                if url.path in ("/remote", "/remote/ws"):
                    if query.get("ticket") != [lab.ticket] or query.get("peer") != ["fixture"]:
                        return self.send_error(403)
                    if url.path == "/remote/ws" and self.headers.get("Origin") != lab.origin:
                        return self.send_error(403)
                return super().do_GET()

            def refuse_report(self):
                # Closing over unread POST data can turn the 403 into a TCP
                # reset on Windows. Discard only a bounded body, without
                # parsing, enqueuing or logging anything from that origin.
                self.close_connection = True
                deadline = time.monotonic() + 0.2
                try:
                    remaining = min(256 * 1024, int(self.headers.get("Content-Length", "0")))
                    while remaining > 0:
                        timeout = deadline - time.monotonic()
                        if timeout <= 0:
                            break
                        self.connection.settimeout(timeout)
                        block = self.rfile.read1(min(16384, remaining))
                        if not block:
                            break
                        remaining -= len(block)
                except (OSError, ValueError):
                    pass
                self.connection.settimeout(1.0)
                self.send_error(403)

            def do_POST(self):
                if self.path.startswith("/remote/input"):
                    lab.errors.append("unexpected HTTP input")
                if self.path != "/observe":
                    return super().do_POST()
                if (self.headers.get("Origin") != lab.origin or self.headers.get("X-Lab") != lab.ticket
                        or self.headers.get("Host") != lab.origin[7:]):
                    return self.refuse_report()
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 256 * 1024:
                        raise ValueError("report too large")
                    lab.reports.put_nowait(json.loads(self.rfile.read(size)))
                except (ValueError, queue.Full):
                    return self.send_error(400)
                return self.reply(b'{"ok":true}', "application/json")

        return Handler

    def connect(self, timeout=15):
        self.wire = wire = self.sessions.get(timeout=timeout)
        self.tile = wire.query.get("codec") == ["tile"]
        if wire.query.get("axis") != ["1"] or not (
            (self.tile and wire.query.get("surface") == ["1"]) or
            (not self.tile and wire.query.get("tiles420") == ["1"] and wire.query.get("switch") == ["1"])
        ):
            raise ValueError("Android did not negotiate the touch profile")
        wire.send(bytes([0x56, 1, int(self.tile), 0, 0]))
        wire.send(b"\x57\x01\x01")
        image = bytearray(still())
        if not self.tile:
            image[1] = 0xc7
        wire.send(bytes(image))
        wire.ack(1, timeout)
        self.ack = 1
        self.worker = threading.Thread(target=self._loop, daemon=True)
        self.worker.start()

    def _echo(self):
        from chimera_tp.platform.remote_damage import small_png
        # Probe event-to-draw delay without the cost of screen capture.
        # Every response carries a different, visible RGB value.
        self.seq += 1
        width, height = 156, 24
        pixels = bytes((117, 180, self.inputs % 256, 255)) * width * height
        tile = small_png(pixels, width * 4, (0, 0, width, height))
        self.wire.send(encode_tile_packet(
            seq=self.seq, flags=6 if self.tile else 0xc6, full_w=1366, full_h=768,
            mon_left=0, mon_top=0, mon_w=1366, mon_h=768, cur_x=683, cur_y=384,
            mon_count=1, tiles=[(515, 360, width, height, tile)],
        ))
        self.pending = False

    def _loop(self):
        batch, keys = [], []
        try:
            while not self.stop.is_set():
                try:
                    _, raw = self.wire.inbox.get(timeout=.1)
                except queue.Empty:
                    continue
                if raw[0] in FORMATS:
                    batch.append(struct.unpack(FORMATS[raw[0]], raw))
                    self.inputs += 1
                    self.pending = True
                elif raw[0] == 0x10:
                    if not self.keyboard:
                        raise ValueError("unexpected keyboard input")
                    keys.append(fixed_key_action(raw))
                    self.inputs += 1
                    self.pending = True
                elif raw == b"\xf9":
                    self.snapshots.put_nowait((batch, keys))
                    batch, keys = [], []
                elif raw[0] == 0x14:
                    ack = struct.unpack(">BH", raw)[1]
                    if not self.ack < ack <= self.seq:
                        raise ValueError("invalid acknowledgement")
                    self.ack = ack
                elif raw[0] in (0x15, 0x18):
                    raise ValueError("unexpected refresh or mode switch")
                if self.pending and self.seq - self.ack < 2:
                    self._echo()
        except Exception as exc:
            self.errors.append(str(exc))

    def observe(self, timeout=5):
        self.wire.send(b"\xfa")
        result = self.reports.get(timeout=timeout)
        packets, keys = self.snapshots.get(timeout=timeout)
        if len(keys) != sum(e[1] == "keyboard" for e in result["response"]):
            raise ValueError("keyboard event count does not match receiver")
        result["key_actions"] = keys
        if packets != [p for _, p in commands(result["events"])]:
            raise ValueError("Android and receiver disagree about input packets")
        if result["frame"] != self.ack or self.ack != self.seq or self.pending:
            raise ValueError("unsettled output")
        if self.inputs and result["rgb"] != [self.inputs % 256, 180, 117]:
            raise ValueError("last acknowledged RGB patch differs from Android canvas")
        if (self.errors or result["failures"] or result["errors"] or result["dropped"]
                or not self.sessions.empty() or self.wire.closed.is_set()):
            raise ValueError(f"unexpected session error {self.errors} {result['failures']}")
        return result

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(1)


@contextmanager
def serve(*, keyboard=False, fixture=None):
    lab = fixture if fixture is not None else Fixture(keyboard=keyboard)
    with browser_server(lab.handler()) as server:
        lab.port = server.server_port
        lab.origin = f"http://127.0.0.1:{lab.port}"
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            yield lab
        finally:
            lab.close()
            server.shutdown()
            thread.join(timeout=1)
