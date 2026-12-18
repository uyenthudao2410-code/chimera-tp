"""Two visual observers for isolated, synthetic sessions only.

The controllers exchange no keyboard events with the local OS. Each observer
timestamps its own protocol input and the first valid rendered marker using a
single client-side monotonic clock. Neither observer measures hardware scanout.
"""
from __future__ import annotations

import base64
import contextlib
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

from chimera_tp.platform.remote_mobile_ui import render_remote_html

from .display_transport import browser_server


INIT = r"""
(() => {
  if (location.hostname !== '127.0.0.1') throw Error('loopback only');
  localStorage.setItem('ch_tv_clipsync', '0');
  localStorage.setItem('ch_tv_crystal1x', '0');
  localStorage.setItem('ch_tv_local_cur', '1');
  const original = window.WebSocket;
  const pixels = document.createElement('canvas');
  pixels.width = 256;
  pixels.height = 32;
  const ctx = pixels.getContext('2d', { willReadFrequently: true });
  const events = [];
  const keyPackets = [];
  // Pair replies by the echoed timestamp in this synthetic browser only.
  // Persist times relative to connection start and lengths, never payloads.
  const probeLog = [];
  const outstanding = new Map();
  const useKeyboard = '__WEB_INPUT__' === 'keyboard';
  const useTouch = '__WEB_INPUT__' === 'touch';
  if (useTouch) {
    // Exercise the first-use touch profile. Preserve trusted browser
    // dispatch for taps, scroll, interruption and pinch in this profile.
    localStorage.removeItem('ch_tv_mode');
    localStorage.removeItem('ch_tv_finger_scroll');
    localStorage.setItem('ch_tv_haptic', '0');
    localStorage.setItem('ch_tv_retina', '0');
    localStorage.setItem('ch_tv_capsule', '1');
    for (const kind of ['touchstart', 'touchmove', 'touchend', 'touchcancel']) {
      document.addEventListener(kind, event => {
        if (!event.isTrusted || !socket || last === -1) throw Error('untrusted or premature test touch');
        events.push([now(), kind, event.touches.length, event.timeStamp - started]);
      }, {capture: true, passive: true});
    }
  }
  const now = () => performance.now() - started;
  let last = -1, started = 0, socket = null;
  let axisProtocol = false, imageSeen = false, mobileSwitch = false;
  let reads = 0, invalid = 0, cost = 0, captures = 0;
  // The pre-connection canvas is blank. A draw acknowledgement is the
  // earliest signal that there is an actual marker worth sampling.
  let dirty = false, earliest = null;
  let includeDrawSequence = false;
  const readStarts = [];
  const surface = () => {
    const gl = document.getElementById('tvGlCanvas');
    return gl && !gl.classList.contains('hidden') ? gl : document.getElementById('tvCanvas');
  };
  function read() {
    if (!dirty || !socket) return;
    const src = surface();
    if (!src || !src.width || !src.height) return;
    dirty = false;
    const begin = now();
    ctx.drawImage(src, 32 * src.width / 1366, 32 * src.height / 768,
      256 * src.width / 1366, 32 * src.height / 768, 0, 0, 256, 32);
    const data = ctx.getImageData(0, 0, 256, 32).data;
    let code = 0;
    for (let bit = 0; bit < 16; bit++) {
      const x = 8 + bit * 16;
      const a = data[4 * (8 * 256 + x) + 1];
      const b = data[4 * (24 * 256 + x) + 1];
      if (a > 173 && b < 82) code |= 1 << bit;
      else if (!(a < 82 && b > 173)) { code = -1; break; }
    }
    reads++;
    cost += now() - begin;
    if ((code & 0xf000) !== 0xa000 && (code & 0xfc00) !== 0xb000) { invalid++; return; }
    if (last === -1 && code !== 0xa000) return;
    if (code !== last) {
      const observation = [now(), 'frame', code, src.width, src.height, earliest];
      // Android additionally checks every ACK on this short session.
      // A poll can span two draws. Keep the exact ACK count at readback
      // even when performance.now() rounds both to the same timestamp.
      if (includeDrawSequence) {
        observation.push(captures);
        readStarts.push([captures, begin]);
      }
      events.push(observation);
      last = code;
      earliest = null;
    }
  }
  const pollMs = Number('__POLL_MS__');
  if (![4, 8, 12].includes(pollMs)) throw Error('unsupported marker interval');
  setInterval(read, pollMs);
  window.addEventListener('keydown', e => {
    if (!useKeyboard || !e.isTrusted || !/^[asdvfr]$/.test(e.key) || e.repeat) return;
    if (!socket || socket.readyState !== 1 || last === -1) throw Error('guest not ready');
    earliest = null;
    events.push([now(), 'key', e.key, 'keydown']);
  }, true);
  window.WebSocket = class extends original {
    constructor(address, ...args) {
      const url = new URL(address);
      if (url.host !== location.host || url.pathname !== '/remote/ws' || socket)
        throw Error('unexpected benchmark route');
      started = performance.now();
      url.port = '__CHANNEL_PORT__';
      if (useTouch && '__AVC_ONLY__' === '1') url.searchParams.delete('tiles420');
      super(url.href + '&trial=__CHANNEL_NONCE__', ...args);
      socket = this;
      events.push([0, 'start', url.search]);
      this.addEventListener('open', () => events.push([now(), 'connected']));
      this.addEventListener('message', e => {
        if (!(e.data instanceof ArrayBuffer)) return;
        const tag = new Uint8Array(e.data)[0];
        if (useKeyboard && tag === 0x13) {
          if (e.data.byteLength !== 9) throw Error('invalid ping reply size');
          const stamp = new DataView(e.data).getFloat64(1, false);
          const entry = outstanding.get(stamp);
          if (!entry) throw Error('unsolicited or duplicate ping reply');
          entry[2] = now();
          outstanding.delete(stamp);
        }
        if (useTouch && tag === 0x56 && !imageSeen && e.data.byteLength === 5) {
          // The mobile viewer may have to drain an AVC decoder that retains
          // two images. Only a pre-image video hello authorizes that request.
          const hello = new DataView(e.data);
          if (hello.getUint8(1) === 1 && hello.getUint8(2) === 0 && hello.getUint16(3) === 0 &&
              url.searchParams.get('peer') === 'fixture' && url.searchParams.get('codec') === 'h264' &&
              url.searchParams.get('switch') === '1' && url.searchParams.get('tiles420') === '1') {
            mobileSwitch = true;
          }
        }
        if (tag === 0x48 || tag === 0x54) imageSeen = true;
        if (useTouch && tag === 0x57) {
          const bits = new Uint8Array(e.data);
          if (url.searchParams.get('axis') !== '1' || bits.length !== 3 || bits[1] !== 1 ||
              bits[2] !== 1 || axisProtocol || last !== -1)
            throw Error('invalid scroll negotiation');
          axisProtocol = true;
          events.push([now(), 'axis-format', bits[1], bits[2]]);
        }
        if ((tag === 0x48 || tag === 0x54) && earliest === null) earliest = now();
      });
      this.addEventListener('close', () => events.push([now(), 'disconnect']));
    }
    send(data) {
      if (data instanceof ArrayBuffer && data.byteLength === 3 && new Uint8Array(data)[0] === 20) {
        dirty = true;
        captures++;
      }
      if (useTouch) {
        // The viewer reuses a one-byte Uint8Array for keyframe requests.
        if (data instanceof Uint8Array && data.byteLength === 1 && data[0] === 0x15)
          return super.send(data);
        if (!(data instanceof ArrayBuffer) || !data.byteLength)
          throw Error('non-pointer command in isolated touch fixture');
        const view = new DataView(data);
        const tag = view.getUint8(0);
        if (tag >= 1 && tag <= 4 && data.byteLength === [0, 5, 7, 7, 9][tag]) {
          const x = view.getInt16(data.byteLength - 4);
          const y = view.getInt16(data.byteLength - 2);
          earliest = null;
          events.push([now(), 'pointer', tag, x, y, tag === 4 ? view.getInt16(3) : 0]);
        } else if (tag === 5 && axisProtocol && data.byteLength === 10) {
          const dx = view.getInt16(2), dy = view.getInt16(4);
          if (view.getUint8(1) > 1 || dx !== 0 || !dy || Math.abs(dy) > 2880)
            throw Error('unexpected axis data for vertical drag');
          earliest = null;
          events.push([now(), 'pointer', tag, view.getInt16(6), view.getInt16(8), dy]);
          events.push([now(), 'axis-unit', view.getUint8(1)]);
        } else if (tag === 0x18 && mobileSwitch && imageSeen && this === socket &&
                   data.byteLength === 2 && view.getUint8(1) <= 1) {
          // Preserve wire order. Sending a mode request neither acknowledges
          // an image nor counts as a pointer sample.
          return super.send(data);
        } else if (!((tag === 0x12 && data.byteLength === 9) ||
                     (tag === 0x14 && data.byteLength === 3) ||
                     (tag === 0x15 && data.byteLength === 1))) {
          throw Error('non-pointer command in isolated touch fixture');
        }
      }
      if (useKeyboard && data instanceof ArrayBuffer && new Uint8Array(data)[0] === 0x12) {
        const stamp = new DataView(data).getFloat64(1, false);
        if (!Number.isFinite(stamp) || outstanding.has(stamp) || probeLog.length >= 512)
          throw Error('invalid ping stamp or count');
        const entry = [now(), data.byteLength, null];
        outstanding.set(stamp, entry);
        probeLog.push(entry);
      }
      if (data instanceof ArrayBuffer && new Uint8Array(data)[0] === 0x10) {
        const when = now();
        const msg = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 1)));
        const key = msg.op === 'type_text' && !msg.backspaces && !msg.press_enter ? msg.text :
                    msg.op === 'hotkey' && msg.keys?.length === 1 ? msg.keys[0] : '';
        if (!/^[asdvfr]$/.test(key)) throw Error('unexpected benchmark input');
        keyPackets.push([when, msg.op, key]);
      }
      return super.send(data);
    }
  };
  window.pair = {
    clock: now,
    annotateDraws: () => { includeDrawSequence = true; },
    collect: () => events.splice(0),
    key: key => {
      if (!/^[asdvfr]$/.test(key) || !socket || socket.readyState !== 1 || last === -1)
        throw Error('not a live synthetic session');
      const json = new TextEncoder().encode(JSON.stringify({ op: 'hotkey', keys: [key] }));
      const packet = new Uint8Array(json.length + 1);
      packet[0] = 0x10;
      packet.set(json, 1);
      earliest = null;
      events.push([now(), 'key', key, 'direct']);
      socket.send(packet.buffer);
    },
    snapshot: () => surface().toDataURL('image/png').split(',')[1],
    stats: () => ({reads, invalid, capture_ms: cost, captures, poll_ms: pollMs, key_packets: keyPackets,
                   ...(useKeyboard ? {probe_log: probeLog} : {}),
                   ...(includeDrawSequence ? {read_starts: readStarts} : {}),
                   viewer: window.__chimeraWSStats})
  };
})();
"""


def local_image_blob(request, origin):
    """WebKit fetches a viewer's in-memory PNG/JPEG as a same-origin blob."""
    prefix = "blob:" + origin + "/"
    return (request.method == "GET" and request.resource_type in ("xhr", "image")
            and request.url.startswith(prefix)
            and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
                             request.url[len(prefix):]) is not None)


def marker_interval(value):
    if type(value) is not int or value not in (4, 8, 12):
        raise ValueError("unsupported marker interval")
    return value


class WebClient:
    def __init__(self, channel, browser, web_input="protocol", *, poll_ms=12,
                 touch_size=None, avc_only=False):
        self.poll_ms = marker_interval(poll_ms)
        if web_input == "touch":
            if not getattr(channel, "touch", False) or touch_size not in ((390, 844), (844, 390)):
                raise ValueError("expected private touch display and known viewport")
        elif web_input not in ("protocol", "keyboard") or touch_size is not None or avc_only:
            raise ValueError("unsupported browser input")
        self.touch_size = touch_size
        self.avc_only = avc_only
        self.web_input = web_input
        self.channel = channel
        self.browser = browser
        self.events = []
        self.errors = []
        self.stats = {}
        self.page = None

    def start(self):
        html = render_remote_html(default_peer="fixture", peers=["fixture"])
        path = "/remote?tab=live&peer=fixture&video=lab"

        class Document(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path != path:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html;charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
        width, height = self.touch_size or (1366, 768)
        self.page = page = self.browser.new_page(
            viewport={"width": width, "height": height}, service_workers="block",
            **({"is_mobile": True, "has_touch": True} if self.touch_size else {}),
        )
        page.set_default_timeout(6000)
        page.add_init_script(INIT.replace("__CHANNEL_NONCE__", self.channel.nonce)
                             .replace("__CHANNEL_PORT__", str(self.channel.port))
                             .replace("__POLL_MS__", str(self.poll_ms))
                             .replace("__AVC_ONLY__", str(int(self.avc_only)))
                             .replace("__WEB_INPUT__", self.web_input))
        page.on("pageerror", lambda err: self.errors.append(str(err)[:240]))

        # Serve a genuine loopback document. Fulfilling the initial navigation
        # through CDP loses its network address space in recent Chrome versions.
        with browser_server(Document) as httpd:
            origin = f"http://127.0.0.1:{httpd.server_port}"
            url = origin + path

            def handle(route):
                if ((route.request.url == url and route.request.method == "GET")
                        or local_image_blob(route.request, origin)):
                    route.continue_()
                else:
                    route.fulfill(body='{"ok":false}', content_type="application/json")

            page.route("**/*", handle)
            thread = threading.Thread(target=httpd.serve_forever, args=(.05,), daemon=True)
            thread.start()
            try:
                page.goto(url)
                if self.touch_size and not page.evaluate("""() => {
                  const button = document.querySelector('#btnCapScrollMode');
                  return document.querySelector('#liveInputMode')?.value === 'touch'
                    && button?.getAttribute('aria-pressed') === 'true';
                }"""):
                    raise ValueError("first-use gesture profile is not active")
            finally:
                httpd.shutdown()
                thread.join(timeout=1)

    def poll(self):
        self.events.extend(self.page.evaluate("pair.collect()"))

    def key(self, key):
        if len(key) != 1 or key not in "asdvfr":
            raise ValueError("unexpected test keyboard command")
        if self.web_input == "keyboard":
            # CDP dispatch stays inside this isolated Chrome document. Timestamp
            # keydown before the viewer coalesces, serializes or sends anything.
            self.page.keyboard.press(key)
        else:
            self.page.evaluate("key => pair.key(key)", key)

    def snapshot(self):
        return base64.b64decode(self.page.evaluate("pair.snapshot()"))

    def close(self):
        if self.page:
            try:
                self.poll()
                self.stats = self.page.evaluate("pair.stats()")
            finally:
                self.page.close()


class MicrosoftClient:
    def __init__(self, channel, program: Path, renderer: str = "default", *, poll_ms=12):
        self.poll_ms = marker_interval(poll_ms)
        if renderer not in ("default", "software"):
            raise ValueError("unknown RDP renderer")
        self.renderer = renderer
        self.channel = channel
        self.program = program
        self.events = []
        self.errors = []
        self.stats = {}
        self.proc = None
        self.inbox = queue.Queue()
        self.image = None

    def start(self):
        if os.name != "nt" or not self.channel.secret:
            raise RuntimeError("Microsoft control requires a private Windows trial")
        self.proc = subprocess.Popen(
            [str(self.program), str(self.channel.port), self.renderer, str(self.poll_ms)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._send(self.channel.secret)

        def reader():
            for msg in self.proc.stdout:
                self.inbox.put(msg.decode("ascii", "replace").strip())

        self.thread = threading.Thread(target=reader, daemon=True)
        self.thread.start()

    def _send(self, command):
        self.proc.stdin.write((command + "\n").encode("ascii"))
        self.proc.stdin.flush()

    def pointer(self, orientation, *, wheel=False):
        if (not getattr(self.channel, "rdp_pointer", False) or self.channel.protocol != "rdp"
                or type(wheel) is not bool or orientation not in ("portrait", "landscape")):
            raise ValueError("only fixed pointer profiles on an isolated RDP channel")
        self._send(("wheel-" if wheel else "") + orientation)

    def key(self, key):
        if key not in {"a", "s", "d", "v", "f", "r"}:
            raise ValueError("only test keys allowed")
        self._send(key)

    def poll(self):
        while True:
            try:
                line = self.inbox.get_nowait()
            except queue.Empty:
                return
            words = line.split()
            try:
                stamp = float(words[0])
                kind = words[1]
                if kind == "png":
                    self.image = base64.b64decode(words[2])
                elif kind == "reads":
                    self.stats = dict(zip(words[1::2], map(float, words[2::2])))
                elif kind == "pointer":
                    self.events.append([stamp, kind, *map(int, words[2:])])
                elif kind == "frame":
                    self.events.append([stamp, kind, int(words[2]), 1366, 768, float(words[3])])
                else:
                    self.events.append([stamp, kind, *words[2:]])
            except (IndexError, ValueError):
                self.errors.append(line[:180])

    def snapshot(self):
        self.image = None
        self._send("snapshot")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            self.poll()
            if self.image:
                return self.image
            time.sleep(.015)
        raise TimeoutError("Microsoft control did not supply an image")

    def close(self):
        if self.proc is None:
            return
        with contextlib.suppress(OSError, ValueError):
            self._send("end")
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        self.thread.join(timeout=2)
        self.poll()
        self.proc.stdout.close()
        self.stats["exit_code"] = self.proc.returncode


@contextlib.contextmanager
def chrome():
    from playwright.sync_api import sync_playwright

    default = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
    exe = os.getenv("CHIMERA_LAB_CHROME", str(default) if default.exists() else None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=exe)
        try:
            yield browser
        finally:
            browser.close()
