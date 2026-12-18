"""Antigravity JSONL accounting. Replay and live observation share one state machine."""

from __future__ import annotations

from hashlib import blake2s
import json
import os
import re
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Iterator

DEFAULT_THRESHOLD = 40_000
WARN_CONTEXT = 165_000
SWITCH_CONTEXT = 195_000
# Keep historical replay buckets independent of the current advisory thresholds.
CONTEXT_BUCKETS = tuple(
    (size, f"context_{size // 1000}k")
    for size in (120_000, 150_000, WARN_CONTEXT, SWITCH_CONTEXT, 200_000)
)
MAX_LINE = 512 * 1024
TAIL_BYTES = 256 * 1024
LOG_SUFFIX = Path(".system_generated/logs/transcript.jsonl")


def transcript_path(brain: Path, cid: str) -> Path:
    """Never follow a conversation link outside the selected brain."""
    if cid == "default" or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid):
        raise ValueError("invalid conversation id")
    root = brain.resolve()
    path = (root / cid / LOG_SUFFIX).resolve()
    if not path.is_relative_to(root):
        raise ValueError("transcript outside brain")
    return path


def is_fresh_transcript(brain: Path, cid: str, *, path: Path | None = None) -> bool:
    """A new daemon can see a warm conversation ID for the first time.

    Accept only an absent log or an initial user/system preamble. If a log
    already contains work, or cannot be inspected safely, leave the pending
    handoff available for a genuinely new conversation. An explicit path
    must already have been validated by the caller for this conversation.
    """
    try:
        if path is None:
            path = transcript_path(brain, cid)
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            return True  # SessionStart can precede creation of the transcript.
        with stream:
            if os.fstat(stream.fileno()).st_size > TAIL_BYTES:
                return False
            prefix = stream.read(TAIL_BYTES + 1)
        if len(prefix) > TAIL_BYTES:
            return False
        user_seen = False
        for line in prefix.splitlines():
            row = json.loads(line)
            if not isinstance(row, dict):
                return False
            if row.get("type") == "USER_INPUT" and not user_seen:
                user_seen = True
            elif row.get("type") != "SYSTEM_MESSAGE":
                return False
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _count(value: Any) -> int | None:
    # bool is an int subclass. Absent telemetry must never become a zero.
    return value if type(value) is int and 0 <= value < 2**63 else None


def _timestamp(value: Any) -> float | None:
    if isinstance(value, str) and len(value) <= 48:
        try:
            ts = datetime.fromisoformat(value)
            if ts.tzinfo is not None:
                return ts.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


@dataclass(frozen=True)
class Incident:
    kind: str
    offset: int
    step: int | None
    previous_hit: int | None
    input_tokens: int | None
    user_offset: int | None
    tools: tuple[str, ...]
    gap_seconds: float | None = None
    streak: int = 1
    cached: int | None = None

    @property
    def should_pause(self) -> bool:
        return self.streak >= (3 if self.kind == "error_storm" else 2)

    def metrics(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "step": self.step,
            "offset": self.offset,
            "previous_cache_read_tokens": self.previous_hit,
            "input_tokens": self.input_tokens,
            "gap_seconds": self.gap_seconds,
            "cache_read_tokens": self.cached,
            "streak": self.streak,
            "guard_eligible": self.should_pause,
        }


class Detector:
    """One conversation. No retention of prompts, model text, tool arguments or errors."""

    def __init__(self, threshold: int = DEFAULT_THRESHOLD):
        if _count(threshold) is None:
            raise ValueError("threshold must be a nonnegative integer")
        self.threshold = threshold
        self.counts: Counter[str] = Counter()
        self.tools: deque[str] = deque(maxlen=5)
        self.user_offset: int | None = None
        self.active: Incident | None = None
        self.hit: int | None = None
        self.model: str | None = None
        self.hit_time: float | None = None
        self.high_step: int | None = None
        self.context_tokens: int | None = None
        self.max_context_tokens: int | None = None
        self._large_collapse = False
        self.consecutive_collapse = 0
        self._baseline: int | None = None
        self._had_error = False
        self.errors = 0

    def discard_context(self, *, reordered: bool = False) -> None:
        """An unreadable record may have started a different user turn."""
        self._boundary()
        self.user_offset = None
        self.tools.clear()

    def _clear_streak(self) -> None:
        self.consecutive_collapse = 0
        self._baseline = None
        self.active = None

    def _boundary(self) -> None:
        self._clear_streak()
        self._had_error = False
        self.context_tokens = None
        self._large_collapse = False
        self.hit = None
        self.hit_time = None
        self.model = None
        self.errors = 0

    def consume(self, raw: bytes, offset: int) -> Incident | None:
        self.counts["records"] += 1
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError):
            row = None
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            self.counts["invalid"] += 1
            self.discard_context()
            return None

        return self.consume_record(row, offset)

    def consume_record(self, row: dict[str, Any], offset: int) -> Incident | None:
        """Process a decoded event. A replay observer can measure the same snapshot."""
        kind = row["type"]
        step = _count(row.get("step_index"))
        cached = tokens = None
        if kind == "ERROR_MESSAGE":
            self.counts["errors"] += 1
        if kind == "PLANNER_RESPONSE":
            self.counts["planner"] += 1
            cached = _count(row.get("cache_read_tokens"))
            tokens = _count(row.get("input_tokens"))
            if cached is None:
                self.counts["unknown_cache"] += 1
            if cached == 0 and tokens is not None and tokens > self.threshold:
                self.counts["large_zero"] += 1

        # Replayed steps and interleaved branches cannot establish continuity.
        if step is not None:
            if self.high_step is not None and step <= self.high_step:
                self.counts["out_of_order"] += 1
                self.discard_context(reordered=True)
                return None
            self.high_step = step

        if kind == "ERROR_MESSAGE":
            self._clear_streak()
            self._had_error = True
            self.errors += 1
            if self.errors < 2:
                return None
            if self.errors == 2:
                self.counts["error_storms"] += 1
            elif self.errors == 3:
                self.counts["guard_error_runs"] += 1
            if self.errors >= 3:
                self.counts["guard_error_steps"] += 1
            self.active = Incident(
                "error_storm", offset, step, self.hit, None, self.user_offset, tuple(self.tools),
                streak=self.errors,
            )
            return self.active

        if self.errors:
            # A tool result can bridge planner responses, but it ends an error run.
            self.active = None
            self.errors = 0
        if kind == "GENERIC":
            return None
        if kind != "PLANNER_RESPONSE":
            self._boundary()
            if kind == "USER_INPUT":
                self.user_offset = offset
                self.tools.clear()
            return None

        model = row.get("model")
        if row.get("status", "DONE") != "DONE" or not isinstance(model, str) or not model.strip():
            self._boundary()
            return None
        if model != self.model:
            self._boundary()
        previous = self.hit
        stamp = _timestamp(row.get("created_at"))
        gap = stamp - self.hit_time if stamp is not None and self.hit_time is not None else None
        if gap is not None and gap < 0:
            self.counts["clock_reversals"] += 1
            self._boundary()
            return None
        self.model = model if len(model) <= 256 else None
        self.hit = cached
        self.hit_time = stamp
        self.context_tokens = tokens + cached if tokens is not None and cached is not None else None
        if self.context_tokens is not None:
            if self.context_tokens < WARN_CONTEXT:
                self._large_collapse = False
            if self.max_context_tokens is None or self.context_tokens > self.max_context_tokens:
                self.max_context_tokens = self.context_tokens
            for size, bucket in CONTEXT_BUCKETS:
                if self.context_tokens < size:
                    break
                self.counts[f"{bucket}_steps"] += 1
        calls = row.get("tool_calls")
        if isinstance(calls, list):
            for call in calls[-5:]:
                name = call.get("name") if isinstance(call, dict) else None
                if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", name):
                    self.tools.append(name)
        # Compare subsequent misses with the last warm prefix, including after a zero.
        # A large, newly appended input alone cannot prove that a prefix was lost.
        baseline = self._baseline or previous
        warm = baseline is not None and baseline > 0
        large = tokens is not None and tokens > self.threshold
        partial = (
            not self._had_error and cached is not None and cached > 0
            and baseline is not None and baseline > self.threshold
            and 5 * cached < 3 * baseline
        )
        self._had_error = False
        if large and previous and cached == 0:
            # Keep the original positive-to-zero metric comparable across versions,
            # even when the preceding response was itself a partial collapse.
            self.counts["cache_drops"] += 1
            self.counts["cache_drop_input_tokens"] += tokens or 0
            if gap is not None and 4 <= gap <= 28:
                self.counts["drops_4_to_28s"] += 1
        if not (warm and large and (cached == 0 or partial)):
            self._clear_streak()
            return None

        self._baseline = baseline
        if self.context_tokens is not None and self.context_tokens >= WARN_CONTEXT:
            self._large_collapse = True
        self.consecutive_collapse += 1
        kind = "cache_drop" if cached == 0 else "partial_collapse"
        if self.consecutive_collapse == 1:
            self.counts["collapse_runs"] += 1
            if partial:
                self.counts["partial_collapses"] += 1
                self.counts["partial_collapse_input_tokens"] += tokens or 0
        else:
            if self.consecutive_collapse == 2:
                self.counts["guard_collapse_runs"] += 1
            self.counts["guard_collapse_steps"] += 1
            self.counts["repeat_input_tokens"] += tokens or 0
        self.active = Incident(
            kind, offset, step, previous, tokens, self.user_offset, tuple(self.tools), gap,
            streak=self.consecutive_collapse, cached=cached,
        )
        return self.active

    def ceiling(self) -> dict[str, Any]:
        """Advisory only, separate from decisions about whether to stop a loop."""
        size = self.context_tokens
        if size is None or size < WARN_CONTEXT:
            return {}
        switch = size >= SWITCH_CONTEXT or self._large_collapse
        return {
            "context_tokens": size,
            "recommendation": "switch_after_turn" if switch else "prepare_handoff",
        }


class TranscriptCursor:
    """Byte offsets, bounded records and a short continuity check for in-place rewrites."""

    def __init__(self, threshold: int = DEFAULT_THRESHOLD):
        self.detector = Detector(threshold)
        self.offset = 0
        self.identity: tuple[int, int] | None = None
        self._anchor = blake2s(b"").digest()
        self._skipping = False
        self._pending: Incident | None = None
        self.primed = False
        self.caught_up = False
        self.resets = 0

    def _fingerprint(self, stream: BinaryIO) -> bytes:
        size = min(64, self.offset)
        stream.seek(self.offset - size)
        return blake2s(stream.read(size)).digest()

    def _continuous(self, stream: BinaryIO, st: os.stat_result) -> bool:
        if (st.st_dev, st.st_ino) != self.identity or st.st_size < self.offset:
            return False
        return self._fingerprint(stream) == self._anchor

    def _read(self, stream: BinaryIO, end: int, *, live: bool) -> Iterator[Incident]:
        stream.seek(self.offset)
        while self.offset < end:
            start = self.offset
            line = stream.readline(min(MAX_LINE + 1, end - start))
            if not line:
                break
            complete = line.endswith(b"\n")
            if self._skipping or len(line) > MAX_LINE:
                if not self._skipping:
                    self.detector.counts["oversized"] += 1
                    self.detector.discard_context()
                self._skipping = not complete
                self.offset = stream.tell()
                continue
            if live and not complete:
                break  # retry this record when the writer has appended its newline
            self.offset = stream.tell()
            incident = self.detector.consume(line, start)
            if incident:
                yield incident

    def replay(self, path: Path) -> Iterator[Incident]:
        """Read a fixed snapshot including a valid final record without a newline."""
        with path.open("rb") as stream:
            yield from self._read(stream, os.fstat(stream.fileno()).st_size, live=False)

    def poll(self, path: Path) -> Incident | None:
        """Prime silently. Emit only a fresh, still relevant incident at the tail."""
        with path.open("rb") as stream:
            st = os.fstat(stream.fileno())
            prime = not self.primed or not self._continuous(stream, st)
            if prime:
                if self.primed:
                    self.resets += 1
                    self.detector = Detector(self.detector.threshold)
                self._pending = None
                self.identity = st.st_dev, st.st_ino
                self.offset = max(0, st.st_size - TAIL_BYTES)
                if self.offset:
                    stream.seek(self.offset - 1)
                    self._skipping = stream.read(1) != b"\n"
                else:
                    self._skipping = False

            end = min(st.st_size, self.offset + 2 * MAX_LINE)
            for event in self._read(stream, end, live=True):
                if not prime:
                    self._pending = event
            self._anchor = self._fingerprint(stream)
            self.primed = True
            self.caught_up = self.offset == st.st_size
            if self.caught_up:
                latest, self._pending = self._pending, None
                if latest is self.detector.active:
                    return latest
            return None
