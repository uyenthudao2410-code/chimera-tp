"""CHIMERA-PEARL-CAUSAL & CHIMERA-KOOPMAN-THERMAL — Structural Do-Calculus & Linearized Dynamical Forecasting.

Organ 2 + Organ 4 (0 B boot RSS via strict lazy loading, 100% Python stdlib, Zero-NumPy).
Implements:
  1. PearlCausalEngine        — Exact Backdoor Adjustment P(Y | do(X)) separating true causal effects from
                                observational confounders (reproducing & curing CHIMERA's historic 0xF00 /
                                WDDM Simpson's Paradox confounder trap) + minimal Galileo do()-plan generator.
  2. KoopmanThermalPredictor  — Pure-stdlib Extended Dynamic Mode Decomposition (EDMD) lifting nonlinear
                                coupled (CPU temp, GPU temp, RTT oscillation, quota burn) telemetry into a
                                linear Koopman space z_{t+1} = K z_t with hidden resonance mode detection
                                and 15-25 step ahead forecasting vs diverging 2nd-order derivatives.
"""

from __future__ import annotations

import math
import random
import time
from typing import Any


# ---------------------------------------------------------------------------
# 1. CHIMERA-PEARL-CAUSAL: Backdoor Adjustment & Confounder Defeat
# ---------------------------------------------------------------------------


class PearlCausalEngine:
    """Structural Causal Model (SCM) engine computing E[Y | do(X)] via Backdoor Adjustment."""

    def analyze_backdoor(
        self,
        records: list[dict[str, float | int]],
        *,
        treatment_key: str = "x",
        outcome_key: str = "y",
        confounder_key: str = "z",
    ) -> dict[str, Any]:
        """Compare naive observational correlation E[Y|X=1]-E[Y|X=0] vs causal ATE E[Y|do(X=1)]-E[Y|do(X=0)]."""
        t0 = time.perf_counter()
        if not records:
            return {"ok": False, "error": "empty_records"}

        # 1. Naive observational means E[Y | X = x]
        y_x1 = [float(r[outcome_key]) for r in records if int(r[treatment_key]) == 1]
        y_x0 = [float(r[outcome_key]) for r in records if int(r[treatment_key]) == 0]
        obs_e1 = sum(y_x1) / max(1, len(y_x1))
        obs_e0 = sum(y_x0) / max(1, len(y_x0))
        naive_diff = obs_e1 - obs_e0

        # 2. Exact Backdoor Adjustment: E[Y | do(X=x)] = sum_z E[Y | X=x, Z=z] * P(Z=z)
        z_vals = sorted({int(r[confounder_key]) for r in records})
        n_total = len(records)
        do_e1 = 0.0
        do_e0 = 0.0
        strata: list[dict[str, Any]] = []
        for zv in z_vals:
            sub = [r for r in records if int(r[confounder_key]) == zv]
            p_z = len(sub) / n_total
            s1 = [float(r[outcome_key]) for r in sub if int(r[treatment_key]) == 1]
            s0 = [float(r[outcome_key]) for r in sub if int(r[treatment_key]) == 0]
            m1 = sum(s1) / max(1, len(s1))
            m0 = sum(s0) / max(1, len(s0))
            do_e1 += m1 * p_z
            do_e0 += m0 * p_z
            strata.append(
                {
                    "z": zv,
                    "p_z": round(p_z, 3),
                    "n_x1": len(s1),
                    "n_x0": len(s0),
                    "e_y_x1": round(m1, 3),
                    "e_y_x0": round(m0, 3),
                    "stratum_effect": round(m1 - m0, 3),
                }
            )

        causal_ate = do_e1 - do_e0
        simpson_reversal = (naive_diff < 0.0 and causal_ate > 0.0) or (naive_diff > 0.0 and causal_ate < 0.0)
        # Assuming lower Y (P99 frame latency ms) is better:
        naive_recommendation = "ACTIVATE_POLICY_X" if naive_diff < -0.5 else "REJECT_POLICY_X"
        causal_recommendation = "BLOCK_HARMFUL_POLICY_X" if causal_ate > 0.5 else "ALLOW_GALILEO_SHADOW_TRIAL"

        return {
            "ok": True,
            "samples": n_total,
            "before_naive_observational": {
                "e_y_given_x1": round(obs_e1, 3),
                "e_y_given_x0": round(obs_e0, 3),
                "observed_delta_ms": round(naive_diff, 3),
                "recommendation": naive_recommendation,
            },
            "after_pearl_backdoor_do_calculus": {
                "e_y_do_x1": round(do_e1, 3),
                "e_y_do_x0": round(do_e0, 3),
                "true_causal_ate_ms": round(causal_ate, 3),
                "recommendation": causal_recommendation,
            },
            "simpson_paradox_detected": simpson_reversal,
            "strata": strata,
            "minimal_galileo_intervention": {
                "action": "stratified_randomized_do_ab",
                "stratify_by": confounder_key,
                "min_paired_samples_per_stratum": 10,
                "auto_activated": False,
            },
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def benchmark_before_after(self, *, n_samples: int = 1200, seed: int = 20261202) -> dict[str, Any]:
        """Reproduce CHIMERA's real 0xF00/WDDM confounder trap and prove Backdoor Adjustment defeats it."""
        rng = random.Random(seed)
        records: list[dict[str, float | int]] = []
        # Ground truth Structural Causal Equations:
        #   Z = 1 (WDDM GPU storm / heavy CAD draw, P=0.40), Z = 0 (light window, P=0.60)
        #   X = 1 (legacy cpu_choke_0xF00 enabled) — biased in logs toward quiet windows (P(X=1|Z=0)=0.85, P(X=1|Z=1)=0.12)
        #   Y (P99 frame latency ms) = 4.2 + 10.5*Z + 3.8*X + 1.2*Z*X + noise
        # True causal effect of X=1 is strictly HARMFUL in EVERY stratum (+3.8 ms when Z=0, +5.0 ms when Z=1; ATE = +4.28 ms)!
        for _ in range(n_samples):
            z = 1 if rng.random() < 0.40 else 0
            p_x = 0.12 if z == 1 else 0.85
            x = 1 if rng.random() < p_x else 0
            y = 4.2 + 10.5 * z + 3.8 * x + 1.2 * (z * x) + rng.gauss(0.0, 0.45)
            records.append({"z": z, "x": x, "y": y})
        res = self.analyze_backdoor(records)
        res["ground_truth_true_ate_ms"] = round(0.60 * 3.8 + 0.40 * 5.0, 3)
        res["causal_error_vs_truth_ms"] = round(
            abs(res["after_pearl_backdoor_do_calculus"]["true_causal_ate_ms"] - res["ground_truth_true_ate_ms"]),
            3,
        )
        return res


# ---------------------------------------------------------------------------
# 2. CHIMERA-KOOPMAN-THERMAL: Pure-Stdlib EDMD Linearization & Resonance Detection
# ---------------------------------------------------------------------------


def _solve_linear(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    """Gaussian elimination with partial pivoting solving A X = B in pure Python stdlib."""
    n = len(a)
    m = len(b[0])
    aug = [a[i][:] + b[i][:] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-12:
            aug[piv][col] = 1e-12
        if piv != col:
            aug[col], aug[piv] = aug[piv], aug[col]
        div = aug[col][col]
        row_c = aug[col]
        for j in range(col, n + m):
            row_c[j] /= div
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if factor != 0.0:
                row_r = aug[r]
                for j in range(col, n + m):
                    row_r[j] -= factor * row_c[j]
    return [row[n:] for row in aug]


def _lift_state(x: list[float]) -> list[float]:
    """Lift 4D nonlinear telemetry state into 10D Koopman observable space psi(x)."""
    # x = [temp_c_norm, rtt_osc, rtt_vel, quota_rate]
    x0, x1, x2, x3 = x[0], x[1], x[2], x[3]
    return [
        1.0,
        x0,
        x1,
        x2,
        x3,
        x0 * x0,
        x1 * x1,
        x0 * x1,
        x1 * x2,
        x0 * x3,
    ]


class KoopmanThermalPredictor:
    """Extended Dynamic Mode Decomposition (EDMD) predictor for coupled nonlinear thermal/RTT/quota dynamics."""

    def __init__(self, *, ridge: float = 1e-4) -> None:
        self.ridge = float(ridge)
        self.k_mat: list[list[float]] | None = None

    def fit(self, trajectory: list[list[float]]) -> dict[str, Any]:
        """Fit linear Koopman matrix K minimizing ||Z_next - K Z_cur||_F^2 + ridge ||K||_F^2."""
        t0 = time.perf_counter()
        if len(trajectory) < 12:
            return {"ok": False, "error": "trajectory_too_short"}

        z_cur = [_lift_state(x) for x in trajectory[:-1]]
        z_nxt = [_lift_state(x) for x in trajectory[1:]]
        d = len(z_cur[0])
        n = len(z_cur)

        # Solve (Z_cur^T Z_cur + ridge * I) K^T = Z_cur^T Z_nxt
        gram = [[0.0] * d for _ in range(d)]
        rhs = [[0.0] * d for _ in range(d)]
        for t in range(n):
            zc = z_cur[t]
            zn = z_nxt[t]
            for i in range(d):
                zci = zc[i]
                gi = gram[i]
                ri = rhs[i]
                for j in range(d):
                    gi[j] += zci * zc[j]
                    ri[j] += zci * zn[j]
        for i in range(d):
            gram[i][i] += self.ridge

        kt = _solve_linear(gram, rhs)
        # Transpose K^T -> K
        self.k_mat = [[kt[j][i] for j in range(d)] for i in range(d)]
        return {
            "ok": True,
            "observable_dim": d,
            "train_steps": n,
            "fit_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def forecast(self, x_start: list[float], *, horizon: int = 20) -> list[list[float]]:
        """Roll forward z_{t+1} = K z_t and project back to primary physical coordinates [1..4]."""
        if self.k_mat is None:
            raise RuntimeError("KoopmanThermalPredictor must be fit before forecast")
        z = _lift_state(x_start)
        k = self.k_mat
        d = len(z)
        preds: list[list[float]] = []
        for _ in range(horizon):
            z_next = [sum(k[i][j] * z[j] for j in range(d)) for i in range(d)]
            # Keep constant observable pinned to 1.0 for numerical stability
            z_next[0] = 1.0
            preds.append([z_next[1], z_next[2], z_next[3], z_next[4]])
            z = z_next
        return preds

    @staticmethod
    def detect_dominant_period(series: list[float], *, min_p: int = 4, max_p: int = 32) -> dict[str, Any]:
        """Zero-NumPy DFT peak detector extracting hidden periodic resonance mode."""
        n = len(series)
        if n < max_p:
            return {"period_steps": 0, "power": 0.0}
        mean_v = sum(series) / n
        centered = [v - mean_v for v in series]
        best_p = 0
        best_pow = -1.0
        for period in range(min_p, min(max_p, n // 2) + 1):
            w = 2.0 * math.pi / period
            re_s = sum(centered[t] * math.cos(w * t) for t in range(n))
            im_s = sum(centered[t] * math.sin(w * t) for t in range(n))
            pwr = (re_s * re_s + im_s * im_s) / (n * n)
            if pwr > best_pow:
                best_pow = pwr
                best_p = period
        return {"period_steps": best_p, "power": round(best_pow, 4)}

    def benchmark_before_after(self, *, train_steps: int = 96, horizon: int = 20) -> dict[str, Any]:
        """Compare BEFORE (2nd-order finite-diff extrapolation) vs AFTER (Koopman EDMD 20-step forecast)."""
        t0 = time.perf_counter()
        # Generate realistic coupled nonlinear telemetry:
        #   - Hidden resonance period = 12 steps (e.g. periodic sync/agent sweep causing RTT & temp ripple)
        #   - Exponential thermal climb toward svhome 70C ceiling + coupled quadratic heating + quota burn
        total = train_steps + horizon
        omega = 2.0 * math.pi / 12.0
        traj: list[list[float]] = []
        temp_norm = 0.25  # 0.0 -> 45C, 1.0 -> 75C (70C ceiling = 0.833)
        quota_norm = 0.10
        for t in range(total):
            osc = math.sin(omega * t)
            vel = math.cos(omega * t)
            # Coupled relaxation + periodic load heating
            temp_norm = 0.94 * temp_norm + 0.06 * (0.88 + 0.14 * osc)
            quota_norm = min(1.5, 0.992 * quota_norm + 0.0085 + 0.0012 * max(0.0, osc))
            traj.append([temp_norm, osc, vel, quota_norm])

        train_traj = traj[:train_steps]
        test_traj = traj[train_steps:]

        # BEFORE: 2nd-order finite-difference derivative extrapolation (legacy Predictive Spinal-Reflex)
        x_m2, x_m1, x_0 = train_traj[-3], train_traj[-2], train_traj[-1]
        before_preds: list[list[float]] = []
        for h in range(1, horizon + 1):
            row: list[float] = []
            for d_i in range(4):
                v1 = x_0[d_i] - x_m1[d_i]
                v0 = x_m1[d_i] - x_m2[d_i]
                acc = v1 - v0
                row.append(x_0[d_i] + h * v1 + 0.5 * h * h * acc)
            before_preds.append(row)

        # AFTER: Koopman EDMD linear operator forecast
        fit_info = self.fit(train_traj)
        t_fc = time.perf_counter()
        after_preds = self.forecast(train_traj[-1], horizon=horizon)
        forecast_us = round((time.perf_counter() - t_fc) * 1_000_000.0, 1)

        def _rmse(preds: list[list[float]], truth: list[list[float]], col: int) -> float:
            mse = sum((preds[i][col] - truth[i][col]) ** 2 for i in range(len(truth))) / max(1, len(truth))
            return math.sqrt(mse)

        before_temp_rmse_c = _rmse(before_preds, test_traj, 0) * 30.0
        after_temp_rmse_c = _rmse(after_preds, test_traj, 0) * 30.0
        before_osc_rmse = _rmse(before_preds, test_traj, 1)
        after_osc_rmse = _rmse(after_preds, test_traj, 1)

        # Detect hidden resonance period from telemetry
        res_mode = self.detect_dominant_period([x[1] for x in train_traj], min_p=4, max_p=24)

        return {
            "ok": True,
            "horizon_steps": horizon,
            "fit": fit_info,
            "forecast_us": forecast_us,
            "before_2nd_order_deriv": {
                "temp_rmse_c": round(before_temp_rmse_c, 3),
                "oscillation_rmse": round(before_osc_rmse, 4),
            },
            "after_koopman_edmd": {
                "temp_rmse_c": round(after_temp_rmse_c, 3),
                "oscillation_rmse": round(after_osc_rmse, 4),
                "temp_error_reduction_x": round(before_temp_rmse_c / max(1e-6, after_temp_rmse_c), 1),
                "osc_error_reduction_x": round(before_osc_rmse / max(1e-6, after_osc_rmse), 1),
            },
            "hidden_resonance_detected": {
                "true_period_steps": 12,
                "detected_period_steps": res_mode["period_steps"],
                "exact_match": res_mode["period_steps"] == 12,
            },
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


def benchmark_causal_koopman_suite() -> dict[str, Any]:
    return {
        "ok": True,
        "pearl_causal_ab": PearlCausalEngine().benchmark_before_after(),
        "koopman_thermal_ab": KoopmanThermalPredictor().benchmark_before_after(),
    }
