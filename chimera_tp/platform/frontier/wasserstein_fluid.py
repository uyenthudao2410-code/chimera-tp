"""Finite entropic transport and categorical Fisher–Rao diagnostics. Advisory only."""

from __future__ import annotations

from collections import deque
from math import acos, exp, fsum, inf, isfinite, log, sqrt


def _distribution(values):
    if not 1 <= len(values) <= 32:
        raise ValueError("expected 1..32 probability bins")
    p = [float(v) for v in values]
    if not all(isfinite(v) and v >= 0 for v in p) or abs(fsum(p) - 1) > 1e-12:
        raise ValueError("probabilities must be non-negative, finite and sum to one")
    return p


def _positive(value, name):
    value = float(value)
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return value


def _costs(costs, n, m):
    if len(costs) != n or any(len(row) != m for row in costs):
        raise ValueError("cost matrix dimensions must match the marginals")
    c = [[inf if x is None else float(x) for x in row] for row in costs]
    if any(x != inf and (not isfinite(x) or x < 0) for row in c for x in row):
        raise ValueError("use nonnegative costs, null or positive infinity")
    return c


def telemetry_costs(telemetry, weights):
    """Weighted non-Euclidean cost. A missing admission decision/measurement closes the edge."""
    metrics = ("rtt_ms", "temperature_c", "watts", "quota_cu", "commit_mib")
    if set(weights) != set(metrics):
        raise ValueError("supply a cost per unit for each of the five telemetry fields")
    w = [float(weights[k]) for k in metrics]
    if not all(isfinite(v) and v >= 0 for v in w):
        raise ValueError("invalid cost weights")
    if not 1 <= len(telemetry) <= 32 or any(not 1 <= len(r) <= 32 for r in telemetry):
        raise ValueError("telemetry matrix exceeds 32x32")
    result = []
    for row in telemetry:
        costs = []
        for sample in row:
            cost = inf
            guard = sample.get("guard", {}) if isinstance(sample, dict) else {}
            if isinstance(guard, dict) and guard.get("accepted") is True and guard.get("decision") == "accept":
                if all(type(sample.get(k)) in (int, float) and
                       isfinite(sample[k]) and sample[k] >= 0 for k in metrics):
                    cost = fsum(v * sample[k] for k, v in zip(metrics, w))
            costs.append(cost)
        result.append(costs)
    return result


def _feasible_support(p, q, cost):
    """Transport max-flow, then remove edges forced to zero on the feasible face."""
    n, m = len(p), len(q)
    s, t = n + m, n + m + 1
    residual = [{} for _ in range(t + 1)]

    def edge(i, j, cap):
        residual[i][j], residual[j][i] = cap, 0.0

    for i, v in enumerate(p):
        edge(s, i, v)
    for j, v in enumerate(q):
        edge(n + j, t, v)
    for i, row in enumerate(cost):
        for j, c in enumerate(row):
            if c != inf and p[i] and q[j]:
                edge(i, n + j, 2.0)
    while True:
        parent = {s: -1}
        queue = deque([s])
        while queue and t not in parent:
            u = queue.popleft()
            for v, capacity in residual[u].items():
                if capacity > 0 and v not in parent:
                    parent[v] = u
                    queue.append(v)
        if t not in parent:
            break
        v, amount = t, 1.0
        while v != s:
            u = parent[v]
            amount = min(amount, residual[u][v])
            v = u
        v = t
        while v != s:
            u = parent[v]
            residual[u][v] -= amount
            residual[v][u] += amount
            v = u
    if sum(residual[s].values()) > 1e-14:
        return False
    for j in range(m):
        reachable = {n + j}
        queue = deque(reachable)
        while queue:
            u = queue.popleft()
            for v, cap in residual[u].items():
                if v < s and cap > 0 and v not in reachable:
                    reachable.add(v)
                    queue.append(v)
        for i in range(n):
            if i not in reachable:
                cost[i][j] = inf
    return True


def _lse(values):
    peak = max(values)
    return peak + log(fsum(exp(x - peak) for x in values))


def sinkhorn(source, target, costs, *, epsilon=1.0, tolerance=1e-8, max_iterations=512):
    """Balance a Gibbs kernel in log space. Incomplete solves never return a routable plan."""
    p, q = _distribution(source), _distribution(target)
    c = _costs(costs, len(p), len(q))
    eps = _positive(epsilon, "epsilon")
    tol = _positive(tolerance, "tolerance")
    if tol > 1e-3 or type(max_iterations) is not int or not 1 <= max_iterations <= 4096:
        raise ValueError("tolerance must be <= 0.001 and iterations in 1..4096")
    if any(inf in row for row in c) and not _feasible_support(p, q, c):
        return dict(ok=False, error="infeasible_support", plan=None)
    ii = [i for i, v in enumerate(p) if v]
    jj = [j for j, v in enumerate(q) if v]
    js = {i: [j for j in jj if c[i][j] < inf] for i in ii}
    rows = {j: [i for i in ii if c[i][j] < inf] for j in jj}
    if not all(js.values()) or not all(rows.values()):
        return dict(ok=False, error="infeasible_support", plan=None)
    kernel = {}
    for i in ii:
        base = min(c[i][j] for j in js[i])
        for j in js[i]:
            k = -(c[i][j] - base) / eps
            if not isfinite(k):
                raise ValueError("cost/epsilon exceeds numerical range")
            kernel[i, j] = k
    lp, lq = {i: log(p[i]) for i in ii}, {j: log(q[j]) for j in jj}
    v = dict.fromkeys(jj, 0.0)
    # For equal binary marginals the optimum has equal diagonal entries.
    # Its log column-scaling ratio follows by equating the row partition functions.
    if p == q == [0.5, 0.5] and len(kernel) == 4:
        v[1] = (kernel[0, 0] + kernel[1, 0] - kernel[0, 1] - kernel[1, 1]) / 2
        if not isfinite(v[1]):
            v[1] = 0.0
    for step in range(1, max_iterations + 1):
        u = {i: lp[i] - _lse([kernel[i, j]+v[j] for j in js[i]]) for i in ii}
        v = {j: lq[j] - _lse([kernel[i, j]+u[i] for i in rows[j]]) for j in jj}
        plan = [[0.0] * len(q) for _ in p]
        for (i, j), k in kernel.items():
            plan[i][j] = exp(k + u[i] + v[j])
        residual = max(max(abs(fsum(row)-a) for row, a in zip(plan, p)),
                       max(abs(fsum(col)-b) for col, b in zip(zip(*plan), q)))
        if residual <= tol:
            work = fsum(plan[i][j]*c[i][j] for i, j in kernel)
            entropy = fsum(vv*log(vv) for row in plan for vv in row if vv)
            return dict(ok=True, plan=plan, cost=work, objective=work+eps*entropy,
                        residual_linf=residual, iterations=step, auto_activated=False)
    return dict(ok=False, error="iteration_limit", plan=None, iterations=step, residual_linf=residual)


def proximal_step(previous, distances, energy, *, tau, epsilon=1.0, admitted):
    """One finite entropic JKO step for a linear destination energy and a supplied metric."""
    p = _distribution(previous)
    n = len(p)
    d = _costs(distances, n, n)
    e = [float(x) for x in energy]
    if len(e) != n or len(admitted) != n or not all(isfinite(x) for x in e):
        raise ValueError("supply one finite potential and admission decision per destination")
    if any(d[i][i] != 0 or d[i][j] != d[j][i] or (i != j and d[i][j] <= 0)
           for i in range(n) for j in range(n)):
        raise ValueError("distances must define a symmetric extended metric")
    if any(d[i][j] > d[i][k]+d[k][j]+1e-12 for i in range(n) for j in range(n) for k in range(n)):
        raise ValueError("metric violates triangle inequality")
    tau, eps = _positive(tau, "tau"), _positive(epsilon, "epsilon")
    dest = [0.0] * n
    for i, mass in enumerate(p):
        if not mass:
            continue
        allowed = [j for j in range(n) if admitted[j] is True and isfinite(d[i][j])]
        if not allowed:
            return dict(ok=False, error="infeasible_support", distribution=None)
        costs = [e[j]+(d[i][j]*d[i][j])/(2*tau) for j in allowed]
        if not all(map(isfinite, costs)):
            raise ValueError("proximal costs exceed numerical range")
        best = min(costs)
        weights = [exp(-(v-best)/eps) for v in costs]
        z = fsum(weights)
        for j, weight in zip(allowed, weights):
            dest[j] += mass * weight / z
    return dict(ok=True, distribution=dest, auto_activated=False)


def fisher_rao(before, after):
    p, q = _distribution(before), _distribution(after)
    if len(p) != len(q):
        raise ValueError("category sets must match")
    affinity = fsum(sqrt(x*y) for x, y in zip(p, q))
    return 0.0 if p == q else 2 * acos(min(1.0, affinity))


def drift_monitor(reference, calibration, observations, *, false_alarm_rate=0.05):
    """Split-conformal tail scores for Fisher–Rao drift under exchangeable normal windows."""
    if not 0 < false_alarm_rate < 1 or not 4 <= len(calibration) <= 2048 or len(observations) > 2048:
        raise ValueError("invalid calibration set, observation window or false-alarm level")
    from bisect import bisect_left
    base = sorted(fisher_rao(reference, q) for q in calibration)
    windows = []
    for i, q in enumerate(observations):
        distance = fisher_rao(reference, q)
        p_value = (1+len(base)-bisect_left(base, distance))/(1+len(base))
        windows.append(dict(index=i, distance_rad=distance, p_value=p_value, alert=p_value <= false_alarm_rate))
    return dict(ok=True, windows=windows, first_alert=next((v["index"] for v in windows if v["alert"]), None),
                calibration_windows=len(base), false_alarm_rate=false_alarm_rate)

