"""Opt-in TALA inference. Importing this module does not import PyTorch or acquire a device."""

from __future__ import annotations

import hashlib
import math
import os

from .tala_optional import numeric, upstream

REVISION = "78c96fcae40deaa9aa8009b86302e8647f457f2e"
LABELS = ("read", "filter", "compare", "verify")


_SOURCE_HASHES = {
    "__init__.py": "652443cb41e4f9429dd59b4b9adfea541cb7d47d41e29ea7f962b20aa540e9c6",
    "config.py": "8091d44f98b3f31acbfc5084fd3a4d33559bec5a52a5e1bda4d735f5a984470d",
    "baseline_config.py": "9a9d88d2187932ec3bc45aaacfff40bc18e56d6a5321d57b8a6eedc7d51b33dd",
    "models/__init__.py": "6f9d0b8a43226c6a8c79e9bd8de11479f6e1c9f660bb655f2ae1228de2ffb224",
    "models/components.py": "fa96f2a8a793058c2e2780b7fbd75c6fb75c8fd538c20362db36d50880a2cc00",
    "models/loop_transformer.py": "7f146b120ebda30d2cdabb3e7f2ecab022807bbba5cf9f2961a8f90a20747d0a",
    "models/baseline_transformer.py": "5c3f5f8499b7e7c0e7ebba458824dfdd30c61c0201a041866c3c904895409dbe",
    "models/attention/__init__.py": "130cb471acfeb809f3b925f2886fb78b0916bbf782b49cbec204fcf10f21911c",
    "models/attention/tala.py": "ea4a3ab05606c0851351647ade6ea07bfc55f395d83e016e210795ee78feca24",
    "models/attention/tala_swa.py": "c92fbbd58e7682923fa713a7912eb05fc7e846a5c41609782a87f0b077ff0a81",
    "models/attention/baselines.py": "8585db14c84259159ace12d016f326b215c07aec735ac4618aca42f367d79249",
}


def verify_upstream():
    """Check the installed model source against the pinned commit, accepting CRLF checkouts."""
    from importlib.util import find_spec
    from pathlib import Path

    spec = find_spec("tala")
    if spec is None or not spec.origin:
        raise RuntimeError("the pinned upstream TALA checkout is required")
    root = Path(spec.origin).resolve().parent
    for name, expected in _SOURCE_HASHES.items():
        raw = (root / name).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("upstream TALA revision mismatch in " + name)


_CACHE_PROFILES = {
    "paper": dict(layers=18, hidden=1152, base=704, stage=176, pos=32),
    "cerebellum_s": dict(layers=8, hidden=512, base=256, stage=64, pos=16),
}


def cache_budget(tokens=65536, rounds=4, scalar_bytes=2, *, window=None, profile="paper"):
    """Logical persistent cache budget for standard TALA and Sliding-Window Stage (tala_swa)."""
    if (
        type(tokens) is not int
        or not 1 <= tokens <= 2**24
        or type(rounds) is not int
        or not 1 <= rounds <= 16
        or type(scalar_bytes) is not int
        or scalar_bytes not in (1, 2, 4)
        or profile not in _CACHE_PROFILES
    ):
        raise ValueError("unsupported logical cache layout")
    if window is not None and (type(window) is not int or not 1 <= window <= tokens):
        raise ValueError("invalid sliding window size")
    spec = _CACHE_PROFILES[profile]
    layers = spec["layers"]
    base = spec["base"]
    stage = layers * rounds * spec["stage"]
    pos = layers * spec["pos"]
    latent = scalar_bytes * (base + stage + pos)
    vanilla = scalar_bytes * (layers * rounds * 2 * spec["hidden"] + pos)
    eff_stage_tokens = tokens if window is None else min(tokens, window)
    tala_total = scalar_bytes * (tokens * (base + pos) + eff_stage_tokens * stage)
    vanilla_total = tokens * vanilla
    return dict(
        profile=profile,
        tokens=tokens,
        window=window,
        rounds=rounds,
        bytes_per_scalar=scalar_bytes,
        base_scalars=base,
        stage_scalars=stage,
        positional_scalars=pos,
        tala_bytes_per_token=latent,
        effective_bytes_per_token=round(tala_total / tokens, 2),
        vanilla_bytes_per_token=vanilla,
        tala_bytes=tala_total,
        tala_mib=round(tala_total / (1024 * 1024), 2),
        vanilla_bytes=vanilla_total,
        vanilla_mib=round(vanilla_total / (1024 * 1024), 2),
        compression=vanilla_total / tala_total,
        source_revision=REVISION,
    )


def check_device(device):
    if str(device).startswith("cuda") and os.name == "nt":
        from chimera_tp.platform.gpu_reservation import workstation_gpu_reserved
        from chimera_tp.platform.nvcuda_ptx import NvCudaPtxEngine

        if workstation_gpu_reserved() or NvCudaPtxEngine.is_vip_gpu_focused()[0]:
            raise RuntimeError("workstation_gpu_reserved")


PORTABLE_INIT = "pcg64-u8x8-v1"


def _portable_weights(model):
    """Use raw PCG64 integers and exactly representable binary fractions across hosts."""
    np, _ = numeric()

    block = 1 << 18
    for name, parameter in model.named_parameters():
        dest = parameter.detach().numpy().reshape(-1)
        if name.endswith(".weight") and "norm" in name:
            dest.fill(1)
            continue
        seed = int.from_bytes(hashlib.sha256((PORTABLE_INIT + "/" + name).encode()).digest(), "big")
        rng = np.random.PCG64(seed)
        for offset in range(0, len(dest), block):
            n = min(block, len(dest) - offset)
            raw = rng.random_raw(n).view(np.uint8).reshape(n, 8)
            centered = raw.sum(axis=1, dtype=np.int16) - 1020
            dest[offset:offset + n] = centered.astype(np.float32) * (100 / 2**20)


def build_backbone(profile, rounds, device, initializer=PORTABLE_INIT, weight_mode="dense"):
    check_device(device)
    verify_upstream()
    _, torch = numeric()
    TALAConfig, LoopedTransformer, *_ = upstream()

    if type(rounds) is not int or not 1 <= rounds <= 16:
        raise ValueError("depth must be in 1..16")
    if profile == "paper":
        cfg = TALAConfig.paper_tala_l18().to_dict()
    elif profile == "tiny":
        cfg = dict(architecture="tala", vocab_size=64, num_layers=2, recursions=4,
                   hidden_size=32, num_heads=2, head_dim=16, position_dim=8,
                   ffn_hidden_size=80, group_span=2, base_width=16, stage_widths=[4] * 4,
                   context_length=32)
    else:
        raise ValueError("unknown model profile")
    cfg.update(recursions=rounds, stage_widths=[cfg["stage_widths"][0]] * rounds)
    # The portable model uses the upstream topology and a version-independent initializer.
    class PortableTransformer(LoopedTransformer):
        def _initialize(self):
            _portable_weights(self)

    if initializer not in (PORTABLE_INIT, "upstream"):
        raise ValueError("unknown backbone initializer")
    if weight_mode not in ("dense", "int4"):
        raise ValueError("unsupported weight precision")
    cls = PortableTransformer if initializer == PORTABLE_INIT else LoopedTransformer
    model = cls(TALAConfig.from_dict(cfg)).eval().requires_grad_(False)
    fingerprint = hashlib.sha256()
    for name, parameter in model.named_parameters():
        fingerprint.update(name.encode() + bytes(1))
        raw = parameter.detach().flatten()
        if initializer == "upstream":
            raw = raw[:16]  # identity format used by the initial compatibility trial
        fingerprint.update(memoryview(raw.numpy().astype("<f4", copy=False)).cast("B"))
    model.dense_parameter_count = model.parameter_count
    model.weight_mode = weight_mode
    if weight_mode == "int4":
        from .tala_int4 import compress

        compress(model)
        fingerprint.update(b"weight-only-symmetric-group64-v1")
        for name, tensor in model.named_buffers():
            if name.endswith((".packed", ".scale")):
                fingerprint.update(name.encode() + bytes(1))
                fingerprint.update(memoryview(tensor.numpy()).cast("B"))
    check_device(device)
    dtype = torch.float16 if str(device).startswith("cuda") else torch.float32
    return model.to(device=device, dtype=dtype), fingerprint.hexdigest()


def pooled_layers(model, ids, depth=None, *, base=None, resumed=None, on_boundary=None):
    """Yield a feature after each pass. Breaking the iterator avoids deeper layers."""
    _, torch = numeric()

    cfg = model.config
    maximum = cfg.recursions if depth is None else depth
    if type(maximum) is not int or not 1 <= maximum <= cfg.recursions:
        raise ValueError("invalid depth for this backbone")
    segment = torch.zeros_like(ids)
    pos = torch.arange(ids.size(1), device=ids.device).expand_as(ids)
    if resumed is None:
        start, hidden, memory = 1, model.embedding(ids), [None] * len(model.layers)
    else:
        start, hidden, memory = resumed
        if start > maximum or base is not None:
            raise ValueError("invalid resumed depth or redundant Base")
    cos, sin = model.rotary(pos, hidden.dtype)
    for r in range(start, maximum + 1):
        # Check workstation GPU reservation once per recursion boundary (4x vs 72x Win32 calls)
        check_device(ids.device)
        initial = hidden
        for index, layer in enumerate(model.layers):
            owner = index - index % cfg.group_span
            external = None if index == owner else memory[owner]["c1"]
            if r == 1 and index == 0 and base is not None:
                from .tala_neural_state import first_with_base

                hidden, memory[index] = first_with_base(layer, hidden, cos, sin, segment, base)
            else:
                hidden, memory[index] = layer(hidden, cos, sin, segment, r, memory[index],
                                              external_base=external)
        feature = model.output_norm(hidden)[:, -1].float()
        if on_boundary is not None and r < cfg.recursions:
            hidden = initial + model.update_norm(hidden - initial)
            on_boundary(r, hidden, memory)
            yield feature
        else:
            yield feature
            if r < maximum:
                hidden = initial + model.update_norm(hidden - initial)


def prediction_sets(calibration, alpha):
    from chimera_tp.platform.frontier.conformal_shield import AdaptiveConformal

    if not 0 < alpha < 1 or not 1 <= len(calibration) <= 16:
        raise ValueError("invalid calibrated stopping policy")
    # A union bound accommodates examining several depths on one example.
    return [AdaptiveConformal(alpha=alpha / len(calibration), calibration=s) for s in calibration]


def decide(model, ids, head, shields, *, base=None, resumed=None):
    """Return a singleton, or abstain at maximum depth. No external API call is made."""
    _, torch = numeric()

    if ids.shape[0] != 1 or len(shields) != model.config.recursions:
        raise ValueError("expected one request and one calibrated shield per depth")
    with torch.inference_mode():
        first = resumed[0] if resumed is not None else 1
        for depth, feature in enumerate(pooled_layers(model, ids, base=base, resumed=resumed), first):
            probabilities = head(feature).double().softmax(-1)[0].tolist()
            result = shields[depth - 1].labels(probabilities)
            if not result["escalate"]:
                return dict(label=LABELS[result["labels"][0]], depth=depth, abstained=False)
    return dict(label=None, depth=model.config.recursions, abstained=True)


def load_head(model, fingerprint, artifact):
    _, torch = numeric()

    cfg = model.config
    if (artifact.get("schema") != "chimera.tala.synthetic-head.v1" or artifact.get("revision") != REVISION
            or artifact.get("fingerprint") != fingerprint or artifact.get("config") != cfg.to_dict()
            or artifact.get("labels") != list(LABELS) or artifact.get("weight_mode", "dense") != model.weight_mode):
        raise ValueError("head and backbone identity disagree")
    head = torch.nn.Linear(cfg.hidden_size, len(LABELS))
    for name, target in head.state_dict().items():
        value = torch.tensor(artifact[name], dtype=torch.float32)
        if value.shape != target.shape or not torch.isfinite(value).all():
            raise ValueError("invalid trained head")
        target.copy_(value)
    calibration = artifact["calibration"]
    if (len(calibration) != cfg.recursions or any(not 2 <= len(s) <= 8192 or
            any(not math.isfinite(v) or not 0 <= v <= 1 for v in s) for s in calibration)):
        raise ValueError("invalid calibration scores")
    return head.to(model.embedding.weight.device).eval(), prediction_sets(calibration, artifact["alpha"])
