"""CHIMERA Native Spine Client + Pure-Python 150ms Pipe-Detach Fallback.

Connects to a running local CHIMERA-MICRONUCLEUS native binary (`chimera_spine.exe`
on Windows or `chimera_spine` C11 binary on Linux, default `http://127.0.0.1:9795`)
for zero-PowerShell, zero-Defender, zero-Python-heap hot-path operations:
  - `spine_batch`: parallel native stat / list_files / read_slice / search / smart_digest / hash / exec
  - `spine_exec` / `exec_with_pipe_detach`: direct argv execution with 150ms forced pipe-detach
  - `smart_digest_file`: <= 8.8 KB line-numbered structural map for large source files & build logs
  - `spine_savings`: live RSS & time-saved telemetry

Always falls back transparently to pure Python with zero lock-in if the native
spine sidecar is absent or stopped.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_SPINE_PORT = 9795
DEFAULT_DIGEST_BYTES = 8800
DEFAULT_PIPE_DETACH_MS = 150
DEFAULT_SPINE_CONNECT_TIMEOUT_S = 0.05
DEFAULT_SPINE_COOLDOWN_S = 30.0
DEFAULT_SPINE_UNSUPPORTED_COOLDOWN_S = 300.0
_MAX_CAPTURE_BYTES = 256 * 1024
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_BELOW_NORMAL = 0x00004000 if os.name == "nt" else 0

_SPINE_CIRCUIT_LOCK = threading.Lock()
_SPINE_CIRCUIT_UNTIL: dict[str, float] = {}
_SPINE_UNSUPPORTED_UNTIL: dict[tuple[str, str], float] = {}
_SPINE_CIRCUIT_STATS: dict[str, int] = {
    "probes_ok": 0,
    "probes_failed": 0,
    "circuit_opens": 0,
    "circuit_skips": 0,
    "unsupported_marks": 0,
    "unsupported_skips": 0,
}

_STRUCTURAL_PREFIXES = (
    "def ",
    "async def ",
    "class ",
    "fn ",
    "pub fn ",
    "pub async fn ",
    "async fn ",
    "struct ",
    "pub struct ",
    "enum ",
    "pub enum ",
    "trait ",
    "pub trait ",
    "impl ",
    "impl<",
    "mod ",
    "pub mod ",
    "function ",
    "async function ",
    "export function ",
    "export async function ",
    "export class ",
    "export default ",
    "export const ",
    "interface ",
    "export interface ",
    "type ",
    "public class ",
    "internal class ",
    "public interface ",
    "public record ",
    "namespace ",
    "func ",
    "# ",
    "## ",
    "### ",
    "===",
    "---",
)

_LOG_SIGNALS = (
    "error",
    "exception",
    "traceback",
    "panic",
    "failed",
    "fatal",
    "timeout",
    "timed out",
    "warn",
    "critical",
    "segfault",
    "oom",
)


def default_spine_url() -> str:
    env_url = str(os.environ.get("CHIMERA_SPINE_URL") or "").strip().rstrip("/")
    if env_url.startswith("http://127.0.0.1:") or env_url.startswith("http://[::1]:"):
        return env_url
    try:
        port = int(os.environ.get("CHIMERA_SPINE_PORT") or DEFAULT_SPINE_PORT)
    except ValueError:
        port = DEFAULT_SPINE_PORT
    return f"http://127.0.0.1:{port}"


def _parse_loopback_host_port(base: str) -> tuple[str, int] | None:
    try:
        parsed = urllib.parse.urlparse(base)
    except Exception:
        return None
    if parsed.scheme != "http":
        return None
    host = (parsed.hostname or "").strip().lower()
    if host not in ("127.0.0.1", "::1"):
        return None
    port = parsed.port or 80
    if not (1 <= port <= 65535):
        return None
    return host, port


def reset_spine_circuit(spine_url: str | None = None) -> None:
    """Clear negative-cache circuit breaker and unsupported-route cache."""
    with _SPINE_CIRCUIT_LOCK:
        if spine_url:
            base = spine_url.rstrip("/")
            _SPINE_CIRCUIT_UNTIL.pop(base, None)
            for k in [k for k in _SPINE_UNSUPPORTED_UNTIL if k[0] == base]:
                _SPINE_UNSUPPORTED_UNTIL.pop(k, None)
        else:
            _SPINE_CIRCUIT_UNTIL.clear()
            _SPINE_UNSUPPORTED_UNTIL.clear()


def spine_circuit_status() -> dict[str, Any]:
    """Return live circuit-breaker telemetry for the native spine sidecar."""
    now = time.monotonic()
    with _SPINE_CIRCUIT_LOCK:
        open_urls = {
            u: round(max(0.0, until - now), 2)
            for u, until in _SPINE_CIRCUIT_UNTIL.items()
            if until > now
        }
        unsupported_routes = {
            f"{u}{p}": round(max(0.0, until - now), 2)
            for (u, p), until in _SPINE_UNSUPPORTED_UNTIL.items()
            if until > now
        }
        stats = dict(_SPINE_CIRCUIT_STATS)
    return {
        "open_urls": open_urls,
        "unsupported_routes": unsupported_routes,
        "connect_timeout_ms": int(DEFAULT_SPINE_CONNECT_TIMEOUT_S * 1000),
        "cooldown_s": DEFAULT_SPINE_COOLDOWN_S,
        **stats,
    }


def _mark_spine_route_unsupported(base: str, path: str, cooldown_s: float = DEFAULT_SPINE_UNSUPPORTED_COOLDOWN_S) -> None:
    until = time.monotonic() + max(5.0, float(cooldown_s))
    with _SPINE_CIRCUIT_LOCK:
        _SPINE_UNSUPPORTED_UNTIL[(base, path)] = until
        _SPINE_CIRCUIT_STATS["unsupported_marks"] += 1


def _is_spine_route_unsupported(base: str, path: str) -> bool:
    now = time.monotonic()
    with _SPINE_CIRCUIT_LOCK:
        until = _SPINE_UNSUPPORTED_UNTIL.get((base, path), 0.0)
        if until > now:
            _SPINE_CIRCUIT_STATS["unsupported_skips"] += 1
            return True
    return False


def _trip_spine_circuit(base: str, cooldown_s: float = DEFAULT_SPINE_COOLDOWN_S) -> None:
    until = time.monotonic() + max(1.0, float(cooldown_s))
    with _SPINE_CIRCUIT_LOCK:
        _SPINE_CIRCUIT_UNTIL[base] = until
        _SPINE_CIRCUIT_STATS["circuit_opens"] += 1


def _probe_spine_reachable(
    base: str,
    *,
    connect_timeout_s: float = DEFAULT_SPINE_CONNECT_TIMEOUT_S,
    bypass_circuit: bool = False,
) -> bool:
    """Fast 50ms loopback TCP connect probe with 30s negative-cache circuit breaker.

    Prevents Windows Winsock2's ~2,050ms TCP SYN retransmit stall on closed loopback ports.
    """
    hp = _parse_loopback_host_port(base)
    if hp is None:
        return False
    now = time.monotonic()
    if not bypass_circuit:
        with _SPINE_CIRCUIT_LOCK:
            until = _SPINE_CIRCUIT_UNTIL.get(base, 0.0)
            if until > now:
                _SPINE_CIRCUIT_STATS["circuit_skips"] += 1
                return False
    host, port = hp
    try:
        sock = socket.create_connection((host, port), timeout=max(0.01, float(connect_timeout_s)))
        try:
            sock.close()
        except Exception:
            pass
        with _SPINE_CIRCUIT_LOCK:
            _SPINE_CIRCUIT_UNTIL.pop(base, None)
            _SPINE_CIRCUIT_STATS["probes_ok"] += 1
        return True
    except OSError:
        with _SPINE_CIRCUIT_LOCK:
            _SPINE_CIRCUIT_STATS["probes_failed"] += 1
        _trip_spine_circuit(base)
        return False


def _loopback_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _spine_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    spine_url: str | None = None,
    timeout_s: float = 2.5,
    bypass_circuit: bool = False,
) -> dict[str, Any] | None:
    base = (spine_url or default_spine_url()).rstrip("/")
    if not (base.startswith("http://127.0.0.1:") or base.startswith("http://[::1]:")):
        return None
    if not bypass_circuit and _is_spine_route_unsupported(base, path):
        return None
    if not _probe_spine_reachable(base, bypass_circuit=bypass_circuit):
        return None
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with _loopback_opener().open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 405, 501):
            _mark_spine_route_unsupported(base, path)
        return None
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (ConnectionRefusedError, TimeoutError, OSError)):
            _trip_spine_circuit(base)
        return None
    except Exception:
        return None


def spine_status(spine_url: str | None = None, *, timeout_s: float = 0.6) -> dict[str, Any] | None:
    return _spine_request("GET", "/v1/spine/status", spine_url=spine_url, timeout_s=timeout_s, bypass_circuit=True)


def spine_savings(spine_url: str | None = None, *, timeout_s: float = 0.6) -> dict[str, Any] | None:
    return _spine_request("GET", "/v1/spine/savings", spine_url=spine_url, timeout_s=timeout_s)


def spine_batch(
    repo: str | Path,
    ops: list[dict[str, Any]],
    *,
    max_bytes: int = DEFAULT_DIGEST_BYTES,
    spine_url: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any] | None:
    return _spine_request(
        "POST",
        "/v1/spine/batch",
        {"repo": str(Path(repo).resolve()), "max_bytes": int(max_bytes), "ops": ops},
        spine_url=spine_url,
        timeout_s=timeout_s,
    )


def spine_exec_batch(
    jobs: list[dict[str, Any]],
    *,
    cwd: str | Path | None = None,
    fail_fast: bool = False,
    digest_budget: int = DEFAULT_DIGEST_BYTES,
    spine_url: str | None = None,
    timeout_s: float = 35.0,
) -> dict[str, Any] | None:
    """Delegate a topological DAG exec-batch to native Rust `chimera_spine` v3 if reachable."""
    return _spine_request(
        "POST",
        "/v1/spine/exec-batch",
        {
            "cwd": str(Path(cwd).resolve()) if cwd else "",
            "fail_fast": bool(fail_fast),
            "digest_budget": int(digest_budget),
            "jobs": jobs,
        },
        spine_url=spine_url,
        timeout_s=timeout_s,
    )


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                creationflags=_NO_WINDOW,
            )
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def _decode_bytes_smart(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16").replace("\r\n", "\n")
        except Exception:
            pass
    sample = raw[:4096]
    if b"\x00" in sample:
        return f"[binary output: {len(raw)} bytes]"
    try:
        return raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")


def exec_with_pipe_detach(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    stdin_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float = 15.0,
    pipe_detach_ms: int = DEFAULT_PIPE_DETACH_MS,
    max_bytes: int = 65536,
    prefer_spine: bool = True,
    spine_url: str | None = None,
    low_priority: bool = True,
) -> dict[str, Any]:
    """Execute direct argv (no PowerShell wrapper) with 150ms forced pipe-detach on exit."""
    clean_argv = [str(x) for x in argv if str(x)]
    if not clean_argv:
        return {"ok": False, "exit_code": -1, "error": "empty_cmd", "stdout": "", "stderr": ""}

    if prefer_spine and stdin_bytes is None and env is None:
        res = _spine_request(
            "POST",
            "/v1/spine/exec",
            {
                "cmd": clean_argv,
                "cwd": str(Path(cwd).resolve()) if cwd else "",
                "timeout_ms": int(max(100.0, timeout_s * 1000.0)),
                "pipe_detach_ms": int(max(20, pipe_detach_ms)),
                "max_bytes": int(max(1024, max_bytes)),
            },
            spine_url=spine_url,
            timeout_s=max(2.0, timeout_s + 2.0),
        )
        if isinstance(res, dict) and "exit_code" in res:
            return res

    t0 = time.perf_counter()
    popen_kwargs: dict[str, Any] = {
        "stdin": (subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "bufsize": 0,
        "cwd": str(cwd) if cwd else None,
    }
    if env is not None:
        popen_kwargs["env"] = env
    if os.name == "nt":
        popen_kwargs["creationflags"] = (_NO_WINDOW | _BELOW_NORMAL) if low_priority else _NO_WINDOW
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(clean_argv, **popen_kwargs)
    except OSError as exc:
        return {
            "ok": False,
            "engine": "python-pipe-detach-fallback",
            "exit_code": -1,
            "timed_out": False,
            "pipe_detached": False,
            "pipe_detach_ms": int(pipe_detach_ms),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "stdout": "",
            "stderr": "",
            "error": f"spawn_failed: {exc}",
        }

    if stdin_bytes is not None and proc.stdin is not None:
        def _feed_stdin(pipe: Any, payload: bytes) -> None:
            try:
                pipe.write(payload)
            except Exception:
                pass
            finally:
                try:
                    pipe.close()
                except Exception:
                    pass

        threading.Thread(target=_feed_stdin, args=(proc.stdin, stdin_bytes), daemon=True).start()

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    out_done = threading.Event()
    err_done = threading.Event()

    def _drain(pipe: Any, sink: list[bytes], done: threading.Event) -> None:
        total = 0
        try:
            while pipe is not None:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                if total < _MAX_CAPTURE_BYTES:
                    take = chunk[: _MAX_CAPTURE_BYTES - total]
                    sink.append(take)
                    total += len(take)
        except Exception:
            pass
        finally:
            done.set()

    threading.Thread(target=_drain, args=(proc.stdout, out_chunks, out_done), daemon=True).start()
    threading.Thread(target=_drain, args=(proc.stderr, err_chunks, err_done), daemon=True).start()

    timed_out = False
    try:
        exit_code = int(proc.wait(timeout=max(0.1, float(timeout_s))))
    except subprocess.TimeoutExpired:
        timed_out = True
        exit_code = -1
        _kill_process_tree(proc)

    detach_s = max(0.02, min(5.0, float(pipe_detach_ms) / 1000.0))
    pipe_detached = False
    if not out_done.wait(timeout=detach_s):
        pipe_detached = True
    if not err_done.wait(timeout=(0.01 if pipe_detached else detach_s)):
        pipe_detached = True

    stdout_txt = _decode_bytes_smart(b"".join(out_chunks))[:max_bytes]
    stderr_txt = _decode_bytes_smart(b"".join(err_chunks))[:8192]
    return {
        "ok": (not timed_out) and exit_code == 0,
        "engine": "python-pipe-detach-fallback",
        "exit_code": exit_code,
        "timed_out": timed_out,
        "pipe_detached": pipe_detached,
        "pipe_detach_ms": int(pipe_detach_ms),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "stdout": stdout_txt,
        "stderr": stderr_txt,
        "error": "timeout" if timed_out else "",
    }


def smart_digest_file(
    repo: str | Path,
    rel_path: str,
    *,
    max_bytes: int = DEFAULT_DIGEST_BYTES,
    prefer_spine: bool = True,
    spine_url: str | None = None,
) -> dict[str, Any]:
    """Condense a large source file or log into a <= 8.8 KB line-numbered structural map."""
    if prefer_spine:
        batch = spine_batch(
            repo,
            [{"op": "smart_digest", "path": rel_path, "max_bytes": int(max_bytes)}],
            max_bytes=int(max_bytes),
            spine_url=spine_url,
            timeout_s=2.0,
        )
        if isinstance(batch, dict) and batch.get("ok") and batch.get("results"):
            row = batch["results"][0]
            if isinstance(row, dict) and row.get("ok"):
                row.setdefault("engine", "chimera-micronucleus-rs")
                return row

    t0 = time.perf_counter()
    root = Path(repo).resolve()
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return {"ok": False, "error": "path_outside_repo"}
    if not target.is_file():
        return {"ok": False, "error": "file_not_found"}

    raw = target.read_bytes()[: 4 * 1024 * 1024]
    lines = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    total = len(lines)
    ext = target.suffix.lstrip(".").lower()
    is_log = ext in ("log", "txt", "out", "err", "jsonl")
    cap = max(1024, min(32768, int(max_bytes)))
    out_parts: list[str] = []
    used = 0
    matched = 0
    truncated = False

    for idx, line in enumerate(lines):
        trimmed = line.lstrip()
        if not trimmed:
            continue
        if is_log:
            low = trimmed.lower()
            keep = idx < 5 or idx + 15 >= total or any(sig in low for sig in _LOG_SIGNALS)
        else:
            keep = trimmed.startswith(_STRUCTURAL_PREFIXES)
        if keep:
            matched += 1
            entry = f"L{idx + 1}: {trimmed[:160]}\n"
            if used + len(entry) > cap:
                truncated = True
                break
            out_parts.append(entry)
            used += len(entry)

    if matched == 0 and total > 0:
        for idx in range(min(40, total)):
            entry = f"L{idx + 1}: {lines[idx][:160]}\n"
            if used + len(entry) > cap:
                truncated = True
                break
            out_parts.append(entry)
            used += len(entry)

    content = "".join(out_parts)
    return {
        "ok": True,
        "engine": "python-smart-digest-fallback",
        "path": rel_path,
        "total_lines": total,
        "matched_lines": matched,
        "digest_bytes": len(content.encode("utf-8")),
        "truncated": truncated,
        "content": content,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
