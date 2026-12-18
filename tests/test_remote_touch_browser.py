"""Touch gestures on the actual page and a private loopback receiver."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from benchmarks.remote_touch_lab import LANDSCAPE, PORTRAIT, commands, touch_page

pytest.importorskip("PIL.Image")
pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module", autouse=True)
def browser_available():
    with pw.sync_playwright() as player:
        local = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
        if not any(p and Path(p).is_file() for p in
                   (os.getenv("CHIMERA_LAB_CHROME"), local, player.chromium.executable_path)):
            pytest.skip("requires Chrome or Playwright Chromium")


def unpack(screen):
    return [msg for _, msg in commands(screen.verified_events())]


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE, (320, 568), (667, 375)])
def test_full_touch_viewer_has_no_overlap_with_navigation(size):
    with touch_page(size=size, capsule=True) as screen:
        box = screen.visual()
        assert box["left"] >= 0 and box["top"] >= 0
        assert box["top"] + box["height"] <= size[1] + .2
        assert box["left"] + box["width"] <= size[0] + .2
        assert box["width"] >= size[0] * .78 and box["height"] >= size[1] * .55
        assert screen.page.evaluate("""() => {
          const stage = document.querySelector('#tvStage');
          const r = stage.getBoundingClientRect();
          const nav = document.querySelector('.tabbar').getBoundingClientRect();
          const mid = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
          const html = document.documentElement;
          return html.scrollHeight <= innerHeight + 1 && html.scrollWidth <= innerWidth + 1 &&
                 !!mid?.closest('#tvZoomLayer') && nav.height > 0 &&
                 (nav.top >= r.bottom || nav.bottom <= r.top || nav.right <= r.left || nav.left >= r.right);
        }""")


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_trusted_two_finger_scroll_starts_immediately_and_stays_stopped(size):
    with touch_page(size=size, mode="touch") as s:
        s.two("start")
        s.two("move", -16)
        s.wait(32)
        s.note("first")
        s.two("move", -32)
        s.wait(125)
        s.dispatch("end")
        s.wait(380)
        events = s.verified_events()
        touches = [(at, kind) for at, kind, *a in events if kind.startswith("touch") and a[0]]
        assert len([k for _, k in touches if k == "touchmove"]) == 2
        mark = next(at for at, k, *_ in events if k == "first")
        end = next(at for at, k in touches if k == "touchend")
        packets = commands(events)
        assert packets and packets[0][0] < mark
        assert all(t < end and p[0] == 4 and p[1] == 0 and p[2] < 0 for t, p in packets)
        assert all(0 <= p[3] < 1366 and 0 <= p[4] < 768 for _, p in packets)
        assert all(p[2] % 120 for _, p in packets)
        assert s.visual()["y"] == 0


def test_single_two_finger_move_is_not_a_right_click():
    with touch_page() as s:
        s.two("start")
        s.two("move", 14)
        s.wait(90)
        s.dispatch("end")
        s.wait(390)
        packets = unpack(s)
        assert packets and all(p[0] == 4 and p[2] > 0 for p in packets)


@pytest.mark.parametrize("mode", ["touch", "trackpad"])
def test_two_rapid_taps_emit_exactly_two_single_clicks(mode):
    with touch_page(mode=mode) as s:
        s.tap()
        s.wait(42)
        s.tap(47, 0)
        s.wait(70)
        actions = unpack(s)
        assert [p[:3] for p in actions] == [(3, 0, 0), (3, 0, 0)]
        if mode == "touch":
            assert actions[1][3] > actions[0][3] + 80


def test_direct_drag_returns_to_origin_and_releases_without_a_move_tail():
    with touch_page(mode="touch") as s:
        s.page.evaluate("""() => {
          const fire = (type, x) => labTouch.dispatch([
            type, x === null ? [] : [{id: 8, x, y: 470}], '#tvStage'
          ]);
          const r = document.querySelector('#tvStage').getBoundingClientRect();
          const x = r.x + r.width / 2;
          fire('touchstart', x);
          for (const dx of [57, 60, 53, 1]) fire('touchmove', x + dx);
          fire('touchend', null);
        }""")
        s.wait(90)
        actions = unpack(s)
        assert actions[0][:3] == (2, 0, 1) and actions[-1][:3] == (2, 0, 0)
        assert all(p[0] == 1 for p in actions[1:-1])
        assert abs(actions[-1][3] - actions[0][3]) <= 5
        state = s.visual()
        assert not state["dragging"] and abs(state["cursor"][0] - state["width"] / 2) < 2


def test_interrupted_drag_cannot_reach_a_hidden_or_stopped_viewer():
    with touch_page(mode="touch") as s:
        s.dispatch("start", (0, 0))
        s.dispatch("move", (26, 0))
        s.wait(50)
        s.page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        s.wait(60)
        assert not s.visual()["dragging"]
        s.dispatch("end")
        s.wait(75)
        actions = unpack(s)
        assert [p[2] for p in actions if p[0] == 2] == [1, 0]
        assert actions[-1][:3] == (2, 0, 0)
        assert not any(p[0] == 3 for p in actions)


def test_zoom_preserves_content_bounds_and_does_not_generate_host_commands():
    with touch_page(mode="touch") as s:
        s.two("start", 36)
        s.two("move", 40, radius=42)
        s.two("move", 55, radius=70)
        s.wait(110)
        s.dispatch("end")
        s.wait(185)
        state = s.visual()
        assert 1.85 < state["scale"] < 2.05
        assert abs(state["x"] + state["width"] * (state["scale"] - 1) / 2) < 1
        assert abs(state["y"] + state["height"] * (state["scale"] - 1) / 2) < 1
        assert unpack(s) == []


def test_cancel_suppresses_scroll_and_click_from_capsule_wheel():
    with touch_page(capsule=True) as s:
        s.dispatch("start", (0, 0), trusted=False, selector="#tvCapWheel")
        s.dispatch("cancel", trusted=False, selector="#tvCapWheel")
        s.wait(100)
        assert unpack(s) == []


def fire(s, kind, *points, target="#tvStage"):
    s.dispatch(kind, *points, trusted=False, selector=target)


def button(s, name):
    s.page.evaluate("id => document.getElementById(id).click()", name)


@pytest.mark.parametrize("trusted_brake", [False, True])
def test_fling_can_be_stopped_with_a_finger_without_click_or_drag(trusted_brake):
    with touch_page(mode="touch") as s:
        s.page.evaluate("""async () => {
          const box = document.getElementById('tvStage').getBoundingClientRect();
          const event = (type, dy) => labTouch.dispatch([type,
            dy === null ? [] : [-35,35].map((x,id) => ({
              id, x:box.x+box.width/2+x, y:box.y+box.height/2+dy
            })), '#tvStage']);
          event('touchstart', 0);
          for (const dy of [-10,-24,-45,-66]) {
            await new Promise(r => setTimeout(r, 13));
            event('touchmove', dy);
          }
          event('touchend', null);
        }""")
        s.wait(105)
        s.tap(trusted=trusted_brake)
        s.wait(180)
        events = s.verified_events()
        # An out-of-process marker can precede the actual contact by one
        # or more animation frames. The capture listener precedes every
        # handler, including synchronous sends within the same time tick.
        end = next(i for i, e in enumerate(events) if e[1] == "touchend")
        brake = next(i for i, e in enumerate(events) if i > end and e[1] == "touchstart")
        assert events[brake][2] is trusted_brake
        assert any(p[0] == 4 for _, p in commands(events[end + 1:brake]))
        assert not commands(events[brake:])


def test_touch_long_press_and_trackpad_drag_release_once():
    with touch_page(mode="touch") as s:
        s.dispatch("start", (0, 0))
        s.wait(650)
        s.dispatch("end")
        s.wait(75)
        assert [p[:3] for p in unpack(s)] == [(3, 2, 0)]
    with touch_page() as s:
        s.tap()
        s.wait(35)
        s.dispatch("start", (0, 0))
        s.wait(205)
        s.dispatch("move", (22, 0))
        s.dispatch("end")
        s.wait(80)
        packets = unpack(s)
        assert packets[0][:3] == (3, 0, 0)
        assert [p[:3] for p in packets if p[0] == 2] == [(2, 0, 1), (2, 0, 0)]
        assert packets[-1][0] == 2 and not s.visual()["dragging"]


def test_two_finger_double_tap_zooms_locally_without_context_click():
    with touch_page(mode="touch") as s:
        for _ in range(2):
            s.two("start")
            s.dispatch("end")
            s.wait(45)
        s.wait(575)
        assert unpack(s) == []
        assert s.visual()["scale"] == pytest.approx(2.4, abs=.012)


def test_two_finger_context_tap_and_stale_context_timer():
    with touch_page(mode="touch") as s:
        s.two("start")
        s.dispatch("end")
        s.wait(400)
        s.two("start")
        s.dispatch("end")
        button(s, "btnLiveViewOnly")
        button(s, "btnLiveViewOnly")
        s.wait(390)
        assert [p[:3] for p in unpack(s)] == [(3, 2, 0)]


def test_finger_remaining_after_pinch_pans_locally_then_lifts():
    with touch_page(mode="touch") as s:
        s.two("start", trusted=False)
        s.two("move", radius=72, trusted=False)
        fire(s, "end", (-72, 0))
        s.page.wait_for_function("labTouch.visual().scale === 2")
        original = s.visual()
        assert original["x"] == pytest.approx(-original["width"] / 2, abs=1)
        fire(s, "move", (-21, 0))
        s.wait(135)
        fire(s, "end")
        s.wait(120)
        state = s.visual()
        assert state["scale"] == pytest.approx(2)
        assert state["x"] - original["x"] == pytest.approx(51, abs=1)
        assert unpack(s) == []


def test_pinch_rotation_preserves_center_and_last_valid_pixel():
    with touch_page(mode="touch") as s:
        s.two("start", trusted=False)
        s.two("move", radius=72, trusted=False)
        fire(s, "end")
        s.page.wait_for_function("labTouch.visual().scale === 2")
        s.page.set_viewport_size({"width": LANDSCAPE[0], "height": LANDSCAPE[1]})
        s.page.wait_for_function("labTouch.visual().width > 600")
        s.page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r())))")
        m = s.visual()
        assert m["scale"] == pytest.approx(2)
        assert m["x"] == pytest.approx(-m["width"] / 2, abs=1)
        assert m["y"] == pytest.approx(-m["height"] / 2, abs=1)
        s.size = s.page.viewport_size
        s.x, s.y = s.center()
        s.tap(trusted=False)
        s.wait(45)
        p, = unpack(s)
        assert p[:3] == (3, 0, 0)
        assert p[3] == pytest.approx(683, abs=3)
        assert p[4] == pytest.approx(384, abs=3)


def test_letterbox_tap_is_ignored_and_drag_stops_at_last_pixel():
    with touch_page(mode="touch") as s:
        s.tap(y=-160, trusted=False)
        fire(s, "start", (0, 0))
        fire(s, "move", (220, 175))
        fire(s, "end")
        s.wait(70)
        packets = unpack(s)
        assert not any(p[0] == 3 for p in packets)
        assert packets[-1] == (2, 0, 0, 1365, 767)


def test_three_fingers_release_drag_before_scroll_and_single_tap_is_middle():
    with touch_page(mode="touch") as s:
        fire(s, "start", (0, 0))
        fire(s, "move", (12, 0))
        three = [(12, 0), (48, 0), (78, 0)]
        fire(s, "start", *three)
        fire(s, "move", *((x, 22) for x, _ in three))
        s.wait(115)
        fire(s, "end")
        fire(s, "start", *three)
        fire(s, "end")
        s.wait(130)
        packets = unpack(s)
        assert [p[0] for p in packets if p[0] != 1] == [2, 2, 4, 3]
        assert [p[2] for p in packets if p[0] == 2] == [1, 0]
        assert packets[-1][:3] == (3, 1, 0)


@pytest.mark.parametrize("selector", ["#tvCapWheel", "#tvEdgeScrollRail"])
def test_side_scroll_pause_and_cancel_are_final(selector):
    with touch_page(capsule=True) as s:
        for kind in ("end", "cancel"):
            fire(s, "start", (0, 0), target=selector)
            fire(s, "move", (0, -16), target=selector)
            if kind == "end":
                s.wait(130)
            fire(s, kind, target=selector)
            s.wait(160)
        events = s.verified_events()
        ends = [t for t, k, *_ in events if k in ("touchend", "touchcancel")]
        starts = [t for t, k, *_ in events if k == "touchstart"]
        assert len(starts) == len(ends) == 2
        assert commands(events)
        assert all(p[0] == 4 and any(a <= t < b for a, b in zip(starts, ends))
                   for t, p in commands(events))


def test_view_only_cancels_pressed_controls_and_repeat_timers():
    with touch_page(capsule=True) as s:
        for target in ("#btnCapLeft", "#btnCapRight", "#btnCapScrDn"):
            fire(s, "start", (0, 0), target=target)
            button(s, "btnLiveViewOnly")
            button(s, "btnLiveViewOnly")
            s.wait(310)
            fire(s, "end", target=target)
        s.wait(140)
        assert [p[:3] for p in unpack(s)] == [
            (2, 0, 1), (2, 0, 0), (2, 2, 1), (2, 2, 0), (4, 0, -120),
        ]


def test_one_finger_scrolling_preserves_distance_and_filters_sideways_noise():
    with touch_page(mode="touch", capsule=True) as s:
        button(s, "btnCapScrollMode")
        fire(s, "start", (0, 0))
        fire(s, "move", (1, 4))
        fire(s, "move", (0, 89))
        fire(s, "move", (1, 172))
        s.wait(142)
        fire(s, "end")
        s.wait(120)
        packets = unpack(s)
        scale = 1.25 * 1366 / s.visual()["width"]
        assert len(packets) >= 3
        assert all(p[0] == 4 and p[1] == 0 and 0 < p[2] <= 276 and p[2] % 120
                   and p[3:] == packets[0][3:] for p in packets)
        assert sum(p[2] for p in packets) == pytest.approx(scale*172, abs=1)


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_virtual_rates_produce_consistent_travel_and_stopping_time(size):
    from benchmarks.remote_touch_lab import replay_scroll

    with touch_page(mode="touch", size=size) as s:
        results = [replay_scroll(s, hz) for hz in (60, 90, 120)]
        for field, max_spread in (("drag_units", 1), ("coast_units", 2), ("coast_ms", 20)):
            values = [r[field] for r in results]
            assert min(values) > 0
            assert max(values) - min(values) <= max_spread
        assert max(r["max_packet_units"] for r in results) < 60


def test_single_finger_in_view_only_pans_zoomed_surface_without_remote_input():
    with touch_page(mode="touch") as s:
        button(s, "btnLiveViewOnly")
        s.two("start", trusted=False)
        s.two("move", radius=72, trusted=False)
        fire(s, "end")
        s.page.wait_for_function("labTouch.visual().scale === 2")
        start = s.visual()
        fire(s, "start", (0, 0))
        fire(s, "move", (42, 0))
        s.wait(125)
        fire(s, "end")
        s.page.wait_for_function("offset => labTouch.visual().x > offset + 40", arg=start["x"])
        assert s.visual()["x"] - start["x"] == pytest.approx(42, abs=1)
        assert not s.visual()["dragging"]
        assert unpack(s) == []


def test_switch_to_direct_touch_leaves_one_finger_scroll_mode():
    with touch_page(capsule=True) as s:
        button(s, "btnCapScrollMode")
        button(s, "btnFloatMode")
        s.tap()
        assert [p[:3] for p in unpack(s)] == [(3, 0, 0)]


def test_adding_a_second_finger_to_a_drag_releases_once_before_scrolling():
    with touch_page(mode="touch") as s:
        fire(s, "start", (-30, 8))
        fire(s, "move", (-10, 8))
        fire(s, "start", (-10, 8), (42, 8))
        fire(s, "move", (-10, -12), (42, -12))
        s.wait(105)
        fire(s, "end")
        s.wait(80)
        seq = unpack(s)
        assert [p[2] for p in seq if p[0] == 2] == [1, 0]
        assert [p[0] for p in seq if p[0] != 1] == [2, 2, 4]
        assert seq[-1][2] < 0 and not s.visual()["dragging"]


@pytest.mark.parametrize("mode,selector,button_index", [
    ("touch", "#btnCapLeft", 0), ("touch", "#btnCapRight", 2), ("trackpad", "#btnCapLeft", 0),
])
def test_one_thumb_holds_button_while_the_other_moves_pointer(mode, selector, button_index):
    with touch_page(size=LANDSCAPE, capsule=True, mode=mode) as s:
        box = s.page.locator(selector).bounding_box()
        control = (round(box["x"] + box["width"]/2) - s.x, round(box["y"] + box["height"]/2) - s.y)
        s.dispatch("start", control)
        s.dispatch("start", control, (0, 0))
        s.dispatch("move", control, (38, 0))
        s.dispatch("move", control, (61, 2))
        s.dispatch("end")
        s.wait(120)
        seq = unpack(s)
        assert [p[:3] for p in seq if p[0] != 1] == [
            (2, button_index, 1), (2, button_index, 0),
        ]
        assert any(p[0] == 1 for p in seq)
        assert seq[-1][:3] == (2, button_index, 0)
        assert seq[-1][3] > seq[0][3] and not s.visual()["dragging"]


def test_touch_flanks_stay_in_the_margins_and_yield_to_optional_scroll_rail():
    with touch_page(size=LANDSCAPE, capsule=True) as s:
        for _ in range(2):
            assert s.page.evaluate("""() => {
              const stage = document.getElementById('tvStage');
              const r = stage.getBoundingClientRect();
              const gap = (r.width - r.height*1366/768)/2;
              const inside = el => {
                const b = el.getBoundingClientRect();
                return b.top>=r.top && b.bottom<=r.bottom && b.width>0 &&
                  (b.left >= r.left && b.right<=r.left+gap || b.right<=r.right && b.left>=r.right-gap);
              };
              return stage.classList.contains('touch-flanks') && gap>48 &&
                ['tvMouseCapsule','tvFloatBar'].every(id => inside(document.getElementById(id)));
            }""")
            button(s, "btnPopEdgeRail")
            s.wait(60)
            assert s.page.locator("#tvEdgeScrollRail").is_visible()
            assert not s.page.locator("#tvStage.touch-flanks").count()
            button(s, "btnPopEdgeRail")
            # The hit box must move back without an off-screen transition.
            assert s.page.evaluate("""() => {
              const r = document.getElementById('tvStage').getBoundingClientRect();
              const b = document.getElementById('tvFloatBar').getBoundingClientRect();
              return b.top >= r.top && b.bottom <= r.bottom && b.right <= r.right;
            }""")
            s.wait(65)
        assert not unpack(s)


def test_paused_touch_viewer_never_falls_back_to_http_input():
    with touch_page(capsule=True, mode="touch") as s:
        sent = []
        s.page.on("request", lambda req: sent.append(req.url) if "/remote/input" in req.url else None)
        button(s, "btnLiveToggle")
        s.wait(120)
        fire(s, "start", (0, 0))
        fire(s, "move", (38, 0))
        fire(s, "end")
        s.tap(trusted=False)
        button(s, "btnCapHold")
        s.wait(180)
        assert not sent and not s.visual()["dragging"]


def _set_visible(page, visible):
    page.evaluate("""visible => {
        Object.defineProperties(document, {
          visibilityState: {configurable: true, value: visible ? 'visible' : 'hidden'},
          hidden: {configurable: true, value: !visible}
        });
        document.dispatchEvent(new Event('visibilitychange'));
    }""", visible)


@pytest.mark.parametrize("is_lab", [False, True])
def test_explicit_pause_survives_background_and_return(is_lab):
    with touch_page(mode="touch", video_lab=is_lab) as s:
        button(s, "btnLiveToggle")
        s.page.wait_for_function("!window.__chimeraWSStats")
        _set_visible(s.page, False)
        s.wait(80)
        _set_visible(s.page, True)
        s.wait(360)
        assert s.page.evaluate("!document.getElementById('btnLiveToggle').classList.contains('on')")
        assert s.page.evaluate("!window.__chimeraWSStats")


def test_background_cancels_inertia_and_release_cannot_click_on_return():
    with touch_page(mode="touch") as s:
        s.dispatch("start", (1, 0))
        s.dispatch("move", (40, 28))
        s.wait(60)
        _set_visible(s.page, False)
        s.wait(100)
        _set_visible(s.page, True)
        s.dispatch("end")
        s.wait(220)
        events = s.verified_events()
        pkts = [p for t, p in commands(events)]
        assert [(p[1], p[2]) for p in pkts if p[0] == 2] == [(0, 1), (0, 0)]
        assert not [p for p in pkts if p[0] in (3, 4)]
        assert not s.visual()["dragging"]


@pytest.mark.parametrize("resume", [False, True])
def test_late_mjpeg_metadata_cannot_restart_a_stopped_or_replaced_stream(resume):
    with touch_page(mode="touch") as s:
        # The synthetic PNG base may already have switched the viewer to Code.
        button(s, "btnLiveToggle")
        for _ in range(5):
            if s.page.locator("#btnLiveStreamMode").text_content() == "MJPEG":
                break
            button(s, "btnLiveStreamMode")
        assert s.page.locator("#btnLiveStreamMode").text_content() == "MJPEG"
        s.page.evaluate("""() => {
            const fetch = window.fetch;
            window.pendingMeta = [];
            window.streams = [];
            window.fetch = (url, options) => {
              if (String(url).startsWith('/remote/frame.jpg?'))
                return new Promise(resolve => pendingMeta.push(resolve));
              return fetch(url, options);
            };
            const src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
            Object.defineProperty(HTMLImageElement.prototype, 'src', {
              configurable: true,
              get: src.get,
              set(value) {
                if (String(value).startsWith('/remote/stream?')) streams.push(value);
                else src.set.call(this, value);
              }
            });
        }""")
        button(s, "btnLiveToggle")
        assert s.page.evaluate("pendingMeta.length") == 1
        button(s, "btnLiveToggle")
        if resume:
            button(s, "btnLiveToggle")
            assert s.page.evaluate("pendingMeta.length") == 2
            s.page.evaluate("pendingMeta[1](new Response(''))")
        s.page.evaluate("pendingMeta[0](new Response(''))")
        s.wait(100)
        assert s.page.evaluate("streams.length") == int(resume)
        assert s.page.evaluate("btnLiveToggle.classList.contains('on')") is resume


def test_explicit_pause_survives_switching_peer_or_panel():
    from chimera_tp.platform.remote_mobile_ui import render_remote_html

    html = render_remote_html(default_peer="fixture", peers=["fixture", "second"])
    with touch_page(mode="touch", html=html) as s:
        button(s, "btnLiveToggle")
        s.page.evaluate("""() => {
            const select = document.getElementById('peerSelect');
            select.value = 'second';
            select.dispatchEvent(new Event('change'));
        }""")
        assert s.page.evaluate("peerSelect.value") == "second"
        assert not s.page.evaluate("btnLiveToggle.classList.contains('on')")
        for panel in ("power", "live"):
            s.page.evaluate("tab => document.querySelector('.tbtn[data-tab=' + tab + ']').click()", panel)
        s.wait(120)
        assert not s.page.evaluate("btnLiveToggle.classList.contains('on')")
        assert not s.page.evaluate("window.__chimeraWSStats")


@pytest.mark.parametrize("is_lab", [False, True])
def test_background_socket_closure_resumes_only_the_running_viewer(is_lab):
    from benchmarks.remote_touch_lab import still
    from benchmarks.remote_video_lab import browser_viewer

    with browser_viewer(video_lab=is_lab, mobile=True, size=PORTRAIT) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(still())
        wire.ack(1)
        _set_visible(page, False)
        wire.close(1001, "network change")
        page.wait_for_function("!window.__chimeraWSStats")
        page.wait_for_timeout(1050)
        assert sessions.empty()
        _set_visible(page, True)
        next_wire = sessions.get(timeout=4)
        next_wire.send(still())
        next_wire.ack(1)
        assert page.evaluate("btnLiveToggle.classList.contains('on')")
        assert page.evaluate("window.__chimeraWSStats.drawn") == 1
        assert sessions.empty() and not errors


@pytest.mark.parametrize("is_lab", [False, True])
def test_touch_profile_keeps_view_only_pause_peer_and_monitor(is_lab):
    from urllib.parse import parse_qs, urlsplit

    from benchmarks.remote_video_lab import browser_viewer
    from chimera_tp.platform.remote_mobile_ui import render_remote_html

    html = render_remote_html(default_peer="fixture", peers=["fixture", "second"])
    with browser_viewer(html=html, video_lab=is_lab, mobile=True, size=PORTRAIT) as ctx:
        page, wire, sessions, errors = ctx
        page.evaluate("""() => {
          btnLiveToggle.click();
          btnLiveViewOnly.click();
          peerSelect.value = 'second';
          peerSelect.dispatchEvent(new Event('change'));
          liveMonitor.value = '2';
          liveMonitor.dispatchEvent(new Event('change'));
          btnFloatGear.click();
        }""")
        assert page.locator("#btnTouchProfile").is_visible()
        assert not page.locator("#btnTouchProfile").is_disabled()
        with page.expect_navigation(wait_until="load"):
            page.locator("#btnTouchProfile").tap()
        params = parse_qs(urlsplit(page.url).query)
        assert params.get("video") == (["legacy"] if is_lab else None)
        assert params["peer"] == ["second"] and params["monitor"] == ["2"]
        assert params["paused"] == ["1"] and params["view"] == ["only"]
        assert page.evaluate("btnLiveViewOnly.classList.contains('on')")
        assert page.evaluate("peerSelect.value") == "second"
        assert page.evaluate("liveMonitor.value") == "2"
        assert not page.evaluate("btnLiveToggle.classList.contains('on')")
        assert page.evaluate("document.body.classList.contains('video-lab-touch')") is not is_lab
        _set_visible(page, True)
        page.wait_for_timeout(260)
        assert sessions.empty() and not errors
        page.evaluate("btnLiveToggle.click()")
        resumed = sessions.get(timeout=4)
        assert resumed.query["monitor"] == ["2"] and resumed.query["peer"] == ["second"]
        assert page.evaluate("btnLiveViewOnly.classList.contains('on')")
        assert sessions.empty() and not errors


def test_switch_profile_never_discards_a_draft_or_enables_preview_controls():
    from benchmarks.remote_preview_page import preview_html
    from benchmarks.remote_video_lab import browser_viewer

    with touch_page(mode="touch") as s:
        original = s.page.url
        s.page.evaluate("tvCompText.value = 'Bản nháp chưa gửi'")
        button(s, "btnTouchProfile")
        s.wait(150)
        assert s.page.url == original
        assert s.page.evaluate("tvCompText.value") == "Bản nháp chưa gửi"
        assert "đang soạn" in s.page.locator("#toastMsg").text_content()

    with browser_viewer(html=preview_html("fixture"), mobile=True, size=LANDSCAPE) as ctx:
        page, wire, sessions, errors = ctx
        assert page.locator("#btnTouchProfile").is_hidden()
        assert page.locator("#btnTouchProfile").is_disabled()
        assert page.evaluate("btnLiveViewOnly.classList.contains('on')")
        assert sessions.empty() and not errors
