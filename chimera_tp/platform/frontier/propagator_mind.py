"""Bounded interval propagation with assumption-labelled endpoints and least-cost repair."""

from __future__ import annotations

import heapq
from collections import defaultdict, deque
from fractions import Fraction


def _rational(v):
    if type(v) not in (str, int, float) or len(str(v)) > 60:
        raise ValueError("expected a bounded rational literal")
    return Fraction(str(v))


def _name(v):
    if not isinstance(v, str) or not 1 <= len(v) <= 128:
        raise ValueError("invalid assumption or cell name")
    return v


def _wire(v):
    return None if v is None else str(v[0])


def _combine(a, b, sign):
    if a is None or b is None:
        return None
    return a[0] + sign*b[0], a[1] | b[1]


class PropagatorNetwork:
    """Rules are hard equalities. Each retractable observation has a positive removal cost."""

    def __init__(self, facts, rules):
        if len(facts) > 96 or len(rules) > 96:
            raise ValueError("network exceeds 96 assumptions or rules")
        self.facts = {}
        self.penalties = {}
        self.cells = set()
        for f in facts:
            label, cell = _name(f["id"]), _name(f["cell"])
            if label in self.facts:
                raise ValueError("assumption ids must be unique")
            bounds = tuple(None if f.get(side) is None else (_rational(f[side]), frozenset([label]))
                           for side in ("lo", "hi"))
            if all(v is None for v in bounds):
                raise ValueError("empty assumption")
            self.facts[label] = (cell, bounds)
            self.cells.add(cell)
            if f.get("retractable", False) is True:
                cost = f.get("cost", 1)
                if type(cost) is not int or cost < 1:
                    raise ValueError("removal cost must be a positive integer")
                self.penalties[label] = cost
        self.rules = []
        for rule in rules:
            kind = rule["op"]
            a, out = _name(rule["a"]), _name(rule["out"])
            if kind == "add":
                b = _name(rule["b"])
                self.rules.append((kind, a, out, b, Fraction(1), Fraction(0)))
                self.cells.add(b)
            elif kind in ("equal", "affine"):
                k = _rational(rule["factor"]) if kind == "affine" else Fraction(1)
                bias = _rational(rule.get("bias", 0)) if kind == "affine" else Fraction(0)
                if k == 0:
                    raise ValueError("bidirectional affine rules require a nonzero factor")
                self.rules.append((kind, a, out, "", k, bias))
            else:
                raise ValueError("expected equal, affine or add")
            self.cells.update([a, out])
        self.rules.sort()
        self.incident = defaultdict(list)
        for i, (_, a, out, b, _, _) in enumerate(self.rules):
            for cell in sorted({a, out, b} - {""}):
                self.incident[cell].append(i)

    def _closure(self, active, limit):
        cells = {name: [None, None] for name in sorted(self.cells)}
        queue = deque()
        pending = set()

        def join(cell, candidates):
            interval = cells[cell]
            for side, cand in enumerate(candidates):
                if cand is None:
                    continue
                old = interval[side]
                if old is None or (cand[0] > old[0] if side == 0 else cand[0] < old[0]):
                    interval[side] = cand
                    for i in self.incident[cell]:
                        if i not in pending:
                            pending.add(i)
                            queue.append(i)
            lo, hi = interval
            if lo and hi and lo[0] > hi[0]:
                return dict(cell=cell, lo=_wire(lo), hi=_wire(hi),
                            lo_sources=sorted(lo[1]), hi_sources=sorted(hi[1]),
                            support=sorted(lo[1] | hi[1]))
            return None

        for name in sorted(active):
            cell, bounds = self.facts[name]
            conflict = join(cell, bounds)
            if conflict:
                return "conflict", conflict

        def affine(pair, k, bias):
            bounds = pair if k > 0 else reversed(pair)
            return [None if v is None else (k*v[0]+bias, v[1]) for v in bounds]

        for _ in range(limit):
            if not queue:
                return "fixed_point", {n: list(map(_wire, b)) for n, b in cells.items()}
            i = queue.popleft()
            pending.remove(i)
            kind, a, out, b, k, bias = self.rules[i]
            x, z = cells[a], cells[out]
            if kind == "add":
                y = cells[b]
                updates = [(out, [_combine(x[0], y[0], 1), _combine(x[1], y[1], 1)]),
                           (a, [_combine(z[0], y[1], -1), _combine(z[1], y[0], -1)]),
                           (b, [_combine(z[0], x[1], -1), _combine(z[1], x[0], -1)])]
            else:
                updates = [(out, affine(x, k, bias)), (a, affine(z, 1/k, -bias/k))]
            for cell, bounds in updates:
                conflict = join(cell, bounds)
                if conflict:
                    return "conflict", conflict
        if not queue:
            return "fixed_point", {n: list(map(_wire, b)) for n, b in cells.items()}
        return "propagation_limit", None

    def solve(self, *, repair=True, max_states=128, max_updates=1024):
        if type(max_states) is not int or not 1 <= max_states <= 512:
            raise ValueError("max_states must be in 1..512")
        if type(max_updates) is not int or not 1 <= max_updates <= 4096:
            raise ValueError("max_updates must be in 1..4096")
        labels = set(self.facts)
        heap = [(0, ())]
        seen = {()}
        nogoods = []
        for _ in range(max_states):
            if not heap:
                break
            cost, removed = heapq.heappop(heap)
            outcome, evidence = self._closure(labels.difference(removed), max_updates)
            if outcome == "propagation_limit":
                return dict(ok=False, status=outcome, nogoods=nogoods)
            if outcome == "fixed_point":
                return dict(ok=True, status=outcome, intervals=evidence, nogoods=nogoods,
                            retracted=list(removed), repair_cost=cost)
            core = set(evidence["support"])
            minimal = True
            for item in sorted(core):
                state, _ = self._closure(core-{item}, max_updates)
                if state == "conflict":
                    core.remove(item)
                elif state == "propagation_limit":
                    minimal = False
            nogoods.append(dict(witness=evidence, assumptions=sorted(core), inclusion_minimal=minimal))
            if not repair:
                return dict(ok=False, status="conflict", nogoods=nogoods)
            for item in sorted(core.intersection(self.penalties)):
                branch = tuple(sorted((*removed, item)))
                if branch not in seen:
                    seen.add(branch)
                    heapq.heappush(heap, (cost+self.penalties[item], branch))
        return dict(ok=False, status="branch_limit" if heap else "hard_conflict", nogoods=nogoods)
