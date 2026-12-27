"""Fixed workload sent to an ephemeral Colab GPU. No prompts or data from the host."""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

MODEL = "ZefanCai/LastKV-LLM-8B-Base"
REV = "c3c68a80a523a1bcb75f15582139bac9745069bd"
FILES = {
    "config.json": "29341ef8dfc3643b5ffaabeccadcf9b0aa08a51bf40db4db5b88a7b2cc8a5912",
    "model.safetensors.index.json": "a6f35e65ee070226f6918eede8a010f04c7b8f5c52412d61e9cb2d68774a17aa",
    "tokenizer.json": "6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b",
    "model-00001-of-00004.safetensors": "edeb9a2dc18ed544e1a35c9ad204cad021d88d63443f847ae1b253a2b3594763",
    "model-00002-of-00004.safetensors": "27a968cda38b2d361736088e5cb90af74b8122df149a522c48a06a4e93aef8bf",
    "model-00003-of-00004.safetensors": "97530e2dc84369072ee91ea4e1a8c39b8a1878ea8fcbcf174e680618ccae3613",
    "model-00004-of-00004.safetensors": "efc0ac288cc8ebb66c17143cdccbe89eab85c3817135f09d5ccb5f922356ed2c",
}


def download(name):
    import requests

    root = Path("weights")
    root.mkdir(exist_ok=True)
    url = f"https://huggingface.co/{MODEL}/resolve/{REV}/{name}?download=true"
    digest = hashlib.sha256()
    with requests.get(url, stream=True, timeout=(12, 60)) as response:
        if response.status_code != 200:
            raise RuntimeError(f"public_checkpoint_http_{response.status_code}")
        with (root / name).open("xb") as dest:
            for part in response.iter_content(4 << 20):
                dest.write(part)
                digest.update(part)
    if digest.hexdigest() != FILES[name]:
        raise ValueError("checkpoint_digest")
    print("OURO_PROGRESS=verified_" + name, flush=True)


def prompts():
    """Balanced copy, associative retrieval and arithmetic, each with 32 held-out digits."""
    rng = random.Random(717)
    digits = list(range(10)) * 3 + [3, 7]
    for family in ("copy", "lookup", "addition"):
        rng.shuffle(digits)
        for case, answer in enumerate(digits):
            if family == "copy":
                a, b = divmod(case, 10)
                example = f"Input: {a}. Output: {a}\nInput: {b}. Output: {b}\n"
                text = example + f"Input: {answer}. Output: "
            elif family == "lookup":
                names = list("ABCDEFGH")
                key = rng.choice(names)
                values = {n: rng.randrange(10) for n in names}
                values[key] = answer
                table = ", ".join(f"{n}={v}" for n, v in values.items())
                text = f"A=2, B=1, C=4. B is 1.\n{table}. {key} is "
            else:
                first = rng.randint(0, answer)
                a, b = divmod(case, 10)
                text = f"{a} + 2 = {a + 2}\n{b} + 0 = {b}\n{first} + {answer - first} = "
            yield family, text, str(answer)


def paired_stats(items):
    """Compare the same labeled cases at every depth, without sampling vocabulary tokens."""
    baseline = items[1]
    if not baseline or any(len(v) != len(baseline) for v in items.values()):
        raise ValueError("unpaired_observations")
    stats = {}
    for depth, values in items.items():
        hits = [int(row[1]) for row in values]
        nll = [float(row[2]) for row in values]
        if any(not math.isfinite(x) or x < 0 for x in nll):
            raise ValueError("non_finite_loss")
        stats[str(depth)] = {
            "n": len(hits), "correct": sum(hits), "mean_nll": statistics.mean(nll),
            "wins": sum(new and not prev[1] for new, prev in zip(hits, baseline)),
            "losses": sum(prev[1] and not new for new, prev in zip(hits, baseline)),
            "family_hits": {f: sum(int(ok) for label, ok, _ in values if label == f)
                            for f in ("copy", "lookup", "addition")},
        }
    return stats


def gpu_guard(device):
    if str(device).split(":")[0] != "cuda":
        raise RuntimeError("cuda_required")


def evaluate_cases(model, tokenizer):
    import torch
    from recurrence import evaluate

    rows = defaultdict(list)
    corpus = list(prompts())
    for family, text, answer in corpus:
        prefix = tokenizer.encode(text, add_special_tokens=False).ids
        complete = tokenizer.encode(text + answer, add_special_tokens=False).ids
        if complete[:-1] != prefix or len(complete) != len(prefix) + 1:
            raise RuntimeError("unexpected_label_tokenization")
        ids = [model.config.bos_token_id, *prefix]
        rows[len(ids)].append((family, ids, complete[-1]))
    samples = defaultdict(list)
    elapsed = []
    errors = []
    plan = SimpleNamespace(passes=10, alpha=0.2)
    for batch in rows.values():
        for start in range(0, len(batch), 8):
            group = batch[start:start + 8]
            ids = torch.tensor([x[1] for x in group], device="cuda")
            target = torch.tensor([x[2] for x in group], device="cuda")

            def observe(turn, hidden):
                if turn not in (1, 3, 5, 10):
                    return
                logits = model.lm_head(hidden[:, -1]).float()
                losses = torch.nn.functional.cross_entropy(logits, target, reduction="none").tolist()
                correct = (logits.argmax(-1) == target).tolist()
                samples[turn].extend((row[0], hit, loss) for row, hit, loss in zip(group, correct, losses))

            torch.cuda.synchronize()
            t0 = time.perf_counter()
            _, info = evaluate(model.model, ids, plan, atol=0, check_device=gpu_guard,
                               observe=observe, fixed_passes=True)
            torch.cuda.synchronize()
            elapsed.append((time.perf_counter() - t0) * 1000)
            errors.append(info["residuals"][-1])
    return {
        "depths": paired_stats(samples), "batch_ms": elapsed, "batch_residuals": errors,
        "corpus_sha256": hashlib.sha256(json.dumps(corpus).encode()).hexdigest(),
        "alpha": plan.alpha, "metric": "next_token_full_vocabulary_top1_and_nll",
    }


def smoke():
    import torch
    from lastkv.llm import CustomRecurrentMarinAKV254ReuseKVConfig as Config
    from lastkv.llm import CustomRecurrentMarinAKV254ReuseKVForCausalLM as Model
    from recurrence import evaluate

    torch.manual_seed(39)
    cfg = Config(hidden_size=64, intermediate_size=128, num_attention_heads=4, num_key_value_heads=2,
                 num_hidden_layers=24, head_dim=16, vocab_size=256, chunk_size=32,
                 max_position_embeddings=1024, pad_token_id=0, bos_token_id=1,
                 eos_token_id=None, attn_implementation="sdpa")
    model = Model(cfg).model.eval().cuda()
    ids = torch.arange(1, 33, device="cuda")[None, :]
    measures = {}
    for depth in (1, 10):
        plan = SimpleNamespace(passes=depth, alpha=0.2)
        evaluate(model, ids, plan, check_device=gpu_guard)
        times = []
        for _ in range(5):
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
            start = time.perf_counter()
            state, metrics = evaluate(model, ids, plan, check_device=gpu_guard)
            torch.cuda.synchronize()
            times.append((time.perf_counter() - start) * 1000)
            del state
        measures[str(depth)] = {**metrics, "median_ms": statistics.median(times),
                                "peak_bytes": torch.cuda.max_memory_allocated()}
    return measures


def run(kind):
    import torch
    import transformers
    from lastkv.llm import load_model
    from tokenizers import Tokenizer

    if not torch.cuda.is_available():
        raise RuntimeError("cuda_required")
    result = {"kind": kind, "gpu": torch.cuda.get_device_name(),
              "torch": str(torch.__version__), "transformers": transformers.__version__,
              "gpu_bytes": torch.cuda.get_device_properties(0).total_memory}
    result["smoke"] = smoke()
    print("OURO_SMOKE=" + json.dumps(result, allow_nan=False), flush=True)
    if kind == "quality":
        streamed = "T4" in result["gpu"]
        if not streamed and (result["gpu_bytes"] < 20 * 1024**3 or not torch.cuda.is_bf16_supported()):
            raise RuntimeError("insufficient_gpu")
        torch.cuda.empty_cache()
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(download, FILES))
        result.update(model=MODEL, revision=REV, validated_files=len(FILES))
        if streamed:
            import lastkv.llm as package
            from streamed import run_streamed

            root = Path("weights")
            manifest = json.loads((root / "model.safetensors.index.json").read_bytes())
            cfg = json.loads((root / "config.json").read_bytes())
            result.update(parameters=manifest["metadata"]["total_parameters"],
                          layers=cfg["num_hidden_layers"], dtype="float16", execution="streamed")

            def progress(depth, elapsed):
                print(f"OURO_PROGRESS=pass_{depth}", flush=True)

            result["quality"] = run_streamed(package, root, manifest["weight_map"], progress=progress)
        else:
            model = load_model("weights", device="cuda", dtype=torch.bfloat16)
            tokenizer = Tokenizer.from_file("weights/tokenizer.json")
            result.update(parameters=sum(t.numel() for t in model.parameters()),
                          layers=len(model.model.layers), dtype="bfloat16", execution="resident")
            result["quality"] = evaluate_cases(model, tokenizer)
        result["peak_bytes"] = torch.cuda.max_memory_allocated()
    return result
