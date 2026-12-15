"""CHIMERA Omega-Spine: Kernel Iron Cage + Singleflight Command Deduplicator.

Provides zero-conhost, CPU/QoS-governed subprocess execution and process-level
isolation so heavy agent builds/tests never starve interactive UI/DWM/T3/Tquota
threads, plus cross-agent singleflight coalescing & TTL caching (< 2 ms hits).

100% Python stdlib; graceful no-op fallbacks on permission errors or non-Windows.
"""

from __future__ import annotations

import collections
import copy
import ctypes
from ctypes import wintypes
import errno
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable


_IS_WIN = os.name == "nt"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if _IS_WIN else 0


def resolve_console_python(exe: str | os.PathLike[str] | None) -> str:
    """On Windows, map `pythonw.exe` -> sibling `python.exe` so caged subprocesses
    run with `CREATE_NO_WINDOW` (0 console flash) AND valid stdio handles (0 `[WinError 6]`).
    """
    raw = str(exe or "").strip()
    if not raw or not _IS_WIN:
        return raw
    try:
        p = Path(raw)
        if p.name.lower() == "pythonw.exe":
            sibling = p.with_name("python.exe")
            if sibling.is_file():
                return str(sibling)
    except Exception:
        pass
    return raw

# Win32 constants
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SET_INFORMATION = 0x0200
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
_NORMAL_PRIORITY_CLASS = 0x00000020

_PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
_PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
_PROCESS_INFORMATION_POWER_THROTTLING = 4

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION = 15
_JOB_OBJECT_CPU_RATE_CONTROL_ENABLE = 0x1
_JOB_OBJECT_CPU_RATE_CONTROL_WEIGHT_BASED = 0x2
_JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP = 0x4

_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_ROYAL_UI_NAMES = frozenset({
    "dwm.exe",
    "explorer.exe",
    "csrss.exe",
    "winlogon.exe",
    "t3.exe",
    "tquota.exe",
    "antigravity.exe",
    "code.exe",
    "electron.exe",
    "cursor.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "windowsterminal.exe",
})

_DEFAULT_WORKER_TARGETS = (
    "dotnet.exe",
    "msbuild.exe",
    "vbcscompiler.exe",
    "csc.exe",
    "cargo.exe",
    "rustc.exe",
    "cl.exe",
    "link.exe",
    "pytest.exe",
    "mypy.exe",
    "ruff.exe",
)


if _IS_WIN:
    class _ProcessPowerThrottlingState(ctypes.Structure):
        _fields_ = [
            ("Version", wintypes.DWORD),
            ("ControlMask", wintypes.DWORD),
            ("StateMask", wintypes.DWORD),
        ]

    class _JobBasicLimitInfo(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JobExtendedLimitInfo(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobBasicLimitInfo),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _JobCpuRateControlInfo(ctypes.Structure):
        _fields_ = [
            ("ControlFlags", wintypes.DWORD),
            ("CpuRate", wintypes.DWORD),
        ]

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    class _FileTime(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class _ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]


def _load_kernel32() -> Any:
    if not _IS_WIN:
        return None
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE
    dword = wintypes.DWORD
    sigs = (
        ("GetCurrentProcess", handle, []),
        ("IsProcessInJob", wintypes.BOOL, [handle, handle, ctypes.POINTER(wintypes.BOOL)]),
        ("OpenProcess", handle, [dword, wintypes.BOOL, dword]),
        ("CloseHandle", wintypes.BOOL, [handle]),
        ("SetPriorityClass", wintypes.BOOL, [handle, dword]),
        ("SetProcessAffinityMask", wintypes.BOOL, [handle, ctypes.c_size_t]),
        ("SetProcessInformation", wintypes.BOOL, [handle, ctypes.c_int, ctypes.c_void_p, dword]),
        ("CreateJobObjectW", handle, [ctypes.c_void_p, wintypes.LPCWSTR]),
        ("SetInformationJobObject", wintypes.BOOL, [handle, ctypes.c_int, ctypes.c_void_p, dword]),
        ("AssignProcessToJobObject", wintypes.BOOL, [handle, handle]),
        ("TerminateJobObject", wintypes.BOOL, [handle, wintypes.UINT]),
        ("CreateToolhelp32Snapshot", handle, [dword, dword]),
        ("Process32FirstW", wintypes.BOOL, [handle, ctypes.POINTER(_ProcessEntry32W)]),
        ("Process32NextW", wintypes.BOOL, [handle, ctypes.POINTER(_ProcessEntry32W)]),
        ("GetExitCodeProcess", wintypes.BOOL, [handle, ctypes.POINTER(dword)]),
        ("GlobalMemoryStatusEx", wintypes.BOOL, [ctypes.POINTER(_MemoryStatusEx)]),
        (
            "GetSystemTimes",
            wintypes.BOOL,
            [
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
            ],
        ),
        (
            "GetProcessTimes",
            wintypes.BOOL,
            [
                handle,
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
            ],
        ),
        ("K32GetProcessMemoryInfo", wintypes.BOOL, [handle, ctypes.POINTER(_ProcessMemoryCounters), dword]),
        ("K32EmptyWorkingSet", wintypes.BOOL, [handle]),
    )
    for fn_name, restype, argtypes in sigs:
        fn = getattr(api, fn_name, None)
        if fn is not None:
            fn.restype = restype
            fn.argtypes = argtypes
    return api


_KERNEL32 = _load_kernel32()

_CRYO_RENDERER_FAMILIES = frozenset({
    "chrome.exe",
    "msedge.exe",
    "msedgewebview2.exe",
    "electron.exe",
    "chatgpt.exe",
    "t3 code (beta).exe",
    "olk.exe",
    "deepseek harness.exe",
    "firefox.exe",
})

_CRYO_NEVER_TOUCH = frozenset({
    "acad.exe",
    "accoreconsole.exe",
    "dwm.exe",
    "explorer.exe",
    "csrss.exe",
    "winlogon.exe",
    "lsass.exe",
    "services.exe",
    "svchost.exe",
    "python.exe",
    "pythonw.exe",
    "node.exe",
    "agy.exe",
    "codex.exe",
    "devenv.exe",
    "rider64.exe",
    "sqlservr.exe",
})


def _foreground_pid_set() -> set[int]:
    """Return foreground window PID so active user windows are NEVER touched by Cryo Sculptor."""
    out: set[int] = set()
    if not _IS_WIN:
        return out
    try:
        u32 = ctypes.windll.user32
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        hwnd = u32.GetForegroundWindow()
        if hwnd:
            fg_pid = wintypes.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
            if fg_pid.value > 0:
                out.add(int(fg_pid.value))
    except Exception:
        pass
    return out


def _creation_ticks(handle: Any) -> int | None:
    created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
    if not _KERNEL32.GetProcessTimes(
        handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
    ):
        return None
    return (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)


def _sweep_candidate(pid: int, ppid: int, exe: str, targets: set[str]) -> bool:
    """An executable name by itself is never evidence of ownership."""
    return (pid > 4 and pid != os.getpid() and ppid == os.getpid()
            and exe in targets and exe not in _ROYAL_UI_NAMES)


def _unmanaged_child(handle: Any, snapshot_ticks: int) -> bool:
    # We hold the same handle for the checks and for applying policy. Reject
    # PIDs recycled since the snapshot, children of a previous parent with
    # our PID, and workers still being attached to a per-launch job.
    child = _creation_ticks(handle)
    parent = _creation_ticks(_KERNEL32.GetCurrentProcess())
    if child is None or parent is None or not parent <= child < snapshot_ticks - 10_000_000:
        return False
    assigned = wintypes.BOOL()
    return bool(_KERNEL32.IsProcessInJob(handle, None, ctypes.byref(assigned)) and not assigned.value)


def _linux_children(proc: Path = Path("/proc")) -> set[int]:
    """Use the kernel's per-thread child lists instead of scanning every process."""
    result = set()
    try:
        for task in (proc / "self/task").iterdir():
            try:
                children = (task / "children").read_text(encoding="ascii")
                result.update(int(s) for s in children.split() if s.isdigit())
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return result


def _linux_child_name(pid: int, proc: Path = Path("/proc")) -> str:
    try:
        fields = (proc / str(pid) / "status").read_text(encoding="utf-8", errors="replace").splitlines()
        info = dict(line.split(":", 1) for line in fields if ":" in line)
        if int(info["PPid"]) == os.getpid():
            return info["Name"].strip().lower()
    except (OSError, KeyError, ValueError):
        pass
    return ""


def _proc_cpu_ticks(handle: Any) -> int | None:
    if not _IS_WIN or _KERNEL32 is None:
        return None
    ft_c, ft_e, ft_k, ft_u = _FileTime(), _FileTime(), _FileTime(), _FileTime()
    if not _KERNEL32.GetProcessTimes(handle, ctypes.byref(ft_c), ctypes.byref(ft_e), ctypes.byref(ft_k), ctypes.byref(ft_u)):
        return None
    k = (int(ft_k.dwHighDateTime) << 32) | int(ft_k.dwLowDateTime)
    u = (int(ft_u.dwHighDateTime) << 32) | int(ft_u.dwLowDateTime)
    return k + u


def _proc_working_set_bytes(handle: Any) -> int:
    if not _IS_WIN or _KERNEL32 is None:
        return 0
    pmc = _ProcessMemoryCounters()
    pmc.cb = ctypes.sizeof(_ProcessMemoryCounters)
    if _KERNEL32.K32GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
        return int(pmc.WorkingSetSize)
    return 0


class _PosixCagedProcess(subprocess.Popen):
    peak_rss_mib: float | None = None

    def _wait4_reap(
        self,
        pid: int,
        wait_flags: int,
        _os=os,
        _fallback_wait4=getattr(os, "wait4", None),
        _platform=sys.platform,
    ) -> tuple[int, int]:
        wait4 = getattr(_os, "wait4", None) or _fallback_wait4
        rpid, status, ru = wait4(pid, wait_flags)
        if rpid == self.pid and ru.ru_maxrss > 0:
            divisor = 1024.0 * 1024.0 if (sys.platform if sys is not None else _platform) == "darwin" else 1024.0
            self.peak_rss_mib = round(ru.ru_maxrss / divisor, 3)
        return rpid, status

    def _try_wait(self, wait_flags: int) -> tuple[int, int]:
        # Let communicate() drain both pipes and enforce its deadline. Capture
        # usage when Popen reaps this child, before waitpid would discard it.
        try:
            return self._wait4_reap(self.pid, wait_flags)
        except OSError:
            # Preserve Popen's fallback for an already-reaped child.
            return super()._try_wait(wait_flags)

    def _internal_poll(
        self,
        _deadstate=None,
        _WNOHANG=getattr(os, "WNOHANG", 1),
        _ECHILD=errno.ECHILD,
        **_kwargs,
    ):
        if self.returncode is None:
            if not self._waitpid_lock.acquire(False):
                return None
            try:
                if self.returncode is not None:
                    return self.returncode
                pid, sts = self._wait4_reap(self.pid, _WNOHANG)
                if pid == self.pid:
                    self._handle_exitstatus(sts)
            except OSError as exc:
                if _deadstate is not None:
                    self.returncode = _deadstate
                elif exc.errno == _ECHILD:
                    self.returncode = 0
            finally:
                self._waitpid_lock.release()
        return self.returncode


def compute_worker_affinity_mask(cpu_count: int | None = None) -> int | None:
    """Return bitmask pinning background build workers away from UI cores.

    When cpu_count >= 6, reserves Cores 0..1 exclusively for UI/DWM/T3/Tquota
    by returning cores 2..N-1. Returns None on small hosts (< 4 cores).
    """
    n = int(cpu_count if cpu_count is not None else (os.cpu_count() or 1))
    n = min(n, 64)
    if n >= 6:
        return ((1 << n) - 1) & ~0x3
    if n >= 4:
        return ((1 << n) - 1) & ~0x1
    return None


def compute_workspace_fingerprint(cwd: str | Path, extra_files: list[str] | None = None) -> str:
    """O(1) stat-based workspace fingerprint (< 1 ms, 0 subprocess spawns)."""
    root = Path(cwd)
    h = hashlib.blake2s(digest_size=10)
    try:
        resolved = root.resolve()
    except OSError:
        resolved = root
    h.update(str(resolved).lower().encode("utf-8", errors="replace"))
    try:
        st = resolved.stat()
        h.update(f"|dir:{st.st_mtime_ns}:{st.st_size}".encode("ascii"))
    except OSError:
        pass

    git_dir = resolved / ".git"
    if git_dir.is_file():
        try:
            raw = git_dir.read_text(encoding="utf-8", errors="ignore").strip()
            if raw.lower().startswith("gitdir:"):
                gd = Path(raw.split(":", 1)[1].strip())
                git_dir = gd if gd.is_absolute() else (resolved / gd)
        except OSError:
            pass
    if git_dir.is_dir():
        head_p = git_dir / "HEAD"
        try:
            head_txt = head_p.read_text(encoding="utf-8", errors="ignore").strip()
            h.update(f"|head:{head_txt}".encode("utf-8", errors="replace"))
            if head_txt.startswith("ref:"):
                ref_rel = head_txt.split(":", 1)[1].strip()
                ref_p = git_dir / ref_rel
                if ref_p.is_file():
                    h.update(f"|ref:{ref_p.read_text(encoding='utf-8', errors='ignore').strip()}".encode("utf-8"))
        except OSError:
            pass
        idx_p = git_dir / "index"
        try:
            ist = idx_p.stat()
            h.update(f"|idx:{ist.st_mtime_ns}:{ist.st_size}".encode("ascii"))
        except OSError:
            pass

    if extra_files:
        for rf in sorted(set(extra_files))[:32]:
            fp = Path(rf) if Path(rf).is_absolute() else (resolved / rf)
            try:
                fst = fp.stat()
                h.update(f"|f:{rf}:{fst.st_mtime_ns}:{fst.st_size}".encode("utf-8", errors="replace"))
            except OSError:
                h.update(f"|f:{rf}:missing".encode("utf-8", errors="replace"))
    return h.hexdigest()


class _InFlight:
    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class SingleflightCommandCache:
    """Coalesces identical concurrent runs and caches rapid repeats (< 2 ms hit)."""

    def __init__(self, ttl_s: float = 3.0, max_entries: int = 64) -> None:
        self.ttl_s = max(0.05, float(ttl_s))
        self.max_entries = max(4, int(max_entries))
        self._lock = threading.Lock()
        self._cache: collections.OrderedDict[str, tuple[float, Any]] = collections.OrderedDict()
        self._entry_ttls: dict[str, float] = {}
        self._inflight: dict[str, _InFlight] = {}
        self._stats = {
            "cache_hits": 0,
            "coalesced_hits": 0,
            "misses": 0,
            "evictions": 0,
        }

    @staticmethod
    def make_key(cwd: str | Path, cmd: str | list[str] | tuple[str, ...], fp: str = "") -> str:
        norm_cwd = str(Path(cwd)).replace("\\", "/").lower()
        if isinstance(cmd, (list, tuple)):
            norm_cmd = "\x00".join(str(x) for x in cmd)
        else:
            norm_cmd = str(cmd)
        raw = f"{norm_cwd}\x1f{norm_cmd}\x1f{fp}".encode("utf-8", errors="replace")
        return hashlib.blake2s(raw, digest_size=16).hexdigest()

    def get(self, key: str, *, ttl_s: float | None = None) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            ts, val = entry
            eff_ttl = float(ttl_s) if ttl_s is not None else self._entry_ttls.get(key, self.ttl_s)
            if (now - ts) > eff_ttl:
                self._cache.pop(key, None)
                self._entry_ttls.pop(key, None)
                return None
            self._cache.move_to_end(key)
            self._stats["cache_hits"] += 1
            return copy.deepcopy(val)

    def put(self, key: str, value: Any, *, ttl_s: float | None = None) -> None:
        now = time.monotonic()
        with self._lock:
            self._cache[key] = (now, copy.deepcopy(value))
            if ttl_s is not None:
                self._entry_ttls[key] = max(0.05, float(ttl_s))
            else:
                self._entry_ttls.pop(key, None)
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                ev_k, _ = self._cache.popitem(last=False)
                self._entry_ttls.pop(ev_k, None)
                self._stats["evictions"] += 1

    def invalidate(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._cache.clear()
                self._entry_ttls.clear()
            else:
                self._cache.pop(key, None)
                self._entry_ttls.pop(key, None)

    def run_or_join(
        self,
        key: str,
        fn: Callable[[], Any],
        *,
        bypass_cache: bool = False,
        ttl_s: float | None = None,
        retain_result: bool = True,
    ) -> tuple[Any, str]:
        """Execute `fn` once for `key`, coalescing concurrent callers and caching result.

        Returns `(result, mode)` where `mode` is `"ttl_cache"`, `"coalesced"`, or `"executed"`.
        """
        now = time.monotonic()
        flight: _InFlight | None = None
        is_owner = False

        with self._lock:
            if not bypass_cache:
                entry = self._cache.get(key)
                if entry is not None:
                    ts, val = entry
                    eff_ttl = float(ttl_s) if ttl_s is not None else self._entry_ttls.get(key, self.ttl_s)
                    if (now - ts) <= eff_ttl:
                        self._cache.move_to_end(key)
                        self._stats["cache_hits"] += 1
                        return copy.deepcopy(val), "ttl_cache"
                    self._cache.pop(key, None)
                    self._entry_ttls.pop(key, None)

            existing = self._inflight.get(key)
            if existing is not None:
                flight = existing
            else:
                flight = _InFlight()
                self._inflight[key] = flight
                self._stats["misses"] += 1
                is_owner = True

        if not is_owner:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            with self._lock:
                self._stats["coalesced_hits"] += 1
            return copy.deepcopy(flight.result), "coalesced"

        try:
            res = fn()
            flight.result = res
            # Never poison singleflight TTL cache with transient timed-out executions
            is_timeout = isinstance(res, dict) and (
                bool(res.get("timed_out")) or int(res.get("exit_code", 0) or 0) == 124
            )
            if retain_result and not is_timeout:
                self.put(key, res, ttl_s=ttl_s)
            return copy.deepcopy(res), "executed"
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            flight.event.set()

    def stats(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            expired = [
                k for k, (ts, _) in self._cache.items()
                if (now - ts) > self._entry_ttls.get(k, self.ttl_s)
            ]
            for k in expired:
                self._cache.pop(k, None)
                self._entry_ttls.pop(k, None)
            hits = int(self._stats["cache_hits"])
            coal = int(self._stats["coalesced_hits"])
            return {
                "ttl_s": self.ttl_s,
                "max_entries": self.max_entries,
                "entries": len(self._cache),
                "inflight": len(self._inflight),
                "cache_hits": hits,
                "coalesced_hits": coal,
                "total_hits": hits + coal,
                "misses": int(self._stats["misses"]),
                "evictions": int(self._stats["evictions"]),
            }


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _IS_WIN and _KERNEL32 is not None:
        h = _KERNEL32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            ok = _KERNEL32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok and code.value == 259)  # STILL_ACTIVE
        finally:
            _KERNEL32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _host_memory_load_pct() -> float:
    if _IS_WIN and _KERNEL32 is not None:
        ms = _MemoryStatusEx()
        ms.dwLength = ctypes.sizeof(_MemoryStatusEx)
        try:
            if _KERNEL32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                return float(ms.dwMemoryLoad)
        except Exception:
            pass
    try:
        mi = Path("/proc/meminfo")
        if mi.is_file():
            tot = 0
            avail = 0
            for line in mi.read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    tot = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail = int(line.split()[1])
            if tot > 0:
                return round((1.0 - (avail / tot)) * 100.0, 1)
    except Exception:
        pass
    return 0.0


def _create_cpu_rate_job(
    cpu_rate_pct: int,
    *,
    kill_on_close: bool = False,
    work_conserving: bool = False,
) -> Any:
    """Create a Win32 Job Object with work-conserving weight or hard CPU rate cap."""
    if not _IS_WIN or _KERNEL32 is None:
        return None
    pct = max(5, min(100, int(cpu_rate_pct)))
    job = _KERNEL32.CreateJobObjectW(None, None)
    if not job:
        return None
    try:
        if kill_on_close:
            ext = _JobExtendedLimitInfo()
            ext.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _KERNEL32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(ext),
                ctypes.sizeof(ext),
            ):
                _KERNEL32.CloseHandle(job)
                return None
        applied_wc = False
        if work_conserving:
            rate = _JobCpuRateControlInfo()
            rate.ControlFlags = _JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | _JOB_OBJECT_CPU_RATE_CONTROL_WEIGHT_BASED
            rate.CpuRate = 2  # Scheduling weight 2 (1..9; normal UI is 5): 100% idle speed, instant yield!
            applied_wc = bool(
                _KERNEL32.SetInformationJobObject(
                    job,
                    _JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION,
                    ctypes.byref(rate),
                    ctypes.sizeof(rate),
                )
            )
        if not applied_wc and pct < 100:
            rate = _JobCpuRateControlInfo()
            rate.ControlFlags = _JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | _JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP
            rate.CpuRate = pct * 100  # Win32 expects 1..10000 (percentage * 100)
            _KERNEL32.SetInformationJobObject(
                job,
                _JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION,
                ctypes.byref(rate),
                ctypes.sizeof(rate),
            )
        return job
    except Exception:
        try:
            _KERNEL32.CloseHandle(job)
        except Exception:
            pass
        return None


class IronCage:
    """OS-level Kernel Iron Cage + Singleflight Deduplicator."""

    def __init__(self, *, singleflight_ttl_s: float = 3.0, singleflight_max_entries: int = 64) -> None:
        self._lock = threading.Lock()
        self.singleflight = SingleflightCommandCache(ttl_s=singleflight_ttl_s, max_entries=singleflight_max_entries)
        self._shared_jobs: dict[int, Any] = {}
        self._caged: dict[int, dict[str, Any]] = {}
        self._royal_pids: set[int] = set()
        self._caged_total: int = 0
        self._conhost_avoided: int = 0
        self._last_sweep_at: float = 0.0
        self._sweep_count: int = 0
        self._sweeper_stop = threading.Event()
        self._sweeper_wake = threading.Event()
        self._sweeper_thread: threading.Thread | None = None
        self._sweeper_min_interval_s: float = 4.0
        self._sweeper_max_interval_s: float = 24.0
        self._sweeper_current_interval_s: float = 4.0
        self._sweeper_backoff_factor: float = 1.5
        self._sweeper_calm_streak: int = 0
        self._sweeper_backoff_steps: int = 0
        self._sweeper_snap_resets: int = 0
        self._sweeper_last_reason: str = "init"
        self._last_sys_times: tuple[int, int] | None = None
        self._last_cpu_pct: float = 0.0
        self._dotnet_session = None
        self._closed = False
        self._compiler_reaps: int = 0
        self._cryo_sculpts: int = 0
        self._cryo_reclaimed_mb_total: float = 0.0
        self._last_cryo_at: float = 0.0

    def _get_shared_job(self, cpu_rate_pct: int, *, work_conserving: bool = False) -> Any:
        if not _IS_WIN or _KERNEL32 is None:
            return None
        bucket = -2 if work_conserving else max(10, min(100, int(cpu_rate_pct)))
        with self._lock:
            job = self._shared_jobs.get(bucket)
            if job:
                return job
        new_job = _create_cpu_rate_job(max(10, min(100, int(cpu_rate_pct))), kill_on_close=False, work_conserving=work_conserving)
        if not new_job:
            return None
        with self._lock:
            existing = self._shared_jobs.get(bucket)
            if existing:
                try:
                    _KERNEL32.CloseHandle(new_job)
                except Exception:
                    pass
                return existing
            self._shared_jobs[bucket] = new_job
            return new_job

    def apply_royal_ui_tier(self, pids: list[int] | set[int] | tuple[int, ...] | None = None) -> dict[str, Any]:
        """Protect interactive UI/DWM/T3/Tquota processes with Above-Normal priority & full core mask."""
        target_pids = [int(p) for p in (pids or []) if int(p) > 0]
        applied: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        ncpu = min(os.cpu_count() or 1, 64)
        full_mask = (1 << ncpu) - 1

        for pid in target_pids:
            if _IS_WIN and _KERNEL32 is not None:
                h = _KERNEL32.OpenProcess(
                    _PROCESS_SET_INFORMATION | _PROCESS_QUERY_LIMITED_INFORMATION,
                    False,
                    pid,
                )
                if not h:
                    errors.append({"pid": pid, "error": f"open_failed:{ctypes.get_last_error()}"})
                    continue
                try:
                    prio_ok = bool(_KERNEL32.SetPriorityClass(h, _ABOVE_NORMAL_PRIORITY_CLASS))
                    aff_ok = bool(_KERNEL32.SetProcessAffinityMask(h, ctypes.c_size_t(full_mask)))
                    eco = _ProcessPowerThrottlingState(
                        Version=_PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                        ControlMask=_PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                        StateMask=0,  # Disable EcoQoS for interactive UI
                    )
                    eco_ok = bool(
                        _KERNEL32.SetProcessInformation(
                            h,
                            _PROCESS_INFORMATION_POWER_THROTTLING,
                            ctypes.byref(eco),
                            ctypes.sizeof(eco),
                        )
                    )
                    applied.append({
                        "pid": pid,
                        "priority_above_normal": prio_ok,
                        "affinity_full": aff_ok,
                        "eco_qos_disabled": eco_ok,
                    })
                    with self._lock:
                        self._royal_pids.add(pid)
                finally:
                    _KERNEL32.CloseHandle(h)
            else:
                try:
                    if hasattr(os, "sched_setaffinity"):
                        os.sched_setaffinity(pid, set(range(ncpu)))
                    applied.append({"pid": pid, "posix_affinity_full": True})
                    with self._lock:
                        self._royal_pids.add(pid)
                except OSError as exc:
                    errors.append({"pid": pid, "error": str(exc)})

        return {
            "ok": True,
            "platform": os.name,
            "requested": len(target_pids),
            "applied": applied,
            "errors": errors,
        }

    def cage_worker_pid(
        self,
        pid: int,
        max_cores_mask: int | None = None,
        cpu_rate_pct: int = 75,
        *,
        job_handle: Any = None,
        attach_job: bool = True,
        apply_affinity: bool = True,
        apply_eco_qos: bool = True,
        work_conserving: bool = False,
        sweep_ticks: int | None = None,
    ) -> dict[str, Any]:
        """Cage a worker PID: Below-Normal priority, optional affinity, EcoQoS & Work-Conserving/Rate Job."""
        pid = int(pid)
        if pid <= 0:
            return {"ok": False, "pid": pid, "error": "invalid_pid"}

        mask = (
            (max_cores_mask if max_cores_mask is not None else compute_worker_affinity_mask())
            if apply_affinity
            else None
        )
        res: dict[str, Any] = {
            "ok": False,
            "pid": pid,
            "platform": os.name,
            "cpu_rate_pct": int(cpu_rate_pct),
            "work_conserving": bool(work_conserving),
            "affinity_mask": mask,
            "priority_applied": False,
            "affinity_applied": False,
            "eco_qos_applied": False,
            "job_attached": False,
            "fallback_noop": False,
        }

        created_ticks = None
        if _IS_WIN and _KERNEL32 is not None:
            access = (
                _PROCESS_SET_INFORMATION
                | _PROCESS_SET_QUOTA
                | _PROCESS_TERMINATE
                | _PROCESS_QUERY_LIMITED_INFORMATION
            )
            h = _KERNEL32.OpenProcess(access, False, pid)
            if not h:
                h = _KERNEL32.OpenProcess(_PROCESS_SET_INFORMATION | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                res["fallback_noop"] = True
                res["error"] = f"open_process_denied:{ctypes.get_last_error()}"
                return res
            try:
                if sweep_ticks is not None and not _unmanaged_child(h, sweep_ticks):
                    res["fallback_noop"] = True
                    return res
                res["priority_applied"] = bool(_KERNEL32.SetPriorityClass(h, _BELOW_NORMAL_PRIORITY_CLASS))
                if apply_affinity and mask is not None and mask > 0:
                    res["affinity_applied"] = bool(_KERNEL32.SetProcessAffinityMask(h, ctypes.c_size_t(mask)))
                if apply_eco_qos:
                    eco = _ProcessPowerThrottlingState(
                        Version=_PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                        ControlMask=_PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                        StateMask=_PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                    )
                    res["eco_qos_applied"] = bool(
                        _KERNEL32.SetProcessInformation(
                            h,
                            _PROCESS_INFORMATION_POWER_THROTTLING,
                            ctypes.byref(eco),
                            ctypes.sizeof(eco),
                        )
                    )
                created_ticks = _creation_ticks(h)
                if attach_job:
                    jh = job_handle if job_handle else self._get_shared_job(cpu_rate_pct, work_conserving=work_conserving)
                    if jh:
                        res["job_attached"] = bool(_KERNEL32.AssignProcessToJobObject(jh, h))
                res["ok"] = bool(
                    res["priority_applied"]
                    or res["affinity_applied"]
                    or res["eco_qos_applied"]
                    or res["job_attached"]
                )
            finally:
                _KERNEL32.CloseHandle(h)
        else:
            # Linux / POSIX graceful iron-cage via nice + sched_setaffinity
            try:
                if hasattr(os, "setpriority") and hasattr(os, "PRIO_PROCESS"):
                    os.setpriority(os.PRIO_PROCESS, pid, 10)
                    res["priority_applied"] = True
            except OSError:
                pass
            if mask is not None and hasattr(os, "sched_setaffinity"):
                try:
                    cores = {i for i in range(64) if (mask >> i) & 1}
                    if cores:
                        os.sched_setaffinity(pid, cores)
                        res["affinity_applied"] = True
                except OSError:
                    pass
            res["ok"] = bool(res["priority_applied"] or res["affinity_applied"])
            if not res["ok"]:
                res["fallback_noop"] = True

        if res["ok"]:
            with self._lock:
                self._caged[pid] = {
                    "pid": pid,
                    "affinity_mask": mask,
                    "cpu_rate_pct": int(cpu_rate_pct),
                    "job_attached": res["job_attached"],
                    "created_ticks": created_ticks,
                    "caged_at": round(time.time(), 3),
                }
                self._caged_total += 1
                if len(self._caged) > 256:
                    oldest = min(self._caged.items(), key=lambda kv: kv[1].get("caged_at", 0.0))[0]
                    self._caged.pop(oldest, None)
            self.notify_sweeper_activity("worker_caged")
        return res

    def spawn_caged(
        self,
        cmd: str | list[str] | tuple[str, ...],
        cwd: str | Path | None = None,
        timeout_s: float = 60.0,
        *,
        env: dict[str, str] | None = None,
        cpu_rate_pct: int = 75,
        max_cores_mask: int | None = None,
        use_singleflight: bool = False,
        singleflight_cache: SingleflightCommandCache | None = None,
        fingerprint: str | None = None,
        bypass_cache: bool = False,
        retain_result: bool = True,
        work_conserving: bool = False,
        detached_stdio: bool = False,
    ) -> dict[str, Any]:
        """Keep stdio pipes and the job boundary even without a Windows console."""
        if detached_stdio and (isinstance(cmd, str) or use_singleflight):
            raise ValueError("detached stdio requires a direct, uncached executable")
        work_dir = Path(cwd) if cwd is not None else Path.cwd()

        if use_singleflight:
            sf = singleflight_cache or self.singleflight
            fp = fingerprint if fingerprint is not None else compute_workspace_fingerprint(work_dir)
            key = sf.make_key(work_dir, cmd, fp)
            cmd_txt = " ".join(str(x) for x in cmd) if isinstance(cmd, (list, tuple)) else str(cmd)
            is_build_like = any(tok in cmd_txt.lower() for tok in ("dotnet", "msbuild", "pytest", "cargo"))
            eff_ttl = max(sf.ttl_s, 45.0) if is_build_like else None
            t_sf = time.perf_counter()
            res, mode = sf.run_or_join(
                key,
                lambda: self._spawn_caged_direct(
                    cmd,
                    work_dir,
                    timeout_s=timeout_s,
                    env=env,
                    cpu_rate_pct=cpu_rate_pct,
                    max_cores_mask=max_cores_mask,
                    work_conserving=work_conserving,
                ),
                bypass_cache=bypass_cache,
                ttl_s=eff_ttl,
                retain_result=retain_result,
            )
            if mode != "executed":
                res["singleflight_hit"] = True
                res["singleflight_mode"] = mode
                res["lookup_ms"] = round((time.perf_counter() - t_sf) * 1000.0, 3)
            else:
                res["singleflight_hit"] = False
                res["singleflight_mode"] = "executed"
            return res

        return self._spawn_caged_direct(
            cmd,
            work_dir,
            timeout_s=timeout_s,
            env=env,
            cpu_rate_pct=cpu_rate_pct,
            max_cores_mask=max_cores_mask,
            work_conserving=work_conserving,
            detached_stdio=detached_stdio,
        )

    def _spawn_caged_direct(
        self,
        cmd: str | list[str] | tuple[str, ...],
        work_dir: Path,
        *,
        timeout_s: float = 60.0,
        env: dict[str, str] | None = None,
        cpu_rate_pct: int = 75,
        max_cores_mask: int | None = None,
        work_conserving: bool = False,
        detached_stdio: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        use_shell = isinstance(cmd, str)
        popen_cmd: Any = cmd if use_shell else [str(x) for x in cmd]
        if _IS_WIN and not use_shell and isinstance(popen_cmd, list) and popen_cmd:
            popen_cmd[0] = resolve_console_python(popen_cmd[0])
        eff_env = env
        if _IS_WIN and os.environ.get("CHIMERA_DISABLE_DEVDRIVE") != "1":
            try:
                from .devdrive_wormhole import prepare_devdrive_build_env

                eff_env = prepare_devdrive_build_env(env)
            except Exception:
                eff_env = env
        kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "stdin": subprocess.DEVNULL,
            "env": eff_env,
            "shell": use_shell,
        }
        conhost_avoided = False
        per_spawn_job = None

        if _IS_WIN:
            # CREATE_NO_WINDOW hides the window but can still allocate a
            # console host. DETACHED_PROCESS is reserved for pipes-only tools.
            kwargs["creationflags"] = subprocess.DETACHED_PROCESS if detached_stdio else _CREATE_NO_WINDOW
            conhost_avoided = True
            # Interactive verification keeps below-normal priority and the
            # kill-on-close boundary. Let Windows place work on available cores.
            per_spawn_job = _create_cpu_rate_job(cpu_rate_pct, kill_on_close=True,
                                                  work_conserving=work_conserving)
        else:
            # Own a separate process group. Node and test runners can leave
            # workers holding stdout open after the group leader exits.
            kwargs["start_new_session"] = True
            # On Linux (e.g. svhome), apply nice + taskset where available
            if not use_shell and isinstance(popen_cmd, list):
                prefix: list[str] = []
                mask = max_cores_mask if max_cores_mask is not None else compute_worker_affinity_mask()
                if mask is not None and shutil.which("taskset"):
                    prefix.extend(["taskset", hex(mask)])
                if shutil.which("nice"):
                    prefix.extend(["nice", "-n", "10"])
                if prefix:
                    popen_cmd = prefix + popen_cmd
            else:
                def _posix_preexec() -> None:
                    try:
                        os.nice(10)
                    except OSError:
                        pass
                kwargs["preexec_fn"] = _posix_preexec

        timed_out = False
        stdout_b = b""
        stderr_b = b""
        rc = -1
        pid = 0
        peak_rss_mib: float | None = None
        cage_res: dict[str, Any] = {}

        try:
            popen = _PosixCagedProcess if not _IS_WIN and hasattr(os, "wait4") else subprocess.Popen
            proc = popen(popen_cmd, **kwargs)
            pid = int(proc.pid)
            if conhost_avoided:
                with self._lock:
                    self._conhost_avoided += 1
            cage_res = self.cage_worker_pid(
                pid,
                max_cores_mask=max_cores_mask,
                cpu_rate_pct=cpu_rate_pct,
                job_handle=per_spawn_job,
                attach_job=True,
                work_conserving=work_conserving,
                apply_affinity=not (_IS_WIN and work_conserving and max_cores_mask is None),
                apply_eco_qos=not work_conserving,
            )
            try:
                stdout_b, stderr_b = proc.communicate(timeout=max(0.1, float(timeout_s)))
                rc = int(proc.returncode if proc.returncode is not None else -1)
            except subprocess.TimeoutExpired:
                timed_out = True
                stopped = False
                if _IS_WIN and _KERNEL32 is not None and per_spawn_job and cage_res.get("job_attached"):
                    try:
                        if _KERNEL32.TerminateJobObject(per_spawn_job, 124):
                            # Job termination is asynchronous. A racing Popen.kill()
                            # can cache an exit code before the process is signalled.
                            # Wait on our original handle, never a recycled PID.
                            proc.wait(timeout=2.0)
                            stopped = True
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                elif kwargs.get("start_new_session") and proc.returncode is None:
                    # The unreaped leader reserves its PID until wait(). Only
                    # signal the group we created, never the daemon's group.
                    import signal

                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                        stopped = True
                    except OSError:
                        pass
                if not stopped:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    out_p, err_p = proc.communicate(timeout=2.0)
                    stdout_b = out_p or b""
                    stderr_b = err_p or b""
                except Exception:
                    pass
                rc = 124
            if _IS_WIN and _KERNEL32 is not None:
                pmc = _ProcessMemoryCounters()
                pmc.cb = ctypes.sizeof(_ProcessMemoryCounters)
                try:
                    if (_KERNEL32.K32GetProcessMemoryInfo(int(proc._handle), ctypes.byref(pmc), pmc.cb)
                            and pmc.PeakWorkingSetSize > 0):
                        peak_rss_mib = round(pmc.PeakWorkingSetSize / (1024.0 * 1024.0), 3)
                except (AttributeError, OSError):
                    pass
            elif isinstance(proc, _PosixCagedProcess):
                peak_rss_mib = proc.peak_rss_mib
        except FileNotFoundError as exc:
            stderr_b = str(exc).encode("utf-8", errors="replace")
            rc = 127
        except OSError as exc:
            stderr_b = str(exc).encode("utf-8", errors="replace")
            rc = 126
        finally:
            if _IS_WIN and _KERNEL32 is not None and per_spawn_job:
                try:
                    _KERNEL32.CloseHandle(per_spawn_job)
                except Exception:
                    pass

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": (rc == 0) and (not timed_out),
            "exit_code": rc,
            "stdout": stdout_b.decode("utf-8", errors="replace"),
            "stderr": stderr_b.decode("utf-8", errors="replace"),
            "timed_out": timed_out,
            "elapsed_ms": elapsed_ms,
            "peak_rss_mib": peak_rss_mib,
            "pid": pid,
            "caged": cage_res,
            "conhost_avoided": conhost_avoided,
            "detached_stdio": _IS_WIN and detached_stdio,
            "singleflight_hit": False,
        }

    def cage_sweep_agent_children(
        self,
        target_names: tuple[str, ...] | list[str] | None = None,
        cpu_rate_pct: int = 75,
        *,
        work_conserving: bool = True,
        apply_affinity: bool = False,
        reap_idle_compilers: bool = True,
        idle_reap_s: float = 180.0,
        mem_threshold_pct: float = 75.0,
    ) -> dict[str, Any]:
        """Zero-spawn sweep finding heavy compiler/test children and caging them work-conservingly."""
        names = _DEFAULT_WORKER_TARGETS if target_names is None else target_names
        targets = {str(x).lower() for x in names if x}
        scanned = 0
        caged_now: list[dict[str, Any]] = []
        already_caged = 0
        skipped = 0
        reaped = False

        if _IS_WIN and _KERNEL32 is not None:
            snapshot_ticks = time.time_ns() // 100 + 116_444_736_000_000_000
            snap = _KERNEL32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
            if snap and snap != _INVALID_HANDLE_VALUE:
                try:
                    entry = _ProcessEntry32W()
                    entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
                    ok = bool(_KERNEL32.Process32FirstW(snap, ctypes.byref(entry)))
                    while ok:
                        scanned += 1
                        pid = int(entry.th32ProcessID)
                        ppid = int(entry.th32ParentProcessID)
                        exe = str(entry.szExeFile or "").lower()
                        if not _sweep_candidate(pid, ppid, exe, targets):
                            skipped += 1
                        else:
                            with self._lock:
                                is_known = pid in self._caged
                            if is_known:
                                already_caged += 1
                            else:
                                cr = self.cage_worker_pid(
                                    pid,
                                    cpu_rate_pct=cpu_rate_pct,
                                    apply_affinity=apply_affinity,
                                    work_conserving=work_conserving,
                                    sweep_ticks=snapshot_ticks,
                                )
                                if cr.get("ok"):
                                    caged_now.append({"pid": pid, "exe": exe, "ppid": ppid})
                                else:
                                    skipped += 1
                        ok = bool(_KERNEL32.Process32NextW(snap, ctypes.byref(entry)))
                finally:
                    _KERNEL32.CloseHandle(snap)

            # A machine-wide build-server shutdown can stop unrelated IDEs.
            # Only this runtime's private, idle compiler is ours to reclaim.
            session = self._dotnet_session
            if (reap_idle_compilers and target_names is None and session is not None
                    and _host_memory_load_pct() >= mem_threshold_pct):
                reaped = session.reap_idle(idle_reap_s)
                if reaped:
                    with self._lock:
                        self._compiler_reaps += 1

            # Mutation 5: Auto Cryo-Leaf Working-Set Sculptor when Windows RAM >= 78% (180s cooldown)
            if target_names is None and _host_memory_load_pct() >= 78.0:
                now_c = time.monotonic()
                run_cryo = False
                with self._lock:
                    if (now_c - self._last_cryo_at) >= 180.0:
                        self._last_cryo_at = now_c
                        run_cryo = True
                if run_cryo:
                    threading.Thread(
                        target=lambda: self.cryo_sculpt_working_sets(min_ws_mb=48.0),
                        daemon=True,
                        name="chimera-cryo-sculptor",
                    ).start()
        else:
            for pid in _linux_children():
                scanned += 1
                comm = _linux_child_name(pid)
                exe = comm if comm in targets else f"{comm}.exe"
                if not comm or not _sweep_candidate(pid, os.getpid(), exe, targets):
                    skipped += 1
                    continue
                with self._lock:
                    is_known = pid in self._caged
                if is_known:
                    already_caged += 1
                elif _linux_child_name(pid) == comm:
                    cr = self.cage_worker_pid(pid, cpu_rate_pct=cpu_rate_pct, apply_affinity=apply_affinity)
                    if cr.get("ok"):
                        caged_now.append({"pid": pid, "exe": comm})
                    else:
                        skipped += 1

        with self._lock:
            self._last_sweep_at = round(time.time(), 3)
            self._sweep_count += 1

        return {
            "ok": True,
            "platform": os.name,
            "scanned": scanned,
            "caged_now": caged_now,
            "caged_now_count": len(caged_now),
            "already_caged": already_caged,
            "skipped": skipped,
            "compiler_reap_triggered": reaped,
        }

    def _sample_host_cpu_pct(self) -> float:
        """Zero-subprocess host CPU utilization sample (Win32 GetSystemTimes / POSIX loadavg)."""
        if _IS_WIN and _KERNEL32 is not None:
            fn = getattr(_KERNEL32, "GetSystemTimes", None)
            if fn is not None:
                idle_ft, kern_ft, user_ft = _FileTime(), _FileTime(), _FileTime()
                try:
                    if fn(ctypes.byref(idle_ft), ctypes.byref(kern_ft), ctypes.byref(user_ft)):
                        idle = (int(idle_ft.dwHighDateTime) << 32) | int(idle_ft.dwLowDateTime)
                        tot = (
                            ((int(kern_ft.dwHighDateTime) << 32) | int(kern_ft.dwLowDateTime))
                            + ((int(user_ft.dwHighDateTime) << 32) | int(user_ft.dwLowDateTime))
                        )
                        with self._lock:
                            prev = self._last_sys_times
                            if prev is None:
                                self._last_sys_times = (idle, tot)
                                return self._last_cpu_pct
                            di = idle - prev[0]
                            dt = tot - prev[1]
                            if dt < 500_000:
                                return self._last_cpu_pct
                            self._last_sys_times = (idle, tot)
                            pct = max(0.0, min(100.0, (1.0 - (di / float(dt))) * 100.0))
                            self._last_cpu_pct = round(pct, 1)
                            return self._last_cpu_pct
                except Exception:
                    return self._last_cpu_pct
            return self._last_cpu_pct
        try:
            if hasattr(os, "getloadavg"):
                cpus = max(1, os.cpu_count() or 1)
                pct = round(min(100.0, (os.getloadavg()[0] / float(cpus)) * 100.0), 1)
                with self._lock:
                    self._last_cpu_pct = pct
                return pct
        except Exception:
            pass
        return self._last_cpu_pct

    def notify_sweeper_activity(self, reason: str = "external_activity") -> None:
        """Snap adaptive sweeper interval immediately back to `min_interval_s` on activity."""
        should_wake = False
        with self._lock:
            if self._sweeper_current_interval_s > self._sweeper_min_interval_s:
                self._sweeper_snap_resets += 1
            self._sweeper_current_interval_s = self._sweeper_min_interval_s
            self._sweeper_calm_streak = 0
            self._sweeper_last_reason = str(reason or "activity")[:48]
            should_wake = bool(self._sweeper_thread is not None and self._sweeper_thread.is_alive())
        if should_wake:
            self._sweeper_wake.set()

    def _update_sweeper_backoff(
        self,
        *,
        caged_now_count: int,
        compiler_reap_triggered: bool = False,
        cpu_pct: float | None = None,
        ram_pct: float | None = None,
        calm_cpu_threshold_pct: float = 45.0,
        calm_ram_threshold_pct: float = 75.0,
    ) -> float:
        """Advance or snap-reset adaptive sweeper backoff interval based on sweep activity and host calm."""
        cur_cpu = self._sample_host_cpu_pct() if cpu_pct is None else float(cpu_pct)
        cur_ram = _host_memory_load_pct() if ram_pct is None else float(ram_pct)
        has_activity = (
            int(caged_now_count) > 0
            or bool(compiler_reap_triggered)
            or cur_cpu >= float(calm_cpu_threshold_pct)
            or cur_ram >= float(calm_ram_threshold_pct)
        )
        with self._lock:
            if has_activity:
                if self._sweeper_current_interval_s > self._sweeper_min_interval_s:
                    self._sweeper_snap_resets += 1
                self._sweeper_current_interval_s = self._sweeper_min_interval_s
                self._sweeper_calm_streak = 0
                if int(caged_now_count) > 0:
                    self._sweeper_last_reason = "new_worker_caged"
                elif compiler_reap_triggered:
                    self._sweeper_last_reason = "compiler_reaped"
                elif cur_cpu >= float(calm_cpu_threshold_pct):
                    self._sweeper_last_reason = "cpu_busy"
                else:
                    self._sweeper_last_reason = "ram_pressure"
            else:
                self._sweeper_calm_streak += 1
                next_iv = min(
                    self._sweeper_max_interval_s,
                    round(self._sweeper_current_interval_s * self._sweeper_backoff_factor, 3),
                )
                if next_iv > self._sweeper_current_interval_s:
                    self._sweeper_backoff_steps += 1
                self._sweeper_current_interval_s = next_iv
                self._sweeper_last_reason = (
                    "calm_max_backoff"
                    if next_iv >= self._sweeper_max_interval_s
                    else "calm_backoff"
                )
            return self._sweeper_current_interval_s

    def start_sweeper(
        self,
        interval_s: float | None = None,
        *,
        min_interval_s: float = 4.0,
        max_interval_s: float = 24.0,
        backoff_factor: float = 1.5,
        calm_cpu_threshold_pct: float = 45.0,
        calm_ram_threshold_pct: float = 75.0,
        host_metrics_fn: Callable[[], tuple[float, float]] | None = None,
    ) -> bool:
        """Start adaptive-backoff daemon sweeper protecting UI 120Hz & reaping idle compiler servers.

        Backs off smoothly from `min_interval_s` (default 4.0s) up to `max_interval_s` (default 24.0s)
        when 0 new workers are caged and host CPU/RAM are calm; snaps back immediately to `min_interval_s`
        upon worker activity or host load.
        """
        eff_min = max(0.02, float(interval_s if interval_s is not None else min_interval_s))
        eff_max = max(eff_min, float(max_interval_s))
        eff_factor = max(1.05, float(backoff_factor))
        with self._lock:
            if self._sweeper_thread is not None and self._sweeper_thread.is_alive():
                return False
            self._sweeper_stop.clear()
            self._sweeper_wake.clear()
            self._sweeper_min_interval_s = eff_min
            self._sweeper_max_interval_s = eff_max
            self._sweeper_current_interval_s = eff_min
            self._sweeper_backoff_factor = eff_factor
            self._sweeper_calm_streak = 0
            self._sweeper_backoff_steps = 0
            self._sweeper_snap_resets = 0
            self._sweeper_last_reason = "started"

            def _loop() -> None:
                while not self._sweeper_stop.is_set():
                    self._sweeper_wake.clear()
                    res: dict[str, Any] = {}
                    try:
                        res = self.cage_sweep_agent_children(work_conserving=True, apply_affinity=False)
                    except Exception:
                        pass
                    if self._sweeper_stop.is_set():
                        break
                    cpu_v = ram_v = None
                    if host_metrics_fn is not None:
                        try:
                            cpu_v, ram_v = host_metrics_fn()
                        except Exception:
                            cpu_v = ram_v = None
                    wait_s = self._update_sweeper_backoff(
                        caged_now_count=int(res.get("caged_now_count", 0) or 0),
                        compiler_reap_triggered=bool(res.get("compiler_reap_triggered", False)),
                        cpu_pct=cpu_v,
                        ram_pct=ram_v,
                        calm_cpu_threshold_pct=calm_cpu_threshold_pct,
                        calm_ram_threshold_pct=calm_ram_threshold_pct,
                    )
                    if self._sweeper_stop.is_set():
                        break
                    self._sweeper_wake.wait(wait_s)

            t = threading.Thread(target=_loop, daemon=True, name="chimera-iron-cage-sweeper")
            self._sweeper_thread = t
            t.start()
            return True

    def stop_sweeper(self) -> None:
        self._sweeper_stop.set()
        self._sweeper_wake.set()
        with self._lock:
            t = self._sweeper_thread
            self._sweeper_thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)

    def cryo_sculpt_working_sets(
        self,
        *,
        min_ws_mb: float = 48.0,
        idle_probe_ms: int = 120,
        max_targets: int = 24,
    ) -> dict[str, Any]:
        """Mutation 5: Gently reclaim cold RAM from 0%-CPU leaf renderer processes (`K32EmptyWorkingSet`).

        Law 2 & Sovereign Veto guarantees:
          - NEVER touches AutoCAD (`acad.exe`), `dwm.exe`, `explorer.exe`, `node.exe`, `pythonw.exe`, or IDEs.
          - NEVER touches main/broker processes (processes that own child PIDs).
          - NEVER touches the foreground window PID or its immediate parent/siblings.
          - NEVER suspends threads or modifies CPU priority/affinity/IPC locks.
        """
        if not _IS_WIN or _KERNEL32 is None:
            return {"ok": True, "platform": os.name, "trimmed_count": 0, "reclaimed_mb": 0.0, "skipped_non_win": True}

        self_pid = os.getpid()
        fg_pids = _foreground_pid_set()
        all_procs: list[tuple[int, int, str]] = []
        parent_pids: set[int] = set()

        snap = _KERNEL32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return {"ok": False, "error": "snapshot_failed"}
        try:
            entry = _ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
            ok = bool(_KERNEL32.Process32FirstW(snap, ctypes.byref(entry)))
            while ok:
                pid = int(entry.th32ProcessID)
                ppid = int(entry.th32ParentProcessID)
                exe = str(entry.szExeFile or "").lower()
                all_procs.append((pid, ppid, exe))
                if ppid > 0:
                    parent_pids.add(ppid)
                ok = bool(_KERNEL32.Process32NextW(snap, ctypes.byref(entry)))
        finally:
            _KERNEL32.CloseHandle(snap)

        # Protect foreground window's parent broker too
        fg_parents = {ppid for pid, ppid, _ in all_procs if pid in fg_pids and ppid > 0}
        protected_pids = fg_pids | fg_parents | {self_pid}
        min_bytes = int(max(16.0, float(min_ws_mb)) * 1024 * 1024)

        # Only our own explicitly caged renderers may be trimmed. Revalidate
        # the creation time on both handles so a recycled PID is never used.
        with self._lock:
            owned = {pid: row["created_ticks"] for pid, row in self._caged.items()
                     if row.get("created_ticks") and row.get("job_attached")}
        candidates: list[tuple[int, str, int, int]] = []
        for pid, ppid, exe in all_procs:
            if ppid != self_pid or pid not in owned:
                continue
            if pid <= 4 or pid in protected_pids or ppid in fg_pids:
                continue
            if exe in _CRYO_NEVER_TOUCH or exe not in _CRYO_RENDERER_FAMILIES:
                continue
            # Leaf-only invariant: skip main browser/Electron broker processes that have child processes!
            if pid in parent_pids:
                continue
            h = _KERNEL32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                continue
            try:
                if _creation_ticks(h) != owned[pid]:
                    continue
                ws_b = _proc_working_set_bytes(h)
                if ws_b < min_bytes:
                    continue
                t1 = _proc_cpu_ticks(h)
                if t1 is not None:
                    candidates.append((pid, exe, ws_b, t1))
            finally:
                _KERNEL32.CloseHandle(h)

        if not candidates:
            with self._lock:
                self._cryo_sculpts += 1
                self._last_cryo_at = time.monotonic()
            return {
                "ok": True,
                "platform": os.name,
                "candidates_checked": 0,
                "trimmed_count": 0,
                "reclaimed_mb": 0.0,
                "trimmed": [],
            }

        if idle_probe_ms > 0:
            time.sleep(min(0.4, max(0.02, idle_probe_ms / 1000.0)))

        # Sort largest cold leaves first
        candidates.sort(key=lambda item: -item[2])
        trimmed: list[dict[str, Any]] = []
        total_reclaimed_b = 0

        for pid, exe, ws_before, t1 in candidates[:max_targets]:
            if pid in _foreground_pid_set():
                continue
            h = _KERNEL32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_SET_QUOTA, False, pid)
            if not h:
                continue
            try:
                if _creation_ticks(h) != owned[pid]:
                    continue
                t2 = _proc_cpu_ticks(h)
                # Strictly require 0 CPU execution during probe window (dormant background renderer)
                if t2 is None or (t2 - t1) != 0:
                    continue
                if _KERNEL32.K32EmptyWorkingSet(h):
                    ws_after = _proc_working_set_bytes(h)
                    reclaimed_b = max(0, ws_before - ws_after)
                    total_reclaimed_b += reclaimed_b
                    trimmed.append({
                        "pid": pid,
                        "exe": exe,
                        "before_mb": round(ws_before / (1024 * 1024), 1),
                        "after_mb": round(ws_after / (1024 * 1024), 1),
                        "reclaimed_mb": round(reclaimed_b / (1024 * 1024), 1),
                    })
            finally:
                _KERNEL32.CloseHandle(h)

        reclaimed_mb = round(total_reclaimed_b / (1024 * 1024), 2)
        with self._lock:
            self._cryo_sculpts += 1
            self._cryo_reclaimed_mb_total = round(self._cryo_reclaimed_mb_total + reclaimed_mb, 2)
            self._last_cryo_at = time.monotonic()

        return {
            "ok": True,
            "platform": os.name,
            "candidates_checked": len(candidates),
            "trimmed_count": len(trimmed),
            "reclaimed_mb": reclaimed_mb,
            "trimmed": trimmed[:16],
        }

    def status(self) -> dict[str, Any]:
        mask = compute_worker_affinity_mask()
        with self._lock:
            dead = [p for p in list(self._caged.keys()) if not _pid_alive(p)]
            for p in dead:
                self._caged.pop(p, None)
            caged_list = list(self._caged.values())
            royal = sorted(self._royal_pids)
            caged_total = self._caged_total
            conhost_avoided = self._conhost_avoided
            last_sweep_at = self._last_sweep_at
            sweep_count = self._sweep_count
            sweeper_active = bool(self._sweeper_thread is not None and self._sweeper_thread.is_alive())
            sweeper_min_iv = self._sweeper_min_interval_s
            sweeper_max_iv = self._sweeper_max_interval_s
            sweeper_cur_iv = self._sweeper_current_interval_s
            sweeper_factor = self._sweeper_backoff_factor
            sweeper_calm_streak = self._sweeper_calm_streak
            sweeper_backoff_steps = self._sweeper_backoff_steps
            sweeper_snap_resets = self._sweeper_snap_resets
            sweeper_last_reason = self._sweeper_last_reason
            compiler_reaps = self._compiler_reaps
            cryo_sculpts = self._cryo_sculpts
            cryo_reclaimed_mb_total = self._cryo_reclaimed_mb_total

        sf = self.singleflight.stats()
        return {
            "ok": True,
            "platform": os.name,
            "cpu_count": os.cpu_count() or 1,
            "host_memory_load_pct": _host_memory_load_pct(),
            "worker_affinity_mask": mask,
            "worker_affinity_hex": hex(mask) if mask is not None else None,
            "caged_pids": [int(c["pid"]) for c in caged_list],
            "caged_entries": caged_list[-32:],
            "caged_count": len(caged_list),
            "caged_total": caged_total,
            "royal_pids": royal,
            "conhost_avoided": conhost_avoided,
            "singleflight": sf,
            "singleflight_hits": sf["total_hits"],
            "sweep_count": sweep_count,
            "last_sweep_at": last_sweep_at,
            "sweeper_active": sweeper_active,
            "sweeper_adaptive": True,
            "sweeper_min_interval_s": sweeper_min_iv,
            "sweeper_max_interval_s": sweeper_max_iv,
            "sweeper_current_interval_s": sweeper_cur_iv,
            "sweeper_calm_streak": sweeper_calm_streak,
            "sweeper_backoff_steps": sweeper_backoff_steps,
            "sweeper_snap_resets": sweeper_snap_resets,
            "sweeper_last_reason": sweeper_last_reason,
            "sweeper_backoff": {
                "adaptive": True,
                "min_interval_s": sweeper_min_iv,
                "max_interval_s": sweeper_max_iv,
                "current_interval_s": sweeper_cur_iv,
                "backoff_factor": sweeper_factor,
                "calm_streak": sweeper_calm_streak,
                "backoff_steps": sweeper_backoff_steps,
                "snap_resets": sweeper_snap_resets,
                "last_reason": sweeper_last_reason,
            },
            "compiler_reaps": compiler_reaps,
            "cryo_sculpts": cryo_sculpts,
            "cryo_reclaimed_mb_total": cryo_reclaimed_mb_total,
        }

    def dotnet_session(self):
        from .dotnet_compiler import CompilerSession

        with self._lock:
            if self._closed:
                raise RuntimeError("cage closed")
            if self._dotnet_session is None:
                self._dotnet_session = CompilerSession(self)
            return self._dotnet_session

    def close(self) -> None:
        with self._lock:
            self._closed = True
            session, self._dotnet_session = self._dotnet_session, None
        if session is not None:
            session.close()
        self.stop_sweeper()
        if _IS_WIN and _KERNEL32 is not None:
            with self._lock:
                jobs = list(self._shared_jobs.values())
                self._shared_jobs.clear()
            for jh in jobs:
                try:
                    _KERNEL32.CloseHandle(jh)
                except Exception:
                    pass


_DEFAULT_CAGE_LOCK = threading.Lock()
_DEFAULT_CAGE: IronCage | None = None


def get_iron_cage() -> IronCage:
    global _DEFAULT_CAGE
    with _DEFAULT_CAGE_LOCK:
        if _DEFAULT_CAGE is None:
            _DEFAULT_CAGE = IronCage()
        return _DEFAULT_CAGE


def apply_royal_ui_tier(pids: list[int] | set[int] | tuple[int, ...] | None = None) -> dict[str, Any]:
    return get_iron_cage().apply_royal_ui_tier(pids)


def cage_worker_pid(pid: int, max_cores_mask: int | None = None, cpu_rate_pct: int = 75) -> dict[str, Any]:
    return get_iron_cage().cage_worker_pid(pid, max_cores_mask=max_cores_mask, cpu_rate_pct=cpu_rate_pct)


def spawn_caged(
    cmd: str | list[str] | tuple[str, ...],
    cwd: str | Path | None = None,
    timeout_s: float = 60.0,
    **kwargs: Any,
) -> dict[str, Any]:
    return get_iron_cage().spawn_caged(cmd, cwd=cwd, timeout_s=timeout_s, **kwargs)


def cage_sweep_agent_children(
    target_names: tuple[str, ...] | list[str] | None = None,
    cpu_rate_pct: int = 75,
) -> dict[str, Any]:
    return get_iron_cage().cage_sweep_agent_children(target_names=target_names, cpu_rate_pct=cpu_rate_pct)


def status() -> dict[str, Any]:
    return get_iron_cage().status()
