"""Lazy shared dispatcher for MCP, HTTP, and in-process batches in one host daemon."""
from __future__ import annotations

import os
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Callable

from .batch_policy import HostPressure, Limits, Pressure, default_capacity

_MAX_WAITING = 512
_MAX_HISTORY = 512
_worker_context = threading.local()


@dataclass(eq=False, slots=True)
class Group:
    project: bytes
    workers: int
    background: bool = False
    running: int = 0


@dataclass(eq=False, slots=True)
class Task:
    group: Group
    signature: bytes
    kind: str
    run: Callable[[], dict]
    result: Future = field(default_factory=Future)
    since: float = field(default_factory=time.monotonic)


class BatchScheduler:
    """One round-robin turn per project, with no pool threads blocked on permits.

    The caller manages dependencies. Only ready tasks may enter the queue.
    Native subprocess timeouts start at dispatch. A pressure change only affects
    new admissions. An accepted foreground task is never killed or trimmed.
    """

    def __init__(self, capacity: int | None = None, pressure: Callable[[], Pressure] | None = None):
        self.capacity = default_capacity() if capacity is None else int(capacity)
        if not 1 <= self.capacity <= 32:
            raise ValueError("capacity outside 1..32")
        self._sample = pressure or HostPressure()
        self._worker = _worker_context
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=self.capacity, thread_name_prefix="chimera-job")
        self._closed = False
        self._queues: OrderedDict[bytes, list[Task]] = OrderedDict()
        self._last: bytes | None = None
        self._light_streak = 0
        self._waiting = 0
        self._active = Counter()
        self._counts = Counter()
        self._estimates: OrderedDict[bytes, float] = OrderedDict()
        self._aux = Counter()
        self._shadow = Counter()

    def _read(self) -> Pressure:
        try:
            return self._sample()
        except Exception:
            return Pressure()

    @staticmethod
    def _fits(active: Counter, kind: str, limits: Limits) -> bool:
        if active.total() >= limits.total:
            return False
        if kind == "light":
            return True
        if active.total() - active["light"] >= limits.compute:
            return False
        if kind == "heavy":
            return active["heavy"] < limits.heavy
        if kind == "browser":
            return active["browser"] < limits.browser
        return True

    def _learn(self, signature: bytes, duration: float) -> None:
        prev = self._estimates.get(signature, duration)
        self._estimates[signature] = 0.75 * prev + 0.25 * duration
        self._estimates.move_to_end(signature)
        if len(self._estimates) > _MAX_HISTORY:
            self._estimates.popitem(last=False)

    def estimates(self, keys: dict[str, bytes]) -> dict[str, float]:
        with self._lock:
            return {jid: self._estimates.get(sig, 0.1) for jid, sig in keys.items()}

    def shadow(self, key: bytes, kind: str, run: Callable[[], dict]) -> dict:
        """Observe a legacy launch without gating it or changing wave order."""
        with self._lock:
            limits = Limits.for_host(self.capacity, self._read())
            self._counts["shadow_launches"] += 1
            if not self._fits(self._shadow, kind, limits):
                self._counts["shadow_would_queue"] += 1
            self._shadow[kind] += 1
        started = time.monotonic()
        previous = getattr(self._worker, "inside", False)
        try:
            self._worker.inside = True
            return run()
        finally:
            self._worker.inside = previous
            with self._lock:
                self._shadow[kind] -= 1
                self._learn(key, time.monotonic() - started)

    def can_prewarm(self) -> bool:
        with self._lock:
            return (not self._closed and not self._waiting and not self._active.total()
                    and not self._aux.total() and self._read().level == "normal")

    def reserve_aux(self, kind: str) -> bool:
        """Nonblocking admission for optional log inference and browser sessions."""
        if kind not in ("slm", "browser"):
            raise ValueError("invalid auxiliary workload")
        with self._lock:
            pressure = self._read()
            if kind == "slm":
                allowed = (pressure.level == "normal" and not self._waiting
                           and not self._active["heavy"] and not self._aux["slm"]
                           and self._active.total() < self.capacity)
            else:
                limits = Limits.for_host(self.capacity, pressure)
                allowed = self._aux["browser"] < limits.browser
            if self._closed or not allowed:
                self._counts[kind + "_deferred"] += 1
                return False
            self._aux[kind] += 1
            return True

    def release_aux(self, kind: str) -> None:
        with self._lock:
            if self._aux[kind] > 0:
                self._aux[kind] -= 1

    def submit(self, task: Task) -> Future:
        rejected = []
        with self._lock:
            if self._closed or self._waiting >= _MAX_WAITING:
                self._counts["rejected"] += 1
                reason = "scheduler_closed" if self._closed else "queue_full"
                rejected.append((task.result, RuntimeError(reason)))
            else:
                self._queues.setdefault(task.group.project, []).append(task)
                self._waiting += 1
                self._counts["submitted"] += 1
                self._pump(rejected)
        # User callbacks may reenter the dispatcher. Never publish a Future
        # or call a client while the admission mutex is held.
        for future, error in rejected:
            future.set_exception(error)
        return task.result

    def _take(self, limits: Limits) -> Task | None:
        if len(self._queues) > 1 and self._last in self._queues:
            self._queues.move_to_end(self._last)
        # A whole class can be full. Bypass only those items so an unrelated
        # light job behind a queued build need not wait for the build.
        # Bound the priority boost to one burst. A continuous stream of
        # lightweight probes must never starve the oldest runnable build.
        prefer_light = self._light_streak < 3
        for lane in (prefer_light, not prefer_light, None):
            for project, queue in self._queues.items():
                for i, task in enumerate(queue):
                    group = task.group
                    if group.background != (lane is None) or group.running >= group.workers:
                        continue
                    if lane is not None and (task.kind == "light") != lane:
                        continue
                    if not self._fits(self._active, task.kind, limits):
                        continue
                    queue.pop(i)
                    if not queue:
                        del self._queues[project]
                    else:
                        self._queues.move_to_end(project)
                    self._last = project
                    self._waiting -= 1
                    self._light_streak = self._light_streak + 1 if lane else 0
                    return task
        return None

    def _pump(self, rejected: list) -> None:
        if not self._waiting:
            return
        pressure = self._read()
        limits = Limits.for_host(self.capacity, pressure)
        while self._waiting and self._active.total() < limits.total:
            task = self._take(limits)
            if task is None:
                return
            if not task.result.set_running_or_notify_cancel():
                continue
            # A serial background batch can have multiple ready siblings.
            # They belong to this reservation, not to a competing foreground
            # request. Recheck other batches and pressure between each step.
            if task.group.background and (
                pressure.level != "normal" or self._active.total() or self._aux.total()
                or any(queued.group is not task.group
                       for queue in self._queues.values() for queued in queue)
            ):
                self._counts["prewarm_yields"] += 1
                rejected.append((task.result, RuntimeError("prewarm_yielded")))
                continue
            task.group.running += 1
            self._active[task.kind] += 1
            self._counts["peak"] = max(self._counts["peak"], self._active.total())
            self._counts["peak_" + task.kind] = max(self._counts["peak_" + task.kind], self._active[task.kind])
            try:
                self._pool.submit(self._execute, task)
            except RuntimeError as exc:
                task.group.running -= 1
                self._active[task.kind] -= 1
                self._counts["rejected"] += 1
                rejected.append((task.result, exc))

    def _execute(self, task: Task) -> None:
        start = time.monotonic()
        error = None
        result = None
        try:
            self._worker.inside = True
            result = task.run()
            result["queue_ms"] = round((start - task.since) * 1000, 3)
            result["workload"] = task.kind
        except BaseException as exc:
            error = exc
        finally:
            self._worker.inside = False
            rejected = []
            with self._lock:
                self._active[task.kind] -= 1
                task.group.running -= 1
                self._counts["finished"] += 1
                if isinstance(result, dict) and result.get("ok") and result.get("reuse") not in ("hit", "joined"):
                    self._learn(task.signature, time.monotonic() - start)
                self._pump(rejected)
            for future, exc in rejected:
                future.set_exception(exc)
        if error is None:
            task.result.set_result(result)
        else:
            task.result.set_exception(error)

    def run_local(self, root, argv, invoke: Callable[[], dict], *, shadow=False, heavy=False) -> dict:
        """Charge a regular verifier or measured build to the same daemon queue.

        Work already running inside a scheduler slot must not synchronously
        acquire a second slot. In particular Chrono already holds a heavy one.
        """
        from .batch_policy import project_key, task_key, workload
        if getattr(self._worker, "inside", False):
            return invoke()
        project = project_key(root)
        args = [str(arg) for arg in argv] if isinstance(argv, (tuple, list)) else [str(argv)]
        kind = "heavy" if heavy or not args or not isinstance(argv, (tuple, list)) else workload(args)
        key = task_key(project, args)
        if shadow:
            return self.shadow(key, kind, invoke)
        task = Task(Group(project, 1), key, kind, lambda: dict(invoke()))
        try:
            return self.submit(task).result()
        except RuntimeError as exc:
            if str(exc) not in ("queue_full", "scheduler_closed"):
                raise
            return {"ok": False, "state": "deferred", "error": str(exc),
                    "exit_code": -1, "stderr": str(exc)}

    def stats(self) -> dict:
        with self._lock:
            sample = self._read()
            return {
                "scope": "daemon_process", "capacity": self.capacity,
                "pressure": sample.level, "sample": asdict(sample),
                "limits": asdict(Limits.for_host(self.capacity, sample)),
                "active": self._active.total(), "waiting": self._waiting,
                "projects_waiting": len(self._queues), "aux": dict(self._aux),
                "profiles": len(self._estimates), **self._counts,
            }

    def close(self) -> None:
        """For a privately owned trial pool, after its submitting clients finish."""
        with self._lock:
            if self._waiting or self._active.total():
                raise RuntimeError("scheduler_busy")
            self._closed = True
        self._pool.shutdown(wait=True)


_shared_lock = threading.Lock()
_shared: tuple[int, BatchScheduler] | None = None


def shared_scheduler() -> BatchScheduler:
    global _shared
    with _shared_lock:
        if _shared is None or _shared[0] != os.getpid():
            _shared = os.getpid(), BatchScheduler()
        return _shared[1]
