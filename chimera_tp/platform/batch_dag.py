"""Dependency semantics shared by the wave control and the ready-queue trial."""
from __future__ import annotations

import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .batch_scheduler import BatchScheduler

_MAX_OUT_ENV_CHARS = 4096


def _inherited(job: dict, completed: dict) -> dict[str, str]:
    env = {}
    for dep in dict.fromkeys(job["after"] + job["after_any"]):
        result = completed[dep]
        env[f"OUT_{dep}"] = str(result.get("preview") or "").replace("\x00", "")[:_MAX_OUT_ENV_CHARS]
        if result.get("log_path"):
            env[f"FILE_{dep}"] = str(result["log_path"])
    return env


def _stopped(jid: str, reason: str, *, skipped=True) -> dict:
    result = {
        "id": jid, "ok": False, "rc": -1, "skipped": skipped,
        "timed_out": False, "pipe_detached": False, "warm_pool_hit": False,
        "elapsed_ms": 0.0, "digest_kind": "flat", "bytes_before": 0,
        "bytes_after": 0, "bytes_saved": 0,
        "preview": f"[skipped: {reason}]" if skipped else f"error: {reason}",
    }
    result["skip_reason" if skipped else "error"] = reason
    return result


def _reason(job: dict, completed: dict, stop: bool) -> str:
    if stop and not job["after_any"]:
        return "fail_fast"
    for dep in job["after"]:
        if not completed[dep].get("ok") or completed[dep].get("skipped"):
            return f"upstream_failed:{dep}"
    return ""


def _error(jid: str, exc: Exception) -> dict:
    # Avoid echoing the command, environment or subprocess credentials.
    code = str(exc) if isinstance(exc, RuntimeError) and str(exc) in {
        "scheduler_closed", "queue_full", "prewarm_yielded",
    } else f"executor_error:{type(exc).__name__}"
    return _stopped(jid, code, skipped=False)


def run_plan(plan: dict, execute: Callable, *, workers: int, fail_fast: bool,
             mode: str, scheduler: BatchScheduler | None, root, background: bool) -> tuple[dict, int]:
    jobs = plan["by_id"]
    waves = plan["waves"]
    completed = {}
    failed = threading.Event()
    if scheduler is not None:
        from .batch_policy import project_key, task_key, workload
        project = project_key(root)
        keys = {jid: task_key(project, spec["argv"]) for jid, spec in jobs.items()}
        kinds = {jid: workload(spec["argv"]) for jid, spec in jobs.items()}

    def launch(jid: str, env: dict) -> dict:
        if mode == "lab" and fail_fast and failed.is_set() and not jobs[jid]["after_any"]:
            return _stopped(jid, "fail_fast")
        try:
            if mode == "shadow":
                result = scheduler.shadow(keys[jid], kinds[jid], partial(execute, jid, env))
            else:
                result = execute(jid, env)
        except Exception as exc:
            result = _error(jid, exc)
        if not result.get("ok"):
            failed.set()
        return result

    if mode != "lab":
        parallel_waves = 0
        for wave in waves:
            runnable = []
            for jid in wave:
                reason = _reason(jobs[jid], completed, fail_fast and failed.is_set())
                if reason:
                    completed[jid] = _stopped(jid, reason)
                else:
                    runnable.append((jid, _inherited(jobs[jid], completed)))
            if workers > 1 and len(runnable) > 1:
                parallel_waves += 1
                with ThreadPoolExecutor(max_workers=min(workers, len(runnable))) as pool:
                    tasks = [(jid, pool.submit(launch, jid, env)) for jid, env in runnable]
                    for jid, task in tasks:
                        completed[jid] = task.result()
            else:
                for jid, env in runnable:
                    if fail_fast and failed.is_set() and not jobs[jid]["after_any"]:
                        completed[jid] = _stopped(jid, "fail_fast")
                    else:
                        completed[jid] = launch(jid, env)
        return completed, parallel_waves

    from .batch_scheduler import Group, Task
    group = Group(project, workers, background)
    deps = {jid: set(spec["after"] + spec["after_any"]) for jid, spec in jobs.items()}
    # Estimated remaining path gives priority to work that unlocks successors.
    # Ties follow the stable order in the submitted graph.
    scores = scheduler.estimates(keys)
    for wave in reversed(waves):
        for jid in wave:
            scores[jid] += max((scores[k] for k in jobs if jid in deps[k]), default=0.0)
    # Offer short probes before long-running jobs. Preserve the full critical
    # path order within each class, and do not reorder a fail-fast control.
    if fail_fast:
        pending = [jid for wave in waves for jid in wave]
    else:
        pending = sorted(jobs, key=lambda jid: (kinds[jid] != "light", -scores[jid]))
    running = {}
    while pending or running:
        skipped_one = False
        for jid in pending.copy():
            if not deps[jid].issubset(completed):
                continue
            pending.remove(jid)
            reason = _reason(jobs[jid], completed, fail_fast and failed.is_set())
            if reason:
                completed[jid] = _stopped(jid, reason)
                skipped_one = True
                continue
            # All producers have published their result. Freeze their values
            # here so that workers never read a mutable parent result map.
            call = partial(launch, jid, _inherited(jobs[jid], completed))
            future = scheduler.submit(Task(group, keys[jid], kinds[jid], call))
            running[future] = jid
        if skipped_one:
            # A light cleanup can sort ahead of a skipped compute parent.
            # Propagate skips immediately, even with slow siblings still live.
            continue
        if running:
            for f in wait(running, return_when=FIRST_COMPLETED).done:
                jid = running.pop(f)
                try:
                    completed[jid] = f.result()
                except Exception as exc:
                    completed[jid] = _error(jid, exc)
                    failed.set()

    # Waves remain topology metadata for clients, not synchronization points.
    parallel_waves = sum(workers > 1 and sum(not completed[j]["skipped"] for j in w) > 1 for w in waves)
    return completed, parallel_waves
