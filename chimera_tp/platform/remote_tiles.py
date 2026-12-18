"""Shared tile encoding for Windows and Linux desktop streams."""
from __future__ import annotations

import io
import struct
from typing import Any, Callable, Iterator

Rect = tuple[int, int, int, int]
Tile = tuple[int, int, int, int, bytes]

# The Linux worker pipe accepts 6 MiB including header. Bound the raw area
# *before* encoding a strip so e.g. a noisy UHD screen cannot sever the pipe.
MAX_PACKET = 6 * 1024 * 1024
STRIP_PIXELS = 1_400_000
FULL = 0x01
SHARP = 0x02
PNG = 0x04
MORE = 0x08
CONTINUATION = 0x10


def encode_tile_packet(
    *,
    seq: int,
    flags: int,
    full_w: int,
    full_h: int,
    mon_left: int,
    mon_top: int,
    mon_w: int,
    mon_h: int,
    cur_x: int,
    cur_y: int,
    mon_count: int,
    tiles: list[tuple[int, int, int, int, bytes]],
) -> bytes:
    """Pack PNG or JPEG dirty rectangles into a Phantom-Stream frame (magic 0x54)."""
    hdr = struct.pack(
        ">BBHHHhhHHhhBB",
        0x54,  # magic 'T'
        flags & 0xFF,
        seq & 0xFFFF,
        full_w & 0xFFFF,
        full_h & 0xFFFF,
        max(-32768, min(32767, mon_left)),
        max(-32768, min(32767, mon_top)),
        mon_w & 0xFFFF,
        mon_h & 0xFFFF,
        max(-32768, min(32767, cur_x)),
        max(-32768, min(32767, cur_y)),
        mon_count & 0xFF,
        len(tiles) & 0xFF,
    )
    parts = [hdr]
    for rx, ry, rw, rh, payload in tiles:
        parts.append(struct.pack(">HHHHI", rx & 0xFFFF, ry & 0xFFFF, rw & 0xFFFF, rh & 0xFFFF, len(payload)))
        parts.append(payload)
    return b"".join(parts)


def _strips(rects: list[Rect]) -> Iterator[Rect]:
    for x, y, w, h in rects:
        rows = max(1, STRIP_PIXELS // w)
        for first in range(y, y + h, rows):
            yield x, first, w, min(rows, y + h - first)


def tile_batches(
    image: Any, rects: list[Rect], *, flags: int, quality: int = 90, subsampling: int = 0,
) -> Iterator[tuple[int, list[Tile]]]:
    """Encode one update in order. Older viewers can independently blit each packet.

    FULL begins a complete repaint. MORE and CONTINUATION only annotate a split
    update for clients which report lossless state or count logical frames.
    """
    tiles: list[Tile] = []
    pixels = size = 0
    for x, y, w, h in _strips(rects):
        if tiles and (pixels + w * h > STRIP_PIXELS or len(tiles) >= 255):
            yield flags | MORE, tiles
            flags = (flags & ~FULL) | CONTINUATION
            tiles = []
            pixels = size = 0
        part = image if (x, y, w, h) == (0, 0, image.width, image.height) else image.crop((x, y, x + w, y + h))
        buffer = io.BytesIO()
        if flags & PNG:
            part.save(buffer, format="PNG", compress_level=1)
        else:
            part.save(buffer, format="JPEG", quality=quality, subsampling=subsampling)
        data = buffer.getvalue()
        del part, buffer
        if len(data) + 34 > MAX_PACKET:
            raise ValueError("tile exceeds frame limit")
        if tiles and size + len(data) + 34 > MAX_PACKET:
            yield flags | MORE, tiles
            flags = (flags & ~FULL) | CONTINUATION
            tiles = []
            pixels = size = 0
        tiles.append((x, y, w, h, data))
        pixels += w * h
        size += len(data) + 12
    if tiles:
        yield flags, tiles


def idle_bands(
    raw: bytes, w: int, h: int, *, latest: Callable[[], bytes] | None = None,
    fast_png: bool = False,
) -> Iterator[tuple[int, list[Tile]]]:
    """Yield native PNG strips lazily. Abort high-entropy photos and noisy video.

    At most one strip is outstanding. The caller checks the live source before
    requesting each next strip. Large changes preempt a repaint. A caller
    sending interleaved text edits can supply the updated source for future
    rows. Already delivered rows are patched by the viewer in the same order.
    """
    if w <= 0 or h <= 0 or w * h > 2_500_000 or len(raw) != w * h * 4:
        return
    if fast_png:
        from .remote_damage import small_png

    budget = 640 * 1024
    rows = max(1, 40_000 // w)
    stride = w * 4
    for y in range(0, h, rows):
        if y and latest is not None:
            raw = latest()
            if len(raw) != stride * h:
                return
        bottom = min(y + rows, h)
        # Desktop workers can use the same RGB packer as sparse edits.
        # Do not initialize Pillow just to encode a small idle strip.
        payload = small_png(raw, stride, (0, y, w, bottom - y)) if fast_png and w <= 65536 else None
        if payload is None or len(payload) > min(32 * 1024, budget - 34):
            # Adaptive libpng filters may still fit the remaining allowance.
            from PIL import Image

            strip = Image.frombytes("RGB", (w, bottom - y), raw[y * stride:bottom * stride], "raw", "BGRX", 0, 1)
            buf = io.BytesIO()
            strip.save(buf, format="PNG", compress_level=2)
            payload = buf.getvalue()
        budget -= len(payload) + 34
        if len(payload) > 32 * 1024 or budget < 0:
            return
        flags = PNG | SHARP | (FULL if not y else CONTINUATION)
        if bottom < h:
            flags |= MORE
        yield flags, [(0, y, w, bottom - y, payload)]
