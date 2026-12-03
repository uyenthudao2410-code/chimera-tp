"""Data-only whole-sequence recursion checkpoints and model-bound token Base reuse."""

from __future__ import annotations

import hashlib

from .tala_spine import canonical
from .tala_optional import numeric, upstream
from .tala_cerebellum import REVISION, check_device


def _dtype(model):
    _, torch = numeric()

    dtype = model.embedding.weight.dtype
    if dtype not in (torch.float16, torch.float32):
        raise ValueError("checkpoint format supports little-endian float16/float32")
    return "<f2" if dtype == torch.float16 else "<f4"


def _bytes(tensor, dtype):
    a = tensor.detach().cpu().contiguous().numpy().astype(dtype, copy=False)
    return a.tobytes()


def _tensor(raw, dtype, shape, device):
    import math
    np, torch = numeric()

    if len(raw) != math.prod(shape) * np.dtype(dtype).itemsize:
        raise ValueError("neural object shape mismatch")
    data = np.frombuffer(raw, dtype=dtype).reshape(shape).copy()
    if not np.isfinite(data).all():
        raise ValueError("neural object contains a nonfinite value")
    return torch.from_numpy(data).to(device=device)


def token_bases(model, fingerprint, ids, rom):
    """Cache the first physical writer by token, model and dtype before positional encoding."""
    _, torch = numeric()

    if ids.ndim != 2 or ids.shape[0] != 1 or not 1 <= ids.shape[1] <= 256:
        raise ValueError("token Base lookup supports one sequence of length 1..256")
    cfg = model.config
    dtype = _dtype(model)
    stream = "neural-token-base:v1:" + fingerprint + ":" + dtype
    ids_list = ids[0].tolist()
    vectors, hits = {}, 0
    for token in dict.fromkeys(ids_list):
        name = str(token)
        try:
            raw = rom.get(rom.anchor(stream, name))
            hits += 1
        except KeyError:
            check_device(ids.device)
            with torch.inference_mode():
                x = model.embedding(torch.tensor([[token]], device=ids.device))
                layer = model.layers[0]
                tensor = layer.attention.banks["1"].write(layer.attn_in_norm(x))
                raw = _bytes(tensor, dtype)
            rom.pin_many(stream, [(name, raw)])
        vectors[token] = _tensor(raw, dtype, (cfg.base_width,), ids.device)
    return torch.stack([vectors[t] for t in ids_list]).unsqueeze(0), hits, len(vectors)


def first_with_base(layer, hidden, cos, sin, segment, base):
    """Use the upstream decoder, positional projection and single causal softmax at R1."""
    _, torch = numeric()
    _, _, apply_rope, attention, causal_document_mask = upstream()

    a = layer.attention
    x = layer.attn_in_norm(hidden)
    cfg = a.cfg
    pos = apply_rope(a.position_k(x).unsqueeze(1), cos.to(x.dtype), sin.to(x.dtype))
    memory = {"c1": base, "kr1": pos}
    k, v = a.banks["1"].decode(base)
    stage = a._stage_bank(1)
    if stage is not None:
        memory["s1"] = stage.write(x)
        sk, sv = stage.decode(memory["s1"])
        k, v = k + sk, v + sv
    query = a._query(x, cos, sin)
    key = torch.cat((k, pos.expand(-1, cfg.num_heads, -1, -1)), dim=-1)
    heads = attention(query, key, v, causal_document_mask(segment),
                      scale_dim=cfg.head_dim + cfg.position_dim, backend=cfg.backend, segment_ids=segment)
    hidden = hidden + layer.o_proj(heads.transpose(1, 2).reshape_as(hidden))
    return hidden + layer.mlp(layer.mlp_in_norm(hidden)), memory


def _identity(model, fingerprint, ids):
    if ids.ndim != 2 or ids.shape[0] != 1 or not 1 <= ids.size(1) <= 256:
        raise ValueError("checkpoint supports one sequence of length 1..256")
    return dict(revision=REVISION, model=fingerprint, dtype=_dtype(model), shape=list(ids.shape),
                config_sha256=hashlib.sha256(canonical(model.config.to_dict())).hexdigest(),
                tokens_sha256=hashlib.sha256(_bytes(ids, "<i8")).hexdigest())


def snapshot(rom, model, fingerprint, ids, depth, hidden, memory):
    """Store the post-update boundary. Past Stage tensors are dead at this whole-sequence boundary."""
    cfg = model.config
    if not 1 <= depth < cfg.recursions:
        raise ValueError("checkpoint must have a next recursion")
    identity = _identity(model, fingerprint, ids)
    d = identity["dtype"]
    owners = [(f"base:{i}", _bytes(memory[i]["c1"], d))
              for i in range(0, cfg.num_layers, cfg.group_span)]
    positions = [(f"pos:{i}", _bytes(m["kr1"], d)) for i, m in enumerate(memory)]
    stage_key = f"carry:{depth}"
    tensors = [*owners, *positions, (stage_key, _bytes(hidden, d))]
    payloads = [(name, hashlib.sha256(raw).hexdigest()) for name, raw in tensors]
    stream = "neural-pass:" + hashlib.sha256(canonical([identity, payloads])).hexdigest()
    pins = rom.pin_many(stream, tensors)
    return dict(schema="chimera.tala.neural-boundary.v1", identity=identity, depth=depth,
                bases=[pins[k] for k, _ in owners], positions=[pins[k] for k, _ in positions],
                carry=pins[stage_key])


def resume(rom, model, fingerprint, ids, manifest, expected_sha256):
    """Trust the caller's snapshot digest, then validate every referenced value and shape."""
    if (hashlib.sha256(canonical(manifest)).hexdigest() != expected_sha256 or
            manifest.get("schema") != "chimera.tala.neural-boundary.v1" or
            manifest.get("identity") != _identity(model, fingerprint, ids)):
        raise ValueError("neural checkpoint identity mismatch")
    cfg, depth = model.config, manifest["depth"]
    if (type(depth) is not int or not 1 <= depth < cfg.recursions or
            len(manifest["bases"]) != (cfg.num_layers+cfg.group_span-1)//cfg.group_span or
            len(manifest["positions"]) != cfg.num_layers):
        raise ValueError("invalid neural boundary layout")
    dims, dtype = list(ids.shape), _dtype(model)
    check_device(ids.device)
    bases = [_tensor(rom.get(key), dtype, (*dims, cfg.base_width), ids.device) for key in manifest["bases"]]
    memory = []
    for i, key in enumerate(manifest["positions"]):
        position = _tensor(rom.get(key), dtype, (1, 1, dims[1], cfg.position_dim), ids.device)
        memory.append(dict(c1=bases[i//cfg.group_span], kr1=position))
    hidden = _tensor(rom.get(manifest["carry"]), dtype, (*dims, cfg.hidden_size), ids.device)
    return depth+1, hidden, memory
