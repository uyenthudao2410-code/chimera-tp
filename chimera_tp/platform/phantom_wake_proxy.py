"""CHIMERA Zero-Click Phantom-Wake L4 TCP Shadow Proxy.

Sits on the 24/7 LAN hub (e.g. ``svhome`` bound to its Tailscale IP) and exposes
shadow TCP ports for a sleeping workstation on the same L2 LAN (e.g. ``DaoChienThang``):

- ``100.116.112.22:2222``  -> ``DaoChienThang:22``   (Zero-Click SSH)
- ``100.116.112.22:33890`` -> ``DaoChienThang:3389`` (Zero-Click RDP)
- ``100.116.112.22:9788``  -> ``DaoChienThang:9780`` (Zero-Click CHIMERA API/MCP)

On incoming TCP connection:
1. Fast-path: attempts a sub-second direct TCP connect to the target peer's LAN IP
   (fallback Tailscale IP). If already awake, splices sockets immediately (<1 ms).
2. Cold-wake path: holds the client TCP socket open, fires coalesced Wake-on-LAN
   bursts via :class:`MyceliumMeshEngine`, polls the actual target TCP port every
   ``350 ms`` (so SYSTEM services like OpenSSH/RDP work even from S5 lock screen),
   and splices the held connection straight through the moment the port opens.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import selectors
import signal
import socket
import threading
import time
from typing import Any, Callable

from .mycelium_mesh import MyceliumMeshEngine, get_mycelium_mesh


@dataclass(frozen=True)
class PhantomRoute:
    name: str
    listen_host: str
    listen_port: int
    peer_name: str
    target_port: int
    target_host: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "listen": f"{self.listen_host}:{self.listen_port}",
            "peer_name": self.peer_name,
            "target_port": int(self.target_port),
            "target_host": self.target_host,
        }


def parse_route_spec(spec: str) -> PhantomRoute:
    """Parse ``[name:]listen_host:listen_port->peer_name[:target_host]:target_port``."""
    raw = str(spec or "").strip()
    if "->" not in raw:
        raise ValueError(f"invalid_route_spec_missing_arrow:{raw!r}")
    left, right = raw.split("->", 1)
    left_parts = left.strip().rsplit(":", 2)
    if len(left_parts) == 3:
        name, lhost, lport_s = left_parts
    elif len(left_parts) == 2:
        lhost, lport_s = left_parts
        name = f"route_{lport_s}"
    else:
        raise ValueError(f"invalid_route_listen_part:{left!r}")

    right_parts = right.strip().split(":")
    if len(right_parts) == 2:
        peer_name, tport_s = right_parts
        target_host = ""
    elif len(right_parts) == 3:
        peer_name, target_host, tport_s = right_parts
    else:
        raise ValueError(f"invalid_route_target_part:{right!r}")

    lport = int(lport_s)
    tport = int(tport_s)
    if not (0 <= lport <= 65535) or not (1 <= tport <= 65535):
        raise ValueError(f"invalid_route_ports:{lport}:{tport}")
    return PhantomRoute(
        name=name.strip() or f"route_{lport}",
        listen_host=lhost.strip() or "127.0.0.1",
        listen_port=lport,
        peer_name=peer_name.strip(),
        target_port=tport,
        target_host=target_host.strip(),
    )


def _set_tcp_nodelay(sock: socket.socket) -> None:
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass


def _try_connect_any(hosts: list[str], port: int, timeout_s: float) -> socket.socket | None:
    for host in hosts:
        h = str(host or "").strip()
        if not h:
            continue
        sock: socket.socket | None = None
        try:
            sock = socket.create_connection((h, int(port)), timeout=float(timeout_s))
            _set_tcp_nodelay(sock)
            return sock
        except OSError:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return None


def _splice_sockets(
    client_sock: socket.socket,
    upstream_sock: socket.socket,
    *,
    stop_event: threading.Event,
    idle_timeout_s: float = 3600.0,
    buf_size: int = 65536,
) -> tuple[int, int]:
    """Bidirectional zero-busy-wait TCP tunnel with clean half-close propagation."""
    sel = selectors.DefaultSelector()
    bytes_up = 0
    bytes_down = 0
    last_activity = time.monotonic()
    client_eof = False
    upstream_eof = False
    try:
        client_sock.setblocking(False)
        upstream_sock.setblocking(False)
        sel.register(client_sock, selectors.EVENT_READ, data="c2u")
        sel.register(upstream_sock, selectors.EVENT_READ, data="u2c")

        while not stop_event.is_set() and not (client_eof and upstream_eof):
            events = sel.select(timeout=0.5)
            if not events:
                if (time.monotonic() - last_activity) >= idle_timeout_s:
                    break
                continue
            for key, _ in events:
                direction = key.data
                src = client_sock if direction == "c2u" else upstream_sock
                dst = upstream_sock if direction == "c2u" else client_sock
                try:
                    chunk = src.recv(buf_size)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""

                if not chunk:
                    try:
                        sel.unregister(src)
                    except Exception:
                        pass
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    if direction == "c2u":
                        client_eof = True
                    else:
                        upstream_eof = True
                    continue

                last_activity = time.monotonic()
                dst.setblocking(True)
                try:
                    dst.settimeout(30.0)
                    dst.sendall(chunk)
                except OSError:
                    return bytes_up, bytes_down
                finally:
                    try:
                        dst.setblocking(False)
                    except OSError:
                        pass
                if direction == "c2u":
                    bytes_up += len(chunk)
                else:
                    bytes_down += len(chunk)
    finally:
        try:
            sel.close()
        except Exception:
            pass
    return bytes_up, bytes_down


class PhantomWakeProxy:
    """Multi-port L4 TCP Hold-and-Wake shadow proxy backed by MyceliumMeshEngine."""

    def __init__(
        self,
        routes: list[PhantomRoute],
        *,
        mesh: MyceliumMeshEngine | None = None,
        fast_connect_timeout_s: float = 0.45,
        wake_timeout_s: float = 45.0,
        poll_interval_s: float = 0.35,
        rewake_interval_s: float = 6.0,
        wake_cooldown_s: float = 3.5,
        idle_timeout_s: float = 3600.0,
        max_active_tunnels: int = 64,
        status_path: Path | None = None,
        wake_fn: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.routes = list(routes)
        self.mesh = mesh or get_mycelium_mesh()
        self.fast_connect_timeout_s = max(0.05, float(fast_connect_timeout_s))
        self.wake_timeout_s = max(1.0, float(wake_timeout_s))
        self.poll_interval_s = max(0.05, float(poll_interval_s))
        self.rewake_interval_s = max(1.0, float(rewake_interval_s))
        self.wake_cooldown_s = max(0.5, float(wake_cooldown_s))
        self.idle_timeout_s = max(5.0, float(idle_timeout_s))
        self.max_active_tunnels = max(1, int(max_active_tunnels))
        self.status_path = (
            Path(status_path)
            if status_path is not None
            else (self.mesh.chimera_dir / "phantom_wake_proxy.json")
        )
        self._wake_fn = wake_fn

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._listeners: list[tuple[PhantomRoute, socket.socket]] = []
        self._accept_threads: list[threading.Thread] = []
        self._last_wake_ts: dict[str, float] = {}
        self._bound_ports: dict[str, int] = {}
        self._stats: dict[str, Any] = {
            "started_at": 0.0,
            "pid": os.getpid(),
            "connections_total": 0,
            "fast_path_hits": 0,
            "cold_wake_hits": 0,
            "wake_bursts_fired": 0,
            "wake_failures": 0,
            "active_tunnels": 0,
            "bytes_up": 0,
            "bytes_down": 0,
            "last_wake_peer": "",
            "last_wake_elapsed_s": 0.0,
        }

    def _resolve_target_hosts(self, route: PhantomRoute) -> list[str]:
        hosts: list[str] = []
        if route.target_host:
            hosts.append(route.target_host)
        peer_cfg: dict[str, Any] = {}
        try:
            st = self.mesh.status()
            for p in st.get("peers") or []:
                if str(p.get("name") or "").lower() == route.peer_name.lower():
                    peer_cfg = p
                    break
        except Exception:
            peer_cfg = {}
        for key in ("lan_ip", "tailscale_ip"):
            val = str(peer_cfg.get(key) or "").strip()
            if val and val not in hosts:
                hosts.append(val)
        return hosts

    def _fire_wol_coalesced(self, peer_name: str) -> dict[str, Any]:
        key = peer_name.lower()
        now = time.monotonic()
        with self._lock:
            prev = self._last_wake_ts.get(key, 0.0)
            if (now - prev) < self.wake_cooldown_s:
                return {"ok": True, "coalesced": True}
            self._last_wake_ts[key] = now
            self._stats["wake_bursts_fired"] += 1
        if self._wake_fn is not None:
            return dict(self._wake_fn(peer_name) or {"ok": True})
        return self.mesh.wake_peer(
            name=peer_name,
            burst_count=3,
            verify_alive=False,
            relay_via_hub=False,
        )

    def _connect_with_hold_and_wake(self, route: PhantomRoute) -> tuple[socket.socket | None, bool, float]:
        hosts = self._resolve_target_hosts(route)
        if not hosts:
            return None, False, 0.0

        # 1) Fast-path when peer is already awake
        upstream = _try_connect_any(hosts, route.target_port, self.fast_connect_timeout_s)
        if upstream is not None:
            return upstream, False, 0.0

        # 2) Cold-wake path: hold client socket, dispatch coalesced WoL, poll target TCP port
        t0 = time.monotonic()
        deadline = t0 + self.wake_timeout_s
        self._fire_wol_coalesced(route.peer_name)
        last_burst = t0

        while not self._stop_event.is_set() and time.monotonic() < deadline:
            now = time.monotonic()
            if (now - last_burst) >= self.rewake_interval_s:
                self._fire_wol_coalesced(route.peer_name)
                last_burst = now
            hosts = self._resolve_target_hosts(route) or hosts
            upstream = _try_connect_any(hosts, route.target_port, min(0.8, self.fast_connect_timeout_s * 1.5))
            if upstream is not None:
                return upstream, True, round(time.monotonic() - t0, 3)
            self._stop_event.wait(self.poll_interval_s)

        return None, True, round(time.monotonic() - t0, 3)

    def _handle_client(self, route: PhantomRoute, client_sock: socket.socket) -> None:
        _set_tcp_nodelay(client_sock)
        upstream: socket.socket | None = None
        tunnel_counted = False
        try:
            with self._lock:
                if self._stats["active_tunnels"] >= self.max_active_tunnels:
                    return
                self._stats["connections_total"] += 1
                self._stats["active_tunnels"] += 1
                tunnel_counted = True

            upstream, woke, elapsed = self._connect_with_hold_and_wake(route)
            if upstream is None:
                with self._lock:
                    self._stats["wake_failures"] += 1
                self._write_status()
                return

            with self._lock:
                if woke:
                    self._stats["cold_wake_hits"] += 1
                    self._stats["last_wake_peer"] = route.peer_name
                    self._stats["last_wake_elapsed_s"] = elapsed
                else:
                    self._stats["fast_path_hits"] += 1
            if woke:
                self._write_status()

            up_b, down_b = _splice_sockets(
                client_sock,
                upstream,
                stop_event=self._stop_event,
                idle_timeout_s=self.idle_timeout_s,
            )
            with self._lock:
                self._stats["bytes_up"] += up_b
                self._stats["bytes_down"] += down_b
        finally:
            if tunnel_counted:
                with self._lock:
                    self._stats["active_tunnels"] = max(0, self._stats["active_tunnels"] - 1)
            for s in (upstream, client_sock):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def _accept_loop(self, route: PhantomRoute, srv: socket.socket) -> None:
        while not self._stop_event.is_set():
            try:
                client_sock, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=self._handle_client,
                args=(route, client_sock),
                name=f"phantom-wake-{route.name}",
                daemon=True,
            )
            t.start()

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            bound = dict(self._bound_ports)
        return {
            "ok": True,
            "schema": "chimera.phantom_wake_proxy.v1",
            "running": not self._stop_event.is_set() and bool(self._listeners),
            "routes": [
                {
                    **r.to_dict(),
                    "bound_port": bound.get(r.name, r.listen_port),
                }
                for r in self.routes
            ],
            "stats": st,
            "updated_at": round(time.time(), 3),
        }

    def _write_status(self) -> None:
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.status_path.with_name(f".{self.status_path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.status(), indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.status_path)
        except OSError:
            pass

    def start(self) -> "PhantomWakeProxy":
        self._stop_event.clear()
        with self._lock:
            self._stats["started_at"] = round(time.time(), 3)
            self._stats["pid"] = os.getpid()

        started: list[tuple[PhantomRoute, socket.socket]] = []
        try:
            for route in self.routes:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.settimeout(0.5)
                srv.bind((route.listen_host, int(route.listen_port)))
                srv.listen(32)
                actual_port = int(srv.getsockname()[1])
                with self._lock:
                    self._bound_ports[route.name] = actual_port
                started.append((route, srv))
        except Exception:
            for _, s in started:
                try:
                    s.close()
                except OSError:
                    pass
            raise

        self._listeners = started
        self._accept_threads = []
        for route, srv in self._listeners:
            th = threading.Thread(
                target=self._accept_loop,
                args=(route, srv),
                name=f"phantom-accept-{route.name}",
                daemon=True,
            )
            th.start()
            self._accept_threads.append(th)
        self._write_status()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        for _, srv in list(self._listeners):
            try:
                srv.close()
            except OSError:
                pass
        for th in list(self._accept_threads):
            th.join(timeout=1.5)
        self._listeners.clear()
        self._accept_threads.clear()
        self._write_status()

    def serve_forever(self) -> int:
        self.start()

        def _sig_handler(_signum: int, _frame: Any) -> None:
            self._stop_event.set()

        for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
            if sig is not None:
                try:
                    signal.signal(sig, _sig_handler)
                except Exception:
                    pass

        last_flush = time.monotonic()
        try:
            while not self._stop_event.is_set():
                self._stop_event.wait(1.0)
                if (time.monotonic() - last_flush) >= 30.0:
                    self._write_status()
                    last_flush = time.monotonic()
        finally:
            self.stop()
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chimera-phantom-wake",
        description="CHIMERA Zero-Click Hold-and-Wake L4 TCP Shadow Proxy",
    )
    parser.add_argument(
        "--route",
        action="append",
        required=True,
        help="Route spec: [name:]listen_host:listen_port->peer_name[:target_host]:target_port",
    )
    parser.add_argument("--wake-timeout", type=float, default=45.0)
    parser.add_argument("--fast-timeout", type=float, default=0.45)
    parser.add_argument("--poll-interval", type=float, default=0.35)
    parser.add_argument("--idle-timeout", type=float, default=3600.0)
    args = parser.parse_args(argv)
    routes = [parse_route_spec(r) for r in args.route]
    proxy = PhantomWakeProxy(
        routes,
        fast_connect_timeout_s=args.fast_timeout,
        wake_timeout_s=args.wake_timeout,
        poll_interval_s=args.poll_interval,
        idle_timeout_s=args.idle_timeout,
    )
    return proxy.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
