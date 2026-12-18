"""Exercise the controller with injected CSS insets and a reduced visual viewport.

This is a browser layout test. It cannot attest to a physical iOS or Android
display, a specific Safari build, system gesture arbitration or input latency.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

from chimera_tp.platform.remote_mobile_ui import render_remote_html
from .remote_touch_lab import INIT, TouchScreen, commands, still
from .remote_video_lab import browser_viewer

# CSS geometry, in portrait, with the corresponding landscape side and home
# indicator clearances. These are synthetic cases, including zero insets.
CASES = (
    (375, 667, 0, 0, 0, 0),
    (390, 844, 47, 34, 47, 21),
    (393, 852, 59, 34, 59, 21),
    (430, 932, 59, 34, 59, 21),
)
INSETS = re.compile(rb"env\(safe-area-inset-(top|right|bottom|left)(?:,\s*[\d.]+px)?\)")

PROBE = r"""
(() => {
  const rect = s => document.querySelector(s).getBoundingClientRect();
  const box = s => {
    const r = rect(s);
    return [r.left, r.top, r.right, r.bottom].map(n => Math.round(n * 100) / 100);
  };
  const hit = s => {
    const b = rect(s);
    const node = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return b.width > 0 && b.height > 0 && !!node?.closest(s);
  };
  window.setInsets = edges => {
    ['top','right','bottom','left'].forEach((key, i) =>
      document.documentElement.style.setProperty('--lab-' + key, edges[i] + 'px'));
  };
  window.keyboardViewport = ([height, top]) => {
    const vv = window.visualViewport;
    Object.defineProperties(vv, {
      height: {configurable: true, get: () => height},
      offsetTop: {configurable: true, get: () => top}
    });
    vv.dispatchEvent(new Event('resize'));
  };
  window.clearKeyboardViewport = () => {
    delete window.visualViewport.height;
    delete window.visualViewport.offsetTop;
    window.visualViewport.dispatchEvent(new Event('resize'));
  };
  window.inspectLayout = () => {
    const stage = document.getElementById('tvStage');
    const bars = ['#btnCapKey', '#btnCapLeft', '#tvCapGrip', '#btnFloatGear', '#btnFloatFull'];
    const keyboard = ['#tvKeyInp', '#btnTvDrawerClose'];
    const fitted = document.body.classList.contains('kb-fit');
    const ids = fitted ? keyboard : bars;
    const dom = document.documentElement;
    return {
      viewport: [innerWidth, innerHeight], stage: box('#tvStage'),
      navigation: box('.tabbar'), bar: box('#tvFloatBar'),
      capsule: box('#tvMouseCapsule'), settings: box('#tvPopover'),
      drawer: box('#tvKeyDrawer'), field: box('#tvKeyInp'), done: box('#btnTvDrawerClose'),
      full: document.body.classList.contains('live-full'), fitted,
      sidebars: stage.classList.contains('touch-flanks'),
      missed: ids.filter(id => !hit(id)),
      overflow: [dom.scrollWidth - innerWidth, dom.scrollHeight - innerHeight],
      zoom: labTouch.visual().scale
    };
  };
  window.dragCapsule = ([x,y]) => {
    const handle = '#tvCapGrip';
    const b = rect(handle);
    const touch = (type, points) => labTouch.dispatch([type, points, handle]);
    touch('touchstart', [{id: 19, x: b.x + b.width / 2, y: b.y + b.height / 2}]);
    touch('touchmove', [{id: 19, x, y}]);
    touch('touchend', []);
  };
})();
"""


def instrument(html: bytes) -> bytes:
    if b"viewport-fit=cover" not in html:
        raise ValueError("missing cover viewport")
    result = INSETS.sub(rb"var(--lab-\1, 0px)", html)
    if b"env(safe-area-inset-" in result or any(b"--lab-" + k not in result for k in
                                               (b"top", b"bottom", b"left", b"right")):
        raise ValueError("unrecognized inset expression")
    return result


def inside(inner, outer, tolerance=.5):
    x, y, right, bottom = inner
    return (right > x and bottom > y and x >= outer[0] - tolerance and y >= outer[1] - tolerance
            and right <= outer[2] + tolerance and bottom <= outer[3] + tolerance)


def overlap(a, b):
    return (min(a[2], b[2]) - max(a[0], b[0]) > .5
            and min(a[3], b[3]) - max(a[1], b[1]) > .5)


def check_layout(row):
    width, height = row["size"]
    top, right, bottom, left = row["insets"]
    safe = (left, top, width - right, height - bottom)
    view = row["layout"]
    stage = view["stage"]
    if view["viewport"] != row["size"] or view["full"] != row["full"] or view["fitted"]:
        raise ValueError("incorrect viewport or fullscreen state")
    if not inside(stage, safe) or not all(inside(view[k], stage) for k in ("capsule", "bar")):
        raise ValueError("controls or desktop extend past the safe area")
    if max(view["overflow"]) > 1 or view["missed"] or overlap(view["bar"], view["capsule"]):
        raise ValueError("unreachable control, overlapping bars or page overflow")
    if not row["full"] and (not inside(view["navigation"], safe) or overlap(stage, view["navigation"])):
        raise ValueError("navigation outside the usable viewport")
    if view["sidebars"]:
        margin = (stage[2] - stage[0] - (stage[3] - stage[1]) * 1366 / 768) / 2
        if view["bar"][0] < stage[2] - margin - .5 or view["capsule"][2] > stage[0] + margin + .5:
            raise ValueError("side control covers a fitted pixel")
    if not inside(row["settings"], stage):
        raise ValueError("clipped settings")
    typing = row["typing"]
    kb_height, offset = row["keyboard"]
    visible = (left, max(offset, top), width - right, offset + kb_height)
    if (not typing["fitted"] or typing["missed"] or not inside(typing["stage"], visible)
            or not all(inside(typing[k], visible) for k in ("field", "done"))
            or abs(typing["stage"][3] - typing["drawer"][1]) > 1
            or abs(typing["drawer"][3] - visible[3]) > 1):
        raise ValueError("keyboard covered the target, field or close control")
    restored = row["restored"]
    if (restored["fitted"] or restored["missed"] or abs(restored["zoom"] - view["zoom"]) > .01
            or any(abs(a-b) > .5 for a, b in zip(restored["stage"], stage))):
        raise ValueError("keyboard did not restore desktop")
    for moved in row.get("moved", []):
        if moved["missed"] or not inside(moved["capsule"], moved["stage"]) or overlap(moved["capsule"], moved["bar"]):
            raise ValueError("dragged toolbar lost its grip or covered another control")


def inspect(page):
    return page.evaluate("inspectLayout()")


def exercise(page, size, insets, full):
    width, height = size
    row = {"size": size, "insets": insets, "full": full, "layout": inspect(page)}
    page.locator("#btnFloatGear").tap()
    page.wait_for_selector("#tvPopover", state="visible")
    row["settings"] = inspect(page)["settings"]
    page.locator("#btnPopClose").tap()
    page.wait_for_selector("#tvPopover", state="hidden")
    page.locator("#btnCapKey").tap()
    page.wait_for_function("document.activeElement.id === 'tvKeyInp'")
    keyboard = [height - (198 if width > height else 303), 0 if full else 8]
    row["keyboard"] = keyboard
    page.evaluate("a => keyboardViewport(a)", keyboard)
    page.wait_for_function("document.body.classList.contains('kb-fit')")
    page.wait_for_timeout(80)
    row["typing"] = inspect(page)
    page.locator("#btnTvDrawerClose").tap()
    page.evaluate("clearKeyboardViewport()")
    page.wait_for_timeout(140)
    row["restored"] = inspect(page)
    return row


def run_case(engine, case):
    width, height, top, bottom, side, home = case
    html = render_remote_html(default_peer="fixture", peers=["fixture"])
    init = INIT.replace("__MODE__", "touch").replace("__CAPSULE__", "1") + PROBE
    rows = []
    with browser_viewer(html=instrument(html), init=init, size=(width, height),
                        mobile=True, engine=engine) as (page, wire, sessions, errors):
        posts = []
        page.on("request", lambda r: posts.append(r.url) if "/remote/input" in r.url else None)
        wire.send(still())
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.drawn === 1")
        screen = TouchScreen(page, wire, cdp=False)
        for size, edges in (([width, height], [top, 0, bottom, 0]),
                            ([height, width], [0, side, home, side])):
            page.set_viewport_size(dict(zip(("width", "height"), size)))
            page.evaluate("edges => setInsets(edges)", edges)
            page.wait_for_timeout(400)
            for full in (False, True):
                if full:
                    page.locator("#btnFloatFull").tap()
                    page.wait_for_timeout(325)
                row = exercise(page, size, edges, full)
                if full and size[0] > size[1]:
                    moved = []
                    for target in ([0, 0], size):
                        page.evaluate("p => dragCapsule(p)", target)
                        moved.append(inspect(page))
                    page.set_viewport_size({"width": width, "height": height})
                    page.evaluate("edges => setInsets(edges)", [top, 0, bottom, 0])
                    page.wait_for_timeout(325)
                    moved.append(inspect(page))
                    row["moved"] = moved
                check_layout(row)
                rows.append(row)
                if full:
                    page.locator("#btnFloatFull").tap()
                    page.wait_for_timeout(315)
        events = screen.verified_events()
        if errors or posts or not sessions.empty() or commands(events):
            raise ValueError("local controls emitted remote input or errors")
        if not any(e[1] == "touchstart" and e[2] for e in events):
            raise ValueError("missing browser-dispatched touch input")
        agent = page.evaluate("navigator.userAgent")
    return {"engine": engine, "agent": agent, "case": list(case), "rows": rows,
            "source_sha256": hashlib.sha256(html).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    data = [run_case(engine, case) for engine in ("webkit", "chromium") for case in CASES]
    result = {"schema": "chimera.remote.safe-area.v1", "scope": __doc__, "checks": data}
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, allow_nan=False, indent=2)
        output.write("\n")
    print("verified", sum(len(item["rows"]) for item in data), "layouts on WebKit and Chromium")


if __name__ == "__main__":
    main()
