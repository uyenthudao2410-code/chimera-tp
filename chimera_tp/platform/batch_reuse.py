"""Per-task reuse for audited read sets inside otherwise dynamic batches."""
from __future__ import annotations

import copy
import threading
import time
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Callable

from .verification_inputs import CACHE_TTL, capture_declared


class DeclaredResults:
    """Do not retain file bytes, argument lists, environment variables or paths."""

    def __init__(self):
        from ..omega_spine.iron_cage import SingleflightCommandCache
        self._flight = SingleflightCommandCache(max_entries=4)
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._counters = Counter()
        self._epoch = 0

    def clear(self):
        with self._lock:
            self._epoch += 1
            self._entries.clear()

    def stats(self):
        with self._lock:
            return {"entries": len(self._entries), **self._counters}

    def run(self, spec: dict, cwd: Path, env: dict, invoke: Callable[[], dict], *, force: bool) -> dict:
        started = time.perf_counter()
        policy = {k: v for k, v in spec.items() if k not in {"id", "after", "after_any", "cwd"}}
        policy["env"] = env
        def snapshot():
            return capture_declared(cwd, spec["complete_inputs"], executable=spec["argv"][0], policy=policy)

        with self._lock:
            epoch = self._epoch
        inputs = snapshot()
        if not inputs.reusable:
            with self._lock:
                self._counters["bypasses"] += 1
            return {**invoke(), "reuse": "bypassed", "job_receipt": inputs.receipt()}

        key = inputs.sha256

        def produce():
            with self._lock:
                hit = self._entries.get(key)
                if not force and hit and time.monotonic() - hit[0] <= CACHE_TTL:
                    self._entries.move_to_end(key)
                    self._counters["hits"] += 1
                    return {**copy.deepcopy(hit[1]), "reuse": "hit"}
                self._entries.pop(key, None)
                self._counters["executions"] += 1
            result = invoke()
            if (not result.get("ok") or result.get("rc") != 0 or result.get("timed_out")
                    or result.get("pipe_detached") or result.get("log_path")
                    or len(str(result.get("preview") or "").encode("utf-8", "replace")) > 8192):
                return {**result, "reuse": "uncached",
                        "job_receipt": inputs.receipt(reason="unsuitable_result")}
            if snapshot() != inputs:
                return {**result, "ok": False, "rc": -1, "error": "inputs_changed",
                        "preview": "error: inputs_changed", "reuse": "rejected",
                        "job_receipt": inputs.receipt(reason="inputs_changed")}
            value = {**result, "job_receipt": inputs.receipt(), "reuse": "executed"}
            with self._lock:
                if epoch == self._epoch:
                    self._entries[key] = (time.monotonic(), copy.deepcopy(value))
                    while len(self._entries) > 64:
                        self._entries.popitem(last=False)
            return value

        if force:
            result = produce()
        else:
            result, source = self._flight.run_or_join(f"{epoch}/{key}", produce, retain_result=False)
            if source == "coalesced":
                with self._lock:
                    self._counters["joins"] += 1
                if result.get("ok") and snapshot() != inputs:
                    return {"ok": False, "rc": -1, "error": "inputs_changed",
                            "preview": "error: inputs_changed", "reuse": "rejected",
                            "job_receipt": inputs.receipt(reason="inputs_changed")}
                result["reuse"] = "joined"
        result["elapsed_ms"] = round(1000 * (time.perf_counter() - started), 3)
        return result
