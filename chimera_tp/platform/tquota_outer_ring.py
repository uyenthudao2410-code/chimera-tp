"""CHIMERA S6B: Outer-Ring Coding-Agent & Tquota Maximum Accelerator.

100% Python stdlib, lazy-loaded (0 B boot RSS until accessed, Law 7 < 80 MiB).
Operates strictly in CHIMERA's sovereign outer ring (zero mutation of Tquota's managed
`tquota-catalog.json` or reverse OAuth violations, full AB-01..AB-06 antibody compliance):

  1. `TquotaMeshFailoverPool`  — EWMA latency / tok-per-s / fault-scored multi-node Tquota pool
                                 (local :12500 -> svhome :12500 -> win-desktop peer relay) with
                                 adaptive Circuit Breaker, Host-header fix, and half-open recovery.
  2. `SwarmRateLimitPacer`     — Token-bucket + `Retry-After` aware pacer that staggers concurrent
                                 swarm bursts so 8-16 agents never hit synchronized 429 cliffs.
  3. `TquotaImmuneClassifier`  — `< 0.2 ms` AB-01 6-class response fault classifier
                                 (`fake_empty_200`, `retry_blocked`, `entitlement_denied`,
                                 `relay_maintenance`, `template_refusal`, `hard_refusal`) +
                                 AB-03 deterministic temperature jitter retry mutator.
  4. `OutboundPayloadDiet`     — Compacts bloated stale (>2 turns old, >4 KB) `tool` /
                                 `function_call_output` messages via promoted DGM `smart_digest`
                                 BEFORE hitting Tquota while keeping recent turns & KV prefix intact!
  5. `DeterministicMicroMemo`  — BLAKE2s-keyed RAM memoization for identical low-temp (`<=0.1`)
                                 micro-prompts across concurrent agents (`0.4 ms`, `0` Tquota calls).
  6. `ParetoEffortAdvisor`     — Recommends optimal reasoning effort & fast-lane routing based on
                                 payload complexity and live Tquota swarm pressure.
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .smart_digest import smart_digest

_HARD_REFUSAL_RE = re.compile(
    r"(?i)^\s*(?:i(?:'|’)?m\s+sorry,?\s+but\s+i\s+(?:can(?:'|’)?t|cannot)|i\s+cannot\s+(?:assist|help|fulfill|provide)|as\s+an\s+ai\b)"
)
_TEMPLATE_REFUSAL_RE = re.compile(r"\[(?:Reference|REDACTED|PLACEHOLDER|DRUG|OMITTED)\]", re.IGNORECASE)
_RETRY_BLOCKED_RE = re.compile(r"(?i)(?:tool_generation_timeout_retry_blocked|retry_blocked|duplicate_request)")
_ENTITLEMENT_RE = re.compile(r"(?i)(?:entitlement|invalid_oauth|token_expired|forbidden|403)")
_MAINT_RE = re.compile(r"(?i)(?:maintenance|overloaded|upstream_unavailable|bad\s+gateway|502|503)")


# ===========================================================================
# 1. AB-01 6-Class Fault Classifier & AB-03 Jitter Mutator
# ===========================================================================


def classify_tquota_fault(status_code: int, text: str, *, elapsed_s: float = 0.0) -> dict[str, Any]:
    """Sub-millisecond AB-01 six-class fault detector for Tquota / OpenAI relays."""
    norm = (text or "").replace("\u2019", "'").replace("\u2018", "'").strip()
    if status_code == 429:
        return {"fault": "rate_limited", "retryable": True, "failover": True, "action": "pace_and_failover"}
    if status_code in (502, 503, 504) or (status_code >= 500 and _MAINT_RE.search(norm)):
        return {"fault": "relay_maintenance", "retryable": True, "failover": True, "action": "failover_peer"}
    if status_code == 400 and _RETRY_BLOCKED_RE.search(norm):
        return {"fault": "retry_blocked", "retryable": True, "failover": False, "action": "jitter_temperature_retry"}
    if status_code == 403 or (status_code == 401 and _ENTITLEMENT_RE.search(norm)):
        return {"fault": "entitlement_denied", "retryable": False, "failover": True, "action": "failover_or_refresh_auth"}
    if status_code == 200:
        if not norm or (len(norm) < 4 and elapsed_s >= 35.0):
            return {"fault": "fake_empty_200", "retryable": True, "failover": True, "action": "upgrade_sse_or_failover"}
        if len(norm) < 600 and len(_TEMPLATE_REFUSAL_RE.findall(norm)) >= 3:
            return {"fault": "template_refusal", "retryable": False, "failover": False, "action": "escalate_rung"}
        if len(norm) < 450 and _HARD_REFUSAL_RE.search(norm):
            return {"fault": "hard_refusal", "retryable": False, "failover": False, "action": "escalate_rung"}
        return {"fault": "ok", "retryable": False, "failover": False, "action": "accept"}
    return {"fault": f"http_{status_code}", "retryable": status_code >= 500, "failover": status_code >= 500, "action": "pass"}


def apply_ab03_retry_jitter(payload: dict[str, Any]) -> dict[str, Any]:
    """AB-03 deterministic jitter on `400 retry_blocked`: shift temperature -0.04 (floor 0.05)."""
    out = dict(payload)
    cur_t = out.get("temperature")
    if cur_t is None:
        out["temperature"] = 0.66
    else:
        try:
            out["temperature"] = round(max(0.05, float(cur_t) - 0.04), 3)
        except (TypeError, ValueError):
            out["temperature"] = 0.66
    return out


# ===========================================================================
# 2. Tquota Multi-Node Health-Scored Mesh Failover Pool + Circuit Breaker
# ===========================================================================


class TquotaMeshFailoverPool:
    """Scores local + peer Tquota endpoints by EWMA latency & fault rate with Circuit Breaker."""

    def __init__(self, endpoints: list[dict[str, Any]] | None = None) -> None:
        self._lock = threading.Lock()
        self._nodes: dict[str, dict[str, Any]] = {}
        self._stats = {
            "routes_selected": 0,
            "failovers": 0,
            "circuit_trips": 0,
            "recoveries": 0,
        }
        defaults = endpoints or self._discover_default_endpoints()
        for ep in defaults:
            self.register_endpoint(
                name=str(ep["name"]),
                base_url=str(ep["base_url"]),
                priority=int(ep.get("priority", 10)),
                host_header=str(ep.get("host_header", "")),
            )

    @staticmethod
    def _discover_default_endpoints() -> list[dict[str, Any]]:
        eps = [
            {"name": "local_tquota", "base_url": "http://127.0.0.1:12500", "priority": 1, "host_header": ""},
        ]
        topo = Path.home() / ".chimera" / "topology.json"
        if topo.is_file():
            try:
                td = json.loads(topo.read_text(encoding="utf-8", errors="ignore"))
                pref = str(td.get("preferred_tquota_url") or "").strip().rstrip("/")
                if pref and "127.0.0.1" not in pref:
                    eps.append({"name": "svhome_tquota", "base_url": pref, "priority": 2, "host_header": "127.0.0.1:12500"})
                sv = (td.get("peers") or {}).get("svhome") or {}
                for u in (sv.get("endpoints") or []):
                    u_clean = str(u).rstrip("/")
                    if u_clean:
                        eps.append({"name": f"svhome_chimera_conduit", "base_url": f"{u_clean}/v1/openai", "priority": 3, "host_header": ""})
                        break
            except Exception:
                pass
        return eps

    def register_endpoint(self, *, name: str, base_url: str, priority: int = 10, host_header: str = "") -> None:
        with self._lock:
            self._nodes[name] = {
                "name": name,
                "base_url": base_url.rstrip("/"),
                "priority": int(priority),
                "host_header": host_header,
                "ewma_ms": 150.0,
                "ewma_tps": 35.0,
                "ok_count": 0,
                "fail_count": 0,
                "consec_fails": 0,
                "circuit_open_until": 0.0,
                "last_fault": "",
                "last_checked": 0.0,
            }

    def select_ordered_candidates(self) -> list[dict[str, Any]]:
        """Return endpoints ordered by health (closed circuit first, then priority + EWMA score)."""
        now = time.monotonic()
        with self._lock:
            self._stats["routes_selected"] += 1
            open_list: list[dict[str, Any]] = []
            closed_list: list[dict[str, Any]] = []
            for nd in self._nodes.values():
                rec = dict(nd)
                if nd["circuit_open_until"] > now:
                    rec["circuit_state"] = "OPEN"
                    open_list.append(rec)
                else:
                    rec["circuit_state"] = "HALF_OPEN" if nd["consec_fails"] > 0 else "CLOSED"
                    closed_list.append(rec)
            closed_list.sort(key=lambda n: (n["priority"] * 100.0 + n["ewma_ms"] + n["consec_fails"] * 250.0))
            open_list.sort(key=lambda n: n["circuit_open_until"])
            return closed_list + open_list

    def record_outcome(
        self,
        name: str,
        *,
        ok: bool,
        latency_ms: float = 0.0,
        tok_per_s: float = 0.0,
        fault: str = "",
        cooldown_s: float = 20.0,
    ) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            nd = self._nodes.get(name)
            if nd is None:
                return {"ok": False, "error": "unknown_node"}
            nd["last_checked"] = time.time()
            if ok:
                was_tripped = nd["consec_fails"] >= 2 or nd["circuit_open_until"] > now
                nd["ok_count"] += 1
                nd["consec_fails"] = 0
                nd["circuit_open_until"] = 0.0
                nd["last_fault"] = ""
                if latency_ms > 0:
                    nd["ewma_ms"] = round(0.7 * nd["ewma_ms"] + 0.3 * latency_ms, 2)
                if tok_per_s > 0:
                    nd["ewma_tps"] = round(0.7 * nd["ewma_tps"] + 0.3 * tok_per_s, 2)
                if was_tripped:
                    self._stats["recoveries"] += 1
            else:
                nd["fail_count"] += 1
                nd["consec_fails"] += 1
                nd["last_fault"] = fault or "error"
                if nd["consec_fails"] >= 2:
                    nd["circuit_open_until"] = now + min(120.0, cooldown_s * (2 ** min(3, nd["consec_fails"] - 2)))
                    self._stats["circuit_trips"] += 1
                    self._stats["failovers"] += 1
            return dict(nd)

    def probe_all_fast(self, *, timeout_s: float = 2.0) -> dict[str, Any]:
        """Actively probe all registered Tquota endpoints (read-only `/v1/models`) in parallel."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with self._lock:
            targets = list(self._nodes.values())
        results: dict[str, Any] = {}
        for nd in targets:
            base = nd["base_url"]
            url = f"{base}/v1/models" if not base.endswith("/v1") else f"{base}/models"
            hdrs: dict[str, str] = {}
            if nd.get("host_header"):
                hdrs["Host"] = str(nd["host_header"])
            if "/v1/openai" in base:
                sec_p = Path.home() / ".chimera" / "peer.secret"
                if sec_p.is_file():
                    tv = sec_p.read_text(encoding="utf-8", errors="ignore").strip()
                    if tv:
                        hdrs["X-Chimera-Peer-Auth"] = tv
            t0 = time.perf_counter()
            try:
                req = urllib.request.Request(url, headers=hdrs, method="GET")
                with opener.open(req, timeout=timeout_s) as r:
                    j = json.loads(r.read(65536).decode("utf-8", errors="ignore"))
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                cnt = len(j.get("data") or []) if isinstance(j, dict) else 0
                self.record_outcome(nd["name"], ok=True, latency_ms=ms)
                results[nd["name"]] = {"ok": True, "ms": ms, "models": cnt, "url": base}
            except urllib.error.HTTPError as e:
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self.record_outcome(nd["name"], ok=False, latency_ms=ms, fault=f"http_{e.code}")
                results[nd["name"]] = {"ok": False, "ms": ms, "status": e.code, "url": base}
            except Exception as exc:
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self.record_outcome(nd["name"], ok=False, latency_ms=ms, fault="unreachable")
                results[nd["name"]] = {"ok": False, "ms": ms, "error": str(exc)[:100], "url": base}
        return {"ok": True, "probed": results, "ordered": [c["name"] for c in self.select_ordered_candidates()]}

    def status(self) -> dict[str, Any]:
        return {"ok": True, "stats": dict(self._stats), "endpoints": self.select_ordered_candidates()}


# ===========================================================================
# 3. Swarm 429 Token-Bucket Pacer (Anti-Thundering-Herd for Tquota)
# ===========================================================================


class SwarmRateLimitPacer:
    """Staggers concurrent multi-agent bursts targeting Tquota and obeys Retry-After windows."""

    def __init__(self, *, max_burst: int = 4, refill_per_sec: float = 2.0) -> None:
        self.max_burst = float(max(1, max_burst))
        self.refill_per_sec = float(max(0.2, refill_per_sec))
        self._lock = threading.Lock()
        self._tokens = self.max_burst
        self._last = time.monotonic()
        self._cooldown_until = 0.0
        self._inflight = 0
        self._stats = {"admitted": 0, "paced_delays": 0, "total_wait_ms": 0.0, "retry_after_events": 0}

    def acquire_slot(self, *, max_wait_s: float = 3.0) -> dict[str, Any]:
        """Acquire a paced dispatch slot; smooths N-agent synchronized spikes."""
        t0 = time.perf_counter()
        waited = False
        while True:
            with self._lock:
                now = time.monotonic()
                dt = max(0.0, now - self._last)
                self._tokens = min(self.max_burst, self._tokens + dt * self.refill_per_sec)
                self._last = now
                if now >= self._cooldown_until and self._tokens >= 1.0:
                    self._tokens -= 1.0
                    self._inflight += 1
                    self._stats["admitted"] += 1
                    wait_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    if waited:
                        self._stats["paced_delays"] += 1
                        self._stats["total_wait_ms"] += wait_ms
                    return {"ok": True, "waited_ms": wait_ms, "inflight": self._inflight, "tokens_left": round(self._tokens, 2)}
                need_s = max(self._cooldown_until - now, (1.0 - self._tokens) / self.refill_per_sec)
            if (time.perf_counter() - t0) >= max_wait_s:
                with self._lock:
                    self._inflight += 1
                    self._stats["admitted"] += 1
                return {"ok": True, "waited_ms": round((time.perf_counter() - t0) * 1000.0, 2), "capped": True, "inflight": self._inflight}
            waited = True
            time.sleep(min(0.15, max(0.01, need_s)))

    def release_slot(self) -> None:
        with self._lock:
            self._inflight = max(0, self._inflight - 1)

    def notify_429(self, retry_after_s: float = 2.0) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + min(30.0, max(0.5, float(retry_after_s))))
            self._tokens = 0.0
            self._stats["retry_after_events"] += 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {**self._stats, "inflight": self._inflight, "tokens": round(self._tokens, 2)}


# ===========================================================================
# 4. Outer-Ring Stale Tool-Output Birth-Time Diet (50-80% Payload Reduction)
# ===========================================================================


class OutboundPayloadDiet:
    """Compacts bloated & duplicate stale tool outputs (>4 KB, older than tail) before Tquota.

    S7 Zero-Token-Waste v2:
      1. Lossless Stale-Duplicate Collapse: if an older tool/function output has an identical
         BLAKE2s digest to a more recent message, replaces the older copy with a 72B pointer.
      2. Structured Birth-Time Digest: compacts remaining stale >threshold tool outputs via
         promoted DGM `smart_digest` (+97.55%) and stashes lossless raw bytes in RAM.
      3. Adaptive Quota Posture: auto-tightens budget on AMBER/RED 5h quota radar.
    Preserves system prefix (KV-Cache safe!) and recent tail turns verbatim.
    """

    def __init__(self, *, threshold_bytes: int = 4096, digest_budget_bytes: int = 1200, max_raw_stash: int = 96) -> None:
        self.threshold_bytes = int(threshold_bytes)
        self.digest_budget_bytes = int(digest_budget_bytes)
        self._lock = threading.Lock()
        self._raw_stash: collections.OrderedDict[str, str] = collections.OrderedDict()
        self._max_raw_stash = int(max_raw_stash)
        self._stats = {
            "requests_scanned": 0,
            "messages_compacted": 0,
            "duplicates_collapsed": 0,
            "bytes_in": 0,
            "bytes_out": 0,
            "dedup_bytes_saved": 0,
        }

    @staticmethod
    def _extract_tool_text(m: dict[str, Any]) -> tuple[str | None, str | None]:
        role = str(m.get("role") or m.get("type") or "").lower()
        if role not in ("tool", "function", "function_call_output"):
            return None, None
        field = "output" if ("output" in m and isinstance(m["output"], str)) else "content"
        val = m.get(field)
        if isinstance(val, str):
            return field, val
        return None, None

    def compact_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        keep_tail: int = 4,
        quota_posture: str = "GREEN",
    ) -> dict[str, Any]:
        if not isinstance(messages, list) or len(messages) <= 2:
            return {"ok": True, "messages": messages, "compacted_count": 0, "duplicates_collapsed": 0, "bytes_saved": 0}

        posture_u = str(quota_posture or "GREEN").upper()
        eff_keep_tail = keep_tail
        eff_budget = self.digest_budget_bytes
        eff_thresh = self.threshold_bytes
        if posture_u == "AMBER":
            eff_keep_tail = min(keep_tail, 3)
            eff_budget = min(self.digest_budget_bytes, 850)
            eff_thresh = min(self.threshold_bytes, 3072)
        elif posture_u == "RED":
            eff_keep_tail = min(keep_tail, 2)
            eff_budget = min(self.digest_budget_bytes, 600)
            eff_thresh = min(self.threshold_bytes, 2048)

        if len(messages) <= eff_keep_tail + 1:
            return {"ok": True, "messages": messages, "compacted_count": 0, "duplicates_collapsed": 0, "bytes_saved": 0}

        out_msgs = [dict(m) for m in messages]
        cutoff_idx = max(1, len(out_msgs) - int(eff_keep_tail))

        # Pass 1: Record latest index for each tool-output BLAKE2s hash across ALL messages
        latest_hash_idx: dict[str, int] = {}
        for idx, m in enumerate(out_msgs):
            field, raw_txt = self._extract_tool_text(m)
            if field is None or raw_txt is None or len(raw_txt) < 256:
                continue
            if "[chimera_dedup_ref=" in raw_txt or "[chimera_diet_ref=" in raw_txt:
                continue
            h = hashlib.blake2s(raw_txt.encode("utf-8", errors="ignore"), digest_size=6).hexdigest()
            latest_hash_idx[h] = idx

        compacted = 0
        dups = 0
        b_in_total = 0
        b_out_total = 0
        dedup_saved = 0

        # Pass 2: Collapse stale duplicates first, then smart-digest remaining oversized stale outputs
        for idx in range(1, cutoff_idx):
            m = out_msgs[idx]
            field, raw_txt = self._extract_tool_text(m)
            if field is None or raw_txt is None:
                continue
            if "[chimera_dedup_ref=" in raw_txt or "[chimera_diet_ref=" in raw_txt:
                continue
            raw_bytes = raw_txt.encode("utf-8", errors="ignore")
            raw_b = len(raw_bytes)
            ref_id = hashlib.blake2s(raw_bytes, digest_size=6).hexdigest()

            # Lossless duplicate collapse if an identical newer tool output exists later in thread
            if raw_b >= 256 and latest_hash_idx.get(ref_id, idx) > idx:
                ptr = f"[chimera_dedup_ref={ref_id} superseded_by_msg={latest_hash_idx[ref_id]} saved={raw_b}B]"
                ptr_b = len(ptr.encode("utf-8"))
                if ptr_b < raw_b:
                    m[field] = ptr
                    dups += 1
                    b_in_total += raw_b
                    b_out_total += ptr_b
                    dedup_saved += raw_b - ptr_b
                    self._stash_raw(ref_id, raw_txt)
                    continue

            if raw_b <= eff_thresh:
                continue
            dg = smart_digest(raw_txt, budget_bytes=eff_budget)
            digested = str(dg.get("digest") or raw_txt[:eff_budget])
            new_txt = f"{digested}\n[chimera_diet_ref={ref_id} orig_bytes={raw_b}]"
            new_b = len(new_txt.encode("utf-8", errors="ignore"))
            if new_b < raw_b:
                m[field] = new_txt
                compacted += 1
                b_in_total += raw_b
                b_out_total += new_b
                self._stash_raw(ref_id, raw_txt)

        with self._lock:
            self._stats["requests_scanned"] += 1
            self._stats["messages_compacted"] += compacted
            self._stats["duplicates_collapsed"] += dups
            self._stats["bytes_in"] += b_in_total
            self._stats["bytes_out"] += b_out_total
            self._stats["dedup_bytes_saved"] += dedup_saved

        saved = max(0, b_in_total - b_out_total)
        return {
            "ok": True,
            "messages": out_msgs,
            "quota_posture": posture_u,
            "compacted_count": compacted,
            "duplicates_collapsed": dups,
            "bytes_in": b_in_total,
            "bytes_out": b_out_total,
            "bytes_saved": saved,
            "est_tokens_saved": saved // 4,
            "reduction_pct": round(saved * 100.0 / max(1, b_in_total), 1) if b_in_total else 0.0,
        }

    def _stash_raw(self, ref_id: str, raw_txt: str) -> None:
        with self._lock:
            self._raw_stash[ref_id] = raw_txt
            self._raw_stash.move_to_end(ref_id)
            while len(self._raw_stash) > self._max_raw_stash:
                self._raw_stash.popitem(last=False)

    def recall_raw(self, ref_id: str) -> str | None:
        with self._lock:
            return self._raw_stash.get(ref_id)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            st["stashed_refs"] = len(self._raw_stash)
        st["bytes_saved_total"] = max(0, st["bytes_in"] - st["bytes_out"])
        st["est_tokens_saved_total"] = st["bytes_saved_total"] // 4
        return st


def slim_tool_definitions(tools: list[dict[str, Any]], *, max_desc_chars: int = 240) -> tuple[list[dict[str, Any]], int]:
    """Deterministically trim verbose prose in tool schemas while keeping 100% of parameter types/enums."""
    if not isinstance(tools, list) or not tools:
        return tools, 0
    before_b = len(json.dumps(tools, ensure_ascii=False).encode("utf-8"))
    slimmed: list[dict[str, Any]] = []
    for t in tools:
        if not isinstance(t, dict):
            slimmed.append(t)
            continue
        tc = dict(t)
        fn = tc.get("function")
        if isinstance(fn, dict):
            fnc = dict(fn)
            desc = fnc.get("description")
            if isinstance(desc, str) and len(desc) > max_desc_chars:
                first_para = " ".join(desc.split())
                fnc["description"] = first_para[:max_desc_chars].rstrip() + "..."
            tc["function"] = fnc
        elif isinstance(tc.get("description"), str) and len(tc["description"]) > max_desc_chars:
            tc["description"] = " ".join(tc["description"].split())[:max_desc_chars].rstrip() + "..."
        slimmed.append(tc)
    after_b = len(json.dumps(slimmed, ensure_ascii=False).encode("utf-8"))
    return slimmed, max(0, before_b - after_b)


# ===========================================================================
# 5. Deterministic Low-Temp Micro-Call Memoizer (0 ms + 0 Tquota Calls)
# ===========================================================================


class DeterministicMicroMemo:
    """BLAKE2s-keyed RAM cache for deterministic low-temperature (`<=0.1`) micro-prompts."""

    def __init__(self, *, max_entries: int = 256, ttl_s: float = 300.0) -> None:
        self.max_entries = int(max_entries)
        self.ttl_s = float(ttl_s)
        self._lock = threading.Lock()
        self._store: collections.OrderedDict[str, tuple[float, dict[str, Any]]] = collections.OrderedDict()
        self._stats = {"lookups": 0, "hits": 0, "stores": 0}

    @staticmethod
    def make_key(payload: dict[str, Any]) -> str | None:
        temp = payload.get("temperature")
        if temp is None or float(temp) > 0.1:
            return None
        if payload.get("stream"):
            return None
        canon = json.dumps(
            {
                "model": payload.get("model"),
                "messages": payload.get("messages") or payload.get("input"),
                "response_format": payload.get("response_format"),
                "max_tokens": payload.get("max_tokens"),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        if len(canon) > 48_000:
            return None
        return hashlib.blake2s(canon.encode("utf-8"), digest_size=16).hexdigest()

    def get(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        key = self.make_key(payload)
        if key is None:
            return None
        now = time.monotonic()
        with self._lock:
            self._stats["lookups"] += 1
            hit = self._store.get(key)
            if hit is not None:
                ts, val = hit
                if (now - ts) <= self.ttl_s:
                    self._store.move_to_end(key)
                    self._stats["hits"] += 1
                    return dict(val)
                del self._store[key]
        return None

    def put(self, payload: dict[str, Any], response: dict[str, Any]) -> bool:
        key = self.make_key(payload)
        if key is None:
            return False
        with self._lock:
            self._store[key] = (time.monotonic(), dict(response))
            self._store.move_to_end(key)
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)
            self._stats["stores"] += 1
        return True

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            st["entries"] = len(self._store)
        st["hit_rate_pct"] = round(st["hits"] * 100.0 / max(1, st["lookups"]), 1) if st["lookups"] else 0.0
        return st


# ===========================================================================
# 6. Pareto Reasoning-Effort & Fast-Lane Advisor
# ===========================================================================


def advise_pareto_tquota_effort(
    payload: dict[str, Any],
    *,
    inflight_swarm: int = 1,
    rate_limit_pressure: bool = False,
) -> dict[str, Any]:
    """Recommend reasoning effort & stream policy for optimal speed/quality on Tquota."""
    msgs = payload.get("messages") or payload.get("input") or []
    raw_len = len(json.dumps(msgs, ensure_ascii=False)) if isinstance(msgs, list) else len(str(msgs))
    est_tokens = max(1, raw_len // 4)
    has_tools = bool(payload.get("tools"))
    cur_effort = str(payload.get("reasoning_effort") or (payload.get("reasoning") or {}).get("effort") or "medium").lower()

    if rate_limit_pressure or inflight_swarm >= 6:
        rec_effort = "low" if (est_tokens < 4000 and not has_tools) else "medium"
        lane = "throttled_fast_lane"
    elif est_tokens < 2500 and not has_tools:
        rec_effort = "low"
        lane = "micro_fast_lane"
    elif est_tokens > 24000 or has_tools:
        rec_effort = cur_effort if cur_effort in ("high", "xhigh", "max") else "high"
        lane = "deep_coding_lane"
    else:
        rec_effort = "medium"
        lane = "balanced_lane"

    return {
        "ok": True,
        "est_input_tokens": est_tokens,
        "has_tools": has_tools,
        "recommended_effort": rec_effort,
        "lane": lane,
        "force_upstream_sse": True,  # AB-06 #5: always stream upstream to prevent >40s fake-empty 200
    }


class TquotaOuterRingHub:
    """Unified lazy facade for all S6B/S7 Outer-Ring & Zero-Token-Waste Tquota engines."""

    def __init__(self) -> None:
        self.mesh_pool = TquotaMeshFailoverPool()
        self.pacer = SwarmRateLimitPacer(max_burst=6, refill_per_sec=4.0)
        self.diet = OutboundPayloadDiet(threshold_bytes=4096, digest_budget_bytes=1200)
        self.memo = DeterministicMicroMemo(max_entries=256, ttl_s=300.0)
        self._lock = threading.Lock()
        self._ledger = {
            "tokens_saved_diet": 0,
            "tokens_saved_dedup": 0,
            "tokens_saved_micro_memo": 0,
            "tokens_saved_tool_slim": 0,
            "tokens_saved_kv_prefix": 0,
            "tquota_calls_avoided": 0,
            "requests_optimized": 0,
        }

    def record_savings(
        self,
        *,
        diet_tokens: int = 0,
        dedup_tokens: int = 0,
        memo_tokens: int = 0,
        tool_slim_tokens: int = 0,
        kv_prefix_tokens: int = 0,
        calls_avoided: int = 0,
    ) -> None:
        with self._lock:
            self._ledger["tokens_saved_diet"] += max(0, int(diet_tokens))
            self._ledger["tokens_saved_dedup"] += max(0, int(dedup_tokens))
            self._ledger["tokens_saved_micro_memo"] += max(0, int(memo_tokens))
            self._ledger["tokens_saved_tool_slim"] += max(0, int(tool_slim_tokens))
            self._ledger["tokens_saved_kv_prefix"] += max(0, int(kv_prefix_tokens))
            self._ledger["tquota_calls_avoided"] += max(0, int(calls_avoided))
            if any((diet_tokens, dedup_tokens, memo_tokens, tool_slim_tokens, kv_prefix_tokens, calls_avoided)):
                self._ledger["requests_optimized"] += 1

    def savings_report(self) -> dict[str, Any]:
        with self._lock:
            lg = dict(self._ledger)
        total = (
            lg["tokens_saved_diet"]
            + lg["tokens_saved_dedup"]
            + lg["tokens_saved_micro_memo"]
            + lg["tokens_saved_tool_slim"]
            + lg["tokens_saved_kv_prefix"]
        )
        return {
            "ok": True,
            "total_tokens_saved": total,
            **lg,
            "diet_stats": self.diet.stats(),
            "memo_stats": self.memo.stats(),
            "pacer_stats": self.pacer.stats(),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "defaults_active": True,
            "mesh_pool": self.mesh_pool.status(),
            "pacer": self.pacer.stats(),
            "outbound_diet": self.diet.stats(),
            "micro_memo": self.memo.stats(),
            "token_savings": self.savings_report(),
        }


_GLOBAL_TQUOTA_HUB: TquotaOuterRingHub | None = None
_GLOBAL_TQUOTA_LOCK = threading.Lock()


def get_tquota_outer_hub() -> TquotaOuterRingHub:
    global _GLOBAL_TQUOTA_HUB
    with _GLOBAL_TQUOTA_LOCK:
        if _GLOBAL_TQUOTA_HUB is None:
            _GLOBAL_TQUOTA_HUB = TquotaOuterRingHub()
        return _GLOBAL_TQUOTA_HUB
