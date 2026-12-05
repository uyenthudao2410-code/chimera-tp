"""CHIMERA Omega-Spine: Paired A/A Quartile Noise-Band Gate & 20% Blind Holdout Verifier.

Inspired by `EL4CTEO/fast-anything`:
1. Paired `[Original, Original-A/A, Candidate]` interleaved rounds compute relative
   quartile spreads (`q1`, `median`, `q3`) for both the A/A noise floor and candidate delta:
     - `aa.band() = max(|aa.q1|, |aa.q3|)`
     - `change.q3 < -aa.band()` -> `Verdict.FASTER`
     - `change.q1 >  aa.band()` -> `Verdict.SLOWER`
     - otherwise                -> `Verdict.NOISE`
2. Deterministic 80/20 Blind Holdout split (`every_n=5`: every 5th recorded call is held out
   from agent prompts while verified during differential replay).
3. Derived Edge-Case Oracle (`NaN`, `inf`, empty, non-ASCII, CRLF, regex metachars, large inputs).

100% Python stdlib, zero external dependencies, <1 MiB RAM footprint.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Sequence


class Verdict(str, Enum):
    FASTER = "faster"
    SLOWER = "slower"
    NOISE = "noise"


@dataclass(frozen=True)
class QuartileSpread:
    q1: float
    median: float
    q3: float

    def band(self) -> float:
        """Symmetric noise half-band: max(|q1|, |q3|)."""
        return max(abs(self.q1), abs(self.q3))

    def to_dict(self) -> dict[str, float]:
        return {
            "q1": round(self.q1, 6),
            "median": round(self.median, 6),
            "q3": round(self.q3, 6),
            "band": round(self.band(), 6),
        }


def _linear_percentile(sorted_vals: Sequence[float], p: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def compute_quartiles(values: Sequence[float]) -> QuartileSpread:
    """Compute exact linear-interpolated (Q1, Median, Q3) quartile spread."""
    clean = sorted(float(v) for v in values if not math.isnan(float(v)))
    if not clean:
        return QuartileSpread(0.0, 0.0, 0.0)
    return QuartileSpread(
        q1=_linear_percentile(clean, 0.25),
        median=_linear_percentile(clean, 0.50),
        q3=_linear_percentile(clean, 0.75),
    )


@dataclass(frozen=True)
class AABenchmarkResult:
    verdict: Verdict
    aa: QuartileSpread
    change: QuartileSpread
    aa_band: float
    speedup: float
    orig_median_ns: float
    orig_aa_median_ns: float
    cand_median_ns: float
    rounds: int
    higher_is_better: bool = False
    aa_deltas: tuple[float, ...] = ()
    change_deltas: tuple[float, ...] = ()

    @property
    def cleared_noise_band(self) -> bool:
        return self.verdict == Verdict.FASTER

    @property
    def is_faster(self) -> bool:
        return self.verdict == Verdict.FASTER

    @property
    def is_slower(self) -> bool:
        return self.verdict == Verdict.SLOWER

    @property
    def is_noise(self) -> bool:
        return self.verdict == Verdict.NOISE

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "cleared_noise_band": self.cleared_noise_band,
            "aa": self.aa.to_dict(),
            "change": self.change.to_dict(),
            "aa_band": round(self.aa_band, 6),
            "speedup": round(self.speedup, 4),
            "orig_median_ns": round(self.orig_median_ns, 2),
            "orig_aa_median_ns": round(self.orig_aa_median_ns, 2),
            "cand_median_ns": round(self.cand_median_ns, 2),
            "rounds": self.rounds,
            "higher_is_better": self.higher_is_better,
        }


def evaluate_paired_aa(
    orig_samples: Sequence[float],
    orig_aa_samples: Sequence[float],
    cand_samples: Sequence[float],
    *,
    min_band: float = 0.0,
    higher_is_better: bool = False,
) -> AABenchmarkResult:
    """Evaluate paired `[Original, Original-A/A, Candidate]` rounds against the A/A noise band.

    Decision rule (matches `fast-anything`):
      - `change.q3 < -aa_band` -> `Verdict.FASTER`
      - `change.q1 >  aa_band` -> `Verdict.SLOWER`
      - else                   -> `Verdict.NOISE`
    """
    n = min(len(orig_samples), len(orig_aa_samples), len(cand_samples))
    if n <= 0:
        zero = QuartileSpread(0.0, 0.0, 0.0)
        return AABenchmarkResult(
            verdict=Verdict.NOISE,
            aa=zero,
            change=zero,
            aa_band=float(min_band),
            speedup=1.0,
            orig_median_ns=0.0,
            orig_aa_median_ns=0.0,
            cand_median_ns=0.0,
            rounds=0,
            higher_is_better=higher_is_better,
        )

    aa_rels: list[float] = []
    change_rels: list[float] = []
    o_vals: list[float] = []
    aa_vals: list[float] = []
    c_vals: list[float] = []

    for i in range(n):
        o = float(orig_samples[i])
        a = float(orig_aa_samples[i])
        c = float(cand_samples[i])
        o_vals.append(o)
        aa_vals.append(a)
        c_vals.append(c)
        denom = abs(o) if abs(o) > 1e-12 else 1e-12
        if higher_is_better:
            aa_rels.append((o - a) / denom)
            change_rels.append((o - c) / denom)
        else:
            aa_rels.append((a - o) / denom)
            change_rels.append((c - o) / denom)

    aa_spread = compute_quartiles(aa_rels)
    change_spread = compute_quartiles(change_rels)
    band = max(aa_spread.band(), float(min_band))

    if change_spread.q3 < -band:
        verdict = Verdict.FASTER
    elif change_spread.q1 > band:
        verdict = Verdict.SLOWER
    else:
        verdict = Verdict.NOISE

    o_med = compute_quartiles(o_vals).median
    aa_med = compute_quartiles(aa_vals).median
    c_med = compute_quartiles(c_vals).median

    if higher_is_better:
        speedup = (c_med / o_med) if abs(o_med) > 1e-12 else 1.0
    else:
        speedup = (o_med / c_med) if abs(c_med) > 1e-12 else 1.0

    return AABenchmarkResult(
        verdict=verdict,
        aa=aa_spread,
        change=change_spread,
        aa_band=band,
        speedup=speedup,
        orig_median_ns=o_med,
        orig_aa_median_ns=aa_med,
        cand_median_ns=c_med,
        rounds=n,
        higher_is_better=higher_is_better,
        aa_deltas=tuple(aa_rels),
        change_deltas=tuple(change_rels),
    )


def _invoke_call(fn: Callable[..., Any], call: Any) -> Any:
    if isinstance(call, Mapping) and ("args" in call or "kwargs" in call):
        args = call.get("args") or ()
        kwargs = call.get("kwargs") or {}
        return fn(*args, **kwargs)
    if isinstance(call, tuple):
        return fn(*call)
    return fn(call)


def benchmark_paired_aa(
    original_fn: Callable[..., Any],
    candidate_fn: Callable[..., Any],
    inputs: Sequence[Any],
    *,
    rounds: int = 15,
    warmup: int = 2,
    inner_iters: int = 1,
    seed: int = 42,
    min_band: float = 0.0,
) -> AABenchmarkResult:
    """Run interleaved paired `[Original, Original-A/A, Candidate]` timing rounds."""
    items = list(inputs)
    if not items:
        return evaluate_paired_aa([], [], [], min_band=min_band)

    iters = max(1, int(inner_iters))
    for _ in range(max(0, int(warmup))):
        for inp in items:
            _invoke_call(original_fn, inp)
            _invoke_call(candidate_fn, inp)

    rng = random.Random(int(seed))
    orig_ns: list[float] = []
    orig_aa_ns: list[float] = []
    cand_ns: list[float] = []

    for _ in range(max(1, int(rounds))):
        order = [0, 1, 2]
        rng.shuffle(order)
        slot_times = [0.0, 0.0, 0.0]
        for slot in order:
            fn = original_fn if slot in (0, 1) else candidate_fn
            t0 = time.perf_counter_ns()
            for _ in range(iters):
                for inp in items:
                    _invoke_call(fn, inp)
            dt = float(time.perf_counter_ns() - t0)
            slot_times[slot] = dt
        orig_ns.append(slot_times[0])
        orig_aa_ns.append(slot_times[1])
        cand_ns.append(slot_times[2])

    return evaluate_paired_aa(orig_ns, orig_aa_ns, cand_ns, min_band=min_band, higher_is_better=False)


# ---------------------------------------------------------------------------
# 80/20 Blind Holdout Split (Every 5th Recorded Call Held Out from Prompt)
# ---------------------------------------------------------------------------


def _canonical_digest(items: Sequence[Any]) -> str:
    h = hashlib.sha256()
    for item in items:
        try:
            blob = json.dumps(item, sort_keys=True, default=repr, ensure_ascii=False).encode("utf-8", errors="replace")
        except Exception:
            blob = repr(item).encode("utf-8", errors="replace")
        h.update(blob)
        h.update(b"\n")
    return h.hexdigest()


@dataclass(frozen=True)
class HoldoutSplit:
    visible: tuple[Any, ...]
    holdout: tuple[Any, ...]
    visible_indices: tuple[int, ...]
    holdout_indices: tuple[int, ...]
    every_n: int
    holdout_sha256: str

    def prompt_safe_view(self, *, max_examples: int = 20) -> dict[str, Any]:
        """Return ONLY visible examples for agent prompts; NEVER leaks holdout calls."""
        return {
            "visible_count": len(self.visible),
            "holdout_count": len(self.holdout),
            "holdout_ratio": round(len(self.holdout) / max(1, len(self.visible) + len(self.holdout)), 4),
            "holdout_sha256": self.holdout_sha256,
            "examples": list(self.visible[: max(0, int(max_examples))]),
        }


def split_holdout_corpus(calls: Sequence[Any], *, every_n: int = 5) -> HoldoutSplit:
    """Deterministically hold out every `every_n`-th recorded call (default 5 -> 20% blind holdout)."""
    step = max(2, int(every_n))
    vis: list[Any] = []
    hold: list[Any] = []
    vis_idx: list[int] = []
    hold_idx: list[int] = []

    for idx, call in enumerate(calls):
        if (idx + 1) % step == 0:
            hold.append(call)
            hold_idx.append(idx)
        else:
            vis.append(call)
            vis_idx.append(idx)

    return HoldoutSplit(
        visible=tuple(vis),
        holdout=tuple(hold),
        visible_indices=tuple(vis_idx),
        holdout_indices=tuple(hold_idx),
        every_n=step,
        holdout_sha256=_canonical_digest(hold),
    )


# ---------------------------------------------------------------------------
# Derived Edge-Case Oracle & Differential Replay Verifier
# ---------------------------------------------------------------------------


def derive_edge_case_inputs(domain: str = "generic") -> list[dict[str, Any]]:
    """Derive adversarial edge-case inputs (`NaN`, empty, non-ASCII, large inputs, etc.)."""
    dom = str(domain or "generic").lower()
    if dom == "numeric":
        return [
            {"label": "nan_input", "args": (float("nan"),)},
            {"label": "pos_inf", "args": (float("inf"),)},
            {"label": "neg_inf", "args": (float("-inf"),)},
            {"label": "neg_zero", "args": (-0.0,)},
            {"label": "empty_list", "args": ([],)},
            {"label": "large_vector", "args": ([float(i % 97) * 0.125 for i in range(4096)],)},
        ]
    if dom == "bytes":
        return [
            {"label": "empty_bytes", "args": (b"",)},
            {"label": "single_nul", "args": (b"\x00",)},
            {"label": "non_ascii_utf8", "args": ("Tiếng Việt 🚀 日本語 café αβγ".encode("utf-8"),)},
            {"label": "invalid_utf8_bytes", "args": (b"\xff\xfehello\x80\x81world\n",)},
            {"label": "block_boundary_63", "args": (b"A" * 63,)},
            {"label": "block_boundary_64", "args": (b"B" * 64,)},
            {"label": "block_boundary_65", "args": (b"C" * 65,)},
            {"label": "large_192kb_bytes", "args": (bytes((i * 31) & 0xFF for i in range(196_608)),)},
        ]
    if dom == "text":
        large_lines = "\n".join(f"line_{i:05d} alpha_token_{i % 37} café 🚀" for i in range(3000))
        return [
            {"label": "empty_str", "args": ("",)},
            {"label": "crlf_and_cr", "args": ("a\r\nb\rc\n\r\n",)},
            {"label": "non_ascii_unicode", "args": ("// Tiếng Việt 🚀\nvar x = \"日本語 café αβγ\";\n",)},
            {"label": "regex_metachars", "args": ("foo.*(bar|baz)+[0-9]?^$\\\n",)},
            {"label": "nul_and_ctrl", "args": ("before\x00middle\x0bafter\x0cend",)},
            {"label": "large_text_150kb", "args": (large_lines,)},
        ]
    return [
        {"label": "nan_value", "args": (float("nan"),)},
        {"label": "empty_str", "args": ("",)},
        {"label": "empty_bytes", "args": (b"",)},
        {"label": "empty_list", "args": ([],)},
        {"label": "non_ascii", "args": ("Tiếng Việt 🚀 日本語 café",)},
        {"label": "large_input", "args": ("x" * 131_072,)},
    ]


def values_equivalent(
    expected: Any,
    actual: Any,
    *,
    float_atol: float = 0.0,
    float_rtol: float = 0.0,
) -> tuple[bool, str]:
    """Compare two values with exact container/bytes parity and NaN-safe float comparison."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        if type(expected) is not type(actual) or expected != actual:
            return False, f"bool mismatch: {expected!r} != {actual!r}"
        return True, ""

    if isinstance(expected, float) or isinstance(actual, float):
        if not isinstance(expected, (int, float)) or not isinstance(actual, (int, float)):
            return False, f"numeric type mismatch: {type(expected).__name__} vs {type(actual).__name__}"
        ef, af = float(expected), float(actual)
        if math.isnan(ef) and math.isnan(af):
            return True, ""
        if math.isnan(ef) or math.isnan(af):
            return False, f"NaN mismatch: {ef!r} vs {af!r}"
        if ef == af:
            return True, ""
        if float_atol > 0.0 or float_rtol > 0.0:
            if math.isclose(ef, af, rel_tol=float_rtol, abs_tol=float_atol):
                return True, ""
        return False, f"float mismatch: {ef!r} != {af!r}"

    if isinstance(expected, (bytes, bytearray)) and isinstance(actual, (bytes, bytearray)):
        if bytes(expected) != bytes(actual):
            return False, f"bytes mismatch (len {len(expected)} vs {len(actual)})"
        return True, ""

    if isinstance(expected, str) and isinstance(actual, str):
        if expected != actual:
            return False, f"str mismatch (len {len(expected)} vs {len(actual)})"
        return True, ""

    if isinstance(expected, Mapping) and isinstance(actual, Mapping):
        if set(expected.keys()) != set(actual.keys()):
            return False, f"dict keys mismatch: {sorted(map(str, expected.keys()))[:8]} vs {sorted(map(str, actual.keys()))[:8]}"
        for k in expected:
            ok, reason = values_equivalent(expected[k], actual[k], float_atol=float_atol, float_rtol=float_rtol)
            if not ok:
                return False, f"key[{k!r}]: {reason}"
        return True, ""

    if isinstance(expected, (list, tuple)) and isinstance(actual, (list, tuple)):
        if type(expected) is not type(actual):
            return False, f"seq type mismatch: {type(expected).__name__} vs {type(actual).__name__}"
        if len(expected) != len(actual):
            return False, f"seq len mismatch: {len(expected)} != {len(actual)}"
        for i, (e_item, a_item) in enumerate(zip(expected, actual)):
            ok, reason = values_equivalent(e_item, a_item, float_atol=float_atol, float_rtol=float_rtol)
            if not ok:
                return False, f"idx[{i}]: {reason}"
        return True, ""

    if expected != actual:
        return False, f"value mismatch: {expected!r} != {actual!r}"
    return True, ""


def _run_pair(
    original_fn: Callable[..., Any],
    candidate_fn: Callable[..., Any],
    call: Any,
    *,
    float_atol: float = 0.0,
    float_rtol: float = 0.0,
) -> tuple[bool, str]:
    orig_exc: BaseException | None = None
    cand_exc: BaseException | None = None
    orig_val: Any = None
    cand_val: Any = None

    try:
        orig_val = _invoke_call(original_fn, call)
    except Exception as exc:
        orig_exc = exc

    try:
        cand_val = _invoke_call(candidate_fn, call)
    except Exception as exc:
        cand_exc = exc

    if orig_exc is not None or cand_exc is not None:
        if orig_exc is not None and cand_exc is not None and type(orig_exc) is type(cand_exc):
            return True, ""
        return False, f"exception mismatch: orig={type(orig_exc).__name__ if orig_exc else None} vs cand={type(cand_exc).__name__ if cand_exc else None}"

    return values_equivalent(orig_val, cand_val, float_atol=float_atol, float_rtol=float_rtol)


@dataclass(frozen=True)
class HoldoutReplayResult:
    ok: bool
    total_calls: int
    visible_total: int
    visible_passed: int
    holdout_total: int
    holdout_passed: int
    edge_total: int
    edge_passed: int
    holdout_match_rate: float
    visible_match_rate: float
    edge_match_rate: float
    holdout_sha256: str
    mismatches: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "total_calls": self.total_calls,
            "visible_total": self.visible_total,
            "visible_passed": self.visible_passed,
            "holdout_total": self.holdout_total,
            "holdout_passed": self.holdout_passed,
            "edge_total": self.edge_total,
            "edge_passed": self.edge_passed,
            "holdout_match_rate": round(self.holdout_match_rate, 6),
            "visible_match_rate": round(self.visible_match_rate, 6),
            "edge_match_rate": round(self.edge_match_rate, 6),
            "holdout_sha256": self.holdout_sha256,
            "mismatch_count": len(self.mismatches),
            "mismatches": list(self.mismatches),
        }


def verify_differential_replay(
    original_fn: Callable[..., Any],
    candidate_fn: Callable[..., Any],
    recorded_calls: Sequence[Any],
    *,
    every_n: int = 5,
    edge_cases: Sequence[Any] | None = None,
    float_atol: float = 0.0,
    float_rtol: float = 0.0,
    max_mismatch_samples: int = 5,
) -> HoldoutReplayResult:
    """Differentially replay 80% visible + 20% blind holdout + derived edge cases."""
    split = split_holdout_corpus(recorded_calls, every_n=every_n)
    mismatches: list[dict[str, Any]] = []

    vis_passed = 0
    for idx, call in zip(split.visible_indices, split.visible):
        ok, reason = _run_pair(original_fn, candidate_fn, call, float_atol=float_atol, float_rtol=float_rtol)
        if ok:
            vis_passed += 1
        elif len(mismatches) < max_mismatch_samples:
            mismatches.append({"bucket": "visible", "index": idx, "reason": reason})

    hold_passed = 0
    for idx, call in zip(split.holdout_indices, split.holdout):
        ok, reason = _run_pair(original_fn, candidate_fn, call, float_atol=float_atol, float_rtol=float_rtol)
        if ok:
            hold_passed += 1
        elif len(mismatches) < max_mismatch_samples:
            mismatches.append({"bucket": "holdout", "index": idx, "reason": reason})

    edges = list(edge_cases) if edge_cases is not None else []
    edge_passed = 0
    for eidx, ecall in enumerate(edges):
        label = ecall.get("label", f"edge_{eidx}") if isinstance(ecall, Mapping) else f"edge_{eidx}"
        ok, reason = _run_pair(original_fn, candidate_fn, ecall, float_atol=float_atol, float_rtol=float_rtol)
        if ok:
            edge_passed += 1
        elif len(mismatches) < max_mismatch_samples:
            mismatches.append({"bucket": "edge", "label": str(label), "index": eidx, "reason": reason})

    vis_total = len(split.visible)
    hold_total = len(split.holdout)
    edge_total = len(edges)
    vis_rate = (vis_passed / vis_total) if vis_total else 1.0
    hold_rate = (hold_passed / hold_total) if hold_total else 1.0
    edge_rate = (edge_passed / edge_total) if edge_total else 1.0

    all_ok = (vis_passed == vis_total) and (hold_passed == hold_total) and (edge_passed == edge_total)
    return HoldoutReplayResult(
        ok=all_ok,
        total_calls=len(recorded_calls),
        visible_total=vis_total,
        visible_passed=vis_passed,
        holdout_total=hold_total,
        holdout_passed=hold_passed,
        edge_total=edge_total,
        edge_passed=edge_passed,
        holdout_match_rate=hold_rate,
        visible_match_rate=vis_rate,
        edge_match_rate=edge_rate,
        holdout_sha256=split.holdout_sha256,
        mismatches=tuple(mismatches),
    )


__all__ = [
    "AABenchmarkResult",
    "HoldoutReplayResult",
    "HoldoutSplit",
    "QuartileSpread",
    "Verdict",
    "benchmark_paired_aa",
    "compute_quartiles",
    "derive_edge_case_inputs",
    "evaluate_paired_aa",
    "split_holdout_corpus",
    "values_equivalent",
    "verify_differential_replay",
]