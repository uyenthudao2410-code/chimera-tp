"""In-memory, versioned source measurements for the experimental X-Ray path.

A pinned result is evidence about a version, never a verification of the working
directory. Updating a named subset creates a new branch without modifying its base.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .source_scan import (
    MAX_TOTAL_BYTES, Fact, ScanError, measure, validate_literals, validate_paths,
)

_MODES = {
    "live": {"paths", "literals"},
    "refresh": {"snapshot_id", "paths"},
    "pinned": {"snapshot_id", "select"},
    "derive": {"snapshot_id", "update", "remove"},
}
_COMMON = frozenset({"op", "id", "action", "top"})
_MAX_FRAMES = 32
_MAX_ROWS = 1536
_TTL = 180.0


@dataclass(frozen=True, slots=True)
class _Frame:
    root: str
    scope: str
    created: float
    deadline: float
    literals: tuple[str, ...]
    facts: dict[str, Fact]
    revision: str
    derived: bool
    totals: dict


def _revision(facts: dict[str, Fact], terms: tuple[str, ...]) -> str:
    h = hashlib.sha256(b"source-facts/v1\0")
    for term in terms:
        h.update(term.encode("utf-8") + b"\0")
    h.update(b"\0")
    for path, fact in facts.items():
        h.update(path.encode("utf-8") + b"\0")
        h.update(fact.digest)
    return h.hexdigest()


def _summarize(facts: dict[str, Fact], terms: tuple[str, ...], top: int) -> dict:
    items = facts.values()
    data = {
        "files": len(facts),
        "bytes": sum(f.size for f in items),
        "content_sha256": hashlib.sha256(b"".join(f.digest for f in items)).hexdigest(),
        "lf": sum(f.newlines for f in items),
        "symbols": sum(f.symbols for f in items),
        "python_parse_errors": sum(f.symbols < 0 for f in items),
        "literal_counts": {s: sum(f.occurrences[i] for f in items) for i, s in enumerate(terms)},
    }
    if top:
        ranked = sorted(facts.items(), key=lambda p: (-sum(p[1].occurrences), -p[1].symbols, p[0]))
        data["top"] = [
            {"file": path, "symbols": f.symbols, "lf": f.newlines,
             "occurrences": dict(zip(terms, f.occurrences, strict=True))}
            for path, f in ranked[:top]
        ]
    return data


def _select(facts: dict[str, Fact], names: list) -> dict[str, Fact]:
    """Choose only existing keys. No construction or lookup of filesystem paths."""
    if not isinstance(names, list) or not names:
        raise ScanError("invalid_path_count")
    if len(names) > len(facts):
        # Preserve the diagnostic for a duplicate, invalid or unknown name.
        validate_paths(names)
        raise ScanError("path_not_in_snapshot")
    selected = {}
    for name in names:
        if not isinstance(name, str) or not name or len(name) > 384:
            raise ScanError("invalid_path")
        key = name.replace("\\", "/")
        if key not in facts:
            validate_paths(names)
            raise ScanError("path_not_in_snapshot")
        if key in selected:
            raise ScanError("duplicate_path")
        selected[key] = facts[key]
    return selected


def _changes(previous: dict[str, Fact], facts: dict[str, Fact]) -> dict:
    added = [name for name in facts if name not in previous]
    modified = [name for name, fact in facts.items() if name in previous and previous[name].digest != fact.digest]
    removed = [name for name in previous if name not in facts]
    return {
        "added": len(added), "modified": len(modified), "removed": len(removed),
        "order_changed": ([p for p in facts if p in previous] != [p for p in previous if p in facts]),
        "examples": (modified + added + removed)[:5],
    }


class SourceFacts:
    """One bounded store per server. Source code, tool logs and ASTs are never cached."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._frames: OrderedDict[str, _Frame] = OrderedDict()
        self._rows = 0
        self._owner = os.getpid()

    def _prune(self, now: float) -> None:
        for token in [key for key, item in self._frames.items() if item.deadline <= now]:
            self._rows -= len(self._frames.pop(token).facts)

    def _load(self, root: str, scope: str, token: str) -> _Frame:
        with self._lock:
            self._prune(self._clock())
            frame = self._frames.get(token)
            if frame is None or frame.root != root or frame.scope != scope:
                raise ScanError("snapshot_unavailable")
            self._frames.move_to_end(token)
            return frame

    def pinned_root(self, raw: str, scope: str, token: str) -> Path | None:
        """Match a previously resolved absolute name, with no disk access.

        The name identifies historical data only. This match is not a grant
        to use a path for live operations, even if the folder still exists.
        """
        if (self._owner != os.getpid() or not isinstance(raw, str) or not scope or len(raw) > 2048
                or not isinstance(token, str) or len(token) != 32):
            return None
        with self._lock:
            frame = self._frames.get(token)
            if (frame and frame.scope == scope and frame.deadline > self._clock()
                    and raw in (frame.root, frame.root.replace(os.sep, "/"))):
                return Path(frame.root)
        return None

    def _publish(self, frame: _Frame) -> str:
        key = uuid.uuid4().hex
        with self._lock:
            now = self._clock()
            self._prune(now)
            if frame.deadline <= now:
                raise ScanError("snapshot_unavailable")
            self._frames[key] = frame
            self._rows += len(frame.facts)
            while self._rows > _MAX_ROWS or len(self._frames) > _MAX_FRAMES:
                self._rows -= len(self._frames.popitem(last=False)[1].facts)
        return key

    def stats(self) -> dict:
        with self._lock:
            self._prune(self._clock())
            return {"frames": len(self._frames), "file_rows": self._rows,
                    "frame_limit": _MAX_FRAMES, "file_limit": _MAX_ROWS, "ttl_s": _TTL}

    def query(self, repo: str | Path, spec: dict[str, Any], *, scope: str = "") -> dict:
        """Run one request. Only explicit pinned reads skip disk validation."""
        from ..platform.batch_policy import configured_mode
        if configured_mode() != "lab":
            return {"ok": False, "error": "source_facts_requires_lab"}
        if self._owner != os.getpid():
            return {"ok": False, "error": "snapshot_unavailable"}
        try:
            return self._query(repo, spec, scope)
        except ScanError as exc:
            return {"ok": False, "error": str(exc)}
        except (OSError, ValueError, OverflowError, RuntimeError):
            return {"ok": False, "error": "source_facts_unavailable"}

    def _query(self, repo: str | Path, spec: dict, scope: str) -> dict:
        if (not isinstance(spec, dict) or not isinstance(scope, str) or len(scope) > 256
                or not isinstance(repo, (str, Path)) or len(str(repo)) > 2048):
            raise ScanError("invalid_request")
        action = spec.get("action", "live")
        top = spec.get("top", 0)
        if (not isinstance(action, str) or action not in _MODES
                or spec.keys() - _COMMON - _MODES[action]
                or type(top) is not int or not 0 <= top <= 5):
            raise ScanError("invalid_request")
        root = Path(repo)
        if not root.is_absolute() or ".." in root.parts:
            raise ScanError("absolute_repo_required")
        key = str(root)
        token = spec.get("snapshot_id")
        if action != "live" and (not isinstance(token, str) or len(token) != 32):
            raise ScanError("snapshot_unavailable")
        base = self._load(key, scope, token) if action != "live" else None
        if action == "pinned":
            facts = base.facts
            if "select" in spec:
                facts = _select(facts, spec["select"])
            return self._result(token, base, action, facts, top, checked=0, analyzed=0)

        terms = base.literals if base else validate_literals(spec.get("literals", []))
        old = base.facts if base else {}
        removed: set[str] = set()
        if action == "derive":
            names = validate_paths(spec.get("update", []), empty=True)
            removed = set(validate_paths(spec.get("remove", []), empty=True))
            if (not names and not removed) or removed.intersection(names) or not removed.issubset(old):
                raise ScanError("invalid_delta")
            manifest = dict.fromkeys(p for p in old if p not in removed)
            manifest.update(dict.fromkeys(names))
            validate_paths(list(manifest))
        elif action == "refresh" and "paths" not in spec:
            names = tuple(old)
        else:
            names = validate_paths(spec.get("paths"))

        def collect():
            if root.resolve(strict=True) != root or not root.is_dir():
                raise ScanError("invalid_root")
            observed, reused = measure(root, names, terms, old)
            if action == "derive":
                facts = {p: f for p, f in old.items() if p not in removed}
                facts.update(observed)
            else:
                facts = observed
            if sum(f.size for f in facts.values()) > MAX_TOTAL_BYTES:
                raise ScanError("manifest_too_large")
            now = self._clock()
            derived = action == "derive"
            frame = _Frame(key, scope, base.created if derived else now,
                           base.deadline if derived else now + _TTL, terms, facts,
                           _revision(facts, terms), derived, _summarize(facts, terms, 0))
            token = self._publish(frame)
            out = self._result(token, frame, action, facts, top,
                               checked=len(names), analyzed=len(names) - reused)
            if base:
                out["changes"] = _changes(old, facts)
            return out

        from ..platform.batch_scheduler import shared_scheduler
        return shared_scheduler().run_local(root, ["source_facts", action], collect)

    def _result(self, token, frame, action, facts, top, *, checked, analyzed):
        now = self._clock()
        if now >= frame.deadline:
            raise ScanError("snapshot_unavailable")
        if top or facts is not frame.facts:
            summary = _summarize(facts, frame.literals, top)
        else:
            summary = dict(frame.totals)
            summary["literal_counts"] = dict(summary["literal_counts"])
        return {
            "ok": True, "action": action,
            "source": {"live": "disk", "refresh": "disk",
                       "derive": "delta", "pinned": "snapshot"}[action],
            "disk_checked": checked, "analyzed": analyzed,
            "base_age_ms": round(1000 * (now - frame.created), 3),
            "expires_in_ms": int(1000 * (frame.deadline - now)),
            "snapshot_id": token, "snapshot_revision": frame.revision,
            "derived": frame.derived,
            "summary": summary,
        }
