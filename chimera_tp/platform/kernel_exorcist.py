"""CHIMERA Kernel-Exorcist (7-Pillar OS Kernel Rescue & Multi-Agent Governor).

Pure Python stdlib + isolated 64-bit Win32 ctypes / Linux /proc substrate (< 1 MiB RSS):
  1. HandleLeakGuillotine & SelfHandleExorcist — Tracks d(Handles)/dt per PID & self; patches vite watch.ignored.
  2. WindowsSpawnVaccine — Zero-spawn Win32 ctypes telemetry bridge (0 PowerShell/csc.exe/AMSI) + spawn-storm detector.
  3. Law-2 Cooperative Silicon Governor (formerly Silicon-Apartheid) — On homogeneous P-core CPUs (e.g. i5-11400,
     0 E-cores), defaults to cooperative OS hints (IoPriorityHint=VeryLow + MemoryPriority=VeryLow +
     BELOW_NORMAL/IDLE priority + foreground MMCSS protection), NEVER hard-pinning affinity or EcoQoS by default.
  4. HddBypassMirage — Law-2 cooperative OneDrive Burst-Dam (IoPriority/MemoryPriority VeryLow + RAM>=78% WS gate) +
     safe NTFS Junction relocation of hot HDD build caches (node_modules/.vite/dist/bin/obj) to flash V:\\.
  5. AsymmetricExileRouter — Authenticated cross-node build/test offload to 24/7 Linux `svhome` over Tailscale.
  6. HydraWebViewCryoFreezer — Focus-safe MemoryPriority=VeryLow + RAM>=78%-gated working-set sculpting on cold
     msedgewebview2 / comet / background browser leaf renderers (zero NtSuspendProcess).
  7. GlobalHardwareAdmissionGate + Friston/Law-6 Predictive Reflex & Auto-Rollback Guard — Anti-Thundering-Herd
     heavy-build semaphore plus shadow-default (`auto_activated=False`) predictive dIOPS/dt & CPU spike reflex
     with automatic Processor Queue degradation rollback & process exemption.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import hashlib
import json
import math
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

if os.name == "nt":
    from ctypes import wintypes


# ---------------------------------------------------------------------------
# Isolated 64-bit Win32 Kernel API Wrapper (ZERO global ctypes.windll clashes)
# ---------------------------------------------------------------------------

_PROCESS_TERMINATE = 0x0001
_PROCESS_VM_READ = 0x0010
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SET_INFORMATION = 0x0200
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_IDLE_PRIORITY_CLASS = 0x00000040
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_NORMAL_PRIORITY_CLASS = 0x00000020
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000

_MEMORY_PRIORITY_VERY_LOW = 1
_MEMORY_PRIORITY_NORMAL = 5
_IO_PRIORITY_VERY_LOW = 0
_IO_PRIORITY_NORMAL = 2
_RAM_WS_TRIM_THRESHOLD_PCT = 78.0

_NEVER_TOUCH_EXES = frozenset(
    {
        "system", "idle", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
        "services.exe", "lsass.exe", "dwm.exe", "fontdrvhost.exe", "audiodg.exe", "explorer.exe",
        "svchost.exe", "sihost.exe", "taskhostw.exe", "ctfmon.exe", "memcompression",
        "acad.exe", "accoreconsole.exe", "t3 code (beta).exe", "t3 code.exe", "agy.exe",
    }
)

_IPC_PROTECTED_EXES = frozenset(
    {
        "antigravity.exe", "language_server.exe", "code.exe", "cursor.exe",
        "windowsterminal.exe", "conhost.exe", "tailscaled.exe", "cloudflared.exe",
        "tquota.exe", "t3.exe", "ch-relay.exe", "chimera-tp.exe",
    }
)

_GULAG_TARGET_EXES = frozenset(
    {
        "onedrive.exe", "onedrive.sync.service.exe", "searchindexer.exe", "searchprotocolhost.exe",
        "testhost.exe", "testhost.net472.exe", "dotnet.exe", "msbuild.exe", "vbcscompiler.exe",
        "esbuild.exe", "comet.exe", "deepseek harness.exe", "colab.exe", "tiworker.exe",
    }
)

_ONEDRIVE_EXES = frozenset({"onedrive.exe", "onedrive.sync.service.exe"})

_HYDRA_CRYO_EXES = frozenset({"msedgewebview2.exe", "comet.exe", "chrome.exe", "msedge.exe", "deepseek harness.exe"})

_HEAVY_CMD_RE = re.compile(
    r"(?i)(?:\bdotnet\s+(?:test|build|publish)\b|\bvite\s+build\b|\bnpm\s+run\s+build\b|\bpnpm\s+(?:run\s+)?build\b|"
    r"\belectron-build|\belectron-builder\b|\bpytest\b|\bcargo\s+(?:build|test)\b|\btsc\b|\bwebpack\b|\bmsbuild\b)"
)
_UNSAFE_EXILE_RE = re.compile(r"(?i)(?:rm\s+-rf\s+/|mkfs\.|dd\s+if=|shutdown|reboot|:\(\)\{|chmod\s+-R\s+777\s+/)")
_HDD_CACHE_DIR_NAMES = ("node_modules", ".vite", "dist", "bin", "obj", ".pytest_cache", ".turbo", ".parcel-cache")


def _blake2s_hex(data: bytes) -> str:
    return hashlib.blake2s(data, digest_size=16).hexdigest()


class _WinKernelAPI:
    """Strictly-typed 64-bit Win32 API facade using isolated WinDLL handles (0 handle leaks)."""

    def __init__(self) -> None:
        self.available = os.name == "nt"
        if not self.available:
            return
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.u32 = ctypes.WinDLL("user32", use_last_error=True)
        self.psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self.ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

        H = wintypes.HANDLE
        DW = wintypes.DWORD
        BL = wintypes.BOOL
        VP = ctypes.c_void_p

        sigs = (
            ("OpenProcess", H, [DW, BL, DW]),
            ("CloseHandle", BL, [H]),
            ("GetCurrentProcess", H, []),
            ("CreateToolhelp32Snapshot", H, [DW, DW]),
            ("GetProcessHandleCount", BL, [H, ctypes.POINTER(DW)]),
            ("SetPriorityClass", BL, [H, DW]),
            ("SetProcessAffinityMask", BL, [H, ctypes.c_size_t]),
            ("SetProcessInformation", BL, [H, ctypes.c_int, VP, DW]),
            ("CreateJobObjectW", H, [VP, wintypes.LPCWSTR]),
            ("SetInformationJobObject", BL, [H, ctypes.c_int, VP, DW]),
            ("AssignProcessToJobObject", BL, [H, H]),
            ("QueryFullProcessImageNameW", BL, [H, DW, wintypes.LPWSTR, ctypes.POINTER(DW)]),
            ("GlobalMemoryStatusEx", BL, [VP]),
            ("GetSystemTimes", BL, [VP, VP, VP]),
            ("GetProcessTimes", BL, [H, VP, VP, VP, VP]),
            ("GetProcessIoCounters", BL, [H, VP]),
            ("GetLogicalProcessorInformationEx", BL, [DW, VP, ctypes.POINTER(DW)]),
            ("GetTickCount64", ctypes.c_uint64, []),
        )
        for name, rt, at in sigs:
            fn = getattr(self.k32, name, None)
            if fn is not None:
                fn.restype = rt
                fn.argtypes = at

        self.psapi.GetProcessMemoryInfo.argtypes = [H, VP, DW]
        self.psapi.GetProcessMemoryInfo.restype = BL
        self.psapi.EmptyWorkingSet.argtypes = [H]
        self.psapi.EmptyWorkingSet.restype = BL

        self.u32.GetForegroundWindow.argtypes = []
        self.u32.GetForegroundWindow.restype = H
        self.u32.GetWindowThreadProcessId.argtypes = [H, ctypes.POINTER(DW)]
        self.u32.GetWindowThreadProcessId.restype = DW
        self.u32.GetWindowTextW.argtypes = [H, wintypes.LPWSTR, ctypes.c_int]
        self.u32.GetWindowTextW.restype = ctypes.c_int
        self.u32.GetLastInputInfo.argtypes = [VP]
        self.u32.GetLastInputInfo.restype = BL

        self.ntdll.NtSetInformationProcess.argtypes = [H, ctypes.c_ulong, VP, ctypes.c_ulong]
        self.ntdll.NtSetInformationProcess.restype = ctypes.c_long
        self.ntdll.NtQueryInformationProcess.argtypes = [H, ctypes.c_ulong, VP, ctypes.c_ulong, ctypes.POINTER(DW)]
        self.ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        self.ntdll.NtQuerySystemInformation.argtypes = [ctypes.c_ulong, VP, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        self.ntdll.NtQuerySystemInformation.restype = ctypes.c_long

        self.avrt = None
        try:
            avrt = ctypes.WinDLL("avrt", use_last_error=True)
            avrt.AvSetMmThreadCharacteristicsW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(DW)]
            avrt.AvSetMmThreadCharacteristicsW.restype = H
            avrt.AvRevertMmThreadCharacteristics.argtypes = [H]
            avrt.AvRevertMmThreadCharacteristics.restype = BL
            self.avrt = avrt
        except OSError:
            self.avrt = None

        self.pdh = None
        try:
            pdh = ctypes.WinDLL("pdh", use_last_error=True)
            pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(H)]
            pdh.PdhOpenQueryW.restype = ctypes.c_ulong
            pdh.PdhAddEnglishCounterW.argtypes = [H, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(H)]
            pdh.PdhAddEnglishCounterW.restype = ctypes.c_ulong
            pdh.PdhCollectQueryData.argtypes = [H]
            pdh.PdhCollectQueryData.restype = ctypes.c_ulong
            pdh.PdhGetFormattedCounterValue.argtypes = [H, DW, ctypes.POINTER(DW), VP]
            pdh.PdhGetFormattedCounterValue.restype = ctypes.c_ulong
            pdh.PdhCloseQuery.argtypes = [H]
            pdh.PdhCloseQuery.restype = ctypes.c_ulong
            self.pdh = pdh
        except OSError:
            self.pdh = None

        class _PE32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", DW), ("cntUsage", DW), ("th32ProcessID", DW),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", DW),
                ("cntThreads", DW), ("th32ParentProcessID", DW),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", DW),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", DW), ("PageFaultCount", DW),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        class _MEMSTAT(ctypes.Structure):
            _fields_ = [
                ("dwLength", DW), ("dwMemoryLoad", DW),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        class _POWER_THROTTLE(ctypes.Structure):
            _fields_ = [("Version", DW), ("ControlMask", DW), ("StateMask", DW)]

        class _MEM_PRIO(ctypes.Structure):
            _fields_ = [("MemoryPriority", DW)]

        class _JOB_CPU(ctypes.Structure):
            _fields_ = [("ControlFlags", DW), ("CpuRate", DW)]

        class _UNICODE_STRING(ctypes.Structure):
            _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]

        class _FT(ctypes.Structure):
            _fields_ = [("dwLowDateTime", DW), ("dwHighDateTime", DW)]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", DW), ("dwTime", DW)]

        class _PDH_FMT_VAL(ctypes.Structure):
            _fields_ = [("CStatus", DW), ("_pad", DW), ("doubleValue", ctypes.c_double)]

        self._PE32W = _PE32W
        self._PMC = _PMC
        self._MEMSTAT = _MEMSTAT
        self._POWER_THROTTLE = _POWER_THROTTLE
        self._MEM_PRIO = _MEM_PRIO
        self._JOB_CPU = _JOB_CPU
        self._UNICODE_STRING = _UNICODE_STRING
        self._FT = _FT
        self._IO_COUNTERS = _IO_COUNTERS
        self._LASTINPUTINFO = _LASTINPUTINFO
        self._PDH_FMT_VAL = _PDH_FMT_VAL
        self._prev_sys_times: tuple[int, int] | None = None
        self._homogeneous_pcore_cache: bool | None = None

        self.k32.Process32FirstW.argtypes = [H, ctypes.POINTER(_PE32W)]
        self.k32.Process32FirstW.restype = BL
        self.k32.Process32NextW.argtypes = [H, ctypes.POINTER(_PE32W)]
        self.k32.Process32NextW.restype = BL

    def self_handle_count(self) -> int:
        if not self.available:
            try:
                return len(os.listdir("/proc/self/fd"))
            except OSError:
                return 0
        cnt = wintypes.DWORD(0)
        if self.k32.GetProcessHandleCount(self.k32.GetCurrentProcess(), ctypes.byref(cnt)):
            return int(cnt.value)
        return 0

    def host_cpu_ram(self) -> dict[str, Any]:
        if not self.available:
            avail_gb, total_gb = 0.0, 0.0
            try:
                info = {}
                for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    k, _, v = ln.partition(":")
                    if v.strip():
                        info[k.strip()] = int(v.strip().split()[0])
                avail_gb = round(info.get("MemAvailable", 0) / 1048576.0, 2)
                total_gb = round(info.get("MemTotal", 0) / 1048576.0, 2)
            except Exception:
                pass
            load1 = round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else 0.0
            cpus = os.cpu_count() or 1
            cpu_pct = round(min(100.0, (load1 / cpus) * 100.0), 1)
            return {"cpu_pct": cpu_pct, "ram_free_gb": avail_gb, "ram_total_gb": total_gb, "cpu_count": cpus, "load1": load1}

        ms = self._MEMSTAT()
        ms.dwLength = ctypes.sizeof(ms)
        avail_gb = total_gb = 0.0
        mem_pct = 0.0
        if self.k32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            total_gb = round(ms.ullTotalPhys / 1073741824.0, 2)
            avail_gb = round(ms.ullAvailPhys / 1073741824.0, 2)
            mem_pct = float(ms.dwMemoryLoad)

        idle_ft, kern_ft, user_ft = self._FT(), self._FT(), self._FT()
        cpu_pct = 0.0
        if self.k32.GetSystemTimes(ctypes.byref(idle_ft), ctypes.byref(kern_ft), ctypes.byref(user_ft)):
            idle = (idle_ft.dwHighDateTime << 32) | idle_ft.dwLowDateTime
            tot = ((kern_ft.dwHighDateTime << 32) | kern_ft.dwLowDateTime) + ((user_ft.dwHighDateTime << 32) | user_ft.dwLowDateTime)
            if self._prev_sys_times is not None:
                di = idle - self._prev_sys_times[0]
                dt = tot - self._prev_sys_times[1]
                if dt > 0:
                    cpu_pct = round(max(0.0, min(100.0, (1.0 - di / dt) * 100.0)), 1)
            self._prev_sys_times = (idle, tot)

        return {
            "cpu_pct": cpu_pct,
            "ram_free_gb": avail_gb,
            "ram_total_gb": total_gb,
            "ram_pct": mem_pct,
            "cpu_count": os.cpu_count() or 1,
        }

    def foreground_info(self) -> dict[str, Any]:
        if not self.available:
            return {"pid": 0, "exe": "", "title": ""}
        hwnd = self.u32.GetForegroundWindow()
        if not hwnd:
            return {"pid": 0, "exe": "", "title": ""}
        pid = wintypes.DWORD(0)
        self.u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        tbuf = ctypes.create_unicode_buffer(160)
        self.u32.GetWindowTextW(hwnd, tbuf, 160)
        exe = ""
        if pid.value > 4:
            h = self.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid.value))
            if h:
                try:
                    ebuf = ctypes.create_unicode_buffer(260)
                    sz = wintypes.DWORD(260)
                    if self.k32.QueryFullProcessImageNameW(h, 0, ebuf, ctypes.byref(sz)):
                        exe = os.path.basename(ebuf.value).lower()
                finally:
                    self.k32.CloseHandle(h)
        return {"pid": int(pid.value), "exe": exe, "title": str(tbuf.value)[:96]}

    def read_cmdline(self, pid: int) -> str:
        if not self.available:
            try:
                return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
            except OSError:
                return ""
        if pid <= 4 or pid == os.getpid():
            return ""
        h = self.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            rlen = wintypes.DWORD(0)
            buf = ctypes.create_string_buffer(2048)
            st = int(self.ntdll.NtQueryInformationProcess(h, 60, buf, len(buf), ctypes.byref(rlen))) & 0xFFFFFFFF
            if st in (0xC0000004, 0xC0000023) and rlen.value > 0:
                buf = ctypes.create_string_buffer(min(32768, int(rlen.value) + 32))
                st = int(self.ntdll.NtQueryInformationProcess(h, 60, buf, len(buf), ctypes.byref(rlen))) & 0xFFFFFFFF
            if st != 0:
                return ""
            us = self._UNICODE_STRING.from_buffer_copy(buf.raw[: ctypes.sizeof(self._UNICODE_STRING)])
            if us.Buffer and us.Length > 0:
                return ctypes.wstring_at(us.Buffer, us.Length // 2)
        except Exception:
            return ""
        finally:
            self.k32.CloseHandle(h)
        return ""

    def snapshot_processes(self, *, read_cmdlines_for: frozenset[str] = frozenset({"node.exe", "python.exe", "pythonw.exe", "powershell.exe", "pwsh.exe"})) -> list[dict[str, Any]]:
        procs: list[dict[str, Any]] = []
        self_pid = os.getpid()
        if not self.available:
            proc_root = Path("/proc")
            if not proc_root.is_dir():
                return procs
            for ent in proc_root.iterdir():
                if not ent.name.isdigit():
                    continue
                pid = int(ent.name)
                try:
                    st = (ent / "status").read_text(encoding="utf-8", errors="ignore")
                    name, ppid, rss_kb, threads = "", 0, 0, 1
                    for ln in st.splitlines():
                        if ln.startswith("Name:"):
                            name = ln.split(":", 1)[1].strip()
                        elif ln.startswith("PPid:"):
                            ppid = int(ln.split(":", 1)[1].strip() or 0)
                        elif ln.startswith("VmRSS:"):
                            rss_kb = int(ln.split(":", 1)[1].strip().split()[0])
                        elif ln.startswith("Threads:"):
                            threads = int(ln.split(":", 1)[1].strip() or 1)
                    try:
                        hdls = len(os.listdir(ent / "fd"))
                    except OSError:
                        hdls = 0
                    procs.append({"pid": pid, "ppid": ppid, "exe": name.lower(), "threads": threads, "handles": hdls, "ws_mb": round(rss_kb / 1024.0, 1), "cmd": ""})
                except OSError:
                    continue
            return procs

        snap = self.k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return procs
        try:
            pe = self._PE32W()
            pe.dwSize = ctypes.sizeof(pe)
            ok = bool(self.k32.Process32FirstW(snap, ctypes.byref(pe)))
            while ok:
                pid = int(pe.th32ProcessID)
                ppid = int(pe.th32ParentProcessID)
                exe = str(pe.szExeFile or "").lower()
                threads = int(pe.cntThreads)
                handles = 0
                ws_mb = 0.0
                if pid == self_pid:
                    handles = self.self_handle_count()
                    pmc = self._PMC()
                    pmc.cb = ctypes.sizeof(pmc)
                    if self.psapi.GetProcessMemoryInfo(self.k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                        ws_mb = round(pmc.WorkingSetSize / 1048576.0, 1)
                elif pid > 4:
                    h = self.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if h:
                        try:
                            hc = wintypes.DWORD(0)
                            if self.k32.GetProcessHandleCount(h, ctypes.byref(hc)):
                                handles = int(hc.value)
                            pmc = self._PMC()
                            pmc.cb = ctypes.sizeof(pmc)
                            if self.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                                ws_mb = round(pmc.WorkingSetSize / 1048576.0, 1)
                        finally:
                            self.k32.CloseHandle(h)
                cmd = self.read_cmdline(pid)[:180] if (exe in read_cmdlines_for and pid != self_pid) else ""
                procs.append({"pid": pid, "ppid": ppid, "exe": exe, "threads": threads, "handles": handles, "ws_mb": ws_mb, "cmd": cmd})
                ok = bool(self.k32.Process32NextW(snap, ctypes.byref(pe)))
        finally:
            self.k32.CloseHandle(snap)
        return procs

    def set_priority(self, pid: int, prio: int) -> bool:
        if not self.available or pid <= 4:
            return False
        h = self.k32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            return bool(self.k32.SetPriorityClass(h, int(prio)))
        finally:
            self.k32.CloseHandle(h)

    def set_affinity(self, pid: int, mask: int) -> bool:
        if not self.available or pid <= 4 or mask <= 0:
            return False
        h = self.k32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            return bool(self.k32.SetProcessAffinityMask(h, ctypes.c_size_t(int(mask))))
        finally:
            self.k32.CloseHandle(h)

    def set_eco_qos(self, pid: int, enable: bool) -> bool:
        if not self.available or pid <= 4:
            return False
        h = self.k32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            st = self._POWER_THROTTLE(1, 0x1, 0x1 if enable else 0x0)
            return bool(self.k32.SetProcessInformation(h, 4, ctypes.byref(st), ctypes.sizeof(st)))
        finally:
            self.k32.CloseHandle(h)

    def set_memory_priority(self, pid: int, level: int) -> bool:
        if not self.available or pid <= 4:
            return False
        h = self.k32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            mp = self._MEM_PRIO(int(level))
            return bool(self.k32.SetProcessInformation(h, 0, ctypes.byref(mp), ctypes.sizeof(mp)))
        finally:
            self.k32.CloseHandle(h)

    def set_io_priority(self, pid: int, level: int) -> bool:
        if not self.available or pid <= 4:
            return False
        h = self.k32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            val = ctypes.c_ulong(int(level))
            return int(self.ntdll.NtSetInformationProcess(h, 33, ctypes.byref(val), ctypes.sizeof(val))) == 0
        finally:
            self.k32.CloseHandle(h)

    def empty_working_set(self, pid: int) -> tuple[bool, float]:
        if not self.available or pid <= 4:
            return False, 0.0
        h = self.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_SET_QUOTA, False, int(pid))
        if not h:
            return False, 0.0
        try:
            p1, p2 = self._PMC(), self._PMC()
            p1.cb = p2.cb = ctypes.sizeof(p1)
            before = p1.WorkingSetSize if self.psapi.GetProcessMemoryInfo(h, ctypes.byref(p1), p1.cb) else 0
            ok = bool(self.psapi.EmptyWorkingSet(h))
            after = p2.WorkingSetSize if (ok and self.psapi.GetProcessMemoryInfo(h, ctypes.byref(p2), p2.cb)) else before
            return ok, round(max(0, before - after) / 1048576.0, 2)
        finally:
            self.k32.CloseHandle(h)

    def create_cpu_job(self, cap_pct: int) -> int:
        if not self.available:
            return 0
        j = self.k32.CreateJobObjectW(None, None)
        if not j:
            return 0
        self.set_job_cpu_cap(int(j), cap_pct)
        return int(j)

    def set_job_cpu_cap(self, job: int, cap_pct: int) -> bool:
        if not self.available or not job:
            return False
        pct = max(10, min(100, int(cap_pct)))
        info = self._JOB_CPU(0x5 if pct < 100 else 0x0, min(10000, max(100, pct * 100)))
        return bool(self.k32.SetInformationJobObject(ctypes.c_void_p(job), 15, ctypes.byref(info), ctypes.sizeof(info)))

    def assign_to_job(self, job: int, pid: int) -> bool:
        if not self.available or not job or pid <= 4:
            return False
        h = self.k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
        if not h:
            return False
        try:
            return bool(self.k32.AssignProcessToJobObject(ctypes.c_void_p(job), h))
        finally:
            self.k32.CloseHandle(h)

    def close_handle(self, handle: int) -> None:
        if self.available and handle:
            self.k32.CloseHandle(ctypes.c_void_p(int(handle)))

    def is_homogeneous_pcore_cpu(self) -> bool:
        """Return True when CPU has no hybrid E-cores (e.g. Intel i5-11400 homogeneous P-cores)."""
        if not self.available:
            return True
        if self._homogeneous_pcore_cache is not None:
            return self._homogeneous_pcore_cache
        try:
            needed = wintypes.DWORD(0)
            # RelationProcessorCore = 0
            self.k32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(needed))
            if needed.value <= 0:
                self._homogeneous_pcore_cache = True
                return True
            buf = (ctypes.c_ubyte * int(needed.value))()
            if not self.k32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(needed)):
                self._homogeneous_pcore_cache = True
                return True
            off = 0
            eff_classes: set[int] = set()
            total = int(needed.value)
            while off + 10 <= total:
                rel = ctypes.c_uint32.from_buffer(buf, off).value
                sz = ctypes.c_uint32.from_buffer(buf, off + 4).value
                if sz <= 0:
                    break
                if rel == 0:
                    # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX -> Processor.EfficiencyClass at offset +9
                    eff_classes.add(int(buf[off + 9]))
                off += int(sz)
            self._homogeneous_pcore_cache = len(eff_classes) <= 1
        except Exception:
            self._homogeneous_pcore_cache = True
        return bool(self._homogeneous_pcore_cache)

    @contextmanager
    def protect_foreground_mmcss(self, task: str = "Window Manager") -> Iterator[dict[str, Any]]:
        """Cooperative Win32 MMCSS lane (`AvSetMmThreadCharacteristicsW`) with zero-leak revert."""
        info: dict[str, Any] = {"registered": False, "task": str(task or "Window Manager"), "reverted": False}
        handle = None
        if self.available and self.avrt is not None:
            try:
                idx = wintypes.DWORD(0)
                handle = self.avrt.AvSetMmThreadCharacteristicsW(info["task"], ctypes.byref(idx))
                info["registered"] = bool(handle)
                if handle:
                    info["task_index"] = int(idx.value)
            except Exception as exc:
                info["error"] = str(exc)
        try:
            yield info
        finally:
            if handle and self.avrt is not None:
                try:
                    info["reverted"] = bool(self.avrt.AvRevertMmThreadCharacteristics(handle))
                except Exception:
                    pass

    def user_idle_seconds(self) -> float | None:
        if not self.available:
            return None
        try:
            lii = self._LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(lii)
            if not self.u32.GetLastInputInfo(ctypes.byref(lii)):
                return None
            tick_now = int(self.k32.GetTickCount64()) & 0xFFFFFFFF
            elapsed_ms = (tick_now - int(lii.dwTime)) & 0xFFFFFFFF
            return round(elapsed_ms / 1000.0, 2)
        except Exception:
            return None

    def process_io_cpu(self, pid: int) -> tuple[int, int] | None:
        """Return `(read_ops + write_ops, kernel_ticks + user_ticks)` with zero handle leaks."""
        if not self.available or pid <= 4:
            return None
        h = self.k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            io = self._IO_COUNTERS()
            io_ops = 0
            if self.k32.GetProcessIoCounters(h, ctypes.byref(io)):
                io_ops = int(io.ReadOperationCount) + int(io.WriteOperationCount)
            fc, fe, fk, fu = self._FT(), self._FT(), self._FT(), self._FT()
            cpu_ticks = 0
            if self.k32.GetProcessTimes(h, ctypes.byref(fc), ctypes.byref(fe), ctypes.byref(fk), ctypes.byref(fu)):
                k = (int(fk.dwHighDateTime) << 32) | int(fk.dwLowDateTime)
                u = (int(fu.dwHighDateTime) << 32) | int(fu.dwLowDateTime)
                cpu_ticks = k + u
            return io_ops, cpu_ticks
        except Exception:
            return None
        finally:
            self.k32.CloseHandle(h)

    def processor_queue_length(self) -> float:
        """Read native OS Processor Queue Length (PDH -> NtQuerySystemInformation Ready threads -> /proc)."""
        if not self.available:
            try:
                parts = Path("/proc/loadavg").read_text(encoding="ascii", errors="ignore").split()
                if len(parts) >= 4 and "/" in parts[3]:
                    running = int(parts[3].split("/", 1)[0])
                    return float(max(0, running - 1))
            except Exception:
                pass
            return 0.0

        # 1) Try native PDH English counter first (works across all Windows locales outside restricted sandboxes)
        if self.pdh is not None:
            q = wintypes.HANDLE()
            c = wintypes.HANDLE()
            try:
                if self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(q)) == 0:
                    try:
                        if (
                            self.pdh.PdhAddEnglishCounterW(q, r"\System\Processor Queue Length", 0, ctypes.byref(c)) == 0
                            and self.pdh.PdhCollectQueryData(q) == 0
                        ):
                            val = self._PDH_FMT_VAL()
                            if self.pdh.PdhGetFormattedCounterValue(c, 0x00000200, None, ctypes.byref(val)) == 0:
                                return round(max(0.0, float(val.doubleValue)), 3)
                    finally:
                        self.pdh.PdhCloseQuery(q)
            except Exception:
                pass

        # 2) Fallback: native Win64 NtQuerySystemInformation(SystemProcessInformation=5) Ready-thread count
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            try:
                rlen = ctypes.c_ulong(0)
                self.ntdll.NtQuerySystemInformation(5, None, 0, ctypes.byref(rlen))
                buf_sz = max(65536, int(rlen.value) + 65536)
                buf = ctypes.create_string_buffer(buf_sz)
                st = int(self.ntdll.NtQuerySystemInformation(5, buf, buf_sz, ctypes.byref(rlen))) & 0xFFFFFFFF
                if st == 0 and rlen.value >= 256:
                    raw = buf.raw[: int(rlen.value)]
                    off = 0
                    ready_threads = 0
                    limit = len(raw)
                    while off + 256 <= limit:
                        nxt, nthr = struct.unpack_from("<II", raw, off)
                        for i in range(int(nthr)):
                            t_off = off + 256 + i * 80
                            if t_off + 72 > limit:
                                break
                            tstate = struct.unpack_from("<I", raw, t_off + 68)[0]
                            if tstate == 1:  # KTHREAD_STATE::Ready
                                ready_threads += 1
                        if nxt == 0:
                            break
                        off += int(nxt)
                    return float(ready_threads)
            except Exception:
                pass
        return 0.0


# ---------------------------------------------------------------------------
# PILLAR 7: Global Hardware Admission Gate (Anti-Thundering-Herd Semaphore)
# ---------------------------------------------------------------------------

class GlobalHardwareAdmissionGate:
    """Limits concurrent heavy builds/tests across all AI agents; routes overflow to Linux svhome."""

    def __init__(self, *, max_concurrent: int | None = None, default_ttl_s: float = 600.0) -> None:
        cpus = os.cpu_count() or 4
        self.max_concurrent = max(1, int(max_concurrent if max_concurrent is not None else max(1, cpus // 8)))
        self.default_ttl_s = max(30.0, float(default_ttl_s))
        self._lock = threading.Lock()
        self._active: dict[str, dict[str, Any]] = {}
        self._admitted_total = 0
        self._throttled_total = 0

    @staticmethod
    def is_heavy_command(command: str) -> bool:
        return bool(_HEAVY_CMD_RE.search(str(command or "")))

    def _prune_expired_locked(self, now: float) -> None:
        expired = [lid for lid, info in self._active.items() if now >= float(info.get("expires_at", 0.0))]
        for lid in expired:
            self._active.pop(lid, None)

    def admit(
        self,
        command: str,
        *,
        agent_id: str = "agent",
        conversation_id: str = "",
        ttl_s: float | None = None,
        exile_available: bool = False,
    ) -> dict[str, Any]:
        cmd = str(command or "").strip()
        if not self.is_heavy_command(cmd):
            return {"ok": True, "admitted": True, "heavy": False, "lease_id": ""}
        now = time.time()
        dur = max(30.0, min(1800.0, float(ttl_s or self.default_ttl_s)))
        with self._lock:
            self._prune_expired_locked(now)
            # Re-entrant for same conversation if already holding a slot
            if conversation_id:
                for lid, info in self._active.items():
                    if info.get("conversation_id") == conversation_id:
                        info["expires_at"] = now + dur
                        return {"ok": True, "admitted": True, "heavy": True, "lease_id": lid, "reentrant": True}
            if len(self._active) < self.max_concurrent:
                lid = f"adm_{uuid.uuid4().hex[:10]}"
                self._active[lid] = {
                    "lease_id": lid,
                    "command": cmd[:140],
                    "agent_id": str(agent_id or "agent")[:48],
                    "conversation_id": str(conversation_id or "")[:64],
                    "acquired_at": round(now, 2),
                    "expires_at": round(now + dur, 2),
                }
                self._admitted_total += 1
                return {
                    "ok": True,
                    "admitted": True,
                    "heavy": True,
                    "lease_id": lid,
                    "active_slots": len(self._active),
                    "max_concurrent": self.max_concurrent,
                }
            self._throttled_total += 1
            holders = list(self._active.values())
            return {
                "ok": True,
                "admitted": False,
                "heavy": True,
                "action": "exile_to_svhome" if exile_available else "queue_soft",
                "route_to": "svhome" if exile_available else "local_queue",
                "retry_after_ms": 3000,
                "active_slots": len(self._active),
                "max_concurrent": self.max_concurrent,
                "holders": holders,
                "advisory": (
                    f"[ADMISSION GATE] Heavy build slot busy ({len(self._active)}/{self.max_concurrent}: "
                    f"{holders[0]['command'][:60]}). "
                    + ("Offload to svhome via /v1/exorcist/exile-run or wait 3s." if exile_available else "Wait 3s to prevent CPU queue storm.")
                ),
            }

    def release(self, lease_id: str) -> dict[str, Any]:
        lid = str(lease_id or "").strip()
        with self._lock:
            removed = self._active.pop(lid, None) is not None
            return {"ok": True, "lease_id": lid, "released": removed, "active_slots": len(self._active)}

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._prune_expired_locked(time.time())
            return {
                "max_concurrent": self.max_concurrent,
                "active_slots": len(self._active),
                "active_leases": list(self._active.values()),
                "admitted_total": self._admitted_total,
                "throttled_total": self._throttled_total,
            }


# ---------------------------------------------------------------------------
# UNIFIED 7-PILLAR KERNEL-EXORCIST ENGINE
# ---------------------------------------------------------------------------

class KernelExorcistEngine:
    """Unified 7-pillar OS kernel rescue, handle-leak hunter, HDD-bypass, Cryo, Exile, and Admission Gate."""

    def __init__(
        self,
        state_dir: Path | str,
        *,
        mycelium_ref: Any = None,
        flash_root: Path | str | None = None,
        hdd_dev_root: Path | str | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._mycelium = mycelium_ref
        self._node_name = (socket.gethostname() or "local").strip()[:64]
        self.flash_root = Path(flash_root) if flash_root else (Path("V:/chimera_nvme_cache") if os.name == "nt" else self.state_dir / "flash_cache")
        self.hdd_dev_root = Path(hdd_dev_root) if hdd_dev_root else (Path("E:/DEV") if os.name == "nt" else self.state_dir / "dev_root")
        self._api = _WinKernelAPI()
        self.admission = GlobalHardwareAdmissionGate()
        self._lock = threading.Lock()
        self._prev_handles: dict[int, tuple[float, int]] = {}
        self._self_handle_baseline: tuple[float, int] = (time.time(), self._api.self_handle_count())
        self._gulag_job: int = 0
        self._gulag_cap_pct: int = 35
        self._gulag_pids: set[int] = set()
        self._onedrive_dam_active: bool = False
        self._homogeneous_pcore: bool = self._api.is_homogeneous_pcore_cpu()
        self._exempt_pids: set[int] = set()
        self._exempt_exes: set[str] = set()
        self._reflex_prev_io: dict[int, tuple[float, int, int]] = {}
        self._reflex_spike_since: dict[int, float] = {}
        self._reflex_active: dict[int, dict[str, Any]] = {}
        self._reflex_history: list[dict[str, Any]] = []
        self._stats: dict[str, Any] = {
            "enforce_runs": 0,
            "gulag_caged_total": 0,
            "onedrive_dam_runs": 0,
            "hydra_cryo_reclaimed_mb": 0.0,
            "exile_runs": 0,
            "junctions_created": 0,
            "vite_configs_patched": 0,
            "last_enforce_ts": 0.0,
            "mmcss_protections": 0,
            "predictive_reflex_evals": 0,
            "predictive_reflex_applied": 0,
            "law6_auto_rollbacks": 0,
        }

    def close(self) -> None:
        with self._lock:
            if self._gulag_job:
                self._api.close_handle(self._gulag_job)
                self._gulag_job = 0

    def _compute_apartheid_masks(self) -> tuple[int, int, int]:
        n = max(2, os.cpu_count() or 4)
        full = (1 << n) - 1
        if n <= 4:
            vip = 0b0011 & full
            gulag = (full ^ vip) or full
            return vip, gulag, full
        # On 12T (i5-11400): VIP Urban = CPU 0..3 (0x00F), Shock buffer = CPU 4..5, Industrial Gulag = CPU 6..11 (0xFC0)
        vip_n = max(2, n // 3)
        gulag_start = max(vip_n, n // 2)
        vip = (1 << vip_n) - 1
        gulag = full ^ ((1 << gulag_start) - 1)
        return vip, gulag or full, full

    @staticmethod
    def _expand_family(procs: list[dict[str, Any]], root_pid: int) -> set[int]:
        if root_pid <= 4:
            return set()
        children: dict[int, list[int]] = {}
        parent_of: dict[int, int] = {}
        for p in procs:
            pid, ppid = int(p["pid"]), int(p["ppid"])
            parent_of[pid] = ppid
            children.setdefault(ppid, []).append(pid)
        top = root_pid
        for _ in range(4):
            par = parent_of.get(top, 0)
            if par <= 4 or par == top:
                break
            top = par
        fam: set[int] = set()
        stack = [top, root_pid]
        while stack:
            cur = stack.pop()
            if cur in fam or cur <= 4:
                continue
            fam.add(cur)
            stack.extend(children.get(cur, ()))
        return fam

    # --- PILLAR 1: Handle-Leak Guillotine & Self-Handle Audit ---
    def audit_handles(self, *, procs: list[dict[str, Any]] | None = None, handle_threshold: int = 3000) -> dict[str, Any]:
        snap = procs if procs is not None else self._api.snapshot_processes()
        now = time.time()
        self_pid = os.getpid()
        self_hdls = self._api.self_handle_count()
        dt_self = max(1.0, now - self._self_handle_baseline[0])
        self_rate_min = round(((self_hdls - self._self_handle_baseline[1]) / dt_self) * 60.0, 2)

        offenders: list[dict[str, Any]] = []
        vite_leakers: list[dict[str, Any]] = []
        webview_hdls = 0
        webview_cnt = 0
        with self._lock:
            new_prev: dict[int, tuple[float, int]] = {}
            for p in snap:
                pid = int(p["pid"])
                hdls = int(p["handles"])
                exe = str(p["exe"])
                cmd = str(p.get("cmd") or "")
                new_prev[pid] = (now, hdls)
                if exe == "msedgewebview2.exe":
                    webview_hdls += hdls
                    webview_cnt += 1
                prev = self._prev_handles.get(pid)
                rate = 0.0
                if prev is not None and (now - prev[0]) >= 2.0:
                    rate = round(((hdls - prev[1]) / (now - prev[0])) * 60.0, 1)
                if hdls >= handle_threshold or rate >= 30.0:
                    rec = {"pid": pid, "exe": exe, "handles": hdls, "ws_mb": p["ws_mb"], "rate_per_min": rate, "cmd": cmd[:120]}
                    offenders.append(rec)
                    if "vite" in cmd.lower() or (exe == "node.exe" and hdls >= 4000):
                        vite_leakers.append(rec)
            self._prev_handles = new_prev

        offenders.sort(key=lambda x: x["handles"], reverse=True)
        return {
            "ok": True,
            "total_processes": len(snap),
            "total_handles": sum(int(p["handles"]) for p in snap),
            "chimera_self": {
                "pid": self_pid,
                "handles": self_hdls,
                "baseline_handles": self._self_handle_baseline[1],
                "rate_per_min": self_rate_min,
                "healthy": self_hdls < 1200 and self_rate_min < 15.0,
            },
            "webview2": {"count": webview_cnt, "handles": webview_hdls},
            "vite_leakers": vite_leakers[:8],
            "offenders": offenders[:12],
        }

    def patch_vite_watch_ignored(self, project_dir: Path | str, *, dry_run: bool = False) -> dict[str, Any]:
        """Safely inject `watch.ignored` into vite.config.{ts,js,mjs} to stop 13k+ handle leaks permanently."""
        root = Path(project_dir)
        cfg = None
        for name in ("vite.config.ts", "vite.config.js", "vite.config.mjs", "vite.config.mts"):
            cand = root / name
            if cand.is_file():
                cfg = cand
                break
        if cfg is None:
            return {"ok": False, "error": f"vite_config_not_found:{root}"}
        txt = cfg.read_text(encoding="utf-8", errors="replace")
        if "watch:" in txt and "node_modules" in txt and "ignored" in txt:
            return {"ok": True, "path": str(cfg), "already_protected": True, "changed": False}
        watch_snippet = "watch: { ignored: ['**/node_modules/**', '**/.git/**', '**/dist/**', '**/bin/**', '**/obj/**'] },"
        new_txt = txt
        if re.search(r"\bserver\s*:\s*\{", txt):
            new_txt = re.sub(r"(\bserver\s*:\s*\{)", r"\1\n    " + watch_snippet, txt, count=1)
        elif re.search(r"defineConfig\s*\(\s*\{", txt):
            new_txt = re.sub(r"(defineConfig\s*\(\s*\{)", r"\1\n  server: { " + watch_snippet + " },", txt, count=1)
        else:
            return {"ok": False, "error": "unrecognized_vite_config_shape", "path": str(cfg)}
        if not dry_run:
            bak = cfg.with_suffix(cfg.suffix + ".chimera.bak")
            if not bak.exists():
                bak.write_text(txt, encoding="utf-8")
            cfg.write_text(new_txt, encoding="utf-8")
            with self._lock:
                self._stats["vite_configs_patched"] += 1
        return {"ok": True, "path": str(cfg), "changed": True, "dry_run": dry_run}

    # --- PILLAR 2: Windows Spawn-Vaccine (Zero-Spawn Win32 Bridge + Storm Audit) ---
    def win32_native_snapshot(self, *, procs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """In-RAM Win32 telemetry replacing PowerShell Add-Type/csc.exe/AMSI loops (<2ms, 0 spawns)."""
        t0 = time.perf_counter()
        snap = procs if procs is not None else self._api.snapshot_processes()
        hr = self._api.host_cpu_ram()
        fg = self._api.foreground_info()
        colab_storms: list[dict[str, Any]] = []
        engine_servers: list[dict[str, Any]] = []
        pwsh_procs: list[dict[str, Any]] = []
        python_cnt = 0
        for p in snap:
            exe = str(p["exe"])
            cmd = str(p.get("cmd") or "")
            cl = cmd.lower()
            if "python" in exe:
                python_cnt += 1
            if "colab_cli" in cl or exe == "colab.exe":
                colab_storms.append({"pid": p["pid"], "exe": exe, "handles": p["handles"], "ws_mb": p["ws_mb"], "cmd": cmd[:100]})
            if "engine.server" in cl:
                engine_servers.append({"pid": p["pid"], "exe": exe, "ws_mb": p["ws_mb"], "cmd": cmd[:100]})
            if exe in ("powershell.exe", "pwsh.exe"):
                pwsh_procs.append({"pid": p["pid"], "exe": exe, "handles": p["handles"], "ws_mb": p["ws_mb"], "cmd": cmd[:100]})
        return {
            "ok": True,
            "zero_powershell_spawns": True,
            "host": hr,
            "foreground": fg,
            "python_count": python_cnt,
            "colab_storm_procs": colab_storms,
            "duplicate_engine_servers": engine_servers,
            "powershell_procs": pwsh_procs[:10],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # --- PILLAR 3: Law-2 Cooperative Silicon Governor (Zero-Choke Default, Legacy Opt-In) ---
    def enforce_silicon_apartheid(
        self,
        *,
        procs: list[dict[str, Any]] | None = None,
        cpu_pct: float | None = None,
        normal_cap_pct: int = 35,
        pl1_surf_cap_pct: int = 22,
        pl1_trigger_cpu_pct: float = 60.0,
        dry_run: bool = False,
        allow_hard_affinity: bool = False,
        allow_eco_qos: bool = False,
        allow_job_hard_cap: bool = False,
        legacy_apartheid: bool = False,
        protect_mmcss: bool = True,
    ) -> dict[str, Any]:
        """Law-2 cooperative OS hint governor (IoPriorityVeryLow + MemoryPriorityVeryLow + BELOW_NORMAL/IDLE + MMCSS).

        On homogeneous P-core CPUs (e.g. i5-11400 with 0 E-cores), hard affinity pinning (`gulag_mask`),
        `EcoQoS`, and hard Job CPU caps are DISABLED by default to prevent Priority Inversion (`Processor Queue`).
        Pass explicit opt-in flags (`allow_hard_affinity=True`, `allow_eco_qos=True`, or `legacy_apartheid=True`)
        only when explicitly requested.
        """
        snap = procs if procs is not None else self._api.snapshot_processes()
        hr = self._api.host_cpu_ram()
        cur_cpu = float(cpu_pct if cpu_pct is not None else hr.get("cpu_pct", 0.0))
        vip_mask, gulag_mask, full_mask = self._compute_apartheid_masks()
        fg = self._api.foreground_info()
        fg_fam = self._expand_family(snap, int(fg.get("pid") or 0))
        self_pid = os.getpid()

        eff_hard_aff = bool(allow_hard_affinity or legacy_apartheid)
        eff_eco_qos = bool(allow_eco_qos or legacy_apartheid)
        eff_job_cap = bool(allow_job_hard_cap or legacy_apartheid)

        pl1_surfing = cur_cpu >= float(pl1_trigger_cpu_pct)
        target_cap = int(pl1_surf_cap_pct if pl1_surfing else normal_cap_pct)

        if eff_job_cap and self._api.available and not dry_run:
            with self._lock:
                if not self._gulag_job:
                    self._gulag_job = self._api.create_cpu_job(target_cap)
                else:
                    self._api.set_job_cpu_cap(self._gulag_job, target_cap)
                self._gulag_cap_pct = target_cap

        with self._lock:
            exempt_pids = set(self._exempt_pids)
            exempt_exes = set(self._exempt_exes)

        vip_elevated: list[int] = []
        gulag_caged: list[dict[str, Any]] = []
        job_assigned = 0
        mmcss_protected = False

        def _apply_loop() -> None:
            nonlocal job_assigned
            for p in snap:
                pid = int(p["pid"])
                exe = str(p["exe"]).lower()
                cmd = str(p.get("cmd") or "").lower()
                if pid <= 4:
                    continue

                # VIP Urban Sanctuary: foreground window + dwm + chimera_tp
                if pid == self_pid or pid == fg.get("pid") or exe == "dwm.exe":
                    if not dry_run and self._api.available:
                        self._api.set_priority(pid, _ABOVE_NORMAL_PRIORITY_CLASS)
                        self._api.set_eco_qos(pid, False)
                    vip_elevated.append(pid)
                    continue

                if pid in fg_fam or exe in _NEVER_TOUCH_EXES or pid in exempt_pids or exe in exempt_exes:
                    continue

                is_gulag = (
                    exe in _GULAG_TARGET_EXES
                    or "colab_cli" in cmd
                    or "vite" in cmd
                    or "electron-build" in cmd
                    or (exe == "node.exe" and int(p.get("handles", 0)) >= 3000)
                )
                if not is_gulag:
                    continue

                is_sync = exe in _ONEDRIVE_EXES or "search" in exe
                aff_ok = job_ok = eco_ok = io_ok = mem_ok = prio_ok = False
                if not dry_run and self._api.available:
                    # Law-2 cooperative OS hints (always safe on homogeneous P-core i5-11400)
                    prio_ok = self._api.set_priority(pid, _IDLE_PRIORITY_CLASS if is_sync else _BELOW_NORMAL_PRIORITY_CLASS)
                    io_ok = self._api.set_io_priority(pid, _IO_PRIORITY_VERY_LOW)
                    mem_ok = self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                    # Opt-in legacy choke primitives ONLY when explicitly enabled
                    if eff_hard_aff:
                        aff_ok = self._api.set_affinity(pid, gulag_mask)
                    if eff_eco_qos:
                        eco_ok = self._api.set_eco_qos(pid, True)
                    if eff_job_cap and self._gulag_job:
                        job_ok = self._api.assign_to_job(self._gulag_job, pid)
                        if job_ok:
                            job_assigned += 1
                    with self._lock:
                        self._gulag_pids.add(pid)
                gulag_caged.append({
                    "pid": pid,
                    "exe": exe,
                    "aff": aff_ok,
                    "job": job_ok,
                    "eco": eco_ok,
                    "io": io_ok,
                    "mem_prio": mem_ok,
                    "prio": prio_ok,
                    "mode": "legacy_apartheid" if (eff_hard_aff or eff_eco_qos or eff_job_cap) else "law2_cooperative",
                })

        if protect_mmcss and not dry_run and self._api.available:
            with self._api.protect_foreground_mmcss("Window Manager") as mm_info:
                mmcss_protected = bool(mm_info.get("registered"))
                _apply_loop()
            if mmcss_protected:
                with self._lock:
                    self._stats["mmcss_protections"] += 1
        else:
            _apply_loop()

        law2_cooperative = not (eff_hard_aff or eff_eco_qos or eff_job_cap)
        with self._lock:
            self._stats["gulag_caged_total"] = len(gulag_caged)

        return {
            "ok": True,
            "dry_run": dry_run,
            "law2_cooperative": law2_cooperative,
            "law2_mode": "cooperative_os_hints" if law2_cooperative else "legacy_apartheid",
            "homogeneous_pcore_cpu": self._homogeneous_pcore,
            "allow_hard_affinity": eff_hard_aff,
            "allow_eco_qos": eff_eco_qos,
            "allow_job_hard_cap": eff_job_cap,
            "legacy_apartheid": bool(legacy_apartheid),
            "mmcss_protected": mmcss_protected,
            "suspend_called": False,
            "cpu_pct": cur_cpu,
            "pl1_thermal_surfing": pl1_surfing,
            "gulag_hard_cap_pct": target_cap,
            "vip_mask": hex(vip_mask),
            "gulag_mask": hex(gulag_mask),
            "full_mask": hex(full_mask),
            "vip_elevated": len(vip_elevated),
            "gulag_caged_count": len(gulag_caged),
            "job_hard_caged": job_assigned,
            "gulag_targets": gulag_caged[:20],
        }

    def release_apartheid(self) -> dict[str, Any]:
        snap = self._api.snapshot_processes()
        _, _, full_mask = self._compute_apartheid_masks()
        restored = 0
        with self._lock:
            if self._gulag_job:
                self._api.set_job_cpu_cap(self._gulag_job, 100)
            self._gulag_cap_pct = 100
            tracked_pids = set(self._gulag_pids) | set(self._reflex_active.keys())
        for p in snap:
            pid = int(p["pid"])
            exe = str(p["exe"]).lower()
            if exe in _GULAG_TARGET_EXES or pid in tracked_pids:
                self._api.set_eco_qos(pid, False)
                self._api.set_priority(pid, _NORMAL_PRIORITY_CLASS)
                self._api.set_io_priority(pid, _IO_PRIORITY_NORMAL)
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_NORMAL)
                self._api.set_affinity(pid, full_mask)
                restored += 1
        with self._lock:
            self._gulag_pids.clear()
            self._reflex_active.clear()
            self._onedrive_dam_active = False
        return {"ok": True, "restored": restored, "gulag_hard_cap_pct": 100}

    # --- PILLAR 4: HDD-Bypass Mirage (Law-2 OneDrive Burst-Dam + V:\ Flash Junction Engine) ---
    def engage_onedrive_dam(
        self,
        *,
        procs: list[dict[str, Any]] | None = None,
        trim_ws: bool = False,
        dry_run: bool = False,
        allow_hard_affinity: bool = False,
        allow_eco_qos: bool = False,
        legacy_apartheid: bool = False,
        ram_pct: float | None = None,
        ram_trim_threshold_pct: float = _RAM_WS_TRIM_THRESHOLD_PCT,
        force_trim_ws: bool = False,
    ) -> dict[str, Any]:
        """Law-2 cooperative OneDrive Burst-Dam.

        Applies `IoPriorityHint=VeryLow` + `MemoryPriority=VeryLow` + `IDLE_PRIORITY_CLASS`.
        NEVER pins hard affinity, NEVER enables EcoQoS, and NEVER calls `EmptyWorkingSet` when
        RAM < 78% unless explicitly opted in.
        """
        snap = procs if procs is not None else self._api.snapshot_processes()
        _, gulag_mask, _ = self._compute_apartheid_masks()
        hr = self._api.host_cpu_ram()
        cur_ram_pct = float(ram_pct if ram_pct is not None else hr.get("ram_pct", 0.0))

        eff_hard_aff = bool(allow_hard_affinity or legacy_apartheid)
        eff_eco_qos = bool(allow_eco_qos or legacy_apartheid)
        ws_trim_allowed = bool(trim_ws and (force_trim_ws or cur_ram_pct >= float(ram_trim_threshold_pct)))
        ws_trim_skipped_low_ram = bool(trim_ws and not ws_trim_allowed)

        with self._lock:
            exempt_pids = set(self._exempt_pids)
            exempt_exes = set(self._exempt_exes)

        targets = [
            p for p in snap
            if str(p["exe"]).lower() in _ONEDRIVE_EXES
            and int(p["pid"]) not in exempt_pids
            and str(p["exe"]).lower() not in exempt_exes
        ]
        throttled = 0
        reclaimed_mb = 0.0
        for p in targets:
            pid = int(p["pid"])
            if not dry_run and self._api.available:
                self._api.set_priority(pid, _IDLE_PRIORITY_CLASS)
                self._api.set_io_priority(pid, _IO_PRIORITY_VERY_LOW)
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                if eff_hard_aff:
                    self._api.set_affinity(pid, gulag_mask)
                if eff_eco_qos:
                    self._api.set_eco_qos(pid, True)
                if ws_trim_allowed:
                    _, rec = self._api.empty_working_set(pid)
                    reclaimed_mb += rec
                throttled += 1
        with self._lock:
            self._onedrive_dam_active = bool(throttled > 0)
            self._stats["onedrive_dam_runs"] += 1
        law2_cooperative = not (eff_hard_aff or eff_eco_qos) and not ws_trim_skipped_low_ram
        return {
            "ok": True,
            "dry_run": dry_run,
            "law2_cooperative": not (eff_hard_aff or eff_eco_qos),
            "law2_mode": "cooperative_os_hints" if not (eff_hard_aff or eff_eco_qos) else "legacy_apartheid",
            "allow_hard_affinity": eff_hard_aff,
            "allow_eco_qos": eff_eco_qos,
            "trim_ws_requested": bool(trim_ws),
            "ws_trim_allowed": ws_trim_allowed,
            "ws_trim_skipped_low_ram": ws_trim_skipped_low_ram,
            "ram_pct": round(cur_ram_pct, 2),
            "ram_trim_threshold_pct": float(ram_trim_threshold_pct),
            "suspend_called": False,
            "targets": len(targets),
            "throttled": throttled,
            "reclaimed_mb": round(reclaimed_mb, 2),
            "pids": [int(p["pid"]) for p in targets],
            "law2_strict": law2_cooperative,
        }

    # --- FRISTON / LAW-6 PREDICTIVE IO REFLEX & AUTO-ROLLBACK GUARD ---
    def evaluate_predictive_io_reflex(
        self,
        *,
        procs: list[dict[str, Any]] | None = None,
        user_interactive: bool | None = None,
        iops_threshold: float = 500.0,
        cpu_spike_pct: float = 30.0,
        min_sustained_s: float = 0.0,
        auto_activated: bool = False,
        now_ts: float | None = None,
        processor_queue_length: float | None = None,
        latency_ms: float | None = None,
        protect_mmcss: bool = True,
    ) -> dict[str, Any]:
        """Friston/Law-6 Predictive Reflex for sudden background dIOPS/dt or CPU spikes while user is interactive.

        Defaults strictly to Shadow Mode (`auto_activated=False`) per Law 6. When explicitly activated
        (`auto_activated=True`), applies ONLY Law-2 cooperative hints (`IoPriorityVeryLow`,
        `MemoryPriorityVeryLow`, `BELOW_NORMAL_PRIORITY_CLASS`) + foreground MMCSS protection, and records
        a baseline `Processor Queue` / latency snapshot for `verify_and_rollback_if_degraded()`.
        """
        now = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            self._stats["predictive_reflex_evals"] += 1
            exempt_pids = set(self._exempt_pids)
            exempt_exes = set(self._exempt_exes)

        if user_interactive is None:
            idle_s = self._api.user_idle_seconds()
            interactive = True if idle_s is None else (idle_s < 60.0)
        else:
            interactive = bool(user_interactive)

        if not interactive:
            return {
                "ok": True,
                "law2_compliant": True,
                "auto_activated": bool(auto_activated),
                "law6_shadow_only": not bool(auto_activated),
                "user_interactive": False,
                "skipped_reason": "user_idle",
                "candidates": [],
                "applied": [],
                "exempt_pids": sorted(exempt_pids),
                "exempt_exes": sorted(exempt_exes),
            }

        snap = procs if procs is not None else self._api.snapshot_processes()
        fg = self._api.foreground_info()
        fg_fam = self._expand_family(snap, int(fg.get("pid") or 0))
        self_pid = os.getpid()
        cpu_count = max(1, os.cpu_count() or 1)
        baseline_q = float(
            processor_queue_length
            if processor_queue_length is not None
            else self._api.processor_queue_length()
        )
        baseline_lat = float(latency_ms if latency_ms is not None else 0.0)

        candidates: list[dict[str, Any]] = []
        active_pids_seen: set[int] = set()

        for p in snap:
            pid = int(p["pid"])
            exe = str(p["exe"]).lower()
            active_pids_seen.add(pid)
            if (
                pid <= 4
                or pid == self_pid
                or pid in fg_fam
                or exe in _NEVER_TOUCH_EXES
                or exe in _IPC_PROTECTED_EXES
                or pid in exempt_pids
                or exe in exempt_exes
            ):
                continue

            d_iops: float | None = None
            proc_cpu: float | None = None
            if "iops_per_s" in p or "diops_dt" in p:
                d_iops = max(0.0, float(p.get("iops_per_s", p.get("diops_dt", 0.0)) or 0.0))
            if "cpu_pct" in p:
                proc_cpu = max(0.0, float(p.get("cpu_pct") or 0.0))

            if d_iops is None or proc_cpu is None:
                raw_io = p.get("io_ops")
                raw_ticks = p.get("cpu_ticks")
                if raw_io is None and procs is None:
                    sample = self._api.process_io_cpu(pid)
                    if sample is not None:
                        raw_io, raw_ticks = sample
                if raw_io is not None:
                    cur_io = int(raw_io)
                    cur_ticks = int(raw_ticks or 0)
                    with self._lock:
                        prev = self._reflex_prev_io.get(pid)
                        self._reflex_prev_io[pid] = (now, cur_io, cur_ticks)
                    if prev is not None and (now - prev[0]) > 0.05:
                        dt = now - prev[0]
                        if d_iops is None:
                            d_iops = max(0.0, (cur_io - prev[1]) / dt)
                        if proc_cpu is None and cur_ticks >= prev[2]:
                            # Win32 GetProcessTimes ticks are 100-ns intervals (1e7 ticks = 1 CPU-sec)
                            proc_cpu = min(100.0, max(0.0, ((cur_ticks - prev[2]) / (dt * 1e7 * cpu_count)) * 100.0))

            eff_iops = float(d_iops or 0.0)
            eff_cpu = float(proc_cpu or 0.0)
            triggered = (eff_iops >= float(iops_threshold)) or (eff_cpu >= float(cpu_spike_pct))
            if not triggered:
                with self._lock:
                    self._reflex_spike_since.pop(pid, None)
                continue

            with self._lock:
                first_seen = self._reflex_spike_since.setdefault(pid, now)
            sustained_s = max(0.0, now - first_seen)
            if sustained_s < float(min_sustained_s):
                continue

            z_iops = eff_iops / max(100.0, float(iops_threshold))
            z_cpu = eff_cpu / max(10.0, float(cpu_spike_pct))
            surprise = round(max(0.0, min(1.0, 1.0 - math.exp(-0.5 * max(z_iops, z_cpu) ** 2))), 4)
            candidates.append({
                "pid": pid,
                "exe": exe,
                "d_iops_per_s": round(eff_iops, 2),
                "cpu_pct": round(eff_cpu, 2),
                "sustained_s": round(sustained_s, 2),
                "surprise": surprise,
                "recommended_action": "cooperative_io_very_low",
                "applied": False,
            })

        # Prune stale PID entries from delta caches
        with self._lock:
            for stale_pid in list(self._reflex_prev_io.keys()):
                if stale_pid not in active_pids_seen:
                    self._reflex_prev_io.pop(stale_pid, None)
                    self._reflex_spike_since.pop(stale_pid, None)

        candidates.sort(key=lambda c: (c["surprise"], c["d_iops_per_s"], c["cpu_pct"]), reverse=True)
        applied: list[dict[str, Any]] = []
        mmcss_protected = False

        if auto_activated and candidates:
            def _apply_reflex() -> None:
                for cand in candidates:
                    pid = int(cand["pid"])
                    io_ok = mem_ok = prio_ok = False
                    if self._api.available:
                        io_ok = self._api.set_io_priority(pid, _IO_PRIORITY_VERY_LOW)
                        mem_ok = self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                        prio_ok = self._api.set_priority(pid, _BELOW_NORMAL_PRIORITY_CLASS)
                    cand["applied"] = True
                    rec = {
                        "pid": pid,
                        "exe": cand["exe"],
                        "applied_at": round(now, 3),
                        "baseline_queue": round(baseline_q, 3),
                        "baseline_latency_ms": round(baseline_lat, 3),
                        "d_iops_per_s": cand["d_iops_per_s"],
                        "cpu_pct": cand["cpu_pct"],
                        "io_priority_set": io_ok,
                        "memory_priority_set": mem_ok,
                        "priority_set": prio_ok,
                        "hard_affinity_used": False,
                        "eco_qos_used": False,
                        "suspend_used": False,
                    }
                    with self._lock:
                        self._reflex_active[pid] = rec
                        self._stats["predictive_reflex_applied"] += 1
                    applied.append(rec)

            if protect_mmcss and self._api.available:
                with self._api.protect_foreground_mmcss("Window Manager") as mm_info:
                    mmcss_protected = bool(mm_info.get("registered"))
                    _apply_reflex()
                if mmcss_protected:
                    with self._lock:
                        self._stats["mmcss_protections"] += 1
            else:
                _apply_reflex()

        return {
            "ok": True,
            "law2_compliant": True,
            "auto_activated": bool(auto_activated),
            "law6_shadow_only": not bool(auto_activated),
            "user_interactive": True,
            "baseline_processor_queue": round(baseline_q, 3),
            "baseline_latency_ms": round(baseline_lat, 3),
            "mmcss_protected": mmcss_protected,
            "candidates_count": len(candidates),
            "candidates": candidates,
            "applied_count": len(applied),
            "applied": applied,
            "exempt_pids": sorted(exempt_pids),
            "exempt_exes": sorted(exempt_exes),
        }

    def verify_and_rollback_if_degraded(
        self,
        *,
        pids: list[int] | None = None,
        current_processor_queue: float | None = None,
        current_latency_ms: float | None = None,
        max_queue_delta: float = 2.0,
        max_queue_abs: float = 12.0,
        max_latency_delta_ms: float = 8.0,
        exempt_by_exe: bool = True,
    ) -> dict[str, Any]:
        """Law-6 Auto-Rollback Guard: verify Processor Queue & latency after reflex; rollback & exempt if degraded."""
        cur_q = float(
            current_processor_queue
            if current_processor_queue is not None
            else self._api.processor_queue_length()
        )
        cur_lat = float(current_latency_ms) if current_latency_ms is not None else None

        with self._lock:
            target_pids = list(pids) if pids is not None else list(self._reflex_active.keys())
            active_items = [
                (int(p), dict(self._reflex_active[int(p)]))
                for p in target_pids
                if int(p) in self._reflex_active
            ]

        rolled_back: list[dict[str, Any]] = []
        kept_active: list[dict[str, Any]] = []

        for pid, rec in active_items:
            base_q = float(rec.get("baseline_queue", 0.0))
            base_lat = float(rec.get("baseline_latency_ms", 0.0))
            q_delta = cur_q - base_q
            lat_delta = (cur_lat - base_lat) if cur_lat is not None else 0.0

            reasons: list[str] = []
            if q_delta > float(max_queue_delta):
                reasons.append(f"processor_queue_delta:{q_delta:+.2f}>{max_queue_delta}")
            if cur_q >= float(max_queue_abs) and cur_q > base_q:
                reasons.append(f"processor_queue_abs:{cur_q:.2f}>={max_queue_abs}")
            if cur_lat is not None and lat_delta > float(max_latency_delta_ms):
                reasons.append(f"latency_delta_ms:{lat_delta:+.2f}>{max_latency_delta_ms}")

            if reasons:
                if self._api.available:
                    self._api.set_io_priority(pid, _IO_PRIORITY_NORMAL)
                    self._api.set_memory_priority(pid, _MEMORY_PRIORITY_NORMAL)
                    self._api.set_priority(pid, _NORMAL_PRIORITY_CLASS)
                    self._api.set_eco_qos(pid, False)
                exe = str(rec.get("exe") or "").lower()
                with self._lock:
                    self._reflex_active.pop(pid, None)
                    self._exempt_pids.add(pid)
                    if exempt_by_exe and exe:
                        self._exempt_exes.add(exe)
                    self._stats["law6_auto_rollbacks"] += 1
                    rb_rec = {
                        "pid": pid,
                        "exe": exe,
                        "reasons": reasons,
                        "baseline_queue": base_q,
                        "current_queue": round(cur_q, 3),
                        "queue_delta": round(q_delta, 3),
                        "baseline_latency_ms": base_lat,
                        "current_latency_ms": round(cur_lat, 3) if cur_lat is not None else None,
                        "latency_delta_ms": round(lat_delta, 3) if cur_lat is not None else None,
                        "exempted_pid": True,
                        "exempted_exe": bool(exempt_by_exe and exe),
                        "rolled_back_at": round(time.time(), 3),
                    }
                    self._reflex_history.append(rb_rec)
                    if len(self._reflex_history) > 64:
                        self._reflex_history = self._reflex_history[-64:]
                rolled_back.append(rb_rec)
            else:
                kept_active.append({
                    "pid": pid,
                    "exe": rec.get("exe", ""),
                    "queue_delta": round(q_delta, 3),
                    "latency_delta_ms": round(lat_delta, 3) if cur_lat is not None else None,
                })

        with self._lock:
            ex_pids = sorted(self._exempt_pids)
            ex_exes = sorted(self._exempt_exes)

        return {
            "ok": True,
            "degraded": bool(rolled_back),
            "rolled_back_count": len(rolled_back),
            "rolled_back": rolled_back,
            "kept_active_count": len(kept_active),
            "kept_active": kept_active,
            "current_processor_queue": round(cur_q, 3),
            "current_latency_ms": round(cur_lat, 3) if cur_lat is not None else None,
            "exempt_pids": ex_pids,
            "exempt_exes": ex_exes,
        }

    def clear_reflex_exemptions(self) -> dict[str, Any]:
        with self._lock:
            n_p = len(self._exempt_pids)
            n_e = len(self._exempt_exes)
            self._exempt_pids.clear()
            self._exempt_exes.clear()
        return {"ok": True, "cleared_pids": n_p, "cleared_exes": n_e}

    def _manifest_path(self) -> Path:
        return self.flash_root / "manifest.json"

    def _load_junction_manifest(self) -> dict[str, Any]:
        mp = self._manifest_path()
        try:
            if mp.is_file():
                return json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {"schema": "chimera.hdd_bypass.v1", "junctions": {}}

    def _save_junction_manifest(self, data: dict[str, Any]) -> None:
        self.flash_root.mkdir(parents=True, exist_ok=True)
        mp = self._manifest_path()
        tmp = mp.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, mp)

    @staticmethod
    def _is_reparse_or_link(p: Path) -> bool:
        if p.is_symlink():
            return True
        if os.name == "nt" and p.exists():
            try:
                attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
                return attrs != 0xFFFFFFFF and bool(attrs & 0x0400)
            except Exception:
                return False
        return False

    def scan_hdd_hotspots(self, *, dev_root: Path | str | None = None, max_depth: int = 2, time_budget_s: float = 3.5, max_dirs: int = 300) -> dict[str, Any]:
        root = Path(dev_root) if dev_root else self.hdd_dev_root
        if not root.is_dir():
            return {"ok": True, "root": str(root), "exists": False, "hotspots": [], "already_junctioned": []}
        hotspots: list[dict[str, Any]] = []
        junctioned: list[str] = []
        deadline = time.perf_counter() + max(0.5, float(time_budget_s))
        dirs_scanned = 0
        truncated = False

        def _walk(cur: Path, depth: int) -> None:
            nonlocal dirs_scanned, truncated
            if depth > max_depth or dirs_scanned >= max_dirs or time.perf_counter() >= deadline:
                truncated = True
                return
            dirs_scanned += 1
            try:
                entries = list(os.scandir(cur))
            except OSError:
                return
            for ent in entries:
                if time.perf_counter() >= deadline:
                    truncated = True
                    return
                try:
                    if not ent.is_dir(follow_symlinks=True):
                        continue
                except OSError:
                    continue
                nm = ent.name
                if nm in (".git", ".hg", ".svn", "$RECYCLE.BIN", "System Volume Information"):
                    continue
                p_ent = Path(ent.path)
                if nm in _HDD_CACHE_DIR_NAMES:
                    if self._is_reparse_or_link(p_ent):
                        junctioned.append(str(p_ent))
                    else:
                        hotspots.append({"path": str(p_ent), "name": nm, "repo": cur.name})
                    continue
                if depth < max_depth and not self._is_reparse_or_link(p_ent):
                    _walk(p_ent, depth + 1)

        _walk(root, 0)
        flash_free_gb = 0.0
        try:
            if self.flash_root.exists() or Path(self.flash_root.anchor or "/").exists():
                flash_free_gb = round(shutil.disk_usage(self.flash_root.anchor or str(self.flash_root)).free / 1073741824.0, 2)
        except OSError:
            flash_free_gb = 0.0
        return {
            "ok": True,
            "root": str(root),
            "flash_root": str(self.flash_root),
            "flash_free_gb": flash_free_gb,
            "dirs_scanned": dirs_scanned,
            "truncated": truncated,
            "hotspots_count": len(hotspots),
            "hotspots": hotspots[:40],
            "already_junctioned": junctioned[:40],
        }

    def bypass_dir_to_flash(self, src_dir: Path | str, *, dry_run: bool = False) -> dict[str, Any]:
        """Atomically relocate an unlocked HDD cache directory to flash V:\\ and drop a transparent NTFS Junction."""
        src = Path(src_dir).resolve()
        if not src.exists() or not src.is_dir():
            return {"ok": False, "error": f"dir_not_found:{src}"}
        if self._is_reparse_or_link(src):
            return {"ok": True, "src": str(src), "already_junctioned": True}
        if "onedrive" in str(src).lower():
            return {"ok": False, "error": "refuse_onedrive_managed_dir"}
        if src.name not in _HDD_CACHE_DIR_NAMES and not src.name.endswith("_cache"):
            return {"ok": False, "error": f"not_a_safe_cache_dir:{src.name}"}

        slug = f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', src.parent.name)}_{src.name}_{_blake2s_hex(str(src).encode())[:8]}"
        dst = self.flash_root / slug
        if dry_run:
            return {"ok": True, "dry_run": True, "src": str(src), "dst": str(dst)}

        self.flash_root.mkdir(parents=True, exist_ok=True)
        bak = src.with_name(f"{src.name}.chimera_bak_{uuid.uuid4().hex[:6]}")
        try:
            # Test unlock by atomic rename first (fails immediately if any file inside is locked!)
            os.rename(src, bak)
        except OSError as exc:
            return {"ok": False, "error": f"dir_locked_cannot_bypass:{exc}", "src": str(src)}

        try:
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(bak, dst, symlinks=True)
            if os.name == "nt":
                cp = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(src), str(dst)],
                    capture_output=True, text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=20,
                )
                if cp.returncode != 0:
                    raise RuntimeError(cp.stderr or cp.stdout or "mklink_failed")
            else:
                os.symlink(dst, src, target_is_directory=True)
            shutil.rmtree(bak, ignore_errors=True)
        except Exception as exc:
            # Atomic rollback if anything failed!
            if not src.exists() and bak.exists():
                try:
                    os.rename(bak, src)
                except OSError:
                    pass
            return {"ok": False, "error": f"junction_failed_rolled_back:{exc}", "src": str(src)}

        man = self._load_junction_manifest()
        man.setdefault("junctions", {})[str(src)] = {"src": str(src), "dst": str(dst), "created_at": round(time.time(), 2)}
        self._save_junction_manifest(man)
        with self._lock:
            self._stats["junctions_created"] += 1
        return {"ok": True, "src": str(src), "dst": str(dst), "junctioned": True}

    def rollback_junction(self, src_dir: Path | str) -> dict[str, Any]:
        src = Path(src_dir)
        man = self._load_junction_manifest()
        rec = (man.get("junctions") or {}).get(str(src.resolve())) or (man.get("junctions") or {}).get(str(src))
        if not rec:
            return {"ok": False, "error": f"junction_not_in_manifest:{src}"}
        dst = Path(rec["dst"])
        if not dst.is_dir():
            return {"ok": False, "error": f"flash_target_missing:{dst}"}
        if self._is_reparse_or_link(src):
            if os.name == "nt":
                os.rmdir(src)
            else:
                src.unlink()
        shutil.copytree(dst, src, symlinks=True)
        shutil.rmtree(dst, ignore_errors=True)
        man["junctions"].pop(rec["src"], None)
        self._save_junction_manifest(man)
        return {"ok": True, "restored": str(src)}

    # --- PILLAR 5: Asymmetric Exile to Linux `svhome` ---
    def execute_exiled_local(self, command: str, *, cwd: str = "", timeout_s: float = 60.0) -> dict[str, Any]:
        """Authenticated peer handler executing safe build/test/probe commands locally (e.g. on Linux svhome)."""
        cmd = str(command or "").strip()
        if not cmd:
            return {"ok": False, "error": "empty_command"}
        if _UNSAFE_EXILE_RE.search(cmd):
            return {"ok": False, "error": "unsafe_exile_command_vetoed"}
        work_dir = cwd if (cwd and Path(cwd).is_dir()) else str(Path.home())
        t0 = time.perf_counter()
        try:
            cp = subprocess.run(
                cmd,
                shell=True,
                cwd=work_dir,
                capture_output=True,
                text=True,
                timeout=max(2.0, min(180.0, float(timeout_s))),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            out_s = (cp.stdout or "")[-16000:]
            err_s = (cp.stderr or "")[-8000:]
            dg = _blake2s_hex((out_s + "\n" + err_s).encode("utf-8", errors="replace"))
            return {
                "ok": cp.returncode == 0,
                "exit_code": cp.returncode,
                "executed_on": self._node_name,
                "host_os": platform.system().lower(),
                "stdout": out_s,
                "stderr": err_s,
                "output_blake2s": dg,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "exile_timeout", "executed_on": self._node_name}
        except Exception as exc:
            return {"ok": False, "error": f"exile_exec_error:{exc}", "executed_on": self._node_name}

    def exile_run_remote(self, command: str, *, cwd: str = "", timeout_s: float = 45.0) -> dict[str, Any]:
        """Offload a heavy build/test command over Tailscale to 24/7 Linux svhome (0% Windows CPU, 0 AMSI)."""
        mm = self._mycelium
        if mm is None or getattr(mm, "mode", "island") != "federated":
            return {"ok": False, "error": "mesh_not_federated"}
        headers = {"Content-Type": "application/json"}
        if hasattr(mm, "_auth_headers"):
            headers.update(mm._auth_headers())
        payload = json.dumps({"command": command, "cwd": cwd, "timeout_s": timeout_s}).encode("utf-8")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        peers = mm.list_peers() if hasattr(mm, "list_peers") else []
        # Prefer Linux hub `svhome` first
        peers_sorted = sorted(peers, key=lambda x: (0 if "svhome" in str(x.get("name", "")).lower() else 1))
        for peer in peers_sorted:
            for ep in peer.get("endpoints") or []:
                try:
                    req = urllib.request.Request(f"{ep}/v1/exorcist/exile-run", data=payload, headers=headers, method="POST")
                    with opener.open(req, timeout=max(5.0, float(timeout_s) + 5.0)) as r:
                        res = json.loads(r.read().decode("utf-8", errors="replace"))
                    if isinstance(res, dict) and ("exit_code" in res or res.get("ok")):
                        res["exiled_to_peer"] = peer.get("name", ep)
                        with self._lock:
                            self._stats["exile_runs"] += 1
                        return res
                except Exception:
                    continue
        return {"ok": False, "error": "no_reachable_exile_peer"}

    # --- PILLAR 6: Hydra WebView2 / Secondary Chromium Cryo-Freezer ---
    def hydra_cryo_sweep(
        self,
        *,
        procs: list[dict[str, Any]] | None = None,
        min_ws_mb: float = 35.0,
        max_targets: int = 64,
        dry_run: bool = False,
        allow_eco_qos: bool = False,
        ram_pct: float | None = None,
        ram_trim_threshold_pct: float = _RAM_WS_TRIM_THRESHOLD_PCT,
        force_trim_ws: bool = False,
    ) -> dict[str, Any]:
        """Law-2 focus-safe MemoryPriority=VeryLow + RAM>=78%-gated working-set sculpting on cold browser leaves."""
        snap = procs if procs is not None else self._api.snapshot_processes()
        hr = self._api.host_cpu_ram()
        cur_ram_pct = float(ram_pct if ram_pct is not None else hr.get("ram_pct", 0.0))
        ws_trim_allowed = bool(force_trim_ws or cur_ram_pct >= float(ram_trim_threshold_pct))

        fg = self._api.foreground_info()
        fg_fam = self._expand_family(snap, int(fg.get("pid") or 0))
        parent_pids = {int(p["ppid"]) for p in snap if int(p["ppid"]) > 4}
        self_pid = os.getpid()

        with self._lock:
            exempt_pids = set(self._exempt_pids)
            exempt_exes = set(self._exempt_exes)

        candidates: list[dict[str, Any]] = []
        for p in snap:
            pid = int(p["pid"])
            exe = str(p["exe"]).lower()
            if pid <= 4 or pid == self_pid or pid in fg_fam or exe in _NEVER_TOUCH_EXES:
                continue
            if pid in exempt_pids or exe in exempt_exes:
                continue
            if exe not in _HYDRA_CRYO_EXES:
                continue
            # Leaf-only safety for chrome/msedge (never touch main broker), full sweep for background webview2/comet/deepseek
            if exe in ("chrome.exe", "msedge.exe") and pid in parent_pids:
                continue
            if float(p["ws_mb"]) < float(min_ws_mb):
                continue
            candidates.append(p)

        candidates.sort(key=lambda x: float(x["ws_mb"]), reverse=True)
        trimmed = 0
        reclaimed_mb = 0.0
        by_exe: Counter[str] = Counter()
        for p in candidates[:max_targets]:
            pid = int(p["pid"])
            exe = str(p["exe"]).lower()
            if not dry_run and self._api.available:
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                self._api.set_io_priority(pid, _IO_PRIORITY_VERY_LOW)
                if allow_eco_qos:
                    self._api.set_eco_qos(pid, True)
                if ws_trim_allowed:
                    ok, rec = self._api.empty_working_set(pid)
                    if ok:
                        trimmed += 1
                        reclaimed_mb += rec
                        by_exe[exe] += 1
                else:
                    trimmed += 1
                    by_exe[exe] += 1
            else:
                trimmed += 1
                by_exe[exe] += 1

        with self._lock:
            self._stats["hydra_cryo_reclaimed_mb"] = round(float(self._stats["hydra_cryo_reclaimed_mb"]) + reclaimed_mb, 2)

        return {
            "ok": True,
            "dry_run": dry_run,
            "law2_cooperative": not bool(allow_eco_qos),
            "ram_pct": round(cur_ram_pct, 2),
            "ram_trim_threshold_pct": float(ram_trim_threshold_pct),
            "ws_trim_allowed": ws_trim_allowed,
            "candidates": len(candidates),
            "trimmed": trimmed,
            "reclaimed_mb": round(reclaimed_mb, 2),
            "by_exe": dict(by_exe),
        }

    # --- UNIFIED 7-PILLAR SWEEP & STATUS ---
    def enforce_all(
        self,
        *,
        dry_run: bool = False,
        trim_hydra: bool = True,
        trim_onedrive_ws: bool = False,
    ) -> dict[str, Any]:
        """Run Pillars 1, 2, 3, 4 (OneDrive Dam), and 6 in one <150ms Law-2 cooperative kernel sweep."""
        t0 = time.perf_counter()
        snap = self._api.snapshot_processes()
        p1 = self.audit_handles(procs=snap)
        p2 = self.win32_native_snapshot(procs=snap)
        p3 = self.enforce_silicon_apartheid(procs=snap, cpu_pct=p2["host"].get("cpu_pct"), dry_run=dry_run)
        p4 = self.engage_onedrive_dam(procs=snap, trim_ws=trim_onedrive_ws, dry_run=dry_run)
        p6 = self.hydra_cryo_sweep(procs=snap, dry_run=dry_run) if trim_hydra else {"ok": True, "trimmed": 0, "reclaimed_mb": 0.0}
        with self._lock:
            self._stats["enforce_runs"] += 1
            self._stats["last_enforce_ts"] = round(time.time(), 2)
        return {
            "ok": True,
            "dry_run": dry_run,
            "law2_cooperative": True,
            "node": self._node_name,
            "pillar_1_handles": p1,
            "pillar_2_spawn_vaccine": p2,
            "pillar_3_silicon_apartheid": p3,
            "pillar_4_onedrive_dam": p4,
            "pillar_6_hydra_cryo": p6,
            "pillar_7_admission_gate": self.admission.status(),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def status(self) -> dict[str, Any]:
        snap = self._api.snapshot_processes()
        h_audit = self.audit_handles(procs=snap)
        sp = self.win32_native_snapshot(procs=snap)
        man = self._load_junction_manifest()
        with self._lock:
            reflex_active_n = len(self._reflex_active)
            ex_pids = sorted(self._exempt_pids)
            ex_exes = sorted(self._exempt_exes)
            stats_copy = dict(self._stats)
        return {
            "ok": True,
            "engine": "CHIMERA Kernel-Exorcist (7-Pillar OS Rescue & Multi-Agent Governor)",
            "node": self._node_name,
            "host_os": platform.system().lower(),
            "law2_policy": "cooperative_os_hints_default",
            "homogeneous_pcore_cpu": self._homogeneous_pcore,
            "host": sp["host"],
            "chimera_self_handles": h_audit["chimera_self"],
            "total_processes": h_audit["total_processes"],
            "total_handles": h_audit["total_handles"],
            "vite_leakers": len(h_audit["vite_leakers"]),
            "webview2": h_audit["webview2"],
            "colab_storms": len(sp["colab_storm_procs"]),
            "duplicate_engine_servers": len(sp["duplicate_engine_servers"]),
            "gulag_hard_cap_pct": self._gulag_cap_pct,
            "gulag_caged_pids": len(self._gulag_pids),
            "onedrive_dam_active": self._onedrive_dam_active,
            "flash_junctions": len(man.get("junctions") or {}),
            "reflex_active_count": reflex_active_n,
            "reflex_exempt_pids": ex_pids,
            "reflex_exempt_exes": ex_exes,
            "admission_gate": self.admission.status(),
            "stats": stats_copy,
        }
