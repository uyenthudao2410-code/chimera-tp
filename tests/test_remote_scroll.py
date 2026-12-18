"""Prove the scroll proposal by reconstructing the entire received surface."""
from __future__ import annotations

import io
import random
import struct

import pytest

from chimera_tp.platform import remote_scroll, remote_tiles

Image = pytest.importorskip("PIL.Image")


def _padded(image, extra):
    w, h = image.size
    buf = image.tobytes("raw", "BGRX")
    stride = w * 4
    return b"".join(buf[i:i + stride] + extra for i in range(0, h * stride, stride))


def _replay(previous, tiles):
    surface = previous.copy()
    dx, dy, width, height, payload = tiles[0]
    sx, sy = struct.unpack(">HH", payload)
    surface.paste(previous.crop((sx, sy, sx + width, sy + height)), (dx, dy))
    for x, y, w, h, raw in tiles[1:]:
        with Image.open(io.BytesIO(raw)) as patch:
            assert patch.size == (w, h) and patch.format == "PNG"
            surface.paste(patch, (x, y))
    return surface


@pytest.mark.parametrize("shift", [-47, -19, -1, 1, 17, 32])
@pytest.mark.parametrize("pad", [0, 12])
def test_scroll_copy_plus_png_repairs_reproduces_every_pixel(shift, pad):
    width, height = 641, 421
    rng = random.Random(873 + shift)
    previous = Image.new("RGB", (width, height))
    for y in range(height):
        previous.paste((y % 256, y // 256, rng.randrange(256)), (0, y, width, y + 1))
    top, bottom = 40, height - 31
    current = previous.copy()
    current.paste((150, 21, 119), (0, top, width, bottom))
    first, last = top + max(0, shift), bottom + min(0, shift)
    current.paste(previous.crop((0, first - shift, width, last - shift)), (0, first))
    current.paste((10, 40, 222), (width - 9, first + 6, width, first + 50))
    # Single-pixel changes must not disappear at an edge, odd row or partial block.
    for x, y in [(0, 125), (width - 1, 171), (318, 205), (156, 239)]:
        current.putpixel((x, y), (240, 99, 68))
    tiles = remote_scroll.scroll_tiles(
        _padded(current, b"n" * pad), _padded(previous, b"o" * pad),
        width, height, width * 4 + pad,
    )
    assert tiles
    _, dst, _, _, copy = tiles[0]
    assert dst - struct.unpack(">HH", copy)[1] == shift
    assert _replay(previous, tiles).tobytes() == current.tobytes()


@pytest.mark.parametrize("dx,dy", [(11, 0), (-23, 0), (18, -4), (-15, -16), (-4, 18), (29, 7)])
@pytest.mark.parametrize("pad", [0, 8])
def test_exact_pan_two_exposed_bands_and_unexpected_content(dx, dy, pad):
    w, h = 641, 421
    previous = Image.frombytes("RGB", (w, h), random.Random(863).randbytes(w * h * 3))
    moved = Image.new("RGB", (w, h), (29, 57, 86))
    moved.paste(previous, (dx, dy))
    old = _padded(previous, b"p" * pad)
    cur = _padded(moved, b"c" * pad)
    tiles = remote_scroll.scroll_tiles(cur, old, w, h, w * 4 + pad)
    assert tiles and len(tiles) == (3 if dy else 2)
    assert _replay(previous, tiles).tobytes() == moved.tobytes()
    # A single wrong byte in the overlap must invalidate the fast path.
    moved.putpixel((177, 91), (127, 1, 2))
    wrong = _padded(moved, b"c" * pad)
    assert remote_scroll.scroll_tiles(wrong, old, w, h, w * 4 + pad) is None


def test_false_scroll_under_hash_collision_is_rejected(monkeypatch):
    width, height = 640, 360
    a = random.Random(23).randbytes(width * height * 4)
    b = random.Random(24).randbytes(width * height * 4)
    assert not remote_scroll.scroll_plan(a, b, width, height, width * 4)
    assert not remote_scroll.scroll_plan(a, a, width, height, width * 4)
    assert not remote_scroll.scroll_plan(a[:-1], b, width, height, width * 4)
    monkeypatch.setattr(remote_scroll.zlib, "crc32", lambda _: 6)
    assert not remote_scroll.scroll_plan(a, b, width, height, width * 4)
    monkeypatch.setattr(remote_scroll, "_displacement", lambda *args: 1)
    assert not remote_scroll.scroll_plan(a, b, width, height, width * 4)


def test_scroll_byte_limit_and_legacy_packet_compatibility():
    w, h = 330, 240
    old = random.Random(100).randbytes(w * h * 4)
    cur = old[w * 4 * 10:] + bytes(w * 4 * 10)
    assert not remote_scroll.scroll_tiles(cur, old, w, h, w * 4, max_bytes=20)
    tiles = remote_scroll.scroll_tiles(cur, old, w, h, w * 4)
    assert tiles
    pkt = remote_tiles.encode_tile_packet(
        seq=0, flags=remote_scroll.COPY | remote_tiles.PNG,
        full_w=w, full_h=h, mon_left=0, mon_top=0, mon_w=w, mon_h=h,
        cur_x=0, cur_y=0, mon_count=1, tiles=tiles,
    )
    assert pkt[:4] == b"\x54\x24\x00\x00"
    assert struct.unpack_from(">IHH", pkt, 30) == (4, 0, 10)
    assert len(pkt) < 1024


@pytest.mark.parametrize("width", [11, 31, 32, 33, 127, 129, 1366])
def test_sparse_text_edits_omit_no_changed_pixels(width):
    rng = random.Random(873 + width)
    h = 105
    previous = Image.new("RGB", (width, h), (17, 33, 57))
    original = previous.tobytes("raw", "BGRX")
    assert not remote_scroll.text_patch(original, original, width, h)
    assert not remote_scroll.text_patch(original[:-1], original, width, h)
    for i in range(18):
        current = previous.copy()
        y = 3 + i
        current.putpixel((0 if i % 2 else width - 1, y), (255, 90, 1))
        for _ in range(i):
            current.putpixel((rng.randrange(width), y + rng.randrange(27)), (0, 255, 240))
        patch = remote_scroll.text_patch(current.tobytes("raw", "BGRX"), original, width, h)
        assert patch and len(patch) == 1
        x, y, w, rows, png = patch[0]
        assert len(png) <= 16384 and w * rows <= 48_000
        surface = previous.copy()
        with Image.open(io.BytesIO(png)) as part:
            surface.paste(part, (x, y))
        assert surface.tobytes() == current.tobytes()


@pytest.mark.parametrize("fast", [False, True])
def test_idle_refinement_exact_order_and_incompressible_limit(fast):
    w, h = 1366, 768
    target = Image.new("RGB", (w, h))
    for y in range(h):
        target.paste((y % 256, y // 3 % 256, 27), (y % 43, y, w, y + 1))
    raw = target.tobytes("raw", "BGRX")
    received = Image.new("RGB", target.size)
    total = nxt = 0
    for flags, tiles in remote_tiles.idle_bands(raw, w, h, fast_png=fast):
        assert len(tiles) == 1
        x, y, width, rows, png = tiles[0]
        assert (x, y, width) == (0, nxt, w)
        assert len(png) <= 32 * 1024
        assert bool(flags & remote_tiles.FULL) == (y == 0)
        assert bool(flags & remote_tiles.CONTINUATION) == (y != 0)
        nxt += rows
        assert bool(flags & remote_tiles.MORE) == (nxt < h)
        total += len(png) + 34
        with Image.open(io.BytesIO(png)) as strip:
            received.paste(strip, (x, y))
    assert nxt == h and total <= 640 * 1024
    assert received.tobytes() == target.tobytes()
    noise = random.Random(88).randbytes(len(raw))
    assert not list(remote_tiles.idle_bands(noise, w, h, fast_png=fast))
    assert not list(remote_tiles.idle_bands(raw[:-1], w, h))
    assert not list(remote_tiles.idle_bands(b"", 3840, 2160))
    assert not remote_scroll.text_patch(noise, raw, w, h)


@pytest.mark.parametrize("fast", [False, True])
def test_repaint_uses_new_rows_after_interleaved_edits_and_aborts_on_resize(fast):
    w, h = 640, 360
    raw = bytes(w * h * 4)
    replacement = Image.new("RGB", (w, h), (19, 232, 117)).tobytes("raw", "BGRX")
    frames = [replacement, replacement[:-4]]
    bands = remote_tiles.idle_bands(raw, w, h, latest=lambda: frames.pop(0), fast_png=fast)
    flags, initial = next(bands)
    assert flags & remote_tiles.FULL and flags & remote_tiles.MORE
    flags, updated = next(bands)
    assert flags & remote_tiles.CONTINUATION
    assert initial[0][3] == updated[0][1]
    with Image.open(io.BytesIO(initial[0][4])) as strip:
        assert strip.getpixel((0, 0)) == (0, 0, 0)
    with Image.open(io.BytesIO(updated[0][4])) as strip:
        assert strip.getpixel((0, 0)) == (19, 232, 117)
    assert next(bands, None) is None and not frames


@pytest.mark.parametrize("fast", [False, True])
def test_idle_refinement_can_be_abandoned_mid_transfer(fast):
    w, h = 640, 360
    raw = bytes(w * 64 * 4) + random.Random(89).randbytes(w * (h - 64) * 4)
    bands = list(remote_tiles.idle_bands(raw, w, h, fast_png=fast))
    assert len(bands) == 1
    assert bands[0][0] & remote_tiles.MORE


def test_only_full_width_replacements_can_certify_a_scroll():
    width, height = 128, 120
    coverage = remote_scroll.RowCoverage(width, height)

    def move(shift):
        k = abs(shift)
        src, dest = (0, k) if shift > 0 else (k, 0)
        new_rows = 0 if shift > 0 else height - k
        return coverage.apply([
            (0, dest, width, height - k, struct.pack(">HH", 0, src)),
            (0, new_rows, width, k, b"png"),
        ], copying=True)

    for _ in range(5):
        assert not move(19)
    # Reversing direction must not count the rows just copied off the edge.
    assert not move(-15)
    assert not move(15)
    assert not coverage.apply([(0, 0, width - 1, height, b"png")], copying=False)
    assert not move(9)
    assert move(16)
    assert move(-8)
    assert coverage.apply([(0, 31, 1, 1, b"png")], copying=False)


def test_diagonal_pan_requires_side_repairs_for_exact_coverage():
    missing = remote_scroll.RowCoverage(128, 120)
    repaired = remote_scroll.RowCoverage(128, 120)
    for n in range(12):
        updates = [
            (7, 10, 121, 110, struct.pack(">HH", 0, 0)),
            (0, 0, 128, 10, b"top"),
        ]
        assert not missing.apply(updates, copying=True)
        updates.append((0, 10, 7, 110, b"side"))
        assert repaired.apply(updates, copying=True) == (n == 11)


def test_fixed_title_bar_remains_uncertified_if_never_repainted():
    coverage = remote_scroll.RowCoverage(128, 120)
    for _ in range(20):
        assert not coverage.apply([
            (0, 30, 128, 90, struct.pack(">HH", 0, 20)),
            (0, 20, 128, 10, b"png"),
        ], copying=True)
    assert coverage.apply([(0, 0, 128, 20, b"png")], copying=False)


@pytest.mark.parametrize("shift", [-51, -13, -1, 1, 14, 50])
def test_pan_with_multiple_independent_edits_replays_exactly(shift):
    from chimera_tp.platform.remote_pan import pan_tiles

    width, height = 704, 327
    previous = Image.frombytes("RGB", (width, height), random.Random(214).randbytes(width * height * 3))
    moved = Image.new("RGB", (width, height), (14, 23, 26))
    moved.paste(previous, (shift, 0))
    # Two changed regions, including a scrolling overlay, with one odd row,
    # and edits on the first and last rows of the translated region.
    moved.paste((249, 207, 12), (67, 33, 210, 59))
    moved.paste((73, 72, 56), (284, 129, 325, 218))
    for x, y in [(190, 36), (265, 43), (143, 0), (651, height - 1)]:
        moved.putpixel((x, y), (3, 199, 114))
    args = (_padded(moved, b""), _padded(previous, b""), width, height)
    tiles = pan_tiles(*args, max_bytes=65536)
    assert tiles and 3 <= len(tiles) <= 8
    assert _replay(previous, tiles).tobytes() == moved.tobytes()
    assert not pan_tiles(*args, max_bytes=145)


def test_pan_cannot_hide_stale_pixels_on_a_bad_vote(monkeypatch):
    from chimera_tp.platform import remote_pan

    width, height = 513, 247
    frames = [random.Random(i).randbytes(width * height * 4) for i in (921, 922)]
    monkeypatch.setattr(remote_pan, "_motion", lambda *args: -1)
    assert not remote_pan.pan_tiles(*frames, width, height, max_bytes=65536)
    assert not remote_pan.pan_tiles(frames[0][:-1], frames[1], width, height, max_bytes=65536)
    monkeypatch.setattr(remote_pan, "_motion", lambda *args: width)
    assert not remote_pan.pan_tiles(*frames, width, height, max_bytes=65536)


def test_pan_random_edits_preserve_all_bytes_or_decline():
    from chimera_tp.platform.remote_pan import pan_tiles

    rng = random.Random(3185)
    accepted = 0
    for _ in range(48):
        width, height = rng.randrange(286, 500), rng.randrange(148, 224)
        previous = Image.frombytes("RGB", (width, height), rng.randbytes(width * height * 3))
        moved = Image.new("RGB", (width, height), (9, 9, 9))
        moved.paste(previous, (rng.choice([-19, -8, 5, 12]), 0))
        for _ in range(rng.randrange(1, 14)):
            x, y = rng.randrange(width), rng.randrange(height)
            moved.paste((91, 73, 32), (x, y, min(x + rng.randrange(1, 30), width),
                                       min(y + rng.randrange(1, 13), height)))
        tiles = pan_tiles(_padded(moved, b""), _padded(previous, b""), width, height, max_bytes=65536)
        if tiles:
            accepted += 1
            assert _replay(previous, tiles).tobytes() == moved.tobytes()
    assert accepted >= 12


@pytest.mark.parametrize("shift", [-43, -8, 1, 26, 51])
def test_pan_repairs_distant_same_row_edits_with_odd_width(shift):
    """Overlays at both sides should not force a fresh video reference."""
    from chimera_tp.platform.remote_pan import pan_tiles

    width, height = 869, 403
    previous = Image.frombytes("RGB", (width, height), random.Random(321).randbytes(width * height * 3))
    moved = Image.new("RGB", previous.size, (14, 23, 26))
    moved.paste(previous, (shift, 0))
    x0 = max(0, shift)
    x1 = width + min(0, shift)
    split = x0 + (x1 - x0) // 2
    moved.paste((240, 176, 91), (x0, 43, x0 + 61, 204))
    moved.paste((30, 234, 42), (x1 - 36, 28, x1, 201))
    # Check both sides of the split and the last visible pixel.
    moved.paste((48, 20, 170), (split - 4, 221, split + 9, 272))
    moved.putpixel((x1 - 1, height - 1), (233, 0, 80))
    args = (_padded(moved, b""), _padded(previous, b""), width, height)
    tiles = pan_tiles(*args, max_bytes=65536)
    assert tiles and 4 <= len(tiles) <= 8
    assert _replay(previous, tiles).tobytes() == moved.tobytes()
    assert sum(w * h for _, _, w, h, _ in tiles[2:]) <= min(96000, width * height // 8)
    size = 22 + sum(12 + len(payload) for *_, payload in tiles)
    assert not pan_tiles(*args, max_bytes=size - 1)
    assert pan_tiles(*args, max_bytes=size) == tiles


def test_pan_halves_cannot_each_spend_the_full_pixel_or_patch_budget():
    from chimera_tp.platform.remote_pan import pan_tiles

    width, height = 651, 407
    previous = Image.frombytes("RGB", (width, height), random.Random(843).randbytes(width * height * 3))
    for count, block_w, block_h in [(1, 100, 220), (4, 12, 20)]:
        moved = Image.new("RGB", previous.size, (80, 101, 121))
        moved.paste(previous, (-21, 0))
        for x in (15, 501):
            for n in range(count):
                y = 16 + n * 70
                moved.paste((44, 78, 125), (x, y, x + block_w, y + block_h))
        assert not pan_tiles(_padded(moved, b""), _padded(previous, b""), width, height, max_bytes=65536)


@pytest.mark.parametrize("bad", ["gap", "overlap", "missing", "reverse", "height", "none"])
def test_coverage_accepts_only_complete_contiguous_columns(bad):
    from chimera_tp.platform.remote_scroll import RowCoverage

    coverage = RowCoverage(127, 80)
    columns = [(0, 0, 42, 80, b"a"), (42, 0, 43, 80, b"b"), (85, 0, 42, 80, b"c")]
    if bad == "gap":
        columns[1] = (43, 0, 42, 80, b"b")
    if bad == "overlap":
        columns[1] = (41, 0, 43, 80, b"b")
    if bad == "missing":
        columns.pop()
    if bad == "reverse":
        columns.reverse()
    if bad == "height":
        columns[-1] = (85, 0, 42, 79, b"c")
    assert coverage.apply(columns, copying=False) == (bad == "none")
    assert coverage.rows == bytes([int(bad == "none")]) * 80


@pytest.mark.parametrize("dy,pad", [(99, 0), (-99, 16), (72, 12)])
def test_first_fast_scroll_stays_on_bounded_png_and_does_not_import_pillow(monkeypatch, dy, pad):
    import builtins

    w, h = 1367, 768
    rng = random.Random(721)
    old = Image.frombytes("RGB", (w, h), rng.randbytes(w*h*3))
    cur = Image.new("RGB", (w, h), (36, 39, 48))
    cur.paste(old, (0, dy))
    start = 0 if dy > 0 else h + dy
    offsets = [rng.randbytes(w * 3 // 4) for _ in range(17)]
    for row in range(start, start + abs(dy)):
        cur.paste(Image.frombytes("RGB", (w//4, 1), offsets[row % 17]), (89, row))
    pitch = w * 4 + pad
    current, previous = _padded(cur, bytes(pad)), _padded(old, b"t" * pad)
    original = builtins.__import__

    def guard(name, *args, **kwargs):
        if name.startswith("PIL"):
            raise AssertionError("first scroll must not load Pillow")
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", guard)
        result = remote_scroll.scroll_tiles(current, previous, w, h, pitch)
    assert result and 3 <= len(result) <= 9
    assert _replay(old, result).tobytes() == cur.tobytes()
    used = 22 + sum(12 + len(p[-1]) for p in result)
    assert used <= 65536
    assert remote_scroll.scroll_tiles(current, previous, w, h, pitch, max_bytes=used-1) is None


@pytest.mark.parametrize("dy", [-19, 12])
def test_scrolling_merges_a_stationary_overlay_with_pixel_tight_edges(dy):
    w, h = 1366, 768
    previous = Image.frombytes("RGB", (w, h), random.Random(193).randbytes(w*h*3))
    badge = (13, 19, 31)
    cur = Image.new("RGB", (w, h), (40, 55, 65))
    cur.paste(previous, (0, dy))
    # Both overlays are fixed to the viewport. Only the background moves.
    previous.paste(badge, (35, 70, 291, 99))
    cur.paste(badge, (35, 70, 291, 99))
    cur.paste((9, 51, 177), (42, 70, 49, 99))
    cur.putpixel((w-1, 175), (155, 183, 238))
    a, b = (img.tobytes("raw", "BGRX") for img in (cur, previous))
    updates = remote_scroll.scroll_tiles(a, b, w, h, w*4)
    assert updates and len(updates) == 4
    assert updates[2][:4] == (35, min(70, 70+dy), 256, 29+abs(dy))
    assert updates[3][:4] == (w-1, 175, 1, 1)
    assert _replay(previous, updates).tobytes() == cur.tobytes()


@pytest.mark.parametrize("delta", [-33, -17, -7, 7, 17, 33])
@pytest.mark.parametrize("pad", [0, 8])
def test_repeated_edge_reuses_verified_earlier_pixels_and_exact_repairs(delta, pad):
    # Irregular rows plus a repeated rule near the exposed edge. Include
    # fixed chrome, a revised old copy source and single-pixel edge edits.
    w, h, pitch = 973, 393, 973*4 + pad
    rng = random.Random(401 + delta)
    before = Image.frombytes("RGB", (w, h), rng.randbytes(w*h*3))
    top, end = 15, h-23
    amount = abs(delta)
    new = before.copy()
    dest = top + max(0, delta)
    length = end-top-amount
    new.paste(before.crop((0, dest-delta, w, dest-delta+length)), (0, dest))
    y = end-amount if delta < 0 else top
    src = y + (13 if delta > 0 else -13)
    new.paste(before.crop((0, src, w, src+amount)), (0, y))
    for x in (0, 11, 95, 96, w-1):
        new.putpixel((x, y+rng.randrange(amount)), (204, 78, 201))
    # The second copy must read the moved pixels before these PNG repairs.
    new.putpixel((85, src+delta), (199, 74, 123))
    a, b = _padded(new, b"x" * pad), _padded(before, b"z" * pad)
    legacy = remote_scroll.scroll_tiles(a, b, w, h, pitch, max_bytes=200000)
    assert legacy and len(legacy[1][-1]) > 4
    result = remote_scroll.scroll_tiles(a, b, w, h, pitch, repeat_rows=True)
    assert result and len(result[1][-1]) == 4 and len(result) >= 3
    assert result[1][:4] == (0, y, w, amount)
    assert struct.unpack(">HH", result[1][-1]) == (0, src + delta)
    surface = before.copy()
    for x, dy, rw, rh, payload in result[:2]:
        sx, sy = struct.unpack(">HH", payload)
        surface.paste(surface.crop((sx, sy, sx+rw, sy+rh)), (x, dy))
    for x, dy, rw, rh, payload in result[2:]:
        with Image.open(io.BytesIO(payload)) as png:
            assert png.size == (rw, rh)
            surface.paste(png, (x, dy))
    assert surface.tobytes() == new.tobytes()
    size = 22 + sum(len(t[-1])+12 for t in result)
    assert size < 22 + sum(len(t[-1])+12 for t in legacy)
    assert remote_scroll.scroll_tiles(a, b, w, h, pitch, repeat_rows=True, max_bytes=size) == result
    assert remote_scroll.scroll_tiles(a, b, w, h, pitch, repeat_rows=True, max_bytes=size - 1) is None


def test_repeated_edge_rejects_nonmatching_bands_and_does_not_certify_unknown_rows():
    w, h = 731, 336
    before = Image.frombytes("RGB", (w, h), random.Random(987).randbytes(w*h*3))
    new = Image.new("RGB", (w, h), "white")
    new.paste(before, (0, -17))
    args = new.tobytes("raw", "BGRX"), before.tobytes("raw", "BGRX"), w, h, w*4
    basic = remote_scroll.scroll_tiles(*args)
    assert basic and basic == remote_scroll.scroll_tiles(*args, repeat_rows=True)
    proof = remote_scroll.RowCoverage(w, h)
    proof.rows[:h-1] = bytes([1]) * (h-1)
    second = (0, h-17, w, 17, struct.pack(">HH", 0, h-50))
    proof.rows[h-1] = 1
    proof.rows[h-33] = 0
    assert not proof.apply([basic[0], second, (0, h-1, 1, 1, b"opaque-png")], copying=True)
    assert proof.rows[h-17] == 0
    assert proof.rows[h-16] == 1


@pytest.mark.parametrize("shift", [-49, -8, 5, 21, 62])
@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("pad", [0, 12])
def test_scroll_identifies_a_list_when_the_center_repeats(shift, side, pad):
    """A narrow gutter has unique content while the main label repeats."""
    width, height = 1366, 768
    origin = width - 126 if side == "right" else 24
    previous = Image.new("RGB", (width, height), (245, 245, 245))
    for y in range(height):
        if y % 32 < 17:
            previous.paste((51, y % 256, y // 256), (origin, y, origin + 80, y + 1))
            previous.paste((y % 32, 63, 78), (220, y, width - 150, y + 1))
        if y % 32 == 31:
            previous.paste((170, 198, 224), (0, y, width - 14, y + 1))
    current = Image.new("RGB", previous.size, (241, 241, 241))
    current.paste(previous, (0, shift))
    # Fixed chrome, a scrollbar, and edits underneath a translated title.
    for surface in (previous, current):
        surface.paste((12, 27, 30), (10, 27, 300, 67))
        surface.paste((87, 79, 82), (width - 13, 88, width - 2, 166))
    current.putpixel((1256, 234), (255, 191, 94))
    current.putpixel((11, 700), (0, 199, 83))
    stride = width * 4 + pad
    tiles = remote_scroll.scroll_tiles(
        _padded(current, b"c" * pad), _padded(previous, b"p" * pad), width, height, stride,
    )
    assert tiles and tiles[0][1] - struct.unpack(">HH", tiles[0][-1])[1] == shift
    assert _replay(previous, tiles).tobytes() == current.tobytes()


def test_unique_gutter_alone_does_not_authorize_a_copy():
    w, h = 1366, 768
    prior = Image.new("RGB", (w, h), (255, 255, 255))
    for y in range(h):
        prior.paste((y % 256, y // 256, 29), (0, y, 160, y + 1))
    actual = Image.new("RGB", (w, h))
    actual.paste(prior, (0, -14))
    actual.paste((255, 0, 0), (320, 0, 1120, h))
    assert not remote_scroll.scroll_plan(_padded(actual, b""), _padded(prior, b""), w, h, w * 4)


def _decode_repair_atlas(tile, expected, surface):
    import zlib

    marker_x, marker_y, width, height, data = tile
    assert (marker_x, marker_y) == (65535, 65535)
    assert 1 <= width <= 512 and 1 <= height <= 512 and width * height <= 32768
    assert data[:3] == b"AR\x01" and 3 <= data[3] <= 16
    end = 4 + 12 * data[3]
    assert zlib.crc32(data[:end]) == struct.unpack_from(">I", data, end)[0]
    with Image.open(io.BytesIO(data[end+4:])) as png:
        assert png.size == (width, height) and png.mode == "RGB"
        scratch = Image.new("RGB", png.size)
        occupied = Image.new("1", png.size)
        for x, y, w, h, sx, sy in struct.iter_unpack(">HHHHHH", data[4:end]):
            assert w and h and x+w <= surface.width and y+h <= surface.height
            assert sx+w <= width and sy+h <= height
            assert not occupied.crop((sx, sy, sx+w, sy+h)).getbbox()
            occupied.paste(1, (sx, sy, sx+w, sy+h))
            scratch.paste(expected.crop((x, y, x+w, y+h)), (sx, sy))
            surface.paste(png.crop((sx, sy, sx+w, sy+h)), (x, y))
        # Padding must be black, regardless of the contents of adjacent pixels
        # or line padding on the original screen.
        assert scratch.tobytes() == png.tobytes()


@pytest.mark.parametrize("delta", [-33, -17, -7, 7, 17, 33])
@pytest.mark.parametrize("pad", [0, 8])
def test_repair_atlas_replays_exactly_and_does_not_infer_coverage(delta, pad):
    w, h = 973, 393
    random_data = random.Random(313 + delta)
    before = Image.frombytes("RGB", (w, h), random_data.randbytes(w*h*3))
    new = before.copy()
    top, end = 15, h-23
    dy = top + max(0, delta)
    n = end-top-abs(delta)
    new.paste(before.crop((0, dy-delta, w, dy-delta+n)), (0, dy))
    y = end+delta if delta < 0 else top
    src = y + (13 if delta > 0 else -13)
    new.paste(before.crop((0, src, w, src+abs(delta))), (0, y))
    for x in (0, 114, 355, 909, w-1):
        new.putpixel((x, y+random_data.randrange(abs(delta))), (34, 96, 227))
    new.paste((58, 65, 90), (72, 128, 224, 148))
    new.putpixel((105, src+delta), (255, 74, 123))
    args = _padded(new, b"x"*pad), _padded(before, b"z"*pad), w, h, w*4+pad
    decode = remote_scroll.scroll_tiles
    original = decode(*args, repeat_rows=True)
    assert original and len(original) >= 6
    assert decode(*args, atlas=True) == decode(*args)
    result = decode(*args, repeat_rows=True, atlas=True)
    assert result and len(result) == 3 and result[:2] == original[:2]
    surface = before.copy()
    for x, dest, rw, rh, data in result[:2]:
        sx, sy = struct.unpack(">HH", data)
        surface.paste(surface.crop((sx, sy, sx+rw, sy+rh)), (x, dest))
    _decode_repair_atlas(result[2], new, surface)
    assert new.tobytes() == surface.tobytes()
    size = 22 + sum(len(t[-1])+12 for t in result)
    assert size < 22 + sum(len(t[-1])+12 for t in original)
    assert decode(*args, atlas=True, repeat_rows=True, max_bytes=size) == result
    assert decode(*args, atlas=True, repeat_rows=True, max_bytes=size-1) is None

    coverage = remote_scroll.RowCoverage(w, h)
    assert not coverage.apply(result, copying=True)
    assert not any(coverage.rows)
    coverage.rows[:] = bytes([1]) * h
    assert coverage.apply(result, copying=True)
    coverage.rows[src] = 0
    assert not coverage.apply(result, copying=True)
    assert coverage.rows[y] == 0


@pytest.mark.parametrize("rects", [
    [(0, 0, 1, 1), (1, 3, 2, 7)],
    [(0, y, 1, 1) for y in range(17)],
    [(0, 0, 1, 513), (1, 0, 3, 3), (4, 1, 1, 1)],
    [(0, 0, 513, 1), (1, 1, 2, 1), (4, 1, 1, 1)],
    [(0, y, 256, 48) for y in (0, 48, 96)],
    [(0, 0, 1, 1), (0, 0, 1, 1), (1, 0, 1, 1)],
    [(0, 0, 1, 1), (2, 1, 0, 1), (3, 0, 1, 1)],
    [(0, 0, 1, 1), (2, 1, 1, 1), (512, 512, 2, 1)],
    [(0, -1, 1, 1), (2, 1, 1, 1), (3, 0, 1, 1)],
])
def test_repair_atlas_declines_invalid_or_unprofitable_layouts(rects):
    assert remote_scroll._repair_atlas(bytes(513*513*4), 513*4, rects) is None


def _motion(current, previous, history, *, budget=65536):
    from chimera_tp.platform import linux_video_stream

    w, h = current.size
    return linux_video_stream.motion_tiles(
        _padded(current, b""), _padded(previous, b""), w, h,
        desktop=True, history=history, budget=budget,
    )


def test_confirmed_motion_reuses_only_three_recent_vertical_distances(monkeypatch):
    from chimera_tp.platform import linux_video_stream

    w, h = 481, 317
    old = Image.frombytes("RGB", (w, h), random.Random(11).randbytes(w*h*3))
    history = remote_scroll.MotionHistory()
    for shift, recent in [
        (-11, (-11,)), (-22, (-22, -11)), (-33, (-33, -22, -11)),
        (-11, (-11, -33, -22)), (12, (12, -11, -33)), (12, (12, -11, -33)),
    ]:
        new = Image.new("RGB", old.size, (238, 95, 12))
        new.paste(old, (0, shift))
        new.putpixel((w-1, 73), (88, 5, 200))
        new.putpixel((0, 230), (12, 244, 122))
        with monkeypatch.context() as scoped:
            if shift in history.shifts:
                def unexpected(*args, **kwargs):
                    pytest.fail("a confirmed vertical shift should skip the horizontal probe and row vote")

                scoped.setattr(linux_video_stream, "pan_tiles", unexpected)
                scoped.setattr(remote_scroll, "_displacement", unexpected)
            parts = _motion(new, old, history)
        assert parts and not history.panes and history.shifts == recent
        assert _replay(old, parts).tobytes() == new.tobytes()
        old = new


@pytest.mark.parametrize("dy", [-19, 21])
def test_false_recent_shift_falls_back_and_repairs_unsampled_pixels(monkeypatch, dy):
    from chimera_tp.platform import linux_video_stream

    w, h = 481, 317
    prior = Image.frombytes("RGB", (w, h), random.Random(234).randbytes(w*h*3))
    new = Image.new("RGB", prior.size, (194, 34, 8))
    new.paste(prior, (0, dy))
    new.putpixel((0, 104), (0, 227, 144))
    new.putpixel((w-1, 232), (150, 201, 166))
    history = remote_scroll.MotionHistory()
    history.shifts = (-dy,)
    wrong = []
    original = linux_video_stream.scroll_tiles

    def trace(*args, **kwargs):
        wrong.append(kwargs.get("hint", 0))
        return original(*args, **kwargs)

    monkeypatch.setattr(linux_video_stream, "scroll_hint", lambda *args: -dy)
    monkeypatch.setattr(linux_video_stream, "scroll_tiles", trace)
    parts = _motion(new, prior, history)
    assert wrong == [-dy, 0]
    assert parts and history.shifts[0] == dy and not history.panes
    assert _replay(prior, parts).tobytes() == new.tobytes()
    assert _motion(new, prior, history, budget=31) is None
    assert not history.shifts and not history.panes


def test_scroll_hint_rejects_unchanged_ambiguous_short_and_out_of_bounds_samples():
    w, h = 481, 317
    pitch = w * 4 + 12
    previous = random.Random(891).randbytes(h*pitch)
    now = previous[8*pitch:] + bytes(8*pitch)
    assert remote_scroll.scroll_hint(now, previous, w, h, pitch, (-8, 7, 9)) == -8
    for shifts in [(), (7, 9, 11, -8), (50000, -h), (0,), (-8, -8)]:
        assert not remote_scroll.scroll_hint(now, previous, w, h, pitch, shifts)
    assert not remote_scroll.scroll_hint(now, now, w, h, pitch, (-8,))
    assert not remote_scroll.scroll_hint(now[:-1], previous, w, h, pitch, (-8,))
    assert not remote_scroll.scroll_hint(now, previous, w, h, w*4-1, (-8,))
    assert not remote_scroll.scroll_plan(now, previous, w, h, pitch, hint=-h)


def test_vertical_hint_does_not_survive_pan_scene_or_move_between_viewers():
    w, h = 481, 317
    rng = random.Random(404)
    old = Image.frombytes("RGB", (w, h), rng.randbytes(w*h*3))
    new = Image.new("RGB", old.size, (13, 26, 39))
    new.paste(old, (-12, 0))
    history = remote_scroll.MotionHistory()
    history.shifts = (11, -22)
    parts = _motion(new, old, history)
    assert parts and not history.panes and not history.shifts
    assert _replay(old, parts).tobytes() == new.tobytes()
    history.shifts = (33,)
    assert not remote_scroll.MotionHistory().shifts
    unrelated = Image.frombytes("RGB", old.size, rng.randbytes(w*h*3))
    assert _motion(unrelated, new, history) is None
    assert not history.shifts and not history.panes
