"""One short-lived, privately named Roslyn server per Windows IronCage."""
from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .dotnet_graph import BuildIdentity
from .iron_cage import _KERNEL32, _create_cpu_rate_job


def _same_workspace(a: object, b: object) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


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
                creationflags=(subprocess.DETACHED_PROCESS if os.environ.get("CHIMERA_DOTNET_DETACHED", "1") == "1"
                               else subprocess.CREATE_NO_WINDOW),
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
    resumed_bytes: int = 0
    test_only: bool = False
    # Ephemeral declarations for the first execution only, never a parked verdict.
    declarations: dict[str, frozenset[str]] | None = None


class CompilerSession:
    """Never lend a warm compiler or its build receipts across workspaces.

    Only an explicitly validated build survives a checkout. A concurrent
    workspace may still build without sharing. Same-repo writers are excluded
    separately by the filesystem lease covering build, test and final checks.
    """

    def __init__(self, cage, *, idle_s=45.0, factory=_Worker):
        self._cage = cage
        self._idle_s = idle_s
        self._retention_s = 600.0
        self._parked = None
        self._factory = factory
        self._lock = threading.Lock()
        self._key = self._worker = self._receipt = self._timer = None
        self._busy = self._closed = False
        self._last_use = 0.0
        self._last_verified = 0.0

    def _drop(self):
        self._parked = None
        if self._timer:
            self._timer.cancel()
        worker = self._worker
        self._key = self._worker = self._receipt = self._timer = None
        if worker is not None:
            worker.close()

    def _schedule_idle(self, delay):
        self._timer = threading.Timer(delay, self.reap_idle, args=(self._idle_s,))
        self._timer.name = "chimera-roslyn-idle"
        self._timer.daemon = True
        self._timer.start()

    def _expire_receipt(self, parked):
        with self._lock:
            if self._parked is parked:
                self._drop()

    def note_csharp_activity(self, repo):
        """Renew only a live, verified, local lease. Never launch a compiler on read."""
        if os.environ.get("CHIMERA_DOTNET_ACTIVITY_LEASE") != "1":
            return False
        from .iron_cage import _host_memory_load_pct

        with self._lock:
            now = time.monotonic()
            if (self._closed or self._busy or self._receipt is None
                    or not isinstance(self._key, BuildIdentity) or not _same_workspace(self._key.workspace, repo)
                    or self._worker is None or not self._worker.alive()
                    or now - self._last_use >= self._idle_s or self._idle_s < 10.0
                    or not 0 < _host_memory_load_pct() < 90):
                return False
            # At most five minutes from a real verification, even on a flood of
            # duplicate reads. Keep the existing timer: an early tick rearms it.
            refreshed = min(now, self._last_verified + 300.0 - self._idle_s)
            if refreshed <= self._last_use:
                return False
            self._last_use = refreshed
            return True

    def reap_idle(self, seconds):
        with self._lock:
            if self._busy:
                return False
            if self._worker is None:
                if seconds <= 0:
                    self._drop()
                return False
            if self._last_use > self._last_verified:
                from .iron_cage import _host_memory_load_pct

                if (os.environ.get("CHIMERA_DOTNET_ACTIVITY_LEASE") != "1"
                        or not 0 < _host_memory_load_pct() < 90):
                    self._last_use = self._last_verified
            remaining = seconds - (time.monotonic() - self._last_use)
            if remaining > 0:
                # Timer.wait and monotonic may have different resolutions.
                # Rearm only the still-current callback, never a cancelled
                # timer or a request from the background sweeper.
                if self._timer is threading.current_thread():
                    self._schedule_idle(max(.01, remaining))
                return False
            # A forced reset, failed lease or unexpected exit discards all state.
            # Stop the compiler before spending any time compacting its receipt.
            key, proof = self._key, self._receipt
            keep = seconds > 0 and isinstance(key, BuildIdentity) and self._worker.alive()
            self._drop()
            if keep:
                from .dotnet_idle import ParkedBuild

                parked = ParkedBuild.pack(key, proof, self._retention_s)
                if parked is not None:
                    self._parked = parked
                    delay = max(0.0, parked.expires - time.monotonic())
                    self._timer = threading.Timer(delay, self._expire_receipt, args=(parked,))
                    self._timer.name = "chimera-receipt-expiry"
                    self._timer.daemon = True
                    self._timer.start()
            return True

    def verified_key(self):
        return self.verified_state()[0]

    def verified_state(self):
        """A hint only. A borrower must still check the actual lease."""
        with self._lock:
            if (self._closed or self._busy or self._receipt is None or self._worker is None
                    or time.monotonic() - self._last_use >= self._idle_s or not self._worker.alive()):
                return None, None
            return self._key, self._receipt

    def parked_hint(self, repo):
        """An immutable, non-renewable hint. No I/O while the session is locked."""
        with self._lock:
            ticket = self._parked
            if (self._busy or self._closed or ticket is None or ticket.expires <= time.monotonic()
                    or not _same_workspace(ticket.key.workspace, repo)):
                return None
            return ticket

    def _acquire(self, key, executable, *, ticket=None, test_only=False):
        with self._lock:
            if self._closed or self._busy:
                return None
            if ticket is not None and self._parked is not ticket:
                return None
            if test_only:
                # Keep the original expiry timer. A repeated test must neither
                # extend the retention window nor wake Roslyn just to exit.
                proof = ticket.restore(key) if ticket is not None else None
                if proof is None:
                    return None
                self._busy = True
                return Lease(previous=proof, resumed_bytes=len(ticket.data), test_only=True)
            if self._timer:
                self._timer.cancel()
                self._timer = None
            compatible = self._key == key or (
                isinstance(self._key, BuildIdentity) and isinstance(key, BuildIdentity)
                and self._key.worker == key.worker and self._key.workspace == key.workspace
            )
            reused = (compatible and time.monotonic() - self._last_use < self._idle_s
                      and self._worker is not None and self._worker.alive())
            parked = self._parked
            if not reused:
                self._drop()
                try:
                    self._worker = self._factory(self._cage, executable)
                except (OSError, subprocess.SubprocessError):
                    return None
            # Never inherit products across different restores or selected
            # graphs. Only the private compiler process can cross that boundary.
            previous = self._receipt if self._key == key else None
            resumed_bytes = 0
            if not reused and parked is not None:
                previous = parked.restore(key)
                if previous is not None:
                    resumed_bytes = len(parked.data)
            self._key, self._receipt = key, None
            self._busy = True
            return Lease(self._worker.pipe, self._worker.pid, reused, previous, resumed_bytes=resumed_bytes)

    @contextmanager
    def borrow(self, key, executable, *, ticket=None, test_only=False):
        lease = self._acquire(key, executable, ticket=ticket, test_only=test_only)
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
                if lease.test_only:
                    # A failed final validation invalidates the receipt. Expiry
                    # or close during the test cannot resurrect it on exit.
                    if not success or lease.verified_build != lease.previous:
                        self._drop()
                elif self._closed or not success or not self._worker.alive():
                    self._drop()
                else:
                    self._receipt = lease.verified_build
                    self._last_use = self._last_verified = time.monotonic()
                    self._schedule_idle(self._idle_s)

    def close(self):
        with self._lock:
            self._closed = True
            self._drop()
