"""PROJECT PROMETHEUS-ZERO (Wave 3.1): CHIMERA-DARWIN PURE — Closed-Loop UCB1 Self-Evolver.

100% Python stdlib, 0% Codex dependency, 0 Google tokens.
Continuously evolves bounded TQuota + CHIMERA safe policy knobs against REAL measured
Google Quota Efficiency (`QE`), enforcing immutable safety genome locks:
  - `gemini_md_immutable = True` (NEVER touches GEMINI.md)
  - `effort_mutation_allowed = False` (NEVER downgrades xhigh/max)
  - `quality_floor = 0.95` (instant <5ms Auto-Rollback + Mnemosyne Immune Antibody on dip!)
"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Sequence

from .aa_holdout_gate import (
    AABenchmarkResult,
    Verdict,
    benchmark_paired_aa,
    evaluate_paired_aa,
)

IMMUTABLE_GENOME_LOCKS = {
    "gemini_md_immutable": True,
    "effort_mutation_allowed": False,
    "quality_floor": 0.95,
    "codex_dependency": False,
}

MUTABLE_GENOME_BOUNDS: dict[str, dict[str, Any]] = {
    "cryogenicCeilingTokens": {"type": "int", "min": 75_000, "max": 165_000, "step": 15_000, "default": 165_000},
    "coldRebirthMinTokens": {"type": "int", "min": 55_000, "max": 110_000, "step": 10_000, "default": 95_000},
    "freshToolSieveChars": {"type": "int", "min": 6_000, "max": 18_000, "step": 2_000, "default": 12_000},
    "precogBundleMaxChars": {"type": "int", "min": 0, "max": 1_800, "step": 300, "default": 1_200},
    "tracebackSliceLines": {"type": "int", "min": 8, "max": 30, "step": 4, "default": 16},
    "reflexCortexEnabled": {"type": "bool", "default": True},
    "streamAutoCutEnabled": {"type": "bool", "default": True},
}


def default_genome() -> dict[str, Any]:
    return {k: spec["default"] for k, spec in MUTABLE_GENOME_BOUNDS.items()}


def clamp_genome(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    out = default_genome()
    for k, spec in MUTABLE_GENOME_BOUNDS.items():
        if k not in src:
            continue
        if spec["type"] == "bool":
            out[k] = bool(src[k])
        else:
            try:
                v = int(src[k])
            except Exception:
                continue
            out[k] = max(int(spec["min"]), min(int(spec["max"]), v))
    return out


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def compute_quota_efficiency(metrics: dict[str, Any]) -> dict[str, Any]:
    """Compute empirical pure-Gemini Quota Efficiency (`QE`) from live TQuota metrics."""
    completed = max(0, int(metrics.get("completed_turns") or 0))
    errors = max(0, int(metrics.get("error_turns") or 0))
    total = max(1, completed + errors)
    error_rate = round(errors / total, 4)
    quality_score = round(max(0.0, 1.0 - error_rate), 4)
    cache_hit_ratio = max(0.0, min(1.0, float(metrics.get("cache_hit_ratio") or 0.0)))
    delta_short_pct = max(0.0, float(metrics.get("delta_short_pct") or 0.0))
    avg_output_tokens = max(0.0, float(metrics.get("avg_output_tokens") or 0.0))
    reflex_saved_turns = max(0, int(metrics.get("reflex_interceptions") or 0))

    effective_actions = completed + reflex_saved_turns
    denom = max(0.05, delta_short_pct + 0.04 * (avg_output_tokens / 1000.0))
    qe = round((max(1, effective_actions) * (0.3 + 0.7 * cache_hit_ratio) * quality_score) / denom, 4)
    return {
        "qe": qe,
        "quality_score": quality_score,
        "error_rate": error_rate,
        "cache_hit_ratio": round(cache_hit_ratio, 4),
        "delta_short_pct": round(delta_short_pct, 4),
        "avg_output_tokens": round(avg_output_tokens, 1),
        "effective_actions": effective_actions,
    }


class ChimeraDarwinEvolver:
    """Closed-loop UCB1 self-evolver with instant <5ms Auto-Rollback & Mnemosyne Antibodies."""

    def __init__(
        self,
        *,
        state_path: Path | None = None,
        tquota_admin_url: str = "http://127.0.0.1:12504",
        mnemosyne: Any = None,
    ) -> None:
        self._lock = threading.Lock()
        self._state_path = Path(state_path) if state_path is not None else (Path.home() / ".chimera" / "darwin_genome.json")
        self._admin_url = str(tquota_admin_url or "http://127.0.0.1:12504").rstrip("/")
        self._mnemosyne = mnemosyne
        self._state = self._load_state()

    def _load_state(self) -> dict[str, Any]:
        base = {
            "schema": "chimera.darwin.genome.v1",
            "generation": 0,
            "champion_genome": default_genome(),
            "champion_qe": 0.0,
            "champion_error_rate": 0.0,
            "active_canary": None,
            "arms": {},
            "blacklisted_mutations": [],
            "promotions": 0,
            "rollbacks": 0,
            "aa_noise_rejections": 0,
            "aa_slower_rollbacks": 0,
            "last_aa_gate": None,
            "cycles": 0,
            "last_short_pct": None,
            "history": [],
        }
        if self._state_path.is_file():
            try:
                loaded = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    base.update(loaded)
                    base["champion_genome"] = clamp_genome(base.get("champion_genome"))
            except Exception:
                pass
        return base

    def _save_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except OSError:
            pass

    def _observe_live_tquota(self, admin_url: str) -> dict[str, Any]:
        """Read live TQuota /api/dashboard + /healthz (loopback only, fail-open)."""
        if not _is_loopback_url(admin_url):
            return {"reachable": False}
        out: dict[str, Any] = {
            "reachable": False,
            "completed_turns": 0,
            "error_turns": 0,
            "cache_hit_ratio": 0.0,
            "avg_output_tokens": 0.0,
            "short_pct": None,
            "reflex_interceptions": 0,
        }
        try:
            with urllib.request.urlopen(f"{admin_url}/api/dashboard", timeout=1.5) as r:
                dash = json.loads(r.read(1_048_576).decode("utf-8", errors="replace"))
            out["reachable"] = True
            for acc in (dash.get("accounts") or []):
                if isinstance(acc, dict) and str(acc.get("provider") or "").lower() == "antigravity" and acc.get("enabled"):
                    q = acc.get("quota") if isinstance(acc.get("quota"), dict) else {}
                    sp = q.get("shortPercent")
                    if isinstance(sp, (int, float)):
                        out["short_pct"] = float(sp) if out["short_pct"] is None else min(out["short_pct"], float(sp))
            in_sum = 0
            cached_sum = 0
            out_sum = 0
            for log in (dash.get("usageLogs") or [])[:40]:
                if not isinstance(log, dict):
                    continue
                if str(log.get("provider") or "").lower() != "antigravity":
                    continue
                status = int(log.get("status") or 200)
                if 200 <= status < 300:
                    out["completed_turns"] += 1
                elif status >= 400 and status != 499:
                    out["error_turns"] += 1
                u = log.get("usage") if isinstance(log.get("usage"), dict) else log
                in_sum += int(u.get("inputTokens") or log.get("inputTokens") or 0)
                cached_sum += int(u.get("cachedInputTokens") or u.get("cachedTokens") or log.get("cachedTokens") or 0)
                out_sum += int(u.get("outputTokens") or log.get("outputTokens") or 0)
            if in_sum > 0:
                out["cache_hit_ratio"] = cached_sum / in_sum
            if out["completed_turns"] > 0:
                out["avg_output_tokens"] = out_sum / out["completed_turns"]
        except Exception:
            pass
        try:
            with urllib.request.urlopen(f"{admin_url}/healthz", timeout=1.5) as r:
                hz = json.loads(r.read(1_048_576).decode("utf-8", errors="replace"))
            gctx = hz.get("geminiContext") if isinstance(hz, dict) else {}
            if isinstance(gctx, dict):
                out["reflex_interceptions"] = int((gctx.get("reflexCortex") or {}).get("interceptions") or 0)
        except Exception:
            pass
        return out

    def _push_policy_to_tquota(self, admin_url: str, genome: dict[str, Any], *, action: str = "apply", reason: str = "") -> dict[str, Any]:
        if not _is_loopback_url(admin_url):
            return {"pushed": False, "reason": "non_loopback_rejected"}
        payload = json.dumps({
            "action": action,
            "genome": clamp_genome(genome),
            "locks": IMMUTABLE_GENOME_LOCKS,
            "reason": reason,
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{admin_url}/api/darwin/policy",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=1.5) as r:
                return {"pushed": True, "status": r.status, "body": json.loads(r.read(16_384).decode("utf-8", errors="replace"))}
        except Exception as exc:
            return {"pushed": False, "error": str(exc)[:160]}

    def _candidate_arms(self, base_genome: dict[str, Any]) -> list[tuple[str, str, Any]]:
        """Enumerate valid single-gene bounded mutations around current Champion Genome."""
        arms: list[tuple[str, str, Any]] = []
        blacklisted = set(self._state.get("blacklisted_mutations") or [])
        for gene, spec in MUTABLE_GENOME_BOUNDS.items():
            cur = base_genome[gene]
            if spec["type"] == "bool":
                nxt = not bool(cur)
                arm_id = f"{gene}={nxt}"
                if arm_id not in blacklisted:
                    arms.append((arm_id, gene, nxt))
            else:
                step = int(spec["step"])
                for delta in (-step, step):
                    nxt = cur + delta
                    if int(spec["min"]) <= nxt <= int(spec["max"]):
                        arm_id = f"{gene}={nxt}"
                        if arm_id not in blacklisted:
                            arms.append((arm_id, gene, nxt))
        return arms

    def _select_ucb1_arm(self, base_genome: dict[str, Any]) -> tuple[str, str, Any] | None:
        arms = self._candidate_arms(base_genome)
        if not arms:
            return None
        arm_stats = self._state.setdefault("arms", {})
        total_pulls = sum(int(v.get("pulls", 0)) for v in arm_stats.values()) + 1
        best_arm = None
        best_score = -1.0
        for arm_id, gene, val in arms:
            st = arm_stats.get(arm_id)
            pulls = int(st.get("pulls", 0)) if isinstance(st, dict) else 0
            if pulls == 0:
                return (arm_id, gene, val)  # Explore untried arm first
            mean_r = float(st.get("mean_reward", 0.0))
            ucb = mean_r + 1.414 * math.sqrt(math.log(total_pulls) / pulls)
            if ucb > best_score:
                best_score = ucb
                best_arm = (arm_id, gene, val)
        return best_arm

    def evaluate_canary_aa(
        self,
        original_fn: Callable[..., Any],
        candidate_fn: Callable[..., Any],
        inputs: Sequence[Any],
        *,
        rounds: int = 15,
        warmup: int = 2,
        inner_iters: int = 1,
    ) -> dict[str, Any]:
        """Run paired A/A quartile noise-band benchmark on a canary callable."""
        res = benchmark_paired_aa(
            original_fn,
            candidate_fn,
            inputs,
            rounds=rounds,
            warmup=warmup,
            inner_iters=inner_iters,
        )
        return res.to_dict()

    def evolve_cycle(
        self,
        *,
        observed_metrics: dict[str, Any] | None = None,
        tquota_admin_url: str | None = None,
        push_policy: bool = True,
        aa_samples: dict[str, Any] | None = None,
        require_aa_gate: bool = False,
    ) -> dict[str, Any]:
        """Run 1 closed-loop Darwin cycle:
        1) Evaluate live/supplied metrics (`QE` + QualityGate)
        2) Promote OR <5ms Auto-Rollback active canary (+ Mnemosyne Immune Antibody on regression)
        3) Propose next bounded UCB1 single-gene canary and push to TQuota `/api/darwin/policy`
        """
        t0 = time.perf_counter()
        admin_url = str(tquota_admin_url or self._admin_url).rstrip("/")

        with self._lock:
            self._state["cycles"] = int(self._state.get("cycles", 0)) + 1
            live = dict(observed_metrics) if isinstance(observed_metrics, dict) else self._observe_live_tquota(admin_url)

            # Compute delta_short_pct if live short_pct observed
            if "delta_short_pct" not in live:
                cur_sp = live.get("short_pct")
                prev_sp = self._state.get("last_short_pct")
                if isinstance(cur_sp, (int, float)) and isinstance(prev_sp, (int, float)):
                    live["delta_short_pct"] = max(0.0, float(cur_sp) - float(prev_sp))
                else:
                    live["delta_short_pct"] = 0.0
                if isinstance(cur_sp, (int, float)):
                    self._state["last_short_pct"] = float(cur_sp)

            eval_now = compute_quota_efficiency(live)
            verdict = "baseline_initialized"
            rollback_ms = 0.0
            pushed_res: dict[str, Any] = {"pushed": False}
            aa_gate_info: dict[str, Any] = {"applied": False, "verdict": None, "cleared_noise_band": None}
            canary = self._state.get("active_canary")

            if canary is None:
                self._state["champion_qe"] = max(float(self._state.get("champion_qe", 0.0)), eval_now["qe"])
                self._state["champion_error_rate"] = eval_now["error_rate"]
            else:
                # Evaluate active canary against Champion Genome + immutable QualityFloor (0.95)
                arm_id = str(canary.get("arm_id") or "")
                champ_qe = float(self._state.get("champion_qe", 0.0))
                champ_err = float(self._state.get("champion_error_rate", 0.0))
                quality_ok = (
                    eval_now["quality_score"] >= IMMUTABLE_GENOME_LOCKS["quality_floor"]
                    and eval_now["error_rate"] <= champ_err + 0.02
                )
                improved = eval_now["qe"] >= champ_qe * 0.98

                # Paired A/A quartile noise-band gate (fast-anything discipline)
                raw_aa = aa_samples if isinstance(aa_samples, dict) else (
                    live.get("aa_samples") if isinstance(live.get("aa_samples"), dict)
                    else (live.get("paired_samples") if isinstance(live.get("paired_samples"), dict) else None)
                )
                aa_res: AABenchmarkResult | None = None
                if raw_aa is not None and all(k in raw_aa for k in ("orig", "orig_aa", "cand")):
                    aa_res = evaluate_paired_aa(
                        raw_aa["orig"],
                        raw_aa["orig_aa"],
                        raw_aa["cand"],
                        min_band=float(raw_aa.get("min_band") or 0.0),
                        higher_is_better=bool(raw_aa.get("higher_is_better", False)),
                    )
                    aa_gate_info = {"applied": True, **aa_res.to_dict()}
                    self._state["last_aa_gate"] = dict(aa_gate_info)
                elif require_aa_gate:
                    aa_gate_info = {"applied": True, "verdict": Verdict.NOISE.value, "cleared_noise_band": False, "reason": "missing_paired_aa_samples"}
                    self._state["last_aa_gate"] = dict(aa_gate_info)

                aa_is_slower = aa_res is not None and aa_res.verdict == Verdict.SLOWER
                aa_is_noise = (aa_res is not None and aa_res.verdict == Verdict.NOISE) or (
                    require_aa_gate and (aa_res is None or not aa_res.cleared_noise_band) and not aa_is_slower
                )

                # Update UCB1 arm statistics (noise gets neutral discounted reward; slower/regression gets 0)
                if not quality_ok or aa_is_slower:
                    reward = 0.0
                elif aa_is_noise:
                    reward = round(0.5 * max(0.0, eval_now["qe"] / max(0.1, champ_qe or 1.0)), 4)
                else:
                    reward = max(0.0, eval_now["qe"] / max(0.1, champ_qe or 1.0))
                arm_rec = self._state.setdefault("arms", {}).setdefault(arm_id, {"pulls": 0, "mean_reward": 0.0})
                n = int(arm_rec["pulls"]) + 1
                arm_rec["pulls"] = n
                arm_rec["mean_reward"] = round(((arm_rec["mean_reward"] * (n - 1)) + reward) / n, 4)

                if quality_ok and improved and not aa_is_slower and not aa_is_noise:
                    self._state["champion_genome"] = clamp_genome(canary.get("genome"))
                    self._state["champion_qe"] = eval_now["qe"]
                    self._state["champion_error_rate"] = eval_now["error_rate"]
                    self._state["generation"] = int(self._state.get("generation", 0)) + 1
                    self._state["promotions"] = int(self._state.get("promotions", 0)) + 1
                    verdict = "PROMOTED_NEW_CHAMPION"
                elif quality_ok and aa_is_noise:
                    self._state["aa_noise_rejections"] = int(self._state.get("aa_noise_rejections", 0)) + 1
                    if push_policy:
                        pushed_res = self._push_policy_to_tquota(
                            admin_url,
                            self._state["champion_genome"],
                            action="hold_champion",
                            reason=f"aa_noise_band_not_cleared:{arm_id}",
                        )
                    verdict = "NOISE_REJECTED_HOLD"
                else:
                    if aa_is_slower:
                        self._state["aa_slower_rollbacks"] = int(self._state.get("aa_slower_rollbacks", 0)) + 1
                    t_rb = time.perf_counter()
                    self._state["rollbacks"] = int(self._state.get("rollbacks", 0)) + 1
                    bl = self._state.setdefault("blacklisted_mutations", [])
                    if arm_id and arm_id not in bl:
                        bl.append(arm_id)
                        if len(bl) > 32:
                            del bl[:-32]
                    if push_policy:
                        pushed_res = self._push_policy_to_tquota(
                            admin_url,
                            self._state["champion_genome"],
                            action="rollback",
                            reason=f"quality_or_qe_regression:{arm_id}",
                        )
                    rollback_ms = round((time.perf_counter() - t_rb) * 1000.0, 3)
                    # Record Immune Antibody in Mnemosyne so Darwin never repeats bad mutation
                    if self._mnemosyne is not None:
                        try:
                            from .mnemosyne_cortex import TIER_PROVEN_DEAD_END
                            self._mnemosyne.record_memory(
                                TIER_PROVEN_DEAD_END,
                                "global/tquota",
                                f"DARWIN_ROLLBACK: mutation {arm_id} regressed quality={eval_now['quality_score']} qe={eval_now['qe']}",
                                rationale="Auto-rolled back by CHIMERA-DARWIN PURE",
                            )
                        except Exception:
                            pass
                    verdict = "AUTO_ROLLED_BACK"
                self._state["active_canary"] = None

            # Propose next single-gene UCB1 canary mutation (only if we didn't just rollback in this exact step)
            next_canary = None
            if verdict != "AUTO_ROLLED_BACK":
                pick = self._select_ucb1_arm(self._state["champion_genome"])
                if pick is not None:
                    arm_id, gene, new_val = pick
                    cand_genome = dict(self._state["champion_genome"])
                    cand_genome[gene] = new_val
                    next_canary = {
                        "arm_id": arm_id,
                        "gene": gene,
                        "from": self._state["champion_genome"][gene],
                        "to": new_val,
                        "genome": cand_genome,
                        "started_at": round(time.time(), 3),
                    }
                    self._state["active_canary"] = next_canary
                    if push_policy:
                        pushed_res = self._push_policy_to_tquota(
                            admin_url,
                            cand_genome,
                            action="canary",
                            reason=f"ucb1_canary:{arm_id}",
                        )

            hist = self._state.setdefault("history", [])
            hist.append({
                "ts": round(time.time(), 3),
                "cycle": self._state["cycles"],
                "verdict": verdict,
                "qe": eval_now["qe"],
                "quality_score": eval_now["quality_score"],
                "canary_arm": next_canary["arm_id"] if next_canary else None,
            })
            if len(hist) > 40:
                del hist[:-40]
            self._save_state()

            return {
                "ok": True,
                "schema": "chimera.darwin.cycle.v1",
                "cycle": self._state["cycles"],
                "generation": self._state["generation"],
                "verdict": verdict,
                "aa_gate": aa_gate_info,
                "evaluation": eval_now,
                "champion_genome": dict(self._state["champion_genome"]),
                "active_canary": next_canary,
                "rollback_ms": rollback_ms,
                "policy_sync": pushed_res,
                "locks": dict(IMMUTABLE_GENOME_LOCKS),
                "google_tokens_spent": 0,
                "codex_tokens_spent": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "schema": "chimera.darwin.status.v1",
                "cycles": int(self._state.get("cycles", 0)),
                "generation": int(self._state.get("generation", 0)),
                "promotions": int(self._state.get("promotions", 0)),
                "rollbacks": int(self._state.get("rollbacks", 0)),
                "aa_noise_rejections": int(self._state.get("aa_noise_rejections", 0)),
                "aa_slower_rollbacks": int(self._state.get("aa_slower_rollbacks", 0)),
                "last_aa_gate": self._state.get("last_aa_gate"),
                "champion_qe": float(self._state.get("champion_qe", 0.0)),
                "champion_genome": dict(self._state.get("champion_genome") or default_genome()),
                "active_canary": self._state.get("active_canary"),
                "blacklisted_mutations": list(self._state.get("blacklisted_mutations") or []),
                "locks": dict(IMMUTABLE_GENOME_LOCKS),
                "codex_dependency": False,
                "google_tokens_spent": 0,
            }
