"""Small, byte-verified lossless updates for desktop video streams.

A blinking caret, selection or character edit often changes only a few rows
and columns. Bound both search and output costs. If a safe partition cannot be
proved the caller sends the normal full video frame.
"""
from __future__ import annotations

from functools import lru_cache
import os
import struct
import sys
from typing import NamedTuple
import zlib

from .remote_tiles import Rect, Tile


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


_IDAT_SEED = zlib.crc32(b"IDAT")
_IEND = _chunk(b"IEND", b"")


@lru_cache(maxsize=1)
def _deflate_library():
    """Resolve the optional system library on first use in a Linux video worker."""
    import ctypes

    try:
        lib = ctypes.CDLL("libdeflate.so.0")
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        lib.libdeflate_alloc_compressor.argtypes = [ctypes.c_int]
        lib.libdeflate_alloc_compressor.restype = ptr
        lib.libdeflate_free_compressor.argtypes = [ptr]
        lib.libdeflate_free_compressor.restype = None
        lib.libdeflate_zlib_compress.argtypes = [ptr, ptr, size, ptr, size]
        lib.libdeflate_zlib_compress.restype = size
    except (OSError, AttributeError):
        return None
    return lib


def _compress_png(
    scan: bytearray, *, limit: int | None = None, idle_level: int | None = None,
) -> bytes:
    """When an explicit budget is set, empty bytes indicate an oversized stream."""
    if limit is not None and limit <= 0:
        return b""
    # A tiny edit is cheaper through Python's zlib. For larger strips and
    # whole desktops only keep a scratch buffer up to the wire size budget.
    if (len(scan) >= 24576 and sys.platform.startswith("linux")
            and os.getenv("CHIMERA_PNG_NATIVE") != "0"):
        lib = _deflate_library()
        if lib is not None:
            import ctypes

            # Spend more search time only when the image has stopped and
            # fitting a single packet avoids many separately acknowledged strips.
            handle = lib.libdeflate_alloc_compressor(idle_level or 1)
            if handle:
                try:
                    src = (ctypes.c_ubyte * len(scan)).from_buffer(scan)
                    capacity = 640 * 1024 if limit is None else limit
                    out = ctypes.create_string_buffer(min(capacity, len(scan) + 1024))
                    size = lib.libdeflate_zlib_compress(handle, src, len(scan), out, len(out))
                    if 0 < size <= len(out):
                        return out[:size]
                    if idle_level is not None:
                        # Don't run a second full-frame encoder on an image
                        # that exceeded the budget. The caller can send strips.
                        return b""
                finally:
                    lib.libdeflate_free_compressor(handle)
    # A system without libdeflate, allocation failure or an oversized
    # result must preserve the same PNG and final byte-budget checks.
    if limit is None:
        return zlib.compress(scan, 1)
    # Large photo zooms can be over 12 MiB before compression. Stop at the
    # transport budget instead of compressing the whole image and discarding it.
    codec = zlib.compressobj(1)
    output = bytearray()
    with memoryview(scan) as view:
        for start in range(0, len(view), 65536):
            output.extend(codec.compress(view[start:start + 65536]))
            if len(output) > limit:
                return b""
    output.extend(codec.flush())
    return bytes(output) if len(output) <= limit else b""


def small_png(current: bytes, pitch: int, rect: Rect) -> bytes:
    """Encode packed BGRX as truecolor PNG. Never expose the unused X byte."""
    return _encode(current, pitch, rect, 65536)


def column_png(
    current: bytes, pitch: int, bounds: Rect, tile_budget: int,
) -> list[Tile] | None:
    """Keep consecutive lines of repeated glyphs inside the DEFLATE window.

    The caller subtracts the packet envelope and any earlier commands.
    Discard all columns on failure. A gap could otherwise leave stale pixels
    visible after a scroll, decoder switch or resolution change.
    """
    x, y, width, height = bounds
    if min(x, y) < 0 or min(width, height) <= 0 or width * height > 2_500_000:
        raise ValueError("invalid column bounds")
    count = min(8, (width + 191) // 192) if height >= 48 else 1
    remaining = tile_budget - 12 * count
    result = []
    for index in range(count):
        left = width * index // count
        right = width * (index + 1) // count
        rect = (x + left, y, right - left, height)
        if remaining <= 57:
            return None
        scan = _scanlines(current, pitch, rect, 2_500_000)
        png = _make_png(scan, rect[2], height, limit=remaining, idle_level=1)
        if not png or len(png) > remaining:
            return None
        remaining -= len(png)
        result.append((*rect, png))
    return result


def desktop_png(
    current: bytes, width: int, height: int, kbps: int, *, scene: bool = False, idle: bool = False,
    columns: bool = False, prefer_video: bool = False,
) -> list[Tile] | None:
    """Start a low-entropy desktop in native pixels, without booting FFmpeg.

    Skip the attempt if a stratified sample predicts high entropy. The final
    encoded size is always checked, even if the sample was unrepresentative.
    """
    pixels = width * height
    if (min(width, height) < 16 or pixels > 2_500_000 or len(current) != pixels * 4
            or kbps < 4000):
        return None
    budget = min(640 * 1024, kbps * 44)
    stride = width * 4
    count = min(24, height)
    sample = b"".join(current[y * stride:(y + 1) * stride]
                      for y in (i * height // count for i in range(count)))
    estimate = len(zlib.compress(sample, 1)) * height // count
    # Do not spend a full encode plus a large network burst on the first
    # frame of complex motion. Flat application backgrounds and simple
    # pans are much cheaper than detailed, continuously resampled imagery.
    if scene and estimate > pixels // 8:
        flat_rows = 0
        for offset in range(0, len(sample), stride):
            row = sample[offset:offset + stride]
            if row.count(row[:4] * 8) * 8 > width // 2:
                flat_rows += 1
        if flat_rows < count // 2:
            return None
    if columns and width >= 768 and height >= 128 and pixels // 8 <= estimate <= min(pixels, budget * 4):
        # Prefer a single bitmap for gradients, sparse desktops and photos.
        # Text windows have both long flat runs and densely populated lines.
        backgrounds: dict[bytes, int] = {}
        for offset in range(0, len(sample), stride):
            row = sample[offset:offset + stride]
            for i in (0, (width // 2) * 4, stride - 4):
                color = row[i:i + 4]
                if row.count(color * 8) * 8 >= width // 2:
                    backgrounds[color] = backgrounds.get(color, 0) + 1
                    break
        dominant = max(backgrounds.values(), default=0)
        if sum(backgrounds.values()) >= count // 2 and dominant >= count // 4:
            limit = min(256 * 1024, kbps * 22, budget) if idle else budget
            return column_png(current, stride, (0, 0, width, height), limit - 22)
        # Full-screen gradients can look flat along every individual row.
        # Without a recurring background, an expensive PNG risks delaying
        # the following IDR by a second full encode and an ACK. On small
        # CPUs cap this speculative work at 1/6 byte per pixel and 176 ms
        # of nominal throughput. Opening, Code and idle repair stay exact.
        if (prefer_video and scene and not idle and dominant < count // 4
                and estimate > min(pixels // 6, kbps * 22)):
            return None
    if estimate > budget * 2:
        return None
    rect = (0, 0, width, height)
    if idle:
        limit = min(256 * 1024, kbps * 22, budget - 34)
        scan = _scanlines(current, stride, rect, 2_500_000)
        # A flat desktop usually fits at the fastest level. Reuse the
        # admission sample to reserve the longer search for borderline cases.
        level = 4 if estimate > limit else 1
        png = _make_png(scan, width, height, limit=limit, idle_level=level)
    else:
        png = _encode(current, stride, rect, 2_500_000)
    return [(*rect, png)] if png and 34 + len(png) <= budget else None


def _encode(current: bytes, pitch: int, rect: Rect, max_area: int) -> bytes:
    scan = _scanlines(current, pitch, rect, max_area)
    return _make_png(scan, rect[2], rect[3])


def _scanlines(current: bytes, pitch: int, rect: Rect, max_area: int) -> bytearray:
    x, y, width, height = rect
    if (min(x, y) < 0 or min(width, height) < 1 or (x + width) * 4 > pitch
            or len(current) < (y + height) * pitch or width * height > max_area):
        raise ValueError("invalid small rectangle")
    # Native packing also wins on tall narrow edits, where slicing every
    # scanline costs more than the conversion. Short lines stay in Python.
    row_bytes = 1 + 3 * width
    scan = bytearray(row_bytes * height)
    packed = False
    if (len(scan) >= 8192 or (height >= 20 and width >= 8)) and sys.platform.startswith("linux"):
        from .linux_pipewire import pack_rgb

        packed = pack_rgb(current, pitch, rect, scan, predict=width * height >= 32_768 and height >= 20)
        if not packed:
            # A failed native attempt may already have marked some rows Up.
            scan[::row_bytes] = bytes(height)
    if not packed:
        for row, start in enumerate(range(y * pitch + x * 4, (y + height) * pitch, pitch)):
            source = current[start:start + width * 4]
            begin = row * row_bytes + 1
            end = (row + 1) * row_bytes
            scan[begin:end:3] = source[2::4]
            scan[begin + 1:end:3] = source[1::4]
            scan[begin + 2:end:3] = source[::4]
    return scan


def _make_png(
    scan: bytearray, width: int, height: int, *, limit: int | None = None, idle_level: int | None = None,
) -> bytes:
    # One IHDR, one IDAT and one IEND add 57 bytes including the signature.
    payload = _compress_png(scan, limit=limit - 57 if limit is not None else None, idle_level=idle_level)
    if not payload:
        return b""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # IDAT is the only large chunk. Feed its tag to CRC separately and
    # allocate the final contiguous packet once, including for large zooms.
    checksum = struct.pack(">I", zlib.crc32(payload, _IDAT_SEED))
    return b"".join((
        b"\x89PNG\r\n\x1a\n", _chunk(b"IHDR", ihdr),
        struct.pack(">I4s", len(payload), b"IDAT"), payload, checksum, _IEND,
    ))


def _changed_bounds(new: bytes, old: memoryview, size: int, stride: int,
                    start: int = 0, previous_start: int | None = None) -> tuple[int, int]:
    """Tight half-open bounds for a known nonempty change in fixed-size units."""
    base = start if previous_start is None else previous_start
    lo, hi = 0, size
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if new.startswith(old[base + lo * stride:base + mid * stride], start + lo * stride):
            lo = mid
        else:
            hi = mid
    first = lo
    hi = size
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if new.startswith(old[base + mid * stride:base + hi * stride], start + mid * stride):
            hi = mid
        else:
            lo = mid
    return first, hi


class FrameBand(NamedTuple):
    """One immutable replacement inside an owned screen. Never chain frames."""

    base: bytes
    offset: int
    rows: bytes

    def __bytes__(self) -> bytes:
        view = memoryview(self.base)
        return b"".join((view[:self.offset], self.rows, view[self.offset + len(self.rows):]))

    def patches(self, previous: bytes | FrameBand, width: int) -> list[Tile] | None:
        pitch = width * 4
        if previous is self.base:
            # The band and its parent are both owned immutable bytes. Comparing
            # through this view avoids copying up to 160 full-width rows.
            before = memoryview(self.base)[self.offset:self.offset + len(self.rows)]
        elif (isinstance(previous, FrameBand) and previous.base is self.base
              and previous.offset == self.offset and len(previous.rows) == len(self.rows)):
            before = previous.rows
        else:
            return None
        delta = sparse_tiles(self.rows, before, width, len(self.rows) // pitch)
        if not delta:
            return None
        top = self.offset // pitch
        return [(x, top + y, w, h, png) for x, y, w, h, png in delta]


def packed_crop(current: bytes | FrameBand, pitch: int, rect: Rect) -> bytes:
    """Copy only requested rows. A FrameBand replaces complete rows in its base."""
    x, y, width, height = rect
    band = current if isinstance(current, FrameBand) else None
    base = band.base if band is not None else current
    if (min(x, y) < 0 or min(width, height) < 1 or (x + width) * 4 > pitch
            or (y + height) * pitch > len(base) or width * height > 2560 * 1600):
        raise ValueError("invalid zoom region")
    if band is None and x == y == 0 and width * 4 == pitch and height * pitch == len(base):
        return base
    source = memoryview(base)
    start = stop = 0
    if band is not None:
        start = band.offset
        stop = start + len(band.rows)
        if not 0 <= start < stop <= len(base) or start % pitch or stop % pitch:
            raise ValueError("invalid zoom band")
        changes = memoryview(band.rows)
    lines = []
    for row in range(y * pitch, (y + height) * pitch, pitch):
        a = row + x * 4
        b = a + width * 4
        if start <= row < stop:
            lines.append(changes[a - start:b - start])
        else:
            lines.append(source[a:b])
    return b"".join(lines)


def zoom_png(
    current: bytes | FrameBand, pitch: int, rect: Rect, geometry: bytes, previous: int | None,
    *, max_bytes: int | None = None,
) -> tuple[bytes | None, int]:
    """Bind duplicate suppression to visible channels, position and size."""
    import hashlib

    if isinstance(current, FrameBand):
        current = packed_crop(current, pitch, rect)
        pitch = rect[2] * 4
        rect = (0, 0, rect[2], rect[3])
    scan = _scanlines(current, pitch, rect, 2560 * 1600)
    digest = hashlib.sha256(geometry)
    digest.update(scan)
    value = int.from_bytes(digest.digest(), "big")
    if previous == value:
        return None, value
    return _make_png(scan, rect[2], rect[3], limit=max_bytes), value


def capture_band(
    current: memoryview, previous: bytes | FrameBand, width: int, height: int,
) -> bytes | FrameBand | None:
    """Inspect borrowed packed pixels. Return only owned bytes or a full-copy request.

    Verify every byte outside the edit, including partial rows at the bottom.
    Never keep the PipeWire buffer across a release, or compress while locked.
    """
    pitch = width * 4
    base = previous.base if isinstance(previous, FrameBand) else previous
    if (not isinstance(base, bytes) or width <= 0 or height <= 160
            or not current.c_contiguous or current.ndim != 1 or current.itemsize != 1
            or len(current) != len(base) or len(base) != pitch * height):
        return None
    if isinstance(previous, FrameBand):
        start = previous.offset
        end = start + len(previous.rows)
        if (not 0 <= start < end <= len(base) or start % pitch or end % pitch
                or not base.startswith(current[:start])
                or not base.startswith(current[end:], end)):
            return None
        if previous.rows.startswith(current[start:end]):
            return previous
    else:
        # Reject widespread motion before walking the whole surface.
        if _distant_changes(base, current, height, pitch):
            return None
        first, last = _changed_bounds(base, current, height, pitch)
        if last - first > 160:
            return None
        # A small margin absorbs glyphs extending above and below the line.
        margin = min(8, (160 - last + first) // 2)
        start = max(0, first - margin) * pitch
        end = min(height, last + margin) * pitch
        if base.startswith(current[start:end], start):
            return previous
    return FrameBand(base, start, bytes(current[start:end]))


def _distant_changes(new: bytes, old: memoryview, height: int, stride: int) -> bool:
    return height > 160 and any(
        not new.startswith(old[y * stride:(y + 1) * stride], y * stride)
        and not new.startswith(old[(y + 160) * stride:(y + 161) * stride], (y + 160) * stride)
        for y in (0, (height - 161) // 2, height - 161)
    )


def sparse_regions(current: bytes, previous: bytes | memoryview, width: int, height: int) -> list[Rect] | None:
    """Separate distant horizontal bands without omitting an odd row or a one-pixel change."""
    stride = width * 4
    if (min(width, height) < 1 or len(current) != stride * height
            or len(previous) != len(current) or current is previous
            or isinstance(previous, memoryview) and (
                not previous.c_contiguous or previous.ndim != 1 or previous.itemsize != 1
            )
            or current.startswith(previous)):
        return None
    old = memoryview(previous)
    # Most motion changes two distant scanlines. Reject it using tiny probes
    # before scanning a full image or allocating an RGB surface.
    if _distant_changes(current, old, height, stride):
        return None
    top, bottom = _changed_bounds(current, old, height, stride)
    if bottom - top > 160:
        return None
    groups: list[Rect] = []
    for y in range(top, bottom):
        start = y * stride
        if current.startswith(old[start:start + stride], start):
            continue
        if groups:
            x, t, w, h = groups[-1]
            # Reuse an already proven width for subsequent rows in a glyph.
            if (y <= t + h + 2
                    and current.startswith(old[start:start + x * 4], start)
                    and current.startswith(old[start + (x + w) * 4:start + stride], start + (x + w) * 4)):
                groups[-1] = (x, t, w, y + 1 - t)
                continue
        left, right = _changed_bounds(current, old, width, 4, start)
        if groups:
            x, t, w, h = groups[-1]
            merged = max(x + w, right) - min(x, left)
            if y <= t + h + 2 and merged <= max(96, 2 * max(w, right - left)):
                groups[-1] = (min(x, left), t, merged, y + 1 - t)
                continue
        if len(groups) == 6:
            return None
        groups.append((left, y, right - left, 1))
    if not groups or sum(w * h for _, _, w, h in groups) > 48000:
        return None
    return groups


def sparse_tiles(current: bytes, previous: bytes | memoryview, width: int, height: int) -> list[Tile] | None:
    rects = sparse_regions(current, previous, width, height)
    if not rects:
        return None
    result = []
    budget = 16384
    for rect in rects:
        png = small_png(current, width * 4, rect)
        budget -= 12 + len(png)
        if budget < 0:
            return None
        result.append((*rect, png))
    return result


def motion_hint(current: bytes, old: memoryview, height: int, pitch: int, start: int,
                span: int, step: int, threshold: int) -> int | None:
    """A completed negative vote is zero. None requires the reference search."""
    if sys.platform.startswith("linux") and old.nbytes == len(old.obj) and old.c_contiguous:
        from .linux_pipewire import row_shift

        return row_shift(current, old.obj, height, pitch, start, span, step, threshold)
    return None


def mismatched_rows(current: bytes, old: memoryview, pitch: int, dest: int,
                    source: int, width: int, rows: int):
    """Enumerate every row needing repair and optional tight horizontal bounds.

    Offsets are bytes, width is pixels. Unaccelerated clients keep their
    existing rectangle grouping and can reuse the previous row's bounds.
    """
    if sys.platform.startswith("linux") and old.nbytes == len(old.obj) and old.c_contiguous:
        from .linux_pipewire import changed_spans

        spans = changed_spans(current, old.obj, pitch, dest, source, width, rows)
        if spans is not None:
            for row, left, right in spans:
                yield row, (left, right)
            return
    span = width * 4
    for row in range(rows):
        start = source + row * pitch
        if not current.startswith(old[start:start + span], dest + row * pitch):
            yield row, None
