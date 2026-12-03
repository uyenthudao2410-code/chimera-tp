"""Count unique live cache storages from the two upstream models on the same device."""

import argparse
import gc
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.frontier import tala_cerebellum as tc


def measure(factory, device, tokens):
    import torch

    tc.check_device(device)
    model = factory().eval().to(device=device, dtype=torch.float16)
    storage_by_layer = {}
    def capture(layer_id):
        def hook(_layer, _args, result):
            # Keep the actual memory dictionaries alive until all layers finish.
            storage_by_layer[layer_id] = result[1]
        return hook

    hooks = [layer.register_forward_hook(capture(i)) for i, layer in enumerate(model.layers)]
    guards = [layer.register_forward_pre_hook(lambda *_: tc.check_device(device)) for layer in model.layers]
    ids = (torch.arange(tokens, device=device).reshape(1, -1) + 3) % model.config.vocab_size
    with torch.inference_mode():
        model(ids, torch.zeros_like(ids), torch.arange(tokens, device=device).reshape(1, -1))
    backing = {}
    for memory in storage_by_layer.values():
        for tensor in memory.values():
            s = tensor.untyped_storage()
            backing[s.data_ptr()] = s.nbytes()
    for handle in hooks + guards:
        handle.remove()
    return dict(allocated_storage_bytes=sum(backing.values()), unique_storages=len(backing),
                per_token=sum(backing.values()) / tokens, parameters=model.parameter_count)


def experiment(upstream, tokens, device):
    sys.path.insert(0, str(upstream))
    tc.check_device(device)
    import torch
    from tala.config import TALAConfig
    from tala.baseline_config import BaselineConfig
    from tala.models.loop_transformer import LoopedTransformer
    from tala.models.baseline_transformer import BaselineLoopedTransformer

    torch.set_num_threads(2)
    cfg = TALAConfig.paper_tala_l18()
    common = {k: v for k, v in cfg.to_dict().items() if k in BaselineConfig.__dataclass_fields__}
    common.update(architecture="vanilla_lt")
    baseline = BaselineConfig.from_dict(common)
    vanilla = measure(lambda: BaselineLoopedTransformer(baseline), device, tokens)
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
    tala = measure(lambda: LoopedTransformer(cfg), device, tokens)
    theoretical = tc.cache_budget(tokens)
    if (tala["allocated_storage_bytes"] != theoretical["tala_bytes"] or
            vanilla["allocated_storage_bytes"] != theoretical["vanilla_bytes"]):
        raise ArithmeticError("observed storage disagrees with the published logical layout")
    return dict(device=torch.cuda.get_device_name() if device == "cuda" else device, tokens=tokens,
                revision=tc.REVISION, dtype="float16", tala=tala, vanilla=vanilla,
                ratio=vanilla["per_token"] / tala["per_token"], torch=torch.__version__)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--upstream", required=True, type=Path)
    p.add_argument("--tokens", type=int, choices=range(1, 257), default=8)
    p.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    p.add_argument("--receipt", type=Path)
    args = p.parse_args()
    result = experiment(args.upstream, args.tokens, args.device)
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2)
    print(json.dumps(result))
