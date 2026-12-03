"""Check live token Base permutation and exact R3 to R4 continuation against pinned upstream."""

import argparse
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.frontier import tala_cerebellum as tc, tala_neural_state as state
from chimera_tp.platform.frontier import tala_delta
from chimera_tp.platform.frontier.tala_rom import AnchorROM
from chimera_tp.platform.frontier.tala_spine import canonical


def run(upstream, profile, device, rounds):
    sys.path.insert(0, str(upstream))
    tc.check_device(device)
    import torch

    torch.set_num_threads(2)
    model, fingerprint = tc.build_backbone(profile, rounds, device)
    seq = torch.tensor([[33, 46, 33, 25, 39, 5]], device=device)
    with tempfile.TemporaryDirectory() as tmp, AnchorROM(Path(tmp)/"first") as a, AnchorROM(
            Path(tmp)/"second") as b, torch.inference_mode():
        base, cold_hits, unique = state.token_bases(model, fingerprint, seq, a)
        perm = torch.tensor([4, 0, 2, 5, 1, 3], device=device)
        reordered, warm_hits, _ = state.token_bases(model, fingerprint, seq[:,perm], a)
        if not torch.equal(reordered, base[:,perm]):
            raise ArithmeticError("cache changed under permutation")
        native = list(tc.pooled_layers(model, seq))[-1]
        features = list(tc.pooled_layers(model, seq, base=base))
        exact = features[-1]
        pos = torch.arange(seq.size(1), device=device).expand_as(seq)
        _, hidden = model(seq, torch.zeros_like(seq), pos, return_hidden=True)
        native_error = (native - model.output_norm(hidden)[:, -1].float()).abs().max().item()
        cache_error = (native-exact).abs().max().item()
        manifests = []
        def capture(depth, carry, memory):
            if depth in (1,3):
                manifests.append(state.snapshot(a, model, fingerprint, seq, depth, carry, memory))
        list(tc.pooled_layers(model, seq, 3, base=base, on_boundary=capture))
        first, third = manifests
        cold_objects = sorted(set(first["bases"] + first["positions"]))
        # Synchronize the stable Base and position keys first, then only the
        # live post-update carry. Prior per-round stages are dead for this task.
        for key in cold_objects:
            manifest, compressed = a.export(key)
            b.receive(manifest, compressed, expected_work=key, expected_output=key)
        key = third["carry"]
        manifest, carry = a.export(key)
        b.receive(manifest, carry, expected_work=key, expected_output=key)
        expected = tala_delta.digest(canonical(third))
        reopened = state.resume(b, model, fingerprint, seq, third, expected)
        remaining = list(tc.pooled_layers(model, seq, resumed=reopened))
        diff = (remaining[-1] - exact).abs().max().item()
        if diff != 0 or native_error != 0 or cache_error > 0.05 or cold_hits or warm_hits != unique:
            raise ArithmeticError(f"neural parity failed: {diff=}, {native_error=}, {cache_error=}")
        try:
            state.resume(b, model, fingerprint, seq.flip(1), third, expected)
        except ValueError:
            rejected = True
        else:
            raise ArithmeticError("failed to reject a different token order")
        return dict(device=str(model.embedding.weight.device), profile=profile, rounds=rounds,
                    model_sha256=fingerprint, token_base_unique=unique, cold_hits=cold_hits,
                    permuted_hits=warm_hits, resume_after=3, resumed_rounds=len(remaining),
                    native_max_abs_error=native_error, cached_base_max_abs_error=cache_error,
                    resume_max_abs_error=diff, reordered_checkpoint_rejected=rejected,
                    shared_object_count=len(cold_objects),
                    cold_tensor_bytes=sum(len(a.get(k)) for k in cold_objects),
                    new_raw_carry_bytes=len(a.get(key)), compressed_carry_bytes=len(carry),
                    manifest_bytes=len(canonical(third)), input_tokens=seq.numel())


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--upstream", type=Path, required=True)
    p.add_argument("--profile", choices=("tiny", "paper"), default="tiny")
    p.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    p.add_argument("--rounds", type=int, choices=range(4,17), default=4)
    p.add_argument("--receipt", type=Path)
    args=p.parse_args()
    result=run(args.upstream, args.profile, args.device, args.rounds)
    if args.receipt:
        with args.receipt.open("x",encoding="utf-8") as f:
            json.dump(result,f,indent=2)
    print(json.dumps(result))
