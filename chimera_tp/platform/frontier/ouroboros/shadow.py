"""Signed, read-only A/B measurements on a caller-selected set of workspace files."""

from __future__ import annotations

import hashlib
import math
import platform
import statistics
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .... import __version__
from ...aeon_dynamo import NixlSignalRing
from ...bios.stigmergy import StigmergicEpigenome
from .fleet import Fleet, _canonical, _checked_path
from .lastpage import LastPage
from .policy import read_policy

_SCHEMA = "chimera.ouroboros.shadow.v1"
_READERS = 5
_LIMIT = 16 << 20


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _load_inputs(repo, files):
    root = Path(repo).resolve(strict=True)
    if not 3 <= len(files) <= 64:
        raise ValueError("select 3..64 representative workspace files")
    corpus = {}
    remaining = _LIMIT
    for name in files:
        path = _checked_path(root, name)
        rel = path.relative_to(root).as_posix()
        with path.open("rb") as stream:
            raw = stream.read(remaining + 1)
        if not raw or len(raw) > remaining or rel in corpus:
            raise ValueError("inputs must be distinct, nonempty and at most 16 MiB combined")
        remaining -= len(raw)
        corpus[rel] = raw
    return root, corpus


def _measure(fn):
    start = time.perf_counter_ns()
    output = fn()
    return output, time.perf_counter_ns() - start


def _pairs(a, b, repeats):
    if a() != b():
        raise ValueError("warmup mismatch")
    rows = []
    for i in range(repeats):
        first, second = (b, a) if i % 2 else (a, b)
        x, x_ns = _measure(first)
        y, y_ns = _measure(second)
        if x != y:
            raise ValueError("A/B output mismatch")
        rows.append([y_ns, x_ns] if i % 2 else [x_ns, y_ns])
    return rows


def _summary(rows):
    if type(rows) is not list or not 5 <= len(rows) <= 30:
        raise ValueError("expected 5..30 pairs")
    if any(len(row) != 2 or any(type(t) is not int or t <= 0 for t in row) for row in rows):
        raise ValueError("invalid sample")
    a, b = zip(*rows)
    p95 = math.ceil(0.95 * len(rows)) - 1
    return {
        "samples_ns": rows,
        "median_ms": [statistics.median(t) / 1e6 for t in (a, b)],
        "p95_ms": [sorted(t)[p95] / 1e6 for t in (a, b)],
        "paired_ratio": statistics.median(y / x for x, y in rows),
        "b_faster": sum(y < x for x, y in rows),
    }


def _handoff(root, corpus, decision, repeats, expected):
    with tempfile.TemporaryDirectory(prefix="ouro-shadow-") as tmp:
        ring = NixlSignalRing(Path(tmp) / "hints.bin")
        try:
            producer = Fleet(tmp, ring=ring)
            receipt = producer.seal(root, corpus, decision=decision, environment="shadow",
                                    lease="readonly-snapshot")
            digest = receipt["sha256"]
            notices = ring.drain()
            if (not receipt["notice"]["ok"] or len(notices) != 1
                    or notices[0]["payload"]["sha256"] != digest):
                raise ValueError("failed to deliver hint")
            blob = (Path(tmp) / (digest + ".lkv")).read_bytes()
            if Fleet.unpack(blob, digest, repo=root)[0]["files"] != expected:
                raise ValueError("workspace changed during snapshot")
            consumers = [Fleet(tmp) for _ in range(_READERS)]

            def inline():
                return [worker.unpack(blob, digest, repo=root) for worker in consumers]

            def mapped():
                return [worker.read(digest, repo=root) for worker in consumers]

            pairs = _pairs(inline, mapped, repeats)
            return {
                **_summary(pairs), "contract": digest, "readers": _READERS,
                "inline_payload_bytes": len(blob) * _READERS,
                "hint_payload_bytes": receipt["notice"]["bytes"] * _READERS,
                "shared_record_bytes": len(blob),
            }
        finally:
            ring.close()


def _paging(corpus, repeats):
    # Both arms have the same backing store. Count only the additional cached payload.
    backing = {_sha(raw): raw for raw in corpus.values()}
    names = list(corpus)
    with StigmergicEpigenome(ephemeral=True) as trails:
        cache = LastPage("readonly", trails, fetch=backing.__getitem__)
        for name, data in corpus.items():
            cache.focus(name, {"source": data})
        zones = cache.receipt()

        def plain():
            return [_sha(corpus[name]) for name in names]

        def tiered():
            return [_sha(cache.pages[name]["source"].read(backing.__getitem__)) for name in names]

        pairs = _pairs(plain, tiered, repeats)
        restored = all(cache.focus(name)["source"] == corpus[name] for name in names)
        if not restored:
            raise ValueError("workspace recovery mismatch")
        return {
            **_summary(pairs),
            "plain_bytes": sum(map(len, corpus.values())),
            "tiered_bytes": sum(z["resident_payload_bytes"] for z in zones),
            "backing_bytes": sum(map(len, backing.values())),
            "restored_files": len(names),
        }


def _sign(body):
    from nacl.signing import SigningKey

    # A one-run signing key stays in memory. Pin its public key outside the receipt.
    key = SigningKey.generate()
    return {"ok": True, "payload": body, "verify_key": key.verify_key.encode().hex(),
            "signature": key.sign(_canonical(body)).signature.hex()}


def verify(envelope, verify_key):
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey

    try:
        if (set(envelope) != {"ok", "payload", "verify_key", "signature"}
                or envelope["ok"] is not True or envelope["verify_key"] != verify_key):
            raise ValueError("unexpected signer or envelope")
        body = envelope["payload"]
        key = VerifyKey(bytes.fromhex(verify_key))
        key.verify(_canonical(body), bytes.fromhex(envelope["signature"]))
        if (body["schema"] != _SCHEMA or body["stage"] != "shadow"
                or body["auto_activated"] is not False):
            raise ValueError("unexpected signed payload")
        for name in ("fleet", "lastpage"):
            row = body[name]
            computed = _summary(row["samples_ns"])
            if any(row[k] != v for k, v in computed.items()):
                raise ValueError("invalid aggregate")
        if (len(body["fleet"]["samples_ns"]) != len(body["lastpage"]["samples_ns"])
                or body["lastpage"]["restored_files"] != body["file_count"]):
            raise ValueError("inconsistent sample count")
    except (BadSignatureError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid signed shadow receipt") from exc
    return {"ok": True, "stage": "shadow", "auto_activated": False,
            "sha256": _sha(_canonical(body)), "verify_key": verify_key}


def measure(repo, files, *, decision, repeats=11, ring=None):
    if type(repeats) is not int or not 5 <= repeats <= 30:
        raise ValueError("expected 5..30 pairs")
    root, corpus = _load_inputs(repo, files)
    expected = {name: _sha(raw) for name, raw in corpus.items()}
    observation = read_policy(ring)
    body = {
        "schema": _SCHEMA, "stage": "shadow", "auto_activated": False,
        "utc": datetime.now(timezone.utc).isoformat(), "chimera_tp": __version__,
        "python": platform.python_version(), "system": platform.platform(),
        "file_count": len(corpus), "input_sha256": _sha(_canonical(list(expected.items()))),
        "decision_sha256": _sha(decision.encode()), "order": "AB,BA alternating",
        "fleet": _handoff(root, corpus, decision, repeats, expected),
        "lastpage": _paging(corpus, repeats),
        "endocrine": observation,
    }
    for name, digest in expected.items():
        with _checked_path(root, name).open("rb") as stream:
            if _sha(stream.read(len(corpus[name]) + 1)) != digest:
                raise ValueError("workspace changed during sampling")
    signed = _sign(body)
    verify(signed, signed["verify_key"])
    return signed
