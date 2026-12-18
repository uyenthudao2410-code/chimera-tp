"""Exercise the real touch handlers on an isolated, non-controlling WebSocket.

Chrome CDP delivers trusted touch events in CSS pixels. The optional scripted
source delivers synchronous TouchEvents to test timing edge cases and fractional
motion deterministically. No input is dispatched to a desktop OS.
"""
from __future__ import annotations

from contextlib import contextmanager
import io
import math
import queue
import struct
import time

from .remote_video_lab import browser_viewer
from chimera_tp.platform.remote_tiles import encode_tile_packet

PORTRAIT = (390, 844)
LANDSCAPE = (844, 390)
FORMATS = {1: ">Bhh", 2: ">BBBhh", 3: ">BBBhh", 4: ">Bhhhh", 5: ">BBhhhh"}

INIT = r"""
(() => {
  if (location.hostname !== '127.0.0.1') throw Error('loopback only');
  localStorage.setItem('ch_tv_mode', '__MODE__');
  localStorage.setItem('ch_tv_capsule', '__CAPSULE__');
  localStorage.setItem('ch_tv_haptic', '0');
  localStorage.setItem('ch_tv_retina', '0');
  const events = [];
  let stream;
  const send = WebSocket.prototype.send;
  function mark(kind, data) {
    events.push([performance.now(), kind, ...data]);
  }
  WebSocket.prototype.send = function(data) {
    if (data instanceof ArrayBuffer) {
      const bytes = new Uint8Array(data);
      if (bytes[0] === 0x14 && bytes.length === 3) {
        const target = new URL(this.url);
        if (target.host === location.host && target.pathname === '/remote/ws') stream = this;
      }
      if (bytes[0] >= 1 && bytes[0] <= 5) mark('send', Array.from(bytes));
    }
    return send.call(this, data);
  };
  for (const type of ['touchstart', 'touchmove', 'touchend', 'touchcancel']) {
    document.addEventListener(type, e => {
      const touches = Array.from(e.touches, t => [t.clientX, t.clientY]);
      mark(type, [e.isTrusted, e.timeStamp, touches]);
    }, {capture: true, passive: true});
  }
  let previous = [];
  function dispatch([type, points, selector, timestamp, lifted]) {
    const target = document.querySelector(selector);
    // This scripted source remains untrusted on both engines. WebKit 18
    // exposes a Touch constructor but only accepts document-created touches.
    const factory = typeof document.createTouch === 'function' &&
                    typeof document.createTouchList === 'function';
    const asTouch = ({id,x,y}) => factory
      ? document.createTouch(window, target, id, x, y, x, y)
      : new Touch({identifier: id, target, clientX:x, clientY:y, pageX:x, pageY:y});
    const touches = points.map(asTouch);
    const list = items => factory ? document.createTouchList(...items) : items;
    const changed = type === 'touchend' || type === 'touchcancel'
      ? (lifted ? lifted.map(asTouch) : previous.filter(p => !touches.some(t => t.identifier === p.identifier)))
      : touches;
    previous = touches;
    const event = new TouchEvent(type, {
      touches: list(touches), targetTouches: list(touches), changedTouches: list(changed),
      bubbles: true, cancelable: true
    });
    if (Number.isFinite(timestamp)) Object.defineProperty(event, 'timeStamp', {value: timestamp});
    target.dispatchEvent(event);
  }
  function visual() {
    const stage = document.getElementById('tvStage');
    const box = stage.getBoundingClientRect();
    const canvas = document.getElementById('tvZoomLayer');
    const transform = new DOMMatrix(getComputedStyle(canvas).transform);
    const cursor = new DOMMatrix(getComputedStyle(document.getElementById('tvCursor')).transform);
    return {scale: transform.a, x: transform.e, y: transform.f,
            cursor: [cursor.e, cursor.f], width: box.width, height: box.height,
            left: box.left, top: box.top, dragging: !!stage.querySelector('#tvCursor.dragging')};
  }
  document.addEventListener('DOMContentLoaded', () => {
    const cursor = document.getElementById('tvCursor');
    const surface = document.getElementById('tvZoomLayer');
    new MutationObserver(() => mark('cursor', [])).observe(cursor, {
      attributes: true, attributeFilter: ['style']
    });
    new MutationObserver(() => mark('surface', [])).observe(surface, {
      attributes: true, attributeFilter: ['style']
    });
  });
  window.labTouch = {
    snapshot() {
      // WS frames keep their order. Snapshot the event log and insert the
      // marker in the same JS turn, including when a fling is still running.
      if (!stream || stream.readyState !== WebSocket.OPEN) throw Error('no lab socket');
      send.call(stream, new Uint8Array([0xf9]).buffer);
      return events.splice(0);
    },
    events: () => events,
    note: name => mark(name, []),
    dispatch, visual
  };
})();
"""


# No wall-clock latency is measured in this replay. Advance input samples
# and animation frames in lockstep so the same gesture can be evaluated at
# three rates even on a machine with only one physical refresh rate.
REPLAY = r"""
async ({hz, gap, brake, missing, offset, contacts, lift, priorGap, samples, delivery, timers}) => {
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const stage = document.getElementById('tvStage').getBoundingClientRect();
  const cx = stage.x + stage.width / 2, cy = stage.y + stage.height / 2;
  const pending = new Map();
  const original = {
    raf: window.requestAnimationFrame,
    cancel: window.cancelAnimationFrame,
    timeout: window.setTimeout,
    clear: window.clearTimeout,
    descriptor: Object.getOwnPropertyDescriptor(performance, 'now'),
  };
  const start = performance.now() + 150;
  let id = 0, now = start;
  // A blocked compositor and a suspended event loop are different failures.
  // Advance short input timers independently of the presentation callbacks.
  const scheduled = new Map();
  const advance = target => {
    let work = 0;
    while (scheduled.size) {
      const [key, task] = [...scheduled].sort((a, b) => a[1].due - b[1].due)[0];
      if (task.due > target) break;
      if (++work > 500) throw Error('timer storm during gesture');
      scheduled.delete(key);
      now = Math.max(now, task.due);
      task.run();
    }
    now = target;
  };
  const tick = (stamp = now) => {
    const callbacks = [...pending.values()];
    pending.clear();
    for (const callback of callbacks) callback(stamp);
  };
  const fingers = contacts === 1 ? [0] : contacts === 2 ? [-35, 35] : [-35, 0, 35];
  const points = y => fingers.map((dx, id) => ({id, x: cx + dx, y: cy + y}));
  const fire = (kind, y, stamp = now, endpoint = -45 + offset) => labTouch.dispatch([
    'touch' + kind, y === null ? [] : points(y), '#tvStage', stamp,
    kind === 'end' && lift ? points(endpoint) : undefined,
  ]);
  try {
    Object.defineProperty(performance, 'now', {configurable: true, value: () => now});
    window.requestAnimationFrame = fn => { pending.set(++id, fn); return id; };
    window.cancelAnimationFrame = key => pending.delete(key);
    if (timers) {
      window.setTimeout = (fn, delay, ...args) => {
        if (delay > 125) return original.timeout.call(window, fn, delay, ...args);
        const key = -(++id);
        scheduled.set(key, {due: now + Math.max(1, delay || 0), run: () => fn(...args)});
        return key;
      };
      window.clearTimeout = key => {
        if (key < 0) scheduled.delete(key);
        else original.clear.call(window, key);
      };
    }
    if (samples) {
      // Device event time and the time of the JS handler can differ by
      // several missed frames. Replay both clocks, including the end point.
      const half = samples[samples.length - 1][2] / 2;
      for (let i = 0; i < samples.length; i++) {
        const [stamp, observed, distance] = samples[i];
        advance(start + observed);
        const end = i === samples.length - 1;
        fire(!i ? 'start' : end ? 'end' : 'move', end ? null : half - distance,
             start + stamp, half - distance);
        if (!end) tick();
      }
    } else {
      const steps = hz / 5;
      fire('start', 45);
      for (let i = 1; i <= steps; i++) {
        advance(start + i * 1000 / hz);
        const remaining = steps - i;
        if (remaining === 0 && lift) continue;
        const lastMissing = Math.ceil((missing - .001) * hz / 1000);
        if (remaining > 0 && remaining < lastMissing) continue;
        if (remaining > lastMissing && (remaining - lastMissing) * 1000 / hz < priorGap - .001) continue;
        fire('move', 45 - 90 * i / steps + (i === steps ? offset : 0));
        tick();
      }
      fire('end', null);
    }
    const released = now;
    // A delayed rAF still carries the start time of its original frame.
    // Model Android WebView callbacks with independent dispatch times.
    for (const [stamp, observed] of delivery) {
      advance(released + observed);
      tick(released + stamp);
    }
    const resumed = now;
    for (let i = 1; i <= 3 * hz; i++) {
      // Drop callbacks for the chosen interval after 1/3 s of coasting.
      // Keep the input clock moving even if presentation misses a frame.
      const beforePause = Math.floor(hz / 3);
      const paused = i > beforePause;
      const delay = paused ? Math.max(0, gap - 1000 / hz) : 0;
      const target = resumed + i * 1000 / hz + delay;
      const firstBack = i === beforePause + 1;
      if (firstBack && timers === 'frozen') now = target;
      if (firstBack && timers === 'brake') {
        advance(now + 90);
        labTouch.dispatch(['touchstart', [{id:8,x:cx,y:cy}], '#tvStage', now]);
        labTouch.dispatch(['touchend', [], '#tvStage', now]);
      }
      advance(target);
      if (brake && firstBack) {
        labTouch.dispatch(['touchstart', [{id:8,x:cx,y:cy}], '#tvStage', now - 1]);
        labTouch.dispatch(['touchend', [], '#tvStage', now]);
      }
      tick();
    }
    if (pending.size) throw Error('motion did not settle after three simulated seconds');
  } finally {
    window.requestAnimationFrame = original.raf;
    window.cancelAnimationFrame = original.cancel;
    window.setTimeout = original.timeout;
    window.clearTimeout = original.clear;
    if (original.descriptor) Object.defineProperty(performance, 'now', original.descriptor);
    else delete performance.now;
  }
}
"""


def replay_scroll(screen, hz, *, axis=None, gap=0, brake=False, missing=0, offset=0,
                  contacts=2, lift=False, prior_gap=0, samples=None, delivery=(), timers=None):
    if hz not in (60, 90, 120):
        raise ValueError("bad sample rate")
    screen.reset()
    if timers not in (None, "responsive", "frozen", "brake") or (timers == "brake" and gap < 100):
        raise ValueError("invalid event-loop scenario")
    if not 0 <= gap <= 1500:
        raise ValueError("bad frame delay")
    if not 0 <= missing <= 200 or not -50 <= offset <= 65:
        raise ValueError("invalid contact gap or endpoint")
    if contacts not in (1, 2, 3) or not 0 <= prior_gap <= 180:
        raise ValueError("invalid contact count or previous sample gap")
    if (len(delivery) > 120 or any(len(row) != 2 or not 0 <= row[0] <= row[1] <= 2000
                                   for row in delivery)
            or any(a > c or b > d for (a, b), (c, d) in zip(delivery, delivery[1:]))):
        raise ValueError("invalid frame delivery trace")
    if samples is not None:
        if (not lift or missing or offset or prior_gap or not 3 <= len(samples) <= 256
                or any(len(r) != 3 or any(not math.isfinite(x) for x in r) for r in samples)
                or any(not 0 <= t <= now <= 5000 or not 0 <= px <= 144 for t, now, px in samples)
                or samples[0][0] or samples[0][2] or not samples[-1][2]
                or any(any(u > v for u, v in zip(a, b)) for a, b in zip(samples, samples[1:]))):
            raise ValueError("invalid scroll trace")
    screen.page.evaluate(REPLAY, dict(hz=hz, gap=gap, brake=brake, missing=missing, offset=offset,
                                      contacts=contacts, lift=lift, priorGap=prior_gap, samples=samples,
                                      delivery=delivery, timers=timers))
    screen.wait(35)
    events = screen.verified_events()
    lifted = next(t for t, kind, *_ in events if kind == "touchend")
    packets = commands(events)
    if axis is not None:
        if axis not in (0, 1) or any(p[:2] != (5, axis) for _, p in packets):
            raise ValueError("expected pixel scroll in the selected units")
        packets = [(t, (p[0], *p[2:])) for t, p in packets]
    def invalid(p):
        if p[1] or p[2] >= 0:
            return True
        if axis is None:
            return p[0] != 4 or p[2] % 120 == 0
        return p[2] < -2880

    if not packets or any(invalid(p) for _, p in packets):
        raise ValueError("missing gesture, reversed sign or discrete wheel event")
    if len({p[3:] for _, p in packets}) != 1 or -32768 in packets[0][1][3:]:
        raise ValueError("unstable direct-touch target")
    return {
        "hz": hz,
        "packets": len(packets),
        "drag_units": -sum(p[2] for t, p in packets if t <= lifted),
        "coast_units": -sum(p[2] for t, p in packets if t > lifted),
        "coast_ms": round(packets[-1][0] - lifted, 2),
        "max_packet_units": max(-p[2] for _, p in packets),
        "max_after_gap": max((-p[2] for t, p in packets if t > lifted + 334), default=0),
        **({
            "while_stalled": sum(334 < t - lifted < 333 + gap for t, _ in packets),
            "after_brake": sum(t - lifted > 424 for t, _ in packets),
        } if timers else {}),
    }


def still():
    from PIL import Image

    width, height = 1366, 768
    data = io.BytesIO()
    image = Image.new("RGB", (width, height), (18, 31, 58))
    image.paste((222, 171, 45), (120, 128, 570, 342))
    image.paste((75, 185, 162), (652, 390, 1201, 642))
    image.save(data, "PNG", compress_level=1)
    return encode_tile_packet(
        seq=1, flags=7, full_w=width, full_h=height,
        mon_left=0, mon_top=0, mon_w=width, mon_h=height,
        cur_x=width // 2, cur_y=height // 2, mon_count=1,
        tiles=[(0, 0, width, height, data.getvalue())],
    )


def commands(events):
    result = []
    for at, kind, *body in events:
        if kind == "send":
            result.append((at, struct.unpack(FORMATS[body[0]], bytes(body))))
    return result


class TouchScreen:
    def __init__(self, page, wire, *, cdp=True):
        self.page = page
        self.wire = wire
        self.cdp = page.context.new_cdp_session(page) if cdp else None
        self.size = page.viewport_size
        self.x, self.y = self.center()

    def center(self):
        state = self.visual()
        x = state["left"] + state["width"] / 2
        y = state["top"] + state["height"] / 2
        if not (0 < x < self.size["width"] and 0 < y < self.size["height"]):
            raise ValueError(f"screen center outside viewport {state}")
        return round(x), round(y)

    def dispatch(self, kind, *points, trusted=True, selector="#tvStage"):
        touches = [{"x": self.x + x, "y": self.y + y, "id": i + 1} for i, (x, y) in enumerate(points)]
        if trusted:
            if self.cdp is None:
                raise ValueError("trusted multi-touch requires a CDP session")
            self.cdp.send("Input.dispatchTouchEvent", {"type": "touch" + kind.title(), "touchPoints": touches})
        else:
            self.page.evaluate("args => labTouch.dispatch(args)", ["touch" + kind, touches, selector])

    def two(self, kind, dy=0, *, dx=0, radius=36, trusted=True):
        self.dispatch(kind, (dx - radius, dy), (dx + radius, dy), trusted=trusted)

    def tap(self, x=0, y=0, *, trusted=True):
        self.dispatch("start", (x, y), trusted=trusted)
        self.dispatch("end", trusted=trusted)

    def visual(self):
        return self.page.evaluate("labTouch.visual()")

    def note(self, name):
        self.page.evaluate("name => labTouch.note(name)", name)

    def wait(self, ms):
        self.page.wait_for_timeout(ms)

    def reset(self):
        self.verified_events()

    def events(self):
        return self.page.evaluate("labTouch.events()")

    def received(self):
        packets = []
        deadline = time.perf_counter() + 2
        while True:
            try:
                stamp, payload = self.wire.inbox.get(timeout=max(0, deadline - time.perf_counter()))
            except queue.Empty as exc:
                raise TimeoutError("missing touch loopback barrier") from exc
            if payload == b"\xf9":
                break
            if payload[0] in FORMATS:
                packets.append((stamp, struct.unpack(FORMATS[payload[0]], payload)))
        return packets

    def verified_events(self):
        events = self.page.evaluate("labTouch.snapshot()")
        tx = [p for _, p in commands(events)]
        rx = [p for _, p in self.received()]
        if not tx == rx:
            raise ValueError(f"loopback commands differ {len(tx)} vs {len(rx)}")
        return events


@contextmanager
def touch_page(*, mode="trackpad", size=PORTRAIT, capsule=False, html=None, video_lab=True,
               axis_hello=None):
    if mode not in ("trackpad", "touch"):
        raise ValueError("unknown input mode")
    init = INIT.replace("__MODE__", mode).replace("__CAPSULE__", str(int(capsule)))
    with browser_viewer(html=html, init=init, size=size, mobile=True, video_lab=video_lab) as ctx:
        page, wire, sessions, errors = ctx
        if axis_hello is not None:
            wire.send(axis_hello)
        wire.send(still())
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.drawn === 1")
        page.wait_for_timeout(360)
        screen = TouchScreen(page, wire)
        screen.reset()
        yield screen
        if errors or not sessions.empty():
            raise RuntimeError(f"unexpected viewer failure {errors}")
