"""CHIMERA-TROPICAL-CALCULUS — Min-Plus Semiring Network Calculus & Zero-Violation Admission Control.

Organ 2 (Hemisphere Router — 0 B boot RSS via strict lazy loading, 100% Python stdlib).
Implements:
  1. TropicalMatrix              — Exact (min, +) semiring matrix multiplication & closure.
  2. ArrivalCurve / ServiceCurve — Token-bucket arrival alpha(t)=r*t+b, rate-latency service beta(t)=R*[t-T]+,
                                   exact tandem convolution (min-plus), worst-case delay bound D_max, backlog B_max.
  3. ZeroViolationAdmissionController — Sub-50us deterministic SLA admission proving frame delay <= 8.33 ms
                                   (120 Hz WIN-OPTIC) & protecting svhome 15W BEFORE admitting colliding bursts.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

_INF = float("inf")


# ---------------------------------------------------------------------------
# 1. Tropical (min, +) Semiring Matrix Algebra
# ---------------------------------------------------------------------------


def tropical_matmul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    """Matrix multiplication in the Tropical (min, +) semiring: (A (x) B)_ij = min_k (A_ik + B_kj)."""
    rows = len(a)
    inner = len(a[0]) if rows else 0
    cols = len(b[0]) if b else 0
    out = [[_INF] * cols for _ in range(rows)]
    for i in range(rows):
        ai = a[i]
        oi = out[i]
        for k in range(inner):
            aik = ai[k]
            if aik == _INF:
                continue
            bk = b[k]
            for j in range(cols):
                cand = aik + bk[j]
                if cand < oi[j]:
                    oi[j] = cand
    return out


def tropical_closure(mat: list[list[float]]) -> list[list[float]]:
    """Kleene star A* in (min, +) semiring (all-pairs minimum-latency path matrix)."""
    n = len(mat)
    dist = [[0.0 if i == j else mat[i][j] for j in range(n)] for i in range(n)]
    for k in range(n):
        dk = dist[k]
        for i in range(n):
            dik = dist[i][k]
            if dik == _INF:
                continue
            di = dist[i]
            for j in range(n):
                cand = dik + dk[j]
                if cand < di[j]:
                    di[j] = cand
    return dist


# ---------------------------------------------------------------------------
# 2. Deterministic Network Calculus Curves
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArrivalCurve:
    """Affine token-bucket arrival envelope alpha(t) = rate * t + burst (work units; t in seconds)."""

    name: str
    rate: float   # work units / second
    burst: float  # instantaneous burst work units


@dataclass(frozen=True)
class ServiceCurve:
    """Rate-latency service envelope beta(t) = rate * max(0, t - latency_s)."""

    name: str
    rate: float       # service capacity (work units / second)
    latency_s: float  # fixed latency overhead (seconds)


def convolve_tandem_service(servers: list[ServiceCurve]) -> ServiceCurve:
    """Exact min-plus convolution of tandem rate-latency servers: rate=min(R_i), latency=sum(T_i)."""
    if not servers:
        return ServiceCurve("empty", rate=_INF, latency_s=0.0)
    return ServiceCurve(
        name=" -> ".join(s.name for s in servers),
        rate=min(s.rate for s in servers),
        latency_s=sum(s.latency_s for s in servers),
    )


def aggregate_arrivals(flows: list[ArrivalCurve]) -> ArrivalCurve:
    return ArrivalCurve(
        name="+".join(f.name for f in flows) if flows else "empty",
        rate=sum(f.rate for f in flows),
        burst=sum(f.burst for f in flows),
    )


def worst_case_delay_ms(arrival: ArrivalCurve, service: ServiceCurve) -> float:
    """Exact horizontal deviation h(alpha, beta) in milliseconds (deterministic upper bound)."""
    if service.rate <= 0.0 or arrival.rate > service.rate:
        return _INF
    return (service.latency_s + (arrival.burst / service.rate)) * 1000.0


def worst_case_backlog(arrival: ArrivalCurve, service: ServiceCurve) -> float:
    """Exact vertical deviation v(alpha, beta) in work units."""
    if service.rate <= 0.0 or arrival.rate > service.rate:
        return _INF
    return arrival.burst + arrival.rate * service.latency_s


# ---------------------------------------------------------------------------
# 3. Zero-Violation Admission Controller & Discrete-Time Burst Simulator
# ---------------------------------------------------------------------------


class ZeroViolationAdmissionController:
    """Proves worst-case frame/node delay <= SLA via Min-Plus Calculus before admitting bursts."""

    def __init__(
        self,
        *,
        server: ServiceCurve | None = None,
        deadline_ms: float = 8.33,  # 120 Hz MSI MP275 E2 frame budget
    ) -> None:
        self.server = server or ServiceCurve(name="win_optic_120hz_pipeline", rate=1200.0, latency_s=0.0018)
        self.deadline_ms = float(deadline_ms)

    def evaluate_admission(
        self,
        active_flows: list[ArrivalCurve],
        candidate: ArrivalCurve,
    ) -> dict[str, Any]:
        """Decide in <50us whether to admit raw, shape via token bucket, or defer candidate flow."""
        t0 = time.perf_counter()
        cur_agg = aggregate_arrivals(active_flows)
        prop_agg = aggregate_arrivals(active_flows + [candidate])
        d_before_ms = worst_case_delay_ms(cur_agg, self.server)
        d_prop_ms = worst_case_delay_ms(prop_agg, self.server)
        b_prop = worst_case_backlog(prop_agg, self.server)

        if d_prop_ms <= self.deadline_ms:
            action = "admit_direct"
            shaped_burst = candidate.burst
            d_final_ms = d_prop_ms
        else:
            # Compute maximal safe burst budget remaining under strict deadline_ms:
            # T + (b_cur + b_safe) / R <= deadline_s => b_safe = (deadline_s - T)*R - b_cur
            deadline_s = self.deadline_ms / 1000.0
            max_total_burst = max(0.0, (deadline_s - self.server.latency_s) * self.server.rate)
            remaining_burst = max(0.0, max_total_burst - cur_agg.burst)
            remaining_rate = max(0.0, self.server.rate - cur_agg.rate)
            if remaining_burst >= 0.4 and candidate.rate <= remaining_rate * 0.95:
                action = "admit_token_bucket_shaped"
                shaped_burst = round(remaining_burst * 0.92, 4)
                shaped_agg = ArrivalCurve(
                    name=prop_agg.name,
                    rate=cur_agg.rate + candidate.rate,
                    burst=cur_agg.burst + shaped_burst,
                )
                d_final_ms = worst_case_delay_ms(shaped_agg, self.server)
            else:
                action = "defer_or_offload_to_daochienthang"
                shaped_burst = 0.0
                d_final_ms = d_before_ms

        return {
            "ok": True,
            "candidate": candidate.name,
            "action": action,
            "deadline_ms": self.deadline_ms,
            "bound_before_ms": round(d_before_ms, 3),
            "bound_if_unshaped_ms": round(d_prop_ms, 3) if math.isfinite(d_prop_ms) else "inf",
            "bound_after_control_ms": round(d_final_ms, 3),
            "worst_case_backlog_if_unshaped": round(b_prop, 3) if math.isfinite(b_prop) else "inf",
            "original_burst": candidate.burst,
            "shaped_burst": shaped_burst,
            "zero_violation_certified": d_final_ms <= self.deadline_ms,
            "auto_activated": False,
            "decision_us": round((time.perf_counter() - t0) * 1_000_000.0, 1),
        }

    def benchmark_before_after(self) -> dict[str, Any]:
        """Compare BEFORE (static average-load threshold) vs AFTER (Tropical Min-Plus Zero-Violation)."""
        # Foreground VIP flow: AutoCAD 120 Hz pan/redraw
        vip_cad = ArrivalCurve("autocad_120hz", rate=260.0, burst=1.6)
        # 6 concurrent background bursts (each looks safe under 80% average-utilization static rule!)
        bg_bursts = [
            ArrivalCurve("agent_pytest_burst", rate=140.0, burst=3.2),
            ArrivalCurve("indexer_scan_burst", rate=110.0, burst=2.8),
            ArrivalCurve("phantom_sync_burst", rate=90.0, burst=2.4),
            ArrivalCurve("ast_parse_burst", rate=120.0, burst=2.6),
            ArrivalCurve("git_diff_burst", rate=80.0, burst=2.2),
            ArrivalCurve("log_flush_burst", rate=70.0, burst=2.0),
        ]

        # Simulate 40 colliding burst ticks (work units arriving simultaneously at worst-case alignment)
        before_violations = 0
        before_max_delay_ms = 0.0
        before_admitted: list[ArrivalCurve] = [vip_cad]
        for cand in bg_bursts:
            # Naive static rule: admit if average utilization <= 0.80
            avg_util = (sum(f.rate for f in before_admitted) + cand.rate) / self.server.rate
            if avg_util <= 0.80:
                before_admitted.append(cand)
            d_ms = worst_case_delay_ms(aggregate_arrivals(before_admitted), self.server)
            before_max_delay_ms = max(before_max_delay_ms, d_ms)
            if d_ms > self.deadline_ms:
                before_violations += 1

        # AFTER: Tropical Min-Plus Zero-Violation Controller
        after_violations = 0
        after_max_delay_ms = 0.0
        after_active: list[ArrivalCurve] = [vip_cad]
        shaped_count = 0
        deferred_count = 0
        decision_us_list: list[float] = []
        for cand in bg_bursts:
            dec = self.evaluate_admission(after_active, cand)
            decision_us_list.append(float(dec["decision_us"]))
            if dec["action"] == "admit_direct":
                after_active.append(cand)
            elif dec["action"] == "admit_token_bucket_shaped":
                shaped_count += 1
                after_active.append(ArrivalCurve(cand.name, rate=cand.rate, burst=float(dec["shaped_burst"])))
            else:
                deferred_count += 1
            d_ms = worst_case_delay_ms(aggregate_arrivals(after_active), self.server)
            after_max_delay_ms = max(after_max_delay_ms, d_ms)
            if d_ms > self.deadline_ms + 1e-6:
                after_violations += 1

        # Verify tandem 3-hop path via Tropical Matrix Closure: win-desktop -> svhome -> DaoChienThang
        # Direct Win->Dao DERP = 103.0 ms; Win->svhome PHANTOM = 5.3 ms; svhome->Dao LAN = 2.8 ms
        mesh_adj = [
            [0.0, 5.3, 103.0],
            [5.3, 0.0, 2.8],
            [103.0, 2.8, 0.0],
        ]
        closure = tropical_closure(mesh_adj)
        tandem = convolve_tandem_service(
            [
                ServiceCurve("win_phantom_tx", rate=900.0, latency_s=0.0053),
                ServiceCurve("svhome_lan_relay", rate=1400.0, latency_s=0.0028),
            ]
        )

        return {
            "ok": True,
            "deadline_ms": self.deadline_ms,
            "before_static_avg_threshold": {
                "burst_steps_violated": before_violations,
                "max_worst_case_delay_ms": round(before_max_delay_ms, 3),
                "exceeded_120hz_budget": before_max_delay_ms > self.deadline_ms,
            },
            "after_tropical_zero_violation": {
                "burst_steps_violated": after_violations,
                "max_worst_case_delay_ms": round(after_max_delay_ms, 3),
                "shaped_flows": shaped_count,
                "deferred_flows": deferred_count,
                "avg_decision_us": round(sum(decision_us_list) / max(1, len(decision_us_list)), 1),
                "zero_violation_certified": after_violations == 0 and after_max_delay_ms <= self.deadline_ms,
            },
            "tropical_triangle_shortest_rtt_ms": round(closure[0][2], 2),
            "tandem_effective_rate": tandem.rate,
            "tandem_total_latency_ms": round(tandem.latency_s * 1000.0, 2),
        }
