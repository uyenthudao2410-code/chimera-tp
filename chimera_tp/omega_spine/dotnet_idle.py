"""One in-memory build receipt for the pause between two agent turns.

No files, process handles, exit status or test outcomes are retained. The SDK
must be resolved again and the selected graph's products must be re-hashed by
the normal build path before any reuse. The inventory is a membership digest,
including the skip mask, against which a new test execution is checked.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

from .dotnet_artifacts import Product, Proof
from .dotnet_graph import BuildIdentity

_PLAIN_LIMIT = 1 << 20
_PACKED_LIMIT = 256 << 10


def _fields(item):
    if isinstance(item, Path):
        return str(item)
    if isinstance(item, Product):
        return (item.target, item.intermediate, item.refint, item.reference, item.supplementary,
                item.generated, item.portable)
    raise TypeError(type(item).__name__)


def _encode(proof: Proof) -> bytes | None:
    if len(proof.files) > 4096 or len(proof.products) > 64:
        return None
    record = (proof.inputs, proof.products, proof.references, proof.binaries, proof.stamp,
              tuple(proof.files.items()), proof.commands, proof.inventory)
    encoder = json.JSONEncoder(default=_fields, separators=(",", ":"), allow_nan=False)
    raw = bytearray()
    for chunk in encoder.iterencode(record):
        if len(raw) + len(chunk) > _PLAIN_LIMIT:
            return None
        raw.extend(chunk.encode("ascii"))
    packed = zlib.compress(raw, 1)
    return packed if len(packed) <= _PACKED_LIMIT else None


def _decode(data: bytes) -> Proof:
    inflater = zlib.decompressobj()
    raw = inflater.decompress(data, _PLAIN_LIMIT + 1)
    if len(raw) > _PLAIN_LIMIT or not inflater.eof or inflater.unused_data:
        raise ValueError("invalid idle receipt")
    inputs, products, references, binaries, stamp, files, commands, inventory = json.loads(raw)
    reconstructed = {}
    for name, item in products.items():
        target, intermediate, refint, reference, extra, generated, portable = item
        reconstructed[name] = Product(
            Path(target), Path(intermediate), Path(refint), Path(reference),
            tuple(map(Path, extra)), tuple((Path(path), digest) for path, digest in generated), portable,
        )
    return Proof(inputs, reconstructed, references, binaries, stamp,
                 {Path(path): digest for path, digest in files},
                 {name: tuple(args) for name, args in commands.items()}, inventory)


@dataclass(frozen=True)
class ParkedBuild:
    key: BuildIdentity
    expires: float
    data: bytes
    checksum: bytes

    @classmethod
    def pack(cls, key, proof, lifetime: float):
        if (lifetime <= 0 or os.environ.get("CHIMERA_DOTNET_RESUME") == "0"
                or not isinstance(key, BuildIdentity) or not key.workspace or not isinstance(proof, Proof)
                or not key.tests or set(key.tests) != proof.inventory.keys()):
            return None
        try:
            data = _encode(proof)
            if data is not None:
                return cls(key, time.monotonic() + lifetime, data, hashlib.sha256(data).digest())
        except (TypeError, ValueError, OverflowError, RecursionError, zlib.error):
            pass
        return None

    def restore(self, key: BuildIdentity) -> Proof | None:
        if (self.key != key or time.monotonic() >= self.expires or os.environ.get("CHIMERA_DOTNET_RESUME") == "0"
                or len(self.data) > _PACKED_LIMIT or hashlib.sha256(self.data).digest() != self.checksum):
            return None
        try:
            return _decode(self.data)
        except (TypeError, ValueError, AttributeError, OverflowError, RecursionError, zlib.error):
            return None
