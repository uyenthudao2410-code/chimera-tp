"""Run the fixed 8B quality comparison on a small local GPU, one decoder layer at a time."""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

if __package__:
    from ..tala_cerebellum import check_device
    from .cloud_trial import FILES, MODEL, REV, paired_stats, prompts
else:
    # Loaded by the standalone, digest-checked Colab job.
    from cloud_trial import FILES, MODEL, REV, paired_stats, prompts, gpu_guard as check_device


def check_weights(root):
    for name, digest in FILES.items():
        with (root / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError(f"unexpected checksum for {name}")
    index = json.loads((root / "model.safetensors.index.json").read_bytes())
    if (set(index["weight_map"].values()) != {k for k in FILES if k.endswith(".safetensors")}
            or index["metadata"]["total_parameters"] != 8030269952):
        raise ValueError("unexpected LastKV tensor manifest")
    return index


class Stream:
    """No AutoModel download, device map, model-specific generated code or disk swapping."""

    def __init__(self, cfg, get_tensor, device, dtype):
        from lastkv.llm.modeling import LlamaRMSNorm, LlamaRotaryEmbedding

        self.cfg = cfg
        self.get = get_tensor
        self.device = device
        self.dtype = dtype
        self.rotary = LlamaRotaryEmbedding(config=cfg).to(device)
        self.norm = LlamaRMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)
        self.norm.load_state_dict({"weight": self._load("model.norm.weight")}, assign=True)
        self.norm.eval()

    def _load(self, name):
        return self.get(name).to(device=self.device, dtype=self.dtype)

    def layer(self, index):
        import torch
        from lastkv.llm.modeling import LastKVDecoderLayer

        with torch.device("meta"):
            layer = LastKVDecoderLayer(self.cfg, index)
        state = {k: self._load(f"model.layers.{index}.{k}") for k in layer.state_dict()}
        layer.load_state_dict(state, strict=True, assign=True)
        return layer.eval()

    def embed(self, ids):
        import torch

        # Gather only requested vocabulary rows from the CPU memory map.
        weight = self.get("model.embed_tokens.weight")
        return torch.nn.functional.embedding(ids.cpu(), weight).to(self.device, self.dtype)

    def logits(self, hidden, *, block=4096):
        import torch

        # Tile the vocabulary projection. Keep the full softmax denominator.
        head = self.get("lm_head.weight")
        pieces = []
        for slab in head.split(block, dim=0):
            check_device(self.device)
            pieces.append(torch.nn.functional.linear(hidden, slab.to(self.device, self.dtype)).float())
        return torch.cat(pieces, dim=-1)

    def step(self, buffers, prior, *, alpha=0.2):
        """All batches fit in a single chunk each. Preserve only the final KV per batch."""
        import torch
        from lastkv.llm import LastKVCache

        current = list(buffers)
        if not current or prior is not None and len(prior) != len(current):
            raise ValueError("mismatched batch count")
        if any(not 0 < b.shape[1] <= self.cfg.chunk_size for b in current):
            raise ValueError("only single-chunk, unpadded batches supported")
        rotary = [self.rotary(b, torch.arange(b.shape[1], device=self.device)[None, :]) for b in current]
        last = []
        for i in range(self.cfg.num_hidden_layers):
            check_device(self.device)
            if str(self.device).startswith("cuda"):
                # Reusable allocator pages count as free for the next layer.
                available = torch.cuda.mem_get_info()[0]
                available += torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
                if available < 950 * 1024**2:
                    raise RuntimeError("insufficient GPU headroom for 8B streaming")
            layer = self.layer(i)
            for j, hidden in enumerate(current):
                cache = LastKVCache(self.cfg.num_hidden_layers, self.cfg.chunk_size)
                with ExitStack() as cleanup:
                    if i == 0 and prior is not None:
                        key, value = prior[j]
                        attn = layer.self_attn

                        def blend_k(_module, _inputs, result, old=key):
                            return torch.lerp(result, old, alpha)

                        def blend_v(_module, _inputs, result, old=value):
                            return torch.lerp(result, old.transpose(1, 2).reshape_as(result), alpha)

                        cleanup.callback(attn.k_norm.register_forward_hook(blend_k).remove)
                        cleanup.callback(attn.v_proj.register_forward_hook(blend_v).remove)
                    current[j] = layer(hidden, rotary[j], cache)
                if i + 1 == self.cfg.num_hidden_layers:
                    last.append(cache.current[i])
                del cache
            del layer
        return self.norm(torch.cat([x[:, -1, :] for x in current])), last


def _batches(cfg, tokenizer):
    import torch

    groups = defaultdict(list)
    for label, prompt, answer in prompts():
        prefix = tokenizer.encode(prompt, add_special_tokens=False).ids
        full = tokenizer.encode(prompt + answer, add_special_tokens=False).ids
        if full[:-1] != prefix:
            raise ValueError("invalid single-token label")
        groups[len(prefix)].append((label, [cfg.bos_token_id, *prefix], full[-1]))
    for group in groups.values():
        for offset in range(0, len(group), 8):
            part = group[offset:offset + 8]
            yield torch.tensor([x[1] for x in part]), [(x[0], x[2]) for x in part]


def _evaluate(stream, batches, *, progress=None):
    import torch

    buffers = [stream.embed(ids) for ids, _ in batches]
    labels = [pair for _, pairs in batches for pair in pairs]
    targets = torch.tensor([x[1] for x in labels], device=stream.device)
    results = {}
    prior = None
    residuals = []
    times = []
    for depth in range(1, 11):
        start = time.perf_counter()
        hidden, cache = stream.step(buffers, prior)
        if not bool(torch.isfinite(hidden).all()):
            raise ValueError("non-finite decoder state")
        if prior is not None:
            err = sum((a.float() - b.float()).square().sum()
                      for new, old in zip(cache, prior) for a, b in zip(new, old))
            residuals.append(float(err.sqrt()))
            if not math.isfinite(residuals[-1]):
                raise ValueError("non-finite KV")
        prior = cache
        if depth in (1, 3, 5, 10):
            logits = stream.logits(hidden)
            nll = torch.nn.functional.cross_entropy(logits, targets, reduction="none").tolist()
            correct = (logits.argmax(-1) == targets).tolist()
            results[depth] = [(entry[0], hit, loss) for entry, hit, loss in zip(labels, correct, nll)]
            del logits
        if str(stream.device).startswith("cuda"):
            torch.cuda.synchronize()
        times.append(time.perf_counter() - start)
        if progress:
            progress(depth, times[-1])
    return {"depths": paired_stats(results), "residuals": residuals, "pass_s": times,
            "alpha": 0.2, "metric": "next_token_full_vocabulary_top1_and_nll",
            "corpus_sha256": hashlib.sha256(json.dumps(list(prompts())).encode()).hexdigest()}


def run_streamed(package, root, sources, *, progress=None):
    import torch
    from safetensors import safe_open
    from tokenizers import Tokenizer

    check_device("cuda")
    cfg = package.CustomRecurrentMarinAKV254ReuseKVConfig.from_pretrained(str(root), local_files_only=True)
    cfg._attn_implementation = "sdpa"
    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    torch.cuda.reset_peak_memory_stats()
    with ExitStack() as stack, torch.inference_mode():
        shards = {name: stack.enter_context(safe_open(str(root / name), framework="pt", device="cpu"))
                  for name in sorted(set(sources.values()))}

        def read(key):
            return shards[sources[key]].get_tensor(key)

        stream = Stream(cfg, read, "cuda", torch.float16)
        return _evaluate(stream, list(_batches(cfg, tokenizer)), progress=progress)


def quality(checkpoint, *, progress=None):
    import torch
    import transformers

    from .... import __version__
    from .upstream import REVISION, checked_package

    check_device("cuda")
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for the local streamed comparison")
    package = checked_package()
    start = time.perf_counter()
    root = Path(checkpoint).resolve(strict=True)
    manifest = check_weights(root)
    trial = run_streamed(package, root, manifest["weight_map"], progress=progress)
    config = json.loads((root / "config.json").read_bytes())
    return {
        "ok": True, "kind": "local_streamed_quality", "stage": "lab", "auto_activated": False,
        "source": REVISION, "model": MODEL, "revision": REV, "dtype": "float16",
        "parameters": manifest["metadata"]["total_parameters"], "validated_files": len(FILES),
        "layers": config["num_hidden_layers"], "gpu": torch.cuda.get_device_name(),
        "torch": str(torch.__version__), "transformers": transformers.__version__, "chimera_tp": __version__,
        "peak_allocated_bytes": torch.cuda.max_memory_allocated(),
        "peak_reserved_bytes": torch.cuda.max_memory_reserved(),
        "elapsed_s": time.perf_counter() - start, "quality": trial,
    }
