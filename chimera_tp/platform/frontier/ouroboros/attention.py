"""Local numerical reference for single-head LastKV. Rotation is not encryption."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def matrix(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x)
    if x.ndim != 2 or not x.size or x.dtype not in (np.float32, np.float64):
        raise ValueError("expected a non-empty float32/64 matrix")
    if not np.isfinite(x).all():
        raise ValueError("non-finite entries")
    return x


@dataclass(frozen=True, slots=True)
class KV:
    k: np.ndarray
    v: np.ndarray

    def __post_init__(self):
        if matrix(self.k).shape != matrix(self.v).shape or self.k.dtype != self.v.dtype:
            raise ValueError("K/V shape or dtype mismatch")

    @property
    def nbytes(self):
        return self.k.nbytes + self.v.nbytes

    def blend(self, deep: KV, alpha: float) -> KV:
        if self.k.shape != deep.k.shape or not 0 <= alpha <= 1:
            raise ValueError("unaligned blend or invalid gate")
        if alpha == 1:
            return deep
        return KV((1 - alpha) * self.k + alpha * deep.k, (1 - alpha) * self.v + alpha * deep.v)

    def residual(self, other: KV) -> float:
        if self.k.shape != other.k.shape:
            raise ValueError("unaligned states")
        return float(np.hypot(
            np.linalg.norm(self.k.astype(np.float64) - other.k),
            np.linalg.norm(self.v.astype(np.float64) - other.v),
        ))


def attention(q: np.ndarray, kv: KV, *, causal=False) -> np.ndarray:
    """Exact softmax with a bottom-right causal mask and bounded score tiles."""
    q = matrix(q)
    n, d = kv.k.shape
    if q.shape[1] != d or (causal and len(q) > n):
        raise ValueError("incompatible query")
    out = np.empty(q.shape, dtype=np.result_type(q, kv.k))
    tile = max(1, 524288 // n)
    for i in range(0, len(q), tile):
        part = q[i:i + tile]
        s = (part @ kv.k.T) * (d ** -0.5)
        if causal:
            pos = n - len(q) + i + np.arange(len(part))
            s[np.arange(n)[None, :] > pos[:, None]] = -np.inf
        s -= s.max(axis=1, keepdims=True)
        np.exp(s, out=s)
        out[i:i + tile] = (s @ kv.v) / s.sum(axis=1, keepdims=True)
    return matrix(out)


def _rotation(rng, width, dtype):
    q, r = np.linalg.qr(rng.standard_normal((width, width)))
    return (q * np.where(np.diag(r) < 0, -1, 1)).astype(dtype)


def partial(q, k, v):
    """The compute side returns the rotated mean AND log partition per query."""
    scores = (q @ k.T) * (k.shape[1] ** -0.5)
    peak = scores.max(axis=1, keepdims=True)
    weights = np.exp(scores - peak)
    total = weights.sum(axis=1, keepdims=True)
    return (weights @ v) / total, peak + np.log(total)


def rotated_attention(q, kv, *, block=4096, seed=None, compute=partial):
    """Offline experiment. Independent orthogonal bases per block and per call.

    Merge using log-sum-exp after returning each partial value to its original
    basis. A simple mean of block outputs would overweight low-mass blocks.
    'seed' makes a fixture reproducible. No key storage or offload is provided.
    """
    q = matrix(q)
    n, width = kv.k.shape
    if q.shape[1] != width or type(block) is not int or block < 1:
        raise ValueError("invalid block or query width")
    if len(q) * min(n, block) > 2**23 or width > 1024:
        raise ValueError("split queries into smaller batches")
    rng = np.random.default_rng(seed)
    result = np.zeros(q.shape, np.float64)
    log_mass = np.full((len(q), 1), -np.inf)
    for start in range(0, n, block):
        span = slice(start, start + block)
        rk = _rotation(rng, width, kv.k.dtype)
        rv = _rotation(rng, width, kv.v.dtype)
        mean, mass = compute(q @ rk, kv.k[span] @ rk, kv.v[span] @ rv)
        if matrix(mean).shape != q.shape or matrix(mass).shape != log_mass.shape:
            raise ValueError("unexpected attention partial")
        new_mass = np.logaddexp(log_mass, mass)
        result *= np.exp(log_mass - new_mass)
        result += np.exp(mass - new_mass) * (mean @ rv.T)
        log_mass = new_mass
    return matrix(result)
