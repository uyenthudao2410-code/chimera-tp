"""Exercise the real keyboard drawer against a loopback-only test socket."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path

import pytest

from benchmarks.remote_touch_lab import INIT, LANDSCAPE, PORTRAIT, still
from benchmarks.remote_video_lab import browser_viewer

pw = pytest.importorskip("playwright.sync_api")

OBSERVE = r"""
(() => {
  if (location.hostname !== '127.0.0.1') throw Error('private keyboard test only');
  const original = WebSocket.prototype.send;
  window.keyOps = [];
  WebSocket.prototype.send = function(data) {
    if (data instanceof ArrayBuffer && new Uint8Array(data)[0] === 0x10) {
      keyOps.push(JSON.parse(new TextDecoder().decode(new Uint8Array(data, 1))));
    }
    return original.call(this, data);
  };
  window.emulateKeyboard = (height, top = 0) => {
    const v = window.visualViewport;
    Object.defineProperties(v, {
      height: {configurable: true, get: () => height},
      offsetTop: {configurable: true, get: () => top}
    });
    v.dispatchEvent(new Event('resize'));
  };
  window.keyGeometry = () => {
    const stage = document.querySelector('#tvStage').getBoundingClientRect();
    const drawer = document.querySelector('#tvKeyDrawer').getBoundingClientRect();
    const input = document.querySelector('#tvKeyInp').getBoundingClientRect();
    const end = document.querySelector('#btnTvDrawerClose').getBoundingClientRect();
    const {cursor,scale} = labTouch.visual();
    return {top:stage.top,bottom:stage.bottom, left:stage.left, right:stage.right,
            x:stage.left+cursor[0], y:stage.top+cursor[1], scale, close:end.right,
            keyboard:drawer.top, bottomEdge:drawer.bottom, input:input.width};
  };
})();
"""


@pytest.fixture(scope="module", params=("chromium", "webkit"))
def engine(request):
    with pw.sync_playwright() as player:
        executable = Path(getattr(player, request.param).executable_path)
        if request.param == "chromium":
            chrome = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            if os.getenv("CHIMERA_LAB_CHROME") or chrome.is_file():
                return request.param
        if not executable.exists():
            pytest.skip("missing optional browser " + request.param)
        return request.param


@contextmanager
def keyboard(engine, size=PORTRAIT):
    init = INIT.replace("__MODE__", "touch").replace("__CAPSULE__", "1") + OBSERVE
    with browser_viewer(init=init, size=size, mobile=True, engine=engine) as context:
        page, wire, sessions, errors = context
        wire.send(still())
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.drawn === 1")
        page.wait_for_timeout(390)
        posts = []
        page.on("request", lambda r: posts.append(r.url) if "/remote/input" in r.url else None)
        page.locator("#btnCapKey").tap()
        page.wait_for_function("document.activeElement.id === 'tvKeyInp'")
        assert page.evaluate("labTouch.events().some(e => e[1] === 'touchstart' && e[2])")
        yield page, wire
        assert not posts and not errors and sessions.empty()


@pytest.mark.parametrize("index", [0, 1, 2, 3])
def test_touch_safe_areas_and_keyboard_survive_rotation(engine, index):
    from benchmarks.check_remote_safe_area import CASES, run_case

    report = run_case(engine, CASES[index])
    rows = report["rows"]
    assert len(rows) == 4
    assert [(r["full"], r["size"][0] > r["size"][1]) for r in rows] == [
        (False, False), (True, False), (False, True), (True, True),
    ]
    if index:
        assert rows[-1]["layout"]["sidebars"]
    assert len(rows[-1]["moved"]) == 3


def test_vietnamese_ime_commits_once_and_enter_only_confirms_the_candidate(engine):
    with keyboard(engine) as (page, _):
        page.evaluate(r"""() => {
          const box = document.querySelector('#tvKeyInp');
          box.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}));
          for (const word of ['t', 'tie', 'tiê', 'tiếng']) {
            box.value = '\u200b' + word;
            box.dispatchEvent(new InputEvent('input', {bubbles:true, isComposing:true, data:word}));
          }
          box.dispatchEvent(new KeyboardEvent('keydown', {
            bubbles:true, cancelable:true, isComposing:true, key:'Enter', keyCode:229
          }));
        }""")
        page.wait_for_timeout(50)
        assert page.evaluate("keyOps") == []
        page.evaluate(r"""() => {
          const box = document.querySelector('#tvKeyInp');
          box.value = '\u200btiê\u0301ng';
          box.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true, data:'tiếng'}));
          box.dispatchEvent(new InputEvent('input', {bubbles:true, data:'tiếng'}));
        }""")
        page.wait_for_timeout(60)
        page.keyboard.press("Enter")
        page.wait_for_timeout(40)
        assert page.evaluate("keyOps") == [
            {"op": "type_text", "backspaces": 0, "text": "tiếng", "press_enter": False},
            {"op": "hotkey", "keys": ["enter"]},
        ]


@pytest.mark.parametrize("stop", ["btnLiveToggle", "btnLiveViewOnly", "pagehide"])
def test_no_queued_keystroke_can_reach_a_changed_session(engine, stop):
    with keyboard(engine) as (page, _):
        page.evaluate("""stop => {
          const box = document.querySelector('#tvKeyInp');
          box.value = 'synthetic dictation';
          box.dispatchEvent(new InputEvent('input', {bubbles:true}));
          if (stop === 'pagehide') window.dispatchEvent(new Event('pagehide'));
          else document.getElementById(stop).click();
          box.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}));
          box.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, key:'Enter'}));
        }""", stop)
        page.wait_for_timeout(120)
        assert not page.locator("#tvKeyDrawer").is_visible()
        assert page.evaluate("keyOps") == []


@pytest.mark.parametrize(("size", "height", "top"), [
    (PORTRAIT, 438, 12), (LANDSCAPE, 196, 0), ((320, 568), 287, 3),
])
def test_software_keyboard_leaves_the_target_visible_and_restores_the_view(engine, size, height, top):
    # Override only keyboard geometry. A headless browser does not create a
    # real iOS or Android soft keyboard, even with trusted touch enabled.
    with keyboard(engine, size) as (page, _):
        before = page.evaluate("keyGeometry()")
        page.evaluate("([h, t]) => emulateKeyboard(h, t)", [height, top])
        page.wait_for_timeout(450)
        box = page.evaluate("keyGeometry()")
        assert box["keyboard"] + 1 >= box["bottom"] > box["top"] >= top - 1
        assert box["top"] <= box["y"] < box["keyboard"] - 5
        assert box["left"] <= box["x"] < box["right"]
        assert abs(box["bottomEdge"] - height - top) <= 2
        assert box["input"] >= 68 and box["close"] <= size[0]
        page.locator("#btnTvDrawerClose").tap()
        page.wait_for_timeout(330)
        after = page.evaluate("keyGeometry()")
        for k in ("top", "bottom", "left", "right", "scale", "x", "y"):
            assert abs(before[k]-after[k]) < 1.1
        assert page.evaluate("keyOps") == []


def test_committed_text_precedes_actions_and_is_consumed_once(engine):
    with keyboard(engine) as (page, _):
        page.evaluate(r"""() => {
          const box = document.querySelector('#tvKeyInp');
          box.value = '\u200bTrơ\u0300i xanh';
          box.dispatchEvent(new InputEvent('input', {bubbles:true}));
          document.querySelector('#btnTvSendEnter').click();
        }""")
        page.wait_for_timeout(70)
        assert page.evaluate("keyOps") == [
            {"op": "type_text", "backspaces": 0, "text": "Trời xanh", "press_enter": False},
            {"op": "hotkey", "keys": ["enter"]},
        ]
        page.keyboard.press("Backspace")
        page.wait_for_timeout(50)
        assert page.evaluate("keyOps.slice(2)") == [{"op": "hotkey", "keys": ["backspace"]}]
        page.locator("#btnTvKeyMode").tap()
        page.keyboard.insert_text("Soạn tiếng Việt")
        page.wait_for_timeout(80)
        assert page.evaluate("keyOps.length") == 3
        page.locator("#btnTvSendTxt").tap()
        page.wait_for_timeout(80)
        assert page.evaluate("keyOps.slice(3)") == [
            {"op": "type_text", "text": "Soạn tiếng Việt", "press_enter": False},
        ]


def test_typing_then_closing_normally_flushes_but_cancelling_does_not(engine):
    with keyboard(engine) as (page, _):
        page.evaluate(r"""() => {
          const box = document.querySelector('#tvKeyInp');
          box.value = '\u200bCâu vừa nhập';
          box.dispatchEvent(new InputEvent('input', {bubbles:true}));
          document.getElementById('btnTvDrawerClose').click();
        }""")
        page.wait_for_timeout(80)
        assert page.evaluate("keyOps") == [
            {"op": "type_text", "backspaces": 0, "text": "Câu vừa nhập", "press_enter": False},
        ]
        page.locator("#btnCapKey").tap()
        page.evaluate(r"""() => {
          const box = document.querySelector('#tvKeyInp');
          box.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true}));
          box.value = '\u200bchưa gửi';
          box.dispatchEvent(new InputEvent('input', {bubbles:true, isComposing:true}));
          document.getElementById('btnLiveViewOnly').click();
          document.getElementById('btnLiveViewOnly').click();
          document.getElementById('btnCapKey').click();
          box.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}));
        }""")
        page.wait_for_timeout(90)
        assert page.locator("#tvKeyInp").input_value() == "\u200b"
        assert page.evaluate("keyOps.length") == 1


def test_mobile_rotation_with_keyboard_does_not_move_the_host_pointer(engine):
    with keyboard(engine) as (page, _):
        page.evaluate("emulateKeyboard(438, 12)")
        page.wait_for_timeout(100)
        page.set_viewport_size({"width": LANDSCAPE[0], "height": LANDSCAPE[1]})
        page.evaluate("emulateKeyboard(195, 3)")
        page.wait_for_timeout(240)
        box = page.evaluate("keyGeometry()")
        assert box["bottom"] <= box["keyboard"] + 1
        assert box["top"] < box["y"] < box["bottom"]
        assert box["bottom"] - box["top"] >= 132
        page.locator("#btnTvDrawerClose").tap()
        page.wait_for_timeout(380)
        assert not page.evaluate("labTouch.events().filter(e => e[1] === 'send')")
        page.mouse.move(361, 176)
        page.wait_for_timeout(80)
        assert page.evaluate("labTouch.events().some(e => e[1] === 'send' && e[2] === 1)")


def test_ime_cancel_and_telex_rewrite_do_not_corrupt_remote_text(engine):
    with keyboard(engine) as (page, _):
        page.evaluate(r"""() => {
          const box = document.querySelector('#tvKeyInp');
          box.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true}));
          box.value = '';
          box.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}));
          for (const value of ['Ban', 'Bạn', 'Bạn ơi']) {
            box.value = '\u200b' + value;
            box.dispatchEvent(new InputEvent('input', {bubbles:true}));
          }
        }""")
        page.wait_for_timeout(70)
        value = ""
        for message in page.evaluate("keyOps"):
            assert message["op"] == "type_text" and not message["press_enter"]
            assert message["backspaces"] <= len(value)
            value = value[:len(value)-message["backspaces"]] + message["text"]
        assert value == "Bạn ơi"


def image_width(box):
    return min(box["right"] - box["left"],
               (box["bottom"] - box["top"]) * 1366 / 768) * box["scale"]


def test_resizing_both_viewports_keeps_landscape_text_size(engine):
    with keyboard(engine, LANDSCAPE) as (page, _):
        before = page.evaluate("keyGeometry()")
        # Android edge-to-edge host subtracts the actual IME inset before
        # the web page sees a resize, so both viewports become shorter.
        for height in (290, 228, 202, 228):
            page.set_viewport_size({"width": LANDSCAPE[0], "height": height})
            page.wait_for_timeout(135)
            box = page.evaluate("keyGeometry()")
            assert box["bottom"] <= box["keyboard"] + 1
            assert 0 <= box["top"] <= box["y"] < box["keyboard"] - 5
            assert box["bottomEdge"] <= height + 1
            assert image_width(box) == pytest.approx(image_width(before), abs=2)
        page.locator("#btnTvDrawerClose").tap()
        page.set_viewport_size({"width": LANDSCAPE[0], "height": LANDSCAPE[1]})
        page.wait_for_timeout(350)
        after = page.evaluate("keyGeometry()")
        for key in ("top", "bottom", "left", "right", "scale", "x", "y"):
            assert after[key] == pytest.approx(before[key], abs=1.1)
        assert page.evaluate("keyOps") == []


def test_virtual_keyboard_overlay_is_counted_once(engine):
    with keyboard(engine) as (page, _):
        before = page.evaluate("keyGeometry()")
        page.evaluate("""() => {
          const keyboard = new EventTarget();
          Object.defineProperty(navigator, 'virtualKeyboard', {configurable:true, value:keyboard});
          window.reportOcclusion = (left, top, w, h) => {
            keyboard.boundingRect = new DOMRect(left, top, w, h);
            keyboard.dispatchEvent(new Event('geometrychange'));
          };
          reportOcclusion(0, 518, innerWidth, innerHeight - 518);
          window.dispatchEvent(new Event('resize'));
        }""")
        page.wait_for_timeout(240)
        box = page.evaluate("keyGeometry()")
        assert box["bottomEdge"] == pytest.approx(518, abs=2)
        assert box["bottom"] <= box["keyboard"] + 1
        page.evaluate("emulateKeyboard(518, 0)")
        page.wait_for_timeout(150)
        assert page.evaluate("keyGeometry().bottomEdge") == pytest.approx(518, abs=2)
        # A small floating keyboard does not span the bottom edge.
        page.evaluate("""() => {
          reportOcclusion(100, 340, 145, 140);
          emulateKeyboard(844, 0);
        }""")
        page.wait_for_timeout(250)
        after = page.evaluate("keyGeometry()")
        assert image_width(after) == pytest.approx(image_width(before), abs=2)
        assert after["bottomEdge"] == pytest.approx(before["bottomEdge"], abs=2)