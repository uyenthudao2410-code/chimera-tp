"""Lossless single-span (TA1) and multi-hunk (TA2) byte splices against an immutable SHA-256 anchor (Part XXXVIII)."""

from __future__ import annotations

import difflib
import hashlib
import struct
from dataclasses import dataclass
from typing import Callable

MAX_OBJECT = 4 * 1024 * 1024
MAX_FRAME = 250
_HEADER = struct.Struct("!4sI32s32sIII")
_HUNK_HDR = struct.Struct("!III")
_INLINE, _REF = b"TA1I", b"TA1R"
_MH_INLINE, _MH_REF = b"TA2I", b"TA2R"
_MAX_HUNKS = 256


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _object(data: bytes) -> None:
    if not isinstance(data, bytes) or len(data) > MAX_OBJECT:
        raise ValueError("expected at most 4 MiB of bytes")


@dataclass(frozen=True)
class Stage:
    packet: bytes
    spill: bytes | None


def _pack_hunks(hunks: list[tuple[int, int, bytes]]) -> bytes:
    buf = bytearray()
    for start, removed, ins in hunks:
        buf.extend(_HUNK_HDR.pack(start, removed, len(ins)))
        buf.extend(ins)
    return bytes(buf)


def unpack_hunks(blob: bytes, expected_count: int) -> list[tuple[int, int, bytes]]:
    if expected_count < 1 or expected_count > _MAX_HUNKS:
        raise ValueError("invalid multi-hunk count")
    hunks: list[tuple[int, int, bytes]] = []
    pos = 0
    total = len(blob)
    prev_end = 0
    for _ in range(expected_count):
        if pos + _HUNK_HDR.size > total:
            raise ValueError("truncated multi-hunk header")
        start, removed, ins_len = _HUNK_HDR.unpack_from(blob, pos)
        pos += _HUNK_HDR.size
        if start < prev_end or pos + ins_len > total:
            raise ValueError("invalid or overlapping multi-hunk span")
        ins = blob[pos : pos + ins_len]
        pos += ins_len
        prev_end = start + removed
        hunks.append((start, removed, ins))
    if pos != total:
        raise ValueError("trailing bytes in multi-hunk payload")
    return hunks


def _multi_hunk_diff(base: bytes, target: bytes) -> list[tuple[int, int, bytes]] | None:
    """Compute lossless line-level multi-hunk byte splices when base and target are multi-line bytes."""
    base_lines = base.splitlines(keepends=True)
    target_lines = target.splitlines(keepends=True)
    if len(base_lines) < 3 or len(target_lines) < 3:
        return None
    offsets = [0]
    for ln in base_lines:
        offsets.append(offsets[-1] + len(ln))
    matcher = difflib.SequenceMatcher(None, base_lines, target_lines, autojunk=False)
    hunks: list[tuple[int, int, bytes]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        b_start = offsets[i1]
        b_end = offsets[i2]
        ins = b"".join(target_lines[j1:j2])
        hunks.append((b_start, b_end - b_start, ins))
        if len(hunks) > _MAX_HUNKS:
            return None
    if len(hunks) < 2:
        return None
    return hunks


def make_stage(base: bytes, target: bytes, generation: int) -> Stage:
    """Return a compact frame (TA1 single-span or TA2 multi-hunk) and optional out-of-line spill."""
    _object(base)
    _object(target)
    if type(generation) is not int or not 1 <= generation < 2**32:
        raise ValueError("invalid stage generation")
    # Binary searches avoid walking multi-MiB equal spans in a Python loop.
    common = min(len(base), len(target))
    lo, hi = 0, common
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if base[:mid] == target[:mid]:
            lo = mid
        else:
            hi = mid - 1
    start = lo
    lo, hi = 0, common - start
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if base[-mid:] == target[-mid:]:
            lo = mid
        else:
            hi = mid - 1
    suffix = lo
    inserted = target[start : len(target) - suffix]
    inline_cap = MAX_FRAME - _HEADER.size
    base_dig = hashlib.sha256(base).digest()
    target_dig = hashlib.sha256(target).digest()

    # If single-span splice would exceed inline frame, try lossless multi-hunk diff (TA2).
    if len(inserted) > inline_cap:
        hunks = _multi_hunk_diff(base, target)
        if hunks is not None:
            blob = _pack_hunks(hunks)
            if len(blob) < len(inserted):
                spilled = len(blob) > inline_cap
                data = hashlib.sha256(blob).digest() if spilled else blob
                total_removed = sum(r for _, r, _ in hunks)
                header = _HEADER.pack(
                    _MH_REF if spilled else _MH_INLINE,
                    generation,
                    base_dig,
                    target_dig,
                    len(hunks),
                    total_removed,
                    len(blob),
                )
                return Stage(header + data, blob if spilled else None)

    spilled = len(inserted) > inline_cap
    data = hashlib.sha256(inserted).digest() if spilled else inserted
    header = _HEADER.pack(
        _REF if spilled else _INLINE,
        generation,
        base_dig,
        target_dig,
        start,
        len(base) - start - suffix,
        len(inserted),
    )
    return Stage(header + data, inserted if spilled else None)


def unpack_kind(packet: bytes) -> bytes:
    if not isinstance(packet, bytes) or not _HEADER.size <= len(packet) <= MAX_FRAME:
        raise ValueError("invalid stage frame length")
    return packet[:4]


def unpack(packet: bytes) -> tuple:
    if not isinstance(packet, bytes) or not _HEADER.size <= len(packet) <= MAX_FRAME:
        raise ValueError("invalid stage frame length")
    kind, generation, anchor, target, start, removed, size = _HEADER.unpack_from(packet)
    body = packet[_HEADER.size :]
    if kind not in (_INLINE, _REF, _MH_INLINE, _MH_REF) or not generation or size > MAX_OBJECT:
        raise ValueError("invalid stage framing")
    is_ref = kind in (_REF, _MH_REF)
    if len(body) != (32 if is_ref else size):
        raise ValueError("invalid stage framing")
    if kind in (_MH_INLINE, _MH_REF) and not (1 <= start <= _MAX_HUNKS):
        raise ValueError("invalid multi-hunk count")
    return generation, anchor.hex(), target.hex(), start, removed, size, is_ref, body


def restore(
    base: bytes,
    packet: bytes,
    *,
    generation: int,
    target_sha256: str,
    resolve: Callable[[str], bytes] | None = None,
) -> bytes:
    """The expected generation and result digest come from the receiver's trusted manifest."""
    _object(base)
    kind = unpack_kind(packet)
    seq, anchor, target, start, removed, size, referenced, body = unpack(packet)
    if type(generation) is not int or seq != generation or target != target_sha256 or digest(base) != anchor:
        raise ValueError("stage does not match the expected snapshot")
    if referenced:
        if resolve is None:
            raise ValueError("missing stage object resolver")
        payload = resolve(body.hex())
        _object(payload)
        if len(payload) != size or digest(payload) != body.hex():
            raise ValueError("invalid stage object")
    else:
        payload = body

    if kind in (_MH_INLINE, _MH_REF):
        hunks = unpack_hunks(payload, start)
        if sum(r for _, r, _ in hunks) != removed:
            raise ValueError("multi-hunk removed-byte count mismatch")
        out = bytearray()
        cursor = 0
        for h_start, h_removed, h_ins in hunks:
            if h_start < cursor or h_start + h_removed > len(base):
                raise ValueError("multi-hunk span exceeds base bounds")
            out.extend(base[cursor:h_start])
            out.extend(h_ins)
            cursor = h_start + h_removed
        out.extend(base[cursor:])
        if len(out) > MAX_OBJECT:
            raise ValueError("reconstructed object exceeds 4 MiB")
        result = bytes(out)
    else:
        if start + removed > len(base) or len(base) - removed + size > MAX_OBJECT:
            raise ValueError("stage does not match the expected snapshot")
        result = base[:start] + payload + base[start + removed :]

    if digest(result) != target:
        raise ValueError("reconstructed SHA-256 mismatch")
    return result
