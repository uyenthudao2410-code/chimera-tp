"""Optional worker for Zefan-Cai/LastKV, with no downloads and no LM decoding."""

from __future__ import annotations

import hashlib
import math
import time
from pathlib import Path

import numpy as np

from ..tala_cerebellum import check_device
from .attention import KV, attention, rotated_attention
from .policy import Plan

REVISION = "cbc0bf67448540050bbf48fada0d87b25bc0ad9c"
_FILES = {
    "configuration.py": "5c72aba4a9320642fb6fe9331c1d36078a46b987ce762e2f45da7b6832934c46",
    "modeling.py": "b87a21065f389872e08bf5082283310c8a2b092e91eb0dc632f0bfdc073054b0",
    "__init__.py": "81f711acb67a27681537fa69b9d9c28fea557edd0902785533890a993d8e1cb8",
}


def checked_package():
    from importlib.util import find_spec

    package_spec = find_spec("lastkv.llm")
    if not package_spec or not package_spec.origin:
        raise ImportError("add llm/src from the pinned LastKV checkout to PYTHONPATH")
    root = Path(package_spec.origin).parent
    for name, digest in _FILES.items():
        if hashlib.sha256((root / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != digest:
            raise ValueError(f"expected LastKV llm/src at {REVISION}")

    import lastkv.llm as package
    return package


def _load(device, checkpoint):
    import torch

    package = checked_package()
    model_type = package.CustomRecurrentMarinAKV254ReuseKVForCausalLM
    if checkpoint:
        root = Path(checkpoint).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("expected a local checkpoint directory")
        model = model_type.from_pretrained(
            str(root), local_files_only=True, use_safetensors=True, attn_implementation="sdpa",
            dtype=torch.float16 if device == "cuda" else torch.float32,
        )
    else:
        config = package.CustomRecurrentMarinAKV254ReuseKVConfig(
            hidden_size=64, intermediate_size=128, num_attention_heads=4,
            num_key_value_heads=2, num_hidden_layers=24, head_dim=16,
            vocab_size=256, chunk_size=32, max_position_embeddings=1024,
            pad_token_id=0, bos_token_id=1, eos_token_id=None, attn_implementation="sdpa",
        )
        with torch.random.fork_rng(devices=[]):
            torch.random.default_generator.manual_seed(39)
            model = model_type(config)
    return model.model.eval().to(device)


def replay(backbone, ids, plan, *, atol=1e-5, budget_ms=None, observe=None):
    """Local adapter. Keep device reservation checks on every replay pass."""
    from .recurrence import evaluate

    return evaluate(backbone, ids, plan, check_device=check_device, atol=atol,
                    budget_ms=budget_ms, observe=observe)


def _long_attention(device):
    import torch

    rng = np.random.default_rng(39)
    pair = KV(*(rng.standard_normal((131072, 32), dtype=np.float32) for _ in range(2)))
    queries = rng.standard_normal((4, 32), dtype=np.float32)
    baseline = attention(queries, pair)
    calls = 0

    def compute(q, k, v):
        nonlocal calls
        check_device(device)
        q, k, v = [torch.from_numpy(a).to(device) for a in (q, k, v)]
        scores = (q @ k.T) / math.sqrt(k.shape[-1])
        calls += 1
        return (scores.softmax(1) @ v).cpu().numpy(), scores.logsumexp(1, keepdim=True).cpu().numpy()

    t = time.perf_counter()
    got = rotated_attention(queries, pair, seed=39, compute=compute)
    return {"keys": len(pair.k), "queries": len(queries), "width": 32, "blocks": calls,
            "elapsed_ms": (time.perf_counter() - t) * 1000,
            "max_abs_error": float(np.abs(got - baseline).max())}


def benchmark(*, device="cpu", checkpoint=None, token_ids=None, repeats=3, ring=None, budget_ms=None):
    """Measure baseline and replay on the same local model. Synchronize every measurement."""
    import torch
    import transformers

    if device not in ("cpu", "cuda") or not 1 <= repeats <= 25:
        raise ValueError("invalid device or sample count")
    check_device(device)
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable")
    if checkpoint and not token_ids:
        raise ValueError("supply token IDs from the local checkpoint's tokenizer")
    model = _load(device, checkpoint)
    tokens = list(range(1, 33)) if token_ids is None else token_ids
    if not tokens or any(type(x) is not int or not 0 <= x < model.config.vocab_size for x in tokens):
        raise ValueError("invalid input token IDs")
    ids = torch.tensor([tokens], device=device)
    baseline = Plan("single", 1, len(tokens), 1)
    observation = None
    loop = Plan("replay", 0.2, len(tokens), 10)
    if ring is not None:
        from .policy import read_policy

        observation = read_policy(ring, experiment=True)
        loop = Plan(**observation["plan"])
        if len(tokens) > loop.chunk_tokens:
            raise ValueError("token count exceeds the endocrine plan")
    replay(model, ids, baseline)

    def measure(plan):
        samples, peaks = [], []
        for _ in range(repeats):
            if device == "cuda":
                torch.cuda.synchronize()
                torch.cuda.reset_peak_memory_stats()
            t0 = time.perf_counter()
            state, info = replay(model, ids, plan, atol=1e-5, budget_ms=budget_ms)
            if device == "cuda":
                torch.cuda.synchronize()
                peaks.append(torch.cuda.max_memory_allocated())
            samples.append((time.perf_counter() - t0) * 1000)
            del state
        return {**info, "ms": samples, "median_ms": float(np.median(samples)),
                "peak_torch_allocated_bytes": max(peaks, default=None)}

    before = measure(baseline)
    after = measure(loop)
    long = None if ring is not None or budget_ms is not None else _long_attention(device)
    return {
        "ok": long is None or long["max_abs_error"] < 1e-5, "stage": "lab", "revision": REVISION,
        "alpha": loop.alpha, "atol": 1e-5, "max_passes": loop.passes, "policy": observation,
        "budget_ms_per_sample": budget_ms,
        "torch": torch.__version__, "transformers": transformers.__version__,
        "device": torch.cuda.get_device_name() if device == "cuda" else "cpu",
        "trained_checkpoint": bool(checkpoint), "backbone_parameters": sum(p.numel() for p in model.parameters()),
        "input_tokens": len(tokens), "layers": len(model.layers), "baseline": before, "replay": after,
        "orthogonal": long,
    }
