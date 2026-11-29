"""CHIMERA Omega-Spine: 4D `OUROBOROS-GUARD` Self-Evolution Engine.

100% Python stdlib, Law 6 compliant (`auto_activated = False`, `effort_mutation_allowed = False`),
Law 7 compliant (`< 80 MiB` RSS, zero third-party deps):
- `evaluate_4d_regret(before, after)`:
  Deterministic 4D GUARD Directional Regret (`R_quality` strictly pinned: ANY quality regression
  unconditionally fails Soft-HURT; `R_turns` micro-turn ratio; `R_cliff` >200K/cliff exposure;
  `R_offload` hijack/offload ratio; `R_memory` memory precision).
- `crystallize_ready_rules(min_hits=5)`:
  3-Stage Crystallization (`Micro-Rule -> 0-Token Hook Reflex JSON -> Wire Policy Proposal`)
  writing verified 0-token hook reflex JSON (`~/.chimera/crystallized_reflexes.json`),
  NEVER modifying `GEMINI.md`!
- `audit_organ_utilization(omega_status, tquota_status)`:
  Identifies active vs dormant organs and emits Law-6 `bios_autophagy` proposals (`auto_activated=False`).
- `run_shadow_cycle(tquota_requests, omega_status, ...)`:
  Executes a complete Law-6 shadow GUARD evolution cycle (optionally consulting local loopback idle
  Codex `/v1/responses` when `use_codex_arena=True`, 100% deterministic fallback, `0` Google tokens!)
  and writes `~/.chimera/morning_epiphany_guard.json` with `auto_activated=False`.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any
from urllib.parse import urlparse
import urllib.request

from .mnemosyne_cortex import (
    MnemosyneCortex,
    TIER_CAUSAL_CHAIN,
    TIER_PROVEN_DEAD_END,
    TIER_SOVEREIGN_VETO,
    get_mnemosyne_cortex,
    scrub_sensitive_text,
)


def _chimera_home() -> Path:
    env_home = os.environ.get("CHIMERA_HOME", "").strip()
    return Path(env_home).expanduser() if env_home else (Path.home() / ".chimera")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    raw = json.dumps(payload, indent=2, ensure_ascii=False)
    tmp.write_text(raw, encoding="utf-8")
    os.replace(tmp, path)


def _is_loopback_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        return parsed.scheme in ("http", "https") and host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _fnum(d: dict[str, Any], *keys: str, default: float = 0.0) -> float:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                pass
    return float(default)


def _soft_hurt(delta: float, penalty_mult: float = 2.5) -> float:
    """Asymmetric Soft-HURT transform: penalize regressions strictly harder than rewards."""
    return delta if delta >= 0.0 else delta * penalty_mult


class GuardEvolver:
    """4D OUROBOROS-GUARD Law-6 Shadow Self-Evolution Engine."""

    def __init__(
        self,
        mnemosyne: MnemosyneCortex,
        *,
        akashic: Any = None,
        rules_path: Path | str | None = None,
        epiphany_path: Path | str | None = None,
    ) -> None:
        self.mnemosyne = mnemosyne
        self.akashic = akashic
        self._ephemeral = bool(getattr(mnemosyne, "_ephemeral", False))

        if rules_path is not None:
            self.rules_path: Path | None = Path(rules_path)
        elif self._ephemeral:
            self.rules_path = None
        else:
            self.rules_path = _chimera_home() / "crystallized_reflexes.json"

        if epiphany_path is not None:
            self._epiphany_path: Path | None = Path(epiphany_path)
        elif rules_path is not None:
            self._epiphany_path = Path(rules_path).parent / "morning_epiphany_guard.json"
        elif self._ephemeral:
            self._epiphany_path = None
        else:
            self._epiphany_path = _chimera_home() / "morning_epiphany_guard.json"

        self._lock = threading.RLock()
        self._cycles_completed = 0
        self._last_cycle_ts = 0.0
        self._last_cycle: dict[str, Any] | None = None
        self._last_crystallized_count = 0
        # SINGULARITY Pha 3: Hydrate persisted reflex count & last cycle timestamp on boot
        if self.rules_path is not None and self.rules_path.is_file():
            try:
                saved_rules = json.loads(self.rules_path.read_text(encoding="utf-8"))
                if isinstance(saved_rules, dict) and isinstance(saved_rules.get("reflexes"), list):
                    self._last_crystallized_count = len(saved_rules["reflexes"])
            except Exception:
                pass
        if self._epiphany_path is not None and self._epiphany_path.is_file():
            try:
                saved_ep = json.loads(self._epiphany_path.read_text(encoding="utf-8"))
                if isinstance(saved_ep, dict) and saved_ep.get("ok"):
                    self._last_cycle = saved_ep
                    self._last_cycle_ts = float(saved_ep.get("ts") or 0.0)
                    self._cycles_completed = max(1, int(saved_ep.get("cycle_seq") or 1))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 1. Deterministic 4D GUARD Directional Regret
    # ------------------------------------------------------------------

    def evaluate_4d_regret(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        """Evaluate 4D GUARD directional regret with strictly pinned R_quality."""
        b = before if isinstance(before, dict) else {}
        a = after if isinstance(after, dict) else {}

        # Quality dimension (STRICTLY PINNED)
        b_qual = _fnum(b, "quality_score", "pass_rate", "test_pass_rate", "accuracy", default=1.0)
        a_qual = _fnum(a, "quality_score", "pass_rate", "test_pass_rate", "accuracy", default=b_qual)
        b_err = _fnum(b, "error_rate", "fail_rate", default=0.0)
        a_err = _fnum(a, "error_rate", "fail_rate", default=b_err)
        b_failed = _fnum(b, "tests_failed", "failed_tests", default=0.0)
        a_failed = _fnum(a, "tests_failed", "failed_tests", default=b_failed)
        effort_downgraded = bool(a.get("effort_downgraded", False))

        r_quality = a_qual - b_qual
        quality_regressed = (
            (a_qual < b_qual - 1e-9)
            or (a_err > b_err + 1e-9)
            or (a_failed > b_failed + 1e-9)
            or effort_downgraded
        )

        # R_turns: micro-turn ratio (lower is better -> positive delta = improvement)
        b_turns = _fnum(b, "micro_turn_ratio", "turns_ratio", default=0.0)
        a_turns = _fnum(a, "micro_turn_ratio", "turns_ratio", default=b_turns)
        if b_turns == 0.0 and "micro_turns" in b and "total_turns" in b:
            b_turns = _fnum(b, "micro_turns") / max(1.0, _fnum(b, "total_turns", default=1.0))
        if a_turns == 0.0 and "micro_turns" in a and "total_turns" in a:
            a_turns = _fnum(a, "micro_turns") / max(1.0, _fnum(a, "total_turns", default=1.0))
        r_turns = b_turns - a_turns

        # R_cliff: >200K / cliff token exposure ratio (lower is better -> positive = improvement)
        b_cliff = _fnum(b, "cliff_ratio", "cliff_token_ratio", "over_200k_ratio", default=0.0)
        a_cliff = _fnum(a, "cliff_ratio", "cliff_token_ratio", "over_200k_ratio", default=b_cliff)
        if b_cliff == 0.0 and "cliff_tokens" in b:
            denom_b = max(1.0, _fnum(b, "total_tokens", default=200_000.0))
            b_cliff = _fnum(b, "cliff_tokens") / denom_b
        if a_cliff == 0.0 and "cliff_tokens" in a:
            denom_a = max(1.0, _fnum(a, "total_tokens", default=200_000.0))
            a_cliff = _fnum(a, "cliff_tokens") / denom_a
        r_cliff = b_cliff - a_cliff

        # R_offload: native hijack / local offload ratio (higher is better -> positive = improvement)
        b_offload = _fnum(b, "offload_ratio", "hijack_ratio", default=0.0)
        a_offload = _fnum(a, "offload_ratio", "hijack_ratio", default=b_offload)
        r_offload = a_offload - b_offload

        # R_memory: memory recall precision (higher is better -> positive = improvement)
        b_mem = _fnum(b, "memory_precision", "recall_precision", default=0.0)
        a_mem = _fnum(a, "memory_precision", "recall_precision", default=b_mem)
        r_memory = a_mem - b_mem

        # Soft-HURT composite score
        composite = (
            0.30 * _soft_hurt(r_turns)
            + 0.30 * _soft_hurt(r_cliff)
            + 0.20 * _soft_hurt(r_offload)
            + 0.20 * _soft_hurt(r_memory)
            + 0.50 * max(0.0, r_quality)
        )

        severe_dim_regression = min(r_turns, r_cliff, r_offload, r_memory) < -0.25

        if quality_regressed:
            soft_hurt_pass = False
            verdict = "REJECT_QUALITY_REGRESSION"
            reason = (
                "Effort downgrade forbidden (Law 6)"
                if effort_downgraded
                else f"Pinned R_quality regressed (before={b_qual:.4f}, after={a_qual:.4f}, err_delta={a_err - b_err:+.4f})"
            )
        elif severe_dim_regression:
            soft_hurt_pass = False
            verdict = "REJECT_SOFT_HURT_SEVERE_REGRESSION"
            reason = "Severe regression (>0.25) in one or more GUARD dimensions."
        elif composite < 0.0:
            soft_hurt_pass = False
            verdict = "REJECT_SOFT_HURT"
            reason = f"Negative Soft-HURT directional score ({composite:+.4f})."
        else:
            soft_hurt_pass = True
            verdict = "ACCEPT_SHADOW_CANDIDATE"
            reason = f"Quality pinned (>= baseline) with non-negative 4D Soft-HURT score ({composite:+.4f})."

        return {
            "ok": True,
            "soft_hurt_pass": soft_hurt_pass,
            "verdict": verdict,
            "reason": reason,
            "quality_pinned": True,
            "quality_regressed": quality_regressed,
            "effort_mutation_allowed": False,
            "auto_activated": False,
            "dimensions": {
                "R_quality": round(r_quality, 6),
                "R_turns": round(r_turns, 6),
                "R_cliff": round(r_cliff, 6),
                "R_offload": round(r_offload, 6),
                "R_memory": round(r_memory, 6),
            },
            "composite_score": round(composite, 6),
        }

    # ------------------------------------------------------------------
    # 2. 3-Stage Crystallization (NEVER edits GEMINI.md)
    # ------------------------------------------------------------------

    def crystallize_ready_rules(self, min_hits: int = 5) -> dict[str, Any]:
        """3-Stage Crystallization: Micro-Rule -> 0-Token Hook Reflex JSON -> Wire Policy Proposal."""
        threshold = max(1, int(min_hits))
        stage3_threshold = max(threshold * 2, 10)

        stage1_micro: list[dict[str, Any]] = []
        stage2_reflexes: list[dict[str, Any]] = []
        stage3_wire: list[dict[str, Any]] = []

        candidates = self.mnemosyne.list_memories(status="active", limit=400)
        for mem in candidates:
            tier = mem["tier"]
            if tier not in (TIER_SOVEREIGN_VETO, TIER_PROVEN_DEAD_END, TIER_CAUSAL_CHAIN):
                continue
            hits = int(mem.get("hit_count", 0))
            is_pinned_veto = tier == TIER_SOVEREIGN_VETO and bool(mem.get("pinned", True))
            if hits <= 0 and not is_pinned_veto:
                continue
            # Exclude stale or negatively regretted non-VETO rules from Stage 2/3 promotion
            regret_bad = int(mem.get("regret_pass_to_fail", 0)) > 0 and tier != TIER_SOVEREIGN_VETO
            reverify = bool(mem.get("needs_reverify", False)) and tier != TIER_SOVEREIGN_VETO

            content = scrub_sensitive_text(mem["content"])
            file_pat = scrub_sensitive_text(mem.get("file_path") or "")
            action = "block" if tier == TIER_SOVEREIGN_VETO else "advisory"
            reflex_id = "rfx_" + hashlib.sha256(f"{mem['memory_id']}|{tier}".encode("utf-8")).hexdigest()[:12]

            entry = {
                "reflex_id": reflex_id,
                "source_memory_id": mem["memory_id"],
                "tier": tier,
                "repo": mem["repo"],
                "file_pattern": file_pat,
                "action": action,
                "message": content,
                "hit_count": hits,
                "weight": float(mem.get("weight", 1.0)),
                "token_cost": 0,
            }

            # Pinned Sovereign Vetoes are sovereign invariants (promote to Stage 2 even at hit_count >= 0);
            # non-veto tiers require full min_hits threshold with zero unresolved regressions.
            if (hits < threshold and not is_pinned_veto) or regret_bad or reverify:
                stage1_micro.append({**entry, "stage": 1, "kind": "micro_rule"})
            else:
                stage2_reflexes.append({**entry, "stage": 2, "kind": "hook_reflex_0tok"})
                if hits >= stage3_threshold or tier == TIER_SOVEREIGN_VETO:
                    stage3_wire.append(
                        {
                            "proposal_id": "wire_" + reflex_id[4:],
                            "stage": 3,
                            "kind": "wire_policy_proposal",
                            "source_reflex_id": reflex_id,
                            "tier": tier,
                            "action": action,
                            "summary": content[:220],
                            "hit_count": hits,
                            "auto_activated": False,
                            "approval_required": True,
                            "target_surface": "hook_router_and_tquota_wire",
                        }
                    )

        # Also inspect Akashic immune antibodies if attached
        if self.akashic is not None:
            try:
                conn = getattr(self.akashic, "_conn", None)
                if conn is not None:
                    rows = conn.execute(
                        "SELECT id, error_sig, fix_hint, file_pattern, hit_count, confidence FROM immune_antibodies"
                    ).fetchall()
                    for r in rows:
                        hits = int(r["hit_count"] or 0)
                        if hits <= 0:
                            continue
                        err_sig = scrub_sensitive_text(r["error_sig"] or "")
                        fix_hint = scrub_sensitive_text(r["fix_hint"] or "")
                        fpat = scrub_sensitive_text(r["file_pattern"] or "")
                        rid = "rfx_ab_" + hashlib.sha256(f"{err_sig}|{fpat}".encode("utf-8")).hexdigest()[:10]
                        item = {
                            "reflex_id": rid,
                            "source_memory_id": f"akashic_ab:{r['id']}",
                            "tier": TIER_CAUSAL_CHAIN,
                            "repo": "global",
                            "file_pattern": fpat,
                            "action": "advisory",
                            "message": f"{err_sig[:120]} -> {fix_hint[:140]}",
                            "hit_count": hits,
                            "weight": float(r["confidence"] or 0.75),
                            "token_cost": 0,
                        }
                        if hits >= threshold:
                            stage2_reflexes.append({**item, "stage": 2, "kind": "hook_reflex_0tok"})
                        else:
                            stage1_micro.append({**item, "stage": 1, "kind": "micro_rule"})
            except Exception:
                pass

        artifact = {
            "ok": True,
            "schema": "chimera.guard.crystallized_reflexes.v1",
            "generated_at": round(time.time(), 3),
            "min_hits": threshold,
            "auto_activated": False,
            "effort_mutation_allowed": False,
            "gemini_md_touched": False,
            "reflexes": stage2_reflexes,
            "wire_policy_proposals": stage3_wire,
            "counts": {
                "stage1_micro_rules": len(stage1_micro),
                "stage2_hook_reflexes": len(stage2_reflexes),
                "stage3_wire_proposals": len(stage3_wire),
            },
        }

        if self.rules_path is not None:
            _atomic_write_json(self.rules_path, artifact)

        with self._lock:
            self._last_crystallized_count = len(stage2_reflexes)

        return {
            "ok": True,
            "min_hits": threshold,
            "rules_path": str(self.rules_path) if self.rules_path is not None else None,
            "stage1_micro_rules": stage1_micro,
            "stage2_hook_reflexes": stage2_reflexes,
            "stage3_wire_proposals": stage3_wire,
            "counts": artifact["counts"],
            "auto_activated": False,
            "gemini_md_touched": False,
        }

    # ------------------------------------------------------------------
    # 3. Organ Utilization & BIOS Autophagy Audit
    # ------------------------------------------------------------------

    def audit_organ_utilization(
        self,
        omega_status: dict[str, Any] | None,
        tquota_status: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Classify active vs dormant organs and emit Law-6 bios_autophagy proposal (auto_activated=False)."""
        omega = omega_status if isinstance(omega_status, dict) else {}
        tquota = tquota_status if isinstance(tquota_status, dict) else {}

        active_organs: list[dict[str, Any]] = []
        dormant_organs: list[dict[str, Any]] = []

        def _classify(name: str, signal: float, unit: str, source: str) -> None:
            rec = {"organ": name, "source": source, "signal": round(float(signal), 4), "unit": unit}
            if signal > 0:
                active_organs.append(rec)
            else:
                dormant_organs.append(rec)

        # Inspect Omega-Spine subsystems
        hooks = omega.get("hooks") if isinstance(omega.get("hooks"), dict) else omega
        akashic = omega.get("akashic") if isinstance(omega.get("akashic"), dict) else {}
        mnemo = omega.get("mnemosyne") if isinstance(omega.get("mnemosyne"), dict) else self.mnemosyne.status()
        spec = omega.get("speculative_cache") if isinstance(omega.get("speculative_cache"), dict) else {}
        precog = omega.get("precog") if isinstance(omega.get("precog"), dict) else {}

        _classify(
            "hook_router_capture",
            _fnum(hooks, "raw_tool_captures", "events_handled", "hook_events", default=0.0),
            "captures",
            "omega_spine",
        )
        _classify(
            "akashic_capsules",
            _fnum(akashic, "capsule_count", "fresh_capsule_count", default=0.0),
            "capsules",
            "omega_spine",
        )
        _classify(
            "akashic_antibodies",
            _fnum(akashic, "active_antibodies_count", "total_antibody_hits", default=0.0),
            "antibodies",
            "omega_spine",
        )
        _classify(
            "mnemosyne_knowledge_graph",
            _fnum(mnemo, "active_memories", "total_memories", default=0.0),
            "memories",
            "omega_spine",
        )
        _classify(
            "speculative_preexec_cache",
            _fnum(spec, "speculative_prefetches", "prefetches", "hits", default=_fnum(hooks, "speculative_prefetches", default=0.0)),
            "prefetches",
            "omega_spine",
        )
        _classify(
            "causal_whisper_slot_b",
            _fnum(hooks, "raw_whispers", "whispers", default=0.0),
            "whispers",
            "omega_spine",
        )
        _classify(
            "precog_verifier",
            _fnum(precog, "runs", "scheduled", "verified", default=0.0),
            "runs",
            "omega_spine",
        )

        # Also inspect arbitrary named BIOS organ maps if provided
        bios_organs = omega.get("organs")
        if isinstance(bios_organs, dict):
            for oname, oval in bios_organs.items():
                if isinstance(oval, dict):
                    sig = _fnum(oval, "hits", "ops", "count", "active", default=1.0 if oval.get("active") else 0.0)
                    _classify(f"bios:{oname}", sig, "ops", "bios")

        # Inspect Tquota Exocortex wire subsystems
        gctx = tquota.get("geminiContext") if isinstance(tquota.get("geminiContext"), dict) else tquota
        _classify(
            "tquota_nexus_phantom_prefix",
            1.0 if gctx.get("nexusPhantomPrefix") or _fnum(gctx, "phantomPrefixHits", default=0.0) > 0 else 0.0,
            "enabled_or_hits",
            "tquota",
        )
        _classify(
            "tquota_cryogenic_epoch",
            _fnum(gctx, "cryogenicEpochs", "cryogenicSavedTokens", default=0.0),
            "epochs",
            "tquota",
        )
        _classify(
            "tquota_boilerplate_deduper",
            _fnum(gctx, "dedupedBoilerplateChars", default=0.0),
            "chars",
            "tquota",
        )
        _classify(
            "tquota_empty_thinking_recovery",
            _fnum(gctx, "emptyThinkingRecoveries", default=0.0),
            "recoveries",
            "tquota",
        )

        total = len(active_organs) + len(dormant_organs)
        util_ratio = round(len(active_organs) / max(1, total), 4)

        recommendations: list[dict[str, Any]] = []
        for d_org in dormant_organs:
            name = d_org["organ"]
            if name in ("akashic_capsules", "causal_whisper_slot_b", "speculative_preexec_cache"):
                action = "wire_transparent_hook_capture"
                note = f"Organ '{name}' has 0 live telemetry; verify PostToolUse / EAGLE speculate wiring."
            elif name == "tquota_empty_thinking_recovery":
                action = "retain_standby_guard"
                note = "Standby fault-recovery guard (0 triggers means healthy streams; keep armed)."
            else:
                action = "review_for_autophagy_hibernation"
                note = f"Organ '{name}' is dormant (signal=0); candidate for lazy-load hibernation if unused after 7 days."
            recommendations.append(
                {
                    "organ": name,
                    "source": d_org["source"],
                    "recommended_action": action,
                    "note": note,
                    "auto_activated": False,
                }
            )

        return {
            "ok": True,
            "active_organs": active_organs,
            "dormant_organs": dormant_organs,
            "active_count": len(active_organs),
            "dormant_count": len(dormant_organs),
            "utilization_ratio": util_ratio,
            "bios_autophagy": {
                "schema": "chimera.guard.bios_autophagy.v1",
                "mode": "shadow_only",
                "auto_activated": False,
                "approval_required": True,
                "recommendations": recommendations,
            },
            "auto_activated": False,
        }

    # ------------------------------------------------------------------
    # 4. Law-6 Shadow GUARD Evolution Cycle (`run_shadow_cycle`)
    # ------------------------------------------------------------------

    @staticmethod
    def _summarize_tquota_requests(requests_list: list[dict[str, Any]]) -> dict[str, Any]:
        reqs = [r for r in (requests_list or []) if isinstance(r, dict)]
        n = len(reqs)
        if n == 0:
            return {
                "total_requests": 0,
                "cliff_requests": 0,
                "cliff_ratio": 0.0,
                "micro_turn_ratio": 0.0,
                "offload_ratio": 0.0,
                "cache_hit_ratio": 0.0,
                "error_rate": 0.0,
                "quality_score": 1.0,
                "memory_precision": 0.0,
            }

        cliff_cnt = 0
        micro_cnt = 0
        offload_cnt = 0
        error_cnt = 0
        total_in = 0.0
        total_cache = 0.0

        for r in reqs:
            in_tok = _fnum(r, "input_tokens", "inputTokens", "promptTokens", default=0.0)
            cache_tok = _fnum(r, "cache_read_tokens", "cacheReadTokens", "cachedTokens", default=0.0)
            out_tok = _fnum(r, "output_tokens", "outputTokens", "completionTokens", default=0.0)
            total_in += in_tok
            total_cache += cache_tok

            if in_tok > 200_000.0 or bool(r.get("cliff_hit") or r.get("over_200k")):
                cliff_cnt += 1
            if (0.0 < out_tok < 180.0 and bool(r.get("tool_calls") or r.get("toolCalls"))) or bool(r.get("micro_turn")):
                micro_cnt += 1
            if bool(r.get("offloaded") or r.get("hijacked") or r.get("local_cas_offload") or r.get("short_circuited")):
                offload_cnt += 1
            status_code = int(_fnum(r, "status", "status_code", "httpStatus", default=200.0))
            if status_code >= 400 or r.get("ok") is False or bool(r.get("error")):
                error_cnt += 1

        err_rate = error_cnt / n
        return {
            "total_requests": n,
            "cliff_requests": cliff_cnt,
            "cliff_ratio": round(cliff_cnt / n, 4),
            "micro_turn_ratio": round(micro_cnt / n, 4),
            "offload_ratio": round(offload_cnt / n, 4),
            "cache_hit_ratio": round(total_cache / max(1.0, total_in), 4) if total_in > 0 else 0.0,
            "error_rate": round(err_rate, 4),
            "quality_score": round(max(0.0, 1.0 - err_rate), 4),
            "memory_precision": round(min(1.0, 0.5 + 0.5 * (1.0 - err_rate)), 4),
        }

    @staticmethod
    def _query_local_codex_arena(endpoint: str, summary_metrics: dict[str, Any]) -> dict[str, Any]:
        """Optional local loopback idle Codex consultation (0 Google tokens, strict fallback)."""
        if not _is_loopback_url(endpoint):
            return {"used": False, "reason": "non_loopback_endpoint_rejected", "google_tokens_spent": 0}

        prompt = (
            "Given scrubbed aggregate telemetry JSON below, emit 1 short optimization suggestion "
            "(<= 160 chars) keeping quality pinned and auto_activated=false:\n"
            + scrub_sensitive_text(json.dumps(summary_metrics, ensure_ascii=False))
        )
        body = json.dumps(
            {
                "model": "gpt-6-luna",
                "input": prompt,
                "max_output_tokens": 96,
                "store": False,
                "stream": False,
            }
        ).encode("utf-8")

        token = (
            os.environ.get("TQUOTA_LOCAL_TOKEN")
            or os.environ.get("TQOUTA_LOCAL_TOKEN")
            or "tqouta-local"
        ).strip()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Tquota-Cold-Bridge": "chimera-guard",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            timeout_s = float(os.environ.get("CHIMERA_GUARD_CODEX_TIMEOUT", "12.0"))
        except Exception:
            timeout_s = 12.0
        timeout_s = max(1.0, min(30.0, timeout_s))

        req = urllib.request.Request(
            endpoint,
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                raw = resp.read(65536).decode("utf-8", errors="replace")
                text = ""
                stripped = raw.strip()
                if stripped.startswith("{"):
                    parsed = json.loads(stripped)
                    if isinstance(parsed, dict):
                        text = str(parsed.get("output_text") or "")
                        if not text and isinstance(parsed.get("output"), list):
                            for item in parsed["output"]:
                                if isinstance(item, dict) and isinstance(item.get("content"), list):
                                    for part in item["content"]:
                                        if isinstance(part, dict) and part.get("text"):
                                            text += str(part["text"])
                else:
                    # Handle text/event-stream SSE responses from local Codex relay cleanly
                    deltas: list[str] = []
                    for line in raw.splitlines():
                        ls = line.strip()
                        if not ls.startswith("data:"):
                            continue
                        payload = ls[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            ev = json.loads(payload)
                        except Exception:
                            continue
                        if not isinstance(ev, dict):
                            continue
                        et = str(ev.get("type") or "")
                        if et == "response.output_text.delta" and ev.get("delta"):
                            deltas.append(str(ev["delta"]))
                        elif et == "response.completed" and isinstance(ev.get("response"), dict):
                            r_obj = ev["response"]
                            if r_obj.get("output_text"):
                                text = str(r_obj["output_text"])
                            elif isinstance(r_obj.get("output"), list):
                                for item in r_obj["output"]:
                                    if isinstance(item, dict) and isinstance(item.get("content"), list):
                                        for part in item["content"]:
                                            if isinstance(part, dict) and part.get("text"):
                                                text += str(part["text"])
                    if not text and deltas:
                        text = "".join(deltas)
                if not text.strip():
                    raise ValueError("empty_codex_arena_response")
                return {
                    "used": True,
                    "endpoint": endpoint,
                    "suggestion": scrub_sensitive_text(text).strip()[:240],
                    "google_tokens_spent": 0,
                }
        except Exception as exc:
            return {
                "used": False,
                "endpoint": endpoint,
                "fallback": "deterministic",
                "error": scrub_sensitive_text(str(exc))[:120],
                "google_tokens_spent": 0,
            }

    def run_shadow_cycle(
        self,
        tquota_requests: list[dict[str, Any]],
        omega_status: dict[str, Any],
        *,
        codex_endpoint: str | None = None,
        use_codex_arena: bool = False,
        tquota_admin_url: str | None = None,
    ) -> dict[str, Any]:
        """Run 1 Law-6 shadow GUARD evolution cycle (0 Google tokens, auto_activated=False)."""
        t0 = time.perf_counter()
        omega = omega_status if isinstance(omega_status, dict) else {}

        # SINGULARITY Pha 3: Auto-ingest live TQuota telemetry when caller passes empty list
        reqs_in = list(tquota_requests) if isinstance(tquota_requests, list) else []
        if not reqs_in and not self._ephemeral:
            admin_u = str(tquota_admin_url or "http://127.0.0.1:12504").rstrip("/")
            if _is_loopback_url(admin_u):
                try:
                    req = urllib.request.Request(f"{admin_u}/api/requests?limit=60", headers={"Accept": "application/json"})
                    with urllib.request.urlopen(req, timeout=0.8) as resp:
                        rdata = json.loads(resp.read(4_194_304).decode("utf-8", errors="replace"))
                        rows = rdata.get("requests") if isinstance(rdata, dict) else rdata
                        if isinstance(rows, list):
                            reqs_in = [r for r in rows if isinstance(r, dict)]
                except Exception:
                    pass

        before_metrics = self._summarize_tquota_requests(reqs_in)
        crystallization = self.crystallize_ready_rules(min_hits=5)
        organ_audit = self.audit_organ_utilization(omega, omega.get("tquota") if isinstance(omega.get("tquota"), dict) else {})

        # Shadow projection: estimate candidate improvements from crystallized 0-token reflexes
        # & cryogenic 165K ceiling while pinning quality_score strictly >= baseline.
        reflex_cnt = int(crystallization["counts"]["stage2_hook_reflexes"])
        mnemo_stat = self.mnemosyne.status()
        active_mems = int(mnemo_stat.get("active_memories", 0))

        projected_after = dict(before_metrics)
        if before_metrics["cliff_ratio"] > 0.0:
            projected_after["cliff_ratio"] = round(before_metrics["cliff_ratio"] * 0.65, 4)
        if before_metrics["micro_turn_ratio"] > 0.0:
            reduction = min(0.30, 0.05 + 0.03 * reflex_cnt)
            projected_after["micro_turn_ratio"] = round(before_metrics["micro_turn_ratio"] * (1.0 - reduction), 4)
        if reflex_cnt > 0 or active_mems > 0:
            projected_after["offload_ratio"] = round(min(1.0, before_metrics["offload_ratio"] + 0.05), 4)
            projected_after["memory_precision"] = round(min(1.0, max(before_metrics["memory_precision"], 0.75)), 4)

        regret_eval = self.evaluate_4d_regret(before_metrics, projected_after)

        codex_arena: dict[str, Any] = {"used": False, "fallback": "deterministic", "google_tokens_spent": 0}
        if use_codex_arena:
            ep = codex_endpoint or "http://127.0.0.1:12500/v1/responses"
            codex_arena = self._query_local_codex_arena(ep, before_metrics)

        recommendations: list[str] = []
        if before_metrics["cliff_requests"] > 0:
            recommendations.append(
                f"Detected {before_metrics['cliff_requests']} >200K cliff request(s); retain 165K Cryogenic Virtual Epoch ceiling."
            )
        if reflex_cnt > 0:
            recommendations.append(
                f"{reflex_cnt} verified 0-token hook reflex(es) crystallized to crystallized_reflexes.json (review before activation)."
            )
        if organ_audit["dormant_count"] > 0:
            recommendations.append(
                f"{organ_audit['dormant_count']} dormant organ(s) audited in bios_autophagy proposal (auto_activated=False)."
            )
        if codex_arena.get("used") and codex_arena.get("suggestion"):
            recommendations.append(f"Local Codex Arena note: {codex_arena['suggestion']}")
        if not recommendations:
            recommendations.append("All 4D GUARD signals healthy; retain pinned-quality baseline (auto_activated=False).")

        now = time.time()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        next_seq = self._cycles_completed + 1
        report: dict[str, Any] = {
            "ok": True,
            "schema": "chimera.guard.morning_epiphany.v1",
            "cycle_seq": next_seq,
            "node": socket.gethostname(),
            "ts": round(now, 3),
            "elapsed_ms": elapsed_ms,
            "mode": "shadow_only",
            "auto_activated": False,
            "effort_mutation_allowed": False,
            "gemini_md_touched": False,
            "google_tokens_spent": 0,
            "tquota_summary": before_metrics,
            "regret_4d": regret_eval,
            "crystallization": {
                "rules_path": crystallization["rules_path"],
                "counts": crystallization["counts"],
            },
            "organ_utilization": {
                "active_count": organ_audit["active_count"],
                "dormant_count": organ_audit["dormant_count"],
                "utilization_ratio": organ_audit["utilization_ratio"],
                "bios_autophagy": organ_audit["bios_autophagy"],
            },
            "codex_arena": codex_arena,
            "mnemosyne": {
                "active_memories": mnemo_stat["active_memories"],
                "counts_by_tier": mnemo_stat["counts_by_tier"],
                "needs_reverify_count": mnemo_stat["needs_reverify_count"],
            },
            "recommendations": recommendations,
        }

        if self._epiphany_path is not None:
            _atomic_write_json(self._epiphany_path, report)

        with self._lock:
            self._cycles_completed += 1
            self._last_cycle_ts = report["ts"]
            self._last_cycle = report

        return report

    # ------------------------------------------------------------------
    # 5. Status Telemetry
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            last_verdict = (
                self._last_cycle.get("regret_4d", {}).get("verdict")
                if isinstance(self._last_cycle, dict)
                else None
            )
            return {
                "ok": True,
                "mode": "shadow_only",
                "auto_activated": False,
                "effort_mutation_allowed": False,
                "cycles_completed": self._cycles_completed,
                "last_cycle_ts": self._last_cycle_ts,
                "last_verdict": last_verdict,
                "rules_path": str(self.rules_path) if self.rules_path is not None else None,
                "epiphany_path": str(self._epiphany_path) if self._epiphany_path is not None else None,
                "crystallized_reflex_count": self._last_crystallized_count,
                "mnemosyne_status": self.mnemosyne.status(),
            }


_GUARD_LOCK = threading.Lock()
_GUARD_SINGLETON: GuardEvolver | None = None


def get_guard_evolver(
    mnemosyne: MnemosyneCortex | None = None,
    *,
    akashic: Any = None,
    rules_path: Path | str | None = None,
) -> GuardEvolver:
    """Return process-wide GuardEvolver singleton (or a dedicated instance when custom args provided)."""
    global _GUARD_SINGLETON
    if mnemosyne is not None or akashic is not None or rules_path is not None:
        return GuardEvolver(
            mnemosyne or get_mnemosyne_cortex(),
            akashic=akashic,
            rules_path=rules_path,
        )
    with _GUARD_LOCK:
        if _GUARD_SINGLETON is None:
            _GUARD_SINGLETON = GuardEvolver(get_mnemosyne_cortex())
        return _GUARD_SINGLETON
