"""Isolated neural worker (one-shot or 2s-leased warm mode). Daemon never imports PyTorch or CUDA."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path


def _rows(rows):
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 64
        or any(
            not isinstance(r, list)
            or not 1 <= len(r) <= 256
            or any(type(i) is not int or not 0 <= i < 50257 for i in r)
            for r in rows
        )
    ):
        raise ValueError("expected 1..64 token sequences of length 1..256")
    return rows


class _LeasedModelWorker:
    """Short-lived leased subprocess keeping model weights warm across bursts, exiting after TTL idle."""

    def __init__(self, lease_ttl_s: float = 2.0):
        self._lock = threading.Lock()
        self._ttl = max(0.5, min(10.0, float(lease_ttl_s)))
        self._proc: subprocess.Popen | None = None
        self._config_key: tuple[str, str, str, str] | None = None
        self._deadline: float = 0.0
        self._reaper: threading.Timer | None = None

    def _schedule_reaper_locked(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
        delay = max(0.15, (self._deadline - time.monotonic()) + 0.15)
        timer = threading.Timer(delay, self._reap_if_idle)
        timer.daemon = True
        self._reaper = timer
        timer.start()

    def _reap_if_idle(self) -> None:
        with self._lock:
            if self._proc is not None and time.monotonic() >= self._deadline:
                self._close_locked(kill=False)

    def _close_locked(self, *, kill: bool = False) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        proc = self._proc
        self._proc = None
        self._config_key = None
        self._deadline = 0.0
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        if kill and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)
        for handle in (proc.stdout, proc.stderr):
            if handle and not handle.closed:
                try:
                    handle.close()
                except OSError:
                    pass

    def release(self) -> None:
        with self._lock:
            self._close_locked(kill=True)

    def call(self, payload: dict, device: str, config_key: tuple[str, str, str, str], started: float) -> dict:
        from .tala_cerebellum import check_device

        with self._lock:
            check_device(device)
            alive = self._proc is not None and self._proc.poll() is None and time.monotonic() < self._deadline
            if not alive or self._config_key != config_key:
                self._close_locked(kill=True)
                flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                self._proc = subprocess.Popen(
                    [config_key[0], "-I", "-B", str(Path(__file__).resolve()), "--leased", str(self._ttl)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=flags,
                )
                self._config_key = config_key
                reused = False
            else:
                reused = True

            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None
            try:
                line = (json.dumps(payload, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
                proc.stdin.write(line)
                proc.stdin.flush()
                # Read response line with watchdog against AutoCAD GPU reservation / deadline
                result_box: list[bytes] = []
                err_box: list[BaseException] = []

                def _reader():
                    try:
                        result_box.append(proc.stdout.readline())
                    except BaseException as exc:
                        err_box.append(exc)

                t = threading.Thread(target=_reader, daemon=True)
                t.start()
                while t.is_alive():
                    check_device(device)
                    if time.monotonic() - started > 120.0:
                        self._close_locked(kill=True)
                        return dict(ok=False, status="deadline")
                    t.join(timeout=0.10)
                if err_box:
                    raise err_box[0]
                raw = result_box[0] if result_box else b""
                if not raw:
                    err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
                    self._close_locked(kill=True)
                    return dict(ok=False, status="worker_failed", detail=err[-750:])
                reply = json.loads(raw)
                self._deadline = time.monotonic() + self._ttl
                self._schedule_reaper_locked()
                return dict(
                    **reply,
                    worker_exited=False,
                    worker_reused=reused,
                    lease_ttl_s=self._ttl,
                    wall_ms=(time.monotonic() - started) * 1000.0,
                )
            except RuntimeError as exc:
                self._close_locked(kill=True)
                return dict(ok=False, status="deferred", reason=str(exc))
            except BaseException:
                self._close_locked(kill=True)
                raise


_LEASED_WORKER = _LeasedModelWorker(lease_ttl_s=2.0)


def release_leased_worker() -> None:
    _LEASED_WORKER.release()


def invoke(
    rows,
    device="cpu",
    *,
    pause_after=None,
    resume_sha256=None,
    reuse_token_base=False,
    use_lease: bool | None = None,
):
    from .tala_cerebellum import check_device

    _rows(rows)
    if type(reuse_token_base) is not bool or (reuse_token_base and not os.environ.get("CHIMERA_TALA_ROM")):
        raise ValueError("token Base reuse requires a configured ROM")
    if pause_after is not None and (type(pause_after) is not int or not 1 <= pause_after < 16):
        raise ValueError("pause_after must be a nonfinal depth in 1..15")
    if resume_sha256 is not None:
        from .tala_rom import _hash

        _hash(resume_sha256)
    if pause_after is not None or resume_sha256 is not None:
        if len(rows) != 1 or not os.environ.get("CHIMERA_TALA_ROM"):
            raise ValueError("a checkpoint requires one sequence and an operator-configured ROM")
    if device not in ("cpu", "cuda"):
        raise ValueError("unsupported inference device")
    try:
        check_device(device)
    except RuntimeError as exc:
        _LEASED_WORKER.release()
        return dict(ok=False, status="deferred", reason=str(exc))
    names = ("CHIMERA_TALA_PYTHON", "CHIMERA_TALA_UPSTREAM", "CHIMERA_TALA_HEAD")
    if any(not os.environ.get(name) for name in names):
        return dict(ok=False, status="unconfigured", required_environment=names)

    payload = dict(
        rows=rows,
        device=device,
        pause_after=pause_after,
        resume_sha256=resume_sha256,
        reuse_token_base=reuse_token_base,
    )
    started = time.monotonic()
    want_lease = (
        use_lease
        if use_lease is not None
        else os.environ.get("CHIMERA_TALA_LEASE_WORKER", "").strip().lower() in ("1", "true", "yes")
    )
    if want_lease:
        cfg_key = (
            os.environ[names[0]],
            os.environ[names[1]],
            os.environ[names[2]],
            device,
        )
        return _LEASED_WORKER.call(payload, device, cfg_key, started)

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(
        [os.environ[names[0]], "-I", "-B", str(Path(__file__).resolve())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=flags,
    )
    request = json.dumps(payload).encode()
    try:
        while True:
            check_device(device)
            if time.monotonic() - started > 120:
                return dict(ok=False, status="deadline")
            try:
                out, err = proc.communicate(request, timeout=0.10)
                break
            except subprocess.TimeoutExpired:
                request = None
        if proc.returncode:
            return dict(ok=False, status="worker_failed", detail=err[-750:].decode(errors="replace"))
        reply = json.loads(out)
        return dict(**reply, worker_exited=True, wall_ms=(time.monotonic() - started) * 1000)
    except RuntimeError as exc:
        return dict(ok=False, status="deferred", reason=str(exc))
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for handle in (proc.stdin, proc.stdout, proc.stderr):
            if handle and not handle.closed:
                handle.close()


def _run_request(data, tc, torch, model, fingerprint, head, shields):
    from contextlib import nullcontext
    from chimera_tp.platform.frontier import tala_neural_state as state
    from chimera_tp.platform.frontier.tala_rom import AnchorROM
    from chimera_tp.platform.frontier.tala_spine import canonical

    device = data["device"]
    tc.check_device(device)
    rows = _rows(data["rows"])
    if any(max(row) >= model.config.vocab_size or len(row) > model.config.context_length for row in rows):
        raise ValueError("input outside the trained profile")
    store_path = os.environ.get("CHIMERA_TALA_ROM")
    reply = dict(
        ok=True,
        predictions=[],
        model_sha256=fingerprint,
        device=device,
        model_scope="synthetic four-action classification",
        token_base_hits=0,
    )
    with (AnchorROM(store_path) if store_path else nullcontext()) as rom, torch.inference_mode():
        for row in rows:
            ids = torch.tensor([row], device=device)
            base = resumed = None
            ref = data.get("resume_sha256")
            if ref:
                manifest = json.loads(rom.get(ref))
                resumed = state.resume(rom, model, fingerprint, ids, manifest, ref)
            elif data["reuse_token_base"]:
                base, hits, _ = state.token_bases(model, fingerprint, ids, rom)
                reply["token_base_hits"] += hits
            depth = data.get("pause_after")
            if depth is None:
                reply["predictions"].append(tc.decide(model, ids, head, shields, base=base, resumed=resumed))
                continue
            if depth >= model.config.recursions:
                raise ValueError("pause_after must precede a configured recursion")

            def capture(r, carry, memory):
                if r == depth:
                    manifest = state.snapshot(rom, model, fingerprint, ids, r, carry, memory)
                    from hashlib import sha256

                    raw = canonical(manifest)
                    key = sha256(raw).hexdigest()
                    rom.pin_many("neural-checkpoints:v1", [(key, raw)])
                    reply["checkpoint_sha256"] = key

            for _ in tc.pooled_layers(model, ids, depth, base=base, resumed=resumed, on_boundary=capture):
                pass
    return reply


def _load_runtime(device: str):
    package = Path(__file__).resolve().parents[3]
    if str(package) not in sys.path:
        sys.path.insert(0, str(package))
    from chimera_tp.platform.frontier import tala_cerebellum as tc

    upstream_dir = str(Path(os.environ["CHIMERA_TALA_UPSTREAM"]).resolve(strict=True))
    if upstream_dir not in sys.path:
        sys.path.insert(0, upstream_dir)
    tc.check_device(device)
    from chimera_tp.platform.frontier.tala_optional import numeric

    _, torch = numeric()
    torch.set_num_threads(2)
    artifact = json.loads(Path(os.environ["CHIMERA_TALA_HEAD"]).read_text(encoding="utf-8"))
    model, fingerprint = tc.build_backbone(
        artifact["profile"],
        len(artifact["calibration"]),
        device,
        artifact.get("initializer", "upstream"),
        artifact.get("weight_mode", "dense"),
    )
    head, shields = tc.load_head(model, fingerprint, artifact)
    return tc, torch, model, fingerprint, head, shields


def _worker():
    data = json.load(sys.stdin)
    tc, torch, model, fingerprint, head, shields = _load_runtime(data["device"])
    return _run_request(data, tc, torch, model, fingerprint, head, shields)


def _leased_loop(ttl_s: float):
    """Serve sequential requests while keeping CUDA lease bounded by ttl_s and AutoCAD reservation."""
    import queue

    first_line = sys.stdin.readline()
    if not first_line:
        return
    first = json.loads(first_line)
    device = first["device"]
    tc, torch, model, fingerprint, head, shields = _load_runtime(device)
    out = _run_request(first, tc, torch, model, fingerprint, head, shields)
    sys.stdout.write(json.dumps(out, allow_nan=False) + "\n")
    sys.stdout.flush()

    lines: queue.Queue[str | None] = queue.Queue()

    def _stdin_pump():
        while True:
            ln = sys.stdin.readline()
            if not ln:
                lines.put(None)
                return
            lines.put(ln)

    threading.Thread(target=_stdin_pump, daemon=True).start()
    deadline = time.monotonic() + max(0.5, min(10.0, float(ttl_s)))
    try:
        while time.monotonic() < deadline:
            try:
                tc.check_device(device)
            except RuntimeError:
                break
            try:
                ln = lines.get(timeout=0.10)
            except queue.Empty:
                continue
            if ln is None:
                break
            req = json.loads(ln)
            if req.get("device") != device:
                raise ValueError("leased worker device mismatch")
            res = _run_request(req, tc, torch, model, fingerprint, head, shields)
            sys.stdout.write(json.dumps(res, allow_nan=False) + "\n")
            sys.stdout.flush()
            deadline = time.monotonic() + max(0.5, min(10.0, float(ttl_s)))
    finally:
        # Release CUDA allocations explicitly, then exit immediately even if the daemon
        # stdin reader thread is blocked in Windows ReadFile() on the parent pipe.
        del model, head, shields
        if str(device).startswith("cuda") and torch.cuda.is_available():
            try:
                torch.cuda.synchronize()
                torch.cuda.empty_cache()
            except Exception:
                pass
        sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--leased":
        _leased_loop(float(sys.argv[2]))
    else:
        print(json.dumps(_worker(), allow_nan=False))
