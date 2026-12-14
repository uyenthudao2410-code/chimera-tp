"""One short-lived, privately named Roslyn server per Windows IronCage."""
from __future__ import annotations

import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .iron_cage import _KERNEL32, _create_cpu_rate_job


class _Worker:
    def __init__(self, cage, executable: Path):
        self.pipe = "chimera_" + uuid.uuid4().hex
        self.process = None
        self.attached = False
        self.job = _create_cpu_rate_job(100, kill_on_close=True, work_conserving=True)
        if not self.job:
            raise OSError("private compiler job unavailable")
        try:
            self.process = subprocess.Popen(
                [str(executable), "-pipename:" + self.pipe], cwd=executable.parent,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.pid = self.process.pid
            status = cage.cage_worker_pid(
                self.pid, apply_affinity=False, apply_eco_qos=False, work_conserving=True,
                cpu_rate_pct=100, job_handle=self.job,
            )
            self.attached = bool(status.get("job_attached"))
            if not self.attached or not self.alive():
                raise OSError("could not attach private compiler")
        except BaseException:
            self.close()
            raise

    def alive(self):
        return self.process.poll() is None

    def close(self):
        if self.job:
            _KERNEL32.CloseHandle(self.job)
            self.job = None
        if self.process is None:
            return
        # Closing a kill-on-close job initiates asynchronous termination.
        # A racing Popen.kill() can cache an exit code before the handle is
        # signalled on Windows. Wait for the job first, using our own handle.
        if not self.attached:
            self.process.kill()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=2)


@dataclass
class Lease:
    pipe: str = ""
    pid: int = 0
    reused: bool = False
    previous: object = None
    verified_build: object = None


class CompilerSession:
    """Never lend a warm compiler or its build receipts across workspaces.

    Only an explicitly validated build survives a checkout. A concurrent
    workspace may still build without sharing. Same-repo writers are excluded
    separately by the filesystem lease covering build, test and final checks.
    """

    def __init__(self, cage, *, idle_s=45.0, factory=_Worker):
        self._cage = cage
        self._idle_s = idle_s
        self._factory = factory
        self._lock = threading.Lock()
        self._key = self._worker = self._receipt = self._timer = None
        self._busy = self._closed = False
        self._last_use = 0.0

    def _drop(self):
        if self._timer:
            self._timer.cancel()
        worker = self._worker
        self._key = self._worker = self._receipt = self._timer = None
        if worker is not None:
            worker.close()

    def reap_idle(self, seconds):
        with self._lock:
            if self._busy or self._worker is None or time.monotonic() - self._last_use < seconds:
                return False
            self._drop()
            return True

    def verified_key(self):
        """A hint only. A borrower must still check the actual lease."""
        with self._lock:
            if (self._closed or self._busy or self._receipt is None or self._worker is None
                    or time.monotonic() - self._last_use >= self._idle_s or not self._worker.alive()):
                return None
            return self._key

    def _acquire(self, key, executable):
        with self._lock:
            if self._closed or self._busy:
                return None
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if (self._key != key or time.monotonic() - self._last_use >= self._idle_s
                    or self._worker is None or not self._worker.alive()):
                self._drop()
                try:
                    self._worker = self._factory(self._cage, executable)
                except (OSError, subprocess.SubprocessError):
                    return None
                self._key = key
            self._busy = True
            previous, self._receipt = self._receipt, None
            return Lease(self._worker.pipe, self._worker.pid, previous is not None, previous)

    @contextmanager
    def borrow(self, key, executable):
        lease = self._acquire(key, executable)
        if lease is None:
            yield Lease()
            return
        success = False
        try:
            yield lease
            success = lease.verified_build is not None
        finally:
            with self._lock:
                self._busy = False
                if self._closed or not success or not self._worker.alive():
                    self._drop()
                else:
                    self._receipt = lease.verified_build
                    self._last_use = time.monotonic()
                    self._timer = threading.Timer(self._idle_s, self.reap_idle, args=(self._idle_s,))
                    self._timer.name = "chimera-roslyn-idle"
                    self._timer.daemon = True
                    self._timer.start()

    def close(self):
        with self._lock:
            self._closed = True
            self._drop()
