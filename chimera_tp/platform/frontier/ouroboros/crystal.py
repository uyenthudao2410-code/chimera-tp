"""Bounded same-position feedback, with a portable single-head reference model."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

from .attention import KV, attention, matrix
from .policy import Plan


@dataclass(frozen=True)
class Result:
    deep: KV
    residuals: tuple[float, ...]
    stop: str
    previous: tuple[KV, ...] = ()

    @property
    def retained_bytes(self):
        return self.deep.nbytes + sum(pair.nbytes for pair in self.previous)


def iterate(step, plan: Plan, *, atol=1e-5, budget_ms=None, clock=time.monotonic):
    """A first pass always produces the baseline. Deadline applies between passes.

    step receives only the last state and must not mutate it. The stop criterion
    is the absolute joint Frobenius norm. A time or iteration cap is not success
    at convergence. Keep no trace of past tensors.
    """
    if not 1 <= plan.passes <= 64 or not 0 <= plan.alpha <= 1:
        raise ValueError("invalid plan")
    if not math.isfinite(atol) or atol < 0:
        raise ValueError("invalid tolerance")
    if budget_ms is not None and (budget_ms < 0 or not math.isfinite(budget_ms)):
        raise ValueError("invalid time budget")
    until = math.inf if budget_ms is None else clock() + budget_ms / 1000
    state, recent = step(None)
    residuals = []
    stop = "single" if plan.passes == 1 else "limit"
    for _ in range(1, plan.passes):
        if clock() >= until:
            stop = "deadline"
            break
        updated, recent = step(state)
        delta = updated.residual(state)
        if not math.isfinite(delta):
            raise ValueError("non-finite feedback")
        residuals.append(delta)
        state = updated
        if delta <= atol:
            stop = "converged"
            break
    return Result(state, tuple(residuals), stop, recent)


def _rope(x, offset):
    positions = offset + np.arange(len(x), dtype=x.dtype)
    freq = 10000 ** (-np.arange(0, x.shape[1], 2, dtype=x.dtype) / x.shape[1])
    angle = positions[:, None] * freq
    c, s = np.cos(angle), np.sin(angle)
    left, right = np.split(x, 2, axis=1)
    return np.concatenate((left * c - right * s, right * c + left * s), axis=1)


def _norm(x):
    return x / np.sqrt(np.mean(np.square(x), axis=1, keepdims=True) + 1e-6)


class Crystal:
    """Seeded residual Transformer for mechanics tests, with no vocabulary head."""

    def __init__(self, width=16, layers=24, seed=39):
        if width % 2 or not 2 <= width <= 256 or not 2 <= layers <= 64:
            raise ValueError("invalid model dimensions")
        rng = np.random.default_rng(seed)
        self.weights = rng.normal(0, width ** -0.5, (layers, 6, width, width)).astype(np.float32)
        self.gain = (2 * layers) ** -0.5

    def run(self, embeddings, plan, *, chunk_size=None, atol=1e-5, budget_ms=None):
        """Commit exactly once per chunk. Neither RoPE nor history advances during replay."""
        x = matrix(embeddings)
        if budget_ms is not None and (budget_ms < 0 or not math.isfinite(budget_ms)):
            raise ValueError("invalid time budget")
        if x.shape[1] != self.weights.shape[-1]:
            raise ValueError("unexpected embedding dimension")
        chunk = plan.chunk_tokens if chunk_size is None else chunk_size
        if type(chunk) is not int or not 1 <= chunk <= plan.chunk_tokens:
            raise ValueError("invalid chunk size")
        keys, values = np.empty_like(x), np.empty_like(x)
        previous = ()
        residuals = []
        stops = []
        passes = 0
        start = time.monotonic()
        for offset in range(0, len(x), chunk):
            part = x[offset:offset + chunk]

            def step(feedback):
                h = part
                recent = []
                for layer, (wq, wk, wv, wo, up, down) in enumerate(self.weights):
                    z = _norm(h)
                    q = _rope(z @ wq, offset)
                    local = KV(_rope(z @ wk, offset), z @ wv)
                    if layer == 0 and feedback is not None:
                        local = local.blend(feedback, plan.alpha)
                    if layer + 1 < len(self.weights) and plan.keep_previous:
                        recent.append(local)
                    full = local
                    if offset:
                        old_k, old_v = keys[:offset], values[:offset]
                        if layer < len(previous):
                            edge = previous[layer].blend(KV(old_k[-chunk:], old_v[-chunk:]), plan.alpha)
                            old_k = np.concatenate((old_k[:-chunk], edge.k))
                            old_v = np.concatenate((old_v[:-chunk], edge.v))
                        full = KV(np.concatenate((old_k, local.k)), np.concatenate((old_v, local.v)))
                    h = h + self.gain * (attention(q, full, causal=True) @ wo)
                    h = h + self.gain * (np.tanh(_norm(h) @ up) @ down)
                return local, tuple(recent)

            remaining = None if budget_ms is None else max(0, budget_ms - (time.monotonic() - start) * 1000)
            result = iterate(step, plan, atol=atol, budget_ms=remaining)
            keys[offset:offset + len(part)] = result.deep.k
            values[offset:offset + len(part)] = result.deep.v
            previous = result.previous
            passes += 1 + len(result.residuals)
            residuals.append(result.residuals)
            stops.append(result.stop)

        deep = KV(keys, values)
        return deep, {
            "layers": len(self.weights),
            "chunks": len(stops),
            "passes": passes,
            "layer_calls": passes * len(self.weights),
            "output_tokens": 0,
            "stops": stops,
            "residuals": residuals,
            "retained_kv_bytes": deep.nbytes + sum(pair.nbytes for pair in previous),
            "standard_kv_bytes": len(self.weights) * deep.nbytes,
        }
