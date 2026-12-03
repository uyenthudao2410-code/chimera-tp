"""Range proofs for private A/B durations. Load libsecp256k1-zkp only in the short-lived helper."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

SCHEME = "secp256k1-zkp/ab15/v1"
# Prove positive durations and a nonnegative margin, with a fixed public interval per value.
RANGES = ((1, 48), (1, 48), (0, 56))


def _context(metadata, commitments, index):
    message = [SCHEME, metadata, commitments, index]
    return hashlib.blake2s(json.dumps(message, separators=(",", ":"), sort_keys=True).encode()).digest()


def _prove(lib, generator, metadata, times):
    a, b = times
    if any(type(t) is not int or not 1 <= t < 2**48 for t in (a, b)):
        raise ValueError("duration_out_of_range")
    margin = 17 * a - 20 * b
    if margin < 0:
        raise ValueError("insufficient_gain")
    x, y = os.urandom(32), os.urandom(32)
    # The native blind sum makes 17 commitments to A balance 20 to B plus one to the margin.
    values = [a] * 17 + [b] * 20 + [margin]
    blind_margin = lib.pedersen_blind_generator_blind_sum(
        values, [bytes(32)] * len(values), [x] * 17 + [y] * 20 + [bytearray(32)], 17)
    amounts = (a, b, margin)
    blinds = (x, y, blind_margin)
    points = [lib.pedersen_commit(r, v, generator) for r, v in zip(blinds, amounts)]
    commitments = [lib.pedersen_commitment_serialize(point).hex() for point in points]
    ranges = []
    for i, (low, bits) in enumerate(RANGES):
        raw = lib.rangeproof_sign(os.urandom(32), amounts[i], points[i], blinds[i], b"",
                                  _context(metadata, commitments, i), generator,
                                  min_value=low, exp=0, min_bits=bits)
        ranges.append(base64.b64encode(raw).decode("ascii"))
    return {"scheme": SCHEME, "commitments": commitments, "ranges": ranges}


def _verify(lib, generator, metadata, proof):
    if not isinstance(proof, dict) or set(proof) != {"scheme", "commitments", "ranges"} or proof["scheme"] != SCHEME:
        return False
    commits, ranges = proof["commitments"], proof["ranges"]
    if not all(isinstance(v, list) and len(v) == 3 for v in (commits, ranges)):
        return False
    points = []
    for i, (low, bits) in enumerate(RANGES):
        if not isinstance(commits[i], str) or len(commits[i]) != 66:
            return False
        point = lib.pedersen_commitment_parse(bytes.fromhex(commits[i]))
        if not isinstance(ranges[i], str) or not 1 <= len(ranges[i]) <= 6848:
            return False
        raw = base64.b64decode(ranges[i], validate=True)
        if not 1 <= len(raw) <= 5134:
            return False
        bounds = lib.rangeproof_verify(raw, point, _context(metadata, commits, i), generator)
        if bounds != (low, low + 2**bits - 1):
            return False
        points.append(point)
    return lib.pedersen_verify_tally([points[0]] * 17, [points[1]] * 20 + [points[2]])


def run_proof(action, author, entries, baseline, evidence):
    from . import Rejected, canonical

    metadata = {"author": author, "entries": entries, "baseline_entries": baseline}
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), action],
            input=canonical([metadata, evidence]), capture_output=True, check=False, timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Rejected("spore_proof_worker_unavailable", 503) from exc
    if proc.returncode == 2:
        raise Rejected("spore_proof_backend_unavailable", 503)
    if proc.returncode:
        raise Rejected("invalid_spore_gain_proof", 422)
    result = json.loads(proc.stdout)
    if action == "verify" and result is not True:
        raise Rejected("invalid_spore_gain_proof", 422)
    return result


def _main():
    try:
        from embit.util import secp256k1 as lib
        if not hasattr(lib, "rangeproof_verify"):
            return 2
        generator = lib.generator_generate(hashlib.blake2s(SCHEME.encode()).digest())
    except (ImportError, OSError, AttributeError, RuntimeError):
        return 2
    try:
        metadata, evidence = json.loads(sys.stdin.buffer.read(32 * 1024))
        action = sys.argv[1]
        if action == "prove":
            result = _prove(lib, generator, metadata, evidence)
        elif action == "verify":
            result = _verify(lib, generator, metadata, evidence)
        else:
            return 1
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (ValueError, TypeError, KeyError, OverflowError, RuntimeError, IndexError):
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
