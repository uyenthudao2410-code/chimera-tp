"""Bounded proof-carrying proposals for registered integer assignments. Review only."""

from __future__ import annotations

import math
import random
import sys
import time

from . import integer_rewrites as ir
from .causal_koopman import PearlCausalEngine
from .sketch_iblt_proof import FoldingExecutionReceipt
from ..bios.soul import CHIMERA_ACTIVE_LAWS
from .tropical_calculus import ArrivalCurve, ServiceCurve, worst_case_backlog, worst_case_delay_ms


def _policy(policy):
    result = dict(work_units_per_s=1_000_000, arrivals_per_s=1000, burst_jobs=4,
                  latency_s=0.001, deadline_ms=8.33, queue_units=256, minimum_gain_ns=1.0)
    if set(policy or {}) - result.keys():
        raise ValueError("unknown admission parameter")
    result.update(policy or {})
    if not all(type(v) in (int, float) and math.isfinite(v) and 0 < v <= 1e12
               for v in result.values()):
        raise ValueError("admission parameters must be positive finite numbers")
    if result["deadline_ms"] > 8.33:
        raise ValueError("review deadline exceeds the 120 Hz policy")
    return result


def _envelope(e, policy):
    units = ir.work_units(e)
    service = ServiceCurve("model", policy["work_units_per_s"], policy["latency_s"])
    flow = ArrivalCurve("candidate", policy["arrivals_per_s"]*units, policy["burst_jobs"]*units)
    delay, backlog = worst_case_delay_ms(flow, service), worst_case_backlog(flow, service)
    return dict(eligible=delay <= policy["deadline_ms"] and backlog <= policy["queue_units"],
                work_units=units, delay_ms=delay if math.isfinite(delay) else None,
                backlog_units=backlog if math.isfinite(backlog) else None)


def _measure(old, candidate, seed):
    names, (old_func, new_func) = ir.compile_pair(old, candidate)
    rng = random.Random(seed)
    # Matched blocks with randomized AB/BA order at both operand widths.
    # Use exclusively integers, as required by the rewrite axioms.
    evidence = []
    for _ in range(24):
        for z, bits in enumerate((12, 96)):
            args = [tuple(rng.getrandbits(bits) for _ in names) for _ in range(32)]
            if any(old_func(*a) != new_func(*a) for a in args):
                raise ValueError("differential oracle rejected the candidate")
            pair = [old_func, new_func]
            order = [0, 1] if rng.getrandbits(1) else [1, 0]
            y = [0, 0]
            for variant in order:
                fn = pair[variant]
                tick = time.perf_counter_ns()
                for _ in range(8):
                    for a in args:
                        fn(*a)
                y[variant] = time.perf_counter_ns()-tick
            evidence.append(dict(z=z, order=order, ns=y))
    return evidence


def _effect(evidence):
    if len(evidence) != 48:
        raise ValueError("expected 48 matched timing blocks")
    strata = [[], []]
    samples = []
    for pair in evidence:
        z, order, ns = pair["z"], pair["order"], pair["ns"]
        if (type(z) is not int or z not in (0, 1) or order not in ([0, 1], [1, 0]) or
                len(ns) != 2 or any(type(t) is not int or not 0 < t < 10**12 for t in ns)):
            raise ValueError("invalid measured block")
        strata[z].append(ns)
        for x, t in enumerate(ns):
            samples.append(dict(x=x, z=z, y=t/256))
    if [len(group) for group in strata] != [24, 24]:
        raise ValueError("missing operand-width stratum")
    pearl = PearlCausalEngine().analyze_backdoor(samples)["after_pearl_backdoor_do_calculus"]
    rng = random.Random(8431)
    bootstrap = []
    for _ in range(512):
        diff = sum(sum((v[1]-v[0]) / 256 for v in rng.choices(g, k=len(g))) for g in strata)
        bootstrap.append(diff/48)
    bootstrap.sort()
    return dict(before_ns=pearl["e_y_do_x0"], after_ns=pearl["e_y_do_x1"],
                ate_ns=pearl["true_causal_ate_ms"], paired_ci95_ns=[bootstrap[12], bootstrap[499]],
                trials=48, calls_per_arm_per_block=256, seed_bootstrap=8431)


def _fold(payload):
    chain = FoldingExecutionReceipt()
    for label in sorted(payload):
        witness = int(ir.digest([label, payload[label]]), 16)
        chain.fold_step(witness, blinding=0)
    return chain


def _certificate(chain):
    receipt = chain.export_receipt()
    receipt.pop("receipt_bytes")  # The wire size is measured from the actual canonical encoding.
    return {"receipt": receipt}


def propose(target="ozaki_memory", *, candidate=None, policy=None, seed=2070):
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("expected uint32 seed")
    binding, _, _ = ir.source_target(target)
    old = binding["old"]
    new = ir.synthesize(old) if candidate is None else ir.expression(candidate)
    if not ir.equivalent(old, new):
        return dict(ok=False, status="rejected_equivalence", auto_activated=False)
    policy = _policy(policy)
    base, changed = _envelope(old, policy), _envelope(new, policy)
    if not changed["eligible"] or changed["work_units"] > base["work_units"]:
        return dict(ok=False, status="rejected_envelope", before=base, after=changed, auto_activated=False)
    evidence = _measure(old, new, seed)
    effect = _effect(evidence)
    improved = (new != old and changed["eligible"] and effect["paired_ci95_ns"][1] < -policy["minimum_gain_ns"])
    data = dict(schema="frontier.godel.v1", source=binding, candidate=new, policy=policy,
                envelope_before=base, envelope_after=changed, seed=seed, timings=evidence, pearl=effect,
                abi=sys.implementation.cache_tag, laws_sha256=ir.digest(CHIMERA_ACTIVE_LAWS), auto_activated=False,
                status="awaiting_human_review" if improved else "insufficient_measured_gain")
    cert = _certificate(_fold(data))
    return dict(ok=True, payload=data, certificate=cert, receipt_sha256=ir.digest([data, cert]),
                review_diff=ir.review_diff(binding, new) if improved else None, auto_activated=False)


def verify(proposal):
    """Replay algebra, configured bounds, measurement arithmetic, source binding and fold."""
    try:
        p, cert = proposal["payload"], proposal["certificate"]
        if proposal["ok"] is not True or p["schema"] != "frontier.godel.v1" or p["auto_activated"] is not False:
            return False
        if p["laws_sha256"] != ir.digest(CHIMERA_ACTIVE_LAWS):
            return False
        binding, _, _ = ir.source_target(p["source"]["target"])
        if ir.canonical(binding) != ir.canonical(p["source"]) or ir.digest([p, cert]) != proposal["receipt_sha256"]:
            return False
        old, new = binding["old"], ir.expression(p["candidate"])
        if not ir.equivalent(old, new):
            return False
        policy = _policy(p["policy"])
        before, after = _envelope(old, policy), _envelope(new, policy)
        if (not after["eligible"] or after["work_units"] > before["work_units"] or
                [before, after] != [p["envelope_before"], p["envelope_after"]]):
            return False
        effect = _effect(p["timings"])
        improved = new != old and effect["paired_ci95_ns"][1] < -policy["minimum_gain_ns"]
        status = "awaiting_human_review" if improved else "insufficient_measured_gain"
        if p["pearl"] != effect or p["status"] != status or proposal["auto_activated"] is not False:
            return False
        if proposal.get("review_diff") != (ir.review_diff(binding, new) if improved else None):
            return False
        chain = _fold(p)
        return cert == _certificate(chain) and FoldingExecutionReceipt.verify_receipt(
            cert["receipt"], step_commitments=chain.step_commitments)
    except (KeyError, ValueError, TypeError, IndexError, OverflowError):
        return False

def propose_attested(key, **kwargs):
    """Produce and authenticate a fresh local measurement using an operator-provisioned key."""
    import hmac
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("expected at least 32 secret bytes")
    proposal = propose(**kwargs)
    if not proposal["ok"]:
        return proposal
    tag = hmac.digest(key, b"frontier.godel.attest.v1\x00" + ir.canonical(proposal), "sha256")
    return dict(proposal=proposal, hmac_sha256=tag.hex())


def verify_attested(envelope, key):
    import hmac
    try:
        if not isinstance(key, bytes) or len(key) < 32:
            return False
        tag = hmac.digest(key, b"frontier.godel.attest.v1\x00" + ir.canonical(envelope["proposal"]), "sha256")
        return hmac.compare_digest(tag.hex(), envelope["hmac_sha256"]) and verify(envelope["proposal"])
    except (KeyError, TypeError, ValueError):
        return False

