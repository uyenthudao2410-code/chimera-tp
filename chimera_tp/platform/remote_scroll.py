"""Re-use shifted desktop pixels, then repair every remaining area using PNG.

Wire extension negotiated by copyrect=1: a 0x54 packet with COPY starts with
one destination rectangle whose four data bytes are the source (x, y) in the
previous surface. A viewer negotiating repeat=1 can also first copy newly
exposed rows from the translated area. Independent PNGs repair both copies.
With atlas=1 the same disjoint repairs can share a single bounded bitmap.
HYBRID keeps the H.264 decoder alive while a patch updates the same surface.
"""
from __future__ import annotations

from collections import Counter
import struct
import zlib

from .remote_damage import _changed_bounds, column_png, mismatched_rows, motion_hint, small_png
from .remote_tiles import Rect, Tile

COPY = 0x20
HYBRID = 0x40
EXACT = 0x80


class RowCoverage:
    """Prove when a scroll has replaced every lossy row with full-width PNG.

    Starting with no known rows is deliberately conservative. A partial glyph
    repair can preserve a previously exact row, but cannot certify a lossy one.
    The server only advances this state for ordered, reliable display commands.
    """

    def __init__(self, width: int, height: int):
        self.width = width
        self.rows = bytearray(height)

    def apply(self, tiles: list[Tile], *, copying: bool) -> bool:
        if copying:
            x, dest, w, h, payload = tiles[0]
            sx, src = struct.unpack(">HH", payload)
            # The shorter side of a pan is always fully repaired in PNG.
            # A translated row is then exact if the source row was exact.
            covers_side = any(
                ty == dest and th == h and tw == self.width - w
                and ((x == 0 and tx == w) or (tx == 0 and x == tw))
                for tx, ty, tw, th, _ in tiles[1:]
            )
            if (sx == x == 0 and w == self.width) or covers_side:
                self.rows[dest:dest + h] = self.rows[src:src + h]
            else:
                self.rows[dest:dest + h] = bytes(h)
        elif 1 < len(tiles) <= 8:
            # A complete, ordered partition needs no per-pixel mask. Never
            # promote an overlap, a gap, or a partial-height edit to exact.
            edge = 0
            for x, y, w, h, _ in tiles:
                if x != edge or y != 0 or w <= 0 or h != len(self.rows):
                    break
                edge += w
            else:
                if edge == self.width:
                    self.rows[:] = b"\1" * len(self.rows)
                    return True
        for index, (x, y, w, h, data) in enumerate(tiles[int(copying):]):
            if x == 0 and w == self.width:
                if copying and not index and len(data) == 4:
                    _, source = struct.unpack(">HH", data)
                    self.rows[y:y + h] = self.rows[source:source + h]
                else:
                    self.rows[y:y + h] = b"\1" * h
        return 0 not in self.rows


class MotionHistory:
    """Per-surface hints only. Never retain pixels or grant row coverage."""

    def __init__(self) -> None:
        self.panes = False
        self.shifts: tuple[int, ...] = ()

    def remember(self, tiles: list[Tile] | None, width: int) -> None:
        # Two disjoint panes have a narrow first copy. Repeated edges have
        # a full-width first copy, even when a second copy follows it.
        self.panes = bool(tiles and len(tiles) >= 3 and tiles[0][2] < width and len(tiles[1][-1]) == 4)
        if not tiles or tiles[0][2] != width:
            self.shifts = ()
            return
        _, dest, _, _, payload = tiles[0]
        shift = dest - struct.unpack(">HH", payload)[1]
        self.shifts = (shift, *(s for s in self.shifts if s != shift))[:3] if shift else ()


def scroll_hint(current: bytes, previous: bytes, width: int, height: int, pitch: int,
                shifts: tuple[int, ...]) -> int:
    """Try up to three recent vertical shifts using changed rows only.

    This orders the probes. A match still has to pass the complete overlap
    verification and repair budget used for a full scanline vote.
    """
    if (not shifts or min(width, height) < 96 or pitch < width * 4
            or len(current) != pitch * height or len(previous) != len(current)):
        return 0
    old = memoryview(previous)
    span = (width - 32) * 4
    # A narrow sample can match several periodic text lines. Include
    # distant columns, leaving the scrollbars and border out of the hint.
    step = height // 16
    changed = 0
    counts = [0] * min(len(shifts), 3)
    for j in range(1, 16):
        y = j * step + (j * 7 % step)
        i = y * pitch + 64
        if current.startswith(old[i:i + span], i):
            continue
        changed += 1
        for idx, shift in enumerate(shifts[:3]):
            if not 0 < abs(shift) <= height // 4 or not 0 <= y - shift < height:
                continue
            ref = i - shift * pitch
            if current.startswith(old[ref:ref + span], i):
                counts[idx] += 1
    best = max(counts)
    if best < 4 or 4 * best < 3 * changed or counts.count(best) != 1:
        return 0
    return shifts[counts.index(best)]


def _displacement(current: bytes, previous: bytes, width: int, height: int, pitch: int) -> int:
    """Vote using unique scanlines. Hashes are hints, never proof of pixel equality."""
    span = min(width * 2, 640)
    prev = memoryview(previous)
    # A repeated list label, an empty column or a frozen center pane can
    # provide no unique rows. Check a narrow gutter on either side as well.
    # Stagger probe rows so a 32-pixel line height cannot alias every sample.
    first = width & ~3
    step = max(1, height // 12)
    for start in (first, 0, width * 4 - span):
        if start != first and width < 320:
            break
        changed = 0
        for j in range(12):
            y = min(height - 1, j * step + j * 7 % step)
            i = start + pitch * y
            if not current.startswith(prev[i:i + span], i):
                changed += 1
                if changed >= 3:
                    break
        if changed < 3:
            continue
        hint = motion_hint(current, prev, height, pitch, start, span, 3, max(4, height // 100))
        if hint is None:
            hint = _row_vote(current, prev, height, pitch, start, span)
        if hint:
            return hint
    return 0


def _row_vote(current: bytes, prev: memoryview, height: int, pitch: int, start: int, span: int) -> int:
    """Portable equivalent of the native single-band vote."""
    curr = memoryview(current)
    rows: dict[int, int] = {}
    for y in range(height):
        i = y * pitch + start
        code = zlib.crc32(prev[i:i + span])
        rows[code] = -1 if code in rows else y
    votes: Counter[int] = Counter()
    for y in range(0, height, 3):
        i = y * pitch + start
        other = rows.get(zlib.crc32(curr[i:i + span]), -1)
        if other >= 0 and other != y:
            votes[y - other] += 1
    if not votes:
        return 0
    shift, count = votes.most_common(1)[0]
    if abs(shift) > height // 5 or count < max(4, height // 100):
        return 0
    return shift


def _pan_plan(
    current: bytes, previous: bytes, width: int, height: int, pitch: int,
) -> tuple[Tile, list[Rect]] | None:
    """Match a translated desktop viewport, including horizontal/diagonal pans.

    A small number of distinctive anchors only proposes a displacement.
    Validate the entire overlap. Decline partial window drags, overlays and
    edited rows rather than enlarging the repair on the video fast path.
    """
    if width * height > 2_500_000 or width < 192:
        return None
    span = 64 * 4
    mx, my = width // 6, height // 6
    old = memoryview(previous)
    # Horizontal translation changes both outer strips. A small update in
    # the middle of the image should not trigger a full-frame search.
    probes = (height // 6, height // 3, height // 2, height * 2 // 3, height * 5 // 6)
    if sum(not current.startswith(old[y * pitch:y * pitch + width * 4], y * pitch) for y in probes) < 3:
        return None
    tried = 0
    # Put each anchor fully inside the overlap for *every* permitted move.
    # A single non-matching anchor can then rule out all translations. A
    # global find over several megabytes is expensive on textured motion.
    x_choices = width - 2 * mx - span // 4 + 1
    y_choices = height - 2 * my
    for i in range(18):
        y = my + (height // 3 + (height // 3 + 7) * i) % y_choices
        x = mx + (width // 4 + (width // 4 + 3) * i) % x_choices
        pos = y * pitch + x * 4
        anchor = current[pos:pos + span]
        if anchor == anchor[:4] * 64:
            continue
        tried += 1
        if tried > 5:
            break
        # Search only the source columns within the allowed horizontal
        # radius. Exclude the row padding and wrap to the next scanline.
        first = (y - my) * pitch + (x - mx) * 4
        limit = first + (2 * my + 1) * pitch
        for start in range(first, limit, pitch):
            found = previous.find(anchor, start, start + mx * 8 + span)
            if found >= 0:
                break
        else:
            return None
        other_y, offset = divmod(found, pitch)
        if offset % 4:
            continue
        dx, dy = x - offset // 4, y - other_y
        if not 0 < abs(dx) <= mx or abs(dy) > my:
            continue
        moved_w = width - abs(dx)
        moved_h = height - abs(dy)
        exposed = width * height - moved_w * moved_h
        if exposed > min(250_000, width * height // 5):
            continue
        tx, ty = max(0, dx), max(0, dy)
        sx, sy = tx - dx, ty - dy
        dst = ty * pitch + tx * 4
        src = sy * pitch + sx * 4
        if not all(
            current.startswith(old[src + row:src + row + moved_w * 4], dst + row)
            for row in range(0, moved_h * pitch, pitch)
        ):
            continue
        copy = (tx, ty, moved_w, moved_h, struct.pack(">HH", sx, sy))
        repairs = [(0 if dx > 0 else moved_w, ty, abs(dx), moved_h)]
        if dy:
            repairs.append((0, 0 if dy > 0 else moved_h, width, abs(dy)))
        return copy, repairs
    return None


def scroll_plan(
    current: bytes, previous: bytes, width: int, height: int, pitch: int, *, hint: int = 0,
) -> tuple[Tile, list[Rect]] | None:
    """Return a copy operation and exact repairs, or decline expensive updates."""
    if width < 96 or height < 96 or width * height > 9_000_000:
        return None
    line = width * 4
    if pitch < line or len(current) != pitch * height or len(previous) != len(current):
        return None
    if abs(hint) > height // 4:
        return None
    shift = hint or _displacement(current, previous, width, height, pitch)
    if not shift:
        return _pan_plan(current, previous, width, height, pitch)
    old = memoryview(previous)

    def equal(y: int, other: int) -> bool:
        start = other * pitch
        return current.startswith(old[start:start + line], y * pitch)

    first, end = 0, height
    while first < end and equal(first, first):
        first += 1
    while end > first and equal(end - 1, end - 1):
        end -= 1
    amount = abs(shift)
    moved = end - first - amount
    if moved < height // 3:
        return None
    dest = first + max(0, shift)
    src = dest - shift
    copy = (0, dest, width, moved, struct.pack(">HH", 0, src))
    repairs = [(0, first if shift > 0 else end - amount, width, amount)]
    area = width * amount
    budget = min(400_000, width * height // 4)
    if area > budget:
        return None

    # Outside the copy, rows were checked above or are fully repainted.
    # Compare inside it byte for byte, including both edges. A scrollbar,
    # clock, cursor or hash collision becomes a repair, never a stale pixel.
    changes = mismatched_rows(current, old, pitch, dest * pitch, src * pitch, width, moved)
    for relative, bounds in changes:
        y = dest + relative
        if bounds is None:
            bounds = _changed_bounds(current, old, width, 4, y * pitch, (y - shift) * pitch)
        x, right = bounds
        w = right - x
        if area + w > budget:
            return None
        # Keep the exposed edge separate. Merge nearby edits using the
        # tight changed columns instead of repeatedly sending 64px margins.
        # A narrow caret inside a larger label may touch only a few rows.
        if len(repairs) > 1:
            rx, ry, rw, rh = repairs[-1]
            if y <= ry + rh + 1 and x <= rx + rw + 8 and right >= rx - 8:
                left = min(x, rx)
                union_w = max(right, rx + rw) - left
                union_h = y + 1 - ry
                extra = union_w * union_h - rw * rh
                if extra <= w + 512 and area + extra <= budget:
                    repairs[-1] = (left, ry, union_w, union_h)
                    area += extra
                    continue
        if len(repairs) >= 24:
            return None
        repairs.append((x, y, w, 1))
        area += w
    return copy, repairs


def _edge_match(current: bytes, previous: bytes, width: int, pitch: int,
                y: int, height: int, shift: int, rows: int) -> int | None:
    """Find a nearby source for newly exposed rows of a periodic surface.

    Non-uniform anchors vote for a vertical offset. Search only inside
    the source of the main copy, so the translated pixels remain available
    on the client without saving another desktop. Votes never prove a match.
    """
    probes = []
    for col in range(10):
        dx = ((width - 48) * (2 * col + 1) // 20) * 4
        for row in (height // 2, height // 4, 3 * height // 4, 0, height - 1):
            pos = (y + row) * pitch + dx
            sample = current[pos:pos + 192]
            if sample != sample[:4] * 48:
                probes.append((row * pitch + dx, sample))
                break
    if len(probes) < 3:
        return None
    votes = max(3, (len(probes) * 3 + 4) // 5)
    step = -1 if shift < 0 else 1
    for offset in range(min(128, rows - height + 1)):
        sy = y + step * offset
        pos = sy * pitch
        if not any(previous.startswith(p, pos + i) for i, p in probes[:2]):
            continue
        if sum(previous.startswith(p, pos + i) for i, p in probes) >= votes:
            return sy
    return None


def _repeat_edge(current: bytes, previous: bytes, width: int, pitch: int,
                 copy: Tile, rect: Rect) -> tuple[Tile, list[Rect]] | None:
    """Reuse similar visible rows and prove every difference by comparison.

    The viewer executes BOTH copies before drawing any PNGs. The second
    source is therefore the original source in previous, *translated* by
    shift. The corrected row in current may not be a valid reference.
    """
    x, y, w, h = rect
    if (x or w != width or copy[2] != w or not 4 <= h <= 80
            or not 384 <= w <= 4096 or w * h > 150_000):
        return None
    _, dst, _, rows, cmd = copy
    sx, src = struct.unpack(">HH", cmd)
    shift = dst - src
    if sx or abs(shift) != h or rows < h or y != (dst + rows if shift < 0 else src):
        return None
    sy = _edge_match(current, previous, w, pitch, y, h, shift, rows)
    if sy is None or sy < src or sy + h > src + rows:
        return None

    # Bound work and the number of independent PNG decodes. Measure
    # mismatches per column so distant edits can share one scanline.
    spans: list[tuple[int, int, int, int]] = []
    old = memoryview(previous)
    column = max(96, (w + 19) // 20)
    for left in range(0, w, column):
        cw = min(column, w - left)
        lo, hi, top, bottom = cw, 0, h, 0
        now = y * pitch + left * 4
        then = sy * pitch + left * 4
        for row, bounds in mismatched_rows(current, old, pitch, now, then, cw, h):
            if bounds is None:
                off = row * pitch
                bounds = _changed_bounds(current, old, cw, 4, now + off, then + off)
            lo, hi = min(lo, bounds[0]), max(hi, bounds[1])
            top, bottom = min(top, row), row + 1
        if not hi:
            continue
        a, b = left + lo, left + hi
        if spans and a - spans[-1][1] <= 8:
            prev_x, _, prev_y, prev_end = spans[-1]
            spans[-1] = prev_x, b, min(top, prev_y), max(bottom, prev_end)
        else:
            if len(spans) >= 8:
                return None
            spans.append((a, b, top, bottom))
    if not spans or sum((b - a) * (v - u) for a, b, u, v in spans) > w * h // 3:
        return None
    return ((0, y, w, h, struct.pack(">HH", 0, sy + shift)),
            [(a, y + u, b - a, v - u) for a, b, u, v in spans])


def _repair_atlas(current: bytes, pitch: int, rects: list[Rect]) -> Tile | None:
    """Pack disjoint exact repairs after both copies into one small RGB PNG.

    The impossible destination (65535, 65535) identifies a private bitmap.
    Its dimensions are the atlas dimensions. The manifest maps each region
    to a destination before the viewer executes either copy. It never
    certifies a full row on its own, even if the bitmap is screen-wide.
    """
    if not 3 <= len(rects) <= 16 or pitch < 4:
        return None
    for i, (x, y, w, h) in enumerate(rects):
        if (min(x, y) < 0 or min(w, h) < 1 or max(w, h) > 512
                or max(x+w, y+h) > 65535 or (x+w)*4 > pitch or (y+h)*pitch > len(current)):
            return None
        for a, b, rw, rh in rects[:i]:
            if x < a+rw and a < x+w and y < b+rh and b < y+h:
                return None

    # Pack tallest regions first. Compare up to three shelf widths and trim
    # the unused right side. Never read pixels between distant glyphs.
    ordered = sorted(rects, key=lambda r: -r[3])
    widest = max(r[2] for r in ordered)
    best = None
    for limit in dict.fromkeys(max(widest, n) for n in (128, 256, 512)):
        left = top = row = width = 0
        spans = []
        for x, y, w, h in ordered:
            if left + w > limit:
                top += row
                left = row = 0
            spans.append((x, y, w, h, left, top))
            row = max(row, h)
            left += w
            width = max(width, left)
        height = top + row
        area = width * height
        if height <= 512 and area <= 32768 and (best is None or area < best[0]):
            best = area, width, height, spans
    if best is None:
        return None

    area, width, height, spans = best
    pixels = bytearray(4 * area)
    stride = 4 * width
    header = bytearray(struct.pack(">2sBB", b"AR", 1, len(spans)))
    for x, y, w, h, left, top in spans:
        header.extend(struct.pack(">HHHHHH", x, y, w, h, left, top))
        source = y * pitch + 4 * x
        dest = top * stride + 4 * left
        length = 4 * w
        for _ in range(h):
            pixels[dest:dest+length] = current[source:source+length]
            source += pitch
            dest += stride
    header.extend(struct.pack(">I", zlib.crc32(header)))
    png = small_png(bytes(pixels), stride, (0, 0, width, height))
    return 65535, 65535, width, height, bytes(header) + png


def scroll_tiles(
    current: bytes, previous: bytes, width: int, height: int, pitch: int, *, max_bytes: int = 65536,
    repeat_rows: bool = False, atlas: bool = False, hint: int = 0,
) -> list[Tile] | None:
    plan = scroll_plan(current, previous, width, height, pitch, hint=hint)
    if plan is None:
        return None
    copy, rects = plan
    result = [copy]
    length = 22 + 16
    if repeat_rows:
        edge = _repeat_edge(current, previous, width, pitch, copy, rects[0])
        if edge:
            reuse, fixes = edge
            result.append(reuse)
            length += 16
            rects = fixes + rects[1:]
            if atlas:
                packed = _repair_atlas(current, pitch, rects)
                if packed and length + 12 + len(packed[-1]) <= min(65536, max_bytes):
                    result.append(packed)
                    return result
    for rect in rects:
        x, y, w, h = rect
        if w * h > 65536:
            # A long first swipe can expose several text lines at once.
            # Avoid the cold Pillow import and cap compression in flight.
            parts = column_png(current, pitch, rect, max_bytes - length)
            if not parts:
                return None
            length += sum(12 + len(p[-1]) for p in parts)
            result.extend(parts)
            continue
        payload = small_png(current, pitch, rect)
        length += 12 + len(payload)
        if length > max_bytes:
            return None
        result.append((x, y, w, h, payload))
    return result


def text_patch(current: bytes, previous: bytes, w: int, h: int) -> list[Tile] | None:
    """Handle a short text edit or caret blink without invoking the video encoder.

    The enclosing rectangle is conservative. Every omitted byte is identical
    to its predecessor, even when two separated glyphs are edited at once.
    """
    stride = w * 4
    if len(current) != len(previous) or len(current) != h * stride:
        return None
    old = memoryview(previous)
    first, last = 0, h
    while first < h and current.startswith(old[first * stride:(first + 1) * stride], first * stride):
        first += 1
    while last > first and current.startswith(old[(last - 1) * stride:last * stride], (last - 1) * stride):
        last -= 1
    if not 0 < last - first <= 96:
        return None
    left, right = stride, 0
    for y in range(first, last):
        offset = y * stride
        lo, hi = 0, stride
        while lo < left and lo + 128 < stride and current.startswith(old[offset + lo:offset + lo + 128], offset + lo):
            lo += 128
        while hi > right and hi - 128 > lo and current.startswith(old[offset + hi - 128:offset + hi], offset + hi - 128):
            hi -= 128
        left = min(left, lo)
        right = max(right, hi)
    rw, rh = (right - left) // 4, last - first
    if rw * rh > 48_000:
        return None
    rect = (left // 4, first, rw, rh)
    payload = small_png(current, stride, rect)
    if len(payload) > 16 * 1024:
        return None
    return [(*rect, payload)]
