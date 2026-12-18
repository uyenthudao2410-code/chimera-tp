"""Exercise native capture boundaries without requiring a desktop or libpipewire."""
from __future__ import annotations

import ctypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chimera_tp.platform import linux_pipewire as pw
from chimera_tp.platform import linux_remote_worker as worker


def frame(data, w=2, h=2, stride=8):
    storage = ctypes.create_string_buffer(data)
    return storage, pw._Frame(ctypes.addressof(storage), w, h, stride, len(data))


@pytest.mark.parametrize("padding", [0, 1, 4, 128])
def test_copy_only_uses_visible_bytes_while_locked(padding):
    pixels = bytes(range(32))
    backing, desc = frame((b"?" * padding).join(pixels[a:a + 8] for a in range(0, 32, 8)),
                          w=2, h=4, stride=8 + padding)
    result = pw._copy(desc)
    ctypes.memset(ctypes.addressof(backing), 0xff, desc.size)
    assert result == (2, 4, pixels)


@pytest.mark.parametrize("shape", [
    (0, 2, 8), (2, 0, 8), (1, 2, 4), (3, 2, 8), (2, 3, 8), (2, 2, 9),
    (8193, 2, 32772), (8192, 4321, 32768), (2, 2, 65537),
])
def test_bad_buffer_is_rejected_before_pointer_access(shape):
    storage, desc = frame(bytes(16), *shape)
    assert storage
    with pytest.raises(OSError):
        pw._copy(desc)
    with pytest.raises(OSError):
        pw._copy(pw._Frame(None, 2, 2, 8, 16))


@pytest.mark.parametrize("node", [-1, 0, True, "32", 0xffffffff, 2**50])
def test_node_requires_unsigned_integer_from_mutter(node):
    with pytest.raises(ValueError):
        pw.PipeWireCapture(node)


def test_pull_releases_on_invalid_frame_and_shutdown_is_idempotent(monkeypatch):
    lib = Mock()
    lib.chimera_pw_open.return_value = 87
    monkeypatch.setattr(pw, "_library", lambda: lib)
    stream = pw.PipeWireCapture(44)
    lib.chimera_pw_acquire.return_value = 0
    assert stream.pull(-1) is None
    assert lib.chimera_pw_acquire.call_args.args[-1] == 0
    lib.chimera_pw_acquire.return_value = -32
    with pytest.raises(OSError, match="disconnected"):
        stream.pull(60000)
    assert lib.chimera_pw_acquire.call_args.args[-1] == 5000
    lib.chimera_pw_release.assert_not_called()
    lib.chimera_pw_acquire.return_value = 1
    with pytest.raises(OSError, match="invalid"):
        stream.pull(20)
    lib.chimera_pw_release.assert_called_once_with(87)
    stream.close()
    stream.close()
    lib.chimera_pw_close.assert_called_once_with(87)
    with pytest.raises(OSError, match="closed"):
        stream.pull(5)


def test_capture_load_rejects_wrong_version_and_disabled_library(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(pw, "_sidecar", pw._sidecar.__wrapped__)
    fake = Mock()
    fake.chimera_pw_abi.return_value = 1
    monkeypatch.setattr(pw, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(Path, "is_file", lambda _: True)
    monkeypatch.setattr(Path, "is_symlink", lambda _: False)
    monkeypatch.setattr(pw.ctypes, "CDLL", lambda _: fake)
    monkeypatch.delenv("CHIMERA_PIPEWIRE_NATIVE", raising=False)
    with pytest.raises(OSError, match="ABI mismatch"):
        pw._library()
    monkeypatch.setenv("CHIMERA_PIPEWIRE_NATIVE", "0")
    with pytest.raises(OSError, match="unavailable"):
        pw._library()


def test_worker_keeps_native_on_quiet_desktop_after_first_image():
    session = object.__new__(worker._MutterSession)
    session._native_deadline = 0.1
    session._native = Mock()
    first = (2, 2, bytes(16))
    session._native.pull.side_effect = [first, None]
    session._open_gstreamer = Mock()
    assert session.pull_frame() == first
    assert session.pull_frame() is None
    assert session._native_deadline == 0.0
    session._open_gstreamer.assert_not_called()


@pytest.mark.parametrize("failure", ["deadline", "disconnect"])
def test_worker_falls_back_once_on_timeout_or_disconnect(failure):
    session = object.__new__(worker._MutterSession)
    session._native_deadline = 0.01 if failure == "deadline" else 0.0
    session._native = native = Mock()
    native.pull.side_effect = [None if failure == "deadline" else OSError("disconnected")]
    session._open_gstreamer = Mock()
    session.sink = Mock()
    session.sink.emit.return_value = None
    session._Gst = SimpleNamespace(MSECOND=1_000_000)
    assert session.pull_frame() is None
    assert session.pull_frame() is None
    assert session._native is None
    native.close.assert_called_once()
    session._open_gstreamer.assert_called_once()


def _gst_pull(storage, meta, *, video=True):
    session = object.__new__(worker._MutterSession)
    session._Gst = SimpleNamespace(MSECOND=1_000_000, MapFlags=SimpleNamespace(READ=1))
    session._GstVideo = SimpleNamespace(
        buffer_get_video_meta=lambda buf: meta, VideoFormat=SimpleNamespace(BGRX=7)
    ) if video else None
    session.mon_w, session.mon_h = 600, 400
    session.sink = Mock()
    sample = session.sink.emit.return_value
    caps = sample.get_caps.return_value.get_structure.return_value
    caps.get_int.side_effect = lambda key: (True, {"width": 2, "height": 3}[key])
    buf = sample.get_buffer.return_value
    info = SimpleNamespace(data=memoryview(storage))
    buf.map.return_value = (True, info)
    buf.unmap.side_effect = lambda _: info.data.release()
    result = session.pull_frame()
    if buf.map.called:
        buf.unmap.assert_called_once_with(info)
    storage[:] = b"!" * len(storage)
    assert (session.mon_w, session.mon_h) == ((2, 3) if result else (600, 400))
    return result


def _gst_meta(offset, stride):
    return SimpleNamespace(width=2, height=3, format=7, n_planes=1, offset=[offset], stride=[stride])


@pytest.mark.parametrize("offset, stride, size", [
    (0, 8, 24), (0, 12, 36), (4, 12, 39), (4, 12, 36), (5, 8, 30), (28, -12, 36), (16, -8, 24),
])
def test_gstreamer_bgrx_respects_video_meta_and_owns_rows_after_unmap(offset, stride, size):
    pixels = bytes(range(24))
    storage = bytearray(b"?" * size)
    for y in range(3):
        start = offset + y * stride
        storage[start:start + 8] = pixels[y * 8:y * 8 + 8]
    assert _gst_pull(storage, _gst_meta(offset, stride)) == (2, 3, pixels)


@pytest.mark.parametrize("offset, stride", [(-1, 8), (17, 8), (0, 0), (0, 7), (15, -8), (0, 17)])
def test_gstreamer_rejects_overlapping_or_out_of_bounds_rows(offset, stride):
    assert _gst_pull(bytearray(39), _gst_meta(offset, stride)) is None


@pytest.mark.parametrize("field", ["width", "height", "format", "n_planes"])
def test_gstreamer_rejects_layout_inconsistent_with_bgrx_caps(field):
    meta = _gst_meta(0, 8)
    setattr(meta, field, 9)
    assert _gst_pull(bytearray(24), meta) is None


@pytest.mark.parametrize("video", [False, True])
def test_gstreamer_without_video_meta_accepts_only_packed_bgrx(video):
    assert _gst_pull(bytearray(range(24)), None, video=video) == (2, 3, bytes(range(24)))
    for size in (23, 25, 36):
        assert _gst_pull(bytearray(size), None, video=video) is None


def test_rgb_crop_and_guards_do_not_depend_on_native_library(monkeypatch):
    call = Mock(return_value=0)
    monkeypatch.setattr(pw, "_packer", lambda: call)
    monkeypatch.delenv("CHIMERA_PNG_NATIVE", raising=False)
    monkeypatch.delenv("CHIMERA_PIPEWIRE_NATIVE", raising=False)
    raw = b"\x01\x02\x03\xa4" * 12
    dst = bytearray(20)
    valid = (1, 1, 3, 2)
    assert pw.pack_rgb(raw, 16, valid, dst, predict=True)
    assert call.call_args.args[-5:] == (1, 1, 3, 2, 0xffffffff)
    for bad in ((-1, 1, 3, 2), (1, -1, 3, 2), (0, 0, 0, 0), (2, 1, 3, 2),
                (1, 2, 3, 2), (0, 0, 2**32 + 3, 2), (1, True, 3, 2)):
        assert not pw.pack_rgb(raw, 16, bad, dst)
    assert not pw.pack_rgb(raw[:-1], 16, valid, dst)
    assert not pw.pack_rgb(raw, 16, valid, dst[:-1])
    assert not pw.pack_rgb(raw, 16, valid, bytes(dst))
    assert not pw.pack_rgb(bytearray(raw), 16, valid, dst)
    for switch in ("CHIMERA_PIPEWIRE_NATIVE", "CHIMERA_PNG_NATIVE"):
        monkeypatch.setenv(switch, "0")
        assert not pw.pack_rgb(raw, 16, valid, dst)
        monkeypatch.delenv(switch)
    call.assert_called_once()
    call.return_value = -22
    assert not pw.pack_rgb(raw, 16, valid, dst)
    monkeypatch.setattr(pw, "_packer", lambda: None)
    assert not pw.pack_rgb(raw, 16, valid, dst)


def test_jpeg_preview_rejects_bad_geometry_lengths_and_failed_encoders(monkeypatch):
    for switch in ("CHIMERA_PIPEWIRE_NATIVE", "CHIMERA_JPEG_NATIVE"):
        monkeypatch.delenv(switch, raising=False)
    pw._preview_encoder.cache_clear()
    monkeypatch.setattr(pw, "_library", lambda: SimpleNamespace())
    assert pw._preview_encoder() is None
    pw._preview_encoder.cache_clear()
    raw = bytes((12, 48, 200, 173)) * 128
    call = Mock(return_value=-1)
    monkeypatch.setattr(pw, "_preview_encoder", lambda: call)
    for data, w, h, q in (
        (raw[:-1], 16, 8, 86), (bytearray(raw), 16, 8, 86), (raw, 0, 8, 86),
        (raw, 16 + 2**32, 8, 86), (raw, 16, True, 86), (raw, 16, 8, 95),
        (raw, 16, 8, 34), (raw, 16, 8, False), (bytes(1400001 * 4), 1400001, 1, 86),
        (bytes(3840 * 480 * 4), 3840, 480, 86),
    ):
        assert pw.jpeg_preview(data, w, h, q) is None
    for switch in ("CHIMERA_PIPEWIRE_NATIVE", "CHIMERA_JPEG_NATIVE"):
        monkeypatch.setenv(switch, "0")
        assert pw.jpeg_preview(raw, 16, 8, 86) is None
        monkeypatch.delenv(switch)
    call.assert_not_called()
    for size in (-1, 0, 4, 100, 2**31):
        call.return_value = size
        assert pw.jpeg_preview(raw, 16, 8, 86) is None
    call.side_effect = OSError("codec unavailable")
    assert pw.jpeg_preview(raw, 16, 8, 86) is None


def test_native_jpeg_matches_pillow_and_survives_small_destination(monkeypatch):
    import io
    import random

    image = pytest.importorskip("PIL.Image")
    jpeg = pytest.importorskip("PIL.JpegImagePlugin")
    for switch in ("CHIMERA_PIPEWIRE_NATIVE", "CHIMERA_JPEG_NATIVE"):
        monkeypatch.delenv(switch, raising=False)
    native = pw._preview_encoder()
    if native is None or pw.jpeg_preview(bytes(32), 4, 2, 86) is None:
        pytest.skip("optional libjpeg-turbo BGRX preview unavailable")

    rng = random.Random(2186)
    for w, h, quality in ((1, 1, 35), (17, 9, 94), (241, 107, 86), (1366, 19, 86), (8192, 2, 73)):
        raw = rng.randbytes(4 * w * h)
        out = ctypes.create_string_buffer(258)
        for length, width, capacity in ((len(raw) - 1, w, 256), (len(raw), 0xffffffff, 256),
                                        (len(raw), w, 0), (len(raw), w, 256)):
            ctypes.memset(out, 0x6c, 258)
            assert native(raw, length, width, h, quality, ctypes.byref(out, 1), capacity) < 0
            assert out.raw[0] == out.raw[-1] == 0x6c
        # After an out-of-space error there must be no retained compressor.
        preview = pw.jpeg_preview(raw, w, h, quality)
        source = image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
        expected = io.BytesIO()
        source.save(expected, format="JPEG", quality=quality, subsampling=0)
        with image.open(io.BytesIO(preview)) as actual, image.open(expected) as original:
            assert actual.size == (w, h) and jpeg.get_sampling(actual) == 0
            assert actual.quantization == original.quantization
            assert actual.tobytes() == original.tobytes()
        changed = bytearray(raw)
        changed[3::4] = rng.randbytes(w * h)
        assert pw.jpeg_preview(bytes(changed), w, h, quality) == preview


def test_native_rgb_converter_matches_all_visible_pixels(monkeypatch):
    """Run on a wheel or workspace with the optional capture sidecar."""
    import random

    monkeypatch.delenv("CHIMERA_PIPEWIRE_NATIVE", raising=False)
    monkeypatch.delenv("CHIMERA_PNG_NATIVE", raising=False)
    pack = pw._packer()
    if pack is None:
        pytest.skip("native PipeWire RGB converter not installed")
    rng = random.Random(81239)
    for w in (*range(1, 34), 241, 1365, 1366, 1920):
        pitch = (w + 3) * 4 + w % 7
        h = 9
        rect = 3, 2, w, h
        raw = rng.randbytes(pitch * (h + 2))
        before = raw[:]
        scan = bytearray(h * (w * 3 + 1))
        assert pw.pack_rgb(raw, pitch, rect, scan)
        for row in range(h):
            start = (row + 2) * pitch + 12
            visible = raw[start:start + w * 4]
            expected = b"\x00" + b"".join(visible[i:i + 3][::-1] for i in range(0, len(visible), 4))
            offset = row * (w * 3 + 1)
            assert scan[offset:offset + len(expected)] == expected
        assert raw == before
        # Invoke the C boundary directly, including a one-byte-short buffer.
        n = len(scan)
        buf = ctypes.create_string_buffer(n + 2)
        for m, size, x, mode in ((len(raw) - 1, n, 3, 0), (len(raw), n - 1, 3, 0),
                                 (len(raw), n, 0xffffffff, 2), (len(raw), n, 3, 7)):
            assert pack(raw, m, ctypes.byref(buf, 1), size, pitch, x, 2, w, h, mode) < 0
            assert buf.raw == bytes(n + 2)
        ctypes.memset(buf, 0x73, n + 2)
        assert pack(raw, len(raw), ctypes.byref(buf, 1), n, pitch, *rect, 2) == 0
        assert buf.raw[0] == buf.raw[-1] == 0x73
        for row in range(h):
            width = 3 * w + 1
            pos = width * row
            encoded = buf.raw[1 + pos:1 + pos + width]
            assert encoded[0] == (2 if row else 0)
            for i in range(pos + 1, pos + width):
                prior = scan[i - width] if row else 0
                assert (encoded[i - pos] + prior) & 255 == scan[i]
    # Only the X channel differs between rows. It has no effect on the
    # chosen predictor or bytes committed to the PNG.
    w, h = 320, 320
    vertical = b"".join(bytes((x % 256, 18, 211, y % 256)) for y in range(h) for x in range(w))
    scan = bytearray((3 * w + 1) * h)
    assert pw.pack_rgb(vertical, w * 4, (0, 0, w, h), scan, predict=True)
    assert scan[0] == 0 and scan[1:4] == bytes((211, 18, 0))
    assert scan[3 * w + 1:] == (b"\x02" + bytes(3 * w)) * (h - 1)


@pytest.mark.parametrize("archive_suffix", [".zip", ".whl"])
def test_packaged_capture_uses_its_own_loader_and_private_scratch(tmp_path, monkeypatch, archive_suffix):
    import zipfile
    import zipimport
    from pathlib import Path

    bundle = tmp_path / ("fixture" + archive_suffix)
    folder = "chimera_tp/platform"
    binary = "_chimera_pipewire.so"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr(folder + "/" + binary, b"library-fixture")
    loader = zipimport.zipimporter(str(bundle))
    source = bundle / folder / "linux_pipewire.py"
    monkeypatch.setattr(pw, "__file__", str(source))
    monkeypatch.setattr(pw, "__spec__", SimpleNamespace(loader=loader))
    monkeypatch.setattr(pw, "sys", SimpleNamespace(platform="linux"))
    seen = []

    def inspect_library(path):
        item = Path(path)
        seen.append(item)
        assert item.read_bytes() == b"library-fixture"
        if pw.os.name != "nt":
            assert item.parent.stat().st_mode & 0o077 == 0
        return "loaded"

    monkeypatch.setattr(pw.ctypes, "CDLL", inspect_library)
    read = pw._sidecar.__wrapped__
    assert read(binary) == "loaded"
    assert len(seen) == 1 and not seen[0].exists()
    with pytest.raises(OSError):
        read("../" + binary)
    with pytest.raises(OSError):
        read("_chimera_x264.so")
    monkeypatch.setattr(pw, "__spec__", SimpleNamespace(loader=object()))
    with pytest.raises(OSError):
        read(binary)
    assert len(seen) == 1


def test_banded_capture_never_retains_a_borrowed_buffer_or_reuses_wrong_geometry(monkeypatch):
    from chimera_tp.platform.remote_damage import FrameBand

    width, height = 256, 300
    initial = bytes(width * height * 4)
    data = bytearray(initial)
    data[20 * width * 4 + 60] = 0xde
    backing, desc = frame(bytes(data), width, height, width * 4)
    lib = Mock()
    lib.chimera_pw_open.return_value = 1

    def acquire(handle, ptr, timeout):
        ctypes.memmove(ptr, ctypes.byref(desc), ctypes.sizeof(desc))
        return 1

    def release(handle):
        ctypes.memset(ctypes.addressof(backing), 0xff, desc.size)

    lib.chimera_pw_acquire.side_effect = acquire
    lib.chimera_pw_release.side_effect = release
    monkeypatch.setattr(pw, "_library", lambda: lib)
    stream = pw.PipeWireCapture(44)
    previous = width, height, initial
    try:
        got = stream.pull(0, previous=previous)
        assert isinstance(got[2], FrameBand)
        assert bytes(got[2]) == data and backing[0] == b"\xff"
        ctypes.memmove(desc.data, bytes(data), desc.size)
        assert stream.pull(0, previous=(height, width, initial))[2] == data
        ctypes.memmove(desc.data, bytes(data), desc.size)
        monkeypatch.setenv("CHIMERA_CAPTURE_BANDS", "0")
        assert stream.pull(0, previous=previous)[2] == data
        assert lib.chimera_pw_release.call_count == 3
    finally:
        stream.close()


def test_motion_falls_back_for_missing_helpers_or_disabled_capture(monkeypatch):
    monkeypatch.setattr(pw, "_motion_tools", lambda: None)
    assert pw.row_shift(b"test", b"test", 1, 4, 0, 4, 1, 1) is None
    assert pw.changed_spans(b"test", b"test", 4, 0, 0, 1, 1) is None
    monkeypatch.setattr(pw, "_motion_tools", lambda: pytest.fail("native call not expected"))
    assert pw.changed_spans(b"a", b"b", 16, -1, 0, 1, 1) is None
    assert pw.changed_spans(b"a", b"b", 12, 0, 2**32, 1, 3) is None
    assert pw.row_shift(b"a", b"b", 2**33, 4, 0, 1, 1, 1) is None
    for flag in ("CHIMERA_PIPEWIRE_NATIVE", "CHIMERA_MOTION_NATIVE"):
        monkeypatch.setenv(flag, "0")
        assert pw.changed_spans(b"test", b"test", 4, 0, 0, 1, 1) is None
        assert pw.row_shift(b"test", b"test", 1, 4, 0, 4, 1, 1) is None
        monkeypatch.delenv(flag)


def test_native_row_indices_are_hints_and_all_changed_spans_match_pixels():
    import random

    if not pw._motion_tools():
        pytest.skip("build native PipeWire motion helpers to exercise byte verification")
    rng = random.Random(804)
    for width, height, padding in [(1, 31, 0), (129, 193, 4), (680, 541, 13), (1366, 768, 0)]:
        pitch = width * 4 + padding
        prior = rng.randbytes(pitch * height)
        for shift in [0, 4, -5, height // 5]:
            start = max(shift, 0) * pitch
            source = max(-shift, 0) * pitch
            rows = height - abs(shift)
            cur = bytearray(prior)
            cur[start:start + rows * pitch] = prior[source:source + rows * pitch]
            spans = {}
            for _ in range(47):
                y, x = rng.randrange(rows), rng.randrange(width)
                cur[start + y * pitch + x * 4] ^= 0x40
                if cur[start + y * pitch + x * 4] == prior[source + y * pitch + x * 4]:
                    cur[start + y * pitch + x * 4] ^= 0x40
                a, b = spans.get(y, (width, 0))
                spans[y] = min(a, x), max(b, x + 1)
            expected = [(y, a, b) for y, (a, b) in sorted(spans.items())]
            assert pw.changed_spans(bytes(cur), prior, pitch, start, source, width, rows) == expected
            if height >= 193:
                assert pw.row_shift(bytes(cur), prior, height, pitch, 0, width * 4, 3, 4) == shift
            assert pw.changed_spans(bytes(cur), prior, pitch, start, source, width, height + 1) is None
            assert pw.changed_spans(bytes(cur), b"tiny", pitch, start, source, width, rows) is None
    assert pw.changed_spans(bytes(321 * 4), b"x" * (321 * 4), 4, 0, 0, 1, 321) is None
    assert pw.changed_spans(b"a" * 32, b"a" * 32, 16, 1, 0, 4, 1) is None
    assert pw.changed_spans(b"a" * 32, b"a" * 32, 16, 0, 0, 4, 2) == []
    assert pw.row_shift(b"a" * 4000, b"a" * 4000, 1000, 4, 0, 4, 5, 5) == 0
    # Equally strong independent movements are ambiguous. They must
    # leave the reference implementation free to try its own candidates.
    old = [i.to_bytes(4, "little") for i in range(120)]
    cur = [old[i + 4 if i < 60 else i - 4] for i in range(120)]
    assert pw.row_shift(b"".join(cur), b"".join(old), 120, 4, 0, 4, 1, 3) is None
    assert pw.row_shift(bytes(480), bytes(480), 120, 4, 0, 5, 1, 3) is None
    assert pw.row_shift(bytes(480), bytes(480), 120, 4, 0, 4, 0, 3) is None


def test_completed_negative_motion_search_skips_duplicate_hashing(monkeypatch):
    from chimera_tp.platform import remote_scroll, remote_panes

    def unexpected(*args):
        pytest.fail("a completed vote must not run a second Python search")

    w, h = 440, 220
    old = bytes(w * h * 4)
    changed = b"x" * len(old)
    monkeypatch.setattr(remote_scroll, "motion_hint", lambda *args: 0)
    monkeypatch.setattr(remote_panes, "motion_hint", lambda *args: 0)
    monkeypatch.setattr(remote_scroll.zlib, "crc32", unexpected)
    assert remote_scroll._displacement(changed, old, w, h, w * 4) == 0
    assert remote_panes._vote(changed, memoryview(old), h, w * 4, 0, 70) is None
    assert remote_panes._vote(old, memoryview(old), h, w * 4, 0, 70) == 0
