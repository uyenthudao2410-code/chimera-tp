"""Organ 4+5 Chrono-Stagger Boot Orchestrator & Live Ghost-Port Registry.

Strictly compliant with the 7 Invariant Laws (docs/UNIFICATION_DOCTRINE.md):
  - Law 1 (Eliminate Before Offload): stops boot storms and 24/7 idle background
    daemons at the source via quiescence gating and on-demand Socket Activation.
  - Law 2 (Zero-Choke Kernel Law): zero hard affinity pinning, zero EcoQoS, zero
    PROCTHROTTLEMAX throttling, zero NtSuspendProcess, zero EmptyWorkingSet.
  - Law 6 (Evidence-Gated Rollback): ``auto_activated=False`` by default; all
    live orchestration requires explicit opt-in and emits structured receipts.
  - Law 7 (< 80 MiB Ceiling): strictly lazy-loaded (0 B boot RSS when unimported),
    zero-subprocess Win32/stdlib telemetry probes, and ``CREATE_NO_WINDOW`` on
    every Windows subprocess invocation.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Sequence

# ---------------------------------------------------------------------------
# Constants & Safe Platform Helpers
# ---------------------------------------------------------------------------

ORGAN_NAME = "Organ 4+5 (Entropy Annihilator + Sovereign Skin)"

# Win32 IOCTL_DISK_PERFORMANCE = CTL_CODE(FILE_DEVICE_DISK=0x07, 0x0008, METHOD_BUFFERED=0, FILE_ANY_ACCESS=0)
IOCTL_DISK_PERFORMANCE = 0x00070020

# Win32 winioctl.h DISK_PERFORMANCE layout (84 bytes payload, 88 bytes with 8-byte alignment):
#   LARGE_INTEGER BytesRead, BytesWritten, ReadTime, WriteTime, IdleTime (5 * int64)
#   DWORD ReadCount, WriteCount, QueueDepth, SplitCount (4 * uint32)
#   LARGE_INTEGER QueryTime (int64)
#   DWORD StorageDeviceNumber (uint32)
#   WCHAR StorageManagerName[8] (16 bytes UTF-16LE)
_DISK_PERF_STRUCT = struct.Struct("<5q4IqI16s")

_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1

_PDH_FMT_DOUBLE = 0x00000200

_WIN_CREATE_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

DEFAULT_PHYSICAL_DRIVES: tuple[str, ...] = (
    r"\\.\PhysicalDrive0",
    r"\\.\PhysicalDrive1",
    r"\\.\PhysicalDrive2",
)


def _now() -> float:
    return time.time()


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _win_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Avoid tempfile.mkstemp() retry loops on Windows read-only/AppContainer dirs where
    # os.access(..., W_OK) returns True but CreateFile raises PermissionError.
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        with open(tmp_path, "x", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def is_loopback_port_available(port: int, host: str = "127.0.0.1") -> bool:
    """Probe loopback availability only (never collides with Tailscale 100.x.y.z listeners)."""
    if port <= 0:
        return True
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        sock.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Zero-Subprocess Win32 / POSIX Telemetry Probes
# ---------------------------------------------------------------------------


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("dwTime", ctypes.c_uint32)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("sullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_uint32), ("doubleValue", ctypes.c_double)]


def _ft_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def parse_disk_performance_buffer(raw: bytes) -> dict[str, Any]:
    """Decode a Win32 DISK_PERFORMANCE struct returned by IOCTL_DISK_PERFORMANCE."""
    if len(raw) < _DISK_PERF_STRUCT.size:
        raise ValueError(
            f"DISK_PERFORMANCE buffer too short: got {len(raw)} bytes, need >= {_DISK_PERF_STRUCT.size}"
        )
    (
        bytes_read,
        bytes_written,
        read_time,
        write_time,
        idle_time,
        read_count,
        write_count,
        queue_depth,
        split_count,
        query_time,
        storage_device_number,
        mgr_raw,
    ) = _DISK_PERF_STRUCT.unpack_from(raw, 0)
    mgr_name = mgr_raw.decode("utf-16-le", errors="ignore").rstrip("\x00").strip()
    return {
        "bytes_read": int(bytes_read),
        "bytes_written": int(bytes_written),
        "read_gb": round(bytes_read / (1024.0 ** 3), 3),
        "write_gb": round(bytes_written / (1024.0 ** 3), 3),
        "read_time_100ns": int(read_time),
        "write_time_100ns": int(write_time),
        "idle_time_100ns": int(idle_time),
        "read_count": int(read_count),
        "write_count": int(write_count),
        "queue_depth": int(queue_depth),
        "split_count": int(split_count),
        "query_time_100ns": int(query_time),
        "storage_device_number": int(storage_device_number),
        "storage_manager_name": mgr_name,
        "measured": True,
    }


def probe_disk_performance(devices: Sequence[str] | None = None) -> dict[str, Any]:
    """Read block-layer disk telemetry via Win32 IOCTL_DISK_PERFORMANCE (0 subprocesses).

    Never fabricates zero when a device cannot be opened (e.g. ERROR_ACCESS_DENIED in
    restricted containers); records ``measured=False`` and the Win32 error code instead.
    """
    dev_list = list(devices) if devices is not None else list(DEFAULT_PHYSICAL_DRIVES)
    result: dict[str, Any] = {
        "platform": sys.platform,
        "source": "ioctl_disk_performance" if sys.platform == "win32" else "unsupported_platform",
        "measured_count": 0,
        "max_queue_depth": None,
        "total_queue_depth": None,
        "drives": {},
    }
    if sys.platform != "win32":
        return result

    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        k32.DeviceIoControl.restype = ctypes.c_int
        k32.DeviceIoControl.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
    except Exception as exc:
        result["error"] = f"kernel32_load_failed: {exc}"
        return result

    queues: list[int] = []
    for dev in dev_list:
        handle = k32.CreateFileW(
            dev,
            0,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            None,
            _OPEN_EXISTING,
            0,
            None,
        )
        if handle is None or int(handle) == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            result["drives"][dev] = {
                "measured": False,
                "stage": "CreateFileW",
                "error_code": int(err),
            }
            continue
        try:
            buf = ctypes.create_string_buffer(256)
            bytes_ret = ctypes.c_uint32(0)
            ok = k32.DeviceIoControl(
                handle,
                IOCTL_DISK_PERFORMANCE,
                None,
                0,
                buf,
                len(buf),
                ctypes.byref(bytes_ret),
                None,
            )
            if not ok or bytes_ret.value < _DISK_PERF_STRUCT.size:
                err = ctypes.get_last_error()
                result["drives"][dev] = {
                    "measured": False,
                    "stage": "DeviceIoControl",
                    "error_code": int(err),
                    "bytes_returned": int(bytes_ret.value),
                }
                continue
            parsed = parse_disk_performance_buffer(buf.raw[: bytes_ret.value])
            result["drives"][dev] = parsed
            queues.append(int(parsed["queue_depth"]))
        finally:
            k32.CloseHandle(handle)

    result["measured_count"] = len(queues)
    if queues:
        result["max_queue_depth"] = float(max(queues))
        result["total_queue_depth"] = float(sum(queues))
    return result


def probe_pdh_disk_queue() -> float | None:
    """Zero-subprocess Win32 PDH fallback for PhysicalDisk(_Total) Current Disk Queue Length."""
    if sys.platform != "win32":
        return None
    hq = ctypes.c_void_p()
    pdh = None
    try:
        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhOpenQueryW.restype = ctypes.c_uint32
        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhCollectQueryData.restype = ctypes.c_uint32
        pdh.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(_PDH_FMT_COUNTERVALUE),
        ]
        pdh.PdhGetFormattedCounterValue.restype = ctypes.c_uint32
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        pdh.PdhCloseQuery.restype = ctypes.c_uint32

        if pdh.PdhOpenQueryW(None, None, ctypes.byref(hq)) != 0:
            return None
        hc = ctypes.c_void_p()
        if (
            pdh.PdhAddEnglishCounterW(
                hq,
                r"\PhysicalDisk(_Total)\Current Disk Queue Length",
                None,
                ctypes.byref(hc),
            )
            != 0
        ):
            return None
        if pdh.PdhCollectQueryData(hq) != 0:
            return None
        val = _PDH_FMT_COUNTERVALUE()
        if pdh.PdhGetFormattedCounterValue(hc, _PDH_FMT_DOUBLE, None, ctypes.byref(val)) != 0:
            return None
        if val.CStatus != 0:
            return None
        return round(max(0.0, float(val.doubleValue)), 3)
    except Exception:
        return None
    finally:
        if pdh is not None and hq.value:
            try:
                pdh.PdhCloseQuery(hq)
            except Exception:
                pass


def probe_linux_disk_queue(proc_diskstats_path: str = "/proc/diskstats") -> float | None:
    """Zero-subprocess Linux /proc/diskstats reader summing in-flight I/Os on block devices."""
    if not os.path.exists(proc_diskstats_path):
        return None
    try:
        total_in_flight = 0
        seen = 0
        with open(proc_diskstats_path, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 12:
                    continue
                dev_name = parts[2]
                # Count whole block devices (sda, nvme0n1, vda) and skip partitions (sda1, nvme0n1p1)
                if dev_name.startswith(("loop", "ram", "dm-", "sr")):
                    continue
                if dev_name.startswith("nvme") and "p" in dev_name.split("n", 1)[-1]:
                    continue
                if dev_name.startswith(("sd", "vd", "hd", "xvd")) and dev_name[-1].isdigit():
                    continue
                total_in_flight += int(parts[11])
                seen += 1
        return float(total_in_flight) if seen > 0 else None
    except Exception:
        return None


def probe_user_idle_seconds() -> float | None:
    """Return Windows user input idle time in seconds via GetLastInputInfo (0 subprocesses)."""
    if sys.platform != "win32":
        return None
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        tick_now = int(ctypes.windll.kernel32.GetTickCount64()) & 0xFFFFFFFF
        elapsed_ms = (tick_now - int(lii.dwTime)) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 2)
    except Exception:
        return None


def probe_memory_status() -> dict[str, Any]:
    """Return physical RAM telemetry via GlobalMemoryStatusEx / /proc/meminfo (0 subprocesses)."""
    if sys.platform == "win32":
        try:
            mem = _MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                return {
                    "measured": True,
                    "total_ram_gib": round(mem.ullTotalPhys / (1024.0 ** 3), 2),
                    "avail_ram_gib": round(mem.ullAvailPhys / (1024.0 ** 3), 2),
                    "memory_load_pct": int(mem.dwMemoryLoad),
                }
        except Exception:
            pass
        return {"measured": False, "total_ram_gib": None, "avail_ram_gib": None, "memory_load_pct": None}

    try:
        info: dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split(":", 1)
                if len(parts) == 2:
                    tok = parts[1].strip().split()[0]
                    if tok.isdigit():
                        info[parts[0]] = int(tok)
        if "MemTotal" in info and "MemAvailable" in info:
            tot = info["MemTotal"] / (1024.0 * 1024.0)
            avail = info["MemAvailable"] / (1024.0 * 1024.0)
            load = round((1.0 - (avail / max(tot, 0.001))) * 100.0, 1)
            return {
                "measured": True,
                "total_ram_gib": round(tot, 2),
                "avail_ram_gib": round(avail, 2),
                "memory_load_pct": load,
            }
    except Exception:
        pass
    return {"measured": False, "total_ram_gib": None, "avail_ram_gib": None, "memory_load_pct": None}


# ---------------------------------------------------------------------------
# QuiescenceGate (Zero-Subprocess CPU & Disk Queue Quiescence Detector)
# ---------------------------------------------------------------------------


@dataclass
class QuiescenceSnapshot:
    ts: float
    cpu_pct: float | None
    cpu_measured: bool
    disk_queue: float | None
    disk_queue_measured: bool
    disk_queue_source: str
    per_drive_queue: dict[str, int | None] = field(default_factory=dict)
    user_idle_s: float | None = None
    avail_ram_gib: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "cpu_pct": self.cpu_pct,
            "cpu_measured": self.cpu_measured,
            "disk_queue": self.disk_queue,
            "disk_queue_measured": self.disk_queue_measured,
            "disk_queue_source": self.disk_queue_source,
            "per_drive_queue": dict(self.per_drive_queue),
            "user_idle_s": self.user_idle_s,
            "avail_ram_gib": self.avail_ram_gib,
        }


class QuiescenceGate:
    """Zero-subprocess Win32/stdlib CPU & Disk Queue quiescence gate.

    Default quiescence contract (matching forensic baseline & audit doctrine):
      - ``Disk Queue < 1.0``
      - ``CPU < 25.0%``
      - Optional ``user_idle_s >= min_user_idle_s`` (for Wave 3 cloud sync)
      - Safe fallback on non-Windows or restricted containers where raw block-device
        handles return ``ERROR_ACCESS_DENIED`` (unset stays distinct from zero).
    """

    def __init__(
        self,
        *,
        max_disk_queue: float = 1.0,
        max_cpu_pct: float = 25.0,
        min_user_idle_s: float = 0.0,
        consecutive_samples: int = 2,
        devices: Sequence[str] | None = None,
        cpu_bootstrap_window_s: float = 0.08,
        allow_unmeasured_disk_fallback: bool = True,
        sample_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.max_disk_queue = float(max_disk_queue)
        self.max_cpu_pct = float(max_cpu_pct)
        self.min_user_idle_s = max(0.0, float(min_user_idle_s))
        self.consecutive_samples = max(1, int(consecutive_samples))
        self.devices = tuple(devices) if devices is not None else DEFAULT_PHYSICAL_DRIVES
        self.cpu_bootstrap_window_s = max(0.01, float(cpu_bootstrap_window_s))
        self.allow_unmeasured_disk_fallback = bool(allow_unmeasured_disk_fallback)
        self._sample_fn = sample_fn

        self._lock = threading.RLock()
        self._last_win_times: tuple[int, int, int] | None = None
        self._last_proc_stat: tuple[int, int] | None = None
        self._last_cpu_pct: float | None = None
        self._quiet_streak = 0
        self._last_snapshot: QuiescenceSnapshot | None = None

    def _read_win_sys_times(self) -> tuple[int, int, int] | None:
        try:
            idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            return (_ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user))
        except Exception:
            return None

    def _read_cpu_pct(self) -> tuple[float | None, bool]:
        if sys.platform == "win32":
            cur = self._read_win_sys_times()
            if cur is None:
                return None, False
            with self._lock:
                prev = self._last_win_times
                if prev is None:
                    self._last_win_times = cur
                    # Take one brief delta sample so first call returns a real reading
                    time.sleep(self.cpu_bootstrap_window_s)
                    cur2 = self._read_win_sys_times()
                    if cur2 is None:
                        return None, False
                    prev = cur
                    cur = cur2
                di = cur[0] - prev[0]
                dk = cur[1] - prev[1]
                du = cur[2] - prev[2]
                tot = dk + du
                if tot < 100_000:
                    return (self._last_cpu_pct, self._last_cpu_pct is not None)
                self._last_win_times = cur
                pct = max(0.0, min(100.0, (1.0 - (di / float(tot))) * 100.0))
                self._last_cpu_pct = round(pct, 2)
                return self._last_cpu_pct, True

        # POSIX / Linux zero-subprocess fallback via /proc/stat -> getloadavg
        if os.path.exists("/proc/stat"):
            try:
                with open("/proc/stat", "r", encoding="utf-8") as fh:
                    first = fh.readline().split()
                if len(first) >= 5 and first[0] == "cpu":
                    vals = [int(x) for x in first[1:9]]
                    idle_all = vals[3] + (vals[4] if len(vals) > 4 else 0)
                    total = sum(vals)
                    with self._lock:
                        prev_p = self._last_proc_stat
                        self._last_proc_stat = (idle_all, total)
                        if prev_p is not None and total > prev_p[1]:
                            dt = total - prev_p[1]
                            di = idle_all - prev_p[0]
                            pct = max(0.0, min(100.0, (1.0 - (di / float(dt))) * 100.0))
                            self._last_cpu_pct = round(pct, 2)
                            return self._last_cpu_pct, True
            except Exception:
                pass
        try:
            cpus = max(1, os.cpu_count() or 1)
            load1 = os.getloadavg()[0]
            pct = round(min(100.0, (load1 / float(cpus)) * 100.0), 2)
            with self._lock:
                self._last_cpu_pct = pct
            return pct, True
        except Exception:
            return None, False

    def _read_disk_queue(self) -> tuple[float | None, bool, str, dict[str, int | None]]:
        if sys.platform == "win32":
            perf = probe_disk_performance(self.devices)
            per_drive: dict[str, int | None] = {}
            for dev, entry in perf.get("drives", {}).items():
                per_drive[dev] = int(entry["queue_depth"]) if entry.get("measured") else None
            if perf.get("measured_count", 0) > 0 and perf.get("max_queue_depth") is not None:
                return (
                    float(perf["max_queue_depth"]),
                    True,
                    "ioctl_disk_performance",
                    per_drive,
                )
            pdh_q = probe_pdh_disk_queue()
            if pdh_q is not None:
                return pdh_q, True, "pdh", per_drive
            return None, False, "unavailable", per_drive

        linux_q = probe_linux_disk_queue()
        if linux_q is not None:
            return linux_q, True, "proc_diskstats", {}
        return None, False, "unavailable", {}

    def sample(self) -> QuiescenceSnapshot:
        """Capture one zero-subprocess quiescence telemetry snapshot."""
        now = _now()
        if self._sample_fn is not None:
            raw = dict(self._sample_fn())
            cpu_val = raw.get("cpu_pct")
            dq_val = raw.get("disk_queue")
            snap = QuiescenceSnapshot(
                ts=float(raw.get("ts", now)),
                cpu_pct=float(cpu_val) if cpu_val is not None else None,
                cpu_measured=bool(raw.get("cpu_measured", cpu_val is not None)),
                disk_queue=float(dq_val) if dq_val is not None else None,
                disk_queue_measured=bool(raw.get("disk_queue_measured", dq_val is not None)),
                disk_queue_source=str(raw.get("disk_queue_source", "injected")),
                per_drive_queue=dict(raw.get("per_drive_queue", {})),
                user_idle_s=(
                    float(raw["user_idle_s"]) if raw.get("user_idle_s") is not None else None
                ),
                avail_ram_gib=(
                    float(raw["avail_ram_gib"]) if raw.get("avail_ram_gib") is not None else None
                ),
            )
            with self._lock:
                self._last_snapshot = snap
            return snap

        cpu_pct, cpu_measured = self._read_cpu_pct()
        disk_q, dq_measured, dq_src, per_drive = self._read_disk_queue()
        idle_s = probe_user_idle_seconds()
        mem = probe_memory_status()
        snap = QuiescenceSnapshot(
            ts=now,
            cpu_pct=cpu_pct,
            cpu_measured=cpu_measured,
            disk_queue=disk_q,
            disk_queue_measured=dq_measured,
            disk_queue_source=dq_src,
            per_drive_queue=per_drive,
            user_idle_s=idle_s,
            avail_ram_gib=mem.get("avail_ram_gib"),
        )
        with self._lock:
            self._last_snapshot = snap
        return snap

    def check(
        self,
        *,
        max_cpu_pct: float | None = None,
        max_disk_queue: float | None = None,
        min_user_idle_s: float | None = None,
    ) -> dict[str, Any]:
        """Evaluate whether host CPU, disk queue, and optional user idle satisfy quiescence."""
        cpu_lim = self.max_cpu_pct if max_cpu_pct is None else float(max_cpu_pct)
        dq_lim = self.max_disk_queue if max_disk_queue is None else float(max_disk_queue)
        idle_req = self.min_user_idle_s if min_user_idle_s is None else max(0.0, float(min_user_idle_s))

        snap = self.sample()
        reasons: list[str] = []

        if snap.cpu_measured and snap.cpu_pct is not None:
            cpu_ok = snap.cpu_pct < cpu_lim
            if not cpu_ok:
                reasons.append(f"cpu_busy:{snap.cpu_pct:.1f}%>={cpu_lim:.1f}%")
        else:
            cpu_ok = False
            reasons.append("cpu_unmeasured")

        degraded_disk_probe = False
        if snap.disk_queue_measured and snap.disk_queue is not None:
            disk_ok = snap.disk_queue < dq_lim
            if not disk_ok:
                reasons.append(f"disk_queue_busy:{snap.disk_queue:.2f}>={dq_lim:.2f}")
        elif self.allow_unmeasured_disk_fallback:
            disk_ok = True
            degraded_disk_probe = True
            reasons.append("disk_queue_unmeasured_fallback")
        else:
            disk_ok = False
            degraded_disk_probe = True
            reasons.append("disk_queue_unmeasured")

        if idle_req <= 0.0:
            idle_ok = True
        elif snap.user_idle_s is not None:
            idle_ok = snap.user_idle_s >= idle_req
            if not idle_ok:
                reasons.append(f"user_active:idle={snap.user_idle_s:.1f}s<{idle_req:.1f}s")
        else:
            # On non-Windows where GetLastInputInfo is absent, require explicit idle only if available
            idle_ok = sys.platform != "win32"
            if not idle_ok:
                reasons.append("user_idle_unmeasured")

        instant_quiet = cpu_ok and disk_ok and idle_ok
        with self._lock:
            if instant_quiet:
                self._quiet_streak += 1
            else:
                self._quiet_streak = 0
            streak = self._quiet_streak

        quiet = instant_quiet and (streak >= self.consecutive_samples)
        if instant_quiet and not quiet:
            reasons.append(f"stabilizing:{streak}/{self.consecutive_samples}")

        return {
            "quiet": quiet,
            "instant_quiet": instant_quiet,
            "streak": streak,
            "required_streak": self.consecutive_samples,
            "cpu_ok": cpu_ok,
            "disk_ok": disk_ok,
            "idle_ok": idle_ok,
            "degraded_disk_probe": degraded_disk_probe,
            "thresholds": {
                "max_cpu_pct": cpu_lim,
                "max_disk_queue": dq_lim,
                "min_user_idle_s": idle_req,
            },
            "reasons": reasons,
            "snapshot": snap.to_dict(),
        }

    def wait_until_quiet(
        self,
        *,
        timeout_s: float = 30.0,
        poll_interval_s: float = 0.25,
        max_cpu_pct: float | None = None,
        max_disk_queue: float | None = None,
        min_user_idle_s: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Wait up to ``timeout_s`` until quiescence holds (zero subprocesses)."""
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        attempts = 0
        last_res: dict[str, Any] = {}
        while True:
            attempts += 1
            last_res = self.check(
                max_cpu_pct=max_cpu_pct,
                max_disk_queue=max_disk_queue,
                min_user_idle_s=min_user_idle_s,
            )
            if last_res["quiet"]:
                last_res["attempts"] = attempts
                last_res["timed_out"] = False
                return last_res
            if time.monotonic() >= deadline:
                last_res["attempts"] = attempts
                last_res["timed_out"] = True
                return last_res
            if stop_event is not None:
                if stop_event.wait(poll_interval_s):
                    last_res["attempts"] = attempts
                    last_res["timed_out"] = True
                    last_res["cancelled"] = True
                    return last_res
            else:
                time.sleep(poll_interval_s)

    def reset_streak(self) -> None:
        with self._lock:
            self._quiet_streak = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_disk_queue": self.max_disk_queue,
                "max_cpu_pct": self.max_cpu_pct,
                "min_user_idle_s": self.min_user_idle_s,
                "consecutive_samples": self.consecutive_samples,
                "quiet_streak": self._quiet_streak,
                "last_snapshot": self._last_snapshot.to_dict() if self._last_snapshot else None,
            }


# ---------------------------------------------------------------------------
# BootWaveManifest (Waves 0–3 Declarative Configuration)
# ---------------------------------------------------------------------------


@dataclass
class WaveServiceSpec:
    name: str
    wave: int
    kind: str  # "essential" | "quiescence_daemon" | "ghost_port" | "post_settled_sync"
    command: list[str] = field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    listen_port: int | None = None
    backend_port: int | None = None
    idle_timeout_s: float = 900.0
    wake_timeout_s: float = 8.0
    min_user_idle_s: float = 0.0
    max_cpu_pct: float | None = None
    max_disk_queue: float | None = None
    dev_drive_preferred: bool = False
    enabled: bool = True
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "wave": int(self.wave),
            "kind": self.kind,
            "command": list(self.command),
            "cwd": self.cwd,
            "env": dict(self.env),
            "listen_port": self.listen_port,
            "backend_port": self.backend_port,
            "idle_timeout_s": float(self.idle_timeout_s),
            "wake_timeout_s": float(self.wake_timeout_s),
            "min_user_idle_s": float(self.min_user_idle_s),
            "max_cpu_pct": self.max_cpu_pct,
            "max_disk_queue": self.max_disk_queue,
            "dev_drive_preferred": bool(self.dev_drive_preferred),
            "enabled": bool(self.enabled),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WaveServiceSpec":
        return cls(
            name=str(data["name"]),
            wave=int(data["wave"]),
            kind=str(data["kind"]),
            command=[str(x) for x in data.get("command", [])],
            cwd=str(data["cwd"]) if data.get("cwd") is not None else None,
            env={str(k): str(v) for k, v in dict(data.get("env", {})).items()},
            listen_port=int(data["listen_port"]) if data.get("listen_port") is not None else None,
            backend_port=int(data["backend_port"]) if data.get("backend_port") is not None else None,
            idle_timeout_s=float(data.get("idle_timeout_s", 900.0)),
            wake_timeout_s=float(data.get("wake_timeout_s", 8.0)),
            min_user_idle_s=float(data.get("min_user_idle_s", 0.0)),
            max_cpu_pct=float(data["max_cpu_pct"]) if data.get("max_cpu_pct") is not None else None,
            max_disk_queue=(
                float(data["max_disk_queue"]) if data.get("max_disk_queue") is not None else None
            ),
            dev_drive_preferred=bool(data.get("dev_drive_preferred", False)),
            enabled=bool(data.get("enabled", True)),
            notes=str(data.get("notes", "")),
        )


@dataclass
class BootWaveManifest:
    schema_version: str = "1.0"
    host_profile: str = "win-desktop"
    auto_activated: bool = False  # Law 6 invariant: Shadow/Dry-Run by default
    services: list[WaveServiceSpec] = field(default_factory=list)

    def services_for_wave(self, wave: int, *, enabled_only: bool = True) -> list[WaveServiceSpec]:
        return [
            s
            for s in self.services
            if int(s.wave) == int(wave) and (not enabled_only or s.enabled)
        ]

    def get_service(self, name: str) -> WaveServiceSpec | None:
        for s in self.services:
            if s.name == name:
                return s
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "host_profile": self.host_profile,
            "auto_activated": bool(self.auto_activated),
            "services": [s.to_dict() for s in self.services],
        }

    def manifest_sha256(self) -> str:
        return _sha256_json(self.to_dict())

    def save(self, path: str | Path) -> Path:
        payload = self.to_dict()
        payload["manifest_sha256"] = self.manifest_sha256()
        return _atomic_write_json(Path(path), payload)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BootWaveManifest":
        return cls(
            schema_version=str(data.get("schema_version", "1.0")),
            host_profile=str(data.get("host_profile", "win-desktop")),
            auto_activated=bool(data.get("auto_activated", False)),
            services=[WaveServiceSpec.from_dict(item) for item in data.get("services", [])],
        )

    @classmethod
    def load(cls, path: str | Path) -> "BootWaveManifest":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)

    @classmethod
    def default_win_desktop_manifest(cls) -> "BootWaveManifest":
        """Canonical 4-wave boot plan for win-desktop (i5-11400, NVMe C:, HDD E:, ReFS V:)."""
        return cls(
            schema_version="1.0",
            host_profile="win-desktop",
            auto_activated=False,
            services=[
                # Wave 0: Essential T+0s (never gated or deferred)
                WaveServiceSpec(
                    name="unikey",
                    wave=0,
                    kind="essential",
                    notes="Vietnamese IME; lightweight essential logon utility.",
                ),
                WaveServiceSpec(
                    name="tailscale",
                    wave=0,
                    kind="essential",
                    notes="Protected mesh overlay connecting win-desktop <-> svhome; never set Manual.",
                ),
                WaveServiceSpec(
                    name="chimera-anchor",
                    wave=0,
                    kind="essential",
                    listen_port=9780,
                    notes="CHIMERA-TP sovereign anchor (:9780, <80 MiB RSS).",
                ),
                # Wave 1: Quiescence-gated core daemons (Disk Queue < 1.0 & CPU < 25%)
                WaveServiceSpec(
                    name="local-relay",
                    wave=1,
                    kind="quiescence_daemon",
                    command=["node", r"V:\ch-relay\local-relay\src\server.js", "daemon"],
                    cwd=r"V:\ch-relay\local-relay",
                    listen_port=12500,
                    dev_drive_preferred=True,
                    notes="Preferred on V:\\ ReFS Dev Drive (Async Defender) to avoid HDD E: cold ESM storm.",
                ),
                # Wave 2: Ghost-Port Socket Activation (0 CPU / 0 RAM when idle via SocketActivationProxy)
                WaveServiceSpec(
                    name="ricoh-office-dispatch",
                    wave=2,
                    kind="ghost_port",
                    listen_port=8463,
                    backend_port=18463,
                    idle_timeout_s=900.0,
                    notes="Replaces 24/7 RicohMP3352_OfficeDispatch logon task; wakes <100ms on TCP connect.",
                ),
                WaveServiceSpec(
                    name="ricoh-print-dashboard",
                    wave=2,
                    kind="ghost_port",
                    listen_port=8766,
                    backend_port=18766,
                    idle_timeout_s=900.0,
                    notes="Replaces 24/7 RicohMP3352_PrintDashboard logon task; reaps back to 0 RAM after 15m idle.",
                ),
                WaveServiceSpec(
                    name="lavitak-websk",
                    wave=2,
                    kind="ghost_port",
                    cwd=r"V:\webSK",
                    listen_port=8780,
                    backend_port=18780,
                    idle_timeout_s=900.0,
                    dev_drive_preferred=True,
                    notes="Replaces LavitakLoopback8780 logon task (E:\\DEV\\webSK -> V:\\ ReFS).",
                ),
                WaveServiceSpec(
                    name="sta-hr-gateway",
                    wave=2,
                    kind="ghost_port",
                    cwd=r"V:\HR-STA",
                    listen_port=8790,
                    backend_port=18790,
                    idle_timeout_s=900.0,
                    dev_drive_preferred=True,
                    notes="Replaces STA-HR-Gateway-Local logon task; on-demand wake + 15m idle reaper.",
                ),
                WaveServiceSpec(
                    name="windows-mcp",
                    wave=2,
                    kind="ghost_port",
                    listen_port=8000,
                    backend_port=18000,
                    idle_timeout_s=900.0,
                    notes="Replaces 24/7 windows-mcp-server (eliminates 43.8s idle CPU + ShadowPlay/DXCache handles).",
                ),
                # Wave 3: Post-settled / user-idle cloud sync
                WaveServiceSpec(
                    name="onedrive-sync",
                    wave=3,
                    kind="post_settled_sync",
                    min_user_idle_s=120.0,
                    max_cpu_pct=20.0,
                    max_disk_queue=1.0,
                    notes="Deferred until boot settled and user idle >= 120s so HDD E: and NVMe C: stay uncontended.",
                ),
                WaveServiceSpec(
                    name="google-drive-fs",
                    wave=3,
                    kind="post_settled_sync",
                    min_user_idle_s=180.0,
                    max_cpu_pct=20.0,
                    max_disk_queue=1.0,
                    notes="Staggered after OneDrive so dual cloud-sync engines never thrash concurrently.",
                ),
            ],
        )


# ---------------------------------------------------------------------------
# GhostPortRegistry (Live Wrapper over prometheus.SocketActivationProxy)
# ---------------------------------------------------------------------------


@dataclass
class _GhostEntry:
    spec: WaveServiceSpec
    proxy: Any  # SocketActivationProxy (lazy-imported)
    proc_holder: dict[str, subprocess.Popen[Any] | None]
    started: bool = False


class GhostPortRegistry:
    """Live Ghost-Port Socket Activation registry backed by ``prometheus.SocketActivationProxy``.

    Lazily imports ``SocketActivationProxy`` only when a service is actually registered,
    preserving 0 B boot RSS until activated. All command-backed backends are spawned with
    ``CREATE_NO_WINDOW`` on Windows and cleanly terminated on idle sleep (0 CPU / 0 RAM).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, _GhostEntry] = {}

    @staticmethod
    def _load_proxy_cls() -> Any:
        # Lazy import to avoid loading prometheus.py unless Ghost-Port activation is used.
        from chimera_tp.platform.prometheus import SocketActivationProxy

        return SocketActivationProxy

    def _make_subprocess_hooks(
        self,
        spec: WaveServiceSpec,
        holder: dict[str, subprocess.Popen[Any] | None],
    ) -> tuple[Callable[[], bool], Callable[[], None]]:
        def _start_backend() -> bool:
            if not spec.command:
                return False
            existing = holder.get("proc")
            if existing is not None and existing.poll() is None:
                return True
            env = os.environ.copy()
            env.update(spec.env)
            if spec.backend_port is not None:
                env.setdefault("PORT", str(spec.backend_port))
                env.setdefault("CHIMERA_BACKEND_PORT", str(spec.backend_port))
            proc = subprocess.Popen(
                list(spec.command),
                cwd=spec.cwd or None,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_win_creationflags(),
            )
            holder["proc"] = proc
            return True

        def _stop_backend() -> None:
            proc = holder.get("proc")
            holder["proc"] = None
            if proc is None:
                return
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            except OSError:
                pass

        return _start_backend, _stop_backend

    def register(
        self,
        spec: WaveServiceSpec,
        *,
        start_backend_fn: Callable[[], bool] | None = None,
        stop_backend_fn: Callable[[], None] | None = None,
        auto_start: bool = False,
    ) -> dict[str, Any]:
        if spec.backend_port is None:
            raise ValueError(f"Ghost-Port spec {spec.name!r} requires a non-None backend_port")
        listen_port = 0 if spec.listen_port is None else int(spec.listen_port)
        proxy_cls = self._load_proxy_cls()
        holder: dict[str, subprocess.Popen[Any] | None] = {"proc": None}

        if start_backend_fn is None or stop_backend_fn is None:
            sub_start, sub_stop = self._make_subprocess_hooks(spec, holder)
            start_fn = start_backend_fn or sub_start
            stop_fn = stop_backend_fn or sub_stop
        else:
            start_fn = start_backend_fn
            stop_fn = stop_backend_fn

        proxy = proxy_cls(
            name=spec.name,
            listen_port=listen_port,
            backend_port=int(spec.backend_port),
            start_backend_fn=start_fn,
            stop_backend_fn=stop_fn,
            idle_timeout_s=float(spec.idle_timeout_s),
            wake_timeout_s=float(spec.wake_timeout_s),
        )
        entry = _GhostEntry(spec=spec, proxy=proxy, proc_holder=holder, started=False)
        with self._lock:
            old = self._entries.get(spec.name)
            if old is not None:
                try:
                    old.proxy.close()
                except Exception:
                    pass
            self._entries[spec.name] = entry
            if auto_start:
                bound_port = int(proxy.start())
                entry.started = True
                return {
                    "ok": True,
                    "name": spec.name,
                    "started": True,
                    "listen_port": bound_port,
                    "backend_port": int(spec.backend_port),
                }
        return {
            "ok": True,
            "name": spec.name,
            "started": False,
            "listen_port": listen_port,
            "backend_port": int(spec.backend_port),
        }

    def start_proxy(self, name: str) -> int:
        with self._lock:
            entry = self._entries.get(name)
            if entry is None:
                raise KeyError(f"Unknown Ghost-Port service: {name!r}")
            if not entry.started:
                port = int(entry.proxy.start())
                entry.started = True
                return port
            return int(entry.proxy.listen_port)

    def stop_proxy(self, name: str) -> bool:
        with self._lock:
            entry = self._entries.get(name)
            if entry is None:
                return False
            try:
                entry.proxy.close()
            finally:
                entry.started = False
            return True

    def start_all(self) -> dict[str, int]:
        ports: dict[str, int] = {}
        with self._lock:
            for name in list(self._entries.keys()):
                ports[name] = self.start_proxy(name)
        return ports

    def get_proxy(self, name: str) -> Any | None:
        with self._lock:
            entry = self._entries.get(name)
            return entry.proxy if entry is not None else None

    def status(self) -> dict[str, Any]:
        with self._lock:
            services: dict[str, Any] = {}
            awake = 0
            sleeping = 0
            for name, entry in self._entries.items():
                st = entry.proxy.status()
                st["started"] = entry.started
                st["dev_drive_preferred"] = entry.spec.dev_drive_preferred
                services[name] = st
                if st.get("backend_awake"):
                    awake += 1
                else:
                    sleeping += 1
            return {
                "ok": True,
                "registered": len(services),
                "awake_backends": awake,
                "sleeping_backends": sleeping,
                "services": services,
            }

    def close(self) -> None:
        with self._lock:
            for entry in list(self._entries.values()):
                try:
                    entry.proxy.close()
                except Exception:
                    pass
                entry.started = False
            self._entries.clear()


# ---------------------------------------------------------------------------
# ChronoStaggerConductor (Organ 4+5 Boot Orchestrator)
# ---------------------------------------------------------------------------


class ChronoStaggerConductor:
    """Orchestrates Waves 0–3 with quiescence gating and zero-idle Ghost-Port activation.

    Law 6 compliance: ``auto_activated=False`` by default; live launches and socket binds
    only happen when explicitly activated (``auto_activated=True`` or ``dry_run=False``).
    """

    def __init__(
        self,
        *,
        manifest: BootWaveManifest | None = None,
        gate: QuiescenceGate | None = None,
        ghost_registry: GhostPortRegistry | None = None,
        auto_activated: bool = False,
        launcher_fn: Callable[[WaveServiceSpec], dict[str, Any]] | None = None,
    ) -> None:
        self.manifest = manifest or BootWaveManifest.default_win_desktop_manifest()
        self.gate = gate or QuiescenceGate()
        self.ghost_registry = ghost_registry or GhostPortRegistry()
        self.auto_activated = bool(auto_activated)
        self._launcher_fn = launcher_fn

        self._lock = threading.RLock()
        self._wave_history: dict[int, dict[str, Any]] = {}
        self._launched: dict[str, dict[str, Any]] = {}
        self._spawned_procs: list[subprocess.Popen[Any]] = []
        self._ghost_hooks: dict[
            str, tuple[Callable[[], bool] | None, Callable[[], None] | None]
        ] = {}

    def register_ghost_hooks(
        self,
        name: str,
        *,
        start_backend_fn: Callable[[], bool] | None = None,
        stop_backend_fn: Callable[[], None] | None = None,
    ) -> None:
        """Attach custom Python start/stop hooks for a Wave 2 Ghost-Port recipe."""
        with self._lock:
            self._ghost_hooks[name] = (start_backend_fn, stop_backend_fn)

    def _default_launch(self, spec: WaveServiceSpec) -> dict[str, Any]:
        if not spec.command:
            return {
                "name": spec.name,
                "action": "declarative_managed",
                "launched": False,
                "reason": "no_command_configured",
            }
        env = os.environ.copy()
        env.update(spec.env)
        proc = subprocess.Popen(
            list(spec.command),
            cwd=spec.cwd or None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_win_creationflags(),
        )
        with self._lock:
            self._spawned_procs.append(proc)
        return {
            "name": spec.name,
            "action": "spawned",
            "launched": True,
            "pid": int(proc.pid),
            "creationflags": _win_creationflags(),
        }

    def plan(self) -> dict[str, Any]:
        """Return a zero-side-effect execution plan for Waves 0–3."""
        waves_summary: dict[str, list[dict[str, Any]]] = {}
        for w in (0, 1, 2, 3):
            waves_summary[f"wave_{w}"] = [
                {
                    "name": s.name,
                    "kind": s.kind,
                    "listen_port": s.listen_port,
                    "backend_port": s.backend_port,
                    "idle_timeout_s": s.idle_timeout_s,
                    "min_user_idle_s": s.min_user_idle_s,
                    "dev_drive_preferred": s.dev_drive_preferred,
                    "enabled": s.enabled,
                }
                for s in self.manifest.services_for_wave(w, enabled_only=False)
            ]
        return {
            "ok": True,
            "organ": ORGAN_NAME,
            "auto_activated": self.auto_activated,
            "manifest_sha256": self.manifest.manifest_sha256(),
            "host_profile": self.manifest.host_profile,
            "waves": waves_summary,
            "gate_config": {
                "max_disk_queue": self.gate.max_disk_queue,
                "max_cpu_pct": self.gate.max_cpu_pct,
                "consecutive_samples": self.gate.consecutive_samples,
            },
        }

    def step_wave(
        self,
        wave: int,
        *,
        dry_run: bool | None = None,
        wait_for_quiescence_s: float = 0.0,
    ) -> dict[str, Any]:
        """Evaluate and optionally execute one boot wave (0, 1, 2, or 3)."""
        effective_dry_run = (not self.auto_activated) if dry_run is None else bool(dry_run)
        specs = self.manifest.services_for_wave(wave, enabled_only=True)
        ts = _now()

        if wave == 0:
            # Wave 0: Essential services admitted immediately without quiescence delay.
            results = []
            for spec in specs:
                if effective_dry_run:
                    res = {
                        "name": spec.name,
                        "action": "dry_run_admit_essential",
                        "launched": False,
                    }
                else:
                    res = (self._launcher_fn or self._default_launch)(spec)
                    with self._lock:
                        self._launched[spec.name] = res
                results.append(res)
            outcome = {
                "ok": True,
                "wave": 0,
                "dry_run": effective_dry_run,
                "admitted": True,
                "status": "admitted_essential",
                "services": results,
                "ts": ts,
            }
            with self._lock:
                self._wave_history[0] = outcome
            return outcome

        if wave == 2:
            # Wave 2: Ghost-Port Socket Activation (binds lightweight listener only -> 0 backend boot storm).
            results = []
            for spec in specs:
                if effective_dry_run:
                    port_free = (
                        is_loopback_port_available(spec.listen_port)
                        if spec.listen_port
                        else True
                    )
                    res = {
                        "name": spec.name,
                        "action": "dry_run_arm_ghost_port",
                        "listen_port": spec.listen_port,
                        "backend_port": spec.backend_port,
                        "idle_timeout_s": spec.idle_timeout_s,
                        "loopback_port_free": port_free,
                        "backend_awake": False,
                    }
                else:
                    start_fn, stop_fn = self._ghost_hooks.get(spec.name, (None, None))
                    reg = self.ghost_registry.register(
                        spec,
                        start_backend_fn=start_fn,
                        stop_backend_fn=stop_fn,
                        auto_start=True,
                    )
                    res = {
                        "name": spec.name,
                        "action": "armed_ghost_port",
                        "listen_port": reg["listen_port"],
                        "backend_port": reg["backend_port"],
                        "idle_timeout_s": spec.idle_timeout_s,
                        "backend_awake": False,
                    }
                    with self._lock:
                        self._launched[spec.name] = res
                results.append(res)
            outcome = {
                "ok": True,
                "wave": 2,
                "dry_run": effective_dry_run,
                "admitted": True,
                "status": "armed_ghost_ports" if not effective_dry_run else "dry_run_ghost_ports",
                "services": results,
                "ts": ts,
            }
            with self._lock:
                self._wave_history[2] = outcome
            return outcome

        if wave in (1, 3):
            # Wave 1 requires quiescence; Wave 3 additionally requires user idle >= spec.min_user_idle_s.
            min_idle = 0.0
            if wave == 3 and specs:
                min_idle = min(float(s.min_user_idle_s) for s in specs)
            max_cpu_vals = [s.max_cpu_pct for s in specs if s.max_cpu_pct is not None]
            max_dq_vals = [s.max_disk_queue for s in specs if s.max_disk_queue is not None]
            eff_max_cpu = min(max_cpu_vals) if max_cpu_vals else None
            eff_max_dq = min(max_dq_vals) if max_dq_vals else None

            if wait_for_quiescence_s > 0.0:
                gate_res = self.gate.wait_until_quiet(
                    timeout_s=wait_for_quiescence_s,
                    max_cpu_pct=eff_max_cpu,
                    max_disk_queue=eff_max_dq,
                    min_user_idle_s=min_idle,
                )
            else:
                gate_res = self.gate.check(
                    max_cpu_pct=eff_max_cpu,
                    max_disk_queue=eff_max_dq,
                    min_user_idle_s=min_idle,
                )

            if not gate_res["quiet"]:
                outcome = {
                    "ok": True,
                    "wave": wave,
                    "dry_run": effective_dry_run,
                    "admitted": False,
                    "status": "deferred_quiescence",
                    "gate": gate_res,
                    "services": [
                        {"name": s.name, "action": "deferred", "launched": False} for s in specs
                    ],
                    "ts": ts,
                }
                with self._lock:
                    self._wave_history[wave] = outcome
                return outcome

            # Gate is quiet; filter per-service idle threshold for Wave 3.
            snap_idle = gate_res["snapshot"].get("user_idle_s")
            results = []
            for spec in specs:
                if (
                    wave == 3
                    and spec.min_user_idle_s > 0.0
                    and snap_idle is not None
                    and float(snap_idle) < float(spec.min_user_idle_s)
                ):
                    results.append(
                        {
                            "name": spec.name,
                            "action": "deferred_user_idle",
                            "launched": False,
                            "required_idle_s": spec.min_user_idle_s,
                            "observed_idle_s": snap_idle,
                        }
                    )
                    continue
                if effective_dry_run:
                    results.append(
                        {
                            "name": spec.name,
                            "action": f"dry_run_admit_wave_{wave}",
                            "launched": False,
                        }
                    )
                else:
                    res = (self._launcher_fn or self._default_launch)(spec)
                    with self._lock:
                        self._launched[spec.name] = res
                    results.append(res)

            outcome = {
                "ok": True,
                "wave": wave,
                "dry_run": effective_dry_run,
                "admitted": True,
                "status": f"admitted_wave_{wave}" if not effective_dry_run else f"dry_run_wave_{wave}",
                "gate": gate_res,
                "services": results,
                "ts": ts,
            }
            with self._lock:
                self._wave_history[wave] = outcome
            return outcome

        raise ValueError(f"Unsupported boot wave {wave!r}; expected 0, 1, 2, or 3")

    def run_orchestration(
        self,
        *,
        waves: Sequence[int] = (0, 1, 2, 3),
        dry_run: bool | None = None,
        wait_for_quiescence_s: float = 0.0,
    ) -> dict[str, Any]:
        """Run a multi-wave orchestration pass in order."""
        effective_dry_run = (not self.auto_activated) if dry_run is None else bool(dry_run)
        per_wave: dict[str, Any] = {}
        for w in waves:
            per_wave[f"wave_{int(w)}"] = self.step_wave(
                int(w),
                dry_run=effective_dry_run,
                wait_for_quiescence_s=wait_for_quiescence_s,
            )
        return {
            "ok": True,
            "organ": ORGAN_NAME,
            "auto_activated": self.auto_activated,
            "dry_run": effective_dry_run,
            "manifest_sha256": self.manifest.manifest_sha256(),
            "waves": per_wave,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "organ": ORGAN_NAME,
                "auto_activated": self.auto_activated,
                "manifest_sha256": self.manifest.manifest_sha256(),
                "waves_recorded": sorted(self._wave_history.keys()),
                "launched_count": len(self._launched),
                "quiescence": self.gate.status(),
                "ghost_ports": self.ghost_registry.status(),
            }

    def close(self) -> None:
        self.ghost_registry.close()
        with self._lock:
            for proc in self._spawned_procs:
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            self._spawned_procs.clear()


__all__ = [
    "BootWaveManifest",
    "ChronoStaggerConductor",
    "DEFAULT_PHYSICAL_DRIVES",
    "GhostPortRegistry",
    "IOCTL_DISK_PERFORMANCE",
    "ORGAN_NAME",
    "QuiescenceGate",
    "QuiescenceSnapshot",
    "WaveServiceSpec",
    "is_loopback_port_available",
    "parse_disk_performance_buffer",
    "probe_disk_performance",
    "probe_linux_disk_queue",
    "probe_memory_status",
    "probe_pdh_disk_queue",
    "probe_user_idle_seconds",
]
