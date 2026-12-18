"""Real Chrome tests over loopback. No access to a signed-in browser or host input."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import struct
import threading
import time

import pytest

from benchmarks.remote_video_lab import browser_viewer
from chimera_tp.platform import h264_stream, linux_remote_worker as worker
from chimera_tp.platform.linux_video_stream import RawVideoEncoder

Image = pytest.importorskip("PIL.Image")
pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module", autouse=True)
def browser_available():
    with pw.sync_playwright() as player:
        if not any(
            path and Path(path).is_file()
            for path in (
                os.environ.get("CHIMERA_LAB_CHROME"),
                (os.environ.get("PROGRAMFILES", "C:/Program Files") + "/Google/Chrome/Application/chrome.exe"),
                player.chromium.executable_path,
            )
        ):
            pytest.skip("install Chrome or Playwright Chromium to run the browser tests")


def _packet(seq, rgb, *, rect=(0, 0, 128, 80), full=True, fmt="PNG", corrupt=False):
    image = Image.new("RGB", rect[2:], rgb)
    payload = io.BytesIO()
    image.save(payload, format=fmt)
    flags = (1 if full else 0) | (6 if fmt == "PNG" else 0)
    return worker._encode_tile_packet(
        seq=seq, flags=flags, full_w=128, full_h=80,
        mon_left=-100, mon_top=-20, mon_w=128, mon_h=80, cur_x=1, cur_y=10, mon_count=2,
        tiles=[(*rect, b"broken" if corrupt else payload.getvalue())],
    )


def _unit(enc, seq, value, pts=33):
    au, key = enc.encode(bytes([value, 25, 38, 0]) * (640 * 360))
    return h264_stream.encode_h264_packet(
        seq=seq, is_key=key, pts_ms=pts, full_w=640, full_h=360, mon_left=0, mon_top=0,
        mon_w=640, mon_h=360, cur_x=0, cur_y=0, mon_count=1, au_bytes=au, adaptive_level=0,
    )


def _encoder():
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires libx264")
    cmd = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 12000, 30, chroma444=True)
    return RawVideoEncoder(cmd)


def _pixel(page, offset=0):
    return page.evaluate("i => Array.from(labPixels().slice(i, i + 3))", offset * 4)


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_keyboard_probe_escalates_only_during_silence(engine):
    # Delay the first control echo at the socket boundary, without
    # intercepting or replaying the actual command. Drive both timers.
    init = """
    window.probeCommands = [];
    window.probeSizes = [];
    window.pausedEcho = null;
    window.holdProbe = false;
    window.scheduled = new Map();
    const sendWire = WebSocket.prototype.send;
    const arm = window.setTimeout, disarm = window.clearTimeout;
    let id = 0;
    WebSocket.prototype.send = function(data) {
      if (data instanceof ArrayBuffer && data.byteLength) {
        const view = new DataView(data);
        if (view.getUint8(0) === 0x10) {
          probeCommands.push(JSON.parse(new TextDecoder().decode(new Uint8Array(data, 1))));
          window.probeSocket = this;
        }
        if (view.getUint8(0) === 0x12 && holdProbe) {
          probeSizes.push(data.byteLength);
          if (data.byteLength === 9) {
            window.pausedEcho = view.getFloat64(1, false);
            return;
          }
          if (new Uint8Array(data, 9).some(x => x)) throw Error('nonzero probe padding');
        }
      }
      return sendWire.call(this, data);
    };
    window.setTimeout = (fn, ms, ...args) => {
      if (!holdProbe || ms < 16 || ms > 95) return arm(fn, ms, ...args);
      const n = --id;
      scheduled.set(n, [ms, () => fn(...args)]);
      return n;
    };
    window.clearTimeout = n => { if (!scheduled.delete(n)) disarm(n); };
    window.advanceProbe = (extra = 0) => {
      if (scheduled.size !== 1) throw Error("unexpected timer count " + scheduled.size);
      const [n, [ms, call]] = scheduled.entries().next().value;
      scheduled.delete(n);
      window.testTime += ms + extra;
      call();
    };
    """
    with browser_viewer(init=init, engine=engine) as (page, wire, sessions, errors):
        wire.send(_packet(1, (12, 30, 90)))
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.rttMs > 0 && __chimeraWSStats.rttMs <= 45")
        rtt = page.evaluate("""() => {
          window.testTime = performance.now() + 1;
          Object.defineProperty(performance, 'now', {value: () => window.testTime});
          window.holdProbe = true;
          return __chimeraWSStats.rttMs;
        }""")

        def command(key, gap=1050):
            page.evaluate("n => { window.testTime += n; }", gap)
            page.keyboard.press(key)
            page.wait_for_function("probeSocket.bufferedAmount === 0")
            page.evaluate("advanceProbe()")

        command("a")
        page.evaluate("advanceProbe()")
        assert page.evaluate("probeSizes") == [9, 1528]
        assert page.evaluate("scheduled.size") == 0
        # Limit the byte cost even if all subsequent packets stall.
        command("b", 50)
        assert page.evaluate("scheduled.size") == 0
        command("c")
        assert page.evaluate("scheduled.size") == 1
        wire.send(struct.pack(">Bd", 0x13, page.evaluate("pausedEcho")))
        page.wait_for_function("scheduled.size === 0")
        command("d")
        wire.send(_packet(2, (42, 60, 90)))
        wire.ack(2)
        assert page.evaluate("scheduled.size") == 0
        command("e")
        page.evaluate("advanceProbe(90)")
        command("f")
        page.evaluate("""() => {
          Object.defineProperty(probeSocket, 'bufferedAmount', {value: 32, configurable: true});
          advanceProbe();
          delete probeSocket.bufferedAmount;
        }""")
        command("g")
        page.evaluate("""() => {
          Object.defineProperty(document, 'hidden', {value: true, configurable: true});
          advanceProbe();
          delete document.hidden;
        }""")
        assert page.evaluate("probeSizes") == [9, 1528, 9, 9, 9, 9, 9, 9]
        assert page.evaluate("probeCommands.map(x => x.text)") == list("abcdefg")
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["rttMs"] == rtt
        assert stats["inputProbes"] == 7 and stats["paddedProbes"] == 1
        assert not errors and sessions.empty()


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_delayed_input_feedback_is_one_ping_never_an_input_replay(engine):
    # Hold only short timers scheduled after a real key command. The page
    # still connects, draws and acknowledges over a real loopback socket.
    init = """
    window.commands = [];
    window.pings = [];
    window.deferred = new Map();
    window.late = false;
    let next = -1;
    const send = WebSocket.prototype.send;
    const timer = window.setTimeout;
    const cancel = window.clearTimeout;
    WebSocket.prototype.send = function(data) {
      if (data instanceof ArrayBuffer && data.byteLength) {
        const tag = new Uint8Array(data)[0];
        if (tag === 0x10) {
          window.inputChannel = this;
          commands.push(JSON.parse(new TextDecoder().decode(new Uint8Array(data, 1))));
          window.late = true;
        }
        if (tag === 0x12) pings.push([data.byteLength, new DataView(data).getFloat64(1, false)]);
      }
      return send.call(this, data);
    };
    window.setTimeout = (fn, ms, ...args) => {
      if (late && ms >= 20 && ms <= 95) {
        const id = next--;
        deferred.set(id, () => fn(...args));
        return id;
      }
      return timer(fn, ms, ...args);
    };
    window.clearTimeout = id => {
      if (!deferred.delete(id)) cancel(id);
    };
    window.flushFeedback = (elapsed = 30) => {
      window.simulatedTime += elapsed;
      window.late = false;
      const callbacks = [...deferred.values()];
      deferred.clear();
      for (const callback of callbacks) callback();
    };
    """
    with browser_viewer(init=init, engine=engine) as (page, wire, sessions, errors):
        wire.send(_packet(1, (32, 120, 32)))
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.rttMs > 0")
        page.evaluate("""() => {
          window.simulatedTime = performance.now() + 1;
          Object.defineProperty(performance, 'now', {value: () => window.simulatedTime});
        }""")
        page.keyboard.press("a")
        page.keyboard.press("b")
        assert page.evaluate("commands.map(c => c.text)") == ["a", "b"]
        assert page.evaluate("deferred.size") == 1
        # Synthetic time jumps over the real socket flush. Wait for the
        # clean-channel precondition here, then test a backlog separately.
        page.wait_for_function("inputChannel.bufferedAmount === 0")
        before, rtt = page.evaluate("[pings.length, window.__chimeraWSStats.rttMs]")
        page.evaluate("flushFeedback()")
        page.wait_for_timeout(25)
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["inputProbes"] == 1
        assert page.evaluate("pings.length") == before + 1
        assert page.evaluate("pings.at(-1)[0]") == 9
        assert stats["rttMs"] == rtt
        # A fresh frame retires the pending probe immediately.
        page.evaluate("window.simulatedTime += 65")
        page.keyboard.press("c")
        assert page.evaluate("deferred.size") == 1
        wire.send(_packet(2, (16, 20, 24)))
        wire.ack(2)
        assert page.evaluate("deferred.size") == 0
        page.evaluate("flushFeedback()")
        # Closing the socket clears the public stats. Retain the live
        # getter for this session so an old timer cannot hide a late send.
        page.evaluate("window.measuredSession = window.__chimeraWSStats")
        for key, action in [
            ("d", "Object.defineProperty(inputChannel, 'bufferedAmount', {value: 16, configurable: true})"),
            ("e", "Object.defineProperty(document, 'hidden', {value: true, configurable: true})"),
            ("f", "window.simulatedTime += 200"),
            ("g", "inputChannel.close()"),
        ]:
            page.keyboard.press(key)
            assert page.evaluate("deferred.size") == 1
            page.evaluate("() => { " + action + "; flushFeedback(); }")
            page.evaluate("delete inputChannel.bufferedAmount; delete document.hidden")
            assert page.evaluate("window.measuredSession.inputProbes") == 1
        assert page.evaluate("pings.length") == before + 1
        assert page.evaluate("commands.map(c => c.text)") == list("abcdefg")
        assert not errors and sessions.empty()


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_round_trip_excludes_startup_and_replayed_or_invalid_pongs(engine):
    # Capture the client's exact Float64 probes. Delay replies ourselves so
    # the first valid measurement can be distinguished from a startup echo.
    init = """
    window.probes = [];
    const originalProbeSend = WebSocket.prototype.send;
    WebSocket.prototype.send = function(data) {
      if (data instanceof ArrayBuffer && data.byteLength === 9 &&
          new DataView(data).getUint8(0) === 0x12) {
        probes.push(new DataView(data).getFloat64(1, false));
        return;
      }
      return originalProbeSend.call(this, data);
    };
    """
    with browser_viewer(init=init, engine=engine, mobile=True, size=(390, 844)) as (page, wire, _, errors):
        page.wait_for_function("probes.length > 0")
        opening = page.evaluate("probes[0]")
        page.wait_for_timeout(230)
        wire.send(_packet(1, (43, 91, 117)))
        wire.ack(1)
        page.wait_for_function("window.__chimeraWSStats?.drawn === 1")
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["rttMs"] is None
        assert stats["openToDrawMs"] >= 210
        assert stats["firstDrawMs"] >= stats["openToDrawMs"]
        page.wait_for_function("probes.length >= 2")
        first = page.evaluate("probes[1]")
        assert first > opening
        for bad in (opening, -1, float("nan"), first + 100000, first - .5):
            wire.send(struct.pack(">Bd", 0x13, bad))
        wire.send(_packet(2, (78, 14, 68)))
        wire.ack(2)
        assert page.evaluate("window.__chimeraWSStats.rttMs") is None
        wire.send(struct.pack(">Bd", 0x13, first))
        page.wait_for_function("window.__chimeraWSStats.rttMs > 0")
        accepted = page.evaluate("window.__chimeraWSStats.rttMs")
        page.wait_for_timeout(60)
        wire.send(struct.pack(">Bd", 0x13, first))
        wire.send(_packet(3, (34, 176, 197)))
        wire.ack(3)
        assert page.evaluate("window.__chimeraWSStats.rttMs") == accepted
        assert page.evaluate("window.__chimeraWSStats.firstDrawMs") == stats["firstDrawMs"]
        assert not errors


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
@pytest.mark.parametrize("mobile", [False, True])
def test_unqualified_url_starts_adaptive_desktop_or_touch(engine, mobile):
    # Exercise with WebRTC available. A real navigation must never need
    # an explicit lab URL or a saved choice on the first mobile session.
    init = """
      window.RTCPeerConnection = function() { throw Error('unexpected RTC startup'); };
      localStorage.removeItem('ch_tv_mode');
      localStorage.removeItem('ch_tv_finger_scroll');
    """
    with browser_viewer(engine=engine, mobile=mobile, init=init) as (page, wire, _, errors):
        assert "video=" not in page.url
        assert wire.query["copyrect"] == ["1"]
        if wire.query["codec"] == ["h264"]:
            assert wire.query["adaptive"] == wire.query["switch"] == ["1"]
        if mobile:
            assert wire.query["axis"] == ["1"]
            assert wire.query.get("tiles420", wire.query.get("surface")) == ["1"]
            assert page.evaluate("liveInputMode.value") == "touch"
            assert page.locator("#btnCapScrollMode").get_attribute("aria-pressed") == "true"
        wire.send(_packet(1, (12, 31, 252)))
        wire.ack(1)
        assert not errors


def test_explicit_legacy_link_preserves_previous_controls():
    with browser_viewer(video_lab=False) as (page, wire, _, errors):
        assert "video=legacy" in page.url
        assert "adaptive" not in wire.query and "copyrect" not in wire.query
        assert wire.query["codec"] == ["h264"]
        assert not page.evaluate("location.search.includes('video=lab')")
        assert not errors


def test_silent_corruption_retries_pli_without_new_video_and_recovers():
    with browser_viewer(init="window.VideoDecoder = undefined;") as (page, wire, _, errors):
        wire.send(_packet(1, (12, 31, 252)))
        wire.ack(1)
        wire.send(_packet(2, (0, 0, 0), full=False, corrupt=True))
        wire.ack(2)
        first, _ = wire.wait(0x15)
        again, _ = wire.wait(0x15, 3.5)
        assert again - first >= 1.4
        assert _pixel(page) == [12, 31, 252]
        wire.send(_packet(3, (230, 53, 70)))
        wire.ack(3)
        assert _pixel(page) == [230, 53, 70]
        assert not errors


@pytest.mark.parametrize("case", ["matching", "pps", "dimensions", "rejected", "expired", "none"])
def test_early_avc_never_acks_or_replaces_a_frame(case):
    from chimera_tp.platform.remote_video import avc_decoder_config

    init = """
      const Decoder = window.VideoDecoder;
      window.openedConfigs = [];
      window.retired = 0;
      window.VideoDecoder = class extends Decoder {
        configure(config) {
          openedConfigs.push(config.codec);
          if (openedConfigs.length === 1 && window.rejectFirst) throw Error("rejected on purpose");
          super.configure(config);
        }
        close() { window.retired++; super.close(); }
      };
    """
    enc = _encoder()
    try:
        key = _unit(enc, 65535, 175)
        hint = avc_decoder_config(key)
        assert hint and hint[:2] == b"\x58\x01"
        with browser_viewer(init=init) as (page, wire, sessions, errors):
            assert wire.query["avcinit"] == ["1"] and wire.query["desktop"] == ["1"]
            if case == "rejected":
                page.evaluate("window.rejectFirst = true")
            for invalid in (hint[:2], hint[:-1], hint + b"x", hint[:1] + b"\x02" + hint[2:],
                            hint[:2] + bytes(4) + hint[6:], hint[:11] + b"\x64" + hint[12:]):
                wire.send(invalid)
            if case != "none":
                if case == "dimensions":
                    hint = hint[:2] + struct.pack(">H", 800) + hint[4:]
                if case == "pps":
                    # The IDR carries the same profile, width and height.
                    # The full decoder description must still be compared.
                    hint = hint[:-1] + bytes([hint[-1] ^ 1])
                wire.send(hint)
                wire.send(hint)
                page.wait_for_function("openedConfigs.length === 1")
                if case == "expired":
                    page.wait_for_function("window.retired === 1")
            page.wait_for_timeout(70)
            assert wire.inbox.empty() and not errors and sessions.empty()
            assert page.evaluate("openedConfigs.length") == int(case != "none")
            wire.send(key)
            wire.ack(65535)
            wire.send(avc_decoder_config(key))  # Late metadata cannot disrupt P-frames.
            wire.send(_unit(enc, 0, 75, 67))
            wire.ack(0)
            page.wait_for_function("__chimeraWSStats?.drawn === 2")
            result = page.evaluate("window.__chimeraWSStats")
            assert result["received"] == result["drawn"] == 2 and result["lastAck"] == 0
            assert result["avcInitAttempted"] is (case != "none")
            assert result["avcInitUsed"] is (case == "matching")
            assert page.evaluate("openedConfigs.length") == (1 if case in ("matching", "none") else 2)
            assert not any(result[k] for k in ("errors", "dropped", "queue", "decoderFallbacks"))
            assert wire.inbox.empty() and not errors and sessions.empty()
    finally:
        enc.close()


def test_decoder_that_never_produces_output_downgrades_without_escaping_session():
    init = """
      class BufferedDecoder {
        static async isConfigSupported() { return {supported: true}; }
        constructor() { this.state = 'unconfigured'; this.decodeQueueSize = 0; }
        configure() { this.state = 'configured'; }
        decode() { this.decodeQueueSize++; }
        close() { this.state = 'closed'; }
      }
      window.VideoDecoder = BufferedDecoder;
    """
    enc = _encoder()
    try:
        with browser_viewer(init=init) as (page, wire, sessions, errors):
            key = _unit(enc, 1, 199)
            for want444 in (True, False):
                assert ("chroma444" in wire.query) == want444
                wire.send(key)
                wire.ack(1, 4)
                wire.wait(0x15)
                wire.send(key[:2] + struct.pack(">H", 2) + key[4:])
                wire = sessions.get(timeout=5)
            assert wire.query["codec"] == ["tile"]
            wire.send(_packet(1, (9, 199, 31)))
            wire.ack(1)
            assert _pixel(page) == [9, 199, 31]
            assert not errors
    finally:
        enc.close()


def test_h264_ack_follows_draw_even_with_equal_pts_and_wraparound():
    enc = _encoder()
    try:
        with browser_viewer() as (page, wire, sessions, errors):
            assert wire.query["codec"] == ["h264"]
            assert wire.query["adaptive"] == ["1"]
            for seq, pixel in [(65534, 26), (65535, 105), (0, 167), (1, 232)]:
                wire.send(_unit(enc, seq, pixel))
                wire.ack(seq, 6)
                assert abs(_pixel(page)[2] - pixel) <= 4
            events = page.evaluate("window.labLog")
            assert [event[0] for event in events] == ["draw", "ack"] * 4
            assert [event[2] for event in events if event[0] == "ack"] == [65534, 65535, 0, 1]
            page.wait_for_function("window.__chimeraWSStats?.drawn === 4")
            stats = page.evaluate("window.__chimeraWSStats")
            assert stats["received"] == 4 and stats["level"] == 0
            assert stats["codec"] == "H.264 4:4:4"
            assert stats["drawP95Ms"] >= stats["decodeP95Ms"] >= 0
            assert stats["errors"] == 0 and sessions.empty() and not errors
    finally:
        enc.close()


def test_slow_png_cannot_overwrite_newer_patch_and_corrupt_tile_requests_full():
    init = """
      window.VideoDecoder = undefined;
      const bitmap = window.createImageBitmap.bind(window);
      let first = true;
      window.createImageBitmap = async blob => {
        if (first) { first = false; await new Promise(r => setTimeout(r, 160)); }
        return bitmap(blob);
      };
    """
    with browser_viewer(init=init, size=(390, 844), mobile=True) as (page, wire, _, errors):
        assert wire.query["codec"] == ["tile"] and wire.query["lossless"] == ["1"]
        wire.send(_packet(1, (122, 9, 87)))
        wire.send(_packet(2, (0, 255, 0), rect=(3, 5, 1, 1), full=False))
        wire.ack(1)
        wire.ack(2)
        assert _pixel(page, 5 * 128 + 3) == [0, 255, 0]
        assert _pixel(page, 5 * 128 + 4) == [122, 9, 87]
        # Read immediately after the ACK. A static image may not deliver
        # another frame to trigger the next one-second HUD refresh.
        stats = page.evaluate("window.__chimeraWSStats")
        assert (stats["received"], stats["drawn"], stats["lastAck"], stats["queue"]) == (2, 2, 2, 0)
        # A bad image must never commit a partial frame or strand the credit window.
        wire.send(_packet(3, (0, 0, 0), full=False, corrupt=True))
        wire.ack(3)
        wire.wait(0x15)
        wire.send(_packet(4, (255, 0, 0), full=False))
        wire.ack(4)
        assert _pixel(page, 5 * 128 + 3) == [0, 255, 0]
        wire.send(_packet(5, (78, 234, 45)))
        wire.ack(5)
        assert _pixel(page) == [78, 234, 45]
        stats = page.evaluate("window.__chimeraWSStats")
        assert (stats["received"], stats["drawn"], stats["lastAck"]) == (5, 3, 5)
        assert (stats["errors"], stats["queue"]) == (1, 0)
        assert page.evaluate("window.__chimeraWSStats.codec") == "PNG 1:1"
        assert not errors


def test_previous_session_cannot_draw_or_ack_after_monitor_switch():
    init = """
      window.VideoDecoder = undefined;
      const bitmap = window.createImageBitmap.bind(window);
      window.createImageBitmap = async blob => {
        if (!window.delayed) {
          window.delayed = true;
          await new Promise(resolve => { window.releaseBitmap = resolve; });
        }
        return bitmap(blob);
      };
    """
    with browser_viewer(init=init) as (page, old, sessions, errors):
        old.send(_packet(99, (200, 0, 0)))
        page.wait_for_function("typeof window.releaseBitmap === 'function'")
        page.evaluate("""() => {
            const sel = document.getElementById('liveMonitor');
            sel.add(new Option('Second', '2'));
            sel.value = '2';
            sel.dispatchEvent(new Event('change'));
        }""")
        current = sessions.get(timeout=4)
        assert current.query["monitor"] == ["2"]
        current.send(_packet(1, (32, 180, 211)))
        current.ack(1)
        page.evaluate("window.releaseBitmap()")
        page.wait_for_timeout(100)
        assert _pixel(page) == [32, 180, 211]
        assert page.evaluate("labLog.filter(e => e[0] === 'ack').map(e => e[2])") == [1]
        assert not errors


def test_invalid_inter_frame_requests_idr_then_recovers_and_can_switch_to_tiles():
    enc = _encoder()
    try:
        with browser_viewer() as (page, wire, _, errors):
            key = _unit(enc, 1, 19)
            wire.send(_unit(enc, 2, 49))
            wire.ack(2)
            assert wire.wait(0x15)[1] == b"\x15"
            wire.send(key[:2] + struct.pack(">H", 3) + key[4:])
            wire.ack(3, 6)
            assert abs(_pixel(page)[2] - 19) < 5
            wire.send(_packet(4, (44, 80, 222)))
            wire.ack(4)
            assert _pixel(page) == [44, 80, 222]
            assert page.evaluate("!document.getElementById('tvCanvas').classList.contains('hidden')")
            assert not errors
    finally:
        enc.close()


def test_manual_quality_sends_real_config_and_eco_renegotiates_on_same_monitor():
    with browser_viewer() as (page, wire, sessions, errors):
        page.evaluate("""() => {
            const select = document.getElementById('liveQuality');
            select.value = '1920:60:5500';
            select.dispatchEvent(new Event('change'));
        }""")
        config = json.loads(wire.wait(0x11)[1][1:])
        assert config["max_width"] == 1920 and config["bitrate_kbps"] == 5500
        assert config["fps"] == 60 and config["force_full"]
        page.evaluate("document.getElementById('btnAutoPilot').click()")
        eco = sessions.get(timeout=4)
        assert eco.query["br"] == ["3200"] and eco.query["w"] == ["1280"]
        assert "chroma444" not in eco.query and "adaptive" not in eco.query
        assert not errors


def test_hybrid_scroll_preserves_decoder_and_copies_pixels():
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_scroll import COPY, HYBRID
    from chimera_tp.platform.remote_tiles import PNG, SHARP

    enc = _encoder()
    try:
        with browser_viewer() as (page, wire, sessions, errors):
            assert wire.query["copyrect"] == ["1"]
            wire.send(_unit(enc, 1, 201))
            wire.ack(1, 6)
            previous = snapshot(page)
            stripe = Image.new("RGB", (640, 27), (7, 91, 253))
            target = previous.copy()
            target.paste(previous.crop((0, 27, 640, 360)), (0, 0))
            target.paste(stripe, (0, 333))
            png = io.BytesIO()
            stripe.save(png, format="PNG")
            packet = worker._encode_tile_packet(
                seq=2, flags=HYBRID | COPY | SHARP | PNG, full_w=640, full_h=360,
                mon_left=0, mon_top=0, mon_w=640, mon_h=360, cur_x=0, cur_y=0, mon_count=1,
                tiles=[(0, 0, 640, 333, struct.pack(">HH", 0, 27)), (0, 333, 640, 27, png.getvalue())],
            )
            wire.send(packet)
            wire.ack(2)
            assert snapshot(page).tobytes() == target.tobytes()
            # The next P slice still depends on frame 1.
            delta = _unit(enc, 3, 73)
            assert not delta[1] & 1
            wire.send(delta)
            wire.ack(3)
            assert abs(_pixel(page, 640 * 350)[2] - 73) <= 4
            page.wait_for_function("window.__chimeraWSStats?.drawn === 3")
            assert page.evaluate("window.__chimeraWSStats.copies") == 1
            assert not errors and sessions.empty()
    finally:
        enc.close()


def test_presentation_can_switch_between_portrait_uhd_and_ultrawide():
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    with browser_viewer(size=(1440, 900)) as (page, wire, sessions, errors):
        for seq, (w, h) in enumerate(((720, 1280), (3840, 2160), (2560, 1080)), 1):
            cmd = worker._build_h264_ffmpeg_cmd(ff, w, h, w, h, 12000, 30, chroma444=True)
            enc = RawVideoEncoder(cmd)
            try:
                data = bytes([40 + seq * 35, 89, 211, 0]) * (w * h)
                au, key = enc.encode(data, timeout=5)
            finally:
                enc.close()
            assert key
            packet = h264_stream.encode_h264_packet(
                seq=seq, is_key=True, pts_ms=93 * seq, full_w=w, full_h=h, mon_left=-w, mon_top=0,
                mon_w=w, mon_h=h, cur_x=-1, cur_y=5, mon_count=2, au_bytes=au, adaptive_level=0,
            )
            wire.send(packet)
            wire.ack(seq, 6)
            measured = page.evaluate("""() => {
                const c = document.getElementById('tvCanvas');
                const px = c.getContext('2d').getImageData(c.width - 1, c.height - 1, 1, 1).data;
                return [c.width, c.height, px[2]];
            }""")
            assert measured[:2] == [w, h]
            assert abs(measured[-1] - (40 + seq * 35)) <= 5
        assert not errors and sessions.empty()


def test_idle_refinement_is_atomic_and_preempted_by_fresh_video():
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.linux_video_stream import stream_h264
    from chimera_tp.platform.remote_scroll import HYBRID
    from chimera_tp.platform.remote_tiles import FULL, MORE
    from chimera_tp.platform.remote_video import FrameWindow

    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    w, h = 640, 360
    stop, pli = threading.Event(), threading.Event()
    window = FrameWindow(adaptive=True)
    cfg = dict(max_width=w, fps=30, bitrate_kbps=2600, chroma444=True, adaptive=True, copyrect=True)
    first = Image.new("RGB", (w, h), (235, 20, 89))
    final = Image.new("RGB", (w, h), (21, 113, 233))
    for x in range(0, w, 3):
        final.paste((57, 160, 16), (x, 2, x + 1, h - 3))
    editing = final.copy()
    editing.putpixel((w - 1, h - 1), (234, 5, 157))
    frames = [first]
    state = {"videos": 0, "starts": 0, "committed": False}
    deadline = time.monotonic() + 14

    class Capture:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1

        def pull_frame(self, timeout_ms):
            if time.monotonic() > deadline:
                raise AssertionError(state)
            if frames:
                return w, h, frames.pop(0).tobytes("raw", "BGRX")
            stop.wait(timeout_ms / 1000)
            return None

    with browser_viewer() as (page, wire, sessions, errors):
        def send(packet):
            seq = int.from_bytes(packet[2:4], "big")
            wire.send(packet)
            wire.ack(seq, 6)
            assert window.acknowledge(seq)
            if packet[0] == 0x48:
                state["videos"] += 1
                state["base"] = snapshot(page).tobytes()
                if state["videos"] == 2:
                    assert not packet[1] & 1
                    assert state["base"] != final.tobytes()
                return True
            flags = packet[1]
            assert packet[0] == 0x54 and flags & HYBRID
            if flags & FULL:
                state["starts"] += 1
                if state["starts"] == 1:
                    frames.append(final)
            if flags & MORE:
                assert snapshot(page).tobytes() == state["base"]
            elif not state["committed"]:
                assert state["starts"] == 2
                assert snapshot(page).tobytes() == final.tobytes()
                state["committed"] = True
                frames.append(editing)
            else:
                assert not flags & FULL
                assert snapshot(page).tobytes() == editing.tobytes()
                stop.set()
            return True

        stream_h264(Capture(), stop, window, cfg, pli, [None], send, ff, worker._build_h264_ffmpeg_cmd)
        assert state["committed"] and stop.is_set() and state["videos"] == 2
        page.wait_for_function("window.__chimeraWSStats?.drawn === 4")
        assert page.evaluate("window.__chimeraWSStats.codec") == "PNG 1:1"
        assert page.evaluate("window.__chimeraWSStats.errors") == 0
        assert not errors and sessions.empty()


@pytest.mark.parametrize("width", [640, 1366])
def test_typing_keeps_native_surface_after_adaptive_repair(width):
    """A blinking caret must not reset an ongoing repair or undo a complete one."""
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.linux_video_stream import stream_h264
    from chimera_tp.platform.remote_scroll import HYBRID
    from chimera_tp.platform.remote_tiles import CONTINUATION, FULL, MORE
    from chimera_tp.platform.remote_video import FrameWindow, video_size

    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    h = 384
    stop, pli = threading.Event(), threading.Event()
    window = FrameWindow(adaptive=True)
    window.level = 3
    cfg = dict(max_width=1920, fps=30, bitrate_kbps=12000, chroma444=True, adaptive=True, copyrect=True)
    scaled = video_size(width, h, 1280)
    original = Image.new("RGB", (width, h), (23, 28, 45))
    early = original.copy()
    early.paste((215, 213, 224), (1, 1, 31, 15))
    late = early.copy()
    late.paste((27, 224, 78), (width - 32, h - 19, width, h))
    typed = late.copy()
    typed.putpixel((width - 1, h - 1), (211, 23, 137))
    moving = Image.new("RGB", (width, h), (27, 70, 220))
    incoming = [original]
    events = []
    deadline = time.monotonic() + 10

    class Capture:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1

        def pull_frame(self, timeout_ms):
            if time.monotonic() > deadline:
                raise AssertionError(events)
            if incoming:
                return width, h, incoming.pop(0).tobytes("raw", "BGRX")
            stop.wait(timeout_ms / 1000)
            return None

    with browser_viewer() as (page, wire, sessions, errors):
        def send(packet):
            seq = int.from_bytes(packet[2:4], "big")
            wire.send(packet)
            wire.ack(seq, 5)
            assert window.acknowledge(seq)
            flags = packet[1]
            if packet[0] == 0x48:
                assert snapshot(page).size == scaled
                if events:
                    assert events[-1] == "typed", events
                    assert not flags & 1
                    assert snapshot(page).getpixel((5, 5))[2] > 195
                    stop.set()
                events.append("video")
            elif flags & FULL:
                assert flags & HYBRID and flags & MORE
                assert events == ["video"]
                events.append("begin")
                incoming.append(early)
            elif flags & CONTINUATION:
                assert flags & HYBRID
                if not flags & MORE:
                    assert events[-1] == "late"
                    assert snapshot(page).tobytes() == late.tobytes()
                    events.append("native")
                    incoming.append(typed)
            else:
                assert packet[0] == 0x54 and flags & HYBRID and len(packet) <= 16_384 + 34
                view = snapshot(page)
                if events[-1] == "begin":
                    assert view.size == scaled and view.getpixel((5, 5))[0] > 190
                    events.append("early")
                    incoming.append(late)
                elif events[-1] == "early":
                    assert view.size == scaled and view.getpixel((scaled[0] - 5, scaled[1] - 5))[1] > 190
                    events.append("late")
                else:
                    assert events[-1] == "native"
                    assert view.size == (width, h) and view.tobytes() == typed.tobytes()
                    events.append("typed")
                    incoming.append(moving)
            return True

        stream_h264(Capture(), stop, window, cfg, pli, [None], send, ff, worker._build_h264_ffmpeg_cmd)
        assert events == ["video", "begin", "early", "late", "native", "typed", "video"]
        assert not window.in_flight and not errors and sessions.empty()
        assert page.evaluate("window.__chimeraWSStats.errors") == 0


def test_native_initial_surface_then_sparse_update_then_video():
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import desktop_png, sparse_tiles

    def pack(seq, flags, tiles):
        return worker._encode_tile_packet(
            seq=seq, flags=flags, full_w=640, full_h=360,
            mon_left=0, mon_top=0, mon_w=640, mon_h=360, cur_x=0, cur_y=0, mon_count=1, tiles=tiles,
        )

    enc = _encoder()
    try:
        with browser_viewer() as (page, wire, sessions, errors):
            assert wire.query["desktop"] == ["1"]
            before = Image.new("RGB", (640, 360), (8, 24, 64))
            raw = before.tobytes("raw", "BGRX")
            wire.send(pack(1, 0xc7, desktop_png(raw, 640, 360, 12000)))
            wire.ack(1)
            assert snapshot(page).tobytes() == before.tobytes()
            after = before.copy()
            after.paste((250, 89, 11), (15, 30, 48, 67))
            after.paste((95, 103, 199), (300, 112, 312, 125))
            patches = sparse_tiles(after.tobytes("raw", "BGRX"), raw, 640, 360)
            assert len(patches) == 2
            wire.send(pack(2, 0xc6, patches))
            wire.ack(2)
            assert snapshot(page).tobytes() == after.tobytes()
            wire.send(_unit(enc, 3, 185))
            wire.ack(3)
            assert abs(_pixel(page, 640 * 350)[2] - 185) <= 4
            wire.send(_unit(enc, 4, 49))
            wire.ack(4)
            assert abs(_pixel(page, 640 * 11)[2] - 49) <= 4
            assert not errors and sessions.empty()
    finally:
        enc.close()


@pytest.mark.parametrize("lab", [True, False])
def test_short_or_unnegotiated_desktop_does_not_authorize_copy(lab):
    with browser_viewer(video_lab=lab) as (page, wire, _, errors):
        rect = (0, 0, 127, 80) if lab else (0, 0, 128, 80)
        packet = _packet(1, (11, 22, 33), rect=rect)
        wire.send(packet[:1] + b"\xc7" + packet[2:])
        wire.ack(1)
        wire.wait(0x15)
        assert not errors


def _desktop_packet(seq, flags, tiles):
    return worker._encode_tile_packet(
        seq=seq, flags=flags, full_w=128, full_h=80,
        mon_left=0, mon_top=0, mon_w=128, mon_h=80, cur_x=0, cur_y=0, mon_count=1, tiles=tiles,
    )


HOLD_FIRST_AVC = r"""
// Force a real decoded image to wait for flush. Chrome can hold the first
// output past the phone's paint deadline when starting a new decoder.
const NativeDecoder = window.VideoDecoder;
window.VideoDecoder = class extends NativeDecoder {
  constructor(options) {
    const held = [];
    let draining = false;
    super({...options, output(frame) {
      if (draining) options.output(frame);
      else held.push(frame);
    }});
    this.deliver = () => {
      draining = true;
      for (const frame of held.splice(0)) options.output(frame);
    };
    this.discard = () => held.splice(0).forEach(frame => frame.close());
  }
  flush() {
    this.deliver();
    return super.flush();
  }
  close() {
    this.discard();
    super.close();
  }
};
"""


@pytest.mark.parametrize("target", ["desktop", "code", "touch-code", "touch-drain"])
def test_two_pane_copy_is_atomic_and_second_desktop_can_replace_the_first(target):
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import desktop_png, small_png

    def image(color):
        return Image.new("RGB", (128, 80), color)

    touch = target in ("touch-code", "touch-drain")
    init = HOLD_FIRST_AVC if target == "touch-drain" else ""
    with browser_viewer(mobile=touch, init=init) as (page, wire, sessions, errors):
        requested_early = False
        first = image((8, 11, 15))
        raw = first.tobytes("raw", "BGRX")
        if target == "desktop":
            wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
            wire.ack(1)
        else:
            assert wire.query["copyrect"] == ["1"]
            wire.send(b"\x56\x01\x00\0\0")
            if touch:
                ff = h264_stream.find_ffmpeg_exe()
                if not ff:
                    pytest.skip("requires libx264")
                command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 3200, 30, chroma444=False)
                encoder = RawVideoEncoder(command)
                try:
                    wire.send(_unit(encoder, 1, 155))
                    # The mobile decoder watchdog requests PNG *before*
                    # releasing credit for a buffered IDR. Preserve that
                    # control message instead of discarding it in ack().
                    _, data = wire.inbox.get(timeout=5)
                    requested_early = data == b"\x18\x01"
                    if requested_early:
                        _, data = wire.inbox.get(timeout=2)
                    assert data == b"\x14\x00\x01"
                    if target == "touch-drain":
                        assert requested_early
                finally:
                    encoder.close()
            else:
                wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
                wire.ack(1)
            page.evaluate("document.getElementById('btnCodeLossless').click()")
            if not requested_early:
                assert wire.wait(0x18)[1] == b"\x18\x01"
            wire.send(b"\x56\x01\x01\0\1")
        before = image((31, 19, 74))
        for y in range(80):
            before.paste((y * 3, 97, 6), (0, y, 64, y + 1))
            before.paste((33, y * 3, 60), (64, y, 128, y + 1))
        raw = before.tobytes("raw", "BGRX")
        base_flags, copy_flags = (0xc7, 0xe6) if target == "desktop" else (0x07, 0x26)
        wire.send(_desktop_packet(2, base_flags, desktop_png(raw, 128, 80, 12000)))
        # A tap during a drain must neither duplicate the request nor reopen
        # the transport. No extra messages may come before this exact ACK.
        assert wire.inbox.get(timeout=4)[1] == b"\x14\x00\x02"
        if requested_early:
            assert page.evaluate("__chimeraWSStats.decoderFallbacks") == 1
        assert snapshot(page).tobytes() == before.tobytes()
        after = image((229, 32, 12))
        after.paste(before.crop((0, 4, 64, 80)), (0, 0))
        after.paste(before.crop((64, 0, 128, 76)), (64, 4))
        after.putpixel((104, 19), (10, 222, 56))
        raw = after.tobytes("raw", "BGRX")
        copies = [
            (0, 0, 64, 76, bytes([0, 0, 0, 4])),
            (64, 4, 64, 76, bytes([0, 64, 0, 0])),
        ]
        rects = [(0, 76, 64, 4), (64, 0, 64, 4), (104, 19, 1, 1)]
        repairs = [(*rect, small_png(raw, 512, rect)) for rect in rects]
        wire.send(_desktop_packet(3, copy_flags, [*copies, *repairs]))
        wire.ack(3)
        assert snapshot(page).tobytes() == after.tobytes()
        assert not errors and sessions.empty()
        # Illegal overlap must not commit even the valid first copy.
        invalid = (55, 4, 64, 76, bytes([0, 55, 0, 0]))
        wire.send(_desktop_packet(4, copy_flags, [copies[0], invalid, *repairs]))
        wire.ack(4)
        wire.wait(0x15)
        assert snapshot(page).tobytes() == after.tobytes()
        assert not errors and sessions.empty()


def test_eco_gl_to_auto_uses_verified_lossless_base_without_pli():
    from chimera_tp.platform.remote_damage import desktop_png

    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 3200, 30, chroma444=False)
    enc = RawVideoEncoder(command)
    try:
        with browser_viewer() as (page, wire, sessions, errors):
            assert wire.query["desktop"] == ["1"]
            toggle = "document.getElementById('btnAutoPilot').click()"
            page.evaluate(toggle)
            eco = sessions.get(timeout=4)
            assert "chroma444" not in eco.query
            eco.send(_unit(enc, 1, 164))
            eco.ack(1, 5)
            visible = "id => !document.getElementById(id).classList.contains('hidden')"
            assert page.evaluate(visible, "tvGlCanvas")
            page.evaluate(toggle)
            auto = sessions.get(timeout=4)
            assert auto.query["desktop"] == ["1"]
            # Keep the old frame visible until a complete PNG has decoded.
            assert page.evaluate(visible, "tvGlCanvas")
            raw = bytes((12, 32, 99, 0)) * (128 * 80)
            auto.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
            auto.ack(1, 5)
            assert page.evaluate(visible, "tvCanvas")
            assert not page.evaluate(visible, "tvGlCanvas")
            assert _pixel(page) == [99, 32, 12]
            stats = page.evaluate("window.__chimeraWSStats")
            assert stats["drawn"] == 1 and stats["errors"] == 0 and stats["codec"] == "PNG 1:1"
            assert not errors and sessions.empty()
    finally:
        enc.close()


@pytest.mark.parametrize("codec", ["tile", "h264"])
def test_truncated_frame_releases_known_credit_and_requires_fresh_base(codec):
    init = "window.VideoDecoder = undefined;" if codec == "tile" else ""
    with browser_viewer(init=init) as (page, wire, sessions, errors):
        assert wire.query["codec"] == [codec]
        packet = _packet(65535, (12, 14, 207))
        if codec == "h264":
            packet = packet[:1] + b"\xc7" + packet[2:]
        wire.send(packet)
        wire.ack(65535)
        size = 21 if codec == "tile" else 25
        tag = 0x54 if codec == "tile" else 0x48
        wire.send(struct.pack(">BBH", tag, 1, 0).ljust(size, b"\0"))
        wire.ack(0, timeout=1.2)
        wire.wait(0x15, timeout=1.2)
        assert _pixel(page) == [12, 14, 207]
        delta = _packet(1, (227, 204, 12), full=False)
        wire.send(delta if codec == "tile" else delta[:1] + b"\x46" + delta[2:])
        wire.ack(1)
        assert _pixel(page) == [12, 14, 207]
        fresh = _packet(2, (71, 78, 91))
        wire.send(fresh if codec == "tile" else fresh[:1] + b"\xc7" + fresh[2:])
        wire.ack(2)
        assert _pixel(page) == [71, 78, 91]
        assert not errors and sessions.empty()


def test_header_without_sequence_reconnects_without_inventing_ack():
    with browser_viewer(init="window.VideoDecoder = undefined;") as (page, wire, sessions, errors):
        wire.send(_packet(7, (135, 22, 24)))
        wire.ack(7)
        wire.send(b"\x54\x01\x00")
        new = sessions.get(timeout=3.5)
        assert wire.closed.wait(1.5)
        assert not any(data[0] == 0x14 for _, data in list(wire.inbox.queue))
        new.send(_packet(1, (14, 9, 181)))
        new.ack(1)
        assert _pixel(page) == [14, 9, 181]
        assert not errors


_KEY_LOG = """
  window.inputLog = [];
  const previousKeySend = WebSocket.prototype.send;
  WebSocket.prototype.send = function(payload) {
    const data = new Uint8Array(payload);
    if (data[0] === 0x10)
      inputLog.push(JSON.parse(new TextDecoder().decode(data.subarray(1))));
    return previousKeySend.call(this, payload);
  };
  window.simKey = (key, extra = {}) => {
    const proxy = document.getElementById('tvImeProxy');
    proxy.focus();
    proxy.dispatchEvent(new KeyboardEvent('keydown', {
      key, bubbles: true, cancelable: true, ...extra
    }));
  };
"""


@pytest.mark.parametrize("lab", [False, True])
def test_direct_key_dispatch_is_immediate_only_for_adaptive_live_socket(lab):
    with browser_viewer(init=_KEY_LOG, video_lab=lab) as (page, wire, sessions, errors):
        wire.send(_packet(1, (100, 34, 52)))
        wire.ack(1)
        now = page.evaluate("() => { simKey('a'); return inputLog.slice(); }")
        expected = {"op": "type_text", "text": "a", "backspaces": 0, "press_enter": False}
        assert now == ([expected] if lab else [])
        assert json.loads(wire.wait(0x10)[1][1:]) == expected
        page.keyboard.press("Control+ArrowRight")
        assert json.loads(wire.wait(0x10)[1][1:]) == {"op": "hotkey", "keys": ["ctrl", "right"]}
        assert not errors and sessions.empty()


def test_direct_key_does_not_split_ime_rewrites_or_duplicate_commit():
    with browser_viewer(init=_KEY_LOG) as (page, wire, sessions, errors):
        wire.send(_packet(1, (100, 34, 52)))
        wire.ack(1)
        immediate = page.evaluate("""() => {
          const proxy = document.getElementById('tvImeProxy');
          simKey('Backspace');
          simKey('Backspace');
          proxy.dispatchEvent(new CompositionEvent('compositionstart'));
          simKey('o', {isComposing:true});
          simKey('Process', {keyCode:229});
          proxy.value = 'o\\u031b';
          proxy.dispatchEvent(new CompositionEvent('compositionend', {data:'ơ'}));
          proxy.value = 'ơ';
          proxy.dispatchEvent(new InputEvent('input', {data:'ơ'}));
          simKey('i');
          return inputLog.slice();
        }""")
        assert not immediate
        rewrite = {"op": "type_text", "text": "ơi", "backspaces": 2, "press_enter": False}
        assert json.loads(wire.wait(0x10)[1][1:]) == rewrite
        page.evaluate("""() => {
          simKey('Backspace');
          simKey('u');
          simKey('Enter');
        }""")
        assert json.loads(wire.wait(0x10)[1][1:]) == {**rewrite, "text": "u", "backspaces": 1}
        assert json.loads(wire.wait(0x10)[1][1:]) == {"op": "hotkey", "keys": ["enter"]}
        page.wait_for_timeout(60)
        assert len(page.evaluate("inputLog")) == 3
        assert not errors and sessions.empty()


def test_busy_server_is_reported_and_viewer_recovers():
    with browser_viewer() as (page, wire, sessions, errors):
        wire.close(1013, "cpu_pressure")
        page.wait_for_function("document.getElementById('tvFloatStat').textContent.includes('đang bận')")
        new = sessions.get(timeout=4)
        new.send(_packet(1, (88, 73, 90)))
        new.ack(1)
        assert _pixel(page) == [88, 73, 90]
        assert not errors and sessions.empty()


def test_confirmed_desktop_changes_quality_in_place_and_restores_exact_surface():
    from chimera_tp.platform.remote_damage import desktop_png, small_png

    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 3200, 30, chroma444=False)
    enc = RawVideoEncoder(command)
    try:
        with browser_viewer() as (page, wire, sessions, errors):
            assert wire.query["desktop"] == ["1"]
            click = "document.getElementById('btnAutoPilot').click()"
            visible = "id => !document.getElementById(id).classList.contains('hidden')"
            raw = bytes((12, 32, 99, 0)) * (128 * 80)
            wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
            wire.ack(1, 5)
            assert _pixel(page) == [99, 32, 12]
            page.evaluate(click)
            eco = json.loads(wire.wait(0x11)[1][1:])
            assert (eco["max_width"], eco["bitrate_kbps"], eco["chroma444"]) == (1280, 3200, False)
            assert eco["force_full"] and sessions.empty()
            wire.send(_unit(enc, 2, 146))
            wire.ack(2, 5)
            assert page.evaluate(visible, "tvGlCanvas")
            page.evaluate(click)
            auto = json.loads(wire.wait(0x11, timeout=3)[1][1:])
            assert (auto["max_width"], auto["bitrate_kbps"], auto["chroma444"]) == (1920, 12000, True)
            assert auto["force_full"] and sessions.empty()
            assert page.evaluate(visible, "tvGlCanvas")
            restored = bytes((132, 30, 41, 0)) * (128 * 80)
            wire.send(_desktop_packet(3, 0xc7, desktop_png(restored, 128, 80, 12000)))
            wire.ack(3, 5)
            assert page.evaluate(visible, "tvCanvas")
            assert not page.evaluate(visible, "tvGlCanvas")
            assert _pixel(page) == [41, 30, 132]
            wire.send(_desktop_packet(4, 0xc6, [(0, 0, 1, 1, small_png(bytes((99, 88, 77, 0)), 4, (0, 0, 1, 1)))]))
            wire.ack(4, 5)
            assert _pixel(page) == [77, 88, 99]
            stats = page.evaluate("window.__chimeraWSStats")
            assert stats["drawn"] == 4 and stats["errors"] == 0 and stats["codec"] == "PNG 1:1"
            assert stats["lastAck"] == 4 and stats["dropped"] == 0
            assert not errors and sessions.empty()
    finally:
        enc.close()


def test_negotiated_code_swap_waits_for_real_mode_fence_and_keeps_last_pixels():
    from chimera_tp.platform.remote_damage import desktop_png

    with browser_viewer() as (page, wire, sessions, errors):
        click = "document.getElementById('btnCodeLossless').click()"
        raw = bytes((12, 32, 99, 0)) * (128 * 80)
        assert wire.query["switch"] == ["1"]
        wire.send(b"\x56\x01\x00\0\0")
        wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(1)
        page.evaluate(click)
        assert wire.wait(0x18)[1] == b"\x18\x01"
        # Motion already in flight before the request must still be drawn.
        wire.send(_desktop_packet(2, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(2)
        for bad in (b"\x56", b"\x56\x01\x01\0\1", b"\x56\x01\x00\0\2", b"\x56\x02\x01\0\2"):
            wire.send(bad)
        page.wait_for_timeout(70)
        assert _pixel(page) == [99, 32, 12]
        assert page.evaluate("window.__chimeraWSStats.modeChanges") == 0
        wire.send(b"\x56\x01\x01\0\2")
        wire.send(_packet(3, (111, 77, 88)))
        wire.ack(3)
        assert _pixel(page) == [111, 77, 88]
        assert page.evaluate("window.__chimeraWSStats.modeChanges") == 1
        page.evaluate(click)
        assert wire.wait(0x18)[1] == b"\x18\x00"
        wire.send(b"\x56\x01\x00\0\3")
        assert _pixel(page) == [111, 77, 88]
        wire.send(_desktop_packet(4, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(4)
        assert _pixel(page) == [99, 32, 12]
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["modeChanges"] == 2 and stats["mode"] == "h264"
        assert stats["lastAck"] == 4 and stats["drawn"] == 4 and stats["errors"] == 0
        assert not errors and sessions.empty()


def test_code_swap_needs_advertisement_before_the_first_frame():
    from chimera_tp.platform.remote_damage import desktop_png

    with browser_viewer() as (page, wire, sessions, errors):
        raw = bytes((12, 32, 99, 0)) * (128 * 80)
        wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(1)
        wire.send(b"\x56\x01\x00\0\0")
        page.evaluate("document.getElementById('btnCodeLossless').click()")
        replacement = sessions.get(timeout=4)
        assert replacement.query["codec"] == ["tile"]
        replacement.send(_packet(1, (40, 80, 120)))
        replacement.ack(1)
        assert _pixel(page) == [40, 80, 120]
        assert not errors


@pytest.mark.parametrize("chroma", [False, True])
def test_code_switch_during_video_keeps_frame_until_lossless_image_is_ready(chroma):
    """Cover both rendering surfaces and a delayed bitmap at the handoff."""
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires libx264")
    command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 8000, 30, chroma444=chroma)
    click = "document.getElementById('btnCodeLossless').click()"
    visible = "id => !document.getElementById(id).classList.contains('hidden')"
    init = """
        const decode = window.createImageBitmap.bind(window);
        window.createImageBitmap = async (...args) => {
            const result = await decode(...args);
            await new Promise(resolve => { window.labResumeBitmap = resolve; });
            return result;
        };
    """
    with browser_viewer(init=init, mobile=not chroma) as (page, wire, sessions, errors):
        wire.send(b"\x56\x01\x00\0\0")
        enc = RawVideoEncoder(command)
        try:
            wire.send(_unit(enc, 65535, 177))
            wire.ack(65535, 5)
        finally:
            enc.close()
        surface = "tvCanvas" if chroma else "tvGlCanvas"
        assert page.evaluate(visible, surface)
        before = _pixel(page)
        assert before[2] > 150
        page.evaluate(click + "; " + click)
        assert wire.wait(0x18)[1] == b"\x18\x01"
        wire.send(b"\x56\x01\x01\xff\xff")
        wire.send(_packet(0, (111, 77, 88)))
        page.wait_for_function("window.labResumeBitmap !== undefined")
        assert _pixel(page) == before
        assert page.evaluate(visible, surface)
        assert page.evaluate("window.__chimeraWSStats.switchPending")
        assert page.evaluate("window.__chimeraWSStats.lastAck") == 65535
        page.evaluate("window.labResumeBitmap()")
        wire.ack(0)
        assert page.evaluate(visible, "tvCanvas")
        assert _pixel(page) == [111, 77, 88]
        page.evaluate(click)
        assert wire.wait(0x18)[1] == b"\x18\x00"
        wire.send(b"\x56\x01\x00\0\0")
        assert _pixel(page) == [111, 77, 88]
        enc = RawVideoEncoder(command)
        try:
            wire.send(_unit(enc, 1, 209, 0))
            wire.ack(1, 5)
        finally:
            enc.close()
        assert page.evaluate(visible, surface)
        assert _pixel(page)[2] > 180
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["drawn"] == 3 and stats["modeChanges"] == 2 and not stats["switchPending"]
        assert not stats["errors"] and not errors and sessions.empty()


def test_missing_code_confirmation_reopens_once_without_claiming_success():
    from chimera_tp.platform.remote_damage import desktop_png

    with browser_viewer() as (page, wire, sessions, errors):
        wire.send(b"\x56\x01\x00\0\0")
        raw = bytes((12, 32, 99, 0)) * (128 * 80)
        wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(1)
        page.evaluate("document.getElementById('btnCodeLossless').click()")
        assert wire.wait(0x18)[1] == b"\x18\x01"
        page.wait_for_timeout(125)
        assert page.evaluate("window.__chimeraWSStats.modeChanges") == 0
        assert _pixel(page) == [99, 32, 12]
        retried = sessions.get(timeout=5)
        assert retried.query["codec"] == ["tile"] and "switch" not in retried.query
        retried.send(_packet(1, (40, 80, 120)))
        retried.ack(1)
        assert _pixel(page) == [40, 80, 120]
        assert not errors and sessions.empty()


def test_code_fragments_keep_old_picture_on_gap_and_recover_with_new_base():
    from chimera_tp.platform.remote_damage import desktop_png

    def strip(seq, y, h, color, *, first=False, more=True):
        packet = _packet(seq, color, rect=(0, y, 128, h), full=first)
        bits = packet[1] | (0 if first else 16) | (8 if more else 0)
        return packet[:1] + bytes([bits]) + packet[2:]

    with browser_viewer() as (page, wire, sessions, errors):
        wire.send(b"\x56\x01\x00\0\0")
        raw = bytes((12, 32, 99, 0)) * (128 * 80)
        wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(1)
        page.evaluate("document.getElementById('btnCodeLossless').click()")
        assert wire.wait(0x18)[1] == b"\x18\x01"
        wire.send(b"\x56\x01\x01\0\1")
        wire.send(strip(2, 0, 35, (80, 70, 60), first=True))
        wire.ack(2)
        assert _pixel(page) == [99, 32, 12]
        wire.send(strip(3, 36, 44, (55, 44, 33), more=False))
        wire.ack(3)
        assert wire.wait(0x15)[1] == b"\x15"
        assert _pixel(page) == [99, 32, 12]
        assert page.evaluate("window.__chimeraWSStats.modeChanges") == 0
        wire.send(strip(4, 0, 30, (10, 20, 30), first=True))
        wire.ack(4)
        wire.send(strip(5, 30, 10, (41, 51, 61)))
        wire.ack(5)
        assert _pixel(page, 30 * 128) == [99, 32, 12]
        wire.send(strip(6, 40, 40, (60, 85, 27), more=False))
        wire.ack(6)
        assert _pixel(page) == [10, 20, 30]
        assert _pixel(page, 30 * 128) == [41, 51, 61]
        assert _pixel(page, 79 * 128 + 127) == [60, 85, 27]
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["drawn"] == 2 and stats["modeChanges"] == 1
        assert stats["codec"] == "PNG 1:1" and stats["errors"] == 1
        assert not errors and sessions.empty()


def test_touch_eco_during_code_transition_waits_for_new_canvas_and_keeps_socket():
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires libx264")
    command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 3200, 30, chroma444=False)
    switch = "document.getElementById('btnCodeLossless').click()"
    auto = "document.getElementById('btnAutoPilot').click()"
    with browser_viewer(mobile=True) as (page, wire, sessions, errors):
        assert wire.query["switch"] == ["1"] and "desktop" not in wire.query
        wire.send(b"\x56\x01\x00\0\0")
        enc = RawVideoEncoder(command)
        try:
            wire.send(_unit(enc, 1, 164))
            wire.ack(1, 5)
        finally:
            enc.close()
        page.evaluate(switch)
        assert wire.wait(0x18)[1] == b"\x18\x01"
        page.evaluate(auto + "; " + auto + "; " + auto)
        page.wait_for_timeout(120)
        assert sessions.empty() and not wire.closed.is_set()
        assert page.evaluate("window.__chimeraWSStats.switchPending")
        wire.send(b"\x56\x01\x01\0\1")
        wire.send(_packet(2, (60, 50, 40)))
        # A new profile before this ACK would be discarded by wire.ack().
        wire.ack(2)
        eco = json.loads(wire.wait(0x11, timeout=2)[1][1:])
        assert (eco["max_width"], eco["bitrate_kbps"], eco["chroma444"]) == (1280, 3200, False)
        assert _pixel(page) == [60, 50, 40]
        wire.send(_packet(3, (40, 50, 60)))
        wire.ack(3)
        page.evaluate(switch)
        assert wire.wait(0x18)[1] == b"\x18\x00"
        wire.send(b"\x56\x01\x00\0\3")
        enc = RawVideoEncoder(command)
        try:
            wire.send(_unit(enc, 4, 180))
            wire.ack(4, 5)
        finally:
            enc.close()
        page.evaluate(auto)
        restored = json.loads(wire.wait(0x11, timeout=2)[1][1:])
        assert (restored["max_width"], restored["bitrate_kbps"], restored["chroma444"]) == (1920, 5500, False)
        assert page.evaluate("window.__chimeraWSStats.modeChanges") == 2
        assert sessions.empty() and not errors


def test_visible_lab_mobile_starts_without_waiting_for_an_animation_tick():
    """Two access units can arrive together before the first animation tick."""
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 8000, 30, chroma444=False)
    init = """
        const raf = window.requestAnimationFrame.bind(window);
        const waiting = [];
        window.requestAnimationFrame = cb => {
            if (!window.holdAnimation) return raf(cb);
            waiting.push(cb);
            return 0;
        };
        window.resumeAnimation = () => {
            window.holdAnimation = false;
            for (const cb of waiting.splice(0)) raf(cb);
        };
    """
    enc = RawVideoEncoder(command)
    try:
        units = [_unit(enc, i, value, pts=33 * i) for i, value in [(1, 90), (2, 190)]]
    finally:
        enc.close()
    with browser_viewer(init=init, mobile=True, size=(390, 844)) as (page, wire, sessions, errors):
        assert wire.query["switch"] == ["1"] and "chroma444" not in wire.query
        wire.send(b"\x56\x01\x00\x00\x00")
        page.evaluate("window.holdAnimation = true")
        page.wait_for_timeout(90)
        for unit in units:
            wire.send(unit)
        try:
            wire.ack(1, 1.7)
            assert _pixel(page)[2] >= 70
        finally:
            page.evaluate("window.resumeAnimation()")
        wire.ack(2, 2)
        assert _pixel(page)[2] > 160
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["drawn"] == 2 and not stats["dropped"] and stats["lastAck"] == 2
        assert page.evaluate("labLog.map(e => e[0])") == ["draw", "ack"] * 2
        assert not stats["errors"] and not errors and sessions.empty()


def _record_bitmaps():
    return """
      const decode = window.createImageBitmap.bind(window);
      window.testTiles = [];
      window.createImageBitmap = async (...args) => {
        const result = await decode(...args);
        window.testTiles.push(result);
        return result;
      };
    """


def test_cached_small_tiles_are_exact_bounded_and_released_on_monitor_switch():
    from chimera_tp.platform.remote_damage import desktop_png

    raw = Image.new("RGB", (128, 80), (14, 24, 61)).tobytes("raw", "BGRX")
    base = desktop_png(raw, 128, 80, 12000)
    with browser_viewer(init=_record_bitmaps()) as (page, wire, sessions, errors):
        wire.send(_desktop_packet(1, 0xc7, base))
        wire.ack(1)
        decoded = page.evaluate("testTiles.length")
        for seq in range(2, 8):
            color = (255, 0, 5) if seq % 2 else (0, 255, 5)
            payload = _packet(0, color, rect=(0, 0, 7, 9), full=False)[34:]
            wire.send(_desktop_packet(seq, 0xc6, [(seq * 9, 4, 7, 9, payload)]))
            wire.ack(seq)
        for seq in range(2, 8):
            assert _pixel(page, 4 * 128 + seq * 9) == ([255, 0, 5] if seq % 2 else [0, 255, 5])
        assert page.evaluate("testTiles.length") == decoded + 2
        stats = page.evaluate("__chimeraWSStats")
        assert (stats["tileCacheHits"], stats["cachedTiles"]) == (4, 2)
        for seq in range(8, 46):
            payload = _packet(0, (seq, 4, 9), rect=(0, 0, 7, 9), full=False)[34:]
            wire.send(_desktop_packet(seq, 0xc6, [(0, 0, 7, 9, payload)]))
            wire.ack(seq)
        assert _pixel(page) == [45, 4, 9]
        assert page.evaluate("testTiles.filter(t => t.width).length") == 32
        assert page.evaluate("__chimeraWSStats.cachedTiles") == 32
        page.evaluate("""() => {
            const select = document.getElementById('liveMonitor');
            select.add(new Option('Other', '2'));
            select.value = '2';
            select.dispatchEvent(new Event('change'));
        }""")
        current = sessions.get(timeout=5)
        assert current.query["monitor"] == ["2"]
        page.wait_for_function("testTiles.every(t => t.width === 0)")
        current.send(_desktop_packet(1, 0xc7, base))
        current.ack(1)
        current.send(_desktop_packet(2, 0xc6, [(0, 0, 7, 9, payload)]))
        current.ack(2)
        assert _pixel(page) == [45, 4, 9]
        assert page.evaluate("__chimeraWSStats.tileCacheHits") == 0
        assert not errors


def test_cached_patch_cannot_bypass_dimensions_or_commit_a_broken_sibling():
    from chimera_tp.platform.remote_damage import desktop_png

    raw = Image.new("RGB", (128, 80), (14, 24, 61)).tobytes("raw", "BGRX")
    base = desktop_png(raw, 128, 80, 12000)
    value = _packet(0, (249, 80, 21), rect=(0, 0, 3, 4), full=False)[34:]
    with browser_viewer(init=_record_bitmaps()) as (page, wire, _, errors):
        wire.send(_desktop_packet(1, 0xc7, base))
        wire.ack(1)
        wire.send(_desktop_packet(2, 0xc6, [(8, 9, 3, 4, value)]))
        wire.ack(2)
        assert page.evaluate("__chimeraWSStats.cachedTiles") == 1
        # A valid cache hit and an invalid sibling must leave the visible image intact.
        wire.send(_desktop_packet(3, 0xc6, [(0, 0, 3, 4, value), (9, 20, 3, 4, b"broken")]))
        wire.ack(3)
        wire.wait(0x15)
        assert _pixel(page) == [14, 24, 61]
        assert _pixel(page, 9 * 128 + 8) == [249, 80, 21]
        wire.send(_desktop_packet(4, 0xc7, base))
        wire.ack(4)
        wire.send(_desktop_packet(5, 0xc6, [(8, 9, 3, 4, value)]))
        wire.ack(5)
        wire.send(_desktop_packet(6, 0xc6, [(0, 0, 4, 3, value)]))
        wire.ack(6)
        wire.wait(0x15)
        assert _pixel(page) == [14, 24, 61]
        assert page.evaluate("__chimeraWSStats.errors") == 2
        assert not errors


def test_high_entropy_and_oversize_png_never_pin_a_cache_entry():
    import random

    from chimera_tp.platform.remote_damage import desktop_png, small_png

    raw = Image.new("RGB", (128, 80), (24, 55, 90)).tobytes("raw", "BGRX")
    randomizer = random.Random(4802)
    with browser_viewer(init=_record_bitmaps()) as (page, wire, _, errors):
        wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 12000)))
        wire.ack(1)
        for seq, (w, h, random_pixels) in enumerate(((14, 20, True), (76, 62, False)), 2):
            pixels = randomizer.randbytes(w * h * 4) if random_pixels else bytes(w * h * 4)
            png = small_png(pixels, w * 4, (0, 0, w, h))
            wire.send(_desktop_packet(seq, 0xc6, [(0, 0, w, h, png)]))
            wire.ack(seq)
            expected = list(Image.frombytes("RGB", (w, h), pixels, "raw", "BGRX").getpixel((0, 0)))
            assert _pixel(page) == expected
            assert page.evaluate("__chimeraWSStats.cachedTiles") == 0
            assert page.evaluate("testTiles.every(t => !t.width)")
        assert not errors


@pytest.mark.parametrize("lab,mobile,expected", [
    (True, False, True), (True, True, True), (False, False, False), (False, True, False),
])
def test_repeated_pixel_surface_only_on_opted_in_viewers(lab, mobile, expected):
    with browser_viewer(video_lab=lab, mobile=mobile) as (page, _, _, errors):
        options = page.evaluate("""() => document.getElementById('tvCanvas')
            .getContext('2d').getContextAttributes()""")
        assert options["alpha"] is False
        assert options["willReadFrequently"] is expected
        assert not errors


@pytest.mark.parametrize("lab,mobile", [(True, False), (True, True), (False, False), (False, True)])
def test_simpler_compositing_only_in_live_lab(lab, mobile):
    with browser_viewer(video_lab=lab, mobile=mobile) as (page, wire, _, errors):
        wire.send(_packet(1, (23, 124, 245)))
        wire.ack(1)
        state = page.evaluate("""() => {
          const stage = document.getElementById('tvStage');
          const pane = document.getElementById('pane-live');
          const bar = document.querySelector('.tv-inline-bar');
          const old = stage.classList.contains('kb-armed');
          stage.classList.add('kb-armed');
          const props = getComputedStyle(stage);
          const result = {
            backdrop: getComputedStyle(document.body, '::before').display,
            entry: getComputedStyle(pane).animationName,
            blur: getComputedStyle(bar).backdropFilter,
            shadow: props.boxShadow,
            ring: props.outlineStyle === 'solid' && parseFloat(props.outlineWidth) >= 1
          };
          stage.classList.toggle('kb-armed', old);
          return result;
        }""")
        if lab:
            assert state == {"backdrop": "none", "entry": "none", "blur": "none",
                             "shadow": "none", "ring": True}
            if mobile:
                assert page.evaluate("""() => ['toast', 'btnBackHub', 'tvCapWheel'].every(id => {
                  const style = getComputedStyle(document.getElementById(id));
                  return style.boxShadow === 'none' && style.backdropFilter === 'none';
                })""")
        else:
            assert state["backdrop"] != "none" and state["entry"] == "paneIn"
            assert state["blur"].startswith("blur(")
            assert "inset" in state["shadow"]
        assert _pixel(page)[:3] == [23, 124, 245]
        page.locator('[data-tab="power"]').click()
        assert page.evaluate("getComputedStyle(document.body, '::before').display !== 'none'")
        assert not errors


def test_mobile_requires_negotiation_and_a_complete_exact_base_after_video():
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import desktop_png, small_png

    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    command = worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 5500, 30, chroma444=False)
    before = Image.new("RGB", (128, 80), (8, 24, 64))
    raw = before.tobytes("raw", "BGRX")
    tiles = desktop_png(raw, 128, 80, 5500)
    update = [(9, 23, 1, 1, small_png(bytes((54, 41, 251, 0)), 4, (0, 0, 1, 1)))]

    with browser_viewer(mobile=True) as (page, wire, _, errors):
        assert wire.query.get("tiles420") == ["1"]
        assert "chroma444" not in wire.query and "desktop" not in wire.query
        # An older worker which never sent the switch fence cannot issue
        # enhanced native surfaces on a mobile socket.
        wire.send(_desktop_packet(1, 0xc7, tiles))
        wire.ack(1)
        wire.wait(0x15)
        assert not errors

    enc = RawVideoEncoder(command)
    try:
        with browser_viewer(size=(390, 844), mobile=True) as (page, wire, sessions, errors):
            wire.send(b"\x56\x01\x00\x00\x00")
            wire.send(_desktop_packet(1, 0xc7, tiles))
            wire.ack(1)
            assert snapshot(page).tobytes() == before.tobytes()
            wire.send(_desktop_packet(2, 0xc6, update))
            wire.ack(2)
            assert snapshot(page).getpixel((9, 23)) == (251, 41, 54)
            wire.send(_unit(enc, 3, 170))
            wire.ack(3)
            assert abs(_pixel(page, 640 * 12)[2] - 170) <= 5
            assert page.locator("#tvGlCanvas").is_visible()
            wire.send(_desktop_packet(4, 0xc7, tiles))
            wire.ack(4)
            assert snapshot(page).tobytes() == before.tobytes()
            assert page.locator("#tvGlCanvas").is_hidden()
            assert page.locator("#tvCanvas").is_visible()
            wire.send(_desktop_packet(5, 0xc6, update))
            wire.ack(5)
            assert snapshot(page).getpixel((9, 23)) == (251, 41, 54)
            stats = page.evaluate("window.__chimeraWSStats")
            assert stats["codec"] == "PNG 1:1" and stats["mode"] == "h264"
            assert stats["errors"] == stats["dropped"] == 0 and stats["drawn"] == 5
            assert sessions.empty() and not errors
    finally:
        enc.close()


def test_mobile_does_not_patch_partial_pixels_over_a_420_surface():
    from chimera_tp.platform.remote_damage import small_png

    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        pytest.skip("requires FFmpeg")
    enc = RawVideoEncoder(worker._build_h264_ffmpeg_cmd(ff, 640, 360, 640, 360, 5500, 30, chroma444=False))
    try:
        with browser_viewer(mobile=True) as (page, wire, _, errors):
            wire.send(b"\x56\x01\x00\x00\x00")
            wire.send(_unit(enc, 1, 119))
            wire.ack(1)
            rgb = _pixel(page)
            patch = [(0, 0, 1, 1, small_png(bytes((54, 41, 251, 0)), 4, (0, 0, 1, 1)))]
            wire.send(_desktop_packet(2, 0xc6, patch))
            wire.ack(2)
            wire.wait(0x15)
            assert _pixel(page) == rgb and page.locator("#tvGlCanvas").is_visible()
            assert not errors
    finally:
        enc.close()


@pytest.mark.parametrize("mobile", [False, True])
def test_parallel_columns_commit_as_one_native_image_or_leave_prior_pixels(mobile):
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import small_png

    def column(x, width, rgb):
        raw = Image.new("RGB", (width, 80), rgb).tobytes("raw", "BGRX")
        return x, 0, width, 80, small_png(raw, width * 4, (0, 0, width, 80))

    with browser_viewer(mobile=mobile) as (page, wire, sessions, errors):
        assert wire.query.get("columns") == ["1"]
        wire.send(b"\x56\x01\x00\x00\x00")
        colors = [(5 + i * 29, 90, 202) for i in range(8)]
        columns = [column(i * 16, 16, color) for i, color in enumerate(colors)]
        wire.send(_desktop_packet(1, 0xc7, columns))
        wire.ack(1)
        expected = b"".join(bytes(c) * 16 for c in colors) * 80
        assert snapshot(page).tobytes() == expected
        corrupt = [column(0, 64, (220, 52, 12)), (64, 0, 64, 80, b"bad-png")]
        wire.send(_desktop_packet(2, 0xc7, corrupt))
        wire.ack(2)
        wire.wait(0x15)
        assert snapshot(page).tobytes() == expected
        wire.send(_desktop_packet(3, 0xc7, [column(0, 128, (12, 52, 80))]))
        wire.ack(3)
        assert snapshot(page).tobytes() == bytes((12, 52, 80)) * 128 * 80
        assert sessions.empty() and not errors


@pytest.mark.parametrize("damage", ["missing", "overlap", "order", "gap", "different_height", "too_many"])
def test_missing_or_overlapping_column_must_never_replace_visible_image(damage):
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import small_png

    def part(x, w, h=80):
        pixels = b"\x30\x50\x70\x00" * w * h
        return x, 0, w, h, small_png(pixels, w * 4, (0, 0, w, h))

    parts = [part(0, 32), part(32, 48), part(80, 48)]
    if damage == "missing":
        parts.pop()
    if damage == "overlap":
        parts[1] = part(31, 48)
    if damage == "order":
        parts.reverse()
    if damage == "gap":
        parts[1] = part(33, 47)
    if damage == "different_height":
        parts[-1] = part(80, 48, 79)
    if damage == "too_many":
        parts = [part(x, 8) for x in range(0, 128, 8)]
    with browser_viewer(mobile=True) as (page, wire, _, errors):
        wire.send(b"\x56\x01\x00\x00\x00")
        base = small_png(b"\x44\x33\x22\xff" * 128 * 80, 128 * 4, (0, 0, 128, 80))
        wire.send(_desktop_packet(1, 0xc7, [(0, 0, 128, 80, base)]))
        wire.ack(1)
        wire.send(_desktop_packet(2, 0xc7, parts))
        wire.ack(2)
        wire.wait(0x15)
        assert snapshot(page).tobytes() == b"\x22\x33\x44" * 128 * 80
        assert not errors


@pytest.mark.parametrize("mobile,dy", [(False, 8), (False, -8), (True, 8), (True, -8)])
def test_ordered_repeated_edge_reads_new_location_before_either_png(mobile, dy):
    import struct
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import desktop_png, small_png

    original = Image.new("RGB", (128, 80))
    for y in range(80):
        original.paste((y*3, 3, 240-y), (0, y, 128, y+1))
    new = original.copy()
    new.paste(original, (0, dy))
    dest = 0 if dy > 0 else 72
    new.paste(new.crop((0, 25, 128, 33)), (0, dest))
    new.putpixel((12, dest + 4), (10, 20, 77))
    new.putpixel((1, 25), (5, 55, 71))
    b = new.tobytes("raw", "BGRX")
    moves = [
        (0, max(0, dy), 128, 72, struct.pack(">HH", 0, max(0, -dy))),
        (0, dest, 128, 8, struct.pack(">HH", 0, 25)),
    ]
    for rect in ((12, dest+4, 1, 1), (1, 25, 1, 1)):
        moves.append((*rect, small_png(b, 512, rect)))

    with browser_viewer(mobile=mobile) as (page, wire, sessions, errors):
        assert wire.query.get("repeat") == ["1"]
        wire.send(b"\x56\x01\0\0\0")
        pixels = original.tobytes("raw", "BGRX")
        wire.send(_desktop_packet(1, 0xc7, desktop_png(pixels, 128, 80, 10000)))
        wire.ack(1)
        wire.send(_desktop_packet(2, 0xe6, moves))
        wire.ack(2)
        assert snapshot(page).tobytes() == new.tobytes()
        stats = page.evaluate("__chimeraWSStats")
        assert stats["copies"] == 2 and stats["repeatedEdges"] == 1 and stats["errors"] == 0
        assert sessions.empty() and not errors


@pytest.mark.parametrize("bad", ["source", "dest", "height", "inexact", "no_switch", "corrupt", "third"])
def test_invalid_repeated_edge_preserves_visible_pixels(bad):
    import struct
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import desktop_png, small_png

    with browser_viewer() as (page, wire, sessions, errors):
        if bad != "no_switch":
            wire.send(b"\x56\x01\0\0\0")
        original = Image.new("RGB", (128, 80), (40, 100, 180))
        original.paste((30, 16, 29), (0, 0, 128, 32))
        raw = original.tobytes("raw", "BGRX")
        wire.send(_desktop_packet(1, 0xc7, desktop_png(raw, 128, 80, 10000)))
        wire.ack(1)
        moves = [
            (0, 0, 128, 72, struct.pack(">HH", 0, 8)),
            (0, 71 if bad == "dest" else 72, 128, 7 if bad == "height" else 8,
             struct.pack(">HH", 0, 68 if bad == "source" else 12)),
        ]
        if bad == "third":
            moves.append(moves[-1])
        png = small_png(raw, 512, (0, 0, 1, 1))
        moves.append((0, 72, 1, 1, b"not a png" if bad == "corrupt" else png))
        wire.send(_desktop_packet(2, 0x66 if bad == "inexact" else 0xe6, moves))
        wire.ack(2)
        wire.wait(0x15)
        assert snapshot(page).tobytes() == original.tobytes()
        assert page.evaluate("__chimeraWSStats.repeatedEdges") == 0
        assert sessions.empty() and not errors


@pytest.mark.parametrize("mobile", [True, False])
@pytest.mark.parametrize("inflater", [True, False])
def test_auto_exact_base_decodes_bounded_rgb_and_never_commits_a_bad_sibling(mobile, inflater):
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform.remote_damage import desktop_png, small_png

    init = "" if inflater else "Object.defineProperty(window, 'DecompressionStream', {value:undefined});"
    before = Image.new("RGB", (128, 80), (12, 33, 44))
    base = desktop_png(before.tobytes("raw", "BGRX"), 128, 80, 5500)
    tile = small_png(bytes((23, 41, 251, 0)) * 3072, 256, (0, 0, 64, 48))
    size = (390, 844) if mobile else (1366, 768)
    with browser_viewer(init=init, size=size, mobile=mobile) as (page, wire, sessions, errors):
        assert wire.query["switch"] == ["1"]
        assert wire.query["tiles420" if mobile else "desktop"] == ["1"]
        wire.send(b"\x56\x01\x00\x00\x00")
        wire.send(_desktop_packet(1, 0xc7, base))
        wire.ack(1)
        assert page.evaluate("__chimeraWSStats.rgbPatches") == 0
        wire.send(_desktop_packet(2, 0xc6, [(4, 2, 64, 48, tile)]))
        wire.ack(2)
        expected = before.copy()
        expected.paste((251, 41, 23), (4, 2, 68, 50))
        assert snapshot(page).tobytes() == expected.tobytes()
        assert page.evaluate("__chimeraWSStats.rgbPatches") == int(inflater)
        if inflater:
            damaged = bytearray(tile)
            damaged[-16] ^= 1
            wire.send(_desktop_packet(3, 0xc6, [(0, 32, 64, 48, tile),
                                               (64, 32, 64, 48, bytes(damaged))]))
            wire.ack(3)
            wire.wait(0x15)
            assert snapshot(page).tobytes() == expected.tobytes()
            assert page.evaluate("__chimeraWSStats.rgbPatches") == 1
            assert page.evaluate("__chimeraWSStats.errors") == 1
        assert sessions.empty() and not errors


def _atlas_frame():
    from chimera_tp.platform.remote_damage import desktop_png
    from chimera_tp.platform.remote_scroll import _repair_atlas

    initial = Image.new("RGB", (128, 80))
    for y in range(80):
        initial.paste((y*3, 25, 249-y), (0, y, 128, y+1))
    prepared = desktop_png(initial.tobytes("raw", "BGRX"), 128, 80, 12000)
    expected = initial.copy()
    expected.paste(initial, (0, -8))
    expected.paste(expected.crop((0, 33, 128, 41)), (0, 72))
    rects = [(0, 33, 38, 8), (89, 75, 39, 5), (60, 72, 14, 7), (0, 0, 14, 12)]
    for i, (x, y, w, h) in enumerate(rects):
        expected.paste((i*31, 210-i, i*27), (x, y, x+w, y+h))
        expected.putpixel((x+w-1, y+h-1), (147, 7, 128))
    tiles = [
        (0, 0, 128, 72, struct.pack(">HH", 0, 8)),
        (0, 72, 128, 8, struct.pack(">HH", 0, 33)),
        _repair_atlas(expected.tobytes("raw", "BGRX"), 512, rects),
    ]
    assert tiles[2] is not None
    return initial, prepared, tiles, expected


@pytest.mark.parametrize("mobile", [False, True])
@pytest.mark.parametrize("inflater", [False, True])
def test_atlas_decodes_one_png_and_paints_after_both_copies(mobile, inflater):
    from benchmarks.bench_remote_video import snapshot

    init = "" if inflater else "Object.defineProperty(window, 'DecompressionStream', {value:undefined});"
    initial, base, tiles, expected = _atlas_frame()
    with browser_viewer(mobile=mobile, init=init) as (page, wire, sessions, errors):
        assert wire.query.get("atlas") == ["1"] and wire.query["repeat"] == ["1"]
        wire.send(b"\x56\x01\0\0\0")
        wire.send(_desktop_packet(1, 0xc7, base))
        wire.ack(1)
        assert snapshot(page).tobytes() == initial.tobytes()
        wire.send(_desktop_packet(2, 0xe6, tiles))
        wire.ack(2)
        stats = page.evaluate("__chimeraWSStats")
        assert stats["copies"] == 2 and stats["repeatedEdges"] == 1 and not stats["errors"]
        assert stats["repairAtlases"] == 1 and stats["atlasRects"] == 4
        assert stats["rgbPatches"] == int(inflater) and not stats["cachedTiles"]
        assert snapshot(page).tobytes() == expected.tobytes()
        assert not errors and sessions.empty()


@pytest.mark.parametrize("fault", [
    "version", "count", "table_crc", "png_crc", "extra", "source", "destination", "zero",
    "overlap_source", "overlap_dest", "large", "wrong_size", "wrong_monitor", "wrong_origin",
    "too_many", "single_copy", "no_reply", "no_offer", "truncated", "extra_image",
])
def test_atlas_rejects_damaged_repair_before_copy_and_recovers(fault):
    import zlib
    from benchmarks.bench_remote_video import snapshot
    from chimera_tp.platform import remote_mobile_ui

    initial, base, tiles, _ = _atlas_frame()
    html = remote_mobile_ui.render_remote_html(default_peer="fixture", peers=["fixture"])
    if fault == "no_offer":
        html = html.replace(b"const wantAtlas = repeatRows;", b"const wantAtlas = false;")
    x, y, width, height, payload = tiles[-1]
    data = bytearray(payload)
    end = 4 + data[3] * 12
    if fault == "version":
        data[2] = 9
    if fault == "count":
        data[3] = 1
    if fault == "too_many":
        data[3] = 17
    if fault == "source":
        struct.pack_into(">H", data, 4+8, width)
    if fault == "destination":
        struct.pack_into(">H", data, 4, 127)
    if fault == "zero":
        struct.pack_into(">H", data, 4+6, 0)
    if fault == "overlap_dest":
        data[16:20] = data[4:8]
    if fault == "overlap_source":
        data[24:28] = data[12:16]
    struct.pack_into(">I", data, end, zlib.crc32(data[:end]))
    if fault == "table_crc":
        data[end+3] ^= 1
    if fault == "png_crc":
        data[-16] ^= 2
    if fault == "large":
        width, height = 512, 512
    if fault == "wrong_size":
        width += 1
    if fault == "extra":
        data.extend(b"junk")
    if fault == "truncated":
        data = data[:end-1]
    tiles[-1] = x, y, width, height, bytes(data)
    if fault == "single_copy":
        tiles.pop(1)
    if fault == "extra_image":
        tiles.append(base[0])

    # CRC and dimensions are required even without a stream inflater.
    init = "Object.defineProperty(window, 'DecompressionStream', {value:undefined});"
    with browser_viewer(init=init, html=html) as (page, wire, sessions, errors):
        assert ("atlas" in wire.query) == (fault != "no_offer")
        if fault != "no_reply":
            wire.send(b"\x56\x01\0\0\0")
        wire.send(_desktop_packet(1, 0xc7, base))
        wire.ack(1)
        message = bytearray(_desktop_packet(2, 0xe6, tiles))
        if fault == "wrong_monitor":
            struct.pack_into(">H", message, 12, 129)
        if fault == "wrong_origin":
            struct.pack_into(">h", message, 8, -20)
        wire.send(bytes(message))
        wire.ack(2)
        wire.wait(0x15)
        assert snapshot(page).tobytes() == initial.tobytes()
        stats = page.evaluate("__chimeraWSStats")
        assert stats["errors"] == 1 and not stats["copies"] and not stats["repairAtlases"]
        wire.send(_desktop_packet(3, 0xc7, base))
        wire.ack(3)
        assert snapshot(page).tobytes() == initial.tobytes()
        assert not errors and sessions.empty()

