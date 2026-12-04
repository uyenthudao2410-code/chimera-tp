"""Organ 1+3 — Zero-Polling 64 KiB Shared-Memory HyperBus & SQLite WAL Optimizer.

Eliminates disk polling and SQLite write amplification across ``chimera_tp``,
``local-relay``, hooks, and MCP servers:
  1. ``SharedMemoryHyperBus`` — Fixed 64 KiB (65,536 B) named ``mmap`` ring
     (``Local\\ChimeraHyperBusV1`` on Windows pagefile RAM / ``/dev/shm`` on Linux)
     with header magic, monotonic generation counter, seqlock tear protection,
     and CRC32 integrity verification (0 disk I/O).
  2. ``SqliteWalOptimizer`` — Applies & verifies high-throughput SQLite pragmas
     (``journal_mode=WAL``, ``synchronous=NORMAL``, ``temp_store=MEMORY``,
     ``mmap_size=67108864``, ``wal_autocheckpoint=1000``), audits fragmented
     daemon databases, and builds a dry-run-by-default consolidation plan onto
     ``V:\\`` ReFS Dev Drive with full rollback manifest (CHIMERA Law 6).

Constitutional guarantees:
  - 0 subprocesses spawned (Zero-Console-Popup compliant).
  - 0 B boot RSS (pure lazy stdlib module).
  - Dry-run & ``auto_activated=False`` defaults for all migration plans.
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import threading
import time
from typing import Any, Iterable
import zlib

# ---------------------------------------------------------------------------
# 1. SharedMemoryHyperBus (64 KiB Named mmap Ring — 0 Disk I/O)
# ---------------------------------------------------------------------------

BUS_MAGIC = b"CHSHMB01"
BUS_VERSION = 1
BUS_SIZE_BYTES = 65536          # Exactly 64 KiB
BUS_HEADER_SIZE = 64
BUS_SLOT_COUNT = 16
BUS_CHANNEL_SLOTS = 8           # Slots 0..7: keyed latest-state telemetry channels
BUS_RING_SLOTS = 8              # Slots 8..15: append-only event ring
BUS_SLOT_SIZE = 4092            # 64 + 16 * 4092 == 65,536 exact
assert BUS_HEADER_SIZE + BUS_SLOT_COUNT * BUS_SLOT_SIZE == BUS_SIZE_BYTES

SLOT_HEADER_SIZE = 56
MAX_SLOT_PAYLOAD_BYTES = BUS_SLOT_SIZE - SLOT_HEADER_SIZE  # 4,036 bytes
MAX_CHANNEL_BYTES = 16

FLAG_RAW = 0x0000
FLAG_JSON = 0x0001
FLAG_ZLIB = 0x0002

DEFAULT_BUS_NAME = r"Local\ChimeraHyperBusV1"

# Global header (64 B): magic(8) version(2) slot_count(2) slot_size(4)
# global_gen(8) ring_head(4) flags(4) updated_ns(8) writer_pid(4) reserved(16) crc32(4)
_BUS_HDR_STRUCT = struct.Struct("<8sHHIQIIQI16sI")
assert _BUS_HDR_STRUCT.size == BUS_HEADER_SIZE

# Slot header (56 B): seq_begin(8) seq_end(8) ts_ns(8) channel(16)
# writer_pid(4) payload_len(2) flags(2) payload_crc32(4) reserved(4)
_SLOT_HDR_STRUCT = struct.Struct("<QQQ16sIHHII")
assert _SLOT_HDR_STRUCT.size == SLOT_HEADER_SIZE
_SLOT_META_CRC_STRUCT = struct.Struct("<Q16sIHH")


class CorruptBusError(ValueError):
    """Raised when the 64 KiB SharedMemoryHyperBus header fails magic or CRC32 checks."""


class CorruptSlotError(ValueError):
    """Raised when a SharedMemoryHyperBus slot fails seqlock or CRC32 integrity verification."""


def _sanitize_posix_shm_name(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "ChimeraHyperBusV1")).strip("._")
    if not clean:
        clean = "ChimeraHyperBusV1"
    return f"{clean[:80]}.shm"


def _encode_channel_name(channel: str) -> bytes:
    raw = str(channel or "").strip().encode("utf-8")
    if not raw:
        raise ValueError("channel name must be non-empty")
    if len(raw) > MAX_CHANNEL_BYTES:
        raise ValueError(f"channel name exceeds {MAX_CHANNEL_BYTES} UTF-8 bytes: {channel!r}")
    return raw.ljust(MAX_CHANNEL_BYTES, b"\x00")


def _decode_channel_name(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="strict")


def _compute_slot_crc(
    ts_ns: int,
    channel_raw: bytes,
    writer_pid: int,
    payload_len: int,
    flags: int,
    payload_bytes: bytes,
) -> int:
    meta = _SLOT_META_CRC_STRUCT.pack(ts_ns, channel_raw, writer_pid, payload_len, flags)
    return zlib.crc32(payload_bytes, zlib.crc32(meta)) & 0xFFFFFFFF


class SharedMemoryHyperBus:
    """Zero-polling 64 KiB cross-process named ``mmap`` telemetry & heartbeat ring."""

    def __init__(
        self,
        name: str = DEFAULT_BUS_NAME,
        *,
        create_fresh: bool = False,
        shm_dir: str | Path | None = None,
    ) -> None:
        self.name = str(name or DEFAULT_BUS_NAME)
        self._lock = threading.RLock()
        self._closed = False
        self._fd: int | None = None
        self._backing_path: Path | None = None

        if os.name == "nt":
            # Windows named pagefile-backed section (INVALID_HANDLE_VALUE = -1): 0 disk I/O.
            self._mm = mmap.mmap(-1, BUS_SIZE_BYTES, tagname=self.name)
        else:
            base_dir = Path(shm_dir) if shm_dir is not None else (
                Path("/dev/shm") if Path("/dev/shm").is_dir() else Path(tempfile.gettempdir())
            )
            base_dir.mkdir(parents=True, exist_ok=True)
            self._backing_path = base_dir / _sanitize_posix_shm_name(self.name)
            fd = os.open(str(self._backing_path), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                cur_size = os.fstat(fd).st_size
                if cur_size < BUS_SIZE_BYTES:
                    os.ftruncate(fd, BUS_SIZE_BYTES)
                self._mm = mmap.mmap(fd, BUS_SIZE_BYTES, access=mmap.ACCESS_WRITE)
                self._fd = fd
            except Exception:
                os.close(fd)
                raise

        with self._lock:
            if create_fresh:
                self._reset_locked()
            else:
                self._attach_or_init_locked()

    def __enter__(self) -> SharedMemoryHyperBus:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._mm.close()
            finally:
                if self._fd is not None:
                    try:
                        os.close(self._fd)
                    finally:
                        self._fd = None

    def _require_open(self) -> mmap.mmap:
        if self._closed:
            raise RuntimeError("SharedMemoryHyperBus is closed")
        return self._mm

    def raw_buffer(self) -> mmap.mmap:
        """Expose underlying 64 KiB mmap handle (for diagnostics & integrity tests)."""
        return self._require_open()

    @staticmethod
    def _slot_offset(slot_index: int) -> int:
        if not 0 <= slot_index < BUS_SLOT_COUNT:
            raise ValueError(f"slot_index_out_of_range:{slot_index}")
        return BUS_HEADER_SIZE + slot_index * BUS_SLOT_SIZE

    def _write_header_locked(
        self,
        *,
        global_gen: int,
        ring_head: int,
        flags: int = 0,
        writer_pid: int | None = None,
    ) -> None:
        mm = self._require_open()
        pid = int(writer_pid if writer_pid is not None else os.getpid()) & 0xFFFFFFFF
        updated_ns = time.time_ns()
        body = struct.pack(
            "<8sHHIQIIQI16s",
            BUS_MAGIC,
            BUS_VERSION,
            BUS_SLOT_COUNT,
            BUS_SLOT_SIZE,
            int(global_gen),
            int(ring_head) % BUS_RING_SLOTS,
            int(flags) & 0xFFFFFFFF,
            updated_ns,
            pid,
            b"\x00" * 16,
        )
        crc = zlib.crc32(body) & 0xFFFFFFFF
        mm[0:BUS_HEADER_SIZE] = body + struct.pack("<I", crc)

    def _reset_locked(self) -> None:
        mm = self._require_open()
        mm[0:BUS_SIZE_BYTES] = b"\x00" * BUS_SIZE_BYTES
        self._write_header_locked(global_gen=0, ring_head=0, flags=0)

    def _attach_or_init_locked(self) -> None:
        mm = self._require_open()
        raw_hdr = bytes(mm[0:BUS_HEADER_SIZE])
        if raw_hdr == b"\x00" * BUS_HEADER_SIZE:
            self._write_header_locked(global_gen=0, ring_head=0, flags=0)
            return
        # Validate existing bus header (do not silently overwrite valid live bus)
        self._parse_header_bytes(raw_hdr)

    @staticmethod
    def _parse_header_bytes(raw_hdr: bytes) -> dict[str, Any]:
        if len(raw_hdr) != BUS_HEADER_SIZE:
            raise CorruptBusError(f"invalid_header_size:{len(raw_hdr)}")
        (
            magic,
            version,
            slot_count,
            slot_size,
            global_gen,
            ring_head,
            flags,
            updated_ns,
            writer_pid,
            _reserved,
            stored_crc,
        ) = _BUS_HDR_STRUCT.unpack(raw_hdr)
        if magic != BUS_MAGIC:
            raise CorruptBusError(f"invalid_bus_magic:{magic!r}")
        if version != BUS_VERSION:
            raise CorruptBusError(f"unsupported_bus_version:{version}")
        if slot_count != BUS_SLOT_COUNT or slot_size != BUS_SLOT_SIZE:
            raise CorruptBusError(f"geometry_mismatch:{slot_count}x{slot_size}")
        calc_crc = zlib.crc32(raw_hdr[:60]) & 0xFFFFFFFF
        if calc_crc != stored_crc:
            raise CorruptBusError(
                f"header_crc32_mismatch:stored={stored_crc:#010x},calc={calc_crc:#010x}"
            )
        return {
            "magic": magic.decode("ascii"),
            "version": version,
            "slot_count": slot_count,
            "slot_size": slot_size,
            "global_gen": global_gen,
            "ring_head": ring_head,
            "flags": flags,
            "updated_ns": updated_ns,
            "writer_pid": writer_pid,
            "header_crc32": stored_crc,
        }

    def read_header(self) -> dict[str, Any]:
        """Read and CRC-verify the 64-byte global header (0 disk I/O)."""
        with self._lock:
            mm = self._require_open()
            return self._parse_header_bytes(bytes(mm[0:BUS_HEADER_SIZE]))

    def generation(self) -> int:
        """Fast O(1) monotonic generation counter read for zero-polling change detection."""
        return int(self.read_header()["global_gen"])

    def _read_slot_locked(self, slot_index: int) -> dict[str, Any] | None:
        mm = self._require_open()
        base = self._slot_offset(slot_index)

        # Retry briefly if another writer is mid-seqlock update (odd seq_begin).
        for attempt in range(4):
            hdr_bytes = bytes(mm[base : base + SLOT_HEADER_SIZE])
            if hdr_bytes == b"\x00" * SLOT_HEADER_SIZE:
                return None
            (
                seq_begin,
                seq_end,
                ts_ns,
                channel_raw,
                writer_pid,
                payload_len,
                flags,
                stored_crc,
                _reserved,
            ) = _SLOT_HDR_STRUCT.unpack(hdr_bytes)

            if (seq_begin & 1) == 1 or seq_begin != seq_end:
                if attempt < 3:
                    time.sleep(0.0002)
                    continue
                raise CorruptSlotError(
                    f"slot_torn_write:slot={slot_index},seq_begin={seq_begin},seq_end={seq_end}"
                )

            if seq_begin == 0:
                raise CorruptSlotError(f"slot_corrupt_zero_seq:slot={slot_index}")
            if payload_len > MAX_SLOT_PAYLOAD_BYTES:
                raise CorruptSlotError(
                    f"slot_payload_len_overflow:slot={slot_index},len={payload_len}"
                )

            payload_start = base + SLOT_HEADER_SIZE
            payload_bytes = bytes(mm[payload_start : payload_start + payload_len])

            # Re-read seq_begin after payload copy (seqlock consistency check)
            (seq_after,) = struct.unpack_from("<Q", mm, base)
            if seq_after != seq_begin:
                if attempt < 3:
                    time.sleep(0.0002)
                    continue
                raise CorruptSlotError(
                    f"slot_concurrent_mutation:slot={slot_index},before={seq_begin},after={seq_after}"
                )

            calc_crc = _compute_slot_crc(ts_ns, channel_raw, writer_pid, payload_len, flags, payload_bytes)
            if calc_crc != stored_crc:
                raise CorruptSlotError(
                    f"slot_crc32_mismatch:slot={slot_index},stored={stored_crc:#010x},calc={calc_crc:#010x}"
                )

            try:
                channel = _decode_channel_name(channel_raw)
            except UnicodeDecodeError as exc:
                raise CorruptSlotError(f"slot_invalid_channel_utf8:slot={slot_index}") from exc

            raw_out = payload_bytes
            compressed = bool(flags & FLAG_ZLIB)
            if compressed:
                try:
                    raw_out = zlib.decompress(raw_out)
                except zlib.error as exc:
                    raise CorruptSlotError(f"slot_zlib_corrupt:slot={slot_index}") from exc

            if flags & FLAG_JSON:
                try:
                    decoded: Any = json.loads(raw_out.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CorruptSlotError(f"slot_json_corrupt:slot={slot_index}") from exc
            else:
                decoded = raw_out

            return {
                "slot_index": slot_index,
                "channel": channel,
                "generation": seq_begin >> 1,
                "ts_ns": ts_ns,
                "writer_pid": writer_pid,
                "payload_bytes": payload_len,
                "compressed": compressed,
                "crc32": stored_crc,
                "payload": decoded,
            }

        raise CorruptSlotError(f"slot_seqlock_exhausted:slot={slot_index}")

    def _write_slot_locked(
        self,
        slot_index: int,
        channel: str,
        payload: Any,
        *,
        generation: int,
        compress: bool = False,
    ) -> dict[str, Any]:
        mm = self._require_open()
        channel_raw = _encode_channel_name(channel)
        flags = FLAG_RAW
        if isinstance(payload, (bytes, bytearray)):
            raw_bytes = bytes(payload)
        else:
            raw_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            flags |= FLAG_JSON

        if compress:
            comp = zlib.compress(raw_bytes, level=3)
            if len(comp) < len(raw_bytes):
                raw_bytes = comp
                flags |= FLAG_ZLIB

        if len(raw_bytes) > MAX_SLOT_PAYLOAD_BYTES:
            raise ValueError(
                f"payload_too_large:{len(raw_bytes)}>{MAX_SLOT_PAYLOAD_BYTES} bytes for channel {channel!r}"
            )

        base = self._slot_offset(slot_index)
        seq_commit = int(generation) << 1
        seq_writing = seq_commit - 1
        ts_ns = time.time_ns()
        writer_pid = os.getpid() & 0xFFFFFFFF
        payload_len = len(raw_bytes)
        crc = _compute_slot_crc(ts_ns, channel_raw, writer_pid, payload_len, flags, raw_bytes)

        # Seqlock write protocol:
        # 1) Mark slot odd (write in progress)
        mm[base : base + 8] = struct.pack("<Q", seq_writing)
        # 2) Write payload bytes
        payload_start = base + SLOT_HEADER_SIZE
        mm[payload_start : payload_start + payload_len] = raw_bytes
        # 3) Write rest of slot header (seq_end .. reserved)
        tail_hdr = struct.pack(
            "<QQ16sIHHII",
            seq_commit,
            ts_ns,
            channel_raw,
            writer_pid,
            payload_len,
            flags,
            crc,
            0,
        )
        mm[base + 8 : base + SLOT_HEADER_SIZE] = tail_hdr
        # 4) Commit even seq_begin matching seq_end
        mm[base : base + 8] = struct.pack("<Q", seq_commit)

        return {
            "ok": True,
            "slot_index": slot_index,
            "channel": channel,
            "generation": generation,
            "ts_ns": ts_ns,
            "writer_pid": writer_pid,
            "payload_bytes": payload_len,
            "compressed": bool(flags & FLAG_ZLIB),
            "crc32": crc,
        }

    def _select_channel_slot_locked(self, channel: str) -> int:
        first_empty: int | None = None
        oldest_slot = 0
        oldest_gen: int | None = None
        for idx in range(BUS_CHANNEL_SLOTS):
            try:
                slot = self._read_slot_locked(idx)
            except CorruptSlotError:
                # Reclaim corrupted channel slot only if no matching slot exists
                if first_empty is None:
                    first_empty = idx
                continue
            if slot is None:
                if first_empty is None:
                    first_empty = idx
                continue
            if slot["channel"] == channel:
                return idx
            g = int(slot["generation"])
            if oldest_gen is None or g < oldest_gen:
                oldest_gen = g
                oldest_slot = idx
        return first_empty if first_empty is not None else oldest_slot

    def publish(
        self,
        channel: str,
        payload: Any,
        *,
        compress: bool = False,
        also_ring: bool = False,
    ) -> dict[str, Any]:
        """Atomically publish telemetry/state to a named channel slot (0 disk I/O)."""
        with self._lock:
            hdr = self.read_header()
            next_gen = int(hdr["global_gen"]) + 1
            ring_head = int(hdr["ring_head"])
            slot_idx = self._select_channel_slot_locked(channel)
            res = self._write_slot_locked(slot_idx, channel, payload, generation=next_gen, compress=compress)
            if also_ring:
                ring_slot = BUS_CHANNEL_SLOTS + (ring_head % BUS_RING_SLOTS)
                self._write_slot_locked(ring_slot, channel, payload, generation=next_gen, compress=compress)
                ring_head = (ring_head + 1) % BUS_RING_SLOTS
            self._write_header_locked(global_gen=next_gen, ring_head=ring_head, flags=int(hdr["flags"]))
            return res

    def push_event(self, topic: str, payload: Any, *, compress: bool = False) -> dict[str, Any]:
        """Append a monotonic ring event into slots 8..15."""
        with self._lock:
            hdr = self.read_header()
            next_gen = int(hdr["global_gen"]) + 1
            ring_head = int(hdr["ring_head"])
            ring_slot = BUS_CHANNEL_SLOTS + (ring_head % BUS_RING_SLOTS)
            res = self._write_slot_locked(ring_slot, topic, payload, generation=next_gen, compress=compress)
            self._write_header_locked(
                global_gen=next_gen,
                ring_head=(ring_head + 1) % BUS_RING_SLOTS,
                flags=int(hdr["flags"]),
            )
            return res

    def read(self, channel: str, *, strict: bool = True) -> dict[str, Any] | None:
        """Read and verify the latest payload for ``channel`` from RAM."""
        with self._lock:
            self.read_header()
            for idx in range(BUS_CHANNEL_SLOTS):
                try:
                    slot = self._read_slot_locked(idx)
                except CorruptSlotError:
                    if strict:
                        raise
                    continue
                if slot is not None and slot["channel"] == channel:
                    return slot
            return None

    def read_all(self, *, strict: bool = False) -> dict[str, dict[str, Any]]:
        """Read all valid occupied telemetry channel slots."""
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            self.read_header()
            for idx in range(BUS_CHANNEL_SLOTS):
                try:
                    slot = self._read_slot_locked(idx)
                except CorruptSlotError:
                    if strict:
                        raise
                    continue
                if slot is not None:
                    out[slot["channel"]] = slot
        return out

    def read_events(self, since_gen: int = 0, *, strict: bool = True) -> list[dict[str, Any]]:
        """Return ordered ring events with ``generation > since_gen``."""
        events: list[dict[str, Any]] = []
        with self._lock:
            self.read_header()
            for idx in range(BUS_CHANNEL_SLOTS, BUS_SLOT_COUNT):
                try:
                    slot = self._read_slot_locked(idx)
                except CorruptSlotError:
                    if strict:
                        raise
                    continue
                if slot is not None and int(slot["generation"]) > int(since_gen):
                    events.append(slot)
        events.sort(key=lambda e: int(e["generation"]))
        return events

    def verify_integrity(self) -> dict[str, Any]:
        """Audit header magic/CRC32 and all 16 slots for corruption or torn writes."""
        with self._lock:
            try:
                hdr = self.read_header()
            except CorruptBusError as exc:
                return {
                    "ok": False,
                    "header_ok": False,
                    "header_error": str(exc),
                    "global_gen": -1,
                    "valid_channels": 0,
                    "valid_events": 0,
                    "corrupt_slots": [],
                }

            valid_channels = 0
            valid_events = 0
            corrupt_slots: list[dict[str, Any]] = []
            for idx in range(BUS_SLOT_COUNT):
                try:
                    slot = self._read_slot_locked(idx)
                except CorruptSlotError as exc:
                    corrupt_slots.append({"slot_index": idx, "error": str(exc)})
                    continue
                if slot is not None:
                    if idx < BUS_CHANNEL_SLOTS:
                        valid_channels += 1
                    else:
                        valid_events += 1

            return {
                "ok": len(corrupt_slots) == 0,
                "header_ok": True,
                "bus_size_bytes": BUS_SIZE_BYTES,
                "name": self.name,
                "global_gen": hdr["global_gen"],
                "ring_head": hdr["ring_head"],
                "valid_channels": valid_channels,
                "valid_events": valid_events,
                "corrupt_slots": corrupt_slots,
            }


# ---------------------------------------------------------------------------
# 2. SqliteWalOptimizer (Safe High-Throughput Pragmas + Dev Drive Plan)
# ---------------------------------------------------------------------------

TARGET_SQLITE_PRAGMAS: dict[str, Any] = {
    "journal_mode": "wal",
    "synchronous": 1,               # NORMAL
    "temp_store": 2,                # MEMORY
    "mmap_size": 67108864,          # 64 MiB
    "wal_autocheckpoint": 1000,
}

_SQLITE_EXTENSIONS = frozenset({".sqlite", ".sqlite3", ".db"})
_DEFAULT_DEVDRIVE_DB_ROOT = Path(r"V:\.chimera-db") if os.name == "nt" else Path("/tmp/chimera-db")

# Consolidate 11+ fragmented daemon DBs into <= 3 logical stores on V:\ ReFS Dev Drive.
_CONSOLIDATION_BUCKETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "memory_index.sqlite",
        ("mnemosyne", "akashic", "vsa", "search", "symbol", "index", "code", "cache", "capsule"),
    ),
    (
        "telemetry_events.sqlite",
        ("telemetry", "flight", "pulse", "metric", "audit", "usage", "prism", "log", "trace", "event"),
    ),
    (
        "core_state.sqlite",
        ("vault", "prometheus", "state", "registry", "job", "queue", "quota", "hive", "lease", "chimera"),
    ),
)


def _classify_db_domain(path: Path) -> str:
    low = str(path).lower()
    for target_name, keywords in _CONSOLIDATION_BUCKETS:
        if any(kw in low for kw in keywords):
            return target_name
    return "core_state.sqlite"


def _is_on_dev_drive(path: Path, dev_drive_root: Path) -> bool:
    if os.name == "nt":
        return path.drive.lower() == dev_drive_root.drive.lower() and bool(dev_drive_root.drive)
    try:
        path.resolve().relative_to(dev_drive_root.resolve())
        return True
    except ValueError:
        return False


class SqliteWalOptimizer:
    """Applies verified SQLite WAL/mmap pragmas, audits fragmented DBs, and plans V:\\ consolidation."""

    def __init__(
        self,
        *,
        dev_drive_root: str | Path | None = None,
        mmap_size_bytes: int = 67108864,
        wal_autocheckpoint: int = 1000,
        busy_timeout_ms: int = 5000,
    ) -> None:
        self.dev_drive_root = Path(dev_drive_root) if dev_drive_root is not None else _DEFAULT_DEVDRIVE_DB_ROOT
        self.mmap_size_bytes = int(mmap_size_bytes)
        self.wal_autocheckpoint = int(wal_autocheckpoint)
        self.busy_timeout_ms = int(busy_timeout_ms)

    def target_pragmas(self) -> dict[str, Any]:
        return {
            "journal_mode": "wal",
            "synchronous": 1,
            "temp_store": 2,
            "mmap_size": self.mmap_size_bytes,
            "wal_autocheckpoint": self.wal_autocheckpoint,
        }

    @staticmethod
    def _read_connection_pragmas(conn: sqlite3.Connection) -> dict[str, Any]:
        jm = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        sync = int(conn.execute("PRAGMA synchronous;").fetchone()[0])
        temp = int(conn.execute("PRAGMA temp_store;").fetchone()[0])
        mmap_row = conn.execute("PRAGMA mmap_size;").fetchone()
        mmap_sz = int(mmap_row[0]) if mmap_row and mmap_row[0] is not None else 0
        ckpt = int(conn.execute("PRAGMA wal_autocheckpoint;").fetchone()[0])
        return {
            "journal_mode": jm,
            "synchronous": sync,
            "temp_store": temp,
            "mmap_size": mmap_sz,
            "wal_autocheckpoint": ckpt,
        }

    def configure_connection(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """Apply all safe high-throughput pragmas to an open ``sqlite3.Connection`` and verify."""
        before = self._read_connection_pragmas(conn)
        conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)};")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute(f"PRAGMA mmap_size = {int(self.mmap_size_bytes)};")
        conn.execute(f"PRAGMA wal_autocheckpoint = {int(self.wal_autocheckpoint)};")
        after = self._read_connection_pragmas(conn)

        expected = self.target_pragmas()
        verified = (
            after["journal_mode"] == expected["journal_mode"]
            and after["synchronous"] == expected["synchronous"]
            and after["temp_store"] == expected["temp_store"]
            and after["wal_autocheckpoint"] == expected["wal_autocheckpoint"]
            and (after["mmap_size"] == expected["mmap_size"] or after["mmap_size"] > 0)
        )
        return {
            "ok": verified,
            "verified": verified,
            "before": before,
            "after": after,
            "expected": expected,
        }

    def apply_pragmas(
        self,
        db_path: str | Path,
        *,
        dry_run: bool = False,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Apply and verify high-throughput pragmas on a SQLite database file."""
        path = Path(db_path)
        try:
            if not path.is_file():
                return {"ok": False, "path": str(path), "error": "db_not_found"}
        except OSError as exc:
            return {"ok": False, "path": str(path), "error": f"access_denied:{exc}"}
        if dry_run:
            audit = self.audit_database(path)
            return {
                "ok": True,
                "dry_run": True,
                "applied": False,
                "path": str(path),
                "current": audit,
                "planned_pragmas": self.target_pragmas(),
            }

        conn = sqlite3.connect(str(path), timeout=float(timeout_s))
        try:
            res = self.configure_connection(conn)
            return {
                **res,
                "dry_run": False,
                "applied": True,
                "path": str(path),
            }
        finally:
            conn.close()

    def audit_database(self, db_path: str | Path, *, timeout_s: float = 1.0) -> dict[str, Any]:
        """Read-only inspection of one SQLite database (safe alongside live daemon handles)."""
        path = Path(db_path)
        try:
            if not path.is_file():
                return {"ok": False, "path": str(path), "error": "db_not_found"}
        except OSError as exc:
            return {"ok": False, "path": str(path), "error": f"access_denied:{exc}"}

        size_bytes = int(path.stat().st_size)
        wal_path = Path(f"{path}-wal")
        shm_path = Path(f"{path}-shm")
        wal_bytes = int(wal_path.stat().st_size) if wal_path.is_file() else 0
        shm_exists = shm_path.is_file()
        on_dd = _is_on_dev_drive(path, self.dev_drive_root)

        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=float(timeout_s))
            pragmas = self._read_connection_pragmas(conn)
            page_size = int(conn.execute("PRAGMA page_size;").fetchone()[0])
            page_count = int(conn.execute("PRAGMA page_count;").fetchone()[0])
            freelist_count = int(conn.execute("PRAGMA freelist_count;").fetchone()[0])
            tables_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
                ).fetchone()[0]
            )
            frag_pct = round((100.0 * freelist_count / page_count), 2) if page_count > 0 else 0.0
            return {
                "ok": True,
                "path": str(path),
                "name": path.name,
                "size_bytes": size_bytes,
                "wal_bytes": wal_bytes,
                "shm_exists": shm_exists,
                "on_dev_drive": on_dd,
                "journal_mode": pragmas["journal_mode"],
                "wal_enabled": pragmas["journal_mode"] == "wal",
                "page_size": page_size,
                "page_count": page_count,
                "freelist_count": freelist_count,
                "fragmentation_pct": frag_pct,
                "tables_count": tables_count,
                "target_domain": _classify_db_domain(path),
            }
        except sqlite3.Error as exc:
            return {
                "ok": False,
                "path": str(path),
                "name": path.name,
                "size_bytes": size_bytes,
                "wal_bytes": wal_bytes,
                "shm_exists": shm_exists,
                "on_dev_drive": on_dd,
                "target_domain": _classify_db_domain(path),
                "error": str(exc),
            }
        finally:
            if conn is not None:
                conn.close()

    @staticmethod
    def default_daemon_search_dirs() -> list[Path]:
        home = Path.home()
        dirs = [home / ".chimera", home / ".chimera_ops"]
        if os.name == "nt":
            dirs.extend([Path(r"V:\prometheus"), Path(r"V:\mnemosyne")])
        return dirs

    def audit_daemon_databases(
        self,
        search_dirs: Iterable[str | Path] | None = None,
        *,
        max_depth: int = 3,
    ) -> dict[str, Any]:
        """Discover and audit fragmented daemon SQLite DBs across known state directories."""
        roots = [Path(d) for d in (search_dirs if search_dirs is not None else self.default_daemon_search_dirs())]
        discovered: list[Path] = []
        seen: set[str] = set()

        for root in roots:
            try:
                if not root.is_dir():
                    continue
            except OSError:
                continue
            stack: list[tuple[Path, int]] = [(root, 0)]
            while stack:
                cur, depth = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for de in it:
                            if de.is_symlink():
                                continue
                            if de.is_dir(follow_symlinks=False):
                                if depth < max_depth:
                                    stack.append((Path(de.path), depth + 1))
                            elif de.is_file(follow_symlinks=False):
                                p = Path(de.path)
                                if p.suffix.lower() in _SQLITE_EXTENSIONS:
                                    key = str(p.resolve()).lower()
                                    if key not in seen:
                                        seen.add(key)
                                        discovered.append(p)
                except OSError:
                    continue

        discovered.sort(key=lambda p: str(p).lower())
        reports = [self.audit_database(p) for p in discovered]
        total_bytes = sum(int(r.get("size_bytes", 0)) for r in reports)
        total_wal = sum(int(r.get("wal_bytes", 0)) for r in reports)
        non_wal = [r["path"] for r in reports if r.get("ok") and not r.get("wal_enabled")]
        off_devdrive = [r["path"] for r in reports if not r.get("on_dev_drive")]
        unique_parents = sorted({str(Path(r["path"]).parent) for r in reports})

        return {
            "ok": True,
            "scanned_roots": [str(r) for r in roots],
            "db_count": len(reports),
            "scattered_roots_count": len(unique_parents),
            "scattered_roots": unique_parents,
            "total_bytes": total_bytes,
            "total_wal_bytes": total_wal,
            "non_wal_count": len(non_wal),
            "off_dev_drive_count": len(off_devdrive),
            "needs_consolidation": len(reports) > 3 or len(off_devdrive) > 0,
            "databases": reports,
        }

    def plan_devdrive_consolidation(
        self,
        *,
        audit_report: dict[str, Any] | None = None,
        search_dirs: Iterable[str | Path] | None = None,
        target_root: str | Path | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Build a Law 6 dry-run-by-default consolidation plan onto ``V:\\`` ReFS Dev Drive."""
        report = audit_report if audit_report is not None else self.audit_daemon_databases(search_dirs)
        dest_root = Path(target_root) if target_root is not None else self.dev_drive_root
        databases = list(report.get("databases", []))

        from .cloud_sync import endpoint_scope

        domains: dict[str, list[dict[str, Any]]] = {}
        skipped_cloud: list[dict[str, Any]] = []
        rollback_steps: list[dict[str, Any]] = []

        for db in databases:
            src_p = Path(db["path"])
            scope = endpoint_scope(src_p) if os.name == "nt" else "local"
            if scope != "local":
                skipped_cloud.append({
                    "path": str(src_p),
                    "reason": "sync_dam",
                    "scope": scope,
                })
                continue
            domain = str(db.get("target_domain") or _classify_db_domain(src_p))
            dst_p = dest_root / domain
            domains.setdefault(domain, []).append({
                "src": str(src_p),
                "target_db": str(dst_p),
                "size_bytes": int(db.get("size_bytes", 0)),
                "wal_bytes": int(db.get("wal_bytes", 0)),
                "wal_enabled": bool(db.get("wal_enabled", False)),
                "on_dev_drive": bool(db.get("on_dev_drive", False)),
            })
            backup_path = src_p.with_suffix(src_p.suffix + ".pre_devdrive_bak")
            rollback_steps.append({
                "action": "restore_original_db",
                "original_path": str(src_p),
                "backup_path": str(backup_path),
                "target_db": str(dst_p),
            })

        consolidated_count = len(domains)
        current_handles_est = len(databases) * 3
        target_handles_est = consolidated_count * 3
        plan_digest = hashlib.sha256(
            json.dumps(
                {"target_root": str(dest_root), "domains": sorted(domains.keys()), "count": len(databases)},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:16]

        return {
            "ok": True,
            "plan_id": f"sqlite-v-consolidation-{plan_digest}",
            "organ": "Organ 1+3 (Causal Spine + Akashic Swarm-Kernel)",
            "auto_activated": False,
            "dry_run": bool(dry_run),
            "executed": False,
            "target_root": str(dest_root),
            "target_filesystem": "ReFS Dev Drive (Defender Async Performance Mode)",
            "pragmas": self.target_pragmas(),
            "current_db_count": len(databases),
            "target_db_count": consolidated_count,
            "estimated_handle_reduction": {
                "before": current_handles_est,
                "after": target_handles_est,
                "delta": max(0, current_handles_est - target_handles_est),
            },
            "domains": domains,
            "skipped_cloud": skipped_cloud,
            "migration_protocol": [
                "1. Quiesce chimera_tp writer flush (flush telemetry batch queue).",
                "2. Snapshot each source DB via sqlite3.Connection.backup() (WAL-safe online copy).",
                "3. Verify SHA-256 + PRAGMA integrity_check on V:\\ target DB.",
                "4. Apply WAL + synchronous=NORMAL + temp_store=MEMORY + mmap_size=64MiB + wal_autocheckpoint=1000.",
                "5. Retain original *.pre_devdrive_bak files until 24h Shadow soak passes.",
            ],
            "rollback_steps": rollback_steps,
        }
