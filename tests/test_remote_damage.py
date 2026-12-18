"""Validate omitted bytes independently of the rectangle finder."""
from __future__ import annotations

import io
import random

import pytest

from chimera_tp.platform.remote_damage import small_png, sparse_regions, sparse_tiles

Image = pytest.importorskip("PIL.Image")


def assert_replay(current, previous, w, h, patches):
    original = Image.frombytes("RGB", (w, h), previous, "raw", "BGRX")
    target = Image.frombytes("RGB", (w, h), current, "raw", "BGRX")
    assert patches
    assert sum(len(data) + 12 for _, _, _, _, data in patches) <= 16384
    for x, y, width, height, data in patches:
        with Image.open(io.BytesIO(data)) as decoded:
            assert decoded.format == "PNG" and decoded.size == (width, height)
            decoded.verify()
        with Image.open(io.BytesIO(data)) as decoded:
            original.paste(decoded, (x, y))
    assert original.tobytes() == target.tobytes()


@pytest.mark.parametrize("w,h", [(1, 1), (1, 57), (7, 1), (13, 67), (512, 160), (1366, 768)])
def test_sparse_edits_round_trip_all_positions(w, h):
    rng = random.Random(w * h)
    previous = bytes(w * h * 4)
    for count in range(1, 14):
        changed = bytearray(previous)
        first = rng.randrange(max(1, h - 42))
        for _ in range(count):
            x = rng.randrange(min(w, 80))
            y = rng.randrange(first, min(h, first + 42))
            z = 4 * (y * w + x)
            changed[z:z + 4] = rng.randbytes(4)
        tiles = sparse_tiles(bytes(changed), previous, w, h)
        if count <= 6:
            assert tiles
        if tiles:
            assert_replay(bytes(changed), previous, w, h, tiles)
    for pos in (0, (w - 1) * 4, len(previous) - w * 4, len(previous) - 4):
        changed = bytearray(previous)
        changed[pos:pos + 4] = b"\xff\x80\x20\xfe"
        tiles = sparse_tiles(bytes(changed), previous, w, h)
        assert_replay(bytes(changed), previous, w, h, tiles)


def test_separated_annotations_do_not_resend_background():
    w, h = 1366, 768
    src = Image.frombytes("RGB", (w, h), random.Random(91).randbytes(w * h * 3))
    old = src.tobytes("raw", "BGRX")
    src.paste((240, 120, 30), (40, 39, 56, 71))
    src.paste((150, 255, 210), (1152, 112, 1163, 133))
    new = src.tobytes("raw", "BGRX")
    tiles = sparse_tiles(new, old, w, h)
    assert len(tiles) == 2 and sum(len(t[-1]) for t in tiles) < 300
    assert_replay(new, old, w, h, tiles)


def test_dense_motion_and_limits():
    old = bytes(320 * 180 * 4)
    assert sparse_regions(old, old, 320, 180) is None
    assert sparse_regions(old, old[:-1], 320, 180) is None
    assert sparse_regions(b"", b"", 0, 180) is None
    assert sparse_tiles(b"\x01" * len(old), old, 320, 180) is None
    assert sparse_tiles(random.Random(15).randbytes(320 * 90 * 4), old[:320 * 90 * 4], 320, 90) is None
    for rect in [(-1, 0, 4, 4), (0, 0, 0, 1), (319, 0, 2, 1), (0, 180, 2, 1)]:
        with pytest.raises(ValueError):
            small_png(old, 320 * 4, rect)


def test_png_respects_stride_and_ignores_unused_channel():
    raw = b"\x05\x60\xa0\xfa" * 10 + b"padding!"
    tile = small_png(raw * 7, len(raw), (2, 3, 5, 4))
    with Image.open(io.BytesIO(tile)) as img:
        assert img.mode == "RGB" and img.tobytes() == bytes((160, 96, 5)) * 20


@pytest.mark.parametrize("failure", ["missing", "allocation", "capacity", "disabled"])
def test_optional_compressor_preserves_png_and_releases_only_owned_state(monkeypatch, failure):
    from unittest.mock import Mock
    from chimera_tp.platform import remote_damage as damage

    monkeypatch.setattr(damage.sys, "platform", "linux")
    lib = Mock()
    lib.libdeflate_alloc_compressor.return_value = None if failure == "allocation" else 91
    lib.libdeflate_zlib_compress.return_value = 0
    loader = Mock(return_value=None if failure == "missing" else lib)
    monkeypatch.setattr(damage, "_deflate_library", loader)
    monkeypatch.setenv("CHIMERA_PNG_NATIVE", "0" if failure == "disabled" else "1")
    pixel = b"\x17\x35\x41\xab"
    data = pixel * 800 * 100
    encoded = small_png(data, 800 * 4, (17, 1, 600, 90))
    with Image.open(io.BytesIO(encoded)) as image:
        assert image.tobytes() == bytes((65, 53, 23)) * 600 * 90
    if failure == "capacity":
        lib.libdeflate_free_compressor.assert_called_once_with(91)
    else:
        lib.libdeflate_free_compressor.assert_not_called()
    if failure == "disabled":
        loader.assert_not_called()


def test_linux_compression_roundtrip_and_scratch_limit(monkeypatch):
    import sys
    import zlib
    from chimera_tp.platform import remote_damage as damage

    if not sys.platform.startswith("linux") or damage._deflate_library() is None:
        pytest.skip("optional system libdeflate not available")
    monkeypatch.setenv("CHIMERA_PNG_NATIVE", "1")
    compressed = damage._compress_png(bytearray(b"abcd" * 160000))
    assert zlib.decompress(compressed) == b"abcd" * 160000
    # A noisy frame that exceeds the native scratch limit is encoded by
    # zlib. Its caller still enforces the independent on-wire byte budget.
    noise = bytearray(random.Random(1234).randbytes(660000))
    assert damage._compress_png(noise) == zlib.compress(noise, 1)
    assert damage.desktop_png(bytes(noise), 500, 330, 4000) is None


def test_band_views_share_immutable_base_without_crossing_row_boundaries(monkeypatch):
    from chimera_tp.platform import remote_damage as damage

    w, height = 377, 211
    pitch = 4 * w
    base = bytes(pitch * height)
    pixels = bytearray(base)
    pixels[pitch * 27 + 8] = 255
    pixels[pitch * 137 + 91] = 6
    image = bytes(pixels)
    band = damage.capture_band(memoryview(image), base, w, height)
    assert isinstance(band, damage.FrameBand)
    before = memoryview(base)[band.offset:band.offset+len(band.rows)]
    assert before.readonly and before.obj is base
    rows = len(band.rows) // pitch
    assert sparse_tiles(band.rows, before, w, rows) == sparse_tiles(band.rows, bytes(before), w, rows)
    assert sparse_tiles(band.rows, memoryview(band.rows), w, rows) is None
    for bad in [memoryview(bytes(len(before)*2))[::2], before[::-1], before[:-1],
                before.cast("B", shape=[len(before), 1]), memoryview(bytes(len(before)*4)).cast("I")]:
        assert sparse_tiles(band.rows, bad, w, rows) is None

    def check_view(raw, previous, width, count):
        assert isinstance(previous, memoryview) and previous.obj is base
        assert previous.readonly and previous == before
        return sparse_tiles(raw, previous, width, count)

    monkeypatch.setattr(damage, "sparse_tiles", check_view)
    assert_replay(image, base, w, height, band.patches(base, w))
    assert band.patches(bytes(bytearray(base)), w) is None


@pytest.mark.parametrize("width,height,native", [
    (1, 45, False), (7, 20, False), (8, 19, False), (8, 20, True), (45, 30, True),
    (137, 20, True), (300, 11, True),
])
def test_tall_png_packing_limits_and_partial_native_failure(width, height, native, monkeypatch):
    from chimera_tp.platform import linux_pipewire as pw, remote_damage as damage

    pitch = (width + 5) * 4
    source = random.Random(55123).randbytes(pitch * (height + 3))
    rect = (1, 2, width, height)
    calls = []

    def refuse(current, stride, request, scan, *, predict):
        assert current is source and stride == pitch and request == rect
        assert not predict
        calls.append(request)
        scan[:] = bytes([2]) * len(scan)
        return False

    monkeypatch.setattr(damage.sys, "platform", "linux")
    monkeypatch.setattr(pw, "pack_rgb", refuse)
    png = small_png(source, pitch, rect)
    assert calls == ([rect] if native else [])
    with Image.open(io.BytesIO(png)) as decoded:
        expected = Image.frombytes("RGB", (pitch // 4, height + 3), source, "raw", "BGRX")
        assert decoded.tobytes() == expected.crop((1, 2, width + 1, height + 2)).tobytes()


def test_immutable_bands_preserve_previous_snapshot_and_reject_unproven_rows():
    from chimera_tp.platform.remote_damage import FrameBand, capture_band

    w, h = 451, 311
    pitch = w * 4
    source = bytearray([96, 140, 13, 0] * w * h)
    base = bytes(source)
    assert capture_band(memoryview(source), base, w, h) is base
    for x, y in ((4, 120), (8, 140), (w - 1, 128)):
        source[pitch * y + x * 4] = 5
    first = capture_band(memoryview(source), base, w, h)
    assert isinstance(first, FrameBand)
    assert bytes(first) == source and first.base is base
    assert first.patches(base, w) == sparse_tiles(bytes(source), base, w, h)
    assert capture_band(memoryview(source), first, w, h) is first

    saved = bytes(source)
    source[pitch * 128 + 2] = 19
    second = capture_band(memoryview(source), first, w, h)
    assert isinstance(second, FrameBand) and second.base is base
    assert second.patches(first, w) == sparse_tiles(bytes(source), saved, w, h)
    assert bytes(first) == saved and bytes(second) == source
    assert capture_band(memoryview(base), second, w, h).patches(second, w) == sparse_tiles(
        base, bytes(second), w, h,
    )
    source[-1] ^= 1
    assert capture_band(memoryview(source), second, w, h) is None
    assert capture_band(memoryview(source), base, w, h) is None
    assert bytes(first) == saved


def test_middle_edits_and_border_pixels_never_leave_a_stale_band():
    from chimera_tp.platform.remote_damage import FrameBand, capture_band

    rng = random.Random(717)
    w, h = 257, 223
    base = bytes(w * h * 4)
    previous = base
    center = 0
    for n in range(150):
        cur = bytearray(bytes(previous))
        if n % 12 == 0:
            center = rng.choice((0, 97, h - 1))
        for _ in range(1 + n % 7):
            y = min(h - 1, max(0, center + rng.randrange(-6, 7)))
            x = rng.choice((0, w - 1, rng.randrange(w)))
            cur[(y * w + x) * 4 + n % 4] ^= 0x7f
        frame = capture_band(memoryview(cur), previous, w, h)
        if frame is None:
            frame = bytes(cur)
        assert bytes(frame) == cur
        if isinstance(frame, FrameBand) and frame is not previous:
            assert frame.patches(previous, w) == sparse_tiles(bytes(cur), bytes(previous), w, h)
            assert isinstance(frame.base, bytes)
            assert 0 < len(frame.rows) <= 160 * w * 4
        previous = frame
    assert capture_band(memoryview(base)[:-1], base, w, h) is None
    assert capture_band(memoryview(base), b"", w, h) is None


@pytest.mark.parametrize("native", ["0", "1"])
def test_zoom_budget_identity_and_bounded_deflate(native, monkeypatch):
    from chimera_tp.platform import remote_damage as damage
    import zlib

    monkeypatch.setenv("CHIMERA_PNG_NATIVE", native)
    for scan in (bytearray(131072), bytearray(random.Random(7172).randbytes(200000))):
        assert damage._compress_png(scan, limit=0) == b""
        assert damage._compress_png(scan, limit=8) == b""
        encoded = damage._compress_png(scan, limit=len(scan) + 1024)
        assert zlib.decompress(encoded) == scan
    raw = bytes([217, 20, 40, 230]) * 120 * 50
    rect = (5, 6, 72, 31)
    geometry = b"region"
    png, value = damage.zoom_png(raw, 480, rect, geometry, None)
    assert damage.zoom_png(raw, 480, rect, geometry, value) == (None, value)
    assert damage.zoom_png(raw, 480, rect, geometry, None, max_bytes=len(png)) == (png, value)
    assert damage.zoom_png(raw, 480, rect, geometry, None, max_bytes=len(png) - 1) == (b"", value)
    with Image.open(io.BytesIO(png)) as image:
        assert image.tobytes() == b"\x28\x14\xd9" * (72 * 31)


def test_compact_zoom_refuses_invalid_bands_and_geometry():
    from chimera_tp.platform.remote_damage import packed_crop, FrameBand

    raw = bytes(100 * 55 * 4)
    rect = 10, 10, 85, 35
    for source in (FrameBand(raw, 1, bytes(400)), FrameBand(raw, 400, bytes(399)),
                   FrameBand(raw, 400 * 54, bytes(800))):
        with pytest.raises(ValueError, match="band"):
            packed_crop(source, 400, rect)
    for bad in ((-1, 0, 5, 8), (5, 0, 96, 1), (0, 50, 1, 6), (0, 0, 0, 1)):
        with pytest.raises(ValueError, match="region"):
            packed_crop(raw, 400, bad)


def test_crc_and_png_layout_do_not_copy_the_idat_for_checksum(monkeypatch):
    import struct
    import zlib
    from chimera_tp.platform import remote_damage as damage

    w, h = 544, 333
    data = random.Random(741).randbytes(w * h * 4)
    scan = damage._scanlines(data, w * 4, (0, 0, w, h), w * h)
    body = zlib.compress(scan, 1)
    real_crc = zlib.crc32
    inputs = []

    def track(value, seed=0):
        if len(value) >= len(body):
            inputs.append(value is body)
        return real_crc(value, seed)

    monkeypatch.setattr(damage.zlib, "crc32", track)
    monkeypatch.setattr(damage, "_compress_png", lambda *args, **kwargs: body)
    result = damage._make_png(scan, w, h)
    assert len(result) == len(body) + 57
    assert result[41:-16] == body
    assert struct.unpack_from(">I", result, len(result) - 16)[0] == real_crc(b"IDAT" + body)
    with Image.open(io.BytesIO(result)) as decoded:
        assert decoded.tobytes() == Image.frombytes("RGB", (w, h), data, "raw", "BGRX").tobytes()
    assert inputs == [True]


def test_idle_png_uses_its_own_limit_and_skips_recompressing_native_overflow(monkeypatch):
    from unittest.mock import Mock
    from chimera_tp.platform import remote_damage as damage

    monkeypatch.setattr(damage.sys, "platform", "linux")
    lib = Mock()
    lib.libdeflate_alloc_compressor.return_value = 23
    lib.libdeflate_zlib_compress.return_value = 0
    monkeypatch.setattr(damage, "_deflate_library", lambda: lib)
    monkeypatch.setenv("CHIMERA_PNG_NATIVE", "1")
    raw = b"\x07\x93\x67\xff" * 640 * 360
    normal = damage.desktop_png(raw, 640, 360, 6000)
    assert normal
    lib.libdeflate_alloc_compressor.assert_called_once_with(1)
    monkeypatch.setattr(damage.zlib, "compressobj", Mock(side_effect=AssertionError("unbounded retry")))
    assert damage.desktop_png(raw, 640, 360, 6000, idle=True) is None
    # A flat screen is predicted to fit. Do not penalize updates that
    # probably would fit the fast encoder already.
    assert lib.libdeflate_alloc_compressor.call_args.args[0] == 1
    assert lib.libdeflate_zlib_compress.call_args.args[-1] == 6000 * 22 - 57
    # The same limit also applies to detailed imagery, but sample-driven
    # higher compression can avoid having to retransmit in strips.
    detailed = bytearray(raw)
    randomizer = random.Random(456)
    for row in range(360):
        start = row * 640 * 4
        detailed[start:start + 650] = randomizer.randbytes(650)
    assert damage.desktop_png(bytes(detailed), 640, 360, 6000, idle=True) is None
    assert lib.libdeflate_alloc_compressor.call_args.args[0] > 1
    assert lib.libdeflate_zlib_compress.call_args.args[-1] == 6000 * 22 - 57
    assert lib.libdeflate_free_compressor.call_count == 3


@pytest.mark.parametrize("native", ["0", "1"])
def test_idle_png_round_trips_and_never_exceeds_full_repaint_cap(monkeypatch, native):
    from chimera_tp.platform import remote_damage as damage

    monkeypatch.setenv("CHIMERA_PNG_NATIVE", native)
    w, h = 640, 360
    flat = b"\xad\x42\x57\xff" * w * h
    result = damage.desktop_png(flat, w, h, 6000, idle=True)
    assert result and 57 < len(result[0][-1]) <= 6000 * 22
    with Image.open(io.BytesIO(result[0][-1])) as decoded:
        assert decoded.tobytes() == b"\x57\x42\xad" * w * h

    # Defeat the cheap entropy estimate. All sampled lines look perfectly flat.
    noise = bytearray(random.Random(4934).randbytes(w * h * 4))
    for row in range(0, h, h // 24):
        noise[row * w * 4:(row + 1) * w * 4] = flat[:w * 4]
    assert damage.desktop_png(bytes(noise), w, h, 6000, idle=True) is None
    assert damage.desktop_png(bytes(noise), w, h, 24000, idle=True) is None


@pytest.mark.parametrize("detail,flat,expected", [(0, False, True), (5, True, True), (5, False, False)])
def test_motion_hint_skips_only_costly_gradients_between_exact_surfaces(detail, flat, expected):
    from chimera_tp.platform.remote_damage import desktop_png

    w, h = 1024, 288
    edge = w * detail // 100
    raw = b"".join(
        bytes((10 if flat else y % 256, 127, 17, 255)) * (w - edge)
        + random.Random(y).randbytes(edge * 4)
        for y in range(h)
    )

    def captured(**kwargs):
        result = desktop_png(raw, w, h, 8000, columns=True, **kwargs)
        if result is None:
            return False
        canvas = Image.new("RGB", (w, h))
        for x, y, width, height, png in result:
            with Image.open(io.BytesIO(png)) as patch:
                assert (width, height) == patch.size
                canvas.paste(patch, (x, y))
        assert canvas.tobytes() == Image.frombytes("RGB", (w, h), raw, "raw", "BGRX").tobytes()
        return True

    assert captured(scene=True, prefer_video=True) == expected
    assert captured(scene=True)
    assert captured(prefer_video=True)
    assert captured(scene=True, prefer_video=True, idle=True)


def _strip_fixture(w, h):
    # Repeating high detail over flat backgrounds. At full width the
    # repetition falls beyond DEFLATE's window, within it for narrow crops.
    rng = random.Random(4321)
    rows = []
    for row in range(19):
        left = rng.randbytes(w // 5 * 4) if row % 3 == 0 else b"\x01\x02\x23\xff" * (w // 5)
        rows.append(left + b"\x01\x02\x23\xff" * (w - w // 5))
    return b"".join(rows[i % len(rows)] for i in range(h))


@pytest.mark.parametrize("idle", (False, True))
def test_columns_preserve_every_pixel_and_share_one_budget(idle):
    from chimera_tp.platform.remote_damage import desktop_png

    w, h = 1367, 759
    raw = _strip_fixture(w, h)
    result = desktop_png(raw, w, h, 4200, idle=idle, columns=True)
    assert result and 1 < len(result) <= 8
    assert 22 + sum(len(png) + 12 for *_, png in result) <= 4200 * (22 if idle else 44)
    out = Image.new("RGB", (w, h))
    cursor = 0
    for x, y, width, height, png in result:
        assert (x, y, height) == (cursor, 0, h)
        with Image.open(io.BytesIO(png)) as tile:
            assert tile.size == (width, height)
            out.paste(tile, (x, 0))
        cursor += width
    assert cursor == w
    assert out.tobytes() == Image.frombytes("RGB", (w, h), raw, "raw", "BGRX").tobytes()
    ordinary = desktop_png(raw, w, h, 4200, idle=idle)
    assert ordinary is None or len(ordinary) == 1


def test_columns_discard_partial_image_when_late_column_exceeds_budget(monkeypatch):
    from chimera_tp.platform import remote_damage as damage

    w, h = 1367, 759
    raw = _strip_fixture(w, h)
    original = damage._make_png
    sizes = []

    def costly(*args, **kwargs):
        sizes.append(kwargs.get("limit"))
        return original(*args, **kwargs) if len(sizes) < 3 else b""

    monkeypatch.setattr(damage, "_make_png", costly)
    assert damage.desktop_png(raw, w, h, 4200, columns=True) is None
    assert len(sizes) == 3 and sizes[2] < sizes[1] < sizes[0] < 4200 * 44
