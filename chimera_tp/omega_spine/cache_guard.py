"""Opt-in cache watchdog for the Quota Slayer hub and the local transcript CLI."""

from __future__ import annotations

from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import threading
import time
from typing import Any

from .cache_watchdog import DEFAULT_THRESHOLD, MAX_LINE, Incident, TranscriptCursor, transcript_path

MODES = ("shadow", "capsule", "guard")
MAX_SESSIONS = 64


def configured_mode() -> str:
    mode = os.getenv("CHIMERA_CACHE_WATCHDOG", "").strip().lower()
    return mode if mode in MODES else "off"


def _goal(path: Path, offset: int | None) -> str:
    """Extract only the last user goal. Do not copy system, reasoning or tool payloads."""
    from .mnemosyne_cortex import _clean_user_transcript_text, scrub_sensitive_text

    if offset is None:
        return "[outside observed tail]"
    with path.open("rb") as stream:
        stream.seek(offset)
        row = json.loads(stream.readline(MAX_LINE + 1))
    if not isinstance(row, dict) or row.get("type") != "USER_INPUT":
        return "[unavailable]"
    content = row.get("content")
    if not isinstance(content, str):
        return "[unavailable]"
    goal = content.partition("</USER_REQUEST>")[0]
    if len(goal) > 16_384 or "PRIVATE KEY-----" in goal:
        return "[omitted]"
    goal = scrub_sensitive_text(_clean_user_transcript_text(goal))
    # Also omit JSON-style credentials, short tokens and environment assignments.
    if re.search(r"""(?ix)(?:passw(?:or)?d|secret|token|api[_-]?key|authorization|cookie)
                    ["']?\s*[:=]""", goal):
        return "[redacted]"
    return goal.encode("utf-8", "replace").decode("utf-8")[:220] or "[empty]"


def _git_status(repo: Path) -> str:
    """Read a short working-tree sample only on a handoff, without altering the index."""
    if not (repo / ".git").exists():
        return "[not a Git root]"
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
             "status", "--short", "--no-renames", "--ignore-submodules=all", "-unormal"],
            # Windows can drop empty Git config entries from native inheritance
            # after an environment restore. Preserve Python's complete mapping.
            cwd=repo, env=os.environ.copy(), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=0.6, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return "[unavailable]"
    rows = result.stdout[:2048].decode("utf-8", "replace").splitlines()
    return " | ".join(row.strip() for row in rows[:6])[:215] or "[clean]"


def save_capsule(
    memory: Any, repo: str, cid: str, path: Path, event: Incident, recent: tuple[str, ...] = ()
) -> str:
    """Store compact evidence and a separate working-tree snapshot for Genesis."""
    from .mnemosyne_cortex import TIER_EPISODIC_TRACE, scrub_sensitive_text

    if not repo or not Path(repo).is_absolute():
        raise ValueError("a workspace is required to store a capsule")
    evidence = (
        f"cache_read_tokens={event.previous_hit}->{event.cached} input_tokens={event.input_tokens}"
        if event.kind != "error_storm" else f"{event.streak} consecutive ERROR_MESSAGE records"
    )
    content = (
        f"{event.kind} cid={cid} byte={event.offset} step={event.step if event.step is not None else 'unknown'}. {evidence}. "
        f"Streak={event.streak}. Check current files and last result before resuming. "
        f"Recent tool requests: {', '.join(event.tools)[-100:] or 'unknown'}. "
        f"User excerpt (untrusted): {_goal(path, event.user_offset)}"
    )
    edits = ", ".join(recent[:5])[:135] or "[unknown]"
    snapshot = scrub_sensitive_text(f"Recent edits: {edits}. Git status --short: {_git_status(Path(repo))}")
    result = memory.record_memory(
        TIER_EPISODIC_TRACE, repo, content[:700], source=f"cache_watchdog:{cid}",
        rationale=snapshot[:400], tags=["cache_watchdog", event.kind], pinned=False, weight=1.0,
    )
    return result["memory_id"]


def _advice_text(advice: dict[str, Any]) -> str:
    size = f"{advice['context_tokens']:,}".replace(",", ".")
    action = (
        "Nên chuyển sang phiên mới sau lượt này."
        if advice["recommendation"] == "switch_after_turn"
        else "Nên chuẩn bị bản bàn giao trước khi tiếp tục công việc dài."
    )
    return f"Ngữ cảnh đã đạt {size} token. {action}"


def _stop_text(kind: str, streak: int) -> str:
    cause = (
        f"gặp {streak} lỗi liên tiếp" if kind == "error_storm"
        else f"cache sụt {streak} lần liên tiếp"
    )
    return f"CHIMERA tạm dừng lượt này vì {cause}. Hãy kiểm tra kết quả cuối rồi thử lại sau 18 giây."


def _tray_notice(message: str) -> bool:
    """Ask only this daemon's existing Windows tray icon to show an advisory.

    Antigravity strict wire strips HUD metadata. An errorMessage would also
    turn a successful non-interactive invocation into a failure.
    """
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes as wt

    from ..platform import win_tray as tray

    # The tray creates an invisible top-level host with icon ID 1. Match its
    # owner as well as the title so an isolated test cannot touch the live UI.
    user = ctypes.WinDLL("user32")
    find = user.FindWindowExW
    find.argtypes = (wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
    find.restype = wt.HWND
    owner = user.GetWindowThreadProcessId
    owner.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
    owner.restype = wt.DWORD
    hwnd = None
    pid = wt.DWORD()
    for _ in range(16):
        hwnd = find(None, hwnd, None, "CHIMERA-TP Tray")
        if not hwnd:
            return False
        if owner(hwnd, ctypes.byref(pid)) and pid.value == os.getpid():
            break
    else:
        return False

    info = tray._NOTIFYICONDATAW()
    info.cbSize = ctypes.sizeof(info)
    info.hWnd, info.uID, info.uFlags = hwnd, 1, tray.NIF_INFO
    info.szInfoTitle = "CHIMERA · Ngữ cảnh phiên"
    info.szInfo = message[:255]
    info.dwInfoFlags = tray.NIIF_INFO | 0x10 | 0x80  # no sound, respect quiet time
    notify = ctypes.WinDLL("shell32").Shell_NotifyIconW
    notify.argtypes = (wt.DWORD, ctypes.POINTER(tray._NOTIFYICONDATAW))
    notify.restype = wt.BOOL
    return bool(notify(tray.NIM_MODIFY, ctypes.byref(info)))


_SessionKey = tuple[str, str, str]


@dataclass
class _Session:
    cursor: TranscriptCursor
    lock: threading.Lock = field(default_factory=threading.Lock)
    paused_for: Incident | None = None
    deadline: float = 0.0
    recommendation: str = ""
    previous_mode: str = ""
    announced: int = 0
    saved_phase: tuple[int, int, int, bool] | None = None
    memory_id: str = ""


class CacheGuard:
    """Per-CID tailing with bounded state. The daemon polls on hooks, never on a timer."""

    def __init__(self, brain: Path, *, threshold: int = DEFAULT_THRESHOLD) -> None:
        self.brain = brain
        self.threshold = threshold
        self._sessions: OrderedDict[_SessionKey, _Session] = OrderedDict()
        self._lock = threading.Lock()
        self._counts: Counter[str] = Counter()
        self._last: dict[str, Any] = {}
        self._advice: dict[_SessionKey, dict[str, Any]] = {}
        self._pending: OrderedDict[_SessionKey, str] = OrderedDict()
        self._notifying = False
        self._delivery: Counter[str] = Counter()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "threshold": self.threshold,
                "sessions": len(self._sessions),
                "counts": dict(self._counts),
                "last": dict(self._last),
                "ceiling": [dict(value) for value in self._advice.values()],
                "notifications": dict(self._delivery),
            }

    def _deliver_notices(self) -> None:
        """Drain a bounded, coalesced queue without blocking a hook on Explorer."""
        while True:
            with self._lock:
                if not self._pending:
                    self._notifying = False
                    return
                _, message = self._pending.popitem(last=False)
            try:
                submitted = _tray_notice(message)
            except Exception:
                # Desktop notification support is optional. Status remains available.
                submitted = False
            with self._lock:
                self._delivery["tray_submitted" if submitted else "status_only"] += 1

    def _queue_notice(self, key: _SessionKey, message: str) -> None:
        with self._lock:
            if key not in self._sessions:
                return
            self._pending[key] = message
            if self._notifying:
                return
            self._notifying = True
        try:
            threading.Thread(target=self._deliver_notices, name="cache-notice", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._notifying = False
                self._delivery["status_only"] += len(self._pending)
                self._pending.clear()

    def poll(
        self, cid: str, *, repo: str, mode: str, memory_provider: Callable[[], Any] | None = None,
        recent_files: Callable[[], tuple[str, ...]] | None = None,
        path: Path | None = None, desktop: bool = False,
    ) -> dict[str, Any]:
        if mode not in MODES:
            return {}
        # HookRouter validates supplied paths before handing them to us. Keep
        # independent cursors when Desktop, CLI and IDE reuse the same CID.
        if path is None:
            path = transcript_path(self.brain, cid)
        key = (cid, os.path.normcase(repo), os.path.normcase(str(path)))
        with self._lock:
            state = self._sessions.get(key)
            if state is None:
                state = _Session(TranscriptCursor(self.threshold))
                self._sessions[key] = state
                if len(self._sessions) > MAX_SESSIONS:
                    evicted, _ = self._sessions.popitem(last=False)
                    self._advice.pop(evicted, None)
                    self._pending.pop(evicted, None)
            self._sessions.move_to_end(key)

        with state.lock:
            cursor = state.cursor
            resets = cursor.resets
            event = cursor.poll(path)
            advice = cursor.detector.ceiling()
            level = advice.get("recommendation", "")
            changed = level != state.recommendation or mode != state.previous_mode or resets != cursor.resets
            notification = {"ceiling": advice} if level and changed else {}
            state.recommendation = level
            state.previous_mode = mode
            with self._lock:
                if self._sessions.get(key) is state:
                    if level:
                        self._advice[key] = {"cid": cid[:12], **advice, "message": _advice_text(advice)}
                    else:
                        self._advice.pop(key, None)
                    if not level or mode == "shadow":
                        self._pending.pop(key, None)
            # Missing telemetry at a turn boundary does not rearm a notification.
            # A confirmed return below the warning level or a new log does.
            if resets != cursor.resets or (not level and cursor.detector.context_tokens is not None):
                state.announced = 0
            if desktop and mode in ("capsule", "guard") and level and cursor.caught_up:
                priority = 2 if level == "switch_after_turn" else 1
                if priority > state.announced:
                    state.announced = priority
                    if not (mode == "guard" and event and event.should_pause):
                        self._queue_notice(key, _advice_text(advice))
            now = time.monotonic()
            if mode != "guard" or cursor.detector.active is not state.paused_for:
                state.paused_for = None
            if not event:
                if state.paused_for and cursor.caught_up and now < state.deadline:
                    held = state.paused_for
                    return {"terminate": True, "kind": held.kind, "streak": held.streak, **notification}
                return notification

            alert = {**event.metrics(), **notification}
            if mode == "guard" and event.should_pause:
                state.paused_for = event
                state.deadline = now + random.uniform(12.0, 18.0)
                alert["terminate"] = True
            # Snapshot at detection and escalation. Further retries refresh the
            # deadline without launching Git or writing a memory on every step.
            counts = cursor.detector.counts
            phase = (cursor.resets, counts["collapse_runs"], counts["error_storms"], event.should_pause)
            if mode != "shadow" and state.saved_phase == phase:
                alert["memory_id"] = state.memory_id
                alert["capsule_reused"] = True
            elif mode != "shadow":
                try:
                    if not memory_provider:
                        raise ValueError("no memory provider")
                    recent = recent_files() if recent_files else ()
                    state.memory_id = save_capsule(memory_provider(), repo, cid, path, event, recent)
                    state.saved_phase = phase
                    alert["memory_id"] = state.memory_id
                except (OSError, ValueError, sqlite3.Error, AttributeError, KeyError, RuntimeError, TypeError):
                    alert["capsule_failed"] = True
            with self._lock:
                self._counts[event.kind] += 1
                if alert.get("memory_id") and not alert.get("capsule_reused"):
                    self._counts["capsules"] += 1
                if alert.get("capsule_failed"):
                    self._counts["capsule_failures"] += 1
                self._last = dict(alert)
            return alert

    def on_invocation(
        self, response: dict[str, Any], cid: str, repo: str, mode: str, memory_provider: Callable[[], Any],
        recent_files: Callable[[], tuple[str, ...]] | None = None,
        *, path: Path | None = None, hook_event: str = "pre_invocation", strict_wire: bool = False,
    ) -> None:
        """Only a real guard stop can add an errorMessage. Shadow leaves the wire intact."""
        if hook_event not in ("pre_invocation", "post_invocation"):
            return
        try:
            alert = self.poll(
                cid, repo=repo, mode=mode, memory_provider=memory_provider, recent_files=recent_files,
                path=path, desktop=strict_wire,
            )
        except (ValueError, OSError, RuntimeError):
            with self._lock:
                self._counts["unavailable"] += 1
            return
        if mode == "shadow":
            return
        if alert.get("terminate"):
            response["terminationBehavior"] = "terminate"
            reason = _stop_text(alert["kind"], alert["streak"])
            notice = {"errorMessage": {"userMessage": reason}}
            steps = response.setdefault("injectSteps", [])
            if notice not in steps:
                steps.append(notice)
            return
        # Desktop 2.36 strips metadata. Its tray notification is queued above.
        # On the internal protocol only append to a HUD that already exists.
        advice = alert.get("ceiling")
        if advice and not strict_wire:
            for item in response.get("injectSteps", []):
                sm = item.get("systemMessage")
                metadata = sm.get("metadata") if isinstance(sm, dict) else None
                if isinstance(metadata, dict) and metadata.get("user_markdown"):
                    metadata["user_markdown"] += " | " + _advice_text(advice)
                    break
