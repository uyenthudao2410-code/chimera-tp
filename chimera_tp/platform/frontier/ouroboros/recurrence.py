"""Torch-only numerical kernel shared by the local worker and the fixed Colab job."""

from __future__ import annotations

import math
import time
from contextlib import ExitStack


def evaluate(backbone, ids, plan, *, check_device, atol=1e-5, budget_ms=None, observe=None,
             fixed_passes=False):
    """Replay a single unpadded chunk on an exclusively owned inference model.

    Intercept layer zero after K normalization (already rotated) and at the V
    projection (before the head transpose). A new cache on every pass prevents
    both position drift and access to future positions in a duplicate prefix.
    Hooks are removed even if a pass fails or is cancelled.
    """
    import torch

    if backbone.training or ids.ndim != 2 or not 0 < ids.shape[1] <= backbone.config.chunk_size:
        raise ValueError("expected an eval backbone and at most one nonempty chunk")
    if not (0 <= plan.alpha <= 1 and 1 <= plan.passes <= 64 and math.isfinite(atol) and atol >= 0):
        raise ValueError("invalid recurrence parameters")
    if budget_ms is not None and not (math.isfinite(budget_ms) and budget_ms >= 0):
        raise ValueError("invalid time budget")
    module = backbone.layers[0].self_attn
    positions = torch.arange(ids.shape[1], device=ids.device)[None, :]
    prior = None
    residuals = []
    stop = "single" if plan.passes == 1 else "limit"
    start = time.perf_counter()

    def mix_key(_, args, output):
        return torch.lerp(output, prior[0], plan.alpha)

    def mix_value(_, args, output):
        return torch.lerp(output, prior[1].transpose(1, 2).reshape_as(output), plan.alpha)

    with torch.inference_mode():
        for turn in range(1, plan.passes + 1):
            if prior is not None and budget_ms is not None and (time.perf_counter() - start) * 1000 >= budget_ms:
                stop = "deadline"
                break
            check_device(ids.device)
            with ExitStack() as stack:
                if prior is not None:
                    stack.callback(module.k_norm.register_forward_hook(mix_key).remove)
                    stack.callback(module.v_proj.register_forward_hook(mix_value).remove)
                result = backbone(input_ids=ids, position_ids=positions, use_cache=True)
            if observe is not None:
                observe(turn, result.last_hidden_state)
            cache = result.past_key_values
            del result
            state = cache.deep if cache.deep is not None else cache.current[-1]
            del cache
            if prior is not None:
                error = sum((a.float() - b.float()).square().sum() for a, b in zip(state, prior))
                residuals.append(float(error.sqrt()))
                if not math.isfinite(residuals[-1]):
                    raise ValueError("non-finite state")
            prior = state
            if not fixed_passes and residuals and residuals[-1] <= atol:
                stop = "converged"
                break
        if not all(bool(t.isfinite().all()) for t in prior):
            raise ValueError("non-finite cache")
    return prior, {
        "stop": stop, "residuals": residuals, "passes": len(residuals) + 1,
        "layer_calls": len(backbone.layers) * (1 + len(residuals)), "output_tokens": 0,
        "retained_bytes": sum(t.numel() * t.element_size() for t in prior),
    }
