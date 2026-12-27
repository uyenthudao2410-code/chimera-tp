"""Guard relay maintenance and stream traffic across explicit slot changes.

Admission, runtime writers and the process lifetime must agree before restart.
Only reads may fail over automatically. A lost acknowledgement of a write
leaves its outcome unknown and requires reconciliation by the request owner.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# 1. CHIMERA-SWARM-MAINTENANCE-LOCK (Zero-Friendly-Fire Deploy Gate)
# ---------------------------------------------------------------------------

class SwarmMaintenanceLock:
    """Prevents one agent/deploy script from killing a shared relay while another agent streams."""

    def __init__(
        self,
        *,
        tquota_admin_base: str = "http://127.0.0.1:12504",
        workspace: Any | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.tquota_admin_base = str(tquota_admin_base or "http://127.0.0.1:12504").rstrip("/")
        self._workspace = workspace
        self._active_leases: dict[str, dict[str, Any]] = {}
        self._blue_green_required = False
        self._blocked_restarts = 0
        self._safe_grants = 0

    @staticmethod
    def _inspect(data: dict[str, Any]) -> dict[str, Any]:
        """Zero is an observation. Only a sealed lifetime acknowledges shutdown."""
        if not isinstance(data, dict) or data.get("service") != "tquota":
            raise ValueError("unexpected service")

        def section(key: str) -> dict[str, Any]:
            value = data.get(key, {})
            if not isinstance(value, dict):
                raise ValueError("malformed section")
            return value

        def counter(group: dict[str, Any], key: str) -> int | None:
            if key not in group:
                return None
            value = group[key]
            if type(value) is not int or value < 0:
                raise ValueError("malformed counter")
            return value

        admission = section("admission")
        offline = section("offline")
        seen = [
            counter(admission, "active"),
            counter(section("liveRequests"), "active"),
            counter(data, "activeRequests"),
            counter(data, "activeStreams"),
            counter(section("toolGenerationGuard"), "activeGenerations"),
        ]
        active = max((v for v in seen if v is not None), default=None)
        detached = max(counter(section("detachedVault"), "activeDetached") or 0,
                       counter(data, "activeDetached") or 0)
        queued = counter(admission, "queued") or 0
        pending = counter(offline, "pending")
        failures = counter(offline, "cleanupFailures")
        pid = counter(data, "pid")
        boot = data.get("bootId")
        known = bool(pid and isinstance(boot, str) and boot.strip() and
                     seen[0] is not None and pending is not None and data.get("ok") is True)
        identity = offline.get("identity")
        busy = bool(active or detached or queued or pending)
        sealed = bool(
            known and not busy and admission.get("paused") is True and
            offline.get("phase") == "sealed" and offline.get("quiesced") is True and
            offline.get("offlineRequested") is True and not offline.get("errorCode") and
            failures == 0 and isinstance(identity, dict) and
            identity.get("pid") == pid and identity.get("bootId") == boot and
            identity.get("service") == data["service"] and identity.get("scope") == "daemon-writers"
        )
        return {
            "reachable": True, "known": known, "pid": pid, "boot_id": boot,
            "active_streams": active, "active_detached": detached, "pending": pending,
            "queued": queued, "busy": busy or not known, "sealed": sealed,
            "state": "busy" if busy else "unknown" if not known else "sealed" if sealed else "open",
        }

    def probe_active_streams(self, *, admin_base: str | None = None, timeout: float = 0.65) -> dict[str, Any]:
        base = str(admin_base or self.tquota_admin_base).rstrip("/")
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"{base}/healthz", timeout=timeout) as response:
                if response.geturl() != f"{base}/healthz" or response.status != 200:
                    raise ValueError("unexpected health source")
                payload = response.read(524_289)
                if len(payload) > 524_288:
                    raise ValueError("oversize health response")
                return self._inspect(json.loads(payload))
        except Exception as exc:
            return {
                "reachable": False, "known": False, "sealed": False, "pid": None, "boot_id": None,
                "active_streams": None, "active_detached": None, "busy": True,
                "state": "unknown", "error": type(exc).__name__,
            }

    def check(self, *, service: str = "tquota", admin_base: str | None = None,
              override_active_streams: int | None = None) -> dict[str, Any]:
        stable = False
        if override_active_streams is not None:
            # Diagnostic inputs can exercise the busy path, never authorize a kill.
            active = override_active_streams if type(override_active_streams) is int else None
            probe = {
                "reachable": False, "known": False, "pid": None, "boot_id": None,
                "active_streams": active, "active_detached": None, "sealed": False,
                "busy": active != 0, "state": "busy" if active and active > 0 else "simulation",
            }
        else:
            probe = self.probe_active_streams(admin_base=admin_base)
            if probe["sealed"] and service == "tquota":
                again = self.probe_active_streams(admin_base=admin_base)
                stable = again["sealed"] and all(probe[k] == again[k] for k in ("pid", "boot_id"))
                probe = again
                if not stable:
                    probe["state"] = "generation_changed"

        now = time.time()
        with self._lock:
            for k in list(self._active_leases.keys()):
                if float(self._active_leases[k].get("expires_at") or 0) <= now:
                    self._active_leases.pop(k, None)
            force_kill_safe = stable and not self._active_leases and not self._blue_green_required
            if not force_kill_safe:
                self._blocked_restarts += 1
            else:
                self._safe_grants += 1
            action = (
                "allow_idle_restart"
                if force_kill_safe
                else "use_blue_green_hotswap" if self._blue_green_required or probe["state"] == "busy"
                else "verify_health" if not probe["known"] or not probe.get("reachable")
                else "request_graceful_drain"
            )
            res = {
                "ok": True,
                "service": service,
                "force_kill_allowed": force_kill_safe,
                "recommended_strategy": action,
                "blue_green_required": self._blue_green_required,
                "probe": probe,
                "active_maintenance_locks": len(self._active_leases),
                "blocked_restarts_total": self._blocked_restarts,
                "safe_grants_total": self._safe_grants,
            }

        if not force_kill_safe and self._workspace is not None:
            try:
                self._workspace.publish(
                    kind="deploy_gate",
                    summary=f"Zero-Friendly-Fire Gate blocked force-restart of {service}: active_streams={probe['active_streams']} -> {action}",
                    source="maintenance_lock",
                    salience=0.85,
                    ttl_s=300.0,
                    item_id=f"deploy_gate:{service}",
                )
            except Exception:
                pass
        return res

    def wait_until_idle(
        self,
        *,
        service: str = "tquota",
        timeout_s: float = 20.0,
        poll_interval_s: float = 0.5,
        admin_base: str | None = None,
    ) -> dict[str, Any]:
        """Politely wait for active streams to reach 0 before a clean maintenance cutover."""
        t0 = time.monotonic()
        deadline = t0 + max(0.5, float(timeout_s))
        last_probe: dict[str, Any] = {}
        while time.monotonic() < deadline:
            last_probe = self.probe_active_streams(admin_base=admin_base)
            if last_probe["known"] and not last_probe["busy"]:
                return {
                    "ok": True,
                    "idle_reached": True,
                    "waited_ms": round((time.monotonic() - t0) * 1000.0, 1),
                    "probe": last_probe,
                }
            time.sleep(max(0.1, float(poll_interval_s)))
        return {
            "ok": False,
            "idle_reached": False,
            "waited_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "recommended_strategy": "use_blue_green_hotswap",
            "probe": last_probe,
        }

    def set_blue_green_required(self, required: bool = True) -> None:
        with self._lock:
            self._blue_green_required = bool(required)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "blue_green_required": self._blue_green_required,
                "active_locks": len(self._active_leases),
                "blocked_restarts_total": self._blocked_restarts,
                "safe_grants_total": self._safe_grants,
            }


# ---------------------------------------------------------------------------
# 2. CHIMERA-IMMORTAL-SOCKET + STREAM-RESURRECTOR (Blue-Green + Phoenix Proxy)
# ---------------------------------------------------------------------------

class ImmortalSocketShield:
    """Route new traffic by slot, preserving ownership of in-flight requests."""

    def __init__(
        self,
        *,
        bind_host: str = "127.0.0.1",
        bind_port: int = 0,
        blue_url: str = "http://127.0.0.1:12510",
        green_url: str = "http://127.0.0.1:12511",
        failover_url: str | None = None,
        upstream_idle_s: float = 480.0,
    ) -> None:
        # Only event streams get the longer read budget. This is an
        # inactivity window per read, not an extension of a caller deadline.
        if (isinstance(upstream_idle_s, bool) or
                not isinstance(upstream_idle_s, (float, int)) or
                not 0.05 <= upstream_idle_s <= 3600):
            raise ValueError("SSE idle timeout must be 0.05..3600 seconds")
        self.upstream_idle_s = float(upstream_idle_s)
        self.bind_host = bind_host
        self.bind_port = int(bind_port)
        self._lock = threading.Lock()
        self._slots: dict[str, str] = {"blue": blue_url.rstrip("/"), "green": green_url.rstrip("/")}
        self._active_slot = "blue"
        self._failover_url = failover_url.rstrip("/") if failover_url else None
        self._inflight_by_slot: dict[str, int] = {"blue": 0, "green": 0, "failover": 0}
        self._flips = 0
        self._requests_proxied = 0
        self._failover_hits = 0
        self._uncertain_dispatches = 0
        self._drain_preserved_streams = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def listen_url(self) -> str:
        if self._server is None:
            return f"http://{self.bind_host}:{self.bind_port}"
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def configure_slot(self, slot: str, url: str) -> None:
        with self._lock:
            if slot == "failover":
                self._failover_url = url.rstrip("/") if url else None
            else:
                self._slots[slot] = url.rstrip("/")
                self._inflight_by_slot.setdefault(slot, 0)

    def flip_active(self, target_slot: str, *, verify_health: bool = False, health_path: str = "/healthz") -> dict[str, Any]:
        """Atomically redirect new requests while existing streams drain."""
        t0 = time.perf_counter()
        with self._lock:
            target_url = self._slots.get(target_slot)
            prev_slot = self._active_slot
        if not target_url:
            return {"ok": False, "error": f"unknown_slot:{target_slot}"}
        if verify_health:
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"{target_url}{health_path}", timeout=1.5) as r:
                    if r.status != 200:
                        return {"ok": False, "error": f"unhealthy_status:{r.status}"}
            except Exception as exc:
                return {"ok": False, "error": f"health_check_failed:{exc}"}
        with self._lock:
            if self._slots.get(target_slot) != target_url or self._active_slot != prev_slot:
                return {"ok": False, "error": "slot_changed_during_probe"}
            draining = int(self._inflight_by_slot.get(prev_slot, 0))
            self._active_slot = target_slot
            self._flips += 1
            if draining > 0:
                self._drain_preserved_streams += draining
        return {
            "ok": True,
            "previous_slot": prev_slot,
            "active_slot": target_slot,
            "draining_on_previous": draining,
            "flip_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def start(self) -> str:
        shield = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _error(self, status: int, code: str, slot: str | None = None) -> None:
                body = json.dumps({"error": code, "retryable": status == 503}).encode("utf-8")
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                if slot:
                    self.send_header("X-Chimera-Shield-Slot", slot)
                self.end_headers()
                self.wfile.write(body)
                if slot is None:
                    self._finish_rejection()

            def _finish_rejection(self) -> None:
                # Windows can reset a socket closed with unread request bytes.
                # Finish the response first. Discard at most 64 KiB for 100 ms,
                # even if the peer sends forever. Do not parse or forward it.
                try:
                    self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_WR)
                    deadline = time.monotonic() + 0.100
                    budget = 65_536
                    while budget > 0:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self.connection.settimeout(remaining)
                        data = self.rfile.read1(min(budget, 8_192))
                        if not data:
                            break
                        budget -= len(data)
                except OSError:
                    # The peer may close immediately after receiving the error.
                    pass

            def _relay(self, response: http.client.HTTPResponse, slot: str) -> None:
                # read1 delivers available bytes, even a partial event. Preserve
                # truncation signals instead of turning an interrupted reply into EOF.
                self.close_connection = True
                ctype = response.getheader("Content-Type") or "application/octet-stream"
                self.send_response(response.status)
                self.send_header("X-Chimera-Shield-Slot", slot)
                self.send_header("Content-Type", ctype)
                self.send_header("Connection", "close")
                if "text/event-stream" in ctype.lower():
                    self.send_header("Cache-Control", "no-cache")
                for name in ("Content-Encoding", "Retry-After", "X-Request-Id"):
                    if response.getheader(name):
                        self.send_header(name, response.getheader(name))
                if response.status in (204, 304):
                    self.end_headers()
                    return
                chunks = response.length is None
                if chunks:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.send_header("Content-Length", str(response.length))
                self.end_headers()
                while True:
                    data = response.read1(16_384)
                    if not data:
                        break
                    if chunks:
                        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
                    else:
                        self.wfile.write(data)
                    self.wfile.flush()
                if chunks:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()

            def _proxy(self) -> None:
                # Reject unsupported request framing before a partial dispatch.
                lengths = self.headers.get_all("Content-Length", [])
                if "Transfer-Encoding" in self.headers or len(lengths) > 1:
                    return self._error(400, "unsupported_request_framing")
                raw = lengths[0] if lengths else "0"
                if not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
                    return self._error(400, "invalid_content_length")
                size = int(raw)
                if size > 64 * 1024 * 1024:
                    return self._error(413, "request_too_large")
                body = self.rfile.read(size) if size else b""
                if len(body) != size:
                    return self._error(400, "incomplete_request")

                with shield._lock:
                    slot = shield._active_slot
                    target = shield._slots[slot]
                    fallback = shield._failover_url
                    shield._inflight_by_slot[slot] += 1
                    shield._requests_proxied += 1
                try:
                    try:
                        forwarded = shield._forward_once(target, self.command, self.path, self.headers, body)
                    except (OSError, http.client.HTTPException, ValueError):
                        # The primary may already have accepted a write. An ACK
                        # lost on the wire must never trigger a second dispatch.
                        if self.command != "GET" or size:
                            with shield._lock:
                                shield._uncertain_dispatches += 1
                            return self._error(409, "relay_dispatch_uncertain", slot)
                        if not fallback or any(k in self.headers for k in (
                            "Authorization", "Cookie", "X-Api-Key", "X-Tqouta-Admin-Token", "X-Tquota-Admin-Token"
                        )):
                            return self._error(503, "relay_read_unavailable", slot)
                        with shield._lock:
                            shield._inflight_by_slot[slot] -= 1
                            slot = "failover"
                            shield._inflight_by_slot[slot] += 1
                            shield._failover_hits += 1
                        try:
                            forwarded = shield._forward_once(fallback, self.command, self.path, self.headers, body)
                        except (OSError, http.client.HTTPException, ValueError):
                            return self._error(503, "relay_read_unavailable", slot)

                    connection, response = forwarded
                    try:
                        self._relay(response, slot)
                    except (OSError, http.client.HTTPException):
                        # Headers may already have reached the caller. Never splice
                        # a second response into this connection.
                        self.close_connection = True
                    finally:
                        response.close()
                        connection.close()
                finally:
                    with shield._lock:
                        shield._inflight_by_slot[slot] -= 1

            def do_GET(self) -> None:
                self._proxy()

            def do_POST(self) -> None:
                self._proxy()

            def do_PUT(self) -> None:
                self._proxy()

            def do_DELETE(self) -> None:
                self._proxy()

        srv = ThreadingHTTPServer((self.bind_host, self.bind_port), _Handler)
        srv.daemon_threads = True
        self._server = srv
        t = threading.Thread(target=srv.serve_forever, name="chimera-immortal-shield", daemon=True)
        self._thread = t
        t.start()
        return self.listen_url

    def _forward_once(
        self,
        base_url: str,
        method: str,
        req_path: str,
        headers: Any,
        body: bytes,
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        parsed = urllib.parse.urlsplit(base_url)
        conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=30.0)
        fwd_headers = {}
        event_stream = False
        for k, v in headers.items():
            kl = k.lower()
            if kl == "accept":
                event_stream = any(
                    value.partition(";")[0].strip().lower() == "text/event-stream"
                    for value in v.split(",")
                )
            if kl in ("host", "connection", "transfer-encoding"):
                continue
            fwd_headers[k] = v
        fwd_headers["Connection"] = "close"
        try:
            conn.request(method, req_path, body=body if body else None, headers=fwd_headers)
            # Keep connect and upload bounded to the normal 30 seconds.
            # getresponse() detaches conn.sock when the peer will close,
            # so capture the socket before reading the response headers.
            sock = conn.sock
            if sock is not None and event_stream:
                sock.settimeout(self.upstream_idle_s)
            response = conn.getresponse()
            try:
                media = (response.getheader("Content-Type") or "").partition(";")[0]
                actual_stream = media.strip().lower() == "text/event-stream"
                if sock is not None and response.length != 0 and actual_stream != event_stream:
                    sock.settimeout(self.upstream_idle_s if actual_stream else 30.0)
                return conn, response
            except Exception:
                response.close()
                raise
        except Exception:
            conn.close()
            raise

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "running": self._server is not None,
                "listen_url": self.listen_url if self._server is not None else None,
                "active_slot": self._active_slot,
                "slots": dict(self._slots),
                "failover_url": self._failover_url,
                "inflight_by_slot": dict(self._inflight_by_slot),
                "flips_total": self._flips,
                "requests_proxied": self._requests_proxied,
                "event_stream_idle_s": self.upstream_idle_s,
                "failover_hits": self._failover_hits,
                "uncertain_dispatches": self._uncertain_dispatches,
                "drain_preserved_streams": self._drain_preserved_streams,
            }

    def close(self) -> None:
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 3. CHIMERA-CROSS-THREAD-PANOPTICON (3-DB Passive WAL Forensic Watcher)
# ---------------------------------------------------------------------------

class CrossThreadPanopticon:
    """Passive < 2 ms read-only WAL scanner across Tquota usage SQLite + Codex logs SQLite."""

    def __init__(
        self,
        *,
        usage_db_path: Path | None = None,
        codex_db_path: Path | None = None,
    ) -> None:
        default_usage = (
            Path("E:/DEV/Chung/.ch-relay/local-relay/data/local-usage.sqlite")
            if os.name == "nt"
            else (Path.home() / "DEV/Tqouta/local-relay/data/local-usage.sqlite")
        )
        default_codex = Path.home() / ".codex/logs_2.sqlite"
        self.usage_db_path = usage_db_path or default_usage
        self.codex_db_path = codex_db_path or default_codex
        self._history: deque[dict[str, Any]] = deque(maxlen=16)

    def scan(self, *, window_s: float = 3600.0) -> dict[str, Any]:
        t0 = time.perf_counter()
        now_s = time.time()
        cutoff_ms = int((now_s - window_s) * 1000)
        cutoff_s = int(now_s - window_s)

        steer_503_blocks = 0
        http_499_aborts = 0
        distinct_pids: set[int] = set()
        usage_rows_scanned = 0

        if self.usage_db_path.is_file():
            try:
                con = sqlite3.connect(f"file:{self.usage_db_path}?mode=ro", uri=True, timeout=0.35)
                try:
                    rows = con.execute(
                        "SELECT payload FROM usage WHERE ts >= ? ORDER BY id DESC LIMIT 400",
                        (cutoff_ms,),
                    ).fetchall()
                    usage_rows_scanned = len(rows)
                    for (raw,) in rows:
                        if not raw:
                            continue
                        s = str(raw)
                        if "tool_generation_timeout_retry_blocked" in s:
                            steer_503_blocks += 1
                        if '"status":499' in s or '"status": 499' in s:
                            http_499_aborts += 1
                        # Fast PID extraction without full json.loads on every row
                        idx = s.find('"pid":')
                        if idx >= 0:
                            chunk = s[idx + 6 : idx + 18].strip()
                            digits = ""
                            for ch in chunk:
                                if ch.isdigit():
                                    digits += ch
                                else:
                                    break
                            if digits:
                                distinct_pids.add(int(digits))
                finally:
                    con.close()
            except Exception:
                pass

        codex_retries = 0
        codex_connect_drops = 0
        if self.codex_db_path.is_file():
            try:
                con2 = sqlite3.connect(f"file:{self.codex_db_path}?mode=ro", uri=True, timeout=0.35)
                try:
                    rows2 = con2.execute(
                        "SELECT target, feedback_log_body FROM logs WHERE ts >= ? AND "
                        "(target LIKE '%responses_retry%' OR feedback_log_body LIKE '%is_connect=true%') "
                        "ORDER BY id DESC LIMIT 200",
                        (cutoff_s,),
                    ).fetchall()
                    for tgt, body in rows2:
                        if tgt and "responses_retry" in str(tgt):
                            codex_retries += 1
                        if body and "is_connect=true" in str(body):
                            codex_connect_drops += 1
                finally:
                    con2.close()
            except Exception:
                pass

        pid_churn = max(0, len(distinct_pids) - 1)
        alerts: list[str] = []
        if steer_503_blocks >= 3:
            alerts.append(f"STEER_LOCK_STORM:503_blocks={steer_503_blocks}")
        if pid_churn >= 2 or codex_connect_drops >= 1:
            alerts.append(f"FRIENDLY_FIRE_PID_CHURN:pids={len(distinct_pids)},connect_drops={codex_connect_drops}")

        res = {
            "ok": True,
            "window_s": window_s,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "usage_rows_scanned": usage_rows_scanned,
            "steer_503_blocks": steer_503_blocks,
            "http_499_aborts": http_499_aborts,
            "distinct_tquota_pids": len(distinct_pids),
            "pid_churn": pid_churn,
            "codex_retries": codex_retries,
            "codex_connect_drops": codex_connect_drops,
            "alerts": alerts,
            "blue_green_recommended": bool(alerts),
        }
        self._history.append(res)
        return res
