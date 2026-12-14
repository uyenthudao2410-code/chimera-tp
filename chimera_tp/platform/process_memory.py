"""Read this process's memory in one pass, including in isolated workers."""
from __future__ import annotations

import os


if os.name == "nt":
    import ctypes

    class _PMC_EX(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("PageFaultCount", ctypes.c_uint32),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]


def _win_memory_counters() -> tuple[float, float, float]:
    """Return (working_set_mib, peak_working_set_mib, private_mib) on Windows without spawning subprocesses."""
    if os.name != "nt":
        return 0.0, 0.0, 0.0
    try:
        pmc = _PMC_EX()
        pmc.cb = ctypes.sizeof(_PMC_EX)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        get_pmi = getattr(k32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
        get_pmi.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        get_pmi.restype = ctypes.c_int
        if get_pmi(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            div = 1024.0 * 1024.0
            priv = pmc.PrivateUsage or pmc.PagefileUsage
            return (
                round(pmc.WorkingSetSize / div, 2),
                round(pmc.PeakWorkingSetSize / div, 2),
                round(priv / div, 2),
            )
    except Exception:
        pass
    return 0.0, 0.0, 0.0


def memory_sample() -> tuple[float, float, float]:
    """Return RSS, lifetime peak RSS and private commit (RssAnon on Linux), in MiB."""
    if os.name == "nt":
        return _win_memory_counters()
    if os.name == "posix":
        try:
            with open("/proc/self/status", "rb") as stream:
                fields = {row.split(b":", 1)[0]: round(int(row.split()[1]) / 1024, 2)
                          for row in stream if row.startswith((b"VmRSS:", b"VmHWM:", b"RssAnon:"))}
            rss = fields.get(b"VmRSS", 0.0)
            return rss, fields.get(b"VmHWM", rss), fields.get(b"RssAnon", rss)
        except (OSError, ValueError, IndexError):
            pass
    return 0.0, 0.0, 0.0


def current_rss_mib() -> float:
    return memory_sample()[0]


def current_peak_rss_mib() -> float:
    return memory_sample()[1]


def current_private_mib() -> float:
    return memory_sample()[2]
