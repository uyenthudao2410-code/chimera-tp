"""Small bounded worker group for the finite GENESIS heartbeat, trial and shard queues."""

from __future__ import annotations

import queue
import threading


class Task:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args
        self.ready = threading.Event()
        self.value = self.error = None

    def run(self):
        try:
            self.value = self.fn(*self.args)
        except Exception as exc:  # noqa: BLE001 - propagate the job exception to its submitter.
            self.error = exc
        finally:
            self.fn = self.args = None
            self.ready.set()

    def done(self):
        return self.ready.is_set()

    def result(self):
        self.ready.wait()
        if self.error is not None:
            raise self.error
        return self.value


class WorkerGroup:
    def __init__(self, size, name):
        self.size = size
        self.name = name
        self.queue = queue.Queue(maxsize=max(32, size * 2))
        self.threads = []
        self.inflight = 0
        self.closed = False
        self.lock = threading.Lock()

    def _worker(self):
        while True:
            task = self.queue.get()
            if task is None:
                return
            try:
                task.run()
            finally:
                with self.lock:
                    self.inflight -= 1
            del task

    def submit(self, fn, *args):
        task = Task(fn, args)
        with self.lock:
            if self.closed:
                raise RuntimeError("worker_group_closed")
            self.inflight += 1
            if len(self.threads) < min(self.size, self.inflight):
                worker = threading.Thread(target=self._worker, daemon=True, name=self.name)
                worker.start()
                self.threads.append(worker)
            try:
                self.queue.put_nowait(task)
            except queue.Full as exc:
                self.inflight -= 1
                raise RuntimeError("worker_queue_full") from exc
        return task

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
        for _ in self.threads:
            self.queue.put(None)
        for worker in self.threads:
            worker.join()
