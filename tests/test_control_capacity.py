"""Pre-thread and pre-body admission, including drain and failed startups."""
from __future__ import annotations

import http.client
import json
import socket
import threading
from contextlib import contextmanager

import pytest

from chimera_tp.dashboard import _ControlHandler, _ThreadingControlServer

CHAT = "/v1/openai/v1/chat/completions"


@contextmanager
def running():
    gate = threading.Event()
    busy = threading.Event()
    admitted = []

    class Handler(_ControlHandler):
        protocol_version = "HTTP/1.1"
        timeout = 3

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(204)
            self.end_headers()

        def do_POST(self):
            admitted.append(self.path)
            busy.set()
            assert gate.wait(4)
            self.do_GET()

    with _ThreadingControlServer(("127.0.0.1", 0), Handler) as server:
        server.max_connections = 4
        server.max_gateway_requests = 1
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        try:
            yield server, gate, busy, admitted
        finally:
            gate.set()
            server.shutdown()
            thread.join(3)
            assert not thread.is_alive()


def check_busy(reply, why):
    with reply:
        body = reply.read()
        assert reply.status == 503
        assert reply.getheader("Retry-After") == "1"
        assert reply.getheader("Connection") == "close"
        assert int(reply.getheader("Content-Length")) == len(body)
        assert json.loads(body) == {"ok": False, "error": why}


def test_capacity_rejects_burst_before_spawning_and_recovers():
    with running() as (server, _, _, _):
        count = []
        original = server.process_request_thread

        def handler(*args):
            count.append(1)
            return original(*args)

        server.process_request_thread = handler
        idle = []
        try:
            for _ in range(4):
                conn = http.client.HTTPConnection(*server.server_address, timeout=3)
                idle.append(conn)
                conn.request("GET", "/api/health")
                assert conn.getresponse().read() == b""
            for _ in range(96):
                with socket.create_connection(server.server_address, timeout=3) as extra:
                    reply = http.client.HTTPResponse(extra)
                    reply.begin()
                    check_busy(reply, "connection_capacity")
            assert len(count) == 4
            stats = server.shield_stats()
            assert stats["inflight"] == stats["max_inflight"] == stats["connection_limit"] == 4
            assert stats["connection_rejects"] == 96
            assert not server.wait_drain(0.01)
        finally:
            for conn in idle:
                conn.close()
        assert server.wait_drain(3)
        conn = http.client.HTTPConnection(*server.server_address, timeout=3)
        try:
            conn.request("GET", "/api/health")
            assert conn.getresponse().status == 204
            assert len(count) == 5
        finally:
            conn.close()


@pytest.mark.parametrize("route", [CHAT, "/v1/openai/v1/responses", "/v1/openai/v1/completions"])
def test_reject_before_body_on_reused_socket_and_keep_health_available(route):
    with running() as (server, gate, busy, admitted):
        first = http.client.HTTPConnection(*server.server_address, timeout=3)
        idle = http.client.HTTPConnection(*server.server_address, timeout=3)
        try:
            first.request("POST", CHAT, b"")
            assert busy.wait(2)
            idle.request("GET", "/api/health")
            with idle.getresponse() as reply:
                assert reply.status == 204 and reply.read() == b""
            idle.putrequest("POST", route + "?private=never-log")
            idle.putheader("Content-Length", "1000000")
            idle.endheaders()
            check_busy(idle.getresponse(), "gateway_capacity")
            assert admitted == [CHAT]
            stats = server.shield_stats()
            assert stats["gateway_active"] == stats["gateway_peak"] == stats["gateway_rejects"] == 1
            assert "private" not in json.dumps(stats)
            assert stats["busy"] == {CHAT: 1}
            gate.set()
            with first.getresponse() as reply:
                assert reply.status == 204 and reply.read() == b""
            first.request("POST", route, b"")
            assert first.getresponse().status == 204
            assert admitted == [CHAT, route]
        finally:
            gate.set()
            first.close()
            idle.close()
        assert server.wait_drain(3)
        final = server.shield_stats()
        assert final["gateway_active"] == final["active"] == final["inflight"] == 0


def test_start_failure_returns_the_reservation(monkeypatch):
    with _ThreadingControlServer(("127.0.0.1", 0), _ControlHandler) as server:
        def fail(_):
            raise RuntimeError("startup failed")

        monkeypatch.setattr(threading.Thread, "start", fail)
        with pytest.raises(RuntimeError, match="startup failed"):
            server.process_request(None, None)
        assert server.wait_drain(0.01)
        assert server.shield_stats()["inflight"] == 0


def test_drain_counts_reserved_worker_that_has_not_yet_run(monkeypatch):
    with _ThreadingControlServer(("127.0.0.1", 0), _ControlHandler) as server:
        delayed = []
        monkeypatch.setattr(threading.Thread, "start", lambda worker: delayed.append(worker))
        with socket.create_connection(server.server_address, timeout=2) as conn:
            server.handle_request()
            server.begin_drain()
            assert not server.wait_drain(0.01)
            conn.shutdown(socket.SHUT_WR)
            delayed[0].run()
            assert server.wait_drain(0.01)
