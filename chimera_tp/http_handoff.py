"""Stop admitting HTTP clients while a managed daemon lends its transport sockets."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import threading

from .listener_activation import ManagedHttpAcceptor, http_listener
from .phantom_parking import TransportBusy


class HttpHandlersBusy(TransportBusy):
    def __init__(self, counts: dict[str, int]):
        self.counts = counts
        super().__init__(f"HTTP connections are still open: {counts}")


class ManagedHttpListeners:
    def __init__(self, readers=None, *, startup=None):
        self._readers = readers
        self._startup = startup
        self._lifecycle = threading.RLock()
        self._activity = threading.Lock()
        self._clients = {}
        self._servers = {}
        self._acceptor = None
        self._accepting = False
        self._closed = False

    def bind(self, label, server_class, address, handler, *, name=None):
        group = self

        class TrackedServer(server_class):
            def get_request(self):
                client, peer = super().get_request()
                # Account on the accept thread, before ThreadingMixIn starts the worker.
                try:
                    if client.gettimeout() in (None, 0.0):
                        client.setblocking(True)
                    with group._activity:
                        group._clients[client] = label
                    return client, peer
                except BaseException:
                    client.close()
                    raise

            def close_request(self, client):
                try:
                    super().close_request(client)
                finally:
                    with group._activity:
                        group._clients.pop(client, None)

        with self._lifecycle:
            if self._closed or self._acceptor is not None:
                raise RuntimeError("managed HTTP listeners have already been sealed")
            server = http_listener(TrackedServer, address, handler, name=name)
            try:
                server.socket.setblocking(False)
                self._servers[server] = label
                return server
            except BaseException:
                server.server_close()
                raise

    def active_connections(self) -> dict[str, int]:
        with self._activity:
            return dict(Counter(self._clients.values()))

    def set_accepting(self, accepting: bool) -> None:
        with self._lifecycle:
            if self._closed:
                raise RuntimeError("managed HTTP listeners are closed")
            if accepting:
                if self._readers is not None and self._readers.retired:
                    raise RuntimeError("the previous HTTP generation has retired")
                if self._acceptor is None:
                    if not self._servers:
                        raise RuntimeError("no managed HTTP listeners were bound")
                    self._acceptor = ManagedHttpAcceptor(*self._servers)
                self._acceptor.resume()
                if self._startup is not None:
                    self._startup.decide(True)
            elif self._acceptor is not None:
                self._acceptor.pause()
            self._accepting = accepting

    @contextmanager
    def quiesce(self):
        """Keep the accept queues in the kernel between the idle check and the decision."""
        with self._lifecycle:
            if self._readers is None or not self._accepting:
                raise RuntimeError("handoff requires an accepting generation with managed readers")
            self.set_accepting(False)
            try:
                counts = self.active_connections()
                if counts:
                    raise HttpHandlersBusy(counts)
                yield self._readers
            finally:
                if not self._closed and not self._readers.retired:
                    self.set_accepting(True)

    def detach(self, server) -> None:
        """Release one listener before its owning service closes the socket."""
        with self._lifecycle:
            if server not in self._servers:
                return
            was_accepting = self._accepting
            self._close_acceptor()
            del self._servers[server]
            if was_accepting and self._servers:
                self.set_accepting(True)

    def _close_acceptor(self) -> None:
        if self._acceptor is not None:
            self._acceptor.close()
            self._acceptor = None
        self._accepting = False

    def close(self) -> None:
        with self._lifecycle:
            self._closed = True
            if self._startup is not None:
                self._startup.decide(False)
            self._close_acceptor()
            self._servers.clear()
