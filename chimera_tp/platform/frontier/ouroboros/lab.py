"""Repeatable in-process experiments. No endpoints, worker accounts or live stores."""

from __future__ import annotations

import hashlib
import itertools
import platform
import statistics
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

from .... import __version__
from ....legacy.omega_storage import RegeneratingMeshVault
from ...aeon_dynamo import NixlSignalRing
from ...bios.endocrine import EndocrineSystem, HOMEOSTASIS_SETPOINTS
from ...bios.soul import AutobiographicalSoul
from ...bios.stigmergy import StigmergicEpigenome
from ...mnemosyne import AkashicRawStore
from ...noosphere_organism import GlobalWorkspaceCortex
from . import spore, sync
from .attention import KV, attention, rotated_attention
from .crystal import Crystal
from .fleet import Fleet
from .lastpage import LastPage
from .policy import Plan, choose, read_policy
from .spectral import consolidate


def _measure(fn, repeats):
    outcome = fn()
    samples = []
    for _ in range(repeats):
        t = time.perf_counter_ns()
        outcome = fn()
        samples.append((time.perf_counter_ns() - t) / 1e6)
    return outcome, {"median_ms": statistics.median(samples), "ms": samples}


def _numerics(rng, repeats, plan):
    x = rng.standard_normal((96, 16), dtype=np.float32)
    model = Crystal()
    baseline = Plan("control", plan.alpha, 4096, 1)
    (_, one), t0 = _measure(lambda: model.run(x, baseline, chunk_size=32), repeats)
    (deep, loops), t1 = _measure(lambda: model.run(x, plan, chunk_size=32), repeats)
    crystal = {
        "ok": loops["passes"] > one["passes"] and loops["retained_kv_bytes"] == one["retained_kv_bytes"],
        "single": {**one, **t0}, "replay": {**loops, **t1}, "atol": 1e-5,
    }

    # A non-multiple of block size stresses the global normalization.
    q = x[:4]
    control, direct = _measure(lambda: attention(q, deep), repeats)
    rotated, transformed = _measure(lambda: rotated_attention(q, deep, block=31, seed=39), repeats)
    error = float(np.max(np.abs(control - rotated)))
    store = RegeneratingMeshVault(k=2, n=3)
    data = sync.pack_kv(deep)
    shards = store.encode_shards(data)["shards"]
    combinations = sum(store.decode_shards(list(group)) == data for group in itertools.combinations(shards, 2))
    orthogonal = {
        "ok": error < 1e-5 and combinations == 3,
        "direct": direct, "rotated": transformed, "max_abs_error": error,
        "shard_pairs_verified": combinations, "confidentiality_guarantee": False,
    }

    branches = [
        sync.Branch(KV(deep.k + shift, deep.v - shift), "ref39", "aligned96", passed, failed)
        for shift, passed, failed in [(0, 9, 0), (0.01, 6, 3), (-0.02, 2, 7)]
    ]
    merged, weights = sync.merge(branches)
    old = sync.pack_kv(merged)
    new_pair = KV(merged.k.copy(), merged.v.copy())
    new_pair.k[1, 0] += 0.1
    new_pair.v[-1, -1] -= 0.1
    new = sync.pack_kv(new_pair)
    packet, encoding = _measure(lambda: sync.encode(new), repeats)
    restored, decoding = _measure(lambda: sync.decode(old, packet), repeats)
    dense_refused = False
    try:
        sync.decode(bytes(len(old)), packet)
    except sync.FullStateRequired:
        dense_refused = True
    delta = {
        "ok": restored == new and dense_refused and len(packet) < len(new),
        "weights": weights, "test_counts": [[b.passed, b.failed] for b in branches],
        "full_bytes": len(new), "packet_bytes": len(packet), "byte_exact": restored == new,
        "dense_refused": dense_refused, "encode": encoding, "decode": decoding,
    }
    return {"crystal": crystal, "orthogonal": orthogonal, "merge_sync": delta}


def _workspaces():
    # A separate read-only content store is charged separately from page payloads.
    artifacts = {
        "a.py": {"test.py": b"focus" * 64, "index": b"tree" * 16384},
        "b.py": {"test.py": b"hot" * 256, "index": b"ast" * 16384},
        "c.py": {"c.py": b"live" * 128},
    }
    cas = {hashlib.sha256(v).hexdigest(): v for pages in artifacts.values() for v in pages.values()}
    with StigmergicEpigenome(ephemeral=True) as trails:
        trails.record_coedit("lab", ["c.py", "test.py"])
        cache = LastPage("lab", trails, fetch=cas.__getitem__)
        for name, data in artifacts.items():
            cache.focus(name, data)
        zones = cache.receipt()
        restored = cache.focus("a.py")
    return {
        "ok": restored == artifacts["a.py"] and zones[1]["artifacts"]["test.py"]["codec"] == "raw",
        "zones": zones, "backing_bytes": sum(map(len, cas.values())),
        "resident_payload_bytes": sum(z["resident_payload_bytes"] for z in zones),
        "restored_exact": restored == artifacts["a.py"],
    }


def _fleet(folder, plan, ring, repeats):
    path = folder / "synthetic.py"
    path.write_bytes(b"assert 3 + 4 == 7\n")
    raw = AkashicRawStore(ephemeral=True)
    try:
        workspace = GlobalWorkspaceCortex(ephemeral=True)
        fleet = Fleet(folder, ring=ring, workspace=workspace, akashic=raw)
        record = fleet.seal(folder, [path.name], decision="Require integer sums.",
                            environment="lab39", lease="fixture", diff="+ guard")
        digest = record["sha256"]
        workers = [Fleet(folder) for _ in range(5)]
        views, timing = _measure(
            lambda: [w.attend(digest, folder, plan) for w in workers], repeats,
        )
        event = dict(assumption="integer", observed="float", patch="check-type", evidence=b"1.0")
        delta = fleet.feedback(digest, **event)
        repeated = fleet.feedback(digest, **event)
        signal = ring.drain()
        ok = (record["notice"]["ok"] and len(signal) == 1 and signal[0]["payload"]["sha256"] == digest
              and all(view == views[0] for view in views) and delta["inserted"] == 1
              and repeated["inserted"] == 0 and delta["bytes"] <= 200)
        return {"ok": ok, "id": digest, "record_bytes": record["bytes"], "vsa_bits": len(views[0]["vsa"]) * 8,
                "local_readers": len(views), "read_all": timing, "correction_bytes": delta["bytes"],
                "duplicate_inserts": repeated["inserted"], "hint_bytes": record["notice"]["bytes"]}
    finally:
        raw.close()


def _spore(rng, plan, ring):
    positions = np.arange(131072, dtype=np.float32)[:, None]
    phase = positions / np.array([250, 500, 1250, 2000], dtype=np.float32)
    history = np.concatenate([np.sin(phase), np.cos(phase)], axis=1)
    smooth = history @ rng.standard_normal((8, 32), dtype=np.float32)
    pair = KV(smooth[:, :16], smooth[:, 16:])
    soul = AutobiographicalSoul(ephemeral=True, seed_genesis=False)
    try:
        seed, metrics = consolidate([pair], plan, rank=8, stride=128, soul=soul, ring=ring)
        noise = rng.standard_normal((131072, 32), dtype=np.float32)
        _, counter = consolidate([KV(noise[:, :16], noise[:, 16:])], plan, rank=8, stride=128)
    finally:
        soul.close()
    frames = list(spore.frames(seed))
    kept = [frame for i, frame in enumerate(frames) if i % 6 not in (0, 4)]
    wire = sum(map(len, frames))
    optical = spore.recover(spore.from_qr(spore.qr_text(f)) for f in reversed(kept))
    acoustic = spore.recover(spore.pcm_loopback(f) for f in kept)
    return {
        "ok": optical == acoustic == seed and bool(metrics["notice"]["ok"]),
        "smooth": metrics, "noise_relative_l2": counter["relative_l2"],
        "total_frames": len(frames), "received_frames": len(kept),
        "fountain_bytes": wire, "ideal_pcm_seconds": wire * 8 / 1200,
        "qr_text_exact": optical == seed, "pcm_exact": acoustic == seed,
    }


def benchmark(repeats=5):
    if type(repeats) is not int or not 1 <= repeats <= 100:
        raise ValueError("repeats must be in 1..100")
    rng = np.random.default_rng(39)
    with tempfile.TemporaryDirectory(prefix="ouroboros-") as directory:
        folder = Path(directory)
        path = folder / "nixl.bin"
        ring = NixlSignalRing(path)
        endocrine = EndocrineSystem(path, initial_levels={"cortisol": 0.95})
        try:
            measured, t_read = _measure(lambda: read_policy(path, experiment=True), repeats)
            levels = {**HOMEOSTASIS_SETPOINTS, "cortisol": 0.95}
            decision, t_plan = _measure(lambda: choose(levels), repeats)
            plan = Plan(**measured["plan"])
            idle = choose({**HOMEOSTASIS_SETPOINTS, "melatonin": 1}, idle_s=900)
            results = _numerics(rng, repeats, plan)
            results["fleet"] = _fleet(folder, plan, ring, repeats)
            results["endocrine"] = {
                "ok": measured["valid"] and plan == decision and read_policy(path)["valid"],
                "plan": asdict(plan), "mmap_and_policy": t_read, "policy_only": t_plan,
            }
            results["lastpage"] = _workspaces()
            results["spore"] = _spore(rng, idle, ring)
        finally:
            endocrine.close()
            ring.close()
    return {
        "stage": "lab", "auto_activated": False, "seed": 39,
        "ok": all(bool(item["ok"]) for item in results.values()), "repeats": repeats,
        "chimera_tp": __version__, "python": platform.python_version(),
        "system": platform.platform(), "numpy": np.__version__, "results": results,
    }
