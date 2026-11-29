"""Adopt sockets supplied by a Linux service manager without proxying client addresses."""

from __future__ import annotations

import errno
import ipaddress
import os
import socket
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from http.server import HTTPServer

_lock = threading.Lock()
_sockets: dict[tuple, socket.socket] | None = None
_named_endpoints: dict[str, tuple] = {}


def _endpoint(family: int, kind: int, address: tuple) -> tuple:
    host, port = address[:2]
    numeric = socket.inet_pton(family, str(ipaddress.ip_address(host)))
    scope = int(address[3]) if family == socket.AF_INET6 and len(address) > 3 else 0
    return family, kind, numeric, port, scope


def _collect() -> dict[tuple, socket.socket]:
    found: dict[tuple, socket.socket] = {}
    count = int(os.environ["LISTEN_FDS"])
    if not 1 <= count <= 64:
        raise ValueError("Invalid inherited listener count")
    raw_names = os.environ.get("LISTEN_FDNAMES", "")
    names = raw_names.split(":") if raw_names else [""] * count
    if len(names) != count:
        raise ValueError("Inherited listener names do not match the descriptor count")
    named = {}
    try:
        for fd in range(3, 3 + count):
            os.set_inheritable(fd, False)
            sock = socket.socket(fileno=fd)
            try:
                if sock.family not in (socket.AF_INET, socket.AF_INET6):
                    raise ValueError("Expected an Internet listener")
                kind = sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE)
                if kind == socket.SOCK_STREAM:
                    if not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
                        raise ValueError("Expected a listening TCP socket")
                elif kind == socket.SOCK_DGRAM:
                    try:
                        sock.getpeername()
                    except OSError as exc:
                        if exc.errno != errno.ENOTCONN:
                            raise
                    else:
                        raise ValueError("Expected an unconnected UDP listener")
                else:
                    raise ValueError("Expected a TCP or UDP socket")
                key = _endpoint(sock.family, kind, sock.getsockname())
                if not key[3] or key in found:
                    raise ValueError("Duplicate or unbound inherited endpoint")
                found[key] = sock
                name = names[fd - 3]
                if name in ("beam-data", "peer-egress"):
                    if name in named:
                        raise ValueError(f"Duplicate inherited listener name: {name}")
                    named[name] = key
            except BaseException:
                sock.close()
                raise
    except BaseException:
        for sock in found.values():
            sock.close()
        raise
    _named_endpoints.update(named)
    return found


def _take(address: tuple[str, int], kind: int, name: str | None = None) -> socket.socket | None:
    global _sockets
    if not (sys.platform.startswith("linux") and (address[1] or name) and
            os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS")):
        return None
    family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
    with _lock:
        if _sockets is None:
            _sockets = _collect()
        key = _endpoint(family, kind, address)
        if name is not None and address[1] == 0:
            named = _named_endpoints.get(name)
            if named is None:
                return None  # Older units leave these endpoints ephemeral.
            expected_ip = ipaddress.ip_address(address[0])
            if (named[:2] != key[:2] or not expected_ip.is_unspecified and named[2] != key[2]
                    or key[4] != named[4]):
                raise ValueError(f"Inherited {name} listener violates its bind policy")
            key = named
        if key not in _sockets and ipaddress.ip_address(address[0]).is_unspecified:
            # A unit may deliberately restrict a wildcard request to one interface.
            matches = [k for k in _sockets if k[:2] == key[:2] and k[3:] == key[3:]]
            if len(matches) == 1:
                key = matches[0]
        try:
            return _sockets.pop(key)
        except KeyError as exc:
            raise RuntimeError(f"Missing inherited listener for {address}, socket type {kind}") from exc


def bound_listener(address: tuple[str, int], kind: int, *, buffer_bytes: int = 0,
                   reuse: bool = False, name: str | None = None, inherit: bool = True) -> socket.socket:
    family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
    inherited = _take(address, kind, name) if inherit else None
    sock = inherited if inherited is not None else socket.socket(family, kind)
    try:
        if os.name == "nt" and kind == socket.SOCK_DGRAM:
            try:
                sock.ioctl(0x9800000C, False)
            except (AttributeError, OSError, ValueError):
                pass
        if reuse:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if buffer_bytes:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer_bytes)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, buffer_bytes)
            except OSError:
                pass
        if inherited is None:
            sock.bind(address)
        return sock
    except BaseException:
        sock.close()
        raise


def http_listener(server_class: type[HTTPServer], address: tuple[str, int], handler, *, name=None):
    inherited = _take(address, socket.SOCK_STREAM, name)
    if inherited is None:
        return server_class(address, handler)
    try:
        server = server_class(address, handler, bind_and_activate=False)
        server.socket.close()
        # Another generation can drain the shared accept queue after select() reports readiness.
        # BaseServer._handle_request_noblock handles EAGAIN and returns to its shutdown check.
        inherited.setblocking(False)
        server.socket = inherited
        server.server_address = inherited.getsockname()
        host, server.server_port = server.server_address[:2]
        server.server_name = socket.getfqdn(host)
        return server
    except BaseException:
        inherited.close()
        raise


class ServiceReaderStartup:
    """Hold newly constructed service readers until the manager selects their generation."""

    def __init__(self):
        self._decided = threading.Event()
        self._lock = threading.Lock()
        self._accepted = False

    @contextmanager
    def during_construction(self):
        token = _constructing_generation.set(self)
        try:
            yield
        finally:
            _constructing_generation.reset(token)

    def decide(self, accepted: bool) -> None:
        with self._lock:
            if self._decided.is_set():
                if accepted and not self._accepted:
                    raise RuntimeError("cannot activate a rejected generation")
                return
            self._accepted = accepted
            self._decided.set()

    def run(self, target, args) -> None:
        self._decided.wait()
        if self._accepted:
            target(*args)


_constructing_generation = ContextVar("chimera_constructing_generation", default=None)


def service_reader_thread(target, *args):
    """Capture the selection of the daemon constructing this listener, before its thread starts."""
    startup = _constructing_generation.get()
    if startup is None:
        return threading.Thread(target=target, args=args, daemon=True)
    return threading.Thread(target=startup.run, args=(target, args), daemon=True)


class ManagedHttpAcceptor:
    """Pause a threaded HTTP listener without closing its queued connections or worker sockets."""

    def __init__(self, server: HTTPServer, *additional: HTTPServer):
        self._servers = (server, *additional)
        self._lock = threading.Lock()
        self._wake_read, self._wake_write = socket.socketpair()
        self._thread: threading.Thread | None = None
        self._closed = False

    def _serve(self, poller) -> None:
        with poller:
            while True:
                events = poller.select()
                if any(key.fileobj is self._wake_read for key, _mask in events):
                    self._wake_read.recv(1)
                    return
                for key, _mask in events:
                    server = key.fileobj
                    server._handle_request_noblock()
                    server.service_actions()

    def resume(self) -> None:
        import selectors

        with self._lock:
            if self._closed:
                raise RuntimeError("HTTP acceptor is closed")
            if self._thread is not None:
                if not self._thread.is_alive():
                    raise RuntimeError("HTTP accept loop exited unexpectedly")
                return
            poller = selectors.DefaultSelector()
            try:
                poller.register(self._wake_read, selectors.EVENT_READ)
                # Register every socket before the generation can accept its first client.
                for server in self._servers:
                    poller.register(server, selectors.EVENT_READ)
                thread = threading.Thread(target=self._serve, args=(poller,), daemon=True)
                thread.start()
            except BaseException:
                poller.close()
                raise
            self._thread = thread

    def _pause_locked(self) -> None:
        thread = self._thread
        if thread is not None:
            if thread.is_alive():
                self._wake_write.sendall(b"p")
            thread.join()
            self._thread = None

    def pause(self) -> None:
        with self._lock:
            self._pause_locked()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._pause_locked()
                self._closed = True
                self._wake_read.close()
                self._wake_write.close()


def verify_all_claimed() -> None:
    """Reject a misconfigured unit instead of reporting readiness with an unserved port."""
    global _sockets
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or not os.environ.get("LISTEN_FDS"):
        return
    with _lock:
        if _sockets is None:
            _sockets = _collect()
        if _sockets:
            raise RuntimeError(f"{len(_sockets)} inherited listener(s) have no service consumer")
        for variable in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
            os.environ.pop(variable, None)
        _named_endpoints.clear()
        _sockets = None
