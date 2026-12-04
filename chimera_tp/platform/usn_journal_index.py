"""Organ 3+4 — NTFS Sequential $MFT / USN Journal Instant Indexer.

Pure Python stdlib + ``ctypes`` Win32 ``DeviceIoControl`` bindings for:
  - ``FSCTL_QUERY_USN_JOURNAL`` (``0x000900F4``)
  - ``FSCTL_ENUM_USN_DATA``     (``0x000900B3``)
  - ``FSCTL_READ_USN_JOURNAL``  (``0x000900BB``)

Parses real binary ``USN_RECORD_V2`` frames sequentially to replace random-IOPS
``SearchIndexer.exe`` crawls on HDD ``E:``. Automatically degrades without error
to zero-privilege ``ReadDirectoryChangesW`` / bounded sequential ``os.scandir``
delta snapshots when ``SE_MANAGE_VOLUME_NAME`` elevation is unavailable.

Constitutional guarantees (CHIMERA Laws 1, 6, 7):
  - 0 subprocesses spawned (Zero-Console-Popup compliant).
  - 0 B boot RSS (never eagerly imported by ``chimera_tp``).
  - Bounded in-RAM index (default hard ceiling ``<= 4 MiB``).
  - Sub-5 ms in-RAM prefix and substring queries.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import deque
import ctypes
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import struct
import threading
import time
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Win32 NTFS IOCTL & USN Constants (derived from winioctl.h CTL_CODE macro)
# ---------------------------------------------------------------------------

FSCTL_ENUM_USN_DATA = 0x000900B3       # CTL_CODE(9, 44, METHOD_NEITHER, FILE_ANY_ACCESS)
FSCTL_READ_USN_JOURNAL = 0x000900BB    # CTL_CODE(9, 46, METHOD_NEITHER, FILE_ANY_ACCESS)
FSCTL_QUERY_USN_JOURNAL = 0x000900F4   # CTL_CODE(9, 61, METHOD_BUFFERED, FILE_ANY_ACCESS)

GENERIC_READ = 0x80000000
FILE_LIST_DIRECTORY = 0x00000001
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OVERLAPPED = 0x40000000

FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

# Win32 error codes relevant to USN Journal / DeviceIoControl
ERROR_INVALID_FUNCTION = 1
ERROR_ACCESS_DENIED = 5
ERROR_NO_MORE_FILES = 18
ERROR_HANDLE_EOF = 38
ERROR_IO_PENDING = 997
ERROR_JOURNAL_DELETE_IN_PROGRESS = 1178
ERROR_JOURNAL_NOT_ACTIVE = 1179
ERROR_PRIVILEGE_NOT_HELD = 1314
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102

# USN_REASON_* bitmask constants (winioctl.h)
USN_REASON_DATA_OVERWRITE = 0x00000001
USN_REASON_DATA_EXTEND = 0x00000002
USN_REASON_DATA_TRUNCATION = 0x00000004
USN_REASON_FILE_CREATE = 0x00000100
USN_REASON_FILE_DELETE = 0x00000200
USN_REASON_RENAME_OLD_NAME = 0x00001000
USN_REASON_RENAME_NEW_NAME = 0x00002000
USN_REASON_BASIC_INFO_CHANGE = 0x00008000
USN_REASON_CLOSE = 0x80000000
USN_REASON_ALL_INTERESTING = (
    USN_REASON_FILE_CREATE
    | USN_REASON_FILE_DELETE
    | USN_REASON_RENAME_OLD_NAME
    | USN_REASON_RENAME_NEW_NAME
    | USN_REASON_DATA_OVERWRITE
    | USN_REASON_DATA_EXTEND
    | USN_REASON_DATA_TRUNCATION
    | USN_REASON_CLOSE
)

# ReadDirectoryChangesW notify filters & actions
FILE_NOTIFY_CHANGE_FILE_NAME = 0x00000001
FILE_NOTIFY_CHANGE_DIR_NAME = 0x00000002
FILE_NOTIFY_CHANGE_SIZE = 0x00000008
FILE_NOTIFY_CHANGE_LAST_WRITE = 0x00000010
FILE_NOTIFY_DEFAULT_FILTER = (
    FILE_NOTIFY_CHANGE_FILE_NAME
    | FILE_NOTIFY_CHANGE_DIR_NAME
    | FILE_NOTIFY_CHANGE_SIZE
    | FILE_NOTIFY_CHANGE_LAST_WRITE
)

FILE_ACTION_ADDED = 1
FILE_ACTION_REMOVED = 2
FILE_ACTION_MODIFIED = 3
FILE_ACTION_RENAMED_OLD_NAME = 4
FILE_ACTION_RENAMED_NEW_NAME = 5
FILE_ACTION_NAMES = {
    FILE_ACTION_ADDED: "added",
    FILE_ACTION_REMOVED: "removed",
    FILE_ACTION_MODIFIED: "modified",
    FILE_ACTION_RENAMED_OLD_NAME: "renamed_old_name",
    FILE_ACTION_RENAMED_NEW_NAME: "renamed_new_name",
}

# Binary structure formats (little-endian Win32 ABI)
_USN_JOURNAL_DATA_V0_STRUCT = struct.Struct("<QqqqqQQ")   # 56 bytes
_MFT_ENUM_DATA_V0_STRUCT = struct.Struct("<Qqq")          # 24 bytes
_READ_USN_JOURNAL_DATA_V0_STRUCT = struct.Struct("<qIIQQQ")  # 40 bytes
_USN_RECORD_V2_HDR_STRUCT = struct.Struct("<IHHQQqqIIIIHH")  # 60 bytes
_FILE_NOTIFY_HDR_STRUCT = struct.Struct("<III")           # 12 bytes
_FILETIME_EPOCH_DIFF_100NS = 116444736000000000

DEFAULT_MAX_RAM_BYTES = 4 * 1024 * 1024  # 4 MiB hard ceiling
DEFAULT_SKIP_DIRS = frozenset({
    "$RECYCLE.BIN",
    "System Volume Information",
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".chimera_cold_backing",
})

_ELEVATION_WINERRORS = frozenset({ERROR_ACCESS_DENIED, ERROR_PRIVILEGE_NOT_HELD})


class UsnElevationRequiredError(PermissionError):
    """Raised when NTFS volume handle / USN IOCTL requires SE_MANAGE_VOLUME_NAME."""


class UsnJournalUnavailableError(OSError):
    """Raised when a volume does not expose an active NTFS USN Journal."""


# ---------------------------------------------------------------------------
# Binary Frame Dataclasses & Parsers
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class UsnJournalData:
    """Parsed Win32 ``USN_JOURNAL_DATA_V0`` (56 bytes)."""

    usn_journal_id: int
    first_usn: int
    next_usn: int
    lowest_valid_usn: int
    max_usn: int
    maximum_size: int
    allocation_delta: int

    @classmethod
    def from_bytes(cls, data: bytes | memoryview) -> UsnJournalData:
        if len(data) < _USN_JOURNAL_DATA_V0_STRUCT.size:
            raise ValueError(
                f"truncated_usn_journal_data:{len(data)}<{_USN_JOURNAL_DATA_V0_STRUCT.size}"
            )
        fields = _USN_JOURNAL_DATA_V0_STRUCT.unpack_from(data, 0)
        return cls(*fields)

    def to_bytes(self) -> bytes:
        return _USN_JOURNAL_DATA_V0_STRUCT.pack(
            self.usn_journal_id,
            self.first_usn,
            self.next_usn,
            self.lowest_valid_usn,
            self.max_usn,
            self.maximum_size,
            self.allocation_delta,
        )


@dataclass(frozen=True, slots=True)
class UsnRecordV2:
    """Parsed Win32 ``USN_RECORD_V2`` binary frame."""

    record_length: int
    major_version: int
    minor_version: int
    file_reference_number: int
    parent_file_reference_number: int
    usn: int
    timestamp_filetime: int
    reason: int
    source_info: int
    security_id: int
    file_attributes: int
    file_name: str

    @property
    def is_dir(self) -> bool:
        return bool(self.file_attributes & FILE_ATTRIBUTE_DIRECTORY)

    @property
    def timestamp_unix(self) -> float:
        if self.timestamp_filetime < _FILETIME_EPOCH_DIFF_100NS:
            return 0.0
        return (self.timestamp_filetime - _FILETIME_EPOCH_DIFF_100NS) / 10_000_000.0


@dataclass(frozen=True, slots=True)
class FileNotifyEvent:
    """Parsed Win32 ``FILE_NOTIFY_INFORMATION`` entry from ``ReadDirectoryChangesW``."""

    action: int
    action_name: str
    file_name: str


def unix_to_filetime(ts_unix: float) -> int:
    """Convert POSIX timestamp (seconds) to Windows 100-ns FILETIME."""
    if ts_unix <= 0.0:
        return _FILETIME_EPOCH_DIFF_100NS
    return int(ts_unix * 10_000_000) + _FILETIME_EPOCH_DIFF_100NS


def pack_mft_enum_data_v0(
    start_frn: int = 0,
    low_usn: int = 0,
    high_usn: int = (1 << 63) - 1,
) -> bytes:
    """Pack ``MFT_ENUM_DATA_V0`` input structure (24 bytes) for ``FSCTL_ENUM_USN_DATA``."""
    return _MFT_ENUM_DATA_V0_STRUCT.pack(int(start_frn), int(low_usn), int(high_usn))


def pack_read_usn_journal_data_v0(
    start_usn: int,
    usn_journal_id: int,
    *,
    reason_mask: int = USN_REASON_ALL_INTERESTING,
    return_only_on_close: int = 0,
    timeout: int = 0,
    bytes_to_wait_for: int = 0,
) -> bytes:
    """Pack ``READ_USN_JOURNAL_DATA_V0`` input structure (40 bytes) for ``FSCTL_READ_USN_JOURNAL``."""
    return _READ_USN_JOURNAL_DATA_V0_STRUCT.pack(
        int(start_usn),
        int(reason_mask) & 0xFFFFFFFF,
        int(return_only_on_close) & 0xFFFFFFFF,
        int(timeout),
        int(bytes_to_wait_for),
        int(usn_journal_id),
    )


def pack_usn_record_v2(
    *,
    file_reference_number: int,
    parent_file_reference_number: int,
    file_name: str,
    usn: int = 0,
    timestamp_filetime: int = _FILETIME_EPOCH_DIFF_100NS,
    reason: int = USN_REASON_FILE_CREATE | USN_REASON_CLOSE,
    source_info: int = 0,
    security_id: int = 0,
    file_attributes: int = 0,
    major_version: int = 2,
    minor_version: int = 0,
) -> bytes:
    """Serialize a valid 8-byte-aligned Win32 ``USN_RECORD_V2`` binary frame."""
    name_utf16 = file_name.encode("utf-16-le")
    name_offset = _USN_RECORD_V2_HDR_STRUCT.size  # 60 bytes
    raw_len = name_offset + len(name_utf16)
    record_length = (raw_len + 7) & ~7  # Win32 8-byte alignment
    pad = b"\x00" * (record_length - raw_len)
    hdr = _USN_RECORD_V2_HDR_STRUCT.pack(
        record_length,
        int(major_version),
        int(minor_version),
        int(file_reference_number),
        int(parent_file_reference_number),
        int(usn),
        int(timestamp_filetime),
        int(reason) & 0xFFFFFFFF,
        int(source_info) & 0xFFFFFFFF,
        int(security_id) & 0xFFFFFFFF,
        int(file_attributes) & 0xFFFFFFFF,
        len(name_utf16),
        name_offset,
    )
    return hdr + name_utf16 + pad


def pack_usn_buffer(
    next_cursor: int,
    records: Iterable[bytes],
    *,
    signed_cursor: bool = False,
) -> bytes:
    """Pack a complete ``DeviceIoControl`` output buffer (8-byte cursor + USN_RECORD_V2 frames)."""
    fmt = "<q" if signed_cursor else "<Q"
    out = bytearray(struct.pack(fmt, int(next_cursor)))
    for rec in records:
        out.extend(rec)
    return bytes(out)


def parse_usn_record_v2(buf: bytes | memoryview, offset: int = 0) -> tuple[UsnRecordV2, int]:
    """Parse one Win32 ``USN_RECORD_V2`` frame from ``buf`` at ``offset``.

    Returns ``(UsnRecordV2, next_offset)``. Raises ``ValueError`` on malformed or
    truncated frames.
    """
    mv = memoryview(buf)
    buf_len = len(mv)
    if offset < 0 or offset + _USN_RECORD_V2_HDR_STRUCT.size > buf_len:
        raise ValueError(f"truncated_usn_record_header:offset={offset},len={buf_len}")

    (
        record_length,
        major_version,
        minor_version,
        frn,
        parent_frn,
        usn,
        timestamp_ft,
        reason,
        source_info,
        security_id,
        file_attributes,
        file_name_length,
        file_name_offset,
    ) = _USN_RECORD_V2_HDR_STRUCT.unpack_from(mv, offset)

    if record_length < _USN_RECORD_V2_HDR_STRUCT.size or (offset + record_length) > buf_len:
        raise ValueError(
            f"invalid_usn_record_length:len={record_length},offset={offset},buf={buf_len}"
        )
    if major_version != 2:
        raise ValueError(f"unsupported_usn_major_version:{major_version}")
    if file_name_offset < _USN_RECORD_V2_HDR_STRUCT.size:
        raise ValueError(f"invalid_usn_filename_offset:{file_name_offset}")
    if (file_name_offset + file_name_length) > record_length:
        raise ValueError(
            f"usn_filename_overflow:off={file_name_offset},len={file_name_length},rec={record_length}"
        )
    if file_name_length % 2 != 0:
        raise ValueError(f"odd_utf16le_filename_length:{file_name_length}")

    name_start = offset + file_name_offset
    name_bytes = bytes(mv[name_start : name_start + file_name_length])
    file_name = name_bytes.decode("utf-16-le", errors="replace")

    rec = UsnRecordV2(
        record_length=record_length,
        major_version=major_version,
        minor_version=minor_version,
        file_reference_number=frn,
        parent_file_reference_number=parent_frn,
        usn=usn,
        timestamp_filetime=timestamp_ft,
        reason=reason,
        source_info=source_info,
        security_id=security_id,
        file_attributes=file_attributes,
        file_name=file_name,
    )
    return rec, offset + record_length


def parse_usn_buffer(
    buf: bytes | memoryview,
    *,
    signed_cursor: bool = False,
    skip_unsupported_versions: bool = True,
) -> tuple[int, list[UsnRecordV2]]:
    """Parse an entire ``FSCTL_ENUM_USN_DATA`` or ``FSCTL_READ_USN_JOURNAL`` buffer.

    The first 8 bytes carry the continuation FRN (unsigned, ENUM) or next USN
    (signed, READ), followed by tightly packed ``USN_RECORD_V2`` frames.
    """
    mv = memoryview(buf)
    if len(mv) == 0:
        return 0, []
    if len(mv) < 8:
        raise ValueError(f"truncated_usn_buffer_cursor:len={len(mv)}")

    cursor_fmt = "<q" if signed_cursor else "<Q"
    (next_cursor,) = struct.unpack_from(cursor_fmt, mv, 0)
    records: list[UsnRecordV2] = []
    offset = 8
    total = len(mv)

    while offset < total:
        if total - offset < 8:
            raise ValueError(f"trailing_truncated_usn_bytes:remaining={total - offset}")
        rec_len, major_ver, _minor = struct.unpack_from("<IHH", mv, offset)
        if rec_len == 0:
            break
        if rec_len < 8 or (offset + rec_len) > total:
            raise ValueError(f"invalid_usn_record_length:{rec_len}")
        if major_ver != 2:
            if skip_unsupported_versions:
                offset += rec_len
                continue
            raise ValueError(f"unsupported_usn_major_version:{major_ver}")
        rec, offset = parse_usn_record_v2(mv, offset)
        records.append(rec)

    return next_cursor, records


def pack_file_notify_buffer(events: Iterable[tuple[int, str]]) -> bytes:
    """Serialize ``FILE_NOTIFY_INFORMATION`` frames (for ``ReadDirectoryChangesW`` testing)."""
    items = list(events)
    out = bytearray()
    for idx, (action, file_name) in enumerate(items):
        name_b = file_name.encode("utf-16-le")
        raw_len = _FILE_NOTIFY_HDR_STRUCT.size + len(name_b)
        aligned_len = (raw_len + 3) & ~3  # DWORD alignment
        next_off = 0 if idx == len(items) - 1 else aligned_len
        out.extend(_FILE_NOTIFY_HDR_STRUCT.pack(next_off, int(action), len(name_b)))
        out.extend(name_b)
        out.extend(b"\x00" * (aligned_len - raw_len))
    return bytes(out)


def parse_file_notify_buffer(buf: bytes | memoryview) -> list[FileNotifyEvent]:
    """Parse Win32 ``FILE_NOTIFY_INFORMATION`` buffer returned by ``ReadDirectoryChangesW``."""
    mv = memoryview(buf)
    if len(mv) == 0:
        return []
    events: list[FileNotifyEvent] = []
    offset = 0
    total = len(mv)
    guard = 0
    while offset < total and guard < 65536:
        guard += 1
        if offset + _FILE_NOTIFY_HDR_STRUCT.size > total:
            raise ValueError(f"truncated_file_notify_header:offset={offset},len={total}")
        next_off, action, name_len = _FILE_NOTIFY_HDR_STRUCT.unpack_from(mv, offset)
        name_start = offset + _FILE_NOTIFY_HDR_STRUCT.size
        if name_len % 2 != 0 or name_start + name_len > total:
            raise ValueError(f"invalid_file_notify_filename:len={name_len},offset={offset}")
        fname = bytes(mv[name_start : name_start + name_len]).decode("utf-16-le", errors="replace")
        events.append(
            FileNotifyEvent(
                action=action,
                action_name=FILE_ACTION_NAMES.get(action, f"unknown_{action}"),
                file_name=fname,
            )
        )
        if next_off == 0:
            break
        if next_off < _FILE_NOTIFY_HDR_STRUCT.size or offset + next_off > total:
            raise ValueError(f"invalid_file_notify_next_offset:{next_off}")
        offset += next_off
    return events


# ---------------------------------------------------------------------------
# Win32 ctypes Bindings (Zero-Subprocess Kernel Interface)
# ---------------------------------------------------------------------------

class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


class Win32UsnClient:
    """Thin ``ctypes`` wrapper around Win32 ``DeviceIoControl`` & ``ReadDirectoryChangesW``."""

    def __init__(self) -> None:
        self._k32: Any = None
        if os.name == "nt":
            self._bind_kernel32()

    def _bind_kernel32(self) -> None:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        k32.CreateFileW.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        k32.CreateFileW.restype = wintypes.HANDLE

        k32.DeviceIoControl.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        )
        k32.DeviceIoControl.restype = wintypes.BOOL

        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.restype = wintypes.BOOL

        k32.ReadDirectoryChangesW.argtypes = (
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(_Overlapped),
            ctypes.c_void_p,
        )
        k32.ReadDirectoryChangesW.restype = wintypes.BOOL

        k32.CreateEventW.argtypes = (
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        )
        k32.CreateEventW.restype = wintypes.HANDLE

        k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.WaitForSingleObject.restype = wintypes.DWORD

        k32.GetOverlappedResult.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(_Overlapped),
            ctypes.POINTER(wintypes.DWORD),
            wintypes.BOOL,
        )
        k32.GetOverlappedResult.restype = wintypes.BOOL

        k32.CancelIoEx.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Overlapped))
        k32.CancelIoEx.restype = wintypes.BOOL

        self._k32 = k32

    @staticmethod
    def normalize_volume_device(drive_or_root: str | Path) -> str:
        """Convert ``E:``, ``E:\\``, or ``\\\\.\\E:`` into Win32 volume path ``\\\\.\\E:``."""
        raw = str(drive_or_root).strip()
        if raw.startswith("\\\\.\\") and len(raw) >= 6 and raw[5] == ":":
            return f"\\\\.\\{raw[4].upper()}:"
        if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
            return f"\\\\.\\{raw[0].upper()}:"
        raise ValueError(f"not_a_windows_drive_volume:{raw}")

    def _require_nt(self) -> Any:
        if os.name != "nt" or self._k32 is None:
            raise UsnJournalUnavailableError("Win32 USN Journal requires Windows NT")
        return self._k32

    def open_volume(self, drive_or_root: str | Path) -> int:
        k32 = self._require_nt()
        vol = self.normalize_volume_device(drive_or_root)
        invalid = ctypes.c_void_p(-1).value
        handle = k32.CreateFileW(
            vol,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not handle or handle == invalid:
            err = ctypes.get_last_error()
            if err in _ELEVATION_WINERRORS:
                raise UsnElevationRequiredError(
                    f"SE_MANAGE_VOLUME_NAME / Administrator required to open {vol} (winerror={err})"
                )
            raise UsnJournalUnavailableError(f"CreateFileW({vol}) failed (winerror={err})")
        return int(handle)

    def close_handle(self, handle: int) -> None:
        if self._k32 is not None and handle:
            self._k32.CloseHandle(handle)

    def query_usn_journal(self, handle: int) -> UsnJournalData:
        from ctypes import wintypes

        k32 = self._require_nt()
        out_buf = ctypes.create_string_buffer(_USN_JOURNAL_DATA_V0_STRUCT.size)
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle,
            FSCTL_QUERY_USN_JOURNAL,
            None,
            0,
            out_buf,
            len(out_buf),
            ctypes.byref(returned),
            None,
        )
        if not ok:
            err = ctypes.get_last_error()
            if err in _ELEVATION_WINERRORS:
                raise UsnElevationRequiredError(f"FSCTL_QUERY_USN_JOURNAL denied (winerror={err})")
            if err in (ERROR_JOURNAL_NOT_ACTIVE, ERROR_JOURNAL_DELETE_IN_PROGRESS, ERROR_INVALID_FUNCTION):
                raise UsnJournalUnavailableError(f"USN journal unavailable (winerror={err})")
            raise OSError(f"FSCTL_QUERY_USN_JOURNAL failed (winerror={err})")
        return UsnJournalData.from_bytes(out_buf.raw[: returned.value])

    def enum_usn_data_chunk(
        self,
        handle: int,
        *,
        start_frn: int = 0,
        low_usn: int = 0,
        high_usn: int = (1 << 63) - 1,
        buffer_bytes: int = 65536,
    ) -> tuple[int, list[UsnRecordV2], bool]:
        """Execute one sequential ``FSCTL_ENUM_USN_DATA`` chunk.

        Returns ``(next_frn, records, eof)``.
        """
        from ctypes import wintypes

        k32 = self._require_nt()
        in_raw = pack_mft_enum_data_v0(start_frn, low_usn, high_usn)
        in_buf = ctypes.create_string_buffer(in_raw, len(in_raw))
        out_buf = ctypes.create_string_buffer(max(4096, int(buffer_bytes)))
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle,
            FSCTL_ENUM_USN_DATA,
            in_buf,
            len(in_raw),
            out_buf,
            len(out_buf),
            ctypes.byref(returned),
            None,
        )
        if not ok:
            err = ctypes.get_last_error()
            if err in (ERROR_HANDLE_EOF, ERROR_NO_MORE_FILES):
                return start_frn, [], True
            if err in _ELEVATION_WINERRORS:
                raise UsnElevationRequiredError(f"FSCTL_ENUM_USN_DATA denied (winerror={err})")
            raise OSError(f"FSCTL_ENUM_USN_DATA failed (winerror={err})")
        if returned.value <= 8:
            return start_frn, [], True
        next_frn, recs = parse_usn_buffer(memoryview(out_buf.raw)[: returned.value], signed_cursor=False)
        return next_frn, recs, False

    def read_usn_journal_chunk(
        self,
        handle: int,
        *,
        start_usn: int,
        usn_journal_id: int,
        reason_mask: int = USN_REASON_ALL_INTERESTING,
        return_only_on_close: int = 0,
        buffer_bytes: int = 65536,
    ) -> tuple[int, list[UsnRecordV2], bool]:
        """Execute one sequential ``FSCTL_READ_USN_JOURNAL`` delta chunk.

        Returns ``(next_usn, records, eof)``.
        """
        from ctypes import wintypes

        k32 = self._require_nt()
        in_raw = pack_read_usn_journal_data_v0(
            start_usn,
            usn_journal_id,
            reason_mask=reason_mask,
            return_only_on_close=return_only_on_close,
        )
        in_buf = ctypes.create_string_buffer(in_raw, len(in_raw))
        out_buf = ctypes.create_string_buffer(max(4096, int(buffer_bytes)))
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle,
            FSCTL_READ_USN_JOURNAL,
            in_buf,
            len(in_raw),
            out_buf,
            len(out_buf),
            ctypes.byref(returned),
            None,
        )
        if not ok:
            err = ctypes.get_last_error()
            if err in (ERROR_HANDLE_EOF, ERROR_NO_MORE_FILES):
                return start_usn, [], True
            if err in _ELEVATION_WINERRORS:
                raise UsnElevationRequiredError(f"FSCTL_READ_USN_JOURNAL denied (winerror={err})")
            raise OSError(f"FSCTL_READ_USN_JOURNAL failed (winerror={err})")
        if returned.value <= 8:
            next_u = struct.unpack_from("<q", out_buf.raw, 0)[0] if returned.value == 8 else start_usn
            return next_u, [], True
        next_usn, recs = parse_usn_buffer(memoryview(out_buf.raw)[: returned.value], signed_cursor=True)
        return next_usn, recs, False

    def watch_directory_changes_once(
        self,
        directory: str | Path,
        *,
        timeout_ms: int = 50,
        watch_subtree: bool = True,
        notify_filter: int = FILE_NOTIFY_DEFAULT_FILTER,
        buffer_bytes: int = 16384,
    ) -> list[FileNotifyEvent]:
        """Zero-privilege user-mode ``ReadDirectoryChangesW`` single-shot poll with timeout."""
        from ctypes import wintypes

        k32 = self._require_nt()
        invalid = ctypes.c_void_p(-1).value
        dir_handle = k32.CreateFileW(
            str(Path(directory)),
            FILE_LIST_DIRECTORY,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED,
            None,
        )
        if not dir_handle or dir_handle == invalid:
            raise OSError(f"CreateFileW({directory}) failed (winerror={ctypes.get_last_error()})")

        event_handle = k32.CreateEventW(None, True, False, None)
        if not event_handle:
            k32.CloseHandle(dir_handle)
            raise OSError(f"CreateEventW failed (winerror={ctypes.get_last_error()})")

        try:
            out_buf = ctypes.create_string_buffer(max(4096, int(buffer_bytes)))
            returned = wintypes.DWORD(0)
            ov = _Overlapped()
            ov.hEvent = event_handle
            ok = k32.ReadDirectoryChangesW(
                dir_handle,
                out_buf,
                len(out_buf),
                bool(watch_subtree),
                int(notify_filter),
                ctypes.byref(returned),
                ctypes.byref(ov),
                None,
            )
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    raise OSError(f"ReadDirectoryChangesW failed (winerror={err})")
            wait_res = k32.WaitForSingleObject(event_handle, max(0, int(timeout_ms)))
            if wait_res == WAIT_TIMEOUT:
                k32.CancelIoEx(dir_handle, ctypes.byref(ov))
                return []
            if wait_res != WAIT_OBJECT_0:
                k32.CancelIoEx(dir_handle, ctypes.byref(ov))
                return []
            transferred = wintypes.DWORD(0)
            if not k32.GetOverlappedResult(dir_handle, ctypes.byref(ov), ctypes.byref(transferred), False):
                return []
            if transferred.value == 0:
                return []
            return parse_file_notify_buffer(memoryview(out_buf.raw)[: transferred.value])
        finally:
            k32.CloseHandle(event_handle)
            k32.CloseHandle(dir_handle)


# ---------------------------------------------------------------------------
# Bounded In-RAM Instant Index (Prefix + Substring < 5 ms, <= 4 MiB RAM)
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class _IndexEntry:
    frn: int
    parent_frn: int
    name: str
    name_lower: str
    is_dir: bool
    rel_path: str
    size: int
    mtime_ns: int
    mem_bytes: int


def _estimate_entry_bytes(name: str, name_lower: str, rel_path: str) -> int:
    # Conservative accounting for Python __slots__ object + dict bucket + sorted index tuple.
    return 192 + len(name) * 2 + len(name_lower) + len(rel_path)


def _synthetic_frn(rel_posix: str) -> int:
    digest = hashlib.blake2s(rel_posix.lower().encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "little") & ((1 << 62) - 1)


def _is_windows_drive_root(path: Path) -> bool:
    raw = str(path).strip()
    if len(raw) == 2 and raw[0].isalpha() and raw[1] == ":":
        return True
    if len(raw) == 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("\\", "/"):
        return True
    return False


class UsnJournalIndex:
    """Bounded in-RAM filename/path index fed by NTFS USN Journal or ``os.scandir`` fallback."""

    def __init__(
        self,
        *,
        max_ram_bytes: int = DEFAULT_MAX_RAM_BYTES,
        max_entries: int = 24_000,
        prefer_usn: bool = True,
    ) -> None:
        if max_ram_bytes < 64 * 1024:
            raise ValueError("max_ram_bytes must be >= 65536")
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self.max_ram_bytes = int(max_ram_bytes)
        self.max_entries = int(max_entries)
        self.prefer_usn = bool(prefer_usn)

        self._lock = threading.RLock()
        self._entries: dict[int, _IndexEntry] = {}
        self._sorted_keys: list[tuple[str, int]] = []
        self._sorted_names: list[str] = []
        self._index_dirty = False
        self._mem_bytes = 0
        self._truncated = False

        self.root: str = ""
        self.mode: str = "uninitialized"
        self.journal_id: int = 0
        self.last_usn: int = 0
        self.elevation_required: bool = False
        self.last_scan_ms: float = 0.0
        self._fallback_signature: dict[str, tuple[int, int, bool]] = {}

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._sorted_keys.clear()
            self._sorted_names.clear()
            self._index_dirty = False
            self._mem_bytes = 0
            self._truncated = False
            self._fallback_signature.clear()

    def estimated_memory_bytes(self) -> int:
        with self._lock:
            # Include sorted auxiliary lookup tables (~32 B per entry when built)
            aux = len(self._sorted_keys) * 32
            return self._mem_bytes + aux

    def _upsert_locked(
        self,
        *,
        frn: int,
        parent_frn: int,
        name: str,
        is_dir: bool,
        rel_path: str = "",
        size: int = 0,
        mtime_ns: int = 0,
    ) -> bool:
        name_lower = name.lower()
        est = _estimate_entry_bytes(name, name_lower, rel_path)
        prev = self._entries.get(frn)
        projected_aux = (len(self._entries) + (0 if prev is not None else 1)) * 32
        delta_mem = est - (prev.mem_bytes if prev is not None else 0)
        if prev is None and len(self._entries) >= self.max_entries:
            self._truncated = True
            return False
        if (self._mem_bytes + delta_mem + projected_aux) > self.max_ram_bytes:
            self._truncated = True
            return False

        self._entries[frn] = _IndexEntry(
            frn=frn,
            parent_frn=parent_frn,
            name=name,
            name_lower=name_lower,
            is_dir=is_dir,
            rel_path=rel_path,
            size=size,
            mtime_ns=mtime_ns,
            mem_bytes=est,
        )
        self._mem_bytes += delta_mem
        self._index_dirty = True
        return True

    def _delete_locked(self, frn: int) -> bool:
        prev = self._entries.pop(frn, None)
        if prev is None:
            return False
        self._mem_bytes = max(0, self._mem_bytes - prev.mem_bytes)
        self._index_dirty = True
        return True

    def _ensure_sorted_locked(self) -> None:
        if not self._index_dirty:
            return
        pairs = sorted((e.name_lower, e.frn) for e in self._entries.values())
        self._sorted_keys = pairs
        self._sorted_names = [p[0] for p in pairs]
        self._index_dirty = False

    def ingest_usn_records(
        self,
        records: Iterable[UsnRecordV2],
        *,
        apply_deletes: bool = True,
    ) -> dict[str, int]:
        """Apply a sequence of ``UsnRecordV2`` frames (initial MFT enum or delta journal)."""
        inserted = 0
        deleted = 0
        skipped_budget = 0
        with self._lock:
            for rec in records:
                if rec.usn > self.last_usn:
                    self.last_usn = rec.usn
                if apply_deletes and (rec.reason & USN_REASON_FILE_DELETE):
                    if self._delete_locked(rec.file_reference_number):
                        deleted += 1
                    continue
                if apply_deletes and (rec.reason & USN_REASON_RENAME_OLD_NAME) and not (
                    rec.reason & USN_REASON_RENAME_NEW_NAME
                ):
                    # Wait for the paired RENAME_NEW_NAME record which overwrites FRN in place.
                    continue
                ok = self._upsert_locked(
                    frn=rec.file_reference_number,
                    parent_frn=rec.parent_file_reference_number,
                    name=rec.file_name,
                    is_dir=rec.is_dir,
                    mtime_ns=int(rec.timestamp_unix * 1_000_000_000) if rec.timestamp_unix > 0 else 0,
                )
                if ok:
                    inserted += 1
                else:
                    skipped_budget += 1
        return {
            "inserted": inserted,
            "deleted": deleted,
            "skipped_budget": skipped_budget,
            "total_entries": len(self._entries),
        }

    def resolve_path(self, frn: int) -> str:
        """Reconstruct relative/full path from the FRN -> parent FRN chain with cycle protection."""
        with self._lock:
            ent = self._entries.get(frn)
            if ent is None:
                return ""
            if ent.rel_path:
                return ent.rel_path
            parts: list[str] = [ent.name]
            cur_parent = ent.parent_frn
            seen = {frn}
            depth = 0
            while cur_parent and cur_parent not in seen and depth < 64:
                seen.add(cur_parent)
                parent_ent = self._entries.get(cur_parent)
                if parent_ent is None:
                    break
                parts.append(parent_ent.name)
                cur_parent = parent_ent.parent_frn
                depth += 1
            parts.reverse()
            rel = "/".join(parts)
            if self.root and _is_windows_drive_root(Path(self.root)):
                drive = self.root[:2]
                return f"{drive}\\{rel.replace('/', os.sep)}"
            return rel

    def scan_directory_fallback(
        self,
        root: str | Path,
        *,
        skip_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
        max_depth: int = 16,
    ) -> dict[str, Any]:
        """Zero-privilege bounded sequential ``os.scandir`` BFS delta snapshot (0 subprocesses)."""
        t0 = time.perf_counter()
        try:
            root_path = Path(root).resolve()
            if not root_path.is_dir():
                return {"ok": False, "error": f"not_a_directory:{root_path}"}
        except OSError as exc:
            return {"ok": False, "error": f"access_denied:{exc}"}

        new_sig: dict[str, tuple[int, int, bool]] = {}
        added = 0
        modified = 0
        unchanged = 0
        removed = 0
        truncated_now = False

        queue: deque[tuple[Path, str, int, int]] = deque([(root_path, "", 0, 0)])
        seen_frns: set[int] = set()

        with self._lock:
            prev_sig = dict(self._fallback_signature)
            self.root = str(root_path)
            self.mode = "scandir_fallback"
            self._truncated = False

            while queue:
                cur_dir, rel_dir, parent_frn, depth = queue.popleft()
                if depth > max_depth:
                    continue
                try:
                    with os.scandir(cur_dir) as it:
                        entries = sorted(it, key=lambda e: e.name.lower())
                except OSError:
                    continue

                for de in entries:
                    try:
                        if de.is_symlink():
                            continue
                        is_dir = de.is_dir(follow_symlinks=False)
                        if is_dir and de.name in skip_dirs:
                            continue
                        st = de.stat(follow_symlinks=False)
                        attrs = int(getattr(st, "st_file_attributes", 0) or 0)
                        if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                    except OSError:
                        continue

                    rel = f"{rel_dir}/{de.name}" if rel_dir else de.name
                    frn = int(getattr(st, "st_ino", 0) or 0) or _synthetic_frn(rel)
                    if frn in seen_frns:
                        frn = _synthetic_frn(rel)
                    seen_frns.add(frn)

                    size = 0 if is_dir else int(st.st_size)
                    mtime_ns = int(st.st_mtime_ns)
                    sig = (0, 0, True) if is_dir else (size, mtime_ns, False)
                    new_sig[rel] = sig

                    old = prev_sig.get(rel)
                    if old is None:
                        added += 1
                    elif old != sig:
                        modified += 1
                    else:
                        unchanged += 1

                    ok = self._upsert_locked(
                        frn=frn,
                        parent_frn=parent_frn,
                        name=de.name,
                        is_dir=is_dir,
                        rel_path=rel,
                        size=size,
                        mtime_ns=mtime_ns,
                    )
                    if not ok:
                        truncated_now = True
                        break
                    if is_dir and depth + 1 <= max_depth:
                        queue.append((Path(de.path), rel, frn, depth + 1))

                if truncated_now:
                    break

            # Prune removed entries from previous snapshot
            stale_frns = [frn for frn in list(self._entries.keys()) if frn not in seen_frns]
            for sfrn in stale_frns:
                self._delete_locked(sfrn)
            removed = len(set(prev_sig.keys()) - set(new_sig.keys()))
            self._fallback_signature = new_sig
            self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return {
            "ok": True,
            "mode": self.mode,
            "root": str(root_path),
            "entries": len(self._entries),
            "added": added,
            "modified": modified,
            "removed": removed,
            "unchanged": unchanged,
            "truncated": self._truncated,
            "memory_bytes": self.estimated_memory_bytes(),
            "max_ram_bytes": self.max_ram_bytes,
            "elapsed_ms": self.last_scan_ms,
        }

    def index_volume(
        self,
        volume_or_root: str | Path,
        *,
        client: Win32UsnClient | None = None,
        skip_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
        max_depth: int = 16,
    ) -> dict[str, Any]:
        """Build or refresh index using NTFS USN Journal, degrading smoothly to ``os.scandir``."""
        t0 = time.perf_counter()
        target = Path(volume_or_root)
        if self.prefer_usn and os.name == "nt" and _is_windows_drive_root(target):
            usn_client = client or Win32UsnClient()
            handle = 0
            try:
                handle = usn_client.open_volume(target)
                jdata = usn_client.query_usn_journal(handle)
                with self._lock:
                    self.root = str(target)
                    can_delta = (
                        self.mode == "usn_journal"
                        and self.journal_id == jdata.usn_journal_id
                        and self.last_usn >= jdata.lowest_valid_usn
                        and self.last_usn > 0
                    )
                if can_delta:
                    cur_usn = self.last_usn
                    applied = 0
                    while True:
                        next_usn, recs, eof = usn_client.read_usn_journal_chunk(
                            handle,
                            start_usn=cur_usn,
                            usn_journal_id=jdata.usn_journal_id,
                        )
                        if recs:
                            res = self.ingest_usn_records(recs, apply_deletes=True)
                            applied += res["inserted"] + res["deleted"]
                        if eof or next_usn == cur_usn or self._truncated:
                            self.last_usn = max(self.last_usn, next_usn)
                            break
                        cur_usn = next_usn
                    self.mode = "usn_journal"
                    self.elevation_required = False
                    self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    return {
                        "ok": True,
                        "mode": "usn_journal",
                        "incremental": True,
                        "journal_id": self.journal_id,
                        "last_usn": self.last_usn,
                        "delta_applied": applied,
                        "entries": len(self._entries),
                        "truncated": self._truncated,
                        "memory_bytes": self.estimated_memory_bytes(),
                        "elapsed_ms": self.last_scan_ms,
                    }

                # Full sequential MFT enumeration via FSCTL_ENUM_USN_DATA
                self.clear()
                self.root = str(target)
                self.journal_id = jdata.usn_journal_id
                start_frn = 0
                chunks = 0
                while True:
                    next_frn, recs, eof = usn_client.enum_usn_data_chunk(
                        handle,
                        start_frn=start_frn,
                        low_usn=0,
                        high_usn=jdata.next_usn,
                    )
                    chunks += 1
                    if recs:
                        self.ingest_usn_records(recs, apply_deletes=False)
                    if eof or next_frn <= start_frn or self._truncated:
                        break
                    start_frn = next_frn
                self.last_usn = jdata.next_usn
                self.mode = "usn_journal"
                self.elevation_required = False
                self.last_scan_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return {
                    "ok": True,
                    "mode": "usn_journal",
                    "incremental": False,
                    "journal_id": self.journal_id,
                    "last_usn": self.last_usn,
                    "chunks": chunks,
                    "entries": len(self._entries),
                    "truncated": self._truncated,
                    "memory_bytes": self.estimated_memory_bytes(),
                    "elapsed_ms": self.last_scan_ms,
                }
            except UsnElevationRequiredError as exc:
                self.elevation_required = True
                fb = self.scan_directory_fallback(target, skip_dirs=skip_dirs, max_depth=max_depth)
                fb["fallback_reason"] = str(exc)
                fb["elevation_required"] = True
                return fb
            except (UsnJournalUnavailableError, OSError) as exc:
                fb = self.scan_directory_fallback(target, skip_dirs=skip_dirs, max_depth=max_depth)
                fb["fallback_reason"] = str(exc)
                fb["elevation_required"] = False
                return fb
            finally:
                if handle:
                    usn_client.close_handle(handle)

        return self.scan_directory_fallback(target, skip_dirs=skip_dirs, max_depth=max_depth)

    def query(
        self,
        needle: str,
        *,
        mode: str = "auto",
        limit: int = 50,
        dirs_only: bool = False,
        files_only: bool = False,
        match_path: bool = False,
    ) -> list[dict[str, Any]]:
        """Execute sub-5 ms in-RAM prefix or substring query over indexed entries."""
        q = str(needle or "").strip().lower()
        if not q or limit <= 0:
            return []
        if mode not in ("auto", "prefix", "substring"):
            raise ValueError(f"invalid_query_mode:{mode}")

        with self._lock:
            self._ensure_sorted_locked()
            results: list[dict[str, Any]] = []
            seen: set[int] = set()

            def _accept(ent: _IndexEntry) -> bool:
                if dirs_only and not ent.is_dir:
                    return False
                if files_only and ent.is_dir:
                    return False
                return True

            def _emit(ent: _IndexEntry, match_kind: str) -> None:
                seen.add(ent.frn)
                results.append({
                    "frn": ent.frn,
                    "parent_frn": ent.parent_frn,
                    "name": ent.name,
                    "path": self.resolve_path(ent.frn),
                    "is_dir": ent.is_dir,
                    "size": ent.size,
                    "match": match_kind,
                })

            # Phase 1: O(log N + k) prefix lookup via bisect
            if mode in ("auto", "prefix"):
                idx = bisect_left(self._sorted_names, q)
                n_total = len(self._sorted_names)
                while idx < n_total and len(results) < limit:
                    cand_name = self._sorted_names[idx]
                    if not cand_name.startswith(q):
                        break
                    frn = self._sorted_keys[idx][1]
                    ent = self._entries.get(frn)
                    if ent is not None and _accept(ent):
                        _emit(ent, "prefix")
                    idx += 1

            # Phase 2: Fast C-level substring scan
            if mode in ("auto", "substring") and len(results) < limit:
                for cand_name, frn in self._sorted_keys:
                    if frn in seen:
                        continue
                    ent = self._entries.get(frn)
                    if ent is None or not _accept(ent):
                        continue
                    if q in cand_name:
                        _emit(ent, "substring")
                    elif match_path and ent.rel_path and q in ent.rel_path.lower():
                        _emit(ent, "path_substring")
                    if len(results) >= limit:
                        break

            return results

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self.mode,
                "root": self.root,
                "entries": len(self._entries),
                "journal_id": self.journal_id,
                "last_usn": self.last_usn,
                "memory_bytes": self.estimated_memory_bytes(),
                "max_ram_bytes": self.max_ram_bytes,
                "truncated": self._truncated,
                "elevation_required": self.elevation_required,
                "last_scan_ms": self.last_scan_ms,
                "subprocesses_spawned": 0,
            }


def build_search_indexer_retirement_manifest(
    excluded_roots: Iterable[str | Path] = (
        r"E:\DRIVE\OneDrive\Hình ảnh",
        r"E:\DRIVE\OneDrive\Tài liệu",
    ),
    *,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Build a Law 6 Shadow/dry-run manifest to disable SearchIndexer INCLUDE rules on HDD E:."""
    roots = [str(Path(r)) for r in excluded_roots]
    return {
        "organ": "Organ 3+4 (Akashic Swarm-Kernel + Entropy Annihilator)",
        "auto_activated": False,
        "dry_run": bool(dry_run),
        "replacement": "chimera_tp.platform.usn_journal_index.UsnJournalIndex",
        "target_roots": roots,
        "actions": [
            {
                "action": "remove_crawl_scope_include",
                "root": r,
                "url": "file:///" + r.replace("\\", "/"),
                "reason": "Eliminate random-IOPS SearchIndexer.exe contention on 7200 RPM HDD E:",
            }
            for r in roots
        ],
        "rollback_steps": [
            {
                "action": "restore_crawl_scope_include",
                "root": r,
                "url": "file:///" + r.replace("\\", "/"),
            }
            for r in roots
        ],
    }
