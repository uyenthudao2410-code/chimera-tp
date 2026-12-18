"""The native path must fail over without losing a frame or sequence number."""
from __future__ import annotations

import ctypes
from types import SimpleNamespace
import threading
from unittest.mock import Mock

import pytest

from chimera_tp.platform import linux_video_stream as stream
from chimera_tp.platform import linux_x264 as native
from chimera_tp.platform.remote_video import FrameWindow


@pytest.mark.parametrize("fields", [
    (1, 64, 1000, 30), (63, 64, 1000, 30), (64, 64, 24001, 60),
    (64, 64, 24000, 0), (1920, 1920, 10000, 30), (64, 64, 800, True),
])
def test_native_rejects_format_before_loading_a_codec(fields):
    with pytest.raises(ValueError):
        native.NativeEncoder(*fields)


def test_native_checks_abi_and_handles_disable_flag(monkeypatch):
    fake = Mock()
    fake.chimera_x264_abi.return_value = 1
    monkeypatch.delenv("CHIMERA_X264_NATIVE", raising=False)
    monkeypatch.setattr(native, "_sidecar", lambda _: fake)
    with pytest.raises(OSError, match="ABI mismatch"):
        native.NativeEncoder(64, 64, 8000, 30)
    monkeypatch.setenv("CHIMERA_X264_NATIVE", "0")
    with pytest.raises(OSError, match="disabled"):
        native.NativeEncoder(64, 64, 8000, 30)


def test_native_copies_borrowed_output_and_rejects_partial_units(monkeypatch):
    fake = Mock()
    unit = b"\0\0\0\x01\x67\xf4\x00\x28\xac\0\0\x01\x68\xee\0\0\x01\x65\xab"
    result = ctypes.create_string_buffer(unit)
    frame = bytes(64 * 64 * 4)

    def output(_handle, data, length, ptr, key):
        assert length == len(frame) and data == frame
        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(result)
        ctypes.cast(key, ctypes.POINTER(ctypes.c_int))[0] = 1
        return len(unit)

    fake.chimera_x264_encode.side_effect = output
    fake.chimera_x264_open.return_value = 174
    monkeypatch.setattr(native, "_library", lambda: fake)
    enc = native.NativeEncoder(64, 64, 8000, 30)
    with pytest.raises(ValueError):
        enc.encode(frame[:-1])
    first = enc.encode(frame)
    ctypes.memset(result, 255, len(unit))
    assert first == (unit, True)
    # A new keyframe may restart the encoder while keeping the socket open.
    # Reject a missing PPS even after a valid first picture.
    ctypes.memmove(result, unit.replace(b"\x68", b"\x06"), len(unit))
    with pytest.raises(OSError, match="incomplete native keyframe"):
        enc.encode(frame)
    ctypes.memset(result, 255, len(unit))
    with pytest.raises(OSError, match="Annex B"):
        enc.encode(frame)
    enc.close()
    enc.close()
    fake.chimera_x264_close.assert_called_once_with(174)
    with pytest.raises(OSError, match="closed"):
        enc.encode(frame)


@pytest.mark.parametrize("kinds,accepted", [
    ((7, 8, 5), True), ((9, 7, 8, 6, 5, 5), True),
    ((7, 8), False), ((7, 5), False), ((8, 5), False), ((5,), False),
    ((8, 7, 5), False), ((7, 8, 1, 5), False), ((7, 7, 8, 5), False),
    ((7, 8, 0x85), False), ((6,) * 8 + (7, 8, 5), False),
])
def test_native_keyframe_must_restart_decoder(kinds, accepted):
    unit = b"".join(b"\0\0\0\x01" + bytes([kind, 0xab]) for kind in kinds)
    assert native._independent_picture(unit) is accepted


@pytest.mark.parametrize("failure", ["unavailable", "delayed", "broken"])
@pytest.mark.parametrize("mobile", [False, True])
def test_native_failure_uses_full_ffmpeg_keyframe_in_place(monkeypatch, failure, mobile):
    frames = [(256, 256, bytes([n]) * 256 * 256 * 4) for n in (0, 1)]
    queued = iter(frames)
    stream_session = SimpleNamespace(
        cur_x=1, cur_y=1, mon_left=0, mon_top=0, mon_count=1,
        pull_frame=lambda timeout_ms: next(queued) if timeout_ms else None,
    )
    stop = threading.Event()
    window = FrameWindow(adaptive=True)
    window.STALL_SECONDS = .4
    events = []

    def send(packet):
        events.append(packet)
        if len(events) == 2:
            stop.set()
        return True

    factory = Mock()
    if failure == "unavailable":
        factory.side_effect = OSError("missing")
    else:
        factory.return_value.encode.side_effect = (
            [OSError("delayed")] if failure == "delayed" else [(b"native", True), OSError("broken")]
        )
    replacement = Mock()
    replacement.return_value.encode.side_effect = [(b"replaced", True), (b"second", False)]
    monkeypatch.setattr(native, "NativeEncoder", factory)
    monkeypatch.setattr(stream, "RawVideoEncoder", replacement)
    monkeypatch.setattr(stream, "desktop_png", lambda *args, **kwargs: None)
    config = dict(max_width=1920, fps=30, bitrate_kbps=8000, chroma444=not mobile,
                  desktop=not mobile, tiles420=mobile, adaptive=True, copyrect=True)
    seq = stream.stream_h264(
        stream_session, stop, window, config, threading.Event(), [None], send, "ffmpeg",
        lambda *args, **kwargs: ["software"],
    )
    assert seq == 2
    factory.assert_called_once()
    assert factory.call_args.kwargs.get("chroma444", True) is not mobile
    assert [int.from_bytes(p[2:4], "big") for p in events] == [1, 2]
    fallback_index = int(failure == "broken")
    assert events[fallback_index][25:] == b"replaced"
    assert replacement.return_value.encode.call_args_list[0].args[0] == frames[fallback_index][2]
    if failure != "unavailable":
        factory.return_value.close.assert_called_once()
    replacement.return_value.close.assert_called_once()


def test_optional_mobile_codec_keeps_rgb_abi_usable(monkeypatch):
    calls = Mock(return_value=42)
    missing = SimpleNamespace(chimera_x264_open=calls, chimera_x264_close=Mock())
    monkeypatch.setattr(native, "_library", lambda: missing)
    monkeypatch.delenv("CHIMERA_X264_MOBILE", raising=False)
    with pytest.raises(OSError, match="4:2:0"):
        native.NativeEncoder(64, 64, 8000, 30, chroma444=False)
    calls.assert_not_called()
    rgb = native.NativeEncoder(64, 64, 8000, 30)
    rgb.close()
    calls.assert_called_once_with(64, 64, 8000, 30, 1)
    missing.chimera_x264_open420 = Mock(return_value=27)
    monkeypatch.setenv("CHIMERA_X264_MOBILE", "0")
    with pytest.raises(OSError, match="disabled"):
        native.NativeEncoder(64, 64, 8000, 30, chroma444=False)
    missing.chimera_x264_open420.assert_not_called()
    monkeypatch.delenv("CHIMERA_X264_MOBILE")
    yuv = native.NativeEncoder(1366, 768, 8000, 60, threads=2, chroma444=False)
    missing.chimera_x264_open420.assert_called_once_with(1366, 768, 8000, 60, 2)
    yuv.close()
    missing.chimera_x264_close.assert_called_with(27)
    for invalid in (0, 1, None, "false"):
        with pytest.raises(ValueError):
            native.NativeEncoder(64, 64, 8000, 30, chroma444=invalid)


@pytest.mark.parametrize("step", ["recover", "band", "oversize", "severe", "resize", "disabled", "config", "pli"])
def test_mobile_congestion_keeps_only_an_exact_in_budget_surface(monkeypatch, step):
    from chimera_tp.platform.remote_damage import capture_band, FrameBand

    stop = threading.Event()
    pli = threading.Event()
    window = FrameWindow(adaptive=True)
    config = dict(max_width=1920, fps=60, bitrate_kbps=5500, chroma444=False,
                  tiles420=True, adaptive=True, copyrect=True, repeat_rows=True, atlas=True)
    width, height = 640, 360
    source = bytearray([12, 39, 21, 0]) * width * height
    events = []
    expected = []
    levels = [0, 1, 2, 1, 0] if step in ("recover", "band") else [0, 1]
    if step == "severe":
        levels[-1] = 3
    monkeypatch.setenv("CHIMERA_KEEP_PATCH_BASE", "0" if step == "disabled" else "1")
    if step == "oversize":
        levels[-1] = 2
        config["bitrate_kbps"] = 4000
        # The normal edit cap is 16 KiB. At 1.52 Mb/s and 24 fps this
        # profile must reject a patch that would use more than 9500 bytes.
        monkeypatch.setattr(stream, "sparse_tiles", lambda *args: [(0, 0, 80, 80, bytes(9500))])

    def pull(timeout_ms, previous=None):
        if not timeout_ms:
            return None
        idx = len(events)
        assert idx < len(levels)
        window.level = levels[idx]
        w = width
        if idx:
            if step == "resize":
                w //= 2
            elif step == "config":
                config.update(bitrate_kbps=2500, _video_epoch=1)
            elif step == "pli":
                pli.set()
            source[(width * 93 + 17) * 4] ^= 255
        raw = bytes(source[:4*w*height])
        expected.append(raw)
        if previous and step == "band":
            raw = capture_band(memoryview(raw), previous[2], w, height)
            assert isinstance(raw, FrameBand)
        return w, height, raw

    session = SimpleNamespace(cur_x=0, cur_y=0, mon_left=0, mon_top=0, mon_count=1,
                              pull_frame=pull, pull_update=pull)
    software, factory = Mock(), Mock()
    factory.return_value.encode.return_value = (b"native", True)
    software.return_value.encode.return_value = (b"reduced", True)
    monkeypatch.setattr(native, "NativeEncoder", factory)
    monkeypatch.setattr(stream, "RawVideoEncoder", software)
    command = Mock(return_value=["ffmpeg"])

    def send(packet):
        events.append(packet)
        seq = int.from_bytes(packet[2:4], "big")
        assert seq == len(events) and window.acknowledge(seq)
        if len(events) == len(levels):
            stop.set()
        return True

    latest = [None]
    assert stream.stream_h264(session, stop, window, config, pli, latest, send,
                              "ffmpeg", command) == len(levels)
    assert latest[0][2] == expected[-1]
    assert events[0][:2] == bytes([0x54, 0xc7])
    factory.assert_not_called()
    if step in ("recover", "band"):
        software.assert_not_called()
        assert all(p[:2] == bytes([0x54, 0xc6]) and len(p) < 512 for p in events[1:])
    else:
        software.return_value.encode.assert_called_once_with(expected[-1])
        assert events[-1][0] == 0x48 and events[-1][1] & 1
        assert events[-1][1] >> 5 == levels[-1]
        software.return_value.close.assert_called_once()


@pytest.mark.parametrize("limit,rate,negotiated,level", [
    (1920, 8000, True, 0), (1920, 4000, True, 0),
    (480, 8000, True, 0), (1920, 3999, True, 0),
    (1920, 8000, False, 0), (1920, 8000, True, 1),
])
def test_mobile_native_requires_unscaled_negotiated_surface(monkeypatch, limit, rate, negotiated, level):
    stop = threading.Event()
    window = FrameWindow(adaptive=True)
    monkeypatch.setattr(stream.os, "cpu_count", lambda: 4)
    window.level = level
    raw = bytes(640 * 360 * 4)
    sess = SimpleNamespace(
        cur_x=0, cur_y=0, mon_left=0, mon_top=0, mon_count=1,
        pull_frame=lambda timeout_ms: (640, 360, raw),
    )
    events = []

    def send(packet):
        events.append(packet)
        stop.set()
        return True

    software, factory = Mock(), Mock()
    factory.return_value.encode.return_value = (b"direct", True)
    software.return_value.encode.return_value = (b"fallback", True)
    resolve = Mock(return_value="ffmpeg")
    monkeypatch.setattr(native, "NativeEncoder", factory)
    monkeypatch.setattr(stream, "RawVideoEncoder", software)
    monkeypatch.setattr(stream, "desktop_png", lambda *args, **kwargs: None)
    config = dict(max_width=limit, fps=60, bitrate_kbps=rate, chroma444=False,
                  tiles420=negotiated, adaptive=True, copyrect=True)
    stream.stream_h264(
        sess, stop, window, config, threading.Event(), [None], send, resolve,
        lambda *args, **kwargs: ["ffmpeg"],
    )
    if limit >= 640 and rate >= 4000 and negotiated and not level:
        factory.assert_called_once_with(640, 360, rate, 60, threads=1, chroma444=False)
        factory.return_value.encode.assert_called_once_with(raw)
        factory.return_value.close.assert_called_once()
        resolve.assert_not_called()
        software.assert_not_called()
        assert events[0][25:] == b"direct"
    else:
        factory.assert_not_called()
        resolve.assert_called_once()
        software.return_value.encode.assert_called_once_with(raw)
        assert events[0][25:] == b"fallback"


@pytest.mark.parametrize("damage", ["missing", "ms", "duplicate", "count", "incomplete", "balance", "order", "key"])
def test_offline_comparison_rejects_incomplete_observations(damage):
    from benchmarks.bench_display_mobile_codec import analyze

    rows = [
        dict(arm=arm, round=1, sha256="hash", frames=3, first_ms=4,
             subsequent_ms=[2, 5], cpu_ms=8, bytes=1250, keyframes=[0])
        for arm in ("direct", "ffmpeg")
    ]
    q = {"hash": {"frames": 3, "unique_markers": 3, "mae": 1.2, "psnr_db": 45.0}}
    assert analyze(rows, q)["direct"]["subsequent_ms"]["median"] == 3.5
    if damage == "missing":
        rows.pop()
    elif damage == "ms":
        rows[1]["subsequent_ms"][-1] = float("nan")
    elif damage == "duplicate":
        q["hash"]["unique_markers"] = 2
    elif damage == "count":
        q["hash"]["frames"] = 2
    elif damage == "incomplete":
        rows[1]["subsequent_ms"].pop()
    elif damage == "balance":
        rows[0]["arm"] = "ffmpeg"
    elif damage == "order":
        rows[0]["round"] = 2
    elif damage == "key":
        rows[1]["keyframes"] = [1]
    with pytest.raises(ValueError):
        analyze(rows, q)


@pytest.mark.parametrize("value", [0xa401, 0xa809, 0xac33, 0xb01c])
def test_offline_quality_checks_both_rows_and_size(value):
    from benchmarks.bench_display_mobile_codec import marker, WIDTH, HEIGHT

    class Picture:
        size = WIDTH, HEIGHT
        corrupt = False

        def getpixel(self, xy):
            x, y = xy
            bit = value >> ((x - 40) // 16) & 1
            shift = int(y == 56 and not (self.corrupt and x == 40))
            return (255 if bit ^ shift else 0,) * 3

    picture = Picture()
    assert marker(picture) == value
    picture.corrupt = True
    with pytest.raises(ValueError, match="torn"):
        marker(picture)
    picture.size = HEIGHT, WIDTH
    with pytest.raises(ValueError, match="geometry"):
        marker(picture)


@pytest.mark.parametrize("fault", ["digest", "length", "prefix", "tail", "key", "missing", "bytes", "duplicates"])
def test_mobile_playback_rejects_mutated_access_units(tmp_path, fault):
    import hashlib
    import struct
    from benchmarks.check_remote_mobile_codec import access_units

    units = (b"\0\0\0\1\x65\x45", b"\0\0\1\x41\x43")
    content = b"".join(struct.pack("!BI", i == 0, len(au)) + au for i, au in enumerate(units))
    meta = {"frames": 2, "keyframes": [0], "bytes": sum(map(len, units)),
            "sha256": hashlib.sha256(b"".join(units)).hexdigest()}
    path = tmp_path / "video.bin"
    path.write_bytes(content)
    assert access_units(path, meta) == [(units[0], True), (units[1], False)]
    if fault == "digest":
        meta["sha256"] = "0" * 64
    elif fault == "length":
        content = content[:1] + struct.pack("!I", 9_000_000) + content[5:]
    elif fault == "prefix":
        content = content[:5] + b"x" + content[6:]
        meta["sha256"] = hashlib.sha256(b"x" + units[0][1:] + units[1]).hexdigest()
    elif fault == "tail":
        content += b"\0"
    elif fault == "key":
        content = b"\0" + content[1:]
    elif fault == "missing":
        content = content[:-1]
    elif fault == "bytes":
        meta["bytes"] += 1
    elif fault == "duplicates":
        meta["keyframes"] = [0, 0]
    path.write_bytes(content)
    with pytest.raises(ValueError):
        access_units(path, meta)


@pytest.mark.parametrize("fault", ["digest", "truncated", "duplicate", "magic", "size", "tail", "empty"])
def test_mobile_playback_rejects_mutated_png_stream(tmp_path, fault):
    import hashlib
    import struct
    from benchmarks.check_remote_mobile_codec import WIDTH, HEIGHT, exact_packets
    from chimera_tp.platform.remote_tiles import encode_tile_packet
    from benchmarks.remote_touch_lab import still

    pytest.importorskip("PIL.Image")
    first = still()
    second = first[:2] + b"\0\2" + first[4:]

    def pack(*packets):
        return b"".join(struct.pack("!I", len(p)) + p for p in packets)

    data = pack(first, second)
    path = tmp_path / "screen.bin"
    path.write_bytes(data)
    assert exact_packets(path, 2, hashlib.sha256(data).hexdigest()) == [first, second]
    if fault == "truncated":
        data = data[:-1]
    elif fault == "duplicate":
        data = pack(first, first)
    elif fault == "magic":
        data = pack(first, b"\x48" + second[1:])
    elif fault == "size":
        data = pack(first, second[:4] + b"\0\1" + second[6:])
    elif fault == "tail":
        data += b"\0"
    elif fault == "empty":
        missing = encode_tile_packet(
            seq=2, flags=7, full_w=WIDTH, full_h=HEIGHT, mon_left=0, mon_top=0,
            mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0, mon_count=1, tiles=[],
        )
        data = pack(first, missing)
    path.write_bytes(data)
    digest = "1" * 64 if fault == "digest" else hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError):
        exact_packets(path, 2, digest)


@pytest.mark.parametrize("fault", [
    "torn", "stale", "repeat", "layer", "shape", "pending", "dropped", "nan", "counter",
    "claimed", "missing", "count", "tile_on_gl", "extra_switch",
])
def test_mobile_receipt_requires_actual_marker_for_each_ack(fault):
    from benchmarks.check_remote_mobile_codec import WIDTH, HEIGHT, SCENES, verify

    scene = "rotate"
    code = 0xa000 | (SCENES[scene] << 10)
    rows = [[1, code, WIDTH, HEIGHT, 13., "tvGlCanvas"], [2, code + 2, WIDTH, HEIGHT, 7., "tvCanvas"]]
    report = dict(markers=rows, agent="synthetic", codec="PNG 1:1", received=2, drawn=2,
                  lastAck=2, decoderFallbacks=1, modeChanges=1, dropped=0, errors=0, queue=0, pending=0)
    assert verify(report, scene, 2, 1)["matching_markers"] == 2
    if fault == "torn":
        rows[0][1] = -1
    elif fault == "stale":
        rows[1][1] = code
    elif fault == "repeat":
        rows[1][0] = 1
    elif fault == "layer":
        rows[1][-1] = "tvVideo"
    elif fault == "shape":
        rows[0][2] -= 1
    elif fault in ("pending", "dropped"):
        report[fault] = 1
    elif fault == "nan":
        rows[1][4] = float("nan")
    elif fault == "counter":
        report["errors"] = False
    elif fault == "claimed":
        report["drawn"] += 1
    elif fault == "missing":
        rows.pop()
    elif fault == "count":
        report.update(decoderFallbacks=0, modeChanges=0)
    elif fault == "tile_on_gl":
        rows[1][-1] = "tvGlCanvas"
    elif fault == "extra_switch":
        report["modeChanges"] += 1
    with pytest.raises(ValueError):
        verify(report, scene, 2, -1 if fault == "count" else 1)


@pytest.fixture(scope="module")
def dense_desktop():
    import os
    import random
    import shutil

    try:
        native._library()
    except OSError as exc:
        pytest.skip(f"native Linux x264 sidecar unavailable: {exc}")
    ffmpeg = os.environ.get("CHIMERA_TEST_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("set CHIMERA_TEST_FFMPEG to a decoder with H.264 support")
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype("DejaVuSansMono.ttf", 14)
    except OSError:
        pytest.skip("install DejaVu Sans Mono for the dense desktop fixture")

    width, height = 1366, 768
    background = (14, 14, 17)
    source = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(source)
    rng = random.Random(2418)
    palette = ((208, 212, 218), (114, 158, 221), (196, 150, 225), (214, 189, 133))
    alphabet = "abcdefghijklmnoPQRSTUVWXYZ 0123456789:/_ -"
    for row in range(41):
        for left, count in ((54, 40), (428, 103)):
            line = "".join(rng.choices(alphabet, k=rng.randint(count // 2, count)))
            draw.text((left, 8 + row * 18), line, font=font, fill=rng.choice(palette))

    # Measure away from text edges. A vertical streak persists through
    # multiple samples in the same column, unlike local ringing near a glyph.
    bands = (94, 238, 382, 526, 670)
    for top in bands:
        draw.rectangle((0, top, width - 1, top + 30), fill=background)
    return source, bands, ffmpeg


def _encode_frames(frames, bitrate, fps, *, threads=1, chroma444=True):
    encoder = native.NativeEncoder(*frames[0].size, bitrate, fps, threads=threads, chroma444=chroma444)
    try:
        return [encoder.encode(frame.tobytes("raw", "BGRX")) for frame in frames]
    finally:
        encoder.close()


def _decode_units(ffmpeg, units, size, *, formats=None):
    import re
    import subprocess

    from PIL import Image

    # Inspect the decoder's input to the conversion filter, before RGB24
    # output would hide a stale color matrix, range or subsampling mode.
    filters = ["-vf", "showinfo"] if formats else []
    result = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "info" if formats else "error", "-xerror", "-threads", "1",
         "-f", "h264", "-i", "pipe:0", *filters, "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
        input=b"".join(units), capture_output=True, timeout=25, check=True,
    )
    if formats:
        log = result.stderr.decode("utf-8", errors="replace")
        assert re.findall(r"\bfmt:(\w+)", log) == formats
        colors = re.findall(r"\bcolor_range:(\w+)\s+color_space:(\w+)", log)
        assert colors == [("pc", "gbr") if fmt == "gbrp" else ("tv", "bt709") for fmt in formats]
    step = size[0] * size[1] * 3
    assert len(result.stdout) == len(units) * step
    for start in range(0, len(result.stdout), step):
        yield Image.frombytes("RGB", size, result.stdout[start:start + step])


def _decode_desktop(ffmpeg, frames, bitrate, fps):
    encoded = _encode_frames(frames, bitrate, fps)
    assert [key for _, key in encoded] == [True] + [False] * (len(frames) - 1)
    return _decode_units(ffmpeg, [unit for unit, _ in encoded], frames[0].size)


@pytest.mark.parametrize("threads,flat_green", [(1, False), (2, True)])
def test_native_gbr_second_frame_restarts_in_444(dense_desktop, threads, flat_green):
    """A rejected GBR picture must be replaced in place with a standalone YUV IDR."""
    import re

    from PIL import Image, ImageChops, ImageStat

    source, _, ffmpeg = dense_desktop
    width, height = source.size
    if flat_green:
        # Hide the glyphs from the fast green-edge sampler. Reconstruction
        # error in the other two channels must still force a restart.
        red, _, blue = source.split()
        source = Image.merge("RGB", (red, Image.new("L", source.size, 14), blue))
    frames = [Image.new("RGB", source.size), source.copy(), Image.new("RGB", source.size)]
    colors = ((220, 32, 36), (28, 222, 41), (25, 53, 204), (155, 155, 155))
    for index, frame in enumerate(frames):
        # Rotate the markers every frame to expose replay or channel swaps.
        top, bottom = (672, 704) if index == 1 else (0, height)
        for n in range(4):
            right = (n + 1) * 320 if n < 3 else width
            frame.paste(colors[(n + index) % 4], (n * 320, top, right, bottom))

    encoded = _encode_frames(frames, 8000, 30, threads=threads)
    assert [key for _, key in encoded] == [True, True, False]
    units = [unit for unit, _ in encoded]
    for index, unit in enumerate(units):
        nals = [part[0] & 31 for part in re.split(rb"\x00\x00\x00?\x01", unit) if part]
        pictures = [kind for kind in nals if kind in (1, 5, 7, 8)]
        assert pictures == ([7, 8] + [5] * threads if index < 2 else [1] * threads)

    formats = ["gbrp", "yuv444p", "yuv444p"]
    decoded = list(_decode_units(ffmpeg, units, source.size, formats=formats))
    # A late joiner must be able to decode the second picture without the
    # previous SPS, PPS or reference frame, down to the very same pixels.
    restart, = _decode_units(ffmpeg, units[1:2], source.size)
    assert ImageChops.difference(restart, decoded[1]).getbbox() is None
    for index, actual in enumerate(decoded):
        error = ImageChops.difference(frames[index], actual)
        if index == 0:
            assert max(peak for _, peak in error.getextrema()) <= 12
        assert max(ImageStat.Stat(error).mean) < 12, index
        for n in range(4):
            assert max(error.getpixel((n * 320 + 160, 688))) <= 8, (index, n)


@pytest.mark.parametrize("bitrate,fps,desktop,expected", [
    (7999, 30, True, "yuv444p"),
    (8000, 60, True, "yuv444p"),
    (24000, 55, True, "yuv444p"),  # Effective VBV ceiling is 12000 kb/s.
    (8000, 30, False, "yuv420p"),
])
def test_native_gbr_respects_rate_and_mobile_limits(dense_desktop, bitrate, fps, desktop, expected):
    from PIL import Image

    source, _, ffmpeg = dense_desktop
    frame = Image.new("RGB", source.size, (208, 48, 25))
    (unit, key), = _encode_frames([frame], bitrate, fps, chroma444=desktop)
    assert key
    decoded, = _decode_units(ffmpeg, [unit], source.size, formats=[expected])
    assert decoded.size == source.size


def test_native_rgb_first_idr_preserves_dark_editor_gutters(dense_desktop):
    """A decoded IDR can be structurally valid even when its lower rows are streaked."""
    from PIL import ImageChops, ImageStat

    source, bands, ffmpeg = dense_desktop
    width, _ = source.size
    decoded, = _decode_desktop(ffmpeg, [source], 8000, 30)
    error = ImageChops.difference(source, decoded)
    channel_mae = ImageStat.Stat(error).mean
    pixels = error.load()
    streaks = [
        sum(all(max(pixels[x, top + dy]) > 20 for dy in (6, 12, 18, 24))
            for x in range(53, width - 53))
        for top in bands
    ]
    # Require less than 1% streaked columns per band, even if a full-frame
    # average would hide the affected region. Each channel is on a 0..255 scale.
    assert max(streaks) <= 12 and max(channel_mae) < 8, (streaks, channel_mae)


@pytest.mark.parametrize("bitrate,fps", [(8000, 30), (4200, 24), (1600, 24)])
def test_native_444_scrolling_text_has_no_magenta_trails(dense_desktop, bitrate, fps):
    """Drain the VBV across successive P pictures, including a low-bandwidth link."""
    from PIL import ImageChops, ImageStat

    source, _, ffmpeg = dense_desktop
    width, height = source.size
    frames = []
    for index in range(12):
        frame = source.copy()
        for left, right, speed in ((0, 415, 13), (415, width, 37)):
            column = source.crop((left, 0, right, height))
            frame.paste(ImageChops.offset(column, 0, -index * speed), (left, 0))
        frames.append(frame)

    for index, actual in enumerate(_decode_desktop(ffmpeg, frames, bitrate, fps)):
        r, g, b = actual.split()
        magenta = ImageChops.subtract(ImageChops.darker(r, b), g)
        dark = g.point(lambda x: 255 if x < 56 else 0)
        count = sum(ImageChops.darker(magenta, dark).histogram()[18:])
        # No more than 0.5% of any frame, even when the mean looks acceptable.
        assert count < width * height * 0.005, (index, count)
        if bitrate == 8000:
            error = ImageChops.difference(frames[index], actual)
            mae = ImageStat.Stat(error).mean
            assert max(mae) < 11, (index, mae)
