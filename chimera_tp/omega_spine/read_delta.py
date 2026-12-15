"""Compressed read history shared by native post-read hooks and MCP.

Importing this module does not initialize search, prewarming or diff machinery.
The first edit that can benefit from a diff loads difflib on demand.
"""

from __future__ import annotations

import collections
import os
import threading
import time
import zlib
from pathlib import Path
from typing import Any

# Try native LZ4 for ultra-fast snapshot compression, fall back cleanly to zlib level 1.
try:
    from ..native import lz4_compress as _lz4_c, lz4_decompress as _lz4_d
    _HAS_LZ4 = True
except Exception:
    _lz4_c = None
    _lz4_d = None
    _HAS_LZ4 = False


def _snap_compress(data: bytes) -> tuple[bytes, str]:
    if _HAS_LZ4 and _lz4_c is not None:
        try:
            return _lz4_c(data), "lz4"
        except Exception:
            pass
    return zlib.compress(data, level=1), "zlib1"


def _snap_decompress(comp: bytes, codec: str, orig_len: int) -> bytes:
    if codec == "lz4" and _HAS_LZ4 and _lz4_d is not None:
        try:
            return _lz4_d(comp)
        except TypeError:
            return _lz4_d(comp, orig_len)
    return zlib.decompress(comp)


def norm_win_key(path: str | Path) -> str:
    """Case-insensitive canonical Windows path key (kills `e:\\` vs `E:\\` cache misses)."""
    try:
        p = os.path.abspath(str(path))
    except Exception:
        p = str(path)
    p = os.path.normcase(os.path.normpath(p)).replace("\\", "/")
    return p


# ---------------------------------------------------------------------------
# 1. Diff-Delta Read Engine
# ---------------------------------------------------------------------------

class DiffDeltaReadEngine:
    """Bounded compressed snapshot LRU returning compact unified diffs after small edits."""

    def __init__(
        self,
        *,
        max_sessions: int = 32,
        max_files_total: int = 96,
        max_file_bytes: int = 512 * 1024,
        max_compressed_bytes: int = 2 * 1024 * 1024,
        max_delta_ratio: float = 0.42,
        min_slice_bytes: int = 1200,
    ) -> None:
        self._lock = threading.Lock()
        self._max_sessions = max(4, int(max_sessions))
        self._max_files_total = max(16, int(max_files_total))
        self._max_file_bytes = max(32768, int(max_file_bytes))
        self._max_compressed_bytes = max(0, int(max_compressed_bytes))
        self._compressed_bytes = 0
        self._max_delta_ratio = float(max_delta_ratio)
        self._min_slice_bytes = int(min_slice_bytes)
        # cid -> OrderedDict[norm_key, dict]
        self._snaps: collections.OrderedDict[str, collections.OrderedDict[str, dict[str, Any]]] = collections.OrderedDict()
        self._stats = {
            "snapshots_stored": 0,
            "delta_hits": 0,
            "unchanged_hits": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "bytes_saved": 0,
        }

    def _evict_if_needed_locked(self) -> None:
        while len(self._snaps) > self._max_sessions:
            _, retired = self._snaps.popitem(last=False)
            self._compressed_bytes -= sum(len(record["comp"]) for record in retired.values())
        total = sum(len(fm) for fm in self._snaps.values())
        while self._snaps and (total > self._max_files_total or self._compressed_bytes > self._max_compressed_bytes):
            oldest_cid, fmap = next(iter(self._snaps.items()))
            if fmap:
                _, retired_record = fmap.popitem(last=False)
                self._compressed_bytes -= len(retired_record["comp"])
                total -= 1
            if not fmap:
                self._snaps.pop(oldest_cid, None)

    def record_snapshot(
        self,
        cid: str,
        path: str | Path,
        *,
        text: str,
        start_line: int,
        end_line: int,
        mtime_ns: int = 0,
        size: int = 0,
    ) -> bool:
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in ("default", "mcp", "mcp-client"):
            return False
        raw = text.encode("utf-8", errors="replace")
        key = norm_win_key(path)
        comp, codec = _snap_compress(raw) if 0 < len(raw) <= self._max_file_bytes else (b"", "")
        with self._lock:
            fmap = self._snaps.get(cid_s)
            if fmap is not None:
                prior = fmap.pop(key, None)
                if prior is not None:
                    self._compressed_bytes -= len(prior["comp"])
            if not comp or len(comp) > self._max_compressed_bytes:
                if fmap is not None and not fmap:
                    self._snaps.pop(cid_s)
                return False
            if fmap is None:
                fmap = collections.OrderedDict()
                self._snaps[cid_s] = fmap
            else:
                self._snaps.move_to_end(cid_s)
            fmap[key] = {
                "comp": comp,
                "codec": codec,
                "orig_len": len(raw),
                "start_line": int(start_line),
                "end_line": int(end_line),
                "mtime_ns": int(mtime_ns),
                "size": int(size),
                "ts": time.monotonic(),
            }
            self._compressed_bytes += len(comp)
            self._stats["snapshots_stored"] += 1
            self._evict_if_needed_locked()
        return True

    def compute_delta(
        self,
        cid: str,
        path: str | Path,
        *,
        new_text: str,
        start_line: int,
        end_line: int,
        rel_path: str = "",
        mtime_ns: int = 0,
        size: int = 0,
        context_lines: int = 2,
        refresh: bool = True,
    ) -> dict[str, Any] | None:
        """Return compact diff-delta dict if `new_text` overlaps prior snapshot and diff < ratio."""
        cid_s = str(cid or "").strip()
        if not cid_s or cid_s in ("default", "mcp", "mcp-client"):
            return None
        new_bytes = len(new_text.encode("utf-8", errors="replace"))
        if not self._min_slice_bytes <= new_bytes <= self._max_file_bytes:
            return None
        key = norm_win_key(path)
        with self._lock:
            fmap = self._snaps.get(cid_s)
            if not fmap or key not in fmap:
                return None
            rec = fmap[key]
            # Must cover same/subsumed range so the agent truly has baseline lines in context.
            old_s = int(rec["start_line"])
            old_e = int(rec["end_line"])
            if not old_s <= start_line <= old_e or not start_line <= end_line <= old_e + 60:
                return None
            comp = rec["comp"]
            codec = rec["codec"]
            orig_len = rec["orig_len"]

        try:
            old_text = _snap_decompress(comp, codec, orig_len).decode("utf-8", errors="replace")
        except Exception:
            return None

        # A file_slice joins logical lines with LF. Keep Unicode line separators
        # within a source line and distinguish a trailing blank line from the
        # optional final line terminator used by direct callers.
        def lines(text, count):
            rows = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if len(rows) == count + 1 and rows[-1] == "":
                rows.pop()
            return rows if len(rows) == count else None

        old_all = lines(old_text, old_e - old_s + 1)
        new_all = lines(new_text, end_line - start_line + 1)
        if old_all is None or new_all is None:
            return None
        offset_s = start_line - old_s
        old_slice = old_all[offset_s : offset_s + len(new_all)]
        if old_slice == new_all:
            stub = (
                f"[CHIMERA DELTA-READ UNCHANGED -100% | {rel_path or key} L{start_line}-{end_line} "
                f"matches prior context exactly; pass force=true for full text]"
            )
            stub_b = len(stub.encode("utf-8"))
            with self._lock:
                self._stats["unchanged_hits"] += 1
                self._stats["bytes_before"] += new_bytes
                self._stats["bytes_after"] += stub_b
                self._stats["bytes_saved"] += max(0, new_bytes - stub_b)
            return {
                "delta_mode": "unchanged",
                "raw_bytes": new_bytes,
                "delta_bytes": stub_b,
                "saved_pct": round((1.0 - stub_b / max(1, new_bytes)) * 100.0, 2),
                "content": stub,
                "hunks": 0,
            }

        import difflib

        diff_lines = list(
            difflib.unified_diff(
                old_slice,
                new_all,
                fromfile=f"prev:{rel_path or Path(key).name}@L{start_line}",
                tofile=f"curr:{rel_path or Path(key).name}@L{start_line}",
                n=context_lines,
                lineterm="",
            )
        )
        hunk_count = sum(1 for ln in diff_lines if ln.startswith("@@ "))
        diff_body = "\n".join(diff_lines)
        header = (
            f"[CHIMERA DELTA-READ | {rel_path or key} L{start_line}-{end_line} "
            f"hunks={hunk_count} raw={new_bytes}B -> delta={len(diff_body)}B | all other lines unchanged]"
        )
        combined = f"{header}\n{diff_body}"
        delta_bytes = len(combined.encode("utf-8"))
        if delta_bytes >= int(new_bytes * self._max_delta_ratio):
            return None

        # MCP previews are committed by the caller only after final wire shaping.
        if refresh:
            self.record_snapshot(
                cid_s,
                path,
                text=new_text,
                start_line=start_line,
                end_line=end_line,
                mtime_ns=mtime_ns,
                size=size,
            )
        saved_pct = round((1.0 - delta_bytes / max(1, new_bytes)) * 100.0, 2)
        with self._lock:
            self._stats["delta_hits"] += 1
            self._stats["bytes_before"] += new_bytes
            self._stats["bytes_after"] += delta_bytes
            self._stats["bytes_saved"] += max(0, new_bytes - delta_bytes)
        return {
            "delta_mode": "unified_diff",
            "raw_bytes": new_bytes,
            "delta_bytes": delta_bytes,
            "saved_pct": saved_pct,
            "hunks": hunk_count,
            "content": combined,
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._stats,
                "active_sessions": len(self._snaps),
                "compressed_bytes": self._compressed_bytes,
                "max_compressed_bytes": self._max_compressed_bytes,
                "tracked_files": sum(len(fm) for fm in self._snaps.values()),
            }


# Module import is serialized, including concurrent first reads. Standalone
# HyperRetrievalCore instances still own their own isolated histories.
shared_delta = DiffDeltaReadEngine()
