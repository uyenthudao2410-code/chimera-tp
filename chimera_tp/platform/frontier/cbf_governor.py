"""Small Euclidean projection QP for sampled affine barrier constraints."""

from math import isfinite, sqrt


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _factor_active(active, rows, n):
    """Two-pass Modified Gram-Schmidt factorization A_W = L @ Q with Q @ Q^T = I."""
    q_count = len(active)
    Q = []
    L = []
    for idx_row, ci in enumerate(active):
        v = list(rows[ci][0])
        l_row = [0.0] * q_count
        for _ in range(2):
            for k, qk in enumerate(Q):
                proj = _dot(v, qk)
                l_row[k] += proj
                for d in range(n):
                    v[d] -= proj * qk[d]
        norm = sqrt(_dot(v, v))
        if norm < 1e-12:
            return None
        l_row[idx_row] = norm
        inv = 1.0 / norm
        Q.append([c * inv for c in v])
        L.append(l_row)
    return L, Q


def _solve_lower(L, rhs):
    q = len(L)
    y = [0.0] * q
    for i in range(q):
        s = rhs[i]
        row = L[i]
        for j in range(i):
            s -= row[j] * y[j]
        y[i] = s / row[i]
    return y


def _solve_upper_t(L, rhs):
    q = len(L)
    r = [0.0] * q
    for i in range(q - 1, -1, -1):
        s = rhs[i]
        for j in range(i + 1, q):
            s -= L[j][i] * r[j]
        r[i] = s / L[i][i]
    return r


class BarrierQP:
    """Project nominal utilization onto A*u <= b and box [0,1]^n."""

    def __init__(self, nominal, constraints):
        self.u = tuple(map(float, nominal))
        n = len(self.u)
        if not 1 <= n <= 4 or len(constraints) > 12 or not all(map(isfinite, self.u)):
            raise ValueError("expected 1..4 controls and up to 12 finite constraints")
        self.rows = []
        for a, b in constraints:
            if len(a) != n or not all(map(isfinite, [*a, b])):
                raise ValueError("invalid barrier row")
            self.rows.append((tuple(map(float, a)), float(b)))
        for i in range(n):
            a = tuple(float(i == j) for j in range(n))
            self.rows.extend([(a, 1.0), (tuple(-v for v in a), 0.0)])
        # Exact for independent axis-aligned rows. This also handles the common 1-D controller.
        self.coupled = []
        lo, hi = [0.0] * n, [1.0] * n
        for a, b in self.rows:
            indices = [i for i, x in enumerate(a) if x]
            if len(indices) > 1:
                self.coupled.append((a, b, _dot(a, a)))
                continue
            if not indices:
                if b < 0:
                    hi[0] = -1
                continue
            (i,) = indices
            if a[i] > 0:
                hi[i] = min(hi[i], b / a[i])
            else:
                lo[i] = max(lo[i], b / a[i])
        self.box = lo, hi
        self.empty = any(l > h for l, h in zip(lo, hi))

    def _build_normalized_rows(self, lo, hi):
        """Return deduplicated unit-normal rows (tightened box + coupled) or None if contradictory."""
        n = len(self.u)
        norm_rows = []
        for j in range(n):
            pos = tuple(1.0 if d == j else 0.0 for d in range(n))
            neg = tuple(-1.0 if d == j else 0.0 for d in range(n))
            norm_rows.append((pos, hi[j], 1.0))
            norm_rows.append((neg, -lo[j], 1.0))
        for a, b, norm_sq in self.coupled:
            scale = sqrt(norm_sq)
            inv = 1.0 / scale
            na = tuple(v * inv for v in a)
            nb = b * inv
            merged = False
            for idx in range(2 * n, len(norm_rows)):
                oa, ob, oscale = norm_rows[idx]
                c = _dot(na, oa)
                if c > 1.0 - 1e-13:
                    if nb < ob:
                        norm_rows[idx] = (na, nb, scale)
                    elif nb == ob and scale > oscale:
                        norm_rows[idx] = (oa, ob, scale)
                    merged = True
                    break
                if c < -1.0 + 1e-13:
                    if nb + ob < -1e-12:
                        return None
            if not merged:
                norm_rows.append((na, nb, scale))
        return norm_rows

    def _project_dual_active_set(self, lo, hi, boxed):
        """Goldfarb-Idnani dual active-set projection for min 0.5||x - u||^2 s.t. A x <= b."""
        u = self.u
        n = len(u)
        norm_rows = self._build_normalized_rows(lo, hi)
        if norm_rows is None:
            return None

        # Start at exact dual-feasible optimum for the tightened box constraints.
        x = list(boxed)
        active = []
        lam = []
        for j in range(n):
            if u[j] > hi[j]:
                active.append(2 * j)
                lam.append(u[j] - hi[j])
            elif u[j] < lo[j]:
                active.append(2 * j + 1)
                lam.append(lo[j] - u[j])

        # Iterative Goldfarb-Idnani dual active set; strictly increases dual objective
        # on non-degenerate steps and terminates immediately on Farkas infeasibility.
        def _snap_box(vec):
            return [
                (0.0 if l == 0.0 else l)
                if v < l and l - v <= 1e-9
                else ((0.0 if h == 0.0 else h) if v > h and v - h <= 1e-9 else (0.0 if v == 0.0 else v))
                for v, l, h in zip(vec, lo, hi)
            ]

        for _ in range(128):
            active_set = set(active)
            p = -1
            best_score = 0.0
            for i, (ai, bi, scale) in enumerate(norm_rows):
                if i in active_set:
                    continue
                v = _dot(ai, x) - bi
                # Require both unit-normal and original-scale violations <= 1e-12.
                if v > 1e-12 or v * scale > 1e-12:
                    if v > best_score:
                        best_score = v
                        p = i
            if p == -1:
                snapped = _snap_box(x)
                if all(_dot(a, snapped) <= b + 1e-9 for a, b in self.rows):
                    return snapped
                # Tight final pass for extreme row scales.
                for i, (ai, bi, scale) in enumerate(norm_rows):
                    if i in active_set:
                        continue
                    v = _dot(ai, x) - bi
                    if v * scale > 1e-11 and v > best_score:
                        best_score = v
                        p = i
                if p == -1:
                    return snapped

            ap, bp, _ = norm_rows[p]
            lam_p = 0.0
            for _inner in range(n + 4):
                q = len(active)
                if q == 0:
                    z = [-c for c in ap]
                    r = []
                else:
                    fact = _factor_active(active, norm_rows, n)
                    if fact is None:
                        return None
                    L, Q = fact
                    c = [0.0] * q
                    res = list(ap)
                    for _ in range(2):
                        for k, qk in enumerate(Q):
                            proj = _dot(res, qk)
                            c[k] += proj
                            for d in range(n):
                                res[d] -= proj * qk[d]
                    z = [-v for v in res]
                    r = _solve_upper_t(L, c)

                z_norm_sq = _dot(z, z)
                t1 = float("inf")
                drop_idx = -1
                for k, rk in enumerate(r):
                    if rk > 1e-12:
                        ratio = lam[k] / rk
                        if ratio < t1 - 1e-15 or (
                            abs(ratio - t1) <= 1e-15 and (drop_idx == -1 or active[k] < active[drop_idx])
                        ):
                            t1 = ratio
                            drop_idx = k

                if z_norm_sq <= 1e-22:
                    if drop_idx == -1:
                        # Dual ray with a_p + sum(-r_k) a_k = 0 and b_p + sum(-r_k) b_k < 0:
                        # exact Farkas certificate of primal infeasibility.
                        return None
                    t = 0.0 if t1 < 0.0 else t1
                    lam = [max(0.0, lam[k] - t * r[k]) for k in range(q)]
                    lam_p += t
                    active.pop(drop_idx)
                    lam.pop(drop_idx)
                    continue

                v_p = _dot(ap, x) - bp
                t2 = 0.0 if v_p <= 0.0 else v_p / z_norm_sq
                if t2 <= t1:
                    x = [x[d] + t2 * z[d] for d in range(n)]
                    lam = [max(0.0, lam[k] - t2 * r[k]) for k in range(q)]
                    lam_p += t2
                    active.append(p)
                    lam.append(lam_p)
                    # Polish x and lam directly from the active-set QR factorization.
                    fact_new = _factor_active(active, norm_rows, n)
                    if fact_new is not None:
                        L_new, Q_new = fact_new
                        rhs = [_dot(norm_rows[ci][0], u) - norm_rows[ci][1] for ci in active]
                        y_vec = _solve_lower(L_new, rhs)
                        lam_exact = _solve_upper_t(L_new, y_vec)
                        if min(lam_exact) >= -1e-10:
                            lam = [0.0 if v < 0.0 else v for v in lam_exact]
                            x = [u[d] - sum(y_vec[k] * Q_new[k][d] for k in range(len(active))) for d in range(n)]
                            for ci in active:
                                if ci < 2 * n:
                                    x[ci // 2] = hi[ci // 2] if ci % 2 == 0 else lo[ci // 2]
                    break
                else:
                    t = 0.0 if t1 < 0.0 else t1
                    x = [x[d] + t * z[d] for d in range(n)]
                    lam = [max(0.0, lam[k] - t * r[k]) for k in range(q)]
                    lam_p += t
                    active.pop(drop_idx)
                    lam.pop(drop_idx)
            else:
                return None

        snapped = _snap_box(x)
        return snapped if all(_dot(a, snapped) <= b + 1e-9 for a, b in self.rows) else None

    def project(self):
        u = self.u
        if self.empty:
            return None
        lo, hi = self.box
        boxed = [min(h, max(l, x)) for l, h, x in zip(lo, hi, u)]
        if not self.coupled or all(_dot(a, boxed) <= b for a, b, _ in self.coupled):
            return boxed
        if len(self.coupled) == 1:
            a, b, norm = self.coupled[0]
            if norm:
                multiplier = (_dot(a, u) - b) / norm
                if multiplier >= 0:
                    candidate = [x - multiplier * v for x, v in zip(u, a)]
                    if all(l <= x <= h for l, x, h in zip(lo, candidate, hi)):
                        return candidate
        return self._project_dual_active_set(lo, hi, boxed)


def govern(nominal, barriers, *, dt_s, gamma, guard):
    """Each margin h evolves at h_dot >= drift + gains*u - disturbance_bound."""
    if not isinstance(guard, dict) or guard.get("accepted") is not True or guard.get("decision") != "accept":
        return dict(ok=False, reason="peer_guard", control=None)
    if not all(map(isfinite, (dt_s, gamma))) or dt_s <= 0 or gamma <= 0 or dt_s * gamma > 1 or not barriers:
        raise ValueError("require 0 < gamma*dt <= 1 and at least one barrier")
    nominal_vec = tuple(map(float, nominal))
    if not 1 <= len(nominal_vec) <= 4 or not all(map(isfinite, nominal_vec)):
        raise ValueError("expected 1..4 finite controls")
    rows = []
    for v in barriers:
        h, drift, error = v["margin"], v["drift"], v["disturbance_bound"]
        if not all(map(isfinite, (h, drift, error))) or error < 0:
            raise ValueError("invalid physical bounds")
        if h < 0:
            return dict(
                ok=False,
                reason="outside_safe_set",
                control=None,
                safe_fallback_control=[0.0] * len(nominal_vec),
                auto_activated=False,
            )
        rows.append(([-x for x in v["gains"]], drift + gamma * h - error))
    x = BarrierQP(nominal_vec, rows).project()
    result = dict(
        ok=x is not None,
        control=x,
        reason="projected" if x is not None else "infeasible",
        max_violation=None if x is None else max(0.0, max(_dot(a, x) - b for a, b in rows)),
        auto_activated=False,
    )
    if x is None:
        result["safe_fallback_control"] = [0.0] * len(nominal_vec)
    return result
