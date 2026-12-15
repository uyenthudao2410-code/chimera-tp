"""Share woken file and symbol results without instantiating agent hooks."""
from __future__ import annotations

import collections
import os
from pathlib import Path
import threading
import time
from typing import Any


def _norm_repo_str(repo: str | Path) -> str:
    s = str(repo or "").strip()
    if not s:
        return ""
    try:
        return str(Path(s).expanduser().resolve()).replace("\\", "/")
    except OSError:
        return s.replace("\\", "/")


def _norm_repo_key(repo: str | Path) -> str:
    n = _norm_repo_str(repo).rstrip("/")
    return n.lower() if os.name == "nt" else n


class SpeculativeCache:
    """Bounded thread-safe LRU cache (default max 64 entries, TTL 45s) for EAGLE pre-warmed bundles/whispers."""

    def __init__(self, *, max_entries: int = 64, ttl_s: float = 45.0) -> None:
        self.max_entries = max(4, int(max_entries))
        self.ttl_s = max(1.0, float(ttl_s))
        self._lock = threading.Lock()
        self._entries: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._stats = {
            "prefetches": 0,
            "hits": 0,
            "misses": 0,
            "evictions": 0,
            "invalidations": 0,
        }

    @staticmethod
    def make_file_key(repo: str | Path, rel_path: str) -> str:
        return SpeculativeCache._file_key_for_normalized_repo(_norm_repo_str(repo), rel_path)

    @staticmethod
    def _file_key_for_normalized_repo(repo: str, rel_path: str) -> str:
        repo = repo.rstrip("/")
        rel = str(rel_path or "").strip().replace("\\", "/").lstrip("./")
        if os.name == "nt":
            repo = repo.lower()
            rel = rel.lower()
        return f"file::{repo}::{rel}"

    @staticmethod
    def make_symbol_key(repo: str | Path, symbol: str) -> str:
        return f"sym::{_norm_repo_key(repo)}::{str(symbol or '').strip()}"

    def put(self, key: str, value: dict[str, Any], *, ttl_s: float | None = None) -> None:
        now = time.monotonic()
        ttl = self.ttl_s if ttl_s is None else max(1.0, float(ttl_s))
        with self._lock:
            self._entries[key] = {
                "value": dict(value),
                "stored_at": now,
                "expires_at": now + ttl,
            }
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
                self._stats["evictions"] += 1

    def get(self, key: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            ent = self._entries.get(key)
            if ent is None:
                self._stats["misses"] += 1
                return None
            if float(ent.get("expires_at", 0.0)) <= now:
                self._entries.pop(key, None)
                self._stats["misses"] += 1
                return None
            self._entries.move_to_end(key)
            self._stats["hits"] += 1
            return dict(ent["value"])

    def invalidate_file(self, repo: str | Path, rel_path: str) -> bool:
        key = self.make_file_key(repo, rel_path)
        with self._lock:
            removed = self._entries.pop(key, None) is not None
            if removed:
                self._stats["invalidations"] += 1
            return removed

    def record_prefetch(self, count: int = 1) -> None:
        with self._lock:
            self._stats["prefetches"] += max(0, int(count))

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, v in self._entries.items() if float(v.get("expires_at", 0.0)) <= now]
            for k in expired:
                self._entries.pop(k, None)
            hits = self._stats["hits"]
            misses = self._stats["misses"]
            total = hits + misses
            return {
                "ok": True,
                "entries": len(self._entries),
                "max_entries": self.max_entries,
                "ttl_s": self.ttl_s,
                "prefetches": self._stats["prefetches"],
                "hits": hits,
                "misses": misses,
                "evictions": self._stats["evictions"],
                "invalidations": self._stats["invalidations"],
                "hit_rate_pct": round((hits / total) * 100.0, 2) if total else 0.0,
            }
