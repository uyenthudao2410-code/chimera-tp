"""Two independently scrolling areas in a single desktop capture.

Candidate motions and a divider are estimated from samples. Each pixel outside
the lossless repair rectangles is checked against its actual copy source. The
two source/destination pairs occupy disjoint columns so in-place replay is safe.
"""
from __future__ import annotations

from collections import Counter
import struct
import zlib

from .remote_damage import _changed_bounds, mismatched_rows, motion_hint, small_png
from .remote_tiles import Rect, Tile


def _vote(new: bytes, old: memoryview, h: int, pitch: int, x: int, length: int) -> int | None:
    start = x * 4
    span = length * 4
    positions = range(start, h * pitch, pitch * max(1, h // 16))
    if sum(not new.startswith(old[p:p + span], p) for p in positions) < 3:
        return 0
    hint = motion_hint(new, old, h, pitch, start, span, 5, max(4, h // 125))
    if hint is not None:
        # Zero above is reserved for a stationary pane. Changed rows
        # with insufficient support must decline the whole copy.
        return hint or None
    rows = {}
    for y, p in enumerate(range(start, h * pitch, pitch)):
        key = zlib.crc32(old[p:p + span])
        rows[key] = -1 if key in rows else y
    votes: Counter[int] = Counter()
    view = memoryview(new)
    for y in range(0, h, 5):
        p = y * pitch + start
        other = rows.get(zlib.crc32(view[p:p + span]), -1)
        if other >= 0 and 0 < abs(y - other) <= h // 5:
            votes[y - other] += 1
    if votes:
        value, matches = votes.most_common(1)[0]
        if matches >= max(4, h // 125):
            return value
    return None


def _divider(new: bytes, old: memoryview, w: int, h: int, pitch: int, a: int, b: int) -> int | None:
    first, end = max(0, a, b), min(h, h + a, h + b)
    low, high = [], []
    for y in range(first, end, max(1, (end - first) // 19)):
        p = y * pitch
        for shift, marks, index in ((a, high, 0), (b, low, 1)):
            q = (y - shift) * pitch
            if not new.startswith(old[q:q + w * 4], p):
                marks.append(_changed_bounds(new, old, w, 4, p, q)[index])
    if min(len(low), len(high)) < 3:
        return None
    # Sticky controls can disagree with either motion. Discard outlying
    # samples and verify both panes exhaustively before accepting the hint.
    # A fixed header, footer and floating toolbar together may cover nearly
    # a third of the sampled rows. The inner terciles remain stable there.
    left = sorted(low)[-1 - len(low) // 3]
    right = sorted(high)[len(high) // 3]
    if left > right + 24:
        return None
    return max(w // 6, min(w * 5 // 6, (left + right) // 2))


def _verify(new: bytes, old: memoryview, x: int, width: int, h: int, pitch: int, shift: int,
            copies: list[Tile], repairs: list[Rect], limit: int) -> bool:
    span = width * 4
    start = x * 4
    first, end = 0, h
    while first < end:
        p = first * pitch + start
        if not new.startswith(old[p:p + span], p):
            break
        first += 1
    while first < end:
        p = (end - 1) * pitch + start
        if not new.startswith(old[p:p + span], p):
            break
        end -= 1
    if first == end:
        return True
    amount = abs(shift)
    dest = first + max(0, shift)
    rows = end - first - amount
    if shift:
        if rows < h // 3 or amount * width > limit:
            return False
        copies.append((x, dest, width, rows, struct.pack(">HH", x, dest - shift)))
        repairs.append((x, first if shift > 0 else end - amount, width, amount))
    before = len(repairs)
    area = 0
    begin = dest * pitch + start
    changes = mismatched_rows(new, old, pitch, begin, begin - shift * pitch, width, rows)
    for relative, bounds in changes:
        y = dest + relative
        p = y * pitch + start
        q = p - shift * pitch
        if len(repairs) > before:
            rx, ry, rw, rh = repairs[-1]
            left_offset = (rx - x) * 4
            right_offset = left_offset + rw * 4
            if ry + rh == y and (
                (bounds is not None and rx <= x + bounds[0] and x + bounds[1] <= rx + rw)
                or (bounds is None and new.startswith(old[q:q + left_offset], p)
                    and new.startswith(old[q + right_offset:q + span], p + right_offset))
            ):
                repairs[-1] = (rx, ry, rw, rh + 1)
                area += rw
                if area > limit:
                    return False
                continue
        left, right = bounds or _changed_bounds(new, old, width, 4, p, q)
        if len(repairs) > before:
            rx, ry, rw, rh = repairs[-1]
            lo, hi = min(rx, x + left), max(rx + rw, x + right)
            if ry + rh == y and (hi - lo) <= max(64, 2 * max(rw, right - left)):
                repairs[-1] = (lo, ry, hi - lo, rh + 1)
                area += (hi - lo) * (rh + 1) - rw * rh
                if area > limit:
                    return False
                continue
        if len(repairs) >= 14:
            return False
        repairs.append((x + left, y, right - left, 1))
        area += right - left
        if area > limit:
            return False
    return True


def pane_tiles(current: bytes, previous: bytes, width: int, height: int, pitch: int,
               *, max_bytes: int = 65536) -> list[Tile] | None:
    if (width < 384 or height < 144 or width * height > 2_500_000 or pitch < width * 4
            or len(current) != height * pitch or len(previous) != len(current)):
        return None
    old = memoryview(previous)
    span = width // 6
    a = _vote(current, old, height, pitch, width // 14, span)
    if a is None:
        return None
    b = _vote(current, old, height, pitch, width * 4 // 7, span)
    if b is None or a == b:
        return None
    split = _divider(current, old, width, height, pitch, a, b)
    if split is None:
        return None
    copies: list[Tile] = []
    repairs: list[Rect] = []
    limit = min(200000, width * height // 5)
    for x, w, shift in ((0, split, a), (split, width - split, b)):
        if not _verify(current, old, x, w, height, pitch, shift, copies, repairs, limit):
            return None
    if (not copies or not repairs or sum(w * h for _, _, w, h in repairs) > limit
            or any(w * h > 65536 for _, _, w, h in repairs)):
        return None
    result = copies.copy()
    size = 22 + 16 * len(copies)
    for rect in repairs:
        png = small_png(current, pitch, rect)
        size += 12 + len(png)
        if size > max_bytes:
            return None
        result.append((*rect, png))
    return result
