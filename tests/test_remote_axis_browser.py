"""Verify finger distances, format changes and control boundaries on loopback."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path

import pytest

from benchmarks.remote_touch_lab import (
    INIT, LANDSCAPE, PORTRAIT, TouchScreen, commands, replay_scroll, still,
)
from benchmarks.remote_video_lab import browser_viewer

pytest.importorskip("PIL.Image")
pw = pytest.importorskip("playwright.sync_api")
HELLO = b"\x57\x01\x01"


@pytest.fixture(scope="module", params=("chromium", "webkit"))
def engine(request):
    with pw.sync_playwright() as player:
        program = Path(getattr(player, request.param).executable_path)
        if request.param == "chromium":
            chrome = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            if os.getenv("CHIMERA_LAB_CHROME") or chrome.is_file():
                return request.param
        if not program.exists():
            pytest.skip("optional browser missing: " + request.param)
        return request.param


@contextmanager
def viewer(engine, size, *, hello=HELLO, lab=True, saved_mode="touch", saved_scroll=False):
    init = INIT.replace("__MODE__", saved_mode or "touch").replace("__CAPSULE__", "1")
    if saved_mode is None:
        init += "\nlocalStorage.removeItem('ch_tv_mode');"
    if saved_scroll:
        init += "\nlocalStorage.setItem('ch_tv_finger_scroll','1');"
    with browser_viewer(init=init, size=size, mobile=True, engine=engine, video_lab=lab) as context:
        page, wire, sessions, errors = context
        assert wire.query.get("axis") == (["1"] if lab else None)
        if hello:
            wire.send(hello)
        wire.send(still())
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.drawn === 1")
        page.wait_for_timeout(380)
        screen = TouchScreen(page, wire, cdp=engine == "chromium")
        screen.reset()
        posts = []
        page.on("request", lambda req: posts.append(req.url) if "/remote/input" in req.url else None)
        yield screen
        assert not errors and not posts and sessions.empty()


def switch(screen, mode):
    screen.page.evaluate("""value => {
      const option = document.querySelector('#tvScrollUnits');
      if (option.disabled) throw Error('missing negotiated pixel support');
      option.value = value;
      option.dispatchEvent(new Event('change', {bubbles:true}));
    }""", mode)


def button(screen, name):
    screen.page.evaluate("name => document.getElementById(name).click()", name)


def drag(screen, dx, dy, *, trusted=False):
    screen.dispatch("start", (-dx/2, -dy/2), trusted=trusted)
    for i in range(1, 9):
        screen.dispatch("move", (dx * (i/8-.5), dy * (i/8-.5)), trusted=trusted)
    screen.wait(140)
    screen.dispatch("end", trusted=trusted)
    screen.wait(90)
    return [p for _, p in commands(screen.verified_events())]


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_motion_follows_finger_in_both_directions(engine, size):
    with viewer(engine, size) as screen:
        control = screen.page.locator("#tvScrollUnits")
        assert control.is_enabled() and control.input_value() == "text"
        button(screen, "btnCapScrollMode")
        view = screen.visual()
        scale = max(1366 / view["width"], 768 / view["height"])
        for index, (kind, dx, dy) in enumerate([("text", 0, -72), ("pixels", 32, 0),
                                                ("text", 0, 48), ("pixels", -36, 0),
                                                ("gtk4", 0, -72), ("gtk4", 48, 0)]):
            if index:
                switch(screen, kind)
            packets = drag(screen, dx, dy, trusted=engine == "chromium")
            surface = kind in ("pixels", "gtk4")
            assert packets and all(p[:2] == (5, int(surface)) for p in packets)
            assert len({p[4:] for p in packets}) == 1 and -32768 not in packets[0][4:]
            assert all(0 < max(abs(p[2]), abs(p[3])) <= 2880 for p in packets)
            factor = 2.5 if kind == "gtk4" else 1
            assert sum(p[2] for p in packets) / 16 * factor == pytest.approx(-dx * scale, abs=.1)
            assert sum(p[3] for p in packets) / 16 * factor == pytest.approx(dy * scale, abs=.1)
        switch(screen, "legacy")
        packets = drag(screen, 0, -48)
        assert packets and all(p[0] == 4 and p[2] < 0 and p[2] % 120 for p in packets)


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_pixel_replay_has_refresh_independent_fling(engine, size):
    with viewer(engine, size) as screen:
        view = screen.visual()
        scale = max(1366 / view["width"], 768 / view["height"])
        for mode, unit, multiplier in (("text", 0, 1), ("pixels", 1, 1), ("gtk4", 1, 2.5)):
            switch(screen, mode)
            data = [replay_scroll(screen, rate, axis=unit) for rate in (60, 90, 120)]
            assert all(abs(r["drag_units"] / 16 * multiplier - 90 * scale) <= .1 for r in data)
            assert all(111 < r["coast_units"] / 16 * multiplier / scale < 114 for r in data)
            for field, spread in (("coast_units", 32), ("coast_ms", 20)):
                values = [r[field] for r in data]
                assert min(values) > 0 and max(values) - min(values) <= spread


@pytest.mark.parametrize("hello", [None, b"\x57\x02\x01", b"\x57\x01", HELLO + b"\0", b"\x57\x01\x02"])
def test_malformed_or_late_hello_keeps_legacy_input(engine, hello):
    with viewer(engine, PORTRAIT, hello=hello) as screen:
        screen.wire.send(HELLO)
        screen.wait(60)
        assert screen.page.locator("#tvScrollUnits").is_disabled()
        button(screen, "btnCapScrollMode")
        packets = drag(screen, 0, -40)
        assert packets and all(p[0] == 4 for p in packets)


def test_view_only_and_switching_units_cancel_any_queued_motion(engine):
    with viewer(engine, PORTRAIT) as screen:
        button(screen, "btnCapScrollMode")
        for control in ("units", "view"):
            screen.dispatch("start", (0, 60), trusted=False)
            screen.dispatch("move", (0, -64), trusted=False)
            if control == "view":
                button(screen, "btnLiveViewOnly")
                assert screen.page.locator("#tvScrollUnits").is_disabled()
            else:
                switch(screen, "pixels")
            screen.reset()
            screen.dispatch("move", (0, -70), trusted=False)
            screen.dispatch("end", trusted=False)
            screen.wait(140)
            assert not commands(screen.verified_events())
        assert not drag(screen, 0, -24)
        button(screen, "btnLiveViewOnly")
        assert screen.page.locator("#tvScrollUnits").input_value() == "pixels"
        packets = drag(screen, 0, -24)
        assert packets and all(p[:2] == (5, 1) for p in packets)


def test_legacy_viewer_ignores_unsolicited_pixel_protocol(engine):
    with viewer(engine, PORTRAIT, lab=False) as screen:
        assert screen.page.locator("#tvScrollUnits").is_disabled()
        assert screen.page.locator("#tvScrollUnitsRow").is_hidden()


def test_paused_pixel_stream_sends_no_http_scroll(engine):
    with viewer(engine, PORTRAIT) as screen:
        button(screen, "btnCapScrollMode")
        button(screen, "btnLiveToggle")
        screen.wait(120)
        assert screen.page.locator("#tvScrollUnits").is_disabled()
        screen.dispatch("start", (0, 20), trusted=False)
        screen.dispatch("move", (0, -20), trusted=False)
        screen.dispatch("end", trusted=False)
        screen.wait(120)
        assert not commands(screen.events())


def test_scaled_drag_and_rotation_use_the_visible_image(engine):
    with viewer(engine, PORTRAIT) as screen:
        screen.two("start", trusted=False)
        screen.two("move", radius=72, trusted=False)
        screen.dispatch("end", trusted=False)
        screen.page.wait_for_function("labTouch.visual().scale === 2")
        assert not commands(screen.verified_events())
        button(screen, "btnCapScrollMode")
        for width, height in (PORTRAIT, LANDSCAPE):
            if screen.size["width"] != width:
                screen.page.set_viewport_size({"width": width, "height": height})
                screen.page.wait_for_function("labTouch.visual().width > 600")
                screen.wait(170)
                screen.size = screen.page.viewport_size
                screen.x, screen.y = screen.center()
            state = screen.visual()
            assert state["scale"] == pytest.approx(2)
            scale = max(1366 / state["width"], 768 / state["height"]) / 2
            packets = drag(screen, 0, -64)
            assert packets and all(p[:3] == (5, 0, 0) for p in packets)
            assert sum(p[3] for p in packets) / 16 == pytest.approx(-64 * scale, abs=.1)
            assert all(abs(p[4] - 683) <= 3 and abs(p[5] - 384 - 32 * scale) <= 3 for p in packets)


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_direct_scroll_tap_and_brake_do_not_require_mode_changes(engine, size):
    with viewer(engine, size) as screen:
        trusted = engine == "chromium"
        button(screen, "btnCapScrollMode")
        assert screen.page.locator("#tvScrollUnits").is_enabled()
        screen.tap(0, 0, trusted=trusted)
        clicks = [p for _, p in commands(screen.verified_events())]
        assert len(clicks) == 1 and clicks[0][:3] == (3, 0, 0)
        assert abs(clicks[0][3] - 683) <= 3 and abs(clicks[0][4] - 384) <= 3
        assert screen.page.locator("#btnCapScrollMode").get_attribute("aria-pressed") == "true"
        screen.dispatch("start", (8, 5), trusted=False)
        screen.dispatch("move", (9, 6), trusted=False)
        screen.dispatch("end", trusted=False)
        assert [p[:3] for _, p in commands(screen.verified_events())] == [(3, 0, 0)]
        screen.dispatch("start", (0, 42), trusted=trusted)
        for y in (30, 18, 6, -6, -18, -30, -42):
            screen.wait(12)
            screen.dispatch("move", (0, y), trusted=trusted)
        screen.dispatch("end", trusted=trusted)
        screen.wait(86)
        scroll = commands(screen.verified_events())
        assert len(scroll) > 7 and all(p[0] == 5 for _, p in scroll)
        screen.tap(0, 0, trusted=trusted)
        screen.wait(135)
        events = screen.verified_events()
        start = next(e[0] for e in events if e[1] == "touchstart")
        assert not [(t, p) for t, p in commands(events) if t >= start]
        screen.tap(12, -12, trusted=trusted)
        screen.tap(12, -12, trusted=trusted)
        assert [p[:3] for _, p in commands(screen.verified_events())] == [(3, 0, 0), (3, 0, 0)]


def test_direct_scroll_does_not_turn_holds_edges_or_cancel_into_taps(engine):
    with viewer(engine, PORTRAIT) as screen:
        button(screen, "btnCapScrollMode")
        screen.tap(0, 150, trusted=False)
        screen.dispatch("start", (0, 0), trusted=False)
        screen.wait(460)
        screen.dispatch("end", trusted=False)
        screen.dispatch("start", (0, 0), trusted=False)
        screen.dispatch("cancel", trusted=False)
        assert not commands(screen.verified_events())
        screen.dispatch("start", (0, 0), trusted=False)
        switch(screen, "gtk4")
        screen.dispatch("end", trusted=False)
        assert not commands(screen.verified_events())
        screen.dispatch("start", (0, 0), trusted=False)
        button(screen, "btnLiveViewOnly")
        screen.dispatch("end", trusted=False)
        screen.tap(0, 0, trusted=False)
        assert not commands(screen.verified_events())


def test_trackpad_scroll_remains_scroll_only(engine):
    with viewer(engine, PORTRAIT) as screen:
        button(screen, "btnFloatMode")
        button(screen, "btnCapScrollMode")
        screen.tap(0, 0, trusted=False)
        assert not commands(screen.verified_events())
        packets = drag(screen, 0, -32)
        assert packets and all(p[:2] == (5, 0) and p[4:] == (-32768, -32768) for p in packets)


def test_first_use_and_lab_preferences_are_separate_from_standard_viewer(engine):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        assert screen.page.locator("#liveInputMode").input_value() == "touch"
        scroll = screen.page.locator("#btnCapScrollMode")
        assert scroll.get_attribute("aria-pressed") == "true"
        screen.tap(trusted=engine == "chromium")
        assert [p[:3] for _, p in commands(screen.verified_events())] == [(3, 0, 0)]
        packets = drag(screen, 0, -48)
        assert packets and all(p[0] == 5 for p in packets)
        button(screen, "btnCapScrollMode")
        assert scroll.get_attribute("aria-pressed") == "false"
        assert screen.page.evaluate("localStorage.getItem('ch_tv_finger_scroll')") == "0"
        packets = drag(screen, 0, 32)
        assert packets[0][:3] == (2, 0, 1) and packets[-1][:3] == (2, 0, 0)
        button(screen, "btnCapScrollMode")
        assert screen.page.evaluate("localStorage.getItem('ch_tv_finger_scroll')") == "1"
        button(screen, "btnFloatMode")
        assert scroll.get_attribute("aria-pressed") == "false"
        button(screen, "btnFloatMode")
        assert scroll.get_attribute("aria-pressed") == "true"

    with viewer(engine, PORTRAIT, saved_mode="touch", lab=False, hello=None, saved_scroll=True) as screen:
        packets = drag(screen, 0, 32)
        assert packets[0][:3] == (2, 0, 1) and packets[-1][:3] == (2, 0, 0)


def test_switch_from_swipe_to_hold_and_release_stays_ordered(engine):
    with viewer(engine, PORTRAIT, saved_scroll=True) as screen:
        assert screen.page.locator("#btnCapScrollMode").get_attribute("aria-pressed") == "true"
        box = screen.page.locator("#btnCapLeft").bounding_box()
        control = (round(box["x"] + box["width"] / 2) - screen.x,
                   round(box["y"] + box["height"] / 2) - screen.y)
        trusted = engine == "chromium"
        # Keep the first contact on the button. The moving thumb must own
        # a different identifier, including in WebKit's synthetic events.
        screen.dispatch("start", control, trusted=trusted, selector="#btnCapLeft")
        screen.dispatch("start", control, (-16, 0), trusted=trusted)
        screen.dispatch("move", control, (14, 4), trusted=trusted)
        screen.dispatch("move", control, (38, 6), trusted=trusted)
        if not trusted:
            screen.dispatch("end", control, trusted=False)
        screen.dispatch("end", trusted=trusted, selector="#btnCapLeft")
        screen.wait(80)
        packets = [p for _, p in commands(screen.verified_events())]
        assert [p[:3] for p in packets if p[0] != 1] == [(2, 0, 1), (2, 0, 0)]
        assert any(p[0] == 1 for p in packets)


def release_at(screen, dx, dy, *, finger=1, cancel=False):
    """Deliver a final coordinate absent from the last scripted touchmove."""
    screen.page.evaluate("""([x, y, id, cancel]) => {
      const target = document.getElementById('tvStage');
      const factory = typeof document.createTouchList === 'function' &&
                      typeof document.createTouch === 'function';
      const contact = factory
        ? document.createTouch(window, target, id, x, y, x, y)
        : new Touch({identifier: id, target, clientX:x, clientY:y, pageX:x, pageY:y});
      const list = (...items) => factory ? document.createTouchList(...items) : items;
      target.dispatchEvent(new TouchEvent(cancel ? 'touchcancel' : 'touchend', {
        touches: list(), targetTouches: list(), changedTouches: list(contact),
        bubbles: true, cancelable: true
      }));
    }""", [screen.x + dx, screen.y + dy, finger, cancel])


def test_last_contact_carries_the_remaining_swipe_without_new_inertia(engine):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        v = screen.visual()
        scale = max(1366 / v["width"], 768 / v["height"])
        for first_move in (None, 8, -4, -12):
            screen.dispatch("start", (0, 20), trusted=False)
            if first_move is not None:
                screen.dispatch("move", (0, first_move), trusted=False)
                screen.wait(105)
            release_at(screen, 0, -12)
            screen.wait(85)
            events = screen.verified_events()
            packets = [p for _, p in commands(events)]
            assert packets and all(p[:2] == (5, 0) for p in packets)
            assert all(p[2] == 0 for p in packets)
            assert sum(p[3] for p in packets) / 16 == pytest.approx(-32 * scale, abs=.1)
            screen.wait(60)
            assert not commands(screen.verified_events())


def test_final_touch_never_replays_stale_or_cancelled_input(engine):
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        screen.dispatch("start", (0, 0), trusted=False)
        release_at(screen, 24, 0, cancel=True)
        screen.dispatch("start", (0, 0), trusted=False)
        release_at(screen, 24, 0, finger=11)
        screen.dispatch("start", (0, 0), trusted=False)
        switch(screen, "gtk4")
        release_at(screen, 24, 0)
        assert not commands(screen.verified_events())
        screen.dispatch("start", (0, 0), trusted=False)
        release_at(screen, 1, -1)
        assert [p[:3] for _, p in commands(screen.verified_events())] == [(3, 0, 0)]
        screen.dispatch("start", (0, 0), trusted=False)
        button(screen, "btnLiveViewOnly")
        release_at(screen, -16, 0)
        assert not commands(screen.verified_events())


def inspect_toolbar(page, selector, end=False):
    page.locator(selector).evaluate(
        "(bar, end) => bar.scrollLeft = end ? bar.scrollWidth : 0", end
    )
    page.wait_for_timeout(90)
    return page.locator(selector).evaluate("""bar => {
      const r = bar.getBoundingClientRect();
      const controls = [...bar.querySelectorAll('button,select,.tv-ctx-tag')].filter(
        node => node.offsetWidth && node.offsetHeight
      );
      const visible = [], clipped = [], blocked = [], crowded = [];
      let right = 0;
      for (const node of controls) {
        const b = node.getBoundingClientRect();
        if (b.left >= r.right - 1 || b.right <= r.left + 1) continue;
        const id = node.id || node.textContent;
        if (b.left < r.left - 1 || b.right > r.right + 1) clipped.push(id);
        if (node.matches('button,select') && (b.height < 33 || b.width < 33)) crowded.push(id);
        const hit = document.elementFromPoint(b.left + b.width/2, b.top + b.height/2);
        if (right > b.left + .2 || !node.contains(hit)) blocked.push(id);
        visible.push(id);
        right = b.right;
      }
      return {visible, blocked, clipped, crowded,
              bounds:[r.left, r.top, r.right, r.bottom],
              total:controls.length, travel:bar.scrollWidth - bar.clientWidth};
    }""")


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE, (667, 375), (320, 568), (568, 320)])
def test_action_rows_after_rotation_have_whole_touch_targets(engine, size):
    with viewer(engine, size, saved_mode=None) as screen:
        page = screen.page
        initial = screen.visual()
        for width, height in (size, size[::-1]):
            if width != size[0]:
                page.set_viewport_size({"width": width, "height": height})
                screen.wait(240)
            stage = screen.visual()
            assert stage["scale"] == initial["scale"]
            for selector, first, last in (
                (".tv-inline-bar", "btnLiveToggle", "btnLiveFull"),
                ("#tvContextBar", "tvCtxApp", "btnClipSyncToggle"),
            ):
                for end in (False, True):
                    result = inspect_toolbar(page, selector, end)
                    assert not result["clipped"] and not result["blocked"], result
                    assert not result["crowded"], result
                    left, top, right, bottom = result["bounds"]
                    assert 0 <= left < right <= width + 1
                    assert 0 <= top < bottom <= stage["top"] + 1
                    assert (last if end else first) in result["visible"], result
                    assert len(result["visible"]) >= 2
            for field in ("#liveMonitor", "#peerSelect"):
                assert page.locator(field).evaluate(
                    "el => getComputedStyle(el).getPropertyValue('appearance')"
                ) == "none"
        assert not commands(screen.verified_events())


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_swiping_actions_never_scrolls_remote_desktop(engine, size):
    with viewer(engine, size, saved_mode=None) as screen:
        initial = screen.visual()
        for selector in ("#tvContextBar", ".tv-inline-bar"):
            row = inspect_toolbar(screen.page, selector)
            left, top, right, bottom = row["bounds"]
            y = (top + bottom)/2 - screen.y
            for index in range(11):
                x = right - (right - left) * (.17 + .066 * index)
                screen.dispatch("move" if index else "start", (x - screen.x, y),
                                trusted=engine == "chromium", selector=selector)
                screen.wait(16)
            screen.dispatch("end", trusted=engine == "chromium", selector=selector)
            if row["travel"] > 2 and engine == "chromium":
                screen.page.wait_for_function(
                    "s => document.querySelector(s).scrollLeft > 2", arg=selector, timeout=1700
                )
            screen.wait(200)
            assert not commands(screen.verified_events())
            after = screen.visual()
            assert all(after[k] == initial[k] for k in ("x", "y", "scale", "left", "top"))


@pytest.mark.parametrize("size", [PORTRAIT, LANDSCAPE])
def test_visible_fling_survives_brief_frame_stalls_without_catch_up_burst(engine, size):
    with viewer(engine, size) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for rate in (60, 90, 120):
            smooth = replay_scroll(screen, rate, axis=0)
            for gap in (100, 400 / 3, 150):
                delayed = replay_scroll(screen, rate, axis=0, gap=gap)
                assert delayed["coast_units"] == pytest.approx(smooth["coast_units"], abs=2)
                assert 0 < delayed["max_after_gap"] / 16 / scale <= 4.1
                assert smooth["coast_ms"] - 2 <= delayed["coast_ms"] <= smooth["coast_ms"] + gap + 2


def test_webview_late_frame_stamp_with_continuous_delivery_keeps_momentum(engine):
    # A real WebView 110 trace. Frame starts jump by 216.67 ms while
    # dispatches are 95 ms apart. All callbacks are still being serviced.
    delivered = [
        (11.4, 12.2), (28.06, 29), (44.73, 45.6), (61.4, 62.3),
        (78.06, 105.3), (94.73, 139.3), (128.06, 301.5), (344.73, 396.5),
    ]
    with viewer(engine, LANDSCAPE) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            ref = replay_scroll(screen, hz, axis=0)
            lag = replay_scroll(screen, hz, axis=0, delivery=delivered)
            assert lag["coast_units"] == pytest.approx(ref["coast_units"], abs=2)
            assert 0 < lag["max_after_gap"] / 16 / scale < 9
            assert lag["coast_ms"] < ref["coast_ms"] + 400


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_lift_delivery_delay_is_distinct_from_a_suspended_frame(engine, contacts):
    # Android 15 WebView trace. The device stamped lift at 463 ms, the
    # event ran at 553.5 and the first rAF callback ran at 692.1 ms. No
    # individual interruption exceeded 180 ms. Finger travel ended at 440.
    observed = [
        (0, 2.4), (19, 35.8), (51, 53.8), (52, 69.8), (68, 89.4),
        (102, 126.3), (135, 165.1), (152, 172.2), (169, 186.3),
        (201, 205.1), (203, 227), (219, 238.8), (237, 255), (253, 271.5),
        (270, 303.4), (300, 456.5), (398, 548.6),
    ]
    trace = [(t, seen, round(t * 96 / 440, 3)) for t, seen in observed]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def coast(lift, seen, delivery):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*trace, (lift, seen, 96)], delivery=delivery)
                return (result["drag_units"] + result["coast_units"]) / (16 * scale) - 96

            ref = coast(463, 553.5, [])
            assert 39 < ref < 54
            assert coast(463, 553.5, [(80.9, 138.6)]) == pytest.approx(ref, abs=1)
            # No handler (including the 8 ms flush timer) runs during
            # simulated suspension. If the lift ran just 4.9 ms after the
            # move the 9.16 px still queued must be cancelled, never replayed.
            queued = trace[-1][-1] - 96
            assert coast(463, 553.5, [(80.9, 207)]) == pytest.approx(queued, abs=.5)
            # Leave room to dispatch the endpoint before suspension.
            # Either a stale first frame or stale lift alone stops inertia.
            assert coast(463, 559, [(80.9, 207)]) == pytest.approx(0, abs=.1)
            assert coast(463, 680, [(11, 15)]) == pytest.approx(0, abs=.1)
            assert coast(481, 559, [(80.9, 138.6)]) == pytest.approx(0, abs=.1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_compositor_stall_uses_timers_only_while_the_page_is_responsive(engine, contacts):
    # WebView 110 delivered two consecutive frames 199.4 ms apart. Preserve
    # the glide when timers run, never replay after a real pause or a brake.
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def play(timers, gap=199.4):
                return replay_scroll(screen, hz, axis=0, contacts=contacts, gap=gap, timers=timers)

            ref = play("responsive", 0)
            gliding = play("responsive")
            assert gliding["coast_units"] == pytest.approx(ref["coast_units"], abs=2)
            assert 4 <= gliding["while_stalled"] <= 13
            assert 0 < gliding["max_after_gap"] / 16 / scale < 4.1
            assert ref["coast_ms"] - 2 <= gliding["coast_ms"] <= ref["coast_ms"] + 55

            frozen = play("frozen")
            assert frozen["while_stalled"] == frozen["max_after_gap"] == 0
            braking = play("brake")
            assert braking["while_stalled"] > 0
            assert braking["after_brake"] == 0
            # A responsive timer must not keep sending to an invisible
            # remote surface indefinitely if the display never catches up.
            lost = play("responsive", 1000)
            assert 334 < lost["coast_ms"] <= 574
            assert lost["coast_units"] < ref["coast_units"]


def test_early_timer_never_advances_a_stale_frame_twice(engine):
    with viewer(engine, PORTRAIT) as screen:
        for hz in (60, 90, 120):
            ref = replay_scroll(screen, hz, axis=0, timers="responsive")
            # Two stale compositor timestamps arrive after a timer ran.
            delayed = replay_scroll(screen, hz, axis=0, timers="responsive",
                                    delivery=[(4, 60), (10, 79), (81, 81)])
            assert delayed["coast_units"] == pytest.approx(ref["coast_units"], abs=2)
            assert ref["coast_ms"] - 8 <= delayed["coast_ms"] <= ref["coast_ms"] + 45


def test_webview_stale_frame_cannot_hide_a_real_dispatch_pause(engine):
    # A stale rAF timestamp also must not keep a suspended session moving.
    with viewer(engine, PORTRAIT) as screen:
        for hz in (60, 90, 120):
            late = replay_scroll(screen, hz, axis=0, delivery=[(15, 18), (32, 250), (48, 400)])
            assert late["coast_ms"] == 18
            assert late["max_after_gap"] == 0
            first = replay_scroll(screen, hz, axis=0, delivery=[(15, 250)])
            assert first["coast_units"] == 0


def test_stall_must_not_replay_after_braking_or_a_long_interruption(engine):
    with viewer(engine, PORTRAIT) as screen:
        for gap, brake in ((400 / 3, True), (150, True), (250, False), (1000, False)):
            result = replay_scroll(screen, 60, axis=0, gap=gap, brake=brake)
            assert 300 < result["coast_ms"] <= 334
            assert result["max_after_gap"] == 0


def test_coalesced_contact_only_carries_a_confirmed_velocity(engine):
    with viewer(engine, LANDSCAPE) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        # 90 CSS px in 200 ms, integrated until the stop threshold.
        coast = (90 / 12 - .18) / .065
        for hz in (60, 90, 120):
            reference = replay_scroll(screen, hz, axis=0)
            assert reference["coast_units"] / (16 * scale) == pytest.approx(coast, abs=.5)
            for gap in (100, 400 / 3):
                merged = replay_scroll(screen, hz, axis=0, missing=gap)
                assert merged["drag_units"] == pytest.approx(reference["drag_units"], abs=2)
                assert merged["coast_units"] == pytest.approx(coast * scale * 16, abs=2)
            # A small movement after a hold or an uncorroborated jump must
            # deliver the drag only. Neither should restart a stale fling.
            for gap, offset in ((400 / 3, 57), (400 / 3, -8), (550 / 3, 16)):
                interrupted = replay_scroll(screen, hz, axis=0, missing=gap, offset=offset)
                assert interrupted["drag_units"] / 16 / scale == pytest.approx(90-offset, abs=.1)
                assert interrupted["coast_units"] == 0


def release_contacts(screen, removed, active=(), *, cancel=False):
    """TouchEvent carries the lift positions separately from the active list."""
    screen.page.evaluate("""([origin, removed, active, cancel]) => {
      const target = document.getElementById("tvStage");
      const factory = typeof document.createTouchList === "function" &&
                      typeof document.createTouch === "function";
      const list = points => {
        const contacts = points.map(([id, dx, dy]) => {
          const x = origin[0] + dx, y = origin[1] + dy;
          return factory ? document.createTouch(window, target, id, x, y, x, y)
            : new Touch({identifier:id, target, clientX:x, clientY:y, pageX:x, pageY:y});
        });
        return factory ? document.createTouchList(...contacts) : contacts;
      };
      target.dispatchEvent(new TouchEvent(cancel ? 'touchcancel' : 'touchend', {
        touches:list(active), targetTouches:list(active), changedTouches:list(removed),
        bubbles:true, cancelable:true
      }));
    }""", [[screen.x, screen.y], removed, active, cancel])


def staggered_pair_tap(screen):
    """Land and lift each finger separately, as on a physical touchscreen."""
    screen.dispatch("start", (-36, 0), trusted=False)
    screen.wait(10)
    screen.two("start", trusted=False)
    screen.wait(40)
    release_contacts(screen, [(1, -36, 0)], [(2, 36, 0)])
    screen.wait(10)
    release_contacts(screen, [(2, 36, 0)])


@pytest.mark.parametrize("second", ["pair", "single"])
def test_contact_chain_staggered_pair_then_second_tap(engine, second):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        staggered_pair_tap(screen)
        screen.wait(60)
        if second == "pair":
            staggered_pair_tap(screen)
        else:
            screen.dispatch("start", (-36, 0), trusted=False)
            screen.wait(40)
            release_contacts(screen, [(1, -36, 0)])
        # Wait past the delayed context click and the local zoom animation.
        screen.wait(575)
        packets = [p[:3] for _, p in commands(screen.verified_events())]
        if second == "pair":
            assert not packets
            assert screen.visual()["scale"] == pytest.approx(2.4, abs=.012)
        else:
            assert packets == [(3, 0, 0)]
            assert screen.visual()["scale"] == pytest.approx(1)


@pytest.mark.parametrize("second_hold,expected_zoom", [(150, 2.4), (310, 1)])
def test_pair_deadline_is_decided_on_contact_but_still_requires_a_tap(engine, second_hold, expected_zoom):
    # The second pair lands at +220 ms. A 150 ms hold is still a tap
    # although its final lift falls well after the 300 ms click deadline.
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        screen.page.evaluate("""([x,y,hold]) => {
            const a = {id:1, x:x-36, y}, b = {id:2, x:x+36, y};
            const base = performance.now() - 590;
            const stamp = Object.getOwnPropertyDescriptor(performance, 'now');
            const send = (kind, active, lifted, dt) => {
                Object.defineProperty(performance, 'now', {
                    value: () => base + dt, configurable:true
                });
                labTouch.dispatch([kind, active, '#tvStage', base + dt, lifted]);
            };
            try {
                send('touchstart', [a,b], [], 0);
                send('touchend', [], [a,b], 45);
                send('touchstart', [a], [], 245);
                send('touchstart', [a,b], [], 265);
                send('touchend', [], [a,b], 265 + hold);
            } finally {
                if (stamp) Object.defineProperty(performance, 'now', stamp);
                else delete performance.now;
            }
        }""", [screen.x, screen.y, second_hold])
        screen.wait(575)
        assert not commands(screen.verified_events())
        assert screen.visual()["scale"] == pytest.approx(expected_zoom, abs=.012)


@pytest.mark.parametrize("reduced", [False, True])
def test_touch_zoom_uses_elapsed_time_after_missing_frames(engine, reduced):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        screen.page.emulate_media(reduced_motion="reduce" if reduced else "no-preference")
        samples = screen.page.evaluate("""async ([x,y]) => {
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const raf = window.requestAnimationFrame;
            const desc = Object.getOwnPropertyDescriptor(performance, 'now');
            const base = performance.now();
            let at = base, queue = [];
            const pair = [{id:1,x:x-36,y}, {id:2,x:x+36,y}];
            const fire = (t,down) => {
                at = base+t;
                labTouch.dispatch([down ? 'touchstart' : 'touchend',
                    down ? pair : [], '#tvStage', at, down ? [] : pair]);
            };
            try {
                Object.defineProperty(performance, 'now', {value:()=>at, configurable:true});
                window.requestAnimationFrame = fn => queue.push(fn);
                fire(0,true);
                fire(30,false);
                fire(80,true);
                fire(110,false);
                return [16,120,260].map(dt => {
                    at = base+110+dt;
                    const work = queue.splice(0);
                    for (const fn of work) fn(at);
                    return labTouch.visual().scale;
                });
            } finally {
                window.requestAnimationFrame = raf;
                if (desc) Object.defineProperty(performance, 'now', desc);
                else delete performance.now;
                queue.forEach(fn => raf.call(window, fn));
            }
        }""", [screen.x, screen.y])
        if reduced:
            assert all(abs(v - 2.4) < .012 for v in samples)
        else:
            assert 1 < samples[0] < samples[1] < samples[2]
            assert samples[1] == pytest.approx(2.225, abs=.012)
        assert samples[-1] == pytest.approx(2.4, abs=.012)
        screen.wait(335)
        assert not commands(screen.verified_events())


@pytest.mark.parametrize("change", ["replace", "add"])
def test_contact_chain_pinch_keeps_local_zoom_when_contacts_change(engine, change):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        screen.two("start", trusted=False)
        screen.two("move", radius=72, trusted=False)
        if change == "replace":
            release_contacts(screen, [(2, 72, 0)], [(1, -72, 0)])
            screen.wait(20)
            # TouchScreen.dispatch renumbers by index. Preserve the surviving
            # finger's ID and give the replacement a distinct ID at the same spot.
            active = [(1, -72, 0), (3, 72, 0)]
            points = [{"id": i, "x": screen.x+x, "y": screen.y+y} for i, x, y in active]
            screen.page.evaluate("args => labTouch.dispatch(args)", ["touchstart", points, "#tvStage"])
        else:
            active = [(1, -72, 0), (2, 72, 0), (3, 0, 0)]
            screen.dispatch("start", *((x, y) for _, x, y in active), trusted=False)
        screen.wait(30)
        release_contacts(screen, active)
        screen.wait(365)
        assert not commands(screen.verified_events())
        assert screen.visual()["scale"] == pytest.approx(2, abs=.012)


def test_contact_chain_adding_a_finger_during_scroll_sends_only_scroll(engine):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        screen.dispatch("start", (-36, 0), trusted=False)
        screen.dispatch("move", (-36, -25), trusted=False)
        screen.wait(30)
        screen.two("start", dy=-25, trusted=False)
        screen.wait(30)
        release_contacts(screen, [(1, -36, -25), (2, 36, -25)])
        screen.wait(365)
        packets = [p for _, p in commands(screen.verified_events())]
        assert packets and all(p[:3] == (5, 0, 0) for p in packets)
        assert sum(p[3] for p in packets) < 0


@pytest.mark.parametrize("contacts, button_code", [(2, 2), (3, 1)])
def test_contact_chain_clean_group_tap_clicks_once(engine, contacts, button_code):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        if contacts == 2:
            staggered_pair_tap(screen)
        else:
            screen.dispatch("start", (-36, 0), trusted=False)
            screen.wait(10)
            screen.two("start", trusted=False)
            screen.wait(10)
            screen.dispatch("start", (-36, 0), (36, 0), (0, 0), trusted=False)
            screen.wait(30)
            release_contacts(screen, [(1, -36, 0), (2, 36, 0), (3, 0, 0)])
        screen.wait(365)
        assert [p[:3] for _, p in commands(screen.verified_events())] == [(3, button_code, 0)]
        assert screen.visual()["scale"] == pytest.approx(1)


@pytest.mark.parametrize("contacts", [2, 3])
def test_group_lift_keeps_final_scroll_and_never_creates_a_click_or_new_fling(engine, contacts):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        v = screen.visual()
        scale = max(1366 / v["width"], 768 / v["height"])
        xs = (-36, 36) if contacts == 2 else (-36, 0, 36)
        for split, moved in [(False, False), (True, False), (True, True), (False, True)]:
            screen.dispatch("start", *((x, 20) for x in xs), trusted=False)
            if moved:
                screen.dispatch("move", *((x, 12) for x in xs), trusted=False)
                screen.wait(100)
            final = [(i+1, x, -12) for i, x in enumerate(xs)]
            if split:
                release_contacts(screen, final[-1:], final[:-1])
                # Remaining fingers can move after the group gesture ended.
                # Never count that extra movement as part of the old scroll.
                release_contacts(screen, [(i, x, -26) for i, x, _ in final[:-1]])
            else:
                release_contacts(screen, list(reversed(final)))
            screen.wait(345)
            packets = [p for _, p in commands(screen.verified_events())]
            assert packets and all(p[:3] == (5, 0, 0) for p in packets)
            assert sum(p[3] for p in packets) / 16 == pytest.approx(-32 * scale, abs=.1)


def test_group_lift_handles_pinch_and_last_local_pan_without_remote_input(engine):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        screen.two("start", trusted=False)
        release_contacts(screen, [(2, 72, 0)], [(1, -72, 0)])
        screen.wait(90)
        zoom = screen.visual()
        assert zoom["scale"] == pytest.approx(2)
        release_contacts(screen, [(1, -42, 0)])
        screen.wait(345)
        after = screen.visual()
        assert after["scale"] == zoom["scale"]
        assert after["x"] == pytest.approx(zoom["x"]+30, abs=.5)
        assert not commands(screen.verified_events())


def test_group_lift_rejects_missing_duplicate_switched_and_cancelled_contacts(engine):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        for ids in ((1, 8), (1, 1), (1,), (2, 3, 4)):
            screen.two("start", trusted=False)
            release_contacts(screen, [(fid, -36 if i == 0 else 36, 0) for i, fid in enumerate(ids)])
            screen.wait(345)
            assert not commands(screen.verified_events())
        screen.two("start", trusted=False)
        release_contacts(screen, [(1, -36, 35), (2, 36, 35)], cancel=True)
        screen.two("start", trusted=False)
        switch(screen, "gtk4")
        release_contacts(screen, [(1, -36, -30), (2, 36, -30)])
        screen.wait(345)
        assert not commands(screen.verified_events())


@pytest.mark.parametrize("contacts", [2, 3])
def test_group_lift_does_not_click_if_a_remaining_finger_moves_out_and_back(engine, contacts):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        xs = (-36, 36) if contacts == 2 else (-36, 0, 36)
        for move in (True, False):
            screen.dispatch("start", *((x, 0) for x in xs), trusted=False)
            active = [(i+1, x, 0) for i, x in enumerate(xs[:-1])]
            release_contacts(screen, [(contacts, xs[-1], 0)], active)
            if move:
                screen.dispatch("move", *((x, -15) for x in xs[:-1]), trusted=False)
                release_contacts(screen, active)
            else:
                release_contacts(screen, [(i, x, -15) for i, x, _ in active])
            screen.wait(365)
            assert not commands(screen.verified_events())


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_lift_only_last_sample_can_confirm_but_never_invent_momentum(engine, contacts):
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        coast = (90 / 12 - .18) / .065
        for hz in (60, 90, 120):
            normal = replay_scroll(screen, hz, axis=0, contacts=contacts)
            assert normal["coast_units"] / (16 * scale) == pytest.approx(coast, abs=.5)
            for previous_gap in (0, 45):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, missing=45,
                                       prior_gap=previous_gap, lift=True)
                assert result["drag_units"] == pytest.approx(normal["drag_units"], abs=2)
                assert result["coast_units"] / (16 * scale) == pytest.approx(coast, abs=.6)
            # A slower, inconsistent last displacement still moves exactly once.
            # It cannot restore full speed or resurrect a fling after a hold.
            slower = replay_scroll(screen, hz, axis=0, contacts=contacts, missing=45, lift=True, offset=15)
            assert slower["drag_units"] / (16 * scale) == pytest.approx(75, abs=.1)
            assert slower["coast_units"] < .6 * normal["coast_units"]
            for gap in (80, 135, 200):
                held = replay_scroll(screen, hz, axis=0, contacts=contacts, missing=gap, lift=True)
                assert held["drag_units"] / (16 * scale) == pytest.approx(90, abs=.1)
                assert held["coast_units"] == 0


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_delayed_android_lift_preserves_real_dwell_after_a_coalesced_move(engine, contacts):
    # Measured in the Android 15 lab. The 96 CSS px drag lasted 440 ms.
    # Its last 4.36 px arrived at lift. The device stamped that event 30 ms
    # after reaching the endpoint. Handler delays are on a separate clock.
    observed = [
        (0, 0), (20, 35.3), (36, 52.3), (53, 69.4), (70, 86.5),
        (87, 103.6), (103, 119.4), (120, 136.2), (137, 152.1), (153, 169),
        (170, 185.6), (187, 202.5), (203, 219.3), (220, 236.5), (236, 253.7),
        (253, 270), (270, 285.8), (286, 302.8), (303, 319.3), (320, 335.8),
        (337, 352.5), (353, 369.1), (370, 448.6), (420, 496.6),
    ]
    trace = [(t, observed_at, round(t * 96 / 440, 3)) for t, observed_at in observed]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def run(*tail):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*trace, *tail])
                assert result["drag_units"] / (16 * scale) == pytest.approx(tail[-1][2], abs=1)
                return result["coast_units"] / (16 * scale)

            # Compare the inferred dwell with an explicit sample at rest.
            explicit = run((440, 505, 96), (470, 513, 96))
            merged = run((470, 513, 96))
            assert 33 < explicit < 48
            assert merged == pytest.approx(explicit, abs=6)
            assert 0 < run((485, 520, 96)) < merged
            assert run((500, 526, 96)) == 0
            assert run((470, 513, trace[-1][2])) < .7 * merged


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_merged_drag_needs_independent_lift_motion_after_a_long_gap(engine, contacts):
    # Android 15 WebView landscape. A 196 ms device gap ends at 396 ms.
    # Delivery times differ from device stamps by up to 60 ms. The lift
    # contains another 9.6 CSS pixels, followed by a 6 ms dwell.
    events = [
        (0, 2.6), (21, 39.3), (38, 59.6), (58, 86.7), (88, 117.3),
        (111, 134.6), (127, 162), (151, 180.3), (177, 204.6), (200, 236),
    ]
    start = [(t, delivered, round(t * 96 / 440, 3)) for t, delivered in events]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        # WebKit 18 quantizes both endpoints to whole CSS pixels. Measure
        # drag from the actual DOM contacts, independently of wheel output.
        screen.page.evaluate("""() => {
            document.addEventListener('touchstart', e => {
                window.dragStart = e.touches[0].clientY;
                window.dragPixels = null;
            }, true);
            document.addEventListener('touchend', e => {
                window.dragPixels = window.dragStart - e.changedTouches[0].clientY;
            }, true);
        }""")
        for hz in (60, 90, 120):
            def run(prefix, end, lift):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*prefix, end, lift])
                drag = screen.page.evaluate("window.dragPixels")
                assert drag == pytest.approx(lift[2], abs=1)
                return (result["drag_units"] + result["coast_units"]) / (16 * scale) - drag

            merged = (396, 456.4, 86.4)
            assert run(start, merged, (446, 502.7, 96)) == pytest.approx(53.17, abs=.65)
            # Neither the late move nor an incompatible release can start
            # momentum. Direction, distance, dwell and history all matter.
            for lift in [(446, 502.7, 86.4), (446, 502.7, 87.9),
                         (446, 502.7, 91), (446, 502.7, 105), (473, 530, 96)]:
                assert run(start, merged, lift) == pytest.approx(0, abs=.1)
            assert run(start[:3], merged, (446, 502.7, 96)) == pytest.approx(0, abs=.1)
            assert run(start, (396, 456.4, 72), (446, 502.7, 82)) == pytest.approx(0, abs=.1)
            # An even longer interval with a perfectly straight extrapolation
            # still cannot bridge an actual application interruption.
            assert run(start, (460, 485, 100.36), (500, 510, 109.09)) == pytest.approx(0, abs=.1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_short_lift_counts_the_travel_before_braking(engine, contacts):
    # WebView 110 delivered the last 2.18 px of continuous motion on lift.
    # The finger reached 96 px at 440 ms, then rested for just 16 ms.
    stamps = [0, 18, 36, 52, 71, 89, 104, 123, 141, 158, 175, 191, 208, 225,
              241, 259, 276, 292, 308, 323, 338, 354, 372, 389, 412, 430]
    trace = [(t, t + 17, round(t * 96 / 440, 3)) for t in stamps]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def coast(lift, total):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*trace, (lift, lift + 20, total)])
                return (result["drag_units"] + result["coast_units"]) / (16 * scale) - total

            assert coast(456, 96) == pytest.approx(53.18, abs=2)
            assert coast(456, trace[-1][2]) < 47
            assert coast(456, trace[-1][2] + .5) < 47
            assert coast(470, 96) < 37
            assert coast(510, 96) == pytest.approx(0, abs=.15)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_short_lift_uses_resolved_motion_but_keeps_subpixel_braking(engine, contacts):
    # Android 15 delivered 1.745 CSS px in the final 24 ms, including 16 ms
    # of rest. Compare with a distinct endpoint, independently of speed.
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            # WebKit truncates the generated touch coordinates to whole pixels.
            speeds = (96 / 440, .25) if engine == "webkit" else (96 / 440, .16)
            for speed in speeds:
                def coast(*tail):
                    path = [(t, t + 20, t * speed) for t in (0, 20, 40, 60, 80, 100, 120, 140, 160)]
                    samples = [*path, *((160 + t, 180 + t, 160 * speed + delta) for t, delta in tail)]
                    result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True, samples=samples)
                    distance = (result["drag_units"] + result["coast_units"]) / (16 * scale)
                    return distance - samples[-1][2]

                travel = 8 * speed
                separate = coast((8, travel), (24, travel))
                merged = coast((24, travel))
                assert merged == pytest.approx(separate, abs=1)
                assert 0 < coast((25, speed)) < .92 * merged
                tol = 1.5 if engine == "webkit" else .2
                assert coast((25, speed)) == pytest.approx(coast((25, 0)), abs=tol)
                assert coast((74, travel)) == pytest.approx(0, abs=tol)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_fractional_lift_counts_reliable_travel_without_erasing_a_stop(engine, contacts):
    # Android 15 WebView reports a final 0.6545 CSS px over 3 ms of travel,
    # then 22 ms stationary. The last two handlers ran only 2.6 ms apart.
    # The comparison uses independent move and up events, not a target speed.
    times = [0, 18, 38, 56, 80, 110, 143, 166, 186, 203, 225, 245,
             266, 283, 315, 332, 365, 381, 400, 418, 437]
    path = [(t, t + (38.3 if t == 437 else 16), t * 96 / 440) for t in times]
    last = path[-1][2]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def coast(trace, end, *, split=False, lift=462):
                tail = [(440, 476, end)] if split else []
                samples = [*trace, *tail, (lift, max(lift, 477.9), end)]
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True, samples=samples)
                return (result["drag_units"] + result["coast_units"]) / (16 * scale) - end

            independent = coast(path, 96, split=True)
            combined = coast(path, 96)
            assert combined == pytest.approx(independent, abs=.8)
            assert 40 < combined < 51
            # Half-pixel jitter and a full stop retain braking. Quantized
            # WebKit contacts may round the two endpoints to the same pixel.
            if engine == "chromium":
                stationary = coast(path, last)
                assert combined > stationary + 2
                assert coast(path, last + .4) == pytest.approx(stationary, abs=.15)
                # A noisy recent path cannot earn the finer resolution.
                noisy = [*path]
                t, seen, x = noisy[-3]
                noisy[-3] = (t, seen, x + .4)
                assert coast(noisy, 96) == pytest.approx(coast(noisy, last), abs=.15)
            assert coast(path, 96, lift=517) == pytest.approx(0, abs=1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_batched_android_move_and_lift_keep_only_observed_travel(engine, contacts):
    # Android 15 WebView, three real delivery traces. Only the last handler
    # pair is compressed. Device stamps still include 15, 21 or 46 ms of rest.
    traces = [
        ([0, 237, 253, 271, 287, 304, 320, 337, 354, 370, 387], 574.6, 455, 578.8),
        ([0, 44, 109, 159, 210, 228, 259, 278, 296, 329, 378, 394, 410, 427], 469, 461, 470),
        ([0, 242, 258, 274, 292, 308, 325, 341, 358, 375, 391, 408, 425], 574.8, 486, 580.3),
    ]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            for stamps, arrived, up, seen in traces:
                path = [(t, t + 17, t * 96 / 440) for t in stamps[:-1]]
                t = stamps[-1]
                path.append((t, arrived, t * 96 / 440))

                def coast(prefix, final, stamp=up, delivery=seen):
                    result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                           samples=[*prefix, (stamp, delivery, final)])
                    return (result["drag_units"] + result["coast_units"]) / (16 * scale) - final

                explicit = coast([*path, (440, arrived + .5, 96)], 96)
                together = coast(path, 96)
                assert 15 < explicit < 58
                assert together == pytest.approx(explicit, abs=5 if engine == "webkit" else .35)
                # No displacement, a real hold, and an unresponsive page
                # must not inherit the velocity of the preceding drag.
                assert coast(path, path[-1][2]) < together - 5
                assert coast(path, 96, t + 80, max(seen, t + 80)) == pytest.approx(0, abs=1)
                assert coast(path, 96, up, up + 190) == pytest.approx(0, abs=1)
                if t == 387:
                    # Without delivery compression the timing is ambiguous.
                    unbatched = [*path[:-1], (t, t + 17, path[-1][2])]
                    assert coast(unbatched, 96, up, up + 17) == pytest.approx(0, abs=1)
                    assert coast(path, path[-1][2] + .4) == pytest.approx(0, abs=1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_backlogged_android_lift_with_a_full_window_of_travel(engine, contacts):
    # The final two handlers in one WebView trace were 7.9 ms apart.
    # The device measured 87 ms, with 67 ms of travel and 20 ms at rest.
    timing = [(0, 3.5), (23, 41.9), (41, 57.1), (55, 74.3), (89, 130.5), (109, 144.5),
              (184, 202.8), (231, 271.2), (290, 333), (315, 397.8), (373, 509.3)]
    trace = [(t, seen, t * 96 / 440) for t, seen in timing]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def coast(path, *, at=460, seen=517.2, distance=96):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*path, (at, seen, distance)])
                total = (result["drag_units"] + result["coast_units"]) / (16 * scale)
                return total - distance

            separate = coast([*trace, (440, 510, 96)])
            assert 42 < separate < 57
            assert coast(trace) == pytest.approx(separate, abs=5 if engine == "webkit" else .5)
            # A long stationary release, independent dispatch, sparse or
            # inconsistent history and a late page cannot restore velocity.
            assert coast(trace, distance=trace[-1][2]) == pytest.approx(0, abs=1)
            assert coast(trace, distance=86) == pytest.approx(0, abs=1)
            assert coast(trace, distance=110) == pytest.approx(0, abs=1)
            assert coast(trace, at=525, seen=530) == pytest.approx(0, abs=1)
            assert coast(trace, seen=560) == pytest.approx(0, abs=1)
            early = [*trace[:-1], (373, 409, trace[-1][2])]
            assert coast(early, seen=477) == pytest.approx(0, abs=1)
            assert coast([trace[0], *trace[-3:]]) == pytest.approx(0, abs=1)
            noisy = [*trace]
            t, arrived, y = noisy[-3]
            noisy[-3] = t, arrived, y + 3
            assert coast(noisy) == pytest.approx(0, abs=1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_two_android_stalls_require_a_single_consistent_path(engine, contacts):
    # WebView on a real GNOME test session. Two pauses, 167 ms and
    # 117 ms, left just three events in the final 100 ms fit window.
    samples = [
        (0, 3.7), (17, 35.5), (34, 51.6), (50, 68.2), (67, 85.6),
        (83, 101.7), (100, 119.5), (267, 292.1), (284, 310.7), (317, 335.4),
    ]
    path = [(t, seen, t * 96 / 440) for t, seen in samples]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def replay(prefix, last=434, end=451, delta=0):
                moved = last * 96 / 440 + delta
                final = moved + 6 * 96 / 440
                trace = [*prefix, (last, last + 46.9, moved), (end, max(end, last + 49.7), final)]
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True, samples=trace)
                total = (result["drag_units"] + result["coast_units"]) / (16 * scale)
                return total - final

            usual = [(t, t + 17, t * 96 / 440) for t in range(0, 433, 16)]
            assert replay(path) == pytest.approx(replay(usual), abs=3)
            # A pause with too little travel, an unexplained jump or a
            # change of direction between gaps must discard prior speed.
            assert replay(path, delta=-16) == pytest.approx(0, abs=1)
            assert replay(path, delta=12) == pytest.approx(0, abs=1)
            disturbed = [*path]
            t, seen, travel = disturbed[-2]
            disturbed[-2] = (t, seen, travel + 4)
            assert replay(disturbed) == pytest.approx(0, abs=1)
            assert replay(path, end=514) == pytest.approx(0, abs=1)
            assert replay(path, last=510, end=527) == pytest.approx(0, abs=1)
            assert replay([path[0], *path[-3:]]) == pytest.approx(0, abs=1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_sparse_webview_history_confirms_only_recent_straight_scroll(engine, contacts):
    # A busy Android 15 WebView reported three successive gaps of at
    # least 54 ms. The last two moves alone cannot establish a speed.
    times = [(0, 3), (35, 56), (103, 127), (134, 162), (151, 194),
             (205, 227), (219, 280), (275, 296), (294, 370), (422, 515)]
    events = [(t, arrival, t * 96 / 440) for t, arrival in times]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def run(path, up=442, end=96):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*path, (up, max(up, 534), end)])
                distance = (result["drag_units"] + result["coast_units"]) / (16 * scale)
                return distance - end

            assert run(events) == pytest.approx(53.18, abs=3)
            assert run(events, up=500) == pytest.approx(0, abs=1)
            # Do not bridge an older straight segment across a recent
            # stop, a turn, an implausible jump or too few samples.
            for index, change in ((-2, -3), (-3, 6), (-1, -18)):
                perturbed = list(events)
                t, seen, dy = perturbed[index]
                perturbed[index] = (t, seen, dy + change)
                if index == -3:
                    # The altered path remains monotone until the last gap.
                    perturbed[-2] = (294, 370, dy + change + .5)
                assert run(perturbed) == pytest.approx(0, abs=1)
            assert run([events[0], *events[-3:]]) == pytest.approx(0, abs=1)


@pytest.mark.parametrize("contacts", [1, 2, 3])
def test_long_verified_move_keeps_the_points_that_confirm_a_short_lift(engine, contacts):
    # Android 15 landscape. 79 ms between moves left only three samples
    # in a 100 ms window. The last 6.76 px arrived with the lift 34 ms later.
    observed = [
        (0, 2.2), (16, 29.3), (28, 46), (45, 63.1), (62, 81.7),
        (79, 97.7), (95, 115.6), (128, 131.4), (130, 147.5), (145, 170.1),
        (168, 181.2), (180, 198.7), (197, 217.7), (213, 231.5), (230, 247.5),
        (246, 265.1), (264, 281.1), (280, 298.1), (297, 315.1),
        (313, 330.9), (330, 423.9), (409, 466.8),
    ]
    trace = [(t, seen, round(t * 96 / 440, 3)) for t, seen in observed]
    with viewer(engine, LANDSCAPE, saved_mode=None) as screen:
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for hz in (60, 90, 120):
            def coast(lift, total):
                result = replay_scroll(screen, hz, axis=0, contacts=contacts, lift=True,
                                       samples=[*trace, (lift, max(lift, 472.3), total)])
                # The handlers are 5.5 ms apart. The 8 ms sender can carry
                # the final contact delta in the first packet after release.
                moved = (result["drag_units"] + result["coast_units"]) / (16 * scale)
                return moved - total

            assert coast(443, 96) == pytest.approx(53.18, abs=3)
            assert 0 < coast(443, trace[-1][-1]) < 41
            assert coast(482, 96) == pytest.approx(0, abs=1)


def control_lift(screen, selector, delta, *, action="touchend", final_id=5, move=0):
    screen.page.evaluate("""([selector,dy,kind,finalId,move]) => {
      const el = document.querySelector(selector);
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) throw Error('hidden test control');
      const x = Math.round(r.x + r.width/2), y = Math.round(r.y + r.height/2);
      const id = 5, time = performance.now();
      labTouch.dispatch(['touchstart', [{id, x, y}], selector, time - 150]);
      if (move) labTouch.dispatch(['touchmove', [{id, x, y:y + move}], selector, time - 100]);
      labTouch.dispatch([kind, [], selector, time, [{id:finalId, x, y:y + dy}]]);
    }""", [selector, delta, action, final_id, move])
    screen.wait(80)
    return [p for _, p in commands(screen.verified_events())]


@pytest.mark.parametrize("selector", ["#tvCapWheel", "#tvEdgeScrollRail"])
def test_scroll_control_lift_preserves_distance_without_click_or_new_inertia(engine, selector):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        if selector == "#tvEdgeScrollRail":
            button(screen, "btnPopEdgeRail")
            screen.wait(120)
        scale = max(1366 / screen.visual()["width"], 768 / screen.visual()["height"])
        for amount, move in [(22, 0), (-28, 0), (32, 12), (12, 12)]:
            packets = control_lift(screen, selector, amount, move=move)
            assert packets and all(p[:3] == (5, 0, 0) for p in packets)
            assert sum(p[3] for p in packets) / (16 * scale) == pytest.approx(-amount, abs=.1)
            assert all(p[4:] == (-32768, -32768) for p in packets)
            screen.wait(70)
            assert not commands(screen.verified_events())
        if selector == "#tvCapWheel":
            tap = control_lift(screen, selector, 0)
            assert [p[:3] for p in tap] == [(3, 1, 0)]


@pytest.mark.parametrize("selector", ["#tvCapWheel", "#tvEdgeScrollRail"])
def test_control_lift_cancel_and_missing_identity_clear_active_state(engine, selector):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        if selector == "#tvEdgeScrollRail":
            button(screen, "btnPopEdgeRail")
            screen.wait(120)
        for kwargs in ({"action": "touchcancel"}, {"final_id": 12}):
            assert control_lift(screen, selector, 18, **kwargs) == []
            assert not screen.page.locator(selector).evaluate("el => el.classList.contains('active')")
            assert control_lift(screen, selector, 0, action="touchcancel") == []


def test_wheel_tap_to_brake_does_not_click_middle(engine):
    with viewer(engine, PORTRAIT, saved_mode=None) as screen:
        screen.page.evaluate("""() => {
          const el = document.getElementById('tvCapWheel');
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          const t = performance.now();
          const send = (kind,offset,age) => labTouch.dispatch([
            kind, offset === null ? [] : [{id:1,x,y:y+offset}], '#tvCapWheel',t-age
          ]);
          send('touchstart', 0, 46);
          send('touchmove', 18, 24);
          send('touchend', null, 21);
          send('touchstart', 0, 12);
          send('touchend', null, 0);
        }""")
        screen.wait(120)
        packets = [p for _, p in commands(screen.verified_events())]
        assert packets and all(p[0] == 5 for p in packets)
        assert len(packets) == 1


def test_fling_only_updates_grooves_of_a_visible_wheel(engine):
    with viewer(engine, PORTRAIT) as screen:
        screen.page.evaluate("""() => {
          window.wheelChanges = 0;
          const wheel = document.getElementById('tvCapWheelGrooves');
          new MutationObserver(rows => { window.wheelChanges += rows.length; })
            .observe(wheel, {attributes:true, attributeFilter:['style']});
        }""")
        distances = []
        updates = []
        for name, visible in ((None, True), ("btnCapFold", False),
                              ("btnFloatCapsule", False), ("btnFloatCapsule", True)):
            if name:
                button(screen, name)
                screen.wait(90)
            assert screen.page.locator("#tvCapWheel").is_visible() == visible
            screen.page.evaluate("() => { window.wheelChanges = 0; }")
            result = replay_scroll(screen, 120, axis=0)
            updates.append(screen.page.evaluate("window.wheelChanges"))
            distances.append(result["drag_units"] + result["coast_units"])
        assert max(distances) - min(distances) < 3
        assert updates[0] > 20 and updates[3] > 20
        assert updates[1:3] == [0, 0]


def pointer_path(screen, *, moved=None, end=40, final_id=1, cancel=False, stale=False):
    """The OS may put the last trackpad or drag position only in touchend."""
    screen.page.evaluate("""([x,y,move,end,finalId,cancel,stale]) => {
      const target = '#tvStage';
      const now = performance.now();
      const point = (dx,id=1) => ({id, x:x+dx, y});
      labTouch.dispatch(['touchstart', [point(0)], target, now-110]);
      if (move !== null) labTouch.dispatch(['touchmove', [point(move)], target, now-65]);
      const time = (stale ? now-140 : now);
      labTouch.dispatch([cancel ? 'touchcancel' : 'touchend', [], target, time, [point(end,finalId)]]);
    }""", [screen.x, screen.y, moved, end, final_id, cancel, stale])
    screen.wait(80)
    return [p for _, p in commands(screen.verified_events())]


@pytest.mark.parametrize("mode", ["touch", "trackpad"])
def test_pointer_lift_only_motion_cannot_click_or_lose_its_destination(engine, mode):
    with viewer(engine, PORTRAIT, saved_mode=mode) as screen:
        packets = pointer_path(screen)
        assert packets and all(p[0] in (1, 2) for p in packets)
        if mode == "touch":
            assert [p[:3] for p in packets if p[0] != 1] == [(2, 0, 1), (2, 0, 0)]
            assert packets[-1][:3] == (2, 0, 0)
            scale = 1366 / screen.visual()["width"]
            assert packets[-1][3] - packets[0][3] == pytest.approx(40 * scale, abs=1)
        else:
            assert len(packets) == 1 and packets[0][0] == 1 and packets[0][1] > 683
        assert not screen.visual()["dragging"]
        assert [p[:3] for p in pointer_path(screen, end=2)] == [(3, 0, 0)]


@pytest.mark.parametrize("mode", ["touch", "trackpad"])
def test_pointer_lift_cancels_stale_unknown_and_interrupted_fingers(engine, mode):
    with viewer(engine, LANDSCAPE, saved_mode=mode) as screen:
        for options in ({"final_id": 7}, {"cancel": True}, {"stale": True}):
            assert pointer_path(screen, end=0, **options) == []
            assert not screen.visual()["dragging"]
        if mode == "touch":
            for options in ({"final_id": 7}, {"cancel": True}, {"stale": True}):
                packets = pointer_path(screen, moved=15, end=80, **options)
                assert [p[:3] for p in packets if p[0] != 1] == [(2, 0, 1), (2, 0, 0)]
                assert packets[-1][:3] == (2, 0, 0)
                assert packets[-1][3] - packets[0][3] == pytest.approx(
                    15 * max(1366 / screen.visual()["width"], 768 / screen.visual()["height"]), abs=1
                )
                assert not screen.visual()["dragging"]


def test_pointer_lift_on_second_tap_preserves_final_trackpad_step(engine):
    with viewer(engine, LANDSCAPE, saved_mode="trackpad") as screen:
        assert [p[:3] for p in pointer_path(screen, end=0)] == [(3, 0, 0)]
        packets = pointer_path(screen, moved=12, end=55)
        assert [p[:3] for p in packets if p[0] != 1] == [(2, 0, 1), (2, 0, 0)]
        assert packets[-1][:3] == (2, 0, 0)
        first_move = next(p[1] for p in packets if p[0] == 1)
        assert packets[-1][3] > first_move + 10
        assert not screen.visual()["dragging"]


@pytest.mark.parametrize("selector,index", [("#btnCapLeft", 0), ("#btnCapRight", 2)])
def test_pointer_lift_on_split_control_only_releases_owning_finger(engine, selector, index):
    with viewer(engine, LANDSCAPE, saved_scroll=True) as screen:
        screen.page.evaluate("""([selector,x,y]) => {
          const box = document.querySelector(selector).getBoundingClientRect();
          const owner = {id:5, x:box.x+box.width/2, y:box.y+box.height/2};
          const other = {...owner,id:6};
          const stage = '#tvStage';
          const now = performance.now();
          labTouch.dispatch(['touchstart',[owner],selector,now-160]);
          labTouch.dispatch(['touchstart',[owner,other],selector,now-150]);
          labTouch.dispatch(['touchend',[owner],selector,now-120,[other]]);
          labTouch.dispatch(['touchstart',[owner,{id:1,x,y}],stage,now-100]);
          labTouch.dispatch(['touchend',[owner],stage,now-25,[{id:1,x:x+50,y}]]);
          labTouch.dispatch(['touchend',[],selector,now,[owner]]);
        }""", [selector, screen.x, screen.y])
        screen.wait(80)
        packets = [p for _, p in commands(screen.verified_events())]
        assert [p[:3] for p in packets if p[0] != 1] == [(2, index, 1), (2, index, 0)]
        assert packets[-1][:3] == (2, index, 0)
        assert packets[-1][3] > packets[0][3] + 20
        assert not screen.visual()["dragging"]


@pytest.mark.parametrize("mode", ["touch", "trackpad"])
def test_pointer_lift_after_split_control_is_pressed_mid_gesture(engine, mode):
    with viewer(engine, LANDSCAPE, saved_scroll=True, saved_mode=mode) as screen:
        screen.page.evaluate("""([x,y]) => {
          const selector = '#btnCapLeft';
          const box = document.querySelector(selector).getBoundingClientRect();
          const owner = {id:5, x:box.x+box.width/2, y:box.y+box.height/2};
          const stage = '#tvStage';
          const now = performance.now();
          labTouch.dispatch(['touchstart',[{id:1,x,y}],stage,now-120]);
          labTouch.dispatch(['touchstart',[owner,{id:1,x,y}],selector,now-100]);
          labTouch.dispatch(['touchmove',[owner,{id:1,x:x+15,y}],stage,now-60]);
          labTouch.dispatch(['touchend',[owner],stage,now-20,[{id:1,x:x+50,y}]]);
          labTouch.dispatch(['touchend',[],selector,now,[owner]]);
        }""", [screen.x, screen.y])
        screen.wait(80)
        packets = [p for _, p in commands(screen.verified_events())]
        assert [p[:3] for p in packets if p[0] != 1] == [(2, 0, 1), (2, 0, 0)]
        assert packets[-1][:3] == (2, 0, 0)
        assert any(p[0] == 1 for p in packets)
        assert packets[-1][3] > next(p[1] for p in packets if p[0] == 1) + 10
        assert not screen.visual()["dragging"]
