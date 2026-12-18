"""Verify horizontal CopyRect updates with independently moving overlays.

Only a negotiated desktop stream can use this optimization. Sparse anchors
suggest a single translation. The verifier covers the complete destination
by comparing every overlapping row and repainting all changed spans, plus
the uncovered side. An uncertain proposal falls back to regular video.
"""
from __future__ import annotations

from collections import Counter
import struct

from .remote_damage import _changed_bounds, mismatched_rows, small_png
from .remote_tiles import Rect, Tile


def _motion(current: bytes, previous: bytes, width: int, height: int) -> int:
    pitch = width * 4
    radius = min(width // 6, 65536 // height)
    span = 48 * 4
    votes: Counter[int] = Counter()
    for row in range(19):
        y = (row * 2 + 1) * height // 38
        base = y * pitch
        # Find a non-uniform anchor with just one possible origin in the
        # search radius. Flat areas and repeated UI patterns do not vote.
        for col in range(4):
            x = width // 6 + (row * 71 + col * width // 6) % (width * 2 // 3 - 48)
            start = base + x * 4
            sample = current[start:start + span]
            if sample == sample[:4] * 48 or previous.startswith(sample, start):
                continue
            lo = max(base, start - radius * 4)
            hi = min(base + pitch, start + radius * 4 + span)
            match = previous.find(sample, lo, hi)
            if match < 0 or (start - match) % 4 or previous.find(sample, match + 1, hi) >= 0:
                continue
            shift = (start - match) // 4
            votes[shift] += 1
            if votes[shift] >= 3:
                return shift
            break
    return 0


def _overlays(
    current: bytes, old: memoryview, width: int, height: int, shift: int,
) -> list[Rect] | None:
    pitch = width * 4
    visible = width - abs(shift)
    left = max(0, shift)
    origin = max(0, -shift)
    allowance = min(96000, width * height // 8)
    repairs = _column_repairs(current, old, pitch, height, left, origin, visible, allowance)
    if repairs is not None:
        return repairs

    # A fixed sidebar and a changing object on the other edge may share
    # scanlines. A single bounding span would repaint the entire gap and
    # unnecessarily open the codec. Retry just once with two adjacent
    # columns. Both read the same old image and share the original budget.
    split = visible // 2
    first = _column_repairs(current, old, pitch, height, left, origin, split, allowance)
    if first is None:
        return None
    remaining = allowance - sum(w * h for _, _, w, h in first)
    second = _column_repairs(
        current, old, pitch, height, left + split, origin + split, visible - split, remaining,
    )
    if second is None or len(first) + len(second) > 6:
        return None
    return first + second


def _column_repairs(
    current: bytes, old: memoryview, pitch: int, height: int,
    left: int, origin: int, visible: int, allowance: int,
) -> list[Rect] | None:
    """Verify every row inside one slice of the translated destination."""
    used = 0
    repairs: list[Rect] = []
    changes = mismatched_rows(current, old, pitch, left * 4, origin * 4, visible, height)
    for y, bounds in changes:
        dst = y * pitch + left * 4
        src = y * pitch + origin * 4
        if repairs:
            x, t, w, h = repairs[-1]
            a = (x - left) * 4
            b = a + w * 4
            if y == t + h and w * (h + 1) <= 65536 and (
                (bounds is not None and x <= left + bounds[0] and left + bounds[1] <= x + w)
                or (bounds is None and current.startswith(old[src:src + a], dst)
                    and current.startswith(old[src + b:src + visible * 4], dst + b))
            ):
                repairs[-1] = x, t, w, h + 1
                used += w
                if used > allowance:
                    return None
                continue

        start, end = bounds or _changed_bounds(current, old, visible, 4, dst, src)
        lo, hi = left + start, left + end
        if repairs:
            x, t, w, h = repairs[-1]
            merged = max(x + w, hi) - min(x, lo)
            area = merged * (y - t + 1)
            if (y <= t + h + 2 and area <= 65536
                    and merged <= max(64, 2 * max(hi - lo, w))):
                repairs[-1] = min(x, lo), t, merged, y - t + 1
                used += area - w * h
                if used > allowance:
                    return None
                continue
        used += hi - lo
        if used > allowance or len(repairs) >= 6:
            return None
        repairs.append((lo, y, hi - lo, 1))
    return repairs


def pan_tiles(
    current: bytes, previous: bytes, width: int, height: int, *, max_bytes: int,
) -> list[Tile] | None:
    """Return a horizontal copy and exact PNGs, including a moving overlay."""
    if (width < 192 or height < 96 or width * height > 2_500_000
            or len(current) != width * height * 4 or len(previous) != len(current)
            or max_bytes < 128):
        return None
    shift = _motion(current, previous, width, height)
    if not shift or abs(shift) > min(width // 6, 65536 // height):
        return None
    extra = _overlays(current, memoryview(previous), width, height, shift)
    if extra is None:
        return None
    visible = width - abs(shift)
    copy = (max(0, shift), 0, visible, height, struct.pack(">HH", max(0, -shift), 0))
    result = [copy]
    remaining = max_bytes - 38
    side = (0 if shift > 0 else visible, 0, abs(shift), height)
    for rect in [side, *extra]:
        png = small_png(current, width * 4, rect)
        remaining -= 12 + len(png)
        if remaining < 0:
            return None
        result.append((*rect, png))
    return result
