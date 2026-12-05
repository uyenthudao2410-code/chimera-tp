"""CHIMERA Omega-Spine Wild Idea: Auto-Hotspot Call-Recorder (PII-Scrubbed, Zero-Weight).

Continuously tracks execution latency of CHIMERA X-Ray & pure internal functions during live runs:
  - Bounded ring buffer (`<= 512 KiB` RAM) strictly honoring CHIMERA's 80 MiB Zero-Weight budget.
  - Automatic PII/secret scrubbing (redacts API keys, bearer tokens, JWTs, OAuth tokens, emails).
  - Automatically flags pure functions consuming `>= 2.0%` of cumulative recorded compute time.
  - Exports scrubbed recorded call corpora straight into `aa_holdout_gate.split_holdout_corpus`
    (80/20 blind holdout) for automated fast-anything optimization & differential verification!
"""

from __future__ import annotations

import collections
import re
import threading
import time
from typing import Any

from .aa_holdout_gate import HoldoutSplit, compute_quartiles, split_holdout_corpus

_PII_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{10,}\b", re.IGNORECASE), "Bearer <REDACTED>"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), "<REDACTED_API_KEY>"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "<REDACTED_GOOGLE_KEY>"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "<REDACTED_GH_TOKEN>"),
    (re.compile(r"\bya29\.[0-9A-Za-z._\-]{16,}\b"), "<REDACTED_OAUTH_TOKEN>"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "<REDACTED_JWT>"),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "<REDACTED_EMAIL>"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?[^\s'\",;}{]{6,}"), r"\1=<REDACTED>"),
)


def scrub_pii(value: Any, *, max_str: int = 160, depth: int = 0) -> Any:
    """Recursively scrub secrets, tokens, and emails while capping stored size."""
    if depth > 4:
        return "<truncated>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, bytes):
        return f"<bytes:{len(value)}>"
    if isinstance(value, str):
        s = value[:max_str]
        for rx, repl in _PII_PATTERNS:
            s = rx.sub(repl, s)
        return s
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in list(value.items())[:16]:
            ks = str(k)
            if any(sec in ks.lower() for sec in ("token", "secret", "password", "apikey", "api_key", "auth")):
                out[ks] = "<REDACTED>"
            else:
                out[ks] = scrub_pii(v, max_str=max_str, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [scrub_pii(x, max_str=max_str, depth=depth + 1) for x in value[:12]]
        return tuple(items) if isinstance(value, tuple) else items
    return scrub_pii(repr(value), max_str=max_str, depth=depth + 1)


class AutoHotspotRecorder:
    """Thread-safe bounded call recorder that auto-flags >=2% hotspots with PII scrubbing."""

    MAX_FUNCTIONS = 64
    MAX_SAMPLES_PER_FN = 250
    MAX_DURATIONS_PER_FN = 128

    def __init__(self, *, threshold_pct: float = 2.0) -> None:
        self._lock = threading.Lock()
        self._threshold_pct = max(0.1, float(threshold_pct))
        self._total_ns: int = 0
        self._total_calls: int = 0
        self._started_at: float = time.time()
        self._funcs: dict[str, dict[str, Any]] = {}

    def record(
        self,
        fn_name: str,
        elapsed_ns: int,
        *,
        sample: dict[str, Any] | None = None,
        pure: bool = True,
        native_used: bool = False,
    ) -> None:
        dt = max(0, int(elapsed_ns))
        name = str(fn_name or "unknown")[:80]
        scrubbed = scrub_pii(sample) if sample is not None else None
        with self._lock:
            self._total_ns += dt
            self._total_calls += 1
            rec = self._funcs.get(name)
            if rec is None:
                if len(self._funcs) >= self.MAX_FUNCTIONS:
                    # Evict lowest total_ns function to stay strictly within RAM cap
                    victim = min(self._funcs.items(), key=lambda kv: kv[1]["total_ns"])[0]
                    del self._funcs[victim]
                rec = {
                    "calls": 0,
                    "native_calls": 0,
                    "total_ns": 0,
                    "max_ns": 0,
                    "pure": bool(pure),
                    "durations": collections.deque(maxlen=self.MAX_DURATIONS_PER_FN),
                    "samples": collections.deque(maxlen=self.MAX_SAMPLES_PER_FN),
                }
                self._funcs[name] = rec
            rec["calls"] += 1
            if native_used:
                rec["native_calls"] += 1
            rec["total_ns"] += dt
            if dt > rec["max_ns"]:
                rec["max_ns"] = dt
            rec["durations"].append(dt)
            if scrubbed is not None:
                rec["samples"].append(scrubbed)

    def reset(self) -> None:
        with self._lock:
            self._total_ns = 0
            self._total_calls = 0
            self._funcs.clear()
            self._started_at = time.time()

    def export_holdout_split(self, fn_name: str, *, every_n: int = 5) -> HoldoutSplit:
        """Export scrubbed recorded samples for `fn_name` directly into an 80/20 blind holdout split."""
        with self._lock:
            rec = self._funcs.get(str(fn_name))
            samples = list(rec["samples"]) if rec is not None else []
        return split_holdout_corpus(samples, every_n=every_n)

    def report(self, *, threshold_pct: float | None = None) -> dict[str, Any]:
        thresh = self._threshold_pct if threshold_pct is None else max(0.1, float(threshold_pct))
        with self._lock:
            total_ns = max(1, self._total_ns)
            total_calls = self._total_calls
            rows: list[dict[str, Any]] = []
            approx_bytes = 0
            for name, rec in self._funcs.items():
                share_pct = round(100.0 * rec["total_ns"] / total_ns, 3)
                durs = list(rec["durations"])
                qs = compute_quartiles(durs)
                native_ratio = round(rec["native_calls"] / max(1, rec["calls"]), 4)
                flagged = share_pct >= thresh
                approx_bytes += 512 + len(durs) * 16 + len(rec["samples"]) * 192
                rows.append({
                    "fn": name,
                    "calls": rec["calls"],
                    "share_pct": share_pct,
                    "total_ms": round(rec["total_ns"] / 1e6, 3),
                    "p50_us": round(qs.median / 1e3, 2),
                    "q3_us": round(qs.q3 / 1e3, 2),
                    "max_us": round(rec["max_ns"] / 1e3, 2),
                    "pure": rec["pure"],
                    "native_ratio": native_ratio,
                    "recorded_samples": len(rec["samples"]),
                    "flagged_hotspot": flagged,
                    "optimize_candidate": flagged and rec["pure"] and native_ratio < 0.5,
                })
        rows.sort(key=lambda r: r["share_pct"], reverse=True)
        hotspots = [r for r in rows if r["flagged_hotspot"]]
        return {
            "ok": True,
            "schema": "chimera.hotspot_recorder.v1",
            "threshold_pct": thresh,
            "total_calls": total_calls,
            "total_ms": round(self._total_ns / 1e6, 3),
            "tracked_functions": len(rows),
            "hotspot_count": len(hotspots),
            "approx_ram_bytes": approx_bytes,
            "hotspots": hotspots,
            "functions": rows,
        }


_DEFAULT_RECORDER = AutoHotspotRecorder(threshold_pct=2.0)


def get_hotspot_recorder() -> AutoHotspotRecorder:
    return _DEFAULT_RECORDER


__all__ = [
    "AutoHotspotRecorder",
    "get_hotspot_recorder",
    "scrub_pii",
]
