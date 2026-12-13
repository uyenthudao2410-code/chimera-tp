"""CHIMERA Always-On Frontier Blue/Green Supervisor & Micro-TTL Sidecar Launcher.

Manages the compiled Rust `chimera-shim` v3.0 edge binary fronting Blue/Green
daemon slots (`snake_shed_swap` + `<1 ms` rollback) and Micro-TTL sidecar
membranes for attached local apps (e.g. Tqouta :12504).

Strictly stdlib-only, lazy-loaded (0 B boot RSS), Law 1-7 compliant.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .infra_shield import find_chimera_shim_binary, run_chaos_vaccine


def _chimera_home(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.environ.get("CHIMERA_HOME", "").strip()
    return Path(env).expanduser() if env else (Path.home() / ".chimera")


def _win_creationflags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _strip_scheme(addr: str) -> str:
    raw = str(addr or "").strip()
    if raw.startswith("http://"):
        raw = raw[7:]
    elif raw.startswith("https://"):
        raw = raw[8:]
    return raw.split("/", 1)[0].strip()


def _resolve_bind_addr(addr: str | None) -> str:
    raw = _strip_scheme(addr or "")
    if not raw:
        return f"127.0.0.1:{_free_loopback_port()}"
    if ":" not in raw:
        return f"{raw}:{_free_loopback_port()}"
    host, port_s = raw.rsplit(":", 1)
    host = host or "127.0.0.1"
    try:
        port = int(port_s)
    except ValueError:
        return raw
    if port == 0:
        return f"{host}:{_free_loopback_port()}"
    return f"{host}:{port}"


def _to_http_url(addr_or_url: str) -> str:
    raw = str(addr_or_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return f"http://{raw}"


def _loopback_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout_s: float = 3.0,
) -> dict[str, Any]:
    headers: dict[str, str] = {}
    data: bytes | None = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with _loopback_opener().open(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _http_probe(url: str, *, timeout_s: float = 3.0) -> dict[str, Any]:
    t0 = time.perf_counter()
    req = urllib.request.Request(url, method="GET")
    try:
        with _loopback_opener().open(req, timeout=timeout_s) as resp:
            body = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return {
                "ok": True,
                "url": url,
                "status": int(resp.status),
                "bytes": len(body),
                "cache": hdrs.get("x-chimera-shim-cache", "MISS"),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        return {
            "ok": False,
            "url": url,
            "status": int(exc.code),
            "bytes": len(body),
            "cache": hdrs.get("x-chimera-shim-cache", "MISS"),
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": f"http_{exc.code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "url": url,
            "status": 0,
            "bytes": 0,
            "cache": "ERR",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def _close_proc_pipes(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


def _wait_admin_ready(
    admin_url: str,
    proc: subprocess.Popen[bytes],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(0.5, float(timeout_s))
    last_err = ""
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            stderr_txt = ""
            if proc.stderr is not None:
                try:
                    stderr_txt = proc.stderr.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
            raise RuntimeError(f"chimera-shim exited prematurely (rc={rc}): {stderr_txt[:300]}")
        try:
            health = _http_json(f"{admin_url}/health", timeout_s=0.8)
            if isinstance(health, dict) and health.get("ok"):
                return health
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.04)
    raise TimeoutError(f"chimera-shim admin {admin_url}/health not ready within {timeout_s}s: {last_err}")


class FrontierSupervisor:
    """Always-On Frontier Blue/Green Supervisor driving `chimera-shim` v3.0.

    Fronts a Blue/Green daemon pair (`blue_addr`, `green_addr`) behind the Rust
    edge binary with `--admin`, `--scar-dir`, `--ring-file`, and optional
    `--cache-ttl-ms` / `--egress`.
    """

    def __init__(
        self,
        listen_addr: str = "127.0.0.1:0",
        blue_addr: str = "",
        *,
        green_addr: str | None = None,
        admin_addr: str | None = None,
        chimera_home: Path | str | None = None,
        scar_dir: Path | str | None = None,
        ring_file: Path | str | None = None,
        cache_ttl_ms: int = 0,
        egress_addr: str | None = None,
        buffer_ms: int = 1500,
        backend_file: Path | str | None = None,
        shim_binary: Path | str | None = None,
    ) -> None:
        self.chimera_home = _chimera_home(chimera_home)
        self.listen_addr = _resolve_bind_addr(listen_addr)
        self.blue_addr = _strip_scheme(blue_addr)
        self.green_addr = _strip_scheme(green_addr) if green_addr else None
        self.admin_addr = _resolve_bind_addr(admin_addr)
        self.scar_dir = Path(scar_dir) if scar_dir is not None else (self.chimera_home / "auto_scars")
        self.ring_file = Path(ring_file) if ring_file is not None else (self.chimera_home / "telemetry.ring")
        self.cache_ttl_ms = max(0, int(cache_ttl_ms))
        self.egress_addr = _resolve_bind_addr(egress_addr) if egress_addr else None
        self.buffer_ms = max(100, int(buffer_ms))
        self.backend_file = Path(backend_file) if backend_file is not None else None
        self._shim_binary_override = Path(shim_binary) if shim_binary is not None else None

        self._proc: subprocess.Popen[bytes] | None = None
        self._attached = False
        self._active_backend: str = self.blue_addr
        self._previous_backend: str = self.blue_addr
        self._swap_history: list[dict[str, Any]] = []

    @classmethod
    def attach(
        cls,
        *,
        shim_listen_url: str,
        shim_admin_url: str,
        blue_addr: str = "",
        green_addr: str | None = None,
        chimera_home: Path | str | None = None,
        scar_dir: Path | str | None = None,
        ring_file: Path | str | None = None,
    ) -> "FrontierSupervisor":
        """Attach to an already-running `chimera-shim` instance without spawning."""
        inst = cls(
            listen_addr=_strip_scheme(shim_listen_url),
            blue_addr=blue_addr,
            green_addr=green_addr,
            admin_addr=_strip_scheme(shim_admin_url),
            chimera_home=chimera_home,
            scar_dir=scar_dir,
            ring_file=ring_file,
        )
        inst._attached = True
        return inst

    @property
    def listen_url(self) -> str:
        return _to_http_url(self.listen_addr)

    @property
    def admin_url(self) -> str:
        return _to_http_url(self.admin_addr)

    @property
    def active_backend(self) -> str:
        return self._active_backend

    @property
    def previous_backend(self) -> str:
        return self._previous_backend

    def resolve_binary(self) -> Path:
        if self._shim_binary_override is not None:
            if not self._shim_binary_override.is_file():
                raise FileNotFoundError(f"chimera-shim binary missing: {self._shim_binary_override}")
            return self._shim_binary_override
        found = find_chimera_shim_binary()
        if found is None:
            raise FileNotFoundError("chimera-shim binary not found via find_chimera_shim_binary()")
        return found

    def build_command(self) -> list[str]:
        if not self.blue_addr:
            raise ValueError("blue_addr is required to start FrontierSupervisor")
        binary = self.resolve_binary()
        cmd = [
            str(binary),
            self.listen_addr,
            self.blue_addr,
            "--admin",
            self.admin_addr,
            "--buffer-ms",
            str(self.buffer_ms),
            "--scar-dir",
            str(self.scar_dir),
            "--ring-file",
            str(self.ring_file),
        ]
        if self.cache_ttl_ms > 0:
            cmd.extend(["--cache-ttl-ms", str(self.cache_ttl_ms)])
        if self.egress_addr:
            cmd.extend(["--egress", self.egress_addr])
        if self.backend_file is not None:
            cmd.extend(["--backend-file", str(self.backend_file)])
        return cmd

    def is_running(self) -> bool:
        if self._attached:
            try:
                return bool(self.health(timeout_s=1.0).get("ok"))
            except Exception:
                return False
        return self._proc is not None and self._proc.poll() is None

    def start(self, *, timeout_s: float = 5.0) -> dict[str, Any]:
        if self._proc is not None and self._proc.poll() is None:
            return {
                "ok": True,
                "already_running": True,
                "pid": self._proc.pid,
                "listen_addr": self.listen_addr,
                "admin_addr": self.admin_addr,
                "health": self.health(timeout_s=2.0),
            }
        self.scar_dir.mkdir(parents=True, exist_ok=True)
        self.ring_file.parent.mkdir(parents=True, exist_ok=True)
        cmd = self.build_command()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_win_creationflags(),
        )
        self._proc = proc
        self._attached = False
        try:
            health = _wait_admin_ready(self.admin_url, proc, timeout_s=timeout_s)
        except Exception:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            _close_proc_pipes(proc)
            self._proc = None
            raise

        self._active_backend = str(health.get("backend") or self.blue_addr)
        self._previous_backend = self._active_backend
        return {
            "ok": True,
            "pid": proc.pid,
            "binary": cmd[0],
            "cmd": cmd,
            "listen_addr": self.listen_addr,
            "admin_addr": self.admin_addr,
            "blue_addr": self.blue_addr,
            "green_addr": self.green_addr,
            "scar_dir": str(self.scar_dir),
            "ring_file": str(self.ring_file),
            "cache_ttl_ms": self.cache_ttl_ms,
            "egress_addr": self.egress_addr,
            "health": health,
        }

    def health(self, *, timeout_s: float = 3.0) -> dict[str, Any]:
        return _http_json(f"{self.admin_url}/health", timeout_s=timeout_s)

    def clear_cache(self, *, timeout_s: float = 3.0) -> dict[str, Any]:
        return _http_json(f"{self.admin_url}/cache/clear", {}, timeout_s=timeout_s)

    def status(self) -> dict[str, Any]:
        running = self.is_running()
        health_info: dict[str, Any] | None = None
        if running:
            try:
                health_info = self.health(timeout_s=1.5)
            except Exception:
                health_info = None
        return {
            "ok": True,
            "running": running,
            "attached": self._attached,
            "pid": self._proc.pid if (self._proc is not None and self._proc.poll() is None) else None,
            "listen_addr": self.listen_addr,
            "admin_addr": self.admin_addr,
            "blue_addr": self.blue_addr,
            "green_addr": self.green_addr,
            "active_backend": self._active_backend,
            "previous_backend": self._previous_backend,
            "scar_dir": str(self.scar_dir),
            "ring_file": str(self.ring_file),
            "cache_ttl_ms": self.cache_ttl_ms,
            "egress_addr": self.egress_addr,
            "swap_count": len(self._swap_history),
            "health": health_info,
        }

    def snake_shed_swap(
        self,
        green_addr: str | None = None,
        *,
        sample_paths: list[str] | None = None,
        auto_swap: bool = True,
        rst_count: int = 20,
        include_live_pain: bool = True,
        mirror_settle_s: float = 0.8,
        require_chaos: bool = True,
    ) -> dict[str, Any]:
        """Execute Blue/Green Snake-Shed cutover:

        1. Enable shadow `--mirror` to `green_addr`
        2. Replay sample paths through edge & verify 100% mirror parity
        3. Run `run_chaos_vaccine()` (including Shot 7 Auto-Scars) against Green
        4. Execute `<1 ms` `POST /swap` to cut live traffic over cleanly
        """
        t_total = time.perf_counter()
        target_green = _strip_scheme(green_addr or self.green_addr or "")
        if not target_green:
            return {"ok": False, "stage": "validate", "error": "green_addr_required"}
        self.green_addr = target_green

        paths = list(sample_paths) if sample_paths else [
            "/api/health",
            "/.well-known/chimera.json",
            "/v1/infra/pain-truth",
        ]

        try:
            before = self.health(timeout_s=3.0)
        except Exception as exc:
            return {"ok": False, "stage": "admin_health", "error": str(exc)}

        prev_backend = str(before.get("backend") or self._active_backend or self.blue_addr)
        if int(before.get("cache_ttl_ms") or 0) > 0:
            try:
                self.clear_cache(timeout_s=2.0)
            except Exception:
                pass

        try:
            m_set = _http_json(f"{self.admin_url}/mirror", {"mirror": target_green}, timeout_s=3.0)
        except Exception as exc:
            return {"ok": False, "stage": "mirror_enable", "error": str(exc), "previous_backend": prev_backend}
        if not m_set.get("ok"):
            return {"ok": False, "stage": "mirror_enable", "error": m_set, "previous_backend": prev_backend}

        probe_results: list[dict[str, Any]] = []
        replayed = 0
        after = before
        try:
            for raw_p in paths:
                p = raw_p if raw_p.startswith("/") else f"/{raw_p}"
                pr = _http_probe(f"{self.listen_url}{p}", timeout_s=3.0)
                probe_results.append(pr)
                if pr["status"] > 0:
                    replayed += 1

            # Wait briefly for async shadow mirror goroutines/threads to settle.
            settle_deadline = time.monotonic() + max(0.15, float(mirror_settle_s))
            time.sleep(0.05)
            while True:
                after = self.health(timeout_s=3.0)
                sent_d = int(after.get("mirror_sent", 0)) - int(before.get("mirror_sent", 0))
                done_d = (
                    (int(after.get("mirror_match", 0)) - int(before.get("mirror_match", 0)))
                    + (int(after.get("mirror_mismatch", 0)) - int(before.get("mirror_mismatch", 0)))
                    + (int(after.get("mirror_errors", 0)) - int(before.get("mirror_errors", 0)))
                )
                if sent_d >= max(1, replayed) and done_d >= sent_d:
                    break
                if time.monotonic() >= settle_deadline:
                    break
                time.sleep(0.03)
        finally:
            try:
                _http_json(f"{self.admin_url}/mirror", {"mirror": "off"}, timeout_s=3.0)
            except Exception:
                pass

        sent_delta = int(after.get("mirror_sent", 0)) - int(before.get("mirror_sent", 0))
        match_delta = int(after.get("mirror_match", 0)) - int(before.get("mirror_match", 0))
        mismatch_delta = int(after.get("mirror_mismatch", 0)) - int(before.get("mirror_mismatch", 0))
        err_delta = int(after.get("mirror_errors", 0)) - int(before.get("mirror_errors", 0))
        parity_ok = (
            replayed >= 1
            and sent_delta >= 1
            and match_delta == sent_delta
            and mismatch_delta == 0
            and err_delta == 0
        )

        chaos: dict[str, Any]
        if require_chaos:
            try:
                chaos = run_chaos_vaccine(
                    _to_http_url(target_green),
                    rst_count=int(rst_count),
                    include_live_pain=bool(include_live_pain),
                    chimera_home=self.chimera_home,
                    scar_dir=self.scar_dir,
                )
            except TypeError:
                chaos = run_chaos_vaccine(
                    _to_http_url(target_green),
                    rst_count=int(rst_count),
                    include_live_pain=bool(include_live_pain),
                )
        else:
            chaos = {"ok": True, "passed": 0, "total": 0, "skipped": True, "shots": {}}

        chaos_ok = bool(chaos.get("ok"))
        gates_ok = parity_ok and chaos_ok

        swapped = False
        swap_ms: float | None = None
        swap_res: dict[str, Any] | None = None
        if auto_swap and gates_ok:
            t_sw = time.perf_counter()
            try:
                swap_res = _http_json(f"{self.admin_url}/swap", {"backend": target_green}, timeout_s=3.0)
            except Exception as exc:
                swap_res = {"ok": False, "error": str(exc)}
            swap_ms = round((time.perf_counter() - t_sw) * 1000.0, 3)
            swapped = bool(swap_res.get("ok"))
            if swapped:
                self._previous_backend = prev_backend
                self._active_backend = target_green
                self._swap_history.append(
                    {
                        "action": "snake_shed_swap",
                        "from": prev_backend,
                        "to": target_green,
                        "swap_ms": swap_ms,
                        "ts": round(time.time(), 3),
                    }
                )

        health_after: dict[str, Any] | None = None
        try:
            health_after = self.health(timeout_s=2.0)
        except Exception:
            pass

        if not parity_ok:
            stage = "mirror_parity_failed"
        elif not chaos_ok:
            stage = "chaos_vaccine_failed"
        elif auto_swap and swapped:
            stage = "swapped"
        elif auto_swap and not swapped:
            stage = "swap_failed"
        else:
            stage = "verified_ready"

        return {
            "ok": bool(gates_ok and (swapped if auto_swap else True)),
            "stage": stage,
            "previous_backend": prev_backend,
            "active_backend": self._active_backend,
            "green_addr": target_green,
            "replayed": replayed,
            "sample_paths": paths,
            "probe_results": probe_results,
            "mirror": {
                "sent": sent_delta,
                "match": match_delta,
                "mismatch": mismatch_delta,
                "errors": err_delta,
                "parity_ok": parity_ok,
            },
            "chaos_ok": chaos_ok,
            "chaos_passed": f"{chaos.get('passed', 0)}/{chaos.get('total', 0)}",
            "chaos": chaos,
            "auto_swap": bool(auto_swap),
            "swapped": swapped,
            "swap_ms": swap_ms,
            "swap_res": swap_res,
            "health_after": health_after,
            "total_ms": round((time.perf_counter() - t_total) * 1000.0, 2),
        }

    def rollback(self, target_backend: str | None = None, *, timeout_s: float = 3.0) -> dict[str, Any]:
        """Instantly roll back edge routing to the previous backend slot (`<1 ms` `POST /swap`)."""
        target = _strip_scheme(target_backend or self._previous_backend or self.blue_addr)
        if not target:
            return {"ok": False, "error": "no_rollback_target"}
        old_active = self._active_backend
        t0 = time.perf_counter()
        try:
            res = _http_json(f"{self.admin_url}/swap", {"backend": target}, timeout_s=timeout_s)
        except Exception as exc:
            return {
                "ok": False,
                "rolled_back_to": target,
                "previous_active": old_active,
                "active_backend": self._active_backend,
                "rollback_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "error": str(exc),
            }
        rb_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        ok = bool(res.get("ok"))
        if ok:
            self._previous_backend = old_active
            self._active_backend = target
            self._swap_history.append(
                {
                    "action": "rollback",
                    "from": old_active,
                    "to": target,
                    "rollback_ms": rb_ms,
                    "ts": round(time.time(), 3),
                }
            )
        return {
            "ok": ok,
            "rolled_back_to": target,
            "previous_active": old_active,
            "active_backend": self._active_backend,
            "rollback_ms": rb_ms,
            "swap_res": res,
        }

    def stop(self, *, timeout_s: float = 4.0) -> dict[str, Any]:
        if self._attached:
            return {"ok": True, "attached": True, "stopped": False}
        proc = self._proc
        if proc is None:
            return {"ok": True, "stopped": True, "already_stopped": True}
        shutdown_ack: dict[str, Any] | None = None
        if proc.poll() is None:
            try:
                shutdown_ack = _http_json(f"{self.admin_url}/shutdown", {}, timeout_s=1.5)
            except Exception:
                shutdown_ack = None
            try:
                rc = proc.wait(timeout=max(0.5, float(timeout_s)))
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait(timeout=2.0)
        else:
            rc = proc.returncode
        _close_proc_pipes(proc)
        self._proc = None
        return {"ok": True, "stopped": True, "returncode": rc, "shutdown_ack": shutdown_ack}

    def __enter__(self) -> "FrontierSupervisor":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


class SidecarLauncher:
    """Helper to launch & probe a Micro-TTL `chimera-shim` sidecar membrane
    (`--cache-ttl-ms 500 --scar-dir ...`) in front of any attached local app
    (e.g., `Tqouta :12504`).
    """

    def __init__(
        self,
        app_name: str,
        upstream_addr: str,
        *,
        listen_addr: str = "127.0.0.1:0",
        admin_addr: str | None = None,
        cache_ttl_ms: int = 500,
        chimera_home: Path | str | None = None,
        scar_dir: Path | str | None = None,
        ring_file: Path | str | None = None,
        buffer_ms: int = 1000,
        shim_binary: Path | str | None = None,
    ) -> None:
        self.app_name = str(app_name or "attached-app").strip()
        self.upstream_addr = _strip_scheme(upstream_addr)
        self.chimera_home = _chimera_home(chimera_home)
        self.listen_addr = _resolve_bind_addr(listen_addr)
        self.admin_addr = _resolve_bind_addr(admin_addr)
        self.cache_ttl_ms = max(0, int(cache_ttl_ms))
        self.scar_dir = Path(scar_dir) if scar_dir is not None else (self.chimera_home / "auto_scars")
        self.ring_file = Path(ring_file) if ring_file is not None else None
        self.buffer_ms = max(100, int(buffer_ms))
        self._shim_binary_override = Path(shim_binary) if shim_binary is not None else None
        self._proc: subprocess.Popen[bytes] | None = None

    @property
    def listen_url(self) -> str:
        return _to_http_url(self.listen_addr)

    @property
    def admin_url(self) -> str:
        return _to_http_url(self.admin_addr)

    def resolve_binary(self) -> Path:
        if self._shim_binary_override is not None:
            if not self._shim_binary_override.is_file():
                raise FileNotFoundError(f"chimera-shim binary missing: {self._shim_binary_override}")
            return self._shim_binary_override
        found = find_chimera_shim_binary()
        if found is None:
            raise FileNotFoundError("chimera-shim binary not found via find_chimera_shim_binary()")
        return found

    def build_command(self) -> list[str]:
        if not self.upstream_addr:
            raise ValueError("upstream_addr is required for SidecarLauncher")
        binary = self.resolve_binary()
        cmd = [
            str(binary),
            self.listen_addr,
            self.upstream_addr,
            "--admin",
            self.admin_addr,
            "--buffer-ms",
            str(self.buffer_ms),
            "--cache-ttl-ms",
            str(self.cache_ttl_ms),
            "--scar-dir",
            str(self.scar_dir),
        ]
        if self.ring_file is not None:
            cmd.extend(["--ring-file", str(self.ring_file)])
        return cmd

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self, *, timeout_s: float = 5.0) -> dict[str, Any]:
        if self.is_running():
            assert self._proc is not None
            return {
                "ok": True,
                "already_running": True,
                "app_name": self.app_name,
                "pid": self._proc.pid,
                "listen_addr": self.listen_addr,
                "admin_addr": self.admin_addr,
                "health": self.health(timeout_s=2.0),
            }
        self.scar_dir.mkdir(parents=True, exist_ok=True)
        if self.ring_file is not None:
            self.ring_file.parent.mkdir(parents=True, exist_ok=True)
        cmd = self.build_command()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_win_creationflags(),
        )
        self._proc = proc
        try:
            health = _wait_admin_ready(self.admin_url, proc, timeout_s=timeout_s)
        except Exception:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            _close_proc_pipes(proc)
            self._proc = None
            raise
        return {
            "ok": True,
            "app_name": self.app_name,
            "pid": proc.pid,
            "binary": cmd[0],
            "listen_addr": self.listen_addr,
            "admin_addr": self.admin_addr,
            "upstream_addr": self.upstream_addr,
            "cache_ttl_ms": self.cache_ttl_ms,
            "scar_dir": str(self.scar_dir),
            "health": health,
        }

    def health(self, *, timeout_s: float = 3.0) -> dict[str, Any]:
        return _http_json(f"{self.admin_url}/health", timeout_s=timeout_s)

    def clear_cache(self, *, timeout_s: float = 3.0) -> dict[str, Any]:
        return _http_json(f"{self.admin_url}/cache/clear", {}, timeout_s=timeout_s)

    def probe(self, path: str = "/", *, timeout_s: float = 3.0) -> dict[str, Any]:
        p = path if path.startswith("/") else f"/{path}"
        res = _http_probe(f"{self.listen_url}{p}", timeout_s=timeout_s)
        adm: dict[str, Any] | None = None
        try:
            adm = self.health(timeout_s=1.5)
        except Exception:
            pass
        return {
            "ok": bool(res.get("ok")),
            "app_name": self.app_name,
            "listen_addr": self.listen_addr,
            "upstream_addr": self.upstream_addr,
            "probe": res,
            "admin_health": adm,
        }

    def stop(self, *, timeout_s: float = 4.0) -> dict[str, Any]:
        proc = self._proc
        if proc is None:
            return {"ok": True, "stopped": True, "already_stopped": True}
        shutdown_ack: dict[str, Any] | None = None
        if proc.poll() is None:
            try:
                shutdown_ack = _http_json(f"{self.admin_url}/shutdown", {}, timeout_s=1.5)
            except Exception:
                shutdown_ack = None
            try:
                rc = proc.wait(timeout=max(0.5, float(timeout_s)))
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait(timeout=2.0)
        else:
            rc = proc.returncode
        _close_proc_pipes(proc)
        self._proc = None
        return {"ok": True, "app_name": self.app_name, "stopped": True, "returncode": rc, "shutdown_ack": shutdown_ack}

    def __enter__(self) -> "SidecarLauncher":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
