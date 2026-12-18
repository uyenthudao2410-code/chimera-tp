"""Reconstruct opposite motion without assuming the divider or shift."""
from __future__ import annotations

import io
import random
import struct

import pytest

from chimera_tp.platform import remote_panes

Image = pytest.importorskip("PIL.Image")


def frames(split, a, b, pad):
    w, h = 786, 401
    before = Image.new("RGB", (w, h))
    rng = random.Random(4392)
    for y in range(h):
        before.paste((y % 256, 26 + y // 256, rng.randrange(81)), (0, y, split, y + 1))
        before.paste((rng.randrange(256), y % 256, 128 + y // 256), (split, y, w, y + 1))
    after = before.copy()
    for left, right, shift in [(0, split, a), (split, w, b)]:
        if shift:
            target, end = 20 + max(shift, 0), h - 23 + min(shift, 0)
            after.paste((1, 8, 19), (left, 20, right, h - 23))
            block = before.crop((left, target - shift, right, end - shift))
            after.paste(block, (left, target))
    after.paste((67, 11, 2), (65, 39, 156, 68))
    after.putpixel((w - 1, 189), (224, 91, 45))
    after.putpixel((split + 7, 235), (224, 91, 45))
    old = before.tobytes("raw", "BGRX")
    new = after.tobytes("raw", "BGRX")
    pitch = w * 4
    if pad:
        old = b"".join(old[p:p + pitch] + b"x" * pad for p in range(0, len(old), pitch))
        new = b"".join(new[p:p + pitch] + b"y" * pad for p in range(0, len(new), pitch))
    return before, after, (new, old, w, h, pitch + pad)


def replay(before, patches):
    output = before.copy()
    for x, y, w, h, data in patches:
        if len(data) == 4:
            sx, sy = struct.unpack(">HH", data)
            output.paste(output.crop((sx, sy, sx + w, sy + h)), (x, y))
        else:
            with Image.open(io.BytesIO(data)) as tile:
                assert tile.size == (w, h)
                output.paste(tile, (x, y))
    return output.tobytes()


@pytest.mark.parametrize("split", (265, 393, 440))
@pytest.mark.parametrize("a,b", ((-12, 19), (21, -7), (1, 5), (-1, -9), (10, 0), (0, -7)))
@pytest.mark.parametrize("pad", (0, 16))
def test_byte_exact_replay(split, a, b, pad):
    before, after, inputs = frames(split, a, b, pad)
    patches = remote_panes.pane_tiles(*inputs)
    assert patches and sum(len(p[4]) == 4 for p in patches) == int(bool(a)) + int(bool(b))
    assert replay(before, patches) == after.tobytes()
    assert remote_panes.pane_tiles(*inputs, max_bytes=1) is None


def test_bad_shape_and_hash_collision(monkeypatch):
    before, after, args = frames(342, -9, 11, 0)
    assert remote_panes.pane_tiles(args[0][:-1], *args[1:]) is None
    assert remote_panes.pane_tiles(*args[:-1], 5) is None
    # Exercise the CRC32 implementation even on hosts with the native
    # row index. Its independent hash does not call Python zlib.
    monkeypatch.setenv("CHIMERA_MOTION_NATIVE", "0")
    monkeypatch.setattr(remote_panes.zlib, "crc32", lambda _: 0)
    assert remote_panes.pane_tiles(*args) is None


def test_misleading_native_index_declines_or_repairs_every_byte(monkeypatch):
    before, after, args = frames(342, -9, 11, 16)
    monkeypatch.setattr(remote_panes, "motion_hint", lambda *a: 4 if a[4] < 900 else -21)
    patches = remote_panes.pane_tiles(*args)
    if patches:
        assert replay(before, patches) == after.tobytes()


def test_misleading_motion_votes_never_authorize_unverified_copies(monkeypatch):
    before, after, args = frames(384, -12, 15, 0)
    monkeypatch.setattr(remote_panes, "_divider", lambda *_: 500)
    patches = remote_panes.pane_tiles(*args)
    if patches:
        assert replay(before, patches) == after.tobytes()
    monkeypatch.setattr(remote_panes, "_vote", lambda *a: -1 if a[4] < 256 else 23)
    assert not remote_panes.pane_tiles(*args)
