"""Replay negotiated tile-only control on both browser engines, without desktop input."""
from __future__ import annotations

import os
from pathlib import Path
import struct

import pytest
from PIL import Image

from benchmarks.bench_remote_video import snapshot
from benchmarks.remote_video_lab import browser_viewer
from chimera_tp.platform.remote_damage import small_png
from chimera_tp.platform.remote_tiles import encode_tile_packet

pw = pytest.importorskip("playwright.sync_api")
WIDTH, HEIGHT = 456, 256

# Chromium often supports AVC on Windows. Explicitly exercise the path a
# browser without the WebCodecs API takes, while leaving the tile decoder alone.
INIT = """
if (location.hostname !== '127.0.0.1') throw Error('loopback only');
Object.defineProperty(window, 'VideoDecoder', {value: undefined, configurable: true});
"""


@pytest.fixture(scope="module", params=("chromium", "webkit"))
def engine(request):
    with pw.sync_playwright() as player:
        if request.param == "chromium":
            chrome = Path(os.getenv("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            if os.getenv("CHIMERA_LAB_CHROME") or chrome.exists():
                return request.param
        if not Path(getattr(player, request.param).executable_path).exists():
            pytest.skip("missing optional browser " + request.param)
        return request.param


def packet(seq, flags, parts):
    return encode_tile_packet(
        seq=seq, flags=flags, full_w=WIDTH, full_h=HEIGHT,
        mon_left=0, mon_top=0, mon_w=WIDTH, mon_h=HEIGHT,
        cur_x=100, cur_y=80, mon_count=1, tiles=parts,
    )


def scene():
    source = Image.new("RGB", (WIDTH, HEIGHT))
    for y in range(HEIGHT):
        source.paste((y // 2, 20, y), (0, y, WIDTH, y+1))
    return source


def crop(image, x, y, w, h):
    box = x, y, w, h
    return (*box, small_png(image.tobytes("raw", "BGRX"), WIDTH * 4, box))


def base(image):
    return [crop(image, x, 0, 152, HEIGHT) for x in range(0, WIDTH, 152)]


def step(image):
    output = image.copy()
    output.paste(image.crop((0, 12, WIDTH, HEIGHT)), (0, 0))
    output.paste(output.crop((0, 30, WIDTH, 42)), (0, HEIGHT-12))
    output.putpixel((4, HEIGHT-3), (255, 20, 0))
    output.putpixel((4, 34), (32, 144, 201))
    return output, [
        (0, 0, WIDTH, HEIGHT-12, struct.pack(">HH", 0, 12)),
        (0, HEIGHT-12, WIDTH, 12, struct.pack(">HH", 0, 30)),
        crop(output, 4, HEIGHT-3, 1, 1), crop(output, 4, 34, 1, 1),
    ]


def test_verified_tile_surface_keeps_original_pixels_and_never_requests_video(engine):
    with browser_viewer(init=INIT, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        assert wire.query["codec"] == ["tile"]
        assert {"switch", "tiles420", "chroma444", "desktop"}.isdisjoint(wire.query)
        assert all(wire.query[key] == ["1"] for key in ("surface", "repeat", "columns", "lossless", "copyrect"))
        wire.send(b"\x56\x01\x01\0\0")
        original = scene()
        wire.send(packet(1, 0x07, base(original)))
        wire.ack(1)
        assert snapshot(page).tobytes() == original.tobytes()
        expected, moves = step(original)
        wire.send(packet(2, 0x26, moves))
        wire.ack(2)
        assert snapshot(page).tobytes() == expected.tobytes()
        # A split, full repaint must leave the old image visible until its last row.
        wire.send(packet(3, 0x0f, [crop(original, 0, 0, WIDTH, HEIGHT // 2)]))
        wire.ack(3)
        assert snapshot(page).tobytes() == expected.tobytes()
        wire.send(packet(4, 0x16, [crop(original, 0, HEIGHT // 2, WIDTH, HEIGHT // 2)]))
        wire.ack(4)
        assert snapshot(page).tobytes() == original.tobytes()
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["copies"] == 2 and stats["repeatedEdges"] == 1
        assert not stats["errors"] and not stats["modeChanges"]
        assert sessions.empty() and not errors


@pytest.mark.parametrize("problem", ["gap", "overlap", "incomplete", "wrong_mode", "late", "corrupt"])
def test_tile_only_viewer_recovers_without_partially_changing_the_canvas(engine, problem):
    with browser_viewer(init=INIT, mobile=True, size=(844, 390), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        original = scene()
        if problem != "late":
            wire.send(b"\x56\x01\x00\0\0" if problem == "wrong_mode" else b"\x56\x01\x01\0\0")
        wire.send(packet(1, 7, base(original)))
        wire.ack(1)
        expected, moves = step(original)
        if problem == "late":
            wire.send(b"\x56\x01\x01\0\0")
        if problem in ("late", "wrong_mode", "corrupt"):
            if problem == "corrupt":
                moves[-1] = (*moves[-1][:4], b"not a PNG")
            wire.send(packet(2, 0x26, moves))
        else:
            columns = base(expected)
            if problem == "incomplete":
                columns.pop()
            else:
                x, *rest = columns[1]
                columns[1] = (x + (1 if problem == "gap" else -1), *rest)
            wire.send(packet(2, 7, columns))
        wire.wait(0x15)
        assert snapshot(page).tobytes() == original.tobytes()
        wire.send(packet(3, 7, base(expected)))
        wire.ack(3)
        assert snapshot(page).tobytes() == expected.tobytes()
        assert sessions.empty() and not errors


@pytest.mark.parametrize("fault", ["orphan", "interrupted", "sequence", "geometry", "lossy_copy", "late_part"])
def test_code_surface_never_uses_an_unconfirmed_base(engine, fault):
    """A lost or interleaved strip must never authorize a new delta."""
    with browser_viewer(init=INIT, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(b"\x56\x01\x01\0\0")
        original = scene()
        changed, moves = step(original)
        wire.send(packet(1, 7, base(original)))
        wire.ack(1)
        lower = [crop(changed, 0, 128, WIDTH, 128)]
        old = snapshot(page).tobytes()
        assert old == original.tobytes()
        seq = 2
        if fault == "orphan":
            wire.send(packet(seq, 0x16, lower))
        elif fault == "lossy_copy":
            import io

            data = io.BytesIO()
            original.save(data, format="JPEG")
            wire.send(packet(seq, 1, [(0, 0, WIDTH, HEIGHT, data.getvalue())]))
            wire.ack(seq)
            old = snapshot(page).tobytes()
            seq += 1
            wire.send(packet(seq, 0x26, [moves[0], *lower]))
        else:
            wire.send(packet(seq, 0x0f, [crop(changed, 0, 0, WIDTH, 128)]))
            wire.ack(seq)
            assert snapshot(page).tobytes() == old
            seq += 2 if fault == "sequence" else 1
            if fault == "late_part":
                # A new independently decodable full frame replaces an incomplete one.
                wire.send(packet(seq, 7, base(original)))
                wire.ack(seq)
                seq += 1
            flags = 0x06 if fault == "interrupted" else 0x16
            data = bytearray(packet(seq, flags, lower))
            if fault == "geometry":
                struct.pack_into(">h", data, 8, -17)
            wire.send(bytes(data))
        wire.wait(0x15, timeout=1.5)
        assert snapshot(page).tobytes() == old
        wire.send(packet(seq + 1, 7, base(changed)))
        wire.ack(seq + 1)
        assert snapshot(page).tobytes() == changed.tobytes()
        assert sessions.empty() and not errors


def test_ordinary_split_edits_are_not_mistaken_for_a_full_repaint(engine):
    with browser_viewer(init=INIT, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(b"\x56\x01\x01\0\0")
        original = scene()
        wire.send(packet(1, 7, base(original)))
        wire.ack(1)
        for seq, x, flags in [(2, 12, 0x0e), (3, 72, 0x1e), (4, 346, 0x16)]:
            original.putpixel((x, 66), (32, 200, seq))
            wire.send(packet(seq, flags, [crop(original, x, 66, 1, 1)]))
            wire.ack(seq)
        assert snapshot(page).tobytes() == original.tobytes()
        stats = page.evaluate("window.__chimeraWSStats")
        assert stats["drawn"] == 2 and not stats["errors"]
        assert sessions.empty() and not errors


def test_native_patch_checks_bounds_crc_and_commits_siblings_together(engine):
    import zlib

    from chimera_tp.platform.remote_damage import _make_png

    with browser_viewer(init=INIT, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(b"\x56\x01\x01\0\0")
        original = scene()
        wire.send(packet(1, 7, base(original)))
        wire.ack(1)
        expected = original.copy()
        expected.paste((78, 142, 54), (18, 11, 121, 62))
        changed = crop(expected, 18, 11, 103, 51)
        wire.send(packet(2, 6, [changed]))
        wire.ack(2)
        assert snapshot(page).tobytes() == expected.tobytes()
        assert page.evaluate("window.__chimeraWSStats.rgbPatches") == 1
        payload = bytearray(changed[4])
        bad_crc = payload.copy()
        bad_crc[-16] ^= 1
        bad_dims = payload.copy()
        bad_dims[19] += 1
        bad_dims[29:33] = struct.pack(">I", zlib.crc32(bad_dims[12:29]))
        oversized = _make_png(bytearray(180000), 103, 51)
        truncated = _make_png(bytearray(310 * 50), 103, 51)
        seq = 3
        for damaged in (bad_crc, bad_dims, oversized, truncated):
            # The first part is valid and would visibly change the image.
            # Neither it nor a bad part can enter the committed tile cache.
            sibling = crop(original, 23, 15, 37, 11)
            before = page.evaluate("window.__chimeraWSStats.cachedTiles")
            wire.send(packet(seq, 6, [sibling, (*changed[:4], bytes(damaged))]))
            wire.ack(seq)
            wire.wait(0x15)
            assert snapshot(page).tobytes() == expected.tobytes()
            assert page.evaluate("window.__chimeraWSStats.cachedTiles") == before
            seq += 1
            wire.send(packet(seq, 7, base(expected)))
            wire.ack(seq)
            seq += 1
            page.wait_for_timeout(210)
        assert page.evaluate("window.__chimeraWSStats.errors") == 4
        assert sessions.empty() and not errors


@pytest.mark.parametrize("fallback", ["filter", "no_stream", "blob_only"])
def test_native_patch_fallback_uses_the_browser_png_decoder(engine, fallback):
    from chimera_tp.platform.remote_damage import _make_png

    with browser_viewer(init=INIT, mobile=True, size=(844, 390), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(b"\x56\x01\x01\0\0")
        original = scene()
        wire.send(packet(1, 7, base(original)))
        wire.ack(1)
        if fallback == "no_stream":
            page.evaluate("() => { window.DecompressionStream = undefined; }")
        if fallback == "blob_only":
            page.evaluate("""() => {
                const native = window.createImageBitmap.bind(window);
                window.createImageBitmap = input => {
                    if (input instanceof ImageData) throw TypeError('unsupported overload');
                    return native(input);
                };
            }""")
        expected = original.copy()
        expected.paste((87, 31, 246), (34, 88, 82, 106))
        part = crop(expected, 34, 88, 48, 18)
        if fallback == "filter":
            # Valid PNG Sub filter. Each scanline is constant after its first pixel.
            scan = bytearray((bytes([1, 87, 31, 246]) + bytes(47*3)) * 18)
            part = (*part[:4], _make_png(scan, 48, 18))
        wire.send(packet(2, 6, [part]))
        wire.ack(2)
        assert snapshot(page).tobytes() == expected.tobytes()
        stats = page.evaluate("window.__chimeraWSStats")
        assert not stats["errors"] and not stats["rgbPatches"]
        assert sessions.empty() and not errors


@pytest.mark.parametrize("inflater", [True, False])
def test_atlas_tile_surface_commits_all_regions_together_on_both_engines(engine, inflater):
    from chimera_tp.platform.remote_scroll import _repair_atlas

    init = INIT
    if not inflater:
        init += "\nObject.defineProperty(window, 'DecompressionStream', {value: undefined});"
    with browser_viewer(init=init, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        assert wire.query["atlas"] == wire.query["surface"] == wire.query["repeat"] == ["1"]
        wire.send(b"\x56\x01\x01\0\0")
        expected = scene()
        wire.send(packet(1, 0x07, base(expected)))
        wire.ack(1)
        for seq in range(2, 9):
            expected, moves = step(expected)
            rects = [p[:4] for p in moves[2:]] + [(96, 18, 257, 45), (56, 245, 125, 7)]
            expected.paste((seq*15, 60, 44), (96, 18, 353, 63))
            expected.paste((15, seq*12, 100), (56, 245, 181, 252))
            packed = _repair_atlas(expected.tobytes("raw", "BGRX"), WIDTH*4, rects)
            assert packed
            wire.send(packet(seq, 0x26, moves[:2] + [packed]))
            wire.ack(seq)
            assert snapshot(page).tobytes() == expected.tobytes()
        stats = page.evaluate("__chimeraWSStats")
        assert stats["repairAtlases"] == 7 and stats["copies"] == 14 and stats["atlasRects"] == 28
        assert stats["mode"] == "tile" and not stats["errors"] and not stats["cachedTiles"]
        assert sessions.empty() and not errors


# Probe the real mode switch and canvas using a controllable decoder. No
# callback after close may acknowledge a frame on a successor connection.
BUFFERED = r"""
window.decodeTrial = {closed:0, frames:0, drains:0, late:[], packets:0};
// The viewer first publishes its counters on a draw. Observe packet arrival
// separately so pause and timeout tests can synchronize before any draw.
window.WebSocket = class extends window.WebSocket {
  constructor(...args) {
    super(...args);
    this.addEventListener('message', e => {
      if (e.data instanceof ArrayBuffer && new Uint8Array(e.data)[0] === 0x48) decodeTrial.packets++;
    });
  }
};
class HoldingDecoder {
  constructor(init) {
    this.init = init;
    this.buffer = [];
    this.state = 'unconfigured';
    this.decodeQueueSize = 0;
  }
  configure() { this.state = 'configured'; }
  decode(chunk) {
    const sample = document.createElement('canvas');
    sample.width = sample.displayWidth = 456;
    sample.height = sample.displayHeight = 256;
    sample.timestamp = chunk.timestamp;
    sample.close = () => decodeTrial.frames++;
    const ctx = sample.getContext('2d');
    ctx.fillStyle = '#c64411';
    ctx.fillRect(0,0,456,256);
    if (window.trialMode === 'healthy') return this.init.output(sample);
    if (window.trialMode === 'error') {
      setTimeout(() => this.init.error(new Error('unavailable')), 20);
    }
    this.buffer.push(sample);
  }
  flush() {
    decodeTrial.drains++;
    const output = () => this.buffer.splice(0).forEach(f => this.init.output(f));
    if (window.trialMode === 'manual') {
      return new Promise(resolve => decodeTrial.late.push(() => { output(); resolve(); }));
    }
    if (window.trialMode === 'late') {
      decodeTrial.late.push(output);
      return new Promise(() => {});
    }
    if (window.trialMode === 'reject') return Promise.reject(new Error('rejected'));
    return new Promise(resolve => setTimeout(() => { output(); resolve(); }, 15));
  }
  close() { decodeTrial.closed++; this.state = 'closed'; }
}
Object.defineProperty(window, 'VideoDecoder', {value:HoldingDecoder, configurable:true});
Object.defineProperty(window, 'EncodedVideoChunk', {
  value:class { constructor(init) { Object.assign(this, init); } }, configurable:true
});
const context = HTMLCanvasElement.prototype.getContext;
HTMLCanvasElement.prototype.getContext = function(kind, ...args) {
  return kind.includes('webgl') ? null : context.call(this, kind, ...args);
};
"""


@pytest.mark.parametrize("mobile", [False, True])
def test_code_link_starts_with_exact_tiles_and_returns_to_adaptive_in_view_only(engine, mobile):
    init = BUFFERED + """
    const url = new URL(location.href);
    url.searchParams.set('video', 'code');
    url.searchParams.set('view', 'only');
    history.replaceState(null, '', url);
    window.trialMode = 'healthy';
    VideoDecoder.isConfigSupported = async () => ({supported: true});
    localStorage.setItem('ch_tv_clipsync', '1');
    window.unexpectedControls = [];
    const send = WebSocket.prototype.send;
    WebSocket.prototype.send = function(data) {
      const bytes = new Uint8Array(data);
      const tag = bytes[0];
      if ([1, 2, 3, 4, 5, 0x10].includes(tag) ||
          (tag === 0x17 && JSON.parse(new TextDecoder().decode(bytes.slice(1))).enabled !== false))
        unexpectedControls.push(tag);
      return send.call(this, data);
    };
    """
    size = (390, 844) if mobile else (1366, 768)
    with browser_viewer(init=init, mobile=mobile, size=size, engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        assert wire.query["codec"] == ["tile"]
        assert all(wire.query[key] == ["1"] for key in ("copyrect", "lossless", "surface"))
        assert {"chroma444", "switch", "adaptive", "axis", "avcinit"}.isdisjoint(wire.query)
        wire.send(b"\x56\x01\x01\0\0")
        original = scene()
        wire.send(packet(1, 0x07, base(original)))
        wire.ack(1)
        assert snapshot(page).tobytes() == original.tobytes()
        assert page.locator("#btnCodeLossless").evaluate("el => el.classList.contains('on')")
        assert page.locator("#btnLiveViewOnly").evaluate("el => el.classList.contains('on')")
        page.keyboard.press("a")
        page.evaluate("document.getElementById('btnCodeLossless').click()")
        video = sessions.get(timeout=4)
        assert video.query["codec"] == ["h264"]
        assert video.query["adaptive"] == video.query["switch"] == ["1"]
        assert video.query["tiles420" if mobile else "desktop"] == ["1"]
        assert "axis" not in video.query and wire.closed.wait(timeout=2)
        video.send(b"\x56\x01\0\0\0")
        video.send(held_packet(1))
        video.ack(1)
        assert snapshot(page).getpixel((80, 80)) == (198, 68, 17)
        assert not page.locator("#btnCodeLossless").evaluate("el => el.classList.contains('on')")
        assert page.locator("#btnLiveViewOnly").evaluate("el => el.classList.contains('on')")
        page.keyboard.press("a")
        assert page.evaluate("localStorage.getItem('ch_tv_clipsync')") == "1"
        assert page.evaluate("unexpectedControls") == []
        assert sessions.empty() and not errors


def held_packet(seq, key=True):
    from chimera_tp.platform.remote_video import encode_h264_packet

    raw = (b"\0\0\1\x67\x64\0\x2a\x82\0\0\1\x68\xaa\0\0\1\x65\x33"
           if key else b"\0\0\1\x41\x17")
    return encode_h264_packet(
        seq=seq, is_key=key, pts_ms=seq * 16, full_w=WIDTH, full_h=HEIGHT,
        mon_left=0, mon_top=0, mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0,
        mon_count=1, au_bytes=raw, adaptive_level=0,
    )


@pytest.mark.parametrize("mode", ["pair", "first", "late", "reject", "error", "healthy"])
def test_touch_video_buffering_switches_in_place_without_losing_input(engine, mode):
    init = BUFFERED + f"\nwindow.trialMode = '{mode}';"
    with browser_viewer(init=init, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        assert wire.query["codec"] == ["h264"] and wire.query["tiles420"] == ["1"]
        wire.send(b"\x56\x01\0\0\0")
        wire.send(b"\x57\x01\x01")
        first = mode in ("first", "error")
        if not first:
            wire.send(packet(1, 0xc7, base(scene())))
            wire.ack(1)
        seq = 1 if first else 2
        wire.send(held_packet(seq))
        if mode == "healthy":
            wire.ack(seq)
            page.wait_for_timeout(360)
            assert page.evaluate("__chimeraWSStats.codec") == "H.264"
            assert page.evaluate("decodeTrial.drains") == 0
            assert page.evaluate("__chimeraWSStats.decoderFallbacks") == 0
            assert sessions.empty() and not errors
            return
        if not first:
            wire.send(held_packet(seq + 1, key=False))
        # The mode request must precede credit release. A subsequent delta
        # cannot be submitted after flush() requires a keyframe.
        _, control = wire.inbox.get(timeout=2)
        assert control == b"\x18\x01"
        end = seq if first else seq + 1
        if mode in ("pair", "first"):
            wire.ack(seq)
            if not first:
                wire.ack(end)
            assert snapshot(page).getpixel((80, 80)) == (198, 68, 17)
        else:
            wire.ack(end)
        wire.send(struct.pack("!BBBH", 0x56, 1, 1, end))
        expected = scene()
        wire.send(packet(end + 1, 0x07, base(expected)))
        wire.ack(end + 1)
        if mode == "late":
            page.evaluate("decodeTrial.late.forEach(callback => callback())")
        expected, delta = step(expected)
        wire.send(packet(end + 2, 0x26, delta))
        wire.ack(end + 2)
        assert snapshot(page).tobytes() == expected.tobytes()
        stats = page.evaluate("__chimeraWSStats")
        assert stats["mode"] == "tile" and stats["modeChanges"] == 1
        assert stats["decoderFallbacks"] == 1 and stats["queue"] == 0
        assert stats["drawn"] + stats["dropped"] == stats["received"]
        assert stats["lastAck"] == end + 2 and not stats["switchPending"]
        assert page.evaluate("decodeTrial.closed") == 1
        assert page.evaluate("decodeTrial.drains") == int(mode != "error")
        assert page.evaluate("!document.getElementById('tvScrollUnits').disabled")
        assert sessions.empty() and not errors


def touch_observer():
    """Use the GNOME observer with an in-process loopback port and no OS input."""
    from benchmarks.display_clients import INIT as observe

    script = (observe.replace("'__CHANNEL_PORT__'", "location.port")
              .replace("__CHANNEL_NONCE__", "local-observer")
              .replace("__POLL_MS__", "4").replace("__AVC_ONLY__", "0")
              .replace("__WEB_INPUT__", "touch"))
    capture = """
    window.WebSocket = class extends window.WebSocket {
      constructor(...args) {
        super(...args);
        window.trialSend = bytes => {
          try { this.send(Uint8Array.from(bytes).buffer); return true; }
          catch (_) { return false; }
        };
      }
    };
    """
    return BUFFERED + script + capture


def test_touch_observer_allows_only_negotiated_video_recovery(engine):
    """The Android observer must not suppress the request that unblocks a held pair."""
    with browser_viewer(init=touch_observer(), mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        assert wire.query["switch"] == wire.query["tiles420"] == ["1"]
        assert not page.evaluate("trialSend([24,1])")
        wire.send(b"\x56\x01\0\0\0")
        wire.send(b"\x57\x01\x01")
        wire.send(packet(1, 0xc7, base(scene())))
        wire.ack(1)
        assert page.evaluate("[[24], [24,2], [24,1,0], [16,10], [49,0]].every(b => !trialSend(b))")
        wire.send(held_packet(2))
        wire.send(held_packet(3, key=False))
        assert wire.inbox.get(timeout=2)[1] == b"\x18\x01"
        wire.ack(2)
        wire.ack(3)
        wire.send(b"\x56\x01\x01\0\x03")
        expected = scene()
        wire.send(packet(4, 0x07, base(expected)))
        wire.ack(4)
        assert snapshot(page).tobytes() == expected.tobytes()
        stats = page.evaluate("pair.stats().viewer")
        assert stats["lastAck"] == stats["received"] == stats["drawn"] == 4
        assert stats["decoderFallbacks"] == stats["modeChanges"] == 1
        assert stats["queue"] == stats["errors"] == stats["dropped"] == 0
        assert not stats["switchPending"] and sessions.empty() and not errors


def test_touch_observer_rejects_a_capability_after_first_image(engine):
    with browser_viewer(init=touch_observer(), mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(b"\x56\x01\0\0\x01")
        wire.send(packet(1, 0xc7, base(scene())))
        wire.ack(1)
        wire.send(b"\x56\x01\0\0\0")
        wire.send(packet(2, 0xc7, base(scene())))
        wire.ack(2)
        assert not page.evaluate("trialSend([24,1])")
        assert wire.inbox.empty() and sessions.empty() and not errors


SOFTWARE_RETRY = r"""
Object.assign(decodeTrial, {configs: [], chunks: []});
class StalledHardwareDecoder extends HoldingDecoder {
  configure(config) {
    super.configure(config);
    this.software = config.hardwareAcceleration === 'prefer-software';
    decodeTrial.configs.push(this.software);
  }
  decode(chunk) {
    decodeTrial.chunks.push([this.software, chunk.type, chunk.timestamp]);
    super.decode(chunk);
    if (!this.software) return;
    const frame = this.buffer.shift();
    const ctx = frame.getContext('2d');
    ctx.fillStyle = chunk.type === 'key' ? '#c64411' : '#175ab3';
    ctx.fillRect(0, 0, frame.width, frame.height);
    queueMicrotask(() => this.init.output(frame));
  }
}
Object.defineProperty(window, 'VideoDecoder', {value: StalledHardwareDecoder, configurable: true});
"""


@pytest.mark.parametrize("startup", ["pair", "idle"])
def test_touch_video_stalled_decoder_replays_in_software_without_switch(engine, startup):
    # No 0x56. A static NVENC source can stop after its first IDR, while a
    # moving source may fill both credits before the hardware emits a frame.
    with browser_viewer(init=BUFFERED + SOFTWARE_RETRY, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        assert wire.query["codec"] == ["h264"] and wire.query["tiles420"] == ["1"]
        wire.send(held_packet(1))
        if startup == "idle":
            # The watchdog can release a discarded IDR and send a PLI.
            # Require a genuine presentation before the ACK and stay idle
            # past both recovery deadlines to expose a delayed reconnect.
            assert wire.inbox.get(timeout=4)[1] == b"\x14\0\x01"
            assert page.evaluate("labLog.map(([op, t, value]) => [op, value])") == [
                ["draw", "tvCanvas"], ["ack", 1],
            ]
            page.wait_for_timeout(3000)
            assert page.evaluate("decodeTrial.configs") == [False, True]
            assert page.evaluate("decodeTrial.chunks") == [
                [False, "key", 16000], [True, "key", 16000],
            ]
            assert snapshot(page).getpixel((80, 80)) == (198, 68, 17)
            stats = page.evaluate("__chimeraWSStats")
            assert stats["codec"] == "H.264" and stats["lastAck"] == 1
            assert stats["drawn"] == stats["received"] == 1
            assert stats["errors"] == stats["dropped"] == stats["queue"] == 0
            assert page.evaluate("decodeTrial.closed") == 1
            assert not wire.closed.is_set() and wire.inbox.empty() and sessions.empty() and not errors
            return
        wire.send(held_packet(2, key=False))
        # Read in order. Wire.ack would silently discard a PLI or 0x18.
        assert wire.inbox.get(timeout=4)[1] == b"\x14\0\x01"
        assert wire.inbox.get(timeout=4)[1] == b"\x14\0\x02"
        assert page.evaluate("decodeTrial.configs") == [False, True]
        assert page.evaluate("decodeTrial.chunks") == [
            [software, kind, timestamp]
            for software in (False, True)
            for kind, timestamp in (("key", 16000), ("delta", 32000))
        ]
        assert page.evaluate("labLog.map(([op, t, value]) => [op, value])") == [
            ["draw", "tvCanvas"], ["ack", 1], ["draw", "tvCanvas"], ["ack", 2],
        ]
        assert snapshot(page).getpixel((80, 80)) == (23, 90, 179)
        wire.send(held_packet(3, key=False))
        assert wire.inbox.get(timeout=2)[1] == b"\x14\0\x03"
        stats = page.evaluate("__chimeraWSStats")
        assert stats["codec"] == "H.264" and stats["lastAck"] == 3
        assert stats["drawn"] == stats["received"] == 3
        assert stats["errors"] == stats["dropped"] == stats["queue"] == 0
        assert page.evaluate("decodeTrial.closed") == 1
        assert not wire.closed.is_set() and wire.inbox.empty() and sessions.empty() and not errors


def test_buffered_decoder_needs_negotiation_even_if_capability_arrives_late(engine):
    with browser_viewer(init=BUFFERED, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(held_packet(1))
        # This would enable automatic Code fallback if sent BEFORE the keyframe.
        wire.send(b"\x56\x01\0\0\0")
        wire.send(held_packet(2, key=False))
        page.wait_for_function("decodeTrial.packets === 2")
        page.wait_for_timeout(390)
        assert page.evaluate("decodeTrial.drains") == 0
        assert wire.inbox.empty() and sessions.empty() and not errors


@pytest.mark.parametrize("restart", [False, True])
def test_buffered_tail_preserves_credit_order_or_retires_on_pause(engine, restart):
    init = BUFFERED + "\nwindow.trialMode = 'manual';"
    with browser_viewer(init=init, mobile=True, size=(390, 844), engine=engine) as ctx:
        page, wire, sessions, errors = ctx
        wire.send(b"\x56\x01\0\0\0")
        wire.send(held_packet(65535))
        assert wire.inbox.get(timeout=2)[1] == b"\x18\x01"
        page.wait_for_function("decodeTrial.late.length === 1")
        wire.send(held_packet(0, key=False))
        page.wait_for_function("decodeTrial.packets === 2")
        assert wire.inbox.empty()
        if restart:
            page.evaluate("document.getElementById('btnLiveToggle').click()")
            page.evaluate("document.getElementById('btnLiveToggle').click()")
            fresh = sessions.get(timeout=4)
            fresh.send(b"\x56\x01\0\0\0")
            expected = scene()
            fresh.send(packet(1, 0xc7, base(expected)))
            fresh.ack(1)
            page.evaluate("decodeTrial.late.shift()()")
            page.wait_for_timeout(460)
            assert fresh.inbox.empty() and wire.inbox.empty()
            assert snapshot(page).tobytes() == expected.tobytes()
            stats = page.evaluate("__chimeraWSStats")
            assert stats["lastAck"] == 1 and stats["received"] == stats["drawn"] == 1
            assert stats["errors"] == stats["dropped"] == stats["decoderFallbacks"] == 0
        else:
            page.evaluate("decodeTrial.late.shift()()")
            wire.ack(65535)
            wire.ack(0)
            wire.send(b"\x56\x01\x01\0\0")
            expected = scene()
            wire.send(packet(1, 7, base(expected)))
            wire.ack(1)
            assert snapshot(page).tobytes() == expected.tobytes()
            stats = page.evaluate("__chimeraWSStats")
            assert stats["decoderFallbacks"] == stats["dropped"] == 1
            assert stats["drawn"] == 2 and stats["lastAck"] == 1
            page.evaluate("window.trialMode = 'healthy'; document.getElementById('btnCodeLossless').click()")
            assert wire.inbox.get(timeout=2)[1] == b"\x18\0"
            wire.send(b"\x56\x01\0\0\1")
            wire.send(held_packet(2))
            wire.ack(2)
            page.wait_for_timeout(325)
            assert snapshot(page).getpixel((80, 80)) == (198, 68, 17)
            stats = page.evaluate("__chimeraWSStats")
            assert stats["mode"] == "h264" and stats["modeChanges"] == 2
            assert stats["lastAck"] == 2 and stats["drawn"] == 3
            assert stats["errors"] == stats["queue"] == 0
        assert sessions.empty() and not errors
