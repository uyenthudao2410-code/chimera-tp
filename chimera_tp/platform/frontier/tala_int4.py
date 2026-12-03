"""Opt-in, weight-only signed INT4 projections. Activations and tied embeddings stay floating point."""

from __future__ import annotations

from .tala_optional import numeric, numeric_status

_packages, _ = numeric_status()
torch = _packages[1] if _packages else None
_Module = torch.nn.Module if torch is not None else object


class PackedLinear(_Module):
    """Symmetric group-of-64 quantization with a binary16 scale for every output-row group."""

    group_size = 64

    def __init__(self, projection):
        numeric()
        super().__init__()
        if projection.bias is not None:
            raise ValueError("the TALA reference uses bias-free projections")
        self.in_features = projection.in_features
        self.out_features = projection.out_features
        groups = (self.in_features + self.group_size - 1) // self.group_size
        self.register_buffer("packed", torch.empty((self.out_features, groups * 32), dtype=torch.uint8))
        self.register_buffer("scale", torch.empty((self.out_features, groups, 1), dtype=torch.float16))
        with torch.no_grad():
            for start in range(0, self.out_features, 256):
                raw = projection.weight[start:start + 256].detach().float()
                padded = torch.nn.functional.pad(raw, (0, groups * self.group_size - self.in_features))
                chunk = padded.reshape(len(raw), groups, self.group_size)
                # Folds exact zeros to code 8; binary16 scales match the stored decoder.
                scales = (chunk.abs().amax(-1, keepdim=True) / 7).half()
                denominator = torch.where(scales > 0, scales, 1).float()
                codes = (chunk / denominator).round_().clamp_(-7, 7).to(torch.int16) + 8
                packed = (codes[..., ::2] | (codes[..., 1::2] << 4)).to(torch.uint8)
                stop = start + len(raw)
                self.packed[start:stop].copy_(packed.flatten(1))
                self.scale[start:stop].copy_(scales)

    def forward(self, x):
        # Only one projection is unpacked at a time on the selected device.
        codes = torch.stack((self.packed & 15, self.packed >> 4), dim=-1)
        values = codes.reshape(self.out_features, -1, self.group_size).to(x.dtype)
        values.sub_(8).mul_(self.scale)
        weight = values.flatten(1)[:, :self.in_features]
        return torch.nn.functional.linear(x, weight)


def compress(model):
    """Replace upstream projections before GPU transfer. Keep the shared embedding/LM head intact."""
    _, backend = numeric()
    for name, child in list(model.named_children()):
        if isinstance(child, backend.nn.Linear):
            setattr(model, name, PackedLinear(child))
        else:
            compress(child)


def packed_bytes(model):
    unique = {}
    for tensor in (*model.parameters(), *model.buffers()):
        storage = tensor.untyped_storage()
        unique[storage.data_ptr()] = storage.nbytes()
    return sum(unique.values())
