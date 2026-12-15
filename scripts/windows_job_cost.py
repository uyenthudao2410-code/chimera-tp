"""Measure a newly launched benchmark and descendants in an accounting-only Win32 job.

The driver stays outside the job. The child pauses at two protocol markers to exclude
fixture creation and later test runs from CPU and peak commit measurements. No process
limits, CPU policy, or kill-on-close flag are installed on the outer job.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import time


class _Accounting(ctypes.Structure):
    _fields_ = [
        ("user", ctypes.c_int64),
        ("kernel", ctypes.c_int64),
        ("period_user", ctypes.c_int64),
        ("period_kernel", ctypes.c_int64),
        ("faults", wintypes.DWORD),
        ("total", wintypes.DWORD),
        ("active", wintypes.DWORD),
        ("terminated", wintypes.DWORD),
    ]


class _Membership(ctypes.Structure):
    _fields_ = [
        ("assigned", wintypes.DWORD),
        ("count", wintypes.DWORD),
        ("pids", ctypes.c_size_t * 256),
    ]


def _bind():
    if os.name != "nt":
        raise RuntimeError("Windows Job Object accounting requires a Windows host")
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE
    word = wintypes.DWORD
    signatures = {
        "CreateJobObjectW": (handle, ctypes.c_void_p, wintypes.LPCWSTR),
        "AssignProcessToJobObject": (wintypes.BOOL, handle, handle),
        "OpenProcess": (handle, word, wintypes.BOOL, word),
        "QueryInformationJobObject": (wintypes.BOOL, handle, ctypes.c_int, ctypes.c_void_p, word,
                                      ctypes.POINTER(word)),
        "CloseHandle": (wintypes.BOOL, handle),
    }
    for name, (ret, *args) in signatures.items():
        fn = getattr(library, name)
        fn.restype, fn.argtypes = ret, args
    return library


def _checked(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


class _Job:
    def __init__(self):
        self.resamples = 0
        self.api = _bind()
        self.handle = _checked(self.api.CreateJobObjectW(None, None))

    def attach(self, pid):
        # The only PID accepted here is the child blocked on our private pipe.
        process = _checked(self.api.OpenProcess(0x0100 | 0x0001, False, pid))
        try:
            _checked(self.api.AssignProcessToJobObject(self.handle, process))
        finally:
            self.api.CloseHandle(process)

    def query(self, kind, structure):
        data = structure()
        _checked(self.api.QueryInformationJobObject(self.handle, kind, ctypes.byref(data),
                                                     ctypes.sizeof(data), None))
        return data

    def close(self):
        _checked(self.api.CloseHandle(self.handle))


def _receive(pipe, deadline, pool):
    result = pool.submit(pipe.readline).result(timeout=max(0.01, deadline - time.perf_counter()))
    if not result:
        raise RuntimeError("benchmark EOF before expected marker")
    return json.loads(result)


def _sample(job, names):
    import psutil

    # Assignment and removal can straddle a kernel snapshot. Resample while the
    # membership is in flight, retaining the delay in the actual sampling gap.
    for attempt in range(24):
        members = job.query(3, _Membership)
        if members.assigned == members.count:
            break
        if members.assigned > len(members.pids):
            raise RuntimeError("process list exceeds observer capacity")
        time.sleep(0.001)
    else:
        raise RuntimeError(f"unstable job membership: {members.assigned} assigned, {members.count} listed")
    job.resamples += attempt
    total, private = 0, 0
    seen = set()
    for pid in members.pids[:members.count]:
        try:
            proc = psutil.Process(pid)
            mem = proc.memory_info()
            if pid not in names:
                names[pid] = proc.name().lower()
            if not proc.is_running():
                continue
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        total += mem.rss
        private += mem.private
        seen.add(pid)
    return total, private, seen


def _cost(job, child, deadline, pool, extended_info):
    first = _receive(child.stdout, deadline, pool)
    if first != {"marker": "begin", "pid": child.pid}:
        raise RuntimeError("unexpected start marker")
    job.attach(child.pid)
    start = job.query(1, _Accounting)
    if start.active != 1 or start.total != 1:
        raise RuntimeError("unexpected initial job membership")
    names = {}
    base, _, initial = _sample(job, names)
    if initial != {child.pid}:
        raise RuntimeError("missing child in accounting job")
    reader = pool.submit(child.stdout.readline)
    child.stdin.write("begin\n")
    child.stdin.flush()
    t0 = last = time.perf_counter()
    peak = peak_private = samples = largest_gap = 0
    seen = set()
    while True:
        rss, private, pids = _sample(job, names)
        now = time.perf_counter()
        peak = max(peak, rss)
        peak_private = max(peak_private, private)
        largest_gap, last = max(largest_gap, now - last), now
        seen.update(pids)
        samples += 1
        if reader.done():
            break
        if now > deadline:
            raise TimeoutError("cold transaction exceeded timeout")
        time.sleep(0.015)
    end = job.query(1, _Accounting)
    memory = job.query(9, extended_info)
    _, _, remaining = _sample(job, names)
    if json.loads(reader.result()) != {"marker": "end", "pid": child.pid}:
        raise RuntimeError("unexpected stop marker")
    child.stdin.write("end\n")
    child.stdin.flush()
    data = _receive(child.stdout, deadline, pool)
    if child.wait(timeout=max(0.1, deadline - time.perf_counter())) != 0:
        raise RuntimeError("child verification failed")
    closed = job.query(1, _Accounting)
    if closed.active != 0:
        raise RuntimeError("process left alive after benchmark")
    data["job"] = dict(
        pid=child.pid, user_100ns=end.user - start.user, kernel_100ns=end.kernel - start.kernel,
        total=end.total, active=end.active, after_close=closed.active, seen=sorted(seen),
        names={str(pid): names[pid] for pid in sorted(seen)}, remaining=sorted(remaining),
        peak_commit=memory.PeakJobMemoryUsed, peak_single_commit=memory.PeakProcessMemoryUsed,
        initial_rss=base, sampled_peak_rss=peak, sampled_peak_private=peak_private,
        samples=samples, resamples=job.resamples, max_gap_ms=round(largest_gap * 1000, 3), observed_ms=round((now - t0) * 1000, 3),
    )
    return data


def observe(command, extended_info, timeout=150):
    """Run an instrumented child. Readers stop on child exit, including all failed trials."""
    import psutil
    psutil.Process().memory_info()
    job = _Job()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool, subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8",
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as child:
            try:
                return _cost(job, child, time.perf_counter() + timeout, pool, extended_info)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
    finally:
        job.close()
