"""CHIMERA Kernel-Exorcist (7-Pillar OS Kernel Rescue & Multi-Agent Governor).

Pure Python stdlib + isolated 64-bit Win32 ctypes / Linux /proc substrate (< 1 MiB RSS):
  1. HandleLeakGuillotine & SelfHandleExorcist — Tracks d(Handles)/dt per PID & self; patches vite watch.ignored.
  2. WindowsSpawnVaccine — Zero-spawn Win32 ctypes telemetry bridge (0 PowerShell/csc.exe/AMSI) + spawn-storm detector.
  3. SiliconApartheidGovernor — 2-Nation CPU partitioning (VIP Urban 0..3 vs Industrial Gulag 6..11) + Win32 Job HARD_CAP
     with dynamic PL1-Thermal-Surfing (35% -> 22% under sustained load so VIP cores surge back to Turbo).
  4. HddBypassMirage — Real OneDrive Burst-Dam (EcoQoS + Idle + IoPriority VeryLow + WorkingSet trim) +
     safe NTFS Junction relocation of hot HDD build caches (node_modules/.vite/dist/bin/obj) to flash V:\\.
  5. AsymmetricExileRouter — Authenticated cross-node build/test offload to 24/7 Linux `svhome` over Tailscale.
  6. HydraWebViewCryoFreezer — Focus-safe EcoQoS + MemoryPriority=VeryLow + lossless EmptyWorkingSet on cold
     msedgewebview2 / comet / background browser leaf renderers.
  7. GlobalHardwareAdmissionGate — Anti-Thundering-Herd heavy-build semaphore across all concurrent AI agents.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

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

_NEVER_TOUCH_EXES = frozenset(
    {
        "system", "idle", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
        "services.exe", "lsass.exe", "dwm.exe", "fontdrvhost.exe", "audiodg.exe", "explorer.exe",
        "svchost.exe", "sihost.exe", "taskhostw.exe", "ctfmon.exe", "memcompression",
        "acad.exe", "accoreconsole.exe", "t3 code (beta).exe", "t3 code.exe", "agy.exe",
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

        self.ntdll.NtSetInformationProcess.argtypes = [H, ctypes.c_ulong, VP, ctypes.c_ulong]
        self.ntdll.NtSetInformationProcess.restype = ctypes.c_long
        self.ntdll.NtQueryInformationProcess.argtypes = [H, ctypes.c_ulong, VP, ctypes.c_ulong, ctypes.POINTER(DW)]
        self.ntdll.NtQueryInformationProcess.restype = ctypes.c_long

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

        self._PE32W = _PE32W
        self._PMC = _PMC
        self._MEMSTAT = _MEMSTAT
        self._POWER_THROTTLE = _POWER_THROTTLE
        self._MEM_PRIO = _MEM_PRIO
        self._JOB_CPU = _JOB_CPU
        self._UNICODE_STRING = _UNICODE_STRING
        self._FT = _FT
        self._prev_sys_times: tuple[int, int] | None = None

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
        self._stats: dict[str, Any] = {
            "enforce_runs": 0,
            "gulag_caged_total": 0,
            "onedrive_dam_runs": 0,
            "hydra_cryo_reclaimed_mb": 0.0,
            "exile_runs": 0,
            "junctions_created": 0,
            "vite_configs_patched": 0,
            "last_enforce_ts": 0.0,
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

    # --- PILLAR 3: Silicon-Apartheid (2-Nation CPU Partitioning + PL1-Thermal-Surfing) ---
    def enforce_silicon_apartheid(
        self,
        *,
        procs: list[dict[str, Any]] | None = None,
        cpu_pct: float | None = None,
        normal_cap_pct: int = 35,
        pl1_surf_cap_pct: int = 22,
        pl1_trigger_cpu_pct: float = 60.0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        snap = procs if procs is not None else self._api.snapshot_processes()
        hr = self._api.host_cpu_ram()
        cur_cpu = float(cpu_pct if cpu_pct is not None else hr.get("cpu_pct", 0.0))
        vip_mask, gulag_mask, full_mask = self._compute_apartheid_masks()
        fg = self._api.foreground_info()
        fg_fam = self._expand_family(snap, int(fg.get("pid") or 0))
        self_pid = os.getpid()

        pl1_surfing = cur_cpu >= float(pl1_trigger_cpu_pct)
        target_cap = int(pl1_surf_cap_pct if pl1_surfing else normal_cap_pct)

        if self._api.available and not dry_run:
            with self._lock:
                if not self._gulag_job:
                    self._gulag_job = self._api.create_cpu_job(target_cap)
                else:
                    self._api.set_job_cpu_cap(self._gulag_job, target_cap)
                self._gulag_cap_pct = target_cap

        vip_elevated: list[int] = []
        gulag_caged: list[dict[str, Any]] = []
        job_assigned = 0

        for p in snap:
            pid = int(p["pid"])
            exe = str(p["exe"])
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

            if pid in fg_fam or exe in _NEVER_TOUCH_EXES:
                continue

            is_gulag = (
                exe in _GULAG_TARGET_EXES
                or "colab_cli" in cmd
                or "vite" in cmd
                or "electron-build" in cmd
                or (exe == "node.exe" and int(p["handles"]) >= 3000)
            )
            if not is_gulag:
                continue

            is_sync = exe in _ONEDRIVE_EXES or "search" in exe
            aff_ok = job_ok = eco_ok = io_ok = False
            if not dry_run and self._api.available:
                aff_ok = self._api.set_affinity(pid, gulag_mask)
                self._api.set_priority(pid, _IDLE_PRIORITY_CLASS if is_sync else _BELOW_NORMAL_PRIORITY_CLASS)
                eco_ok = self._api.set_eco_qos(pid, True)
                io_ok = self._api.set_io_priority(pid, _IO_PRIORITY_VERY_LOW)
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                job_ok = self._api.assign_to_job(self._gulag_job, pid)
                if job_ok:
                    job_assigned += 1
                    with self._lock:
                        self._gulag_pids.add(pid)
            gulag_caged.append({"pid": pid, "exe": exe, "aff": aff_ok, "job": job_ok, "eco": eco_ok, "io": io_ok})

        with self._lock:
            self._stats["gulag_caged_total"] = len(gulag_caged)

        return {
            "ok": True,
            "dry_run": dry_run,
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
        for p in snap:
            pid = int(p["pid"])
            exe = str(p["exe"])
            if exe in _GULAG_TARGET_EXES or pid in self._gulag_pids:
                self._api.set_eco_qos(pid, False)
                self._api.set_priority(pid, _NORMAL_PRIORITY_CLASS)
                self._api.set_io_priority(pid, _IO_PRIORITY_NORMAL)
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_NORMAL)
                self._api.set_affinity(pid, full_mask)
                restored += 1
        with self._lock:
            self._gulag_pids.clear()
            self._onedrive_dam_active = False
        return {"ok": True, "restored": restored, "gulag_hard_cap_pct": 100}

    # --- PILLAR 4: HDD-Bypass Mirage (OneDrive Burst-Dam + V:\ Flash Junction Engine) ---
    def engage_onedrive_dam(self, *, procs: list[dict[str, Any]] | None = None, trim_ws: bool = True, dry_run: bool = False) -> dict[str, Any]:
        snap = procs if procs is not None else self._api.snapshot_processes()
        _, gulag_mask, _ = self._compute_apartheid_masks()
        targets = [p for p in snap if str(p["exe"]) in _ONEDRIVE_EXES]
        throttled = 0
        reclaimed_mb = 0.0
        for p in targets:
            pid = int(p["pid"])
            if not dry_run and self._api.available:
                self._api.set_affinity(pid, gulag_mask)
                self._api.set_priority(pid, _IDLE_PRIORITY_CLASS)
                self._api.set_eco_qos(pid, True)
                self._api.set_io_priority(pid, _IO_PRIORITY_VERY_LOW)
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                if trim_ws:
                    _, rec = self._api.empty_working_set(pid)
                    reclaimed_mb += rec
                throttled += 1
        with self._lock:
            self._onedrive_dam_active = bool(throttled > 0)
            self._stats["onedrive_dam_runs"] += 1
        return {
            "ok": True,
            "dry_run": dry_run,
            "targets": len(targets),
            "throttled": throttled,
            "reclaimed_mb": round(reclaimed_mb, 2),
            "pids": [int(p["pid"]) for p in targets],
        }

    def _manifest_path(self) -> Path:
        return self.flash_root / "manifest.json"

    def _load_junction_manifest(self) -> dict[str, Any]:
        mp = self._manifest_path()
        if mp.is_file():
            try:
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
        return {
            "ok": True,
            "root": str(root),
            "flash_root": str(self.flash_root),
            "flash_free_gb": round(shutil.disk_usage(self.flash_root.anchor or str(self.flash_root)).free / 1073741824.0, 2)
            if (self.flash_root.exists() or Path(self.flash_root.anchor or "/").exists())
            else 0.0,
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
    ) -> dict[str, Any]:
        """Focus-safe EcoQoS + MemoryPriority=VeryLow + lossless EmptyWorkingSet on cold msedgewebview2/comet/browser leaves."""
        snap = procs if procs is not None else self._api.snapshot_processes()
        fg = self._api.foreground_info()
        fg_fam = self._expand_family(snap, int(fg.get("pid") or 0))
        parent_pids = {int(p["ppid"]) for p in snap if int(p["ppid"]) > 4}
        self_pid = os.getpid()

        candidates: list[dict[str, Any]] = []
        for p in snap:
            pid = int(p["pid"])
            exe = str(p["exe"])
            if pid <= 4 or pid == self_pid or pid in fg_fam or exe in _NEVER_TOUCH_EXES:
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
            exe = str(p["exe"])
            if not dry_run and self._api.available:
                self._api.set_eco_qos(pid, True)
                self._api.set_memory_priority(pid, _MEMORY_PRIORITY_VERY_LOW)
                ok, rec = self._api.empty_working_set(pid)
                if ok:
                    trimmed += 1
                    reclaimed_mb += rec
                    by_exe[exe] += 1
            else:
                trimmed += 1
                by_exe[exe] += 1

        with self._lock:
            self._stats["hydra_cryo_reclaimed_mb"] = round(float(self._stats["hydra_cryo_reclaimed_mb"]) + reclaimed_mb, 2)

        return {
            "ok": True,
            "dry_run": dry_run,
            "candidates": len(candidates),
            "trimmed": trimmed,
            "reclaimed_mb": round(reclaimed_mb, 2),
            "by_exe": dict(by_exe),
        }

    # --- UNIFIED 7-PILLAR SWEEP & STATUS ---
    def enforce_all(self, *, dry_run: bool = False, trim_hydra: bool = True) -> dict[str, Any]:
        """Run Pillars 1, 2, 3, 4 (OneDrive Dam), and 6 in one <150ms kernel sweep."""
        t0 = time.perf_counter()
        snap = self._api.snapshot_processes()
        p1 = self.audit_handles(procs=snap)
        p2 = self.win32_native_snapshot(procs=snap)
        p3 = self.enforce_silicon_apartheid(procs=snap, cpu_pct=p2["host"].get("cpu_pct"), dry_run=dry_run)
        p4 = self.engage_onedrive_dam(procs=snap, trim_ws=True, dry_run=dry_run)
        p6 = self.hydra_cryo_sweep(procs=snap, dry_run=dry_run) if trim_hydra else {"ok": True, "trimmed": 0, "reclaimed_mb": 0.0}
        with self._lock:
            self._stats["enforce_runs"] += 1
            self._stats["last_enforce_ts"] = round(time.time(), 2)
        return {
            "ok": True,
            "dry_run": dry_run,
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
        return {
            "ok": True,
            "engine": "CHIMERA Kernel-Exorcist (7-Pillar OS Rescue & Multi-Agent Governor)",
            "node": self._node_name,
            "host_os": platform.system().lower(),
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
            "admission_gate": self.admission.status(),
            "stats": dict(self._stats),
        }
