"""Explicit SQLite maintenance and an in-memory NXLR/ENDO ABI view.

No scans, writable connections, or ring access occur at import time.
"""
from __future__ import annotations

from binascii import crc_hqx
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
import stat
import struct
from typing import Any


_ENDO = struct.Struct("<4sHH6f")
_ENDO_OFFSET = 32
_HEADER_BYTES = 64
_DB_SUFFIXES = {".db", ".sqlite", ".sqlite3"}


def crc16_ccitt_false(data: bytes | bytearray | memoryview) -> int:
    return crc_hqx(data, 0xFFFF)


@dataclass(frozen=True, slots=True)
class SynapseL0Header:
    """The reserved ENDO half of a v1 NIXL header, never a ring writer."""

    seq: int
    hormones: tuple[float, float, float, float, float, float]

    @staticmethod
    def _check_nxlr(raw: bytes) -> None:
        if len(raw) < _HEADER_BYTES or raw[:8] != b"NXLR\x01\x00\x00\x00":
            raise ValueError("expected a v1 NXLR header")

    @classmethod
    def from_ring_bytes(cls, raw: bytes) -> SynapseL0Header:
        cls._check_nxlr(raw)
        block = raw[_ENDO_OFFSET:_HEADER_BYTES]
        magic, seq, stored_crc, *values = _ENDO.unpack(block)
        if magic != b"ENDO" or crc16_ccitt_false(block[:6] + block[8:]) != stored_crc:
            raise ValueError("invalid ENDO magic or CRC")
        return cls(seq, tuple(values))

    def with_endo(self, raw: bytes) -> bytes:
        """Return a copy with only bytes 32..63 replaced."""
        self._check_nxlr(raw)
        block = _ENDO.pack(b"ENDO", self.seq, 0, *self.hormones)
        crc = crc16_ccitt_false(block[:6] + block[8:])
        return raw[:_ENDO_OFFSET] + block[:6] + struct.pack("<H", crc) + block[8:] + raw[_HEADER_BYTES:]


def _safe_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("linked paths are not scanned")
    return info


def _persistent_journal_family(path: Path) -> str:
    # SQLite persists the WAL/rollback family, not transient rollback modes such
    # as TRUNCATE, PERSIST or MEMORY. Read the file header without SQLite/WAL opens.
    with path.open("rb") as stream:
        header = stream.read(20)
    if header[:16] != b"SQLite format 3\0":
        return "unknown"
    return {b"\x02\x02": "wal", b"\x01\x01": "rollback"}.get(header[18:20], "unknown")


def _walk_files(
    roots: Iterable[Path], excluded: set[Path], state: dict[str, Any], limit: int
) -> Iterator[tuple[Path, int]]:
    seen: set[Path] = set()
    # Use scandir iterators so the budget bounds the entries read, even for wide directories.
    def visit(path: Path) -> Iterator[tuple[Path, int]]:
        if path in excluded or path in seen:
            return
        if state["entries_scanned"] >= limit:
            state["truncated"] = True
            return
        seen.add(path)
        state["entries_scanned"] += 1
        try:
            info = _safe_stat(path)
            if stat.S_ISREG(info.st_mode):
                yield path, info.st_size
            elif stat.S_ISDIR(info.st_mode):
                with os.scandir(path) as entries:
                    for entry in entries:
                        yield from visit(Path(entry.path))
                        if state["truncated"]:
                            break
        except OSError:
            state["paths_skipped"] += 1

    for root in roots:
        yield from visit(root)
        if state["truncated"]:
            break


def audit_sqlite_sprawl(
    roots: Iterable[Path | str], *, staging_roots: Iterable[Path | str] = (),
    top: int = 10, fat_wal_bytes: int = 16 * 1024 * 1024, max_entries: int = 30_000,
    include_paths: bool = False,
) -> dict[str, Any]:
    """Inventory explicit roots without opening SQLite or writing anything.

    Staging bytes are reported separately as logical sizes, not reclaimable blocks.
    The caller, not a name heuristic, identifies potential staging directories.
    """
    scan_roots = tuple(Path(os.path.abspath(p)) for p in roots)
    stages = tuple(dict.fromkeys(Path(os.path.abspath(p)) for p in staging_roots))
    max_entries = max(1, min(100_000, int(max_entries)))
    top = max(0, min(50, int(top)))
    db_count = db_bytes = wal_bytes = fat_wals = 0
    leaders: list[dict[str, Any]] = []
    modes: Counter[str] = Counter()
    scan: dict[str, Any] = {"entries_scanned": 0, "paths_skipped": 0, "truncated": False}
    for path, size in _walk_files(scan_roots, set(stages), scan, max_entries):
        if path.suffix.lower() not in _DB_SUFFIXES:
            continue
        try:
            mode = _persistent_journal_family(path)
        except OSError:
            scan["paths_skipped"] += 1
            continue
        if mode == "unknown":
            continue
        sidecar_size = 0
        try:
            wal = _safe_stat(path.with_name(path.name + "-wal"))
            if stat.S_ISREG(wal.st_mode):
                sidecar_size = wal.st_size
        except FileNotFoundError:
            pass
        except OSError:
            scan["paths_skipped"] += 1
        db_count += 1
        db_bytes += size
        wal_bytes += sidecar_size
        fat_wals += int(sidecar_size > 0 and sidecar_size >= fat_wal_bytes)
        modes[mode] += 1
        if top:
            row = {"db_bytes": size, "wal_bytes": sidecar_size, "journal_family": mode}
            if include_paths:
                row["path"] = str(path)
            leaders.append(row)
            leaders.sort(key=lambda item: item["db_bytes"] + item["wal_bytes"], reverse=True)
            del leaders[top:]
    stage_scan: dict[str, Any] = {"entries_scanned": 0, "paths_skipped": 0, "truncated": False}
    staging_bytes = sum(size for _, size in _walk_files(stages, set(), stage_scan, max_entries))
    return {
        "db_count": db_count, "db_bytes": db_bytes, "wal_bytes": wal_bytes,
        "journal_families": dict(modes), "fat_wals": fat_wals, "top_dbs": leaders,
        "potential_staging_roots": len(stages), "staging_bytes": staging_bytes,
        "db_scan": scan, "staging_scan": stage_scan,
    }


def safe_wal_checkpoint(
    db_paths: Iterable[Path | str], *, dry_run: bool = True, timeout_s: float = 0.25,
) -> list[dict[str, Any]]:
    """Plan or perform bounded-busy-timeout TRUNCATE on already existing WAL DBs.

    Apply is for explicitly selected, backed-up stores under operator maintenance.
    A busy reader/writer is reported, not terminated or forcibly unlocked.
    """
    timeout = min(2.0, max(0.01, float(timeout_s)))
    results: list[dict[str, Any]] = []
    for db in db_paths:
        path = Path(db)
        result: dict[str, Any] = {"path": str(path), "dry_run": dry_run, "ok": False}
        try:
            if not stat.S_ISREG(_safe_stat(path).st_mode):
                raise OSError("not a regular SQLite file")
            family = _persistent_journal_family(path)
            result["journal_family"] = family
            if family != "wal":
                result.update(ok=family == "rollback", status="not_wal" if family == "rollback" else "unknown_format")
            elif dry_run:
                result.update(ok=True, status="would_checkpoint")
            else:
                with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=timeout)) as conn:
                    if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                        raise sqlite3.DatabaseError("pre-check failed")
                    busy, log, checkpointed = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    integrity = conn.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
                    result.update(
                        ok=not busy and log >= 0 and integrity,
                        status="busy" if busy else "checkpointed" if log >= 0 and integrity else "not_verified",
                        log_frames=log, checkpointed_frames=checkpointed, integrity="ok" if integrity else "failed",
                    )
        except (OSError, sqlite3.Error) as exc:
            result.update(status="unavailable", error=type(exc).__name__)
        results.append(result)
    return results
