"""Lossy LastKV seed. Only the byte frame survives transport exactly."""

from __future__ import annotations

import hashlib
import struct

import numpy as np

from ....native import ppm_compress, ppm_decompress
from .attention import KV
from .policy import Plan

_HEADER = struct.Struct("<4sIIIII")  # magic, rows, width, stride, rank, codec
_LIMIT = 1 << 24


def _size(rows, width, stride, rank):
    if not 1 <= rows * width <= _LIMIT or not 1 <= stride <= rows or width > 1024:
        raise ValueError("invalid dimensions")
    pooled = (rows + stride - 1) // stride
    if not 1 <= rank <= min(64, pooled, 2 * width) or rank & (rank - 1):
        raise ValueError("rank must be a supported power of two")
    return pooled, 4 * (2 * width * rank + pooled) + (pooled * rank + 7) // 8


def _basis(scores, rank, rounds):
    """Start with Hadamard spreading. Search paired perturbations of its orientation.

    Orthogonal changes of latent basis preserve SVD projection error before
    quantization. For fixed signs the optimal row scale is the mean magnitude.
    """
    basis = np.ones((1, 1))
    while len(basis) < rank:
        basis = np.block([[basis, basis], [basis, -basis]])
    basis /= np.sqrt(rank)

    def loss(transform):
        rotated = scores @ transform
        return float(np.sum(np.var(np.abs(rotated), axis=1)))

    rng = np.random.default_rng(39)
    initial = best = loss(basis)
    for step in range(rounds):
        probe = rng.standard_normal((rank, rank))
        direction = (probe - probe.T) * (0.12 / (step + 1))
        parent = basis
        for sign in (-1, 1):
            candidate, _ = np.linalg.qr(parent + sign * direction)
            error = loss(candidate)
            if error < best:
                best, basis = error, candidate
    return basis, initial, best


def encode_seed(pair: KV, *, rank=8, stride=1, rounds=0):
    rows, width = pair.k.shape
    if not all(type(x) is int for x in (rank, stride, rounds)) or not 0 <= rounds <= 16:
        raise ValueError("invalid spectral options")
    pooled, size = _size(rows, width, stride, rank)
    indices = np.arange(0, rows, stride)
    counts = np.minimum(rows - indices, stride)[:, None]
    joined = np.concatenate([
        np.add.reduceat(a, indices, axis=0, dtype=np.float64) / counts for a in (pair.k, pair.v)
    ], axis=1)
    # A seed represents consecutive bins. It cannot recover within-bin order.
    _, singular, vt = np.linalg.svd(joined, full_matrices=False)
    scores = joined @ vt[:rank].T
    transform, before, after = _basis(scores, rank, rounds)
    decoder = transform.T @ vt[:rank]
    projected = scores @ transform
    scale = np.mean(np.abs(projected), axis=1)
    raw = (decoder.astype("<f4").tobytes() + scale.astype("<f4").tobytes()
           + np.packbits(projected >= 0).tobytes())
    if len(raw) != size or not np.isfinite(np.frombuffer(raw, "<f4", count=decoder.size + pooled)).all():
        raise ValueError("invalid seed representation")
    compressed = ppm_compress(raw)
    codec = int(len(compressed) < len(raw))
    body = _HEADER.pack(b"OSE1", rows, width, stride, rank, codec) + (compressed if codec else raw)
    seed = body + hashlib.sha256(body).digest()
    energy = float(singular @ singular)
    return seed, {
        "rows": rows, "pooled": pooled, "stride": stride, "rank": rank,
        "raw_bytes": pair.nbytes, "seed_bytes": len(seed), "codec": "ppm2" if codec else "raw",
        "retained_svd_energy_on_bins": float(singular[:rank] @ singular[:rank]) / energy if energy else 1.0,
        "quantization_loss_before": before, "quantization_loss_after": after,
    }


def decode_seed(frame: bytes, *, expand=True):
    if len(frame) < _HEADER.size + 32 or hashlib.sha256(frame[:-32]).digest() != frame[-32:]:
        raise ValueError("damaged seed")
    magic, rows, width, stride, rank, codec = _HEADER.unpack_from(frame)
    if magic != b"OSE1" or codec not in (0, 1):
        raise ValueError("unknown seed version")
    pooled, size = _size(rows, width, stride, rank)
    raw = frame[_HEADER.size:-32]
    if codec:
        if not 4 <= len(raw) < size or int.from_bytes(raw[:4], "little") != size:
            raise ValueError("invalid compressed length")
        raw = ppm_decompress(raw)
    if len(raw) != size:
        raise ValueError("wrong seed length")
    end = 2 * width * rank
    floats = np.frombuffer(raw, "<f4", count=end + pooled)
    if not np.isfinite(floats).all() or (floats[end:] < 0).any():
        raise ValueError("invalid scales or basis")
    decoder = floats[:end].reshape(rank, 2 * width)
    packed = np.frombuffer(raw, np.uint8, offset=floats.nbytes)
    signs = np.unpackbits(packed, count=pooled * rank).reshape(pooled, rank).astype(np.float32)
    approx = ((2 * signs - 1) * floats[end:, None]) @ decoder
    if expand and stride > 1:
        approx = np.repeat(approx, stride, axis=0)[:rows]
    return KV(approx[:, :width], approx[:, width:])


def consolidate(chunks, plan: Plan, *, rank, stride, soul=None, ring=None):
    """Explicit, idle-only consolidation. The caller owns the returned immutable seed."""
    if not plan.consolidate or plan.mode != "consolidate":
        raise ValueError("idle consolidation not admitted")
    chunks = tuple(chunks)
    if not chunks or sum(c.k.size for c in chunks) > _LIMIT:
        raise ValueError("missing or oversized history")
    history = KV(*(np.concatenate([getattr(c, field) for c in chunks]) for field in ("k", "v")))
    seed, info = encode_seed(history, rank=rank, stride=stride, rounds=4)
    digest = hashlib.sha256(seed).hexdigest()
    approx = decode_seed(seed)
    norm = np.hypot(np.linalg.norm(history.k), np.linalg.norm(history.v))
    info.update(sha256=digest, relative_l2=approx.residual(history) / max(float(norm), 1e-30))
    if soul is not None:
        item = soul.record_scar("LastKV spectral summary", "", digest,
                                "Lossy summary only. Retain the source for exact replay.",
                                tags=["ouroboros"], severity="low")
        info["soul_entry"] = item["entry_hash"]
    if ring is not None:
        info["notice"] = ring.publish("kv_hint", {"format": "OSE1", "sha256": digest})
    return seed, info
