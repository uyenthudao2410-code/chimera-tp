"""Opt-in batch of typed GPU requests in one short-lived numerical worker."""

import json
import os
import threading
from pathlib import Path
import subprocess
import sys
import time


_worker_lock = threading.Lock()
_worker = None


def _serve(message, *, engine=None):
    from .ptx_reactor import GPUDeferred, LocalReactor

    reactor = LocalReactor(engine)
    results = []
    try:
        jobs = message["jobs"]
        if not 1 <= len(jobs) <= 32:
            raise ValueError("expected 1..32 kernels")
        from functools import partial
        from .tala_ptx import run as tala_scores

        implementations = {
            "tala_scores": partial(tala_scores, reactor),
            "gemm": reactor.gemm,
            "polar": reactor.polar,
            "rays": reactor.rays,
            "ntt": reactor.ntt,
        }
        for job in jobs:
            tick = time.perf_counter_ns()
            value = implementations[job["kernel"]](**job["arguments"])
            item = dict(value=value, kernel_ms=reactor.last_ms, call_ms=(time.perf_counter_ns() - tick) / 1e6)
            if job["kernel"] == "tala_scores":
                item.update(upload_bytes=reactor.last_upload_bytes, bank_hit=reactor.last_bank_hit)
            results.append(item)
        active = reactor.engine.lease_status()
        if message.get("observe_idle"):
            tick = time.monotonic()
            while reactor.engine.lease_status()["lease_active"] and time.monotonic() - tick < 3.5:
                time.sleep(0.025)
            idle = time.monotonic() - tick
        else:
            idle = None
            if engine is None:
                reactor.engine.release_lease(reason="batch_complete")
        return dict(
            ok=True,
            pid=os.getpid(),
            results=results,
            active=active,
            idle=reactor.engine.lease_status(),
            observed_idle_s=idle,
            auto_activated=False,
        )
    except GPUDeferred as exc:
        return dict(ok=False, status="deferred", reason=str(exc))
    finally:
        if engine is None:
            reactor.engine.release_lease(reason="worker_exit")


def invoke(jobs, *, observe_idle=False):
    request = json.dumps(dict(jobs=jobs, observe_idle=observe_idle), allow_nan=False)
    if len(request) > 4 * 1024 * 1024:
        raise ValueError("batch exceeds 4 MiB")
    if os.name == "nt":
        from ..gpu_reservation import workstation_gpu_reserved

        # Decline before spawning or talking to a CUDA worker during a registered CAD job.
        if workstation_gpu_reserved():
            return dict(ok=False, status="deferred", reason="workstation_gpu_reserved")
        from ..cuda_worker_client import CudaWorkerEngine

        global _worker
        with _worker_lock:
            if _worker is None:
                _worker = CudaWorkerEngine(lease_ttl_s=2)
        try:
            return _worker.run_frontier_batch(request.encode("utf-8"))
        except (ValueError, RuntimeError, OSError) as exc:
            return dict(ok=False, status="kernel_error", reason=str(exc))
    # Resolve exactly the package containing this worker, even in a target-directory installation.
    root = Path(__file__).resolve().parents[3]
    proc = subprocess.run(
        [sys.executable, "-B", "-m", __spec__.name],
        input=request,
        encoding="utf-8",
        cwd=root,
        capture_output=True,
        timeout=60,
    )
    if proc.returncode:
        return dict(ok=False, status="worker_failed", detail=err[-600:] if (err := proc.stderr) else "")
    return json.loads(proc.stdout)


_DEFAULT_INVOKE = invoke


def invoke_tala_scores_binary(
    *,
    bank_sha256: str,
    bank_padded,
    digits_bytes,
    rows: int,
    width: int,
    queries: int,
    observe_idle: bool = False,
):
    """Windows zero-JSON binary CUDA pipe for TALA absorbed scoring."""
    if os.name != "nt":
        return None
    from ..gpu_reservation import workstation_gpu_reserved

    if workstation_gpu_reserved():
        return dict(ok=False, status="deferred", reason="workstation_gpu_reserved")
    from ..cuda_worker_client import CudaWorkerEngine

    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = CudaWorkerEngine(lease_ttl_s=2)
    try:
        return _worker.run_tala_scores_bin(
            bank_sha256=bank_sha256,
            bank_padded=bank_padded,
            digits_bytes=digits_bytes,
            rows=rows,
            width=width,
            queries=queries,
            observe_idle=observe_idle,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        return dict(ok=False, status="kernel_error", reason=str(exc))


_cuda_probe_cache = None


def _cuda_available() -> bool:
    global _cuda_probe_cache
    now = time.monotonic()
    cached = _cuda_probe_cache
    if cached is not None and now < cached[0]:
        return cached[1]
    try:
        from ..nvcuda_ptx import NvCudaPtxEngine

        # Honors isolate_daemon_cuda() automatically on Windows daemons (zero daemon nvcuda.dll load).
        info = NvCudaPtxEngine(lease_ttl_s=2).probe()
        sm_raw = info.get("sm")
        ok = bool(info.get("available")) and sm_raw not in (None, "") and float(sm_raw) >= 7.5
    except (OSError, RuntimeError, ValueError, TypeError, TimeoutError):
        ok = False
    _cuda_probe_cache = (now + 60.0, ok)
    return ok


def recommend_device(kernel: str, arguments: dict | None = None, *, cuda_available: bool | None = None) -> dict:
    """Select CPU vs GPU execution based on measured GTX 1650 vs i5-11400 crossovers."""
    if not isinstance(kernel, str):
        raise ValueError("kernel must be a string")
    kname = kernel.strip().lower()
    args = dict(arguments or {})
    if kname not in {"ntt", "gemm", "rays", "polar"}:
        raise ValueError(f"unknown kernel: {kernel}")

    cpu_device = "cpu_native" if kname == "ntt" else "cpu"

    if kname == "ntt":
        rows_arg = args.get("rows")
        if isinstance(rows_arg, int) and not isinstance(rows_arg, bool):
            row_count = rows_arg
            n_len = int(args.get("n", 0))
        elif isinstance(rows_arg, (list, tuple)):
            row_count = len(rows_arg)
            n_len = (
                len(rows_arg[0])
                if row_count > 0 and isinstance(rows_arg[0], (list, tuple))
                else int(args.get("n", 0))
            )
        else:
            row_count = int(args.get("num_rows", 0))
            n_len = int(args.get("n", 0))
        work_units = max(0, row_count) * max(0, n_len)
        threshold = 16384
        gpu_beneficial = work_units > threshold
    elif kname == "gemm":
        a_arg = args.get("a")
        b_arg = args.get("b")
        if isinstance(a_arg, (list, tuple)) and isinstance(b_arg, (list, tuple)):
            m = len(a_arg)
            k = len(b_arg)
            n = len(b_arg[0]) if k > 0 and isinstance(b_arg[0], (list, tuple)) else 0
        else:
            m = int(args.get("m", 0))
            n = int(args.get("n", 0))
            k = int(args.get("k", 0))
        work_units = max(0, m) * max(0, n) * max(0, k)
        threshold = 65536
        gpu_beneficial = work_units > threshold
    elif kname == "rays":
        rays_arg = args.get("rays")
        if isinstance(rays_arg, int) and not isinstance(rays_arg, bool):
            work_units = max(0, rays_arg)
        elif isinstance(rays_arg, (list, tuple)):
            work_units = len(rays_arg)
        else:
            work_units = max(0, int(args.get("ray_count", 0)))
        threshold = 32
        gpu_beneficial = work_units >= threshold
    else:
        frames_arg = args.get("frames")
        if isinstance(frames_arg, int) and not isinstance(frames_arg, bool):
            work_units = max(0, frames_arg)
        elif isinstance(frames_arg, (list, tuple)):
            work_units = len(frames_arg)
        else:
            work_units = max(0, int(args.get("frame_count", 0)))
        threshold = 16
        gpu_beneficial = work_units >= threshold

    from ..gpu_reservation import workstation_gpu_reserved

    if workstation_gpu_reserved():
        return {
            "ok": True,
            "kernel": kname,
            "device": cpu_device,
            "reason": "workstation_gpu_reserved",
            "work_units": work_units,
            "threshold": threshold,
            "workstation_gpu_reserved": True,
            "auto_activated": False,
        }

    if not gpu_beneficial:
        return {
            "ok": True,
            "kernel": kname,
            "device": cpu_device,
            "reason": "below_gpu_crossover",
            "work_units": work_units,
            "threshold": threshold,
            "workstation_gpu_reserved": False,
            "auto_activated": False,
        }

    has_cuda = _cuda_available() if cuda_available is None else bool(cuda_available)
    if not has_cuda:
        return {
            "ok": True,
            "kernel": kname,
            "device": cpu_device,
            "reason": "cuda_unavailable",
            "work_units": work_units,
            "threshold": threshold,
            "workstation_gpu_reserved": False,
            "cuda_available": False,
            "auto_activated": False,
        }

    return {
        "ok": True,
        "kernel": kname,
        "device": "gpu",
        "reason": "above_gpu_crossover",
        "work_units": work_units,
        "threshold": threshold,
        "workstation_gpu_reserved": False,
        "cuda_available": True,
        "auto_activated": False,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(_serve(json.load(sys.stdin)), allow_nan=False))
    except (ValueError, KeyError, RuntimeError, OSError, TypeError) as exc:
        print(json.dumps(dict(ok=False, status="kernel_error", reason=str(exc))))
