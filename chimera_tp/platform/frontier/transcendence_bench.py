"""Paired, reproducible workloads for the eight Part XXXIV features. Pure stdlib."""

from __future__ import annotations

import hashlib
import math
import random
import statistics
import tempfile
import time
from pathlib import Path


def _timed(fn, repeats, batch=1):
    values = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        for _ in range(batch):
            fn()
        values.append((time.perf_counter_ns()-start)/batch)
    values.sort()
    return dict(median_ns=statistics.median(values), p95_ns=values[math.ceil(.95*repeats)-1],
                samples=repeats, calls_per_sample=batch)


def _sheaf(repeats):
    from .sheaf_cohomology import GraphSheaf
    nodes = ["a", "b", "c"]
    edges = [dict(id=u+v, tail=u, head=v, offset=1) for u, v in zip(nodes, nodes[1:]+nodes[:1])]

    def local():
        return all(GraphSheaf([e["tail"], e["head"]], [e]).analyze()["consistent"] for e in edges)

    graph = GraphSheaf(nodes, edges)
    r = graph.analyze()
    return dict(ok=local() and not r["consistent"] and len(r["minimum_cut"]) == 1,
                before_pairwise_pass=local(), after_global_consistent=r["consistent"],
                h1=r["h1_dimension"], cut=r["minimum_cut"], witness=r["witness"],
                before=_timed(local, repeats), after=_timed(graph.analyze, repeats))


def _transport(repeats):
    from .wasserstein_fluid import fisher_rao, proximal_step, sinkhorn
    p = [.5, .5]
    costs = [[0, 2], [1, 5]]

    def greedy():
        remaining = p.copy()
        total = 0.0
        for mass, row in zip(p, costs):
            for j in sorted(range(len(row)), key=row.__getitem__):
                take = min(mass, remaining[j])
                total += take*row[j]
                remaining[j] -= take
                mass -= take
        return total

    def route():
        return sinkhorn(p, p, costs)

    four = [.25]*4
    cyclic = [[min((i-j) % 4, (j-i) % 4) for j in range(4)] for i in range(4)]
    heterogeneous = [[0, 2, 1, 4], [3, 0, 1, 3], [2, 4, 0, 1], [1, 2, 3, 0]]
    unequal = [.1, .2, .3, .4]
    r = route()
    step = proximal_step(p, [[0, 1], [1, 0]], [0, 2], tau=1, admitted=[True, False])
    return dict(ok=r["ok"] and r["cost"] < greedy() and step["distribution"] == [1, 0],
                before_greedy_cost=greedy(), after_cost=r["cost"], residual_linf=r["residual_linf"],
                iterations=r["iterations"], guarded_step=step["distribution"],
                drift_rad=fisher_rao(p, [.2, .8]), before=_timed(greedy, repeats, 5),
                after=_timed(route, repeats, 5),
                balanced_4x4=_timed(lambda: sinkhorn(four, four, cyclic), repeats, 5),
                asymmetric_4x4=_timed(lambda: sinkhorn(unequal, four, heterogeneous), repeats, 3),
                asymmetric_iterations=sinkhorn(unequal, four, heterogeneous)["iterations"])


def _invariants(repeats):
    from .noether_invariant import discover, inspect_frames
    rng = random.Random(2070)

    def frame():
        x = rng.randrange(1, 40)
        return dict(cpu_w=x, gpu_w=50-x)

    train = [frame() for _ in range(80)]
    clean = [frame() for _ in range(24)]
    bad = [dict(cpu_w=20, gpu_w=31)]*8
    model = discover(train, clean[:12], ["cpu_w", "gpu_w"])
    limits = {k: (min(f[k] for f in train), max(f[k] for f in train)) for k in train[0]}

    def baseline():
        return sum(any(not lo <= f[k] <= hi for k, (lo, hi) in limits.items()) for f in bad)

    def guard():
        return inspect_frames(model, bad)

    alerts = len({v["frame"] for v in guard()["violations"]})
    fp = len({v["frame"] for v in inspect_frames(model, clean[12:])["violations"]})
    return dict(ok=alerts == 8 and fp == 0, baseline_faults_detected=baseline(),
                learned_faults_detected=alerts, injected_frames=len(bad), clean_false_alerts=fp,
                clean_test_frames=len(clean[12:]), relations=len(model["relations"]),
                before=_timed(baseline, repeats), after=_timed(guard, repeats))


def _padic(repeats):
    from .padic_cortex import PadicIndex
    rng = random.Random(2070)
    paths = {str(i): ["root"]*24+list(f"{i:08b}") for i in range(256)}
    start = time.perf_counter_ns()
    index = PadicIndex(paths)
    build_ns = time.perf_counter_ns()-start
    pairs = [(str(rng.randrange(256)), str(rng.randrange(256))) for _ in range(256)]

    def scan():
        return [next((i for i, (x, y) in enumerate(zip(paths[a], paths[b])) if x != y), len(paths[a]))
                for a, b in pairs]

    def lookup():
        return [index.common_depth(a, b) for a, b in pairs]

    return dict(ok=scan() == lookup(), agreements=sum(x == y for x, y in zip(scan(), lookup())),
                pairs=len(pairs), index_build_ns=build_ns, prime=index.prime,
                before_batch=_timed(scan, repeats), after_batch=_timed(lookup, repeats))


def _tms(repeats):
    from .propagator_mind import PropagatorNetwork
    facts = [dict(id="limit", cell="sum", hi=10), dict(id="base", cell="a", lo=7, hi=7),
             dict(id="stale", cell="b", lo=5, retractable=True, cost=1)]
    rule = dict(op="add", a="a", b="b", out="sum")
    net = PropagatorNetwork(facts, [rule])

    def forward():
        # One directional pass detects the overload but supplies no backward bound or repair.
        return facts[1]["lo"]+facts[2]["lo"] > facts[0]["hi"]

    r = net.solve()
    return dict(ok=forward() and r["retracted"] == ["stale"] and r["intervals"]["b"][1] == "3",
                before_conflict_unresolved=forward(), after_retracted=r["retracted"],
                after_b_interval=r["intervals"]["b"], nogood=r["nogoods"][0]["assumptions"],
                before=_timed(forward, repeats, 5), after=_timed(net.solve, repeats))


def _reuse(repeats):
    from ..guarded_cas import _cas_id, execute_deterministic_cas_op
    from .crystal_exchange import consume_reply, pull_reply, pull_request
    from .maxwell_demon import LandauerHarvester, energy_accounting, reconcile, reuse_build_step
    raw = bytes(range(256))*512
    manifest = [dict(rel_path="input", digest=_cas_id(raw), size=len(raw))]
    baseline = lambda: execute_deterministic_cas_op("xor_scale", {"mask": 85}, manifest, lambda _: raw)[0]
    with tempfile.TemporaryDirectory() as directory:
        first, second = (Path(directory)/s for s in ("producer", "consumer"))

        def cached():
            return reuse_build_step(first, "xor_scale", raw, scope="benchmark", parameters={"mask": 85})

        start = time.perf_counter_ns()
        result, cold = cached()
        cold_ns = time.perf_counter_ns()-start
        timing = _timed(cached, repeats)
        producer, consumer = LandauerHarvester(first), LandauerHarvester(second)
        delta = reconcile(producer.inventory(), consumer.inventory())
        key, = delta["only_left"]
        _, blob = producer.export(key)
        request = pull_request(consumer, cells=16)
        reply = pull_reply(producer, request)
        exchange = consume_reply(consumer, request, reply, expected_outputs={key: hashlib.sha256(baseline()).hexdigest()})
        admitted = exchange["inserted"] == 1
        matched = consumer.export(key)[1] == blob and not reconcile(producer.inventory(), consumer.inventory())["only_left"]
        return dict(ok=result == baseline() and not cold["hit"] and cached()[1]["hit"] and admitted and matched,
                    before=_timed(baseline, repeats), after=timing, cold_ns=cold_ns, input_bytes=len(raw),
                    compressed_bytes=len(blob), remote_store_replayed=matched, sketch_bytes=delta["sketch_bytes"],
                    exchange=exchange, energy=energy_accounting())


def _source_and_audit(repeats):
    from .functor_os import audit_proposal, naturality
    from .godel_engine import propose, verify
    from .integer_rewrites import canonical
    package = propose()
    p = package["payload"]
    verified = verify(package)
    demo_guard = dict(accepted=True, decision="accept", reason="benchmark_fixture")
    audit = audit_proposal(package, demo_guard, node="shadow-fixture")
    cat = dict(objects=["X"], arrows={f: ["X", "X"] for f in "id"}, identities={"X": "i"},
               composition=[[f, g, "i" if f == g else "d"] for f in "id" for g in "id"])
    identity = dict(objects={"X": "X"}, arrows={f: f for f in "id"})
    erased = dict(objects={"X": "X"}, arrows=dict(i="i", d="i"))
    invalid = naturality(cat, cat, identity, erased, {"X": "i"})
    return (
        dict(ok=verified, status=p["status"], before_ns=p["pearl"]["before_ns"],
             after_ns=p["pearl"]["after_ns"], ci95_ns=p["pearl"]["paired_ci95_ns"],
             envelope_before=p["envelope_before"], envelope_after=p["envelope_after"],
             fold_bytes=len(canonical(package["certificate"]["receipt"])),
             package_bytes=len(canonical(package)), proposal=package),
        dict(ok=audit["ok"] and not invalid["ok"], before_endpoint_only_pass=True,
             after_failed_squares=invalid["violations"], verified_trace=audit["projection_sha256"],
             after=_timed(lambda: naturality(cat, cat, identity, erased, {"X": "i"}), repeats)),
    )


def benchmark(*, repeats=15):
    if type(repeats) is not int or not 3 <= repeats <= 51:
        raise ValueError("expected 3..51 timing samples")
    results = {name: run(repeats) for name, run in [
        ("sheaf", _sheaf), ("transport", _transport), ("noether", _invariants),
        ("padic", _padic), ("tms", _tms), ("landauer", _reuse)]}
    results["godel"], results["functor"] = _source_and_audit(repeats)
    return dict(ok=all(v["ok"] for v in results.values()), auto_activated=False,
                workloads=len(results), repeats=repeats, results=results)
