"""Byte-exact tile coverage and stream lifecycle without using a real desktop."""
import builtins
import random
import threading
from types import SimpleNamespace

import pytest

from chimera_tp.platform import dxgi_stream as ds


@pytest.mark.parametrize("w,h,pad", [(1, 1, 0), (13, 9, 4), (65, 37, 12),
                                     (1365, 767, 0), (1920, 1080, 16)])
def test_dirty_tiles_cover_every_changed_pixel_and_ignore_padding(w, h, pad):
    pitch = 4 * w + pad
    old = bytes(h * pitch)
    assert not ds._tile_dirty_rects(old, old, w, h, pitch)
    rng = random.Random(246)
    cases = [[(0, 0)], [(w - 1, h - 1)], [(w // 2, h // 2)]]
    if w > 1 and h > 1:
        cases.append([(1, 1)])
    cases += [[(rng.randrange(w), rng.randrange(h)) for _ in range(n)] for n in (2, 6, 23, 81)]
    for case in cases:
        data = bytearray(old)
        for x, y in case:
            data[y * pitch + x * 4] = 11
        rects = ds._tile_dirty_rects(bytes(data), old, w, h, pitch)
        assert 1 <= len(rects) <= 10
        assert all(x >= 0 and y >= 0 and x + rw <= w and y + rh <= h for x, y, rw, rh in rects)
        for u, v in case:
            assert any(x <= u < x + rw and y <= v < y + rh for x, y, rw, rh in rects)
    if pad:
        data = bytearray(old)
        for y in range(h):
            data[y * pitch + 4 * w] = 123
        assert not ds._tile_dirty_rects(bytes(data), old, w, h, pitch)


def test_frame_size_mismatch_cannot_reuse_tiles():
    with pytest.raises(ValueError):
        ds._tile_dirty_rects(b"a" * 7, b"b" * 7, 2, 1, 7)
    with pytest.raises(ValueError):
        ds._tile_dirty_rects(b"a" * 7, b"b" * 8, 2, 1, 8)


def test_generated_stream_requires_no_numpy_and_skips_decode_of_idle_frames(monkeypatch):
    image = pytest.importorskip("PIL.Image")
    w, h = 481, 269
    pitch = w * 4 + 12
    still = bytes(pitch * h)
    changed = bytearray(still)
    changed[pitch * (h - 1) + (w - 1) * 4] = 100
    frames = iter([still, still, bytes(changed)])
    closed = []
    decoded = []
    imports = []

    class Capture:
        def __init__(self, *args):
            pass

        def grab(self, timeout_ms):
            return next(frames), pitch, []

        def close(self):
            closed.append(True)

    original = builtins.__import__
    decode = image.frombytes

    def track(name, *args, **kwargs):
        if name == "numpy":
            imports.append(name)
        return original(name, *args, **kwargs)

    def count(*args, **kwargs):
        decoded.append(1)
        return decode(*args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", track)
    monkeypatch.setattr(image, "frombytes", count)
    monkeypatch.setattr(ds, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(ds, "_DxgiCapturer", Capture)
    monkeypatch.setattr(ds.rc, "_resolve_monitor_rect", lambda _: (0, 0, w, h, 1), raising=False)
    monkeypatch.setattr(ds.rc, "_win_get_cursor_pos", lambda: (0, 0), raising=False)
    stream = ds.stream_phantom_frames({"monitor": 1, "fps": 60}, threading.Event(), {"ack_seq": 0})
    try:
        first = next(stream)
        second = next(stream)
        assert first[0] == second[0] == 0x54
        assert len(first) > len(second) > 32
        assert len(decoded) == 2
        assert not imports
    finally:
        stream.close()
    assert closed == [True]
