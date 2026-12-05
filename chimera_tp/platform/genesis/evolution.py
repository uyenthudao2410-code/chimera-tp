"""Anonymous friction observations, measured cache replays and reversible live canaries."""

from __future__ import annotations

import os
import random
import tempfile
import threading
import time
import zlib
from collections import Counter, OrderedDict, deque
from pathlib import Path

from . import Rejected, blake2s, digest, fields, hex_id, integer, number

OPTIONS = (8, 32, 128)
CATEGORIES = ("repetition", "latency", "resource", "quota", "recurring_error")


class ReadCache:
    def __init__(self, entries):
        self.entries = entries
        self.items = OrderedDict()
        self.weight = 0

    def get(self, key, loader):
        if key in self.items:
            raw = self.items.pop(key)
        else:
            raw = loader()
            self.weight += len(raw)
        self.items[key] = raw
        while self.items and (len(self.items) > self.entries or self.weight > 2 * 1024**2):
            _, evicted = self.items.popitem(last=False)
            self.weight -= len(evicted)
        return raw


def median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def replay(samples, baseline=0):
    """A/B the same anonymized access order on compressed, verified disk reads."""
    if not isinstance(samples, list) or not 4 <= len(samples) <= 96 or baseline not in (0, *OPTIONS):
        raise Rejected("insufficient_or_invalid_replay")
    sizes = {}
    for row in samples:
        fields(row, ("key", "size"))
        sizes[hex_id(row["key"])] = integer(row["size"], 0, 65536, "replay_size")
    if len(sizes) == len(samples):
        raise Rejected("no_reuse_in_replay", 409)
    with tempfile.TemporaryDirectory(prefix="chimera-darwin-") as tmp:
        objects = {}
        for key, size in sizes.items():
            raw = random.Random(int(key, 16)).randbytes(size)
            path = Path(tmp) / key
            path.write_bytes(zlib.compress(raw))
            objects[key] = path, digest(raw)

        def measure(entries):
            cache = ReadCache(entries)
            started = time.perf_counter_ns()
            for obs in samples:
                key = obs["key"]
                path, dg = objects[key]
                def load(path=path, dg=dg):
                    raw = zlib.decompress(path.read_bytes())
                    if digest(raw) != dg:
                        raise Rejected("replay_integrity", 422)
                    return raw
                if entries:
                    cache.get(key, load)
                else:
                    load()
            return max(1, time.perf_counter_ns() - started)

        # Warm the filesystem for both arms, alternate their order to limit warmup bias.
        measure(baseline)
        scores = []
        for candidate in OPTIONS:
            if candidate == baseline:
                continue
            aa, bb = [], []
            for i in range(4):
                if i % 2:
                    bb.append(measure(candidate))
                    aa.append(measure(baseline))
                else:
                    aa.append(measure(baseline))
                    bb.append(measure(candidate))
            a, b = median(aa), median(bb)
            scores.append({"entries": candidate, "baseline_entries": baseline, "baseline_us": a / 1000,
                           "candidate_us": b / 1000, "gain": 1 - b / a, "samples": len(samples)})
        return max(scores, key=lambda s: (s["gain"], -s["entries"]))


class Evolution:
    def __init__(self, authority, clock=time.monotonic):
        self.auth, self.clock = authority, clock
        self.lock = threading.RLock()
        self.salt = os.urandom(32)
        self.history = deque(maxlen=256)
        self.reads = deque(maxlen=96)
        self.signals = Counter()
        self._friction_counts = OrderedDict()
        self._friction_proposals = OrderedDict()
        self.errors = deque(maxlen=32)
        self.collector_salt = os.urandom(32)
        self.peer_signals = {}
        self.cache = ReadCache(self.auth.get("cache_entries", 0))
        self.pending = self.auth.get("canary")
        self._deadline = None
        self.proposals = self.auth.get("proposals", [])
        self.metrics = deque(maxlen=256)
        self.last_replay = 0.0
        if self.pending:
            self._finish(False, "process_restarted")

    def anonymize(self, value):
        return blake2s(str(value).encode("utf-8", "replace")[:2048], key=self.salt).hexdigest()

    def observe(self, key, *, ms=0, error="", ram_pct=0, cpu_pct=0, temp_c=0,
                bytes_out=0, misses=0, origin="local"):
        number(ms, 0, 10**8, "ms")
        number(ram_pct, 0, 100, "ram_pct")
        number(cpu_pct, 0, 100, "cpu_pct")
        number(temp_c, -100, 300, "temp_c")
        integer(bytes_out, 0, 2**50, "bytes_out")
        integer(misses, 0, 10**9, "misses")
        if not all(isinstance(v, str) and len(v) <= 2048 for v in (key, error, origin)):
            raise Rejected("invalid_trace_field")
        key = self.anonymize(key)
        signature = self.anonymize(error) if error else ""
        now = self.clock()
        with self.lock:
            recent = [r for r in self.history if now - r[0] <= 3600]
            kinds = []
            if sum(r[1] == key for r in recent) >= 2:
                kinds.append("repetition")
            if ms > 500:
                kinds.append("latency")
            if ram_pct >= 85 or cpu_pct >= 90 or temp_c >= 75:
                kinds.append("resource")
            typical = median(r[3] for r in recent) if recent else 0
            if bytes_out >= 1024**2 or misses >= max(3, 3 * typical):
                kinds.append("quota")
            if signature and any(r[2] == signature for r in recent):
                kinds.append("recurring_error")
            if error:
                self.errors.append((now, digest(error.encode("utf-8"))))
            self.history.append((now, key, signature, misses))
            self.signals.update(kinds)
            counts = self._friction_counts.setdefault(key, {"repetition": 0, "latency": 0})
            for kind in kinds:
                if kind in counts:
                    counts[kind] = min(2**31 - 1, counts[kind] + 1)
            self._friction_counts.move_to_end(key)
            if len(self._friction_counts) > 256:
                self._friction_counts.popitem(last=False)
            if self.pending and "resource" in kinds:
                self._finish(False, "live_resource_pressure")
            return kinds

    def synthesize_friction_proposals(self, *, max_proposals=5, rep_threshold=25, latency_threshold=10):
        integer(max_proposals, 1, 32, "max_proposals")
        integer(rep_threshold, 25, 10**6, "rep_threshold")
        integer(latency_threshold, 10, 10**6, "latency_threshold")
        rules = (("repetition", "cache_hot_key", rep_threshold),
                 ("latency", "latency_investigation", latency_threshold))
        with self.lock:
            eligible = [(counts[signal], key, kind, threshold)
                        for key, counts in self._friction_counts.items()
                        for signal, kind, threshold in rules if counts[signal] >= threshold]
            selected = []
            for count, key, kind, threshold in sorted(eligible, key=lambda e: (-e[0], e[1], e[2]))[:max_proposals]:
                pid = digest(f"{kind}:{key}".encode("ascii"))
                proposal = {"id": pid, "kind": kind, "anonymized_key": key, "count": count,
                            "threshold": threshold, "state": "shadow", "auto_activated": False}
                self._friction_proposals[pid] = proposal
                self._friction_proposals.move_to_end(pid)
                selected.append(dict(proposal))
            while len(self._friction_proposals) > 32:
                self._friction_proposals.popitem(last=False)
            return selected

    def summary_for(self, challenge):
        with self.lock:
            tokens = []
            if challenge:
                key = bytes.fromhex(hex_id(challenge))
                tokens = [blake2s(bytes.fromhex(err), key=key).hexdigest()
                          for ts, err in self.errors if self.clock() - ts <= 3600]
            return {"challenge": self.collector_salt.hex(), "signals": dict(self.signals),
                    "errors": sorted(set(tokens)), "for": challenge}

    def hear(self, node, summary):
        fields(summary, ("challenge", "signals", "errors", "for"))
        hex_id(summary["challenge"])
        fields(summary["signals"], (), CATEGORIES)
        for value in summary["signals"].values():
            integer(value, 0, 2**53, "signal_count")
        errors = summary["errors"]
        if not isinstance(errors, list) or len(errors) > 32:
            raise Rejected("invalid_error_summary")
        tokens = {hex_id(e) for e in errors} if summary["for"] == self.collector_salt.hex() else set()
        with self.lock:
            self.peer_signals[node] = (self.clock(), dict(summary["signals"]), tokens, summary["challenge"])

    def mesh_signals(self, live_keys):
        with self.lock:
            total = Counter(self.signals)
            seen = set(self.summary_for(self.collector_salt.hex())["errors"])
            shared = set()
            for key in live_keys:
                item = self.peer_signals.get(key)
                if item and self.clock() - item[0] < 4:
                    total.update(item[1])
                    shared.update(seen & item[2])
                    seen.update(item[2])
            total["recurring_error"] += len(shared)
            return {k: total[k] for k in CATEGORIES}

    def read(self, project, dg, loader):
        # Scope ownership is checked upstream on every call, including hits.
        key = (project, dg)
        with self.lock:
            self.tick()
            self.reads.append({"key": self.anonymize(key), "size": 0})
            obs = self.reads[-1]
            pending = self.pending is not None
            started = time.perf_counter_ns()
            def baseline():
                return self.control.get(key, loader) if pending and self.control.entries else loader()
            try:
                if pending:
                    # Pair both real paths on the same request. Alternate which sees a warm disk.
                    if len(self.metrics) % 2:
                        raw = self.cache.get(key, loader)
                        middle = time.perf_counter_ns()
                        control = baseline()
                        b, a = middle - started, time.perf_counter_ns() - middle
                    else:
                        control = baseline()
                        middle = time.perf_counter_ns()
                        raw = self.cache.get(key, loader)
                        a, b = middle - started, time.perf_counter_ns() - middle
                    if raw != control:
                        self._finish(False, "live_integrity_mismatch")
                        raise Rejected("canary_integrity", 422)
                    self.metrics.append((a, b))
                    if len(self.metrics) >= 4 and sum(y for _, y in self.metrics) > 1.15 * sum(x for x, _ in self.metrics):
                        self._finish(False, "live_latency_regression")
                else:
                    raw = self.cache.get(key, loader) if self.cache.entries else loader()
            except Exception:
                if self.pending:
                    self._finish(False, "live_read_failure")
                raise
            obs["size"] = min(65536, len(raw))
            self.observe(dg, ms=(time.perf_counter_ns() - started) / 1e6)
            return raw

    def offer(self, report, *, source="local"):
        fields(report, ("entries", "baseline_entries", "baseline_us", "candidate_us", "gain", "samples"))
        if type(report["entries"]) is not int or report["entries"] not in OPTIONS or report["baseline_entries"] != self.cache.entries:
            raise Rejected("policy_baseline_changed", 409)
        a = number(report["baseline_us"], 0.001, 10**10, "baseline_us")
        b = number(report["candidate_us"], 0.001, 10**10, "candidate_us")
        integer(report["samples"], 4, 96, "sample_count")
        gain = 1 - b / a
        if 20 * b > 17 * a:
            return {"qualified": False, "gain": gain}
        return self._propose({**report, "gain": gain}, source)

    def offer_private(self, entries, baseline):
        if type(entries) is not int or entries not in OPTIONS or type(baseline) is not int or baseline not in (0, *OPTIONS):
            raise Rejected("invalid_spore_policy")
        return self._propose({"entries": entries, "baseline_entries": baseline, "gain_floor": 0.15}, "verified_spore")

    def _propose(self, report, source):
        with self.lock:
            if report["baseline_entries"] != self.cache.entries:
                raise Rejected("policy_baseline_changed", 409)
            existing = next((p for p in reversed(self.proposals) if p["state"] in ("proposed", "canary")
                             and p["entries"] == report["entries"] and p["baseline_entries"] == report["baseline_entries"]), None)
            if existing:
                return {**existing, "deduplicated": True}
            if self.pending:
                return {"qualified": False, "reason": "canary_in_progress"}
            item = {**report, "id": os.urandom(12).hex(), "source": source,
                    "state": "proposed", "created": time.time()}
            self.proposals = (self.proposals + [item])[-32:]
            self.auth.set("proposals", self.proposals)
            return dict(item)

    def decide(self, proposal, approve):
        with self.lock:
            row = next((p for p in self.proposals if p["id"] == proposal), None)
            if not row or row["state"] != "proposed" or self.pending:
                raise Rejected("proposal_unavailable", 409)
            if approve and row["baseline_entries"] != self.cache.entries:
                raise Rejected("policy_baseline_changed", 409)
            if not approve:
                row["state"] = "cancelled"
            else:
                self._deadline = self.clock() + 60
                self.pending = {"id": proposal, "previous": self.cache.entries,
                                "deadline": time.time() + 60}
                self.control = self.cache
                self.cache = ReadCache(row["entries"])
                self.metrics.clear()
                row["state"] = "canary"
            self.auth.set_many({"canary": self.pending, "proposals": self.proposals})
            return dict(row)

    def tick(self):
        with self.lock:
            if self.pending and self.clock() >= self._deadline:
                passed = len(self.metrics) >= 4 and 20 * sum(b for a, b in self.metrics) <= (
                    17 * sum(a for a, b in self.metrics))
                self._finish(passed, "live_gain" if passed else "insufficient_live_gain")

    def _finish(self, passed, why):
        prior = self.pending["previous"]
        row = next((p for p in self.proposals if p["id"] == self.pending["id"]), None)
        if row:
            row.update(state="active" if passed else "rolled_back", reason=why,
                       live_samples=len(self.metrics))
            if passed:
                row.update(live_baseline_ns=sum(a for a, _ in self.metrics),
                           live_candidate_ns=sum(b for _, b in self.metrics))
        if not passed:
            self.cache = ReadCache(prior)
        self.auth.set_many({"cache_entries": self.cache.entries, "proposals": self.proposals, "canary": None})
        self.pending = None
        self._deadline = None
        self.control = None

    def snapshot(self):
        with self.lock:
            self.tick()
            return {"signals": {k: self.signals[k] for k in CATEGORIES},
                    "cache_entries": self.cache.entries, "canary": self.pending,
                    "proposals": [dict(r) for r in self.proposals],
                    "friction_proposal_count": len(self._friction_proposals),
                    "friction_proposals": [dict(p) for p in self._friction_proposals.values()]}
