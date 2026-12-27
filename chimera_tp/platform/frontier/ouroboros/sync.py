"""Evidence-weighted aligned states and framed, receiver-verified Slepian-Wolf deltas."""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass

import numpy as np

from ....legacy.omega_storage import SlepianWolfSync, _SW_FRAME_HDR
from .attention import KV


@dataclass(frozen=True)
class Branch:
    pair: KV
    model: str
    alignment: str  # digest of token positions, prefix, RoPE convention and head layout
    passed: int
    failed: int

    def score(self):
        if not self.model or not self.alignment:
            raise ValueError("model and alignment IDs required")
        if any(type(v) is not int or not 0 <= v <= 2**31 for v in (self.passed, self.failed)):
            raise ValueError("invalid test counts")
        if not self.passed + self.failed:
            raise ValueError("missing evidence")
        return (self.passed + 1) / (self.passed + self.failed + 2)


def merge(branches: list[Branch]):
    """Laplace-smoothed test fractions. No claim of semantic equivalence."""
    if len(branches) < 2:
        raise ValueError("need at least two branches")
    first = branches[0]
    ref = first.pair.k
    for b in branches:
        if (b.model, b.alignment, b.pair.k.shape, b.pair.k.dtype) != (
            first.model, first.alignment, ref.shape, ref.dtype
        ):
            raise ValueError("branches must be aligned in model, position, shape and dtype")
    scores = np.array([b.score() for b in branches])
    weights = scores / scores.sum()
    k = np.zeros(ref.shape, np.float64)
    v = np.zeros_like(k)
    for weight, b in zip(weights, branches):
        k += weight * b.pair.k
        v += weight * b.pair.v
    return KV(k.astype(ref.dtype), v.astype(ref.dtype)), weights.tolist()


# Fixed-size stripes keep alpha=3 indices distinct and bound the native decoder.
_BLOCK = 256
_STRIPE = _BLOCK * 250
_MAX = 128 << 20
_PREFIX = struct.Struct("!4sIB")
_DIGEST = 32
_SHAPE = struct.Struct("!4sIIB")


class FullStateRequired(ValueError):
    """Bad transfer or insufficient side information. No partial bytes are valid."""


def pack_kv(pair: KV) -> bytes:
    rows, width = pair.k.shape
    size = pair.k.itemsize
    return _SHAPE.pack(b"KVB1", rows, width, size) + b"".join(
        a.astype(f"<f{size}", copy=False).tobytes() for a in (pair.k, pair.v)
    )


def unpack_kv(data: bytes) -> KV:
    if len(data) < _SHAPE.size:
        raise ValueError("truncated cache")
    magic, rows, width, size = _SHAPE.unpack_from(data)
    if magic != b"KVB1" or size not in (4, 8) or len(data) != _SHAPE.size + 2 * rows * width * size:
        raise ValueError("malformed cache")
    pair = np.frombuffer(data, f"<f{size}", offset=_SHAPE.size).reshape(2, rows, width)
    return KV(*pair.astype(f"f{size}", copy=False))


def encode(new: bytes, *, errors=2) -> bytes:
    """The sender has no access to the old cache. 'errors' is per stripe."""
    if not 0 < len(new) <= _MAX or type(errors) is not int or not 1 <= errors <= 8:
        raise ValueError("invalid length or error budget")
    parts = [_PREFIX.pack(b"OSW1", len(new), errors), hashlib.sha256(new).digest()]
    for start in range(0, len(new), _STRIPE):
        parts.append(SlepianWolfSync.encode_blind_packet(new[start:start + _STRIPE], _BLOCK, errors))
    body = b"".join(parts)
    return body + hashlib.sha256(body).digest()


def decode(old: bytes, packet: bytes) -> bytes:
    if len(packet) < _PREFIX.size + 2 * _DIGEST:
        raise FullStateRequired("short packet")
    magic, length, errors = _PREFIX.unpack_from(packet)
    if magic != b"OSW1" or not 0 < length <= _MAX or not 1 <= errors <= 8:
        raise FullStateRequired("invalid header")
    step = _SW_FRAME_HDR.size + 2 * errors * _BLOCK
    pos = _PREFIX.size + _DIGEST
    if len(packet) != pos + math.ceil(length / _STRIPE) * step + _DIGEST:
        raise FullStateRequired("wrong packet length")
    if hashlib.sha256(packet[:-_DIGEST]).digest() != packet[-_DIGEST:]:
        raise FullStateRequired("transmission error")
    whole = bytearray()
    for start in range(0, length, _STRIPE):
        expected = min(_STRIPE, length - start)
        stripe = packet[pos:pos + step]
        fields = _SW_FRAME_HDR.unpack_from(stripe)
        if fields[:5] != (b"CHSW", expected, math.ceil(expected / _BLOCK), _BLOCK, errors):
            raise FullStateRequired("inconsistent stripe")
        try:
            result = SlepianWolfSync.decode_blind_packet(old[start:start + _STRIPE], stripe)
        except (ValueError, ArithmeticError, RuntimeError) as exc:
            raise FullStateRequired("sparse correction failed") from exc
        if not result["ok"] or len(result["repaired_blocks"]) > errors:
            raise FullStateRequired("receiver needs a full snapshot")
        whole.extend(result["decoded"])
        pos += step
    if hashlib.sha256(whole).digest() != packet[_PREFIX.size:_PREFIX.size + _DIGEST]:
        raise FullStateRequired("snapshot digest mismatch")
    return bytes(whole)
