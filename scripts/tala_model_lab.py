"""Distil a synthetic four-action teacher onto readouts of the pinned TALA backbone."""

import argparse
import hashlib
import json
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.frontier import tala_cerebellum as tc


def examples(count, seed):
    rng = random.Random(seed)
    tokens, labels, kinds = [], [], []
    for _ in range(count):
        label = rng.randrange(4)
        mechanical = rng.random() < 0.75
        row = [rng.randrange(20, 60) for _ in range(6)]
        if mechanical:
            row[-1] = 4 + label
        else:
            row[0], row[-1] = 10 + label, 18
        tokens.append(row)
        labels.append(label)
        kinds.append(mechanical)
    return tokens, labels, kinds


def features(model, rows, device, batch=16):
    import torch

    chunks = []
    with torch.inference_mode():
        for start in range(0, len(rows), batch):
            ids = torch.tensor(rows[start:start + batch], device=device)
            chunks.append(torch.stack(list(tc.pooled_layers(model, ids))).cpu())
    return torch.cat(chunks, dim=1)


def probabilities(logits):
    return logits.double().softmax(-1)


def train(model, fingerprint, device, alpha):
    import torch

    x, y, _ = examples(192, 307)
    xc, yc, _ = examples(128, 491)
    union = set(map(tuple, x))
    if union.intersection(map(tuple, xc)):
        raise ValueError("training/calibration fixture overlap")
    # Train only the task readout. The public architecture supplies seeded,
    # frozen weights. No external model outputs, logs, source files or prompts.
    data = features(model, x, device)
    calibration = features(model, xc, device)
    head = torch.nn.Linear(model.config.hidden_size, len(tc.LABELS))
    teacher = torch.full((len(y), 4), 0.025)
    teacher.scatter_(1, torch.tensor(y)[:, None], 0.925)
    targets = teacher.repeat(data.shape[0], 1)
    opt = torch.optim.AdamW(head.parameters(), lr=0.007)
    losses = []
    for _ in range(80):
        logits = head(data.flatten(0, 1))
        loss = torch.nn.functional.kl_div(logits.log_softmax(-1), targets, reduction="batchmean")
        opt.zero_grad()
        loss.backward()
        opt.step()
        losses.append(loss.item())
    with torch.no_grad():
        p = probabilities(head(calibration))
        scores = (1 - p[:, torch.arange(len(yc)), torch.tensor(yc)]).tolist()
    artifact = dict(schema="chimera.tala.synthetic-head.v1", revision=tc.REVISION, profile=None,
                    config=model.config.to_dict(), labels=list(tc.LABELS), fingerprint=fingerprint,
                    alpha=alpha, calibration=scores, training_examples=len(x),
                    calibration_examples=len(xc), loss_first=losses[0], loss_last=losses[-1],
                    trainable_parameters=sum(p.numel() for p in head.parameters()))
    artifact.update({k: v.tolist() for k, v in head.state_dict().items()})
    return artifact


def evaluate(model, fingerprint, artifact, device, count):
    import torch

    head, shields = tc.load_head(model, fingerprint, artifact)
    x, y, kinds = examples(count, 793)
    prior = {tuple(r) for n, s in ((192, 307), (128, 491)) for r in examples(n, s)[0]}
    if prior.intersection(map(tuple, x)):
        raise ValueError("held-out fixture overlap")
    decisions = []
    for row in x:
        ids = torch.tensor([row], device=device)
        t0 = time.perf_counter_ns()
        pred = tc.decide(model, ids, head, shields)
        decisions.append(dict(**pred, ms=(time.perf_counter_ns() - t0) / 1e6))
    chosen = [(p, t) for p, t in zip(decisions, y) if not p["abstained"]]
    mechanical = [v for v, flag in zip(decisions, kinds) if flag]
    latencies = sorted(v["ms"] for v in decisions)
    return dict(held_out=count, accepted=len(chosen),
                wrong_accepted=sum(p["label"] != tc.LABELS[t] for p, t in chosen),
                abstained=count - len(chosen), mechanical=len(mechanical),
                mechanical_r1=sum(p["depth"] == 1 and not p["abstained"] for p in mechanical),
                depths=[p["depth"] for p in decisions], p50_ms=statistics.median(latencies),
                p95_ms=latencies[max(0, (95 * len(latencies) + 99) // 100 - 1)])


def run(args):
    if args.upstream:
        sys.path.insert(0, str(Path(args.upstream).resolve()))
    tc.check_device(args.device)
    import torch

    torch.manual_seed(292)
    torch.set_num_threads(2)
    if args.device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    artifact = json.loads(Path(args.checkpoint).read_text(encoding="utf-8")) if args.checkpoint else None
    initializer = artifact.get("initializer", "upstream") if artifact else tc.PORTABLE_INIT
    weight_mode = args.weight_mode or (artifact.get("weight_mode", "dense") if artifact else "dense")
    model, fingerprint = tc.build_backbone(args.profile, args.rounds, args.device, initializer, weight_mode)
    if artifact is None:
        artifact = train(model, fingerprint, args.device, 0.1)
        artifact["profile"] = args.profile
        artifact["initializer"] = initializer
        artifact["weight_mode"] = weight_mode
        if args.output:
            with Path(args.output).open("x", encoding="utf-8") as f:
                json.dump(artifact, f, allow_nan=False, separators=(",", ":"))
    encoded = json.dumps(artifact, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    from chimera_tp.platform.frontier.tala_int4 import packed_bytes

    result = dict(revision=tc.REVISION, weight_mode=weight_mode, model_storage_bytes=packed_bytes(model), profile=args.profile, torch=torch.__version__,
                  device=torch.cuda.get_device_name() if args.device == "cuda" else "cpu",
                  backbone_parameters=model.dense_parameter_count, trainable_parameters=artifact["trainable_parameters"],
                  inputs="synthetic_only", initializer=initializer, artifact_sha256=hashlib.sha256(encoded).hexdigest(),
                  training_kl=[artifact["loss_first"], artifact["loss_last"]],
                  training_examples=artifact["training_examples"], calibration_examples=artifact["calibration_examples"],
                  dtype=str(model.embedding.weight.dtype), fingerprint=fingerprint)
    result.update(evaluate(model, fingerprint, artifact, args.device, args.test_count))
    result["peak_allocated_bytes"] = torch.cuda.max_memory_allocated() if args.device == "cuda" else None
    result["elapsed_s"] = round(time.perf_counter() - t0, 3)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream", help="checkout of ddshif/TALA at the pinned revision")
    parser.add_argument("--profile", choices=("tiny", "paper"), default="tiny")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--weight-mode", choices=("dense", "int4"))
    parser.add_argument("--rounds", type=int, choices=range(1, 17), default=4)
    parser.add_argument("--test-count", type=int, choices=range(1, 257), default=64)
    parser.add_argument("--receipt", type=Path, help="save the measurements to a new JSON file")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--checkpoint")
    group.add_argument("--output")
    args = parser.parse_args()
    if args.receipt and args.receipt.exists():
        parser.error("receipt must be a new path")
    result = run(args)
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2, allow_nan=False)
    print(json.dumps(result, allow_nan=False))
