#!/usr/bin/env python3
"""Read-only Antigravity replay, foreground follow and local Mnemosyne handoff lookup."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chimera_tp.omega_spine.cache_guard import CacheGuard  # noqa: E402
from chimera_tp.omega_spine.cache_watchdog import (  # noqa: E402
    CONTEXT_BUCKETS, DEFAULT_THRESHOLD, LOG_SUFFIX, Detector, Incident, TranscriptCursor, _count, transcript_path,
)

BRAIN = Path.home() / ".gemini/antigravity/brain"


def emit(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=True, sort_keys=True), flush=True)


class ReplayComparison(Detector):
    """Measure observed follow-up work without charging the trigger to potential savings."""

    def __init__(self, threshold: int):
        super().__init__(threshold)
        self.stats: Counter[str] = Counter()
        self.raw_max_context_tokens: int | None = None
        self._last_model: str | None = None
        self._last_cache = 0
        self._after_drop = False
        self._drops_in_turn = 0
        self._after_guard = False

    def _finish_turn(self) -> None:
        if self._after_drop:
            self.stats["end_after_drop"] += 1
        self._after_drop = self._after_guard = False
        self._drops_in_turn = 0
        self._last_model = None
        self._last_cache = 0

    def discard_context(self, *, reordered: bool = False) -> None:
        super().discard_context(reordered=reordered)
        # Preserve the independent audit definition for reordered but valid rows.
        # Malformed and oversized input is a hard boundary for both algorithms.
        if not reordered:
            self._finish_turn()

    def consume_record(self, row: dict[str, Any], offset: int) -> Incident | None:
        # Count extra *starts* the removed input-size condition would have
        # admitted on the same ordered, completed, warm model pairs.
        previous = self.hit if not self._had_error and not self.consecutive_collapse else None
        same_model = self.model == row.get("model")
        incident = super().consume_record(row, offset)
        kind = row["type"]
        if kind not in ("GENERIC", "ERROR_MESSAGE", "PLANNER_RESPONSE"):
            self._finish_turn()
        if kind == "ERROR_MESSAGE":
            self._last_cache = 0
        if kind == "PLANNER_RESPONSE":
            measured = _count(row.get("input_tokens"))
            cached = _count(row.get("cache_read_tokens"))
            if measured is not None and cached is not None:
                # Include even reordered records here, never in detector decisions.
                size = measured + cached
                if self.raw_max_context_tokens is None or size > self.raw_max_context_tokens:
                    self.raw_max_context_tokens = size
                for limit, bucket in CONTEXT_BUCKETS:
                    if size < limit:
                        break
                    self.stats[f"raw_{bucket}_steps"] += 1
                if (self.context_tokens is not None and same_model
                        and previous is not None and previous > self.threshold
                        and measured > self.threshold and 0 < cached < previous
                        and cached < measured and 5 * cached >= 3 * previous):
                    self.stats["partial_only_lt_tokens"] += 1
            tokens = measured or 0
            self.stats["input_tokens"] += tokens
            self.stats["cache_read_tokens"] += cached or 0
            if self._after_drop:
                outcome = "unknown" if cached is None else ("positive" if cached else "zero")
                self.stats[f"{outcome}_after_drop"] += 1
                self._after_drop = False
            if self._drops_in_turn:
                # The original audit used one overlapping window per drop and
                # added input only where a subsequent row reported zero cache.
                self.stats["audit_window_steps"] += self._drops_in_turn
                if cached == 0:
                    self.stats["audit_window_zero_input"] += self._drops_in_turn * tokens
                    self.stats["unique_later_zero_input"] += tokens
                self.stats["later_steps_after_zero"] += 1
                self.stats["later_input_after_zero"] += tokens
            if self._after_guard:
                self.stats["later_planner_steps"] += 1
                self.stats["later_input_tokens"] += tokens
            if (tokens > self.threshold and self._last_cache > self.threshold
                    and cached and self._last_model == row.get("model")
                    and row.get("status", "DONE") == "DONE"):
                # Reproduce the two original audit predicates for comparison only.
                for pct in (70, 60):
                    if 100 * cached < pct * self._last_cache or cached < tokens:
                        self.stats[f"raw_partial_{pct}"] += 1
                        self.stats[f"raw_partial_{pct}_input_tokens"] += tokens
            self._last_model = row.get("model")
            self._last_cache = cached or 0
        if incident:
            if incident.kind == "cache_drop" and incident.previous_hit:
                self._after_drop = True
                self._drops_in_turn += 1
            # Count later rows at most once per turn, even if several runs overlap.
            if incident.should_pause:
                self._after_guard = True
        return incident

    def finish(self) -> Counter[str]:
        self._finish_turn()
        return self.stats


def replay(brain: Path, cid: str | None, threshold: int, *, compare: bool = False) -> dict[str, Any]:
    """Aggregate only. Never open Mnemosyne or return transcript content."""
    comparison: Counter[str] = Counter(partial_only_lt_tokens=0)
    max_context: int | None = None
    raw_max_context: int | None = None
    counts: Counter[str] = Counter({
        name: 0 for name in (
            "records", "planner", "unknown_cache", "large_zero", "cache_drops",
            "drops_4_to_28s", "errors", "error_storms", "out_of_order",
            "clock_reversals", "invalid", "oversized", "partial_collapses",
            "cache_drop_input_tokens", "partial_collapse_input_tokens", "repeat_input_tokens",
            "guard_collapse_runs", "guard_error_runs", "guard_collapse_steps", "guard_error_steps",
            "collapse_runs",
        )
    })
    sessions: Counter[str] = Counter(
        scanned=0, affected=0, unreadable=0, cache_drop=0, partial_collapse=0,
        error_storm=0, guard_eligible=0,
    )
    for _, bucket in CONTEXT_BUCKETS:
        counts[f"{bucket}_steps"] = sessions[bucket] = 0
        comparison[f"raw_{bucket}_steps"] = comparison[f"raw_{bucket}_sessions"] = 0
    ids = [cid] if cid is not None else (
        entry.parents[2].name for entry in brain.glob("*/" + LOG_SUFFIX.as_posix())
    )
    for session_id in ids:
        try:
            path = transcript_path(brain, session_id)
            cursor = TranscriptCursor(threshold)
            if compare:
                cursor.detector = ReplayComparison(threshold)
            kinds = {
                event.kind for event in cursor.replay(path)
                if event.streak == (2 if event.kind == "error_storm" else 1)
                or (event.kind == "cache_drop" and event.previous_hit)
            }
        except (ValueError, OSError, RuntimeError):
            sessions["unreadable"] += 1
            continue
        sessions["scanned"] += 1
        if kinds:
            sessions["affected"] += 1
            sessions.update(kinds)
        metrics = cursor.detector.counts
        sessions["guard_eligible"] += bool(metrics["guard_collapse_runs"] or metrics["guard_error_runs"])
        for _, bucket in CONTEXT_BUCKETS:
            sessions[bucket] += bool(metrics[f"{bucket}_steps"])
        counts.update(metrics)
        peak = cursor.detector.max_context_tokens
        if peak is not None and (max_context is None or peak > max_context):
            max_context = peak
        if isinstance(cursor.detector, ReplayComparison):
            raw = cursor.detector.finish()
            comparison.update(raw)
            for _, bucket in CONTEXT_BUCKETS:
                comparison[f"raw_{bucket}_sessions"] += bool(raw[f"raw_{bucket}_steps"])
            raw_peak = cursor.detector.raw_max_context_tokens
            if raw_peak is not None and (raw_max_context is None or raw_peak > raw_max_context):
                raw_max_context = raw_peak
    return {
        **({"comparison": {**comparison, "raw_max_context_tokens": raw_max_context}} if compare else {}),
        "ok": bool(sessions["scanned"]) and not sessions["unreadable"],
        "mode": "replay",
        "threshold": threshold,
        "sessions": dict(sessions),
        "counts": {**counts, "max_context_tokens": max_context},
    }


def watch(args: argparse.Namespace) -> int:
    """Follow one explicit conversation. No remote requests or hook control."""
    from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex

    guard = CacheGuard(args.brain_dir, threshold=args.threshold)
    repo = str(args.repo.resolve(strict=True)) if args.repo else ""
    mode = "capsule" if repo else "shadow"
    memory = None

    def provider() -> MnemosyneCortex:
        nonlocal memory
        if memory is None:
            memory = MnemosyneCortex(db_path=args.db)
        return memory

    try:
        initial = guard.poll(args.cid, repo=repo, mode=mode, memory_provider=provider)
        emit({"ok": True, "mode": mode, "watching": args.cid, "threshold": args.threshold, **initial})
        while True:
            time.sleep(args.interval)
            try:
                alert = guard.poll(args.cid, repo=repo, mode=mode, memory_provider=provider)
            except FileNotFoundError:
                continue  # transient rename during log rotation
            if alert:
                emit(alert)
                if args.once and alert.get("kind"):
                    return 1 if alert.get("capsule_failed") else 0
    except KeyboardInterrupt:
        return 0
    finally:
        if memory is not None:
            memory.close()


def show(db: Path, memory_id: str) -> int:
    """Only return a watchdog record explicitly requested by ID, via read-only SQLite."""
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT content, rationale FROM memories WHERE memory_id=? AND status='active' "
            "AND source GLOB 'cache_watchdog:*' AND tier='EPISODIC_TRACE'",
            (memory_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        emit({"ok": False, "error": "handoff_not_found"})
        return 1
    emit({"ok": True, "memory_id": memory_id, "content": row[0], "workspace": row[1]})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("replay", help="aggregate a read-only snapshot")
    audit.add_argument("--compare", action="store_true", help="compare raw rules and later same-turn work")
    follow = sub.add_parser("watch", help="follow new records in one session until Ctrl+C")
    lookup = sub.add_parser("show", help="read a saved handoff by memory ID")
    for command in (audit, follow):
        command.add_argument("--brain-dir", type=Path, default=BRAIN)
        command.add_argument("--cid", required=command is follow, help="conversation directory name")
        command.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    follow.add_argument("--repo", type=Path, help="opt into automatic handoffs for this workspace")
    follow.add_argument("--once", action="store_true", help="exit after the first live alert")
    follow.add_argument("--interval", type=float, default=0.5, help="seconds between polls (>=0.1)")
    for command in (follow, lookup):
        command.add_argument("--db", type=Path, help="override the Mnemosyne SQLite path")
    lookup.add_argument("memory_id")
    args = parser.parse_args(argv)
    try:
        if args.command == "show":
            db = os.getenv("CHIMERA_MNEMOSYNE_DB", "").strip()
            return show(args.db or (Path(db) if db else Path.home() / ".chimera/mnemosyne.sqlite"),
                        args.memory_id)
        if not 0 <= args.threshold < 2**63:
            parser.error("threshold must be a nonnegative 63-bit integer")
        if args.command == "watch":
            if not math.isfinite(args.interval) or not 0.1 <= args.interval <= 3600:
                parser.error("interval must be between 0.1 and 3600 seconds")
            if args.repo and not args.repo.is_dir():
                parser.error("repo must be a workspace directory")
            if args.db and not args.repo:
                parser.error("--db requires --repo when watching")
            return watch(args)
        report = replay(args.brain_dir, args.cid, args.threshold, compare=args.compare)
        emit(report)
        return 0 if report["ok"] else 1
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        emit({"ok": False, "error": type(exc).__name__})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
