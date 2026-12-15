"""An idle HTTP/1.1 connection is not a running application request."""
from __future__ import annotations

import http.client
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from chimera_tp.dashboard import _ControlHandler, _ThreadingControlServer


@contextmanager
def fixture():
    release = threading.Event()
    entered = threading.Event()

    class Handler(_ControlHandler):
        protocol_version = "HTTP/1.1"
        timeout = 4

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/api/status":
                entered.set()
                assert release.wait(4)
            if self.path == "/api/health?fail":
                raise ConnectionResetError()
            self.send_response(204)
            self.end_headers()

    with _ThreadingControlServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        try:
            yield server, entered, release
        finally:
            release.set()
            server.shutdown()
            thread.join(3)
            assert not thread.is_alive()


def get(conn, route):
    conn.request("GET", route)
    with conn.getresponse() as reply:
        assert reply.status == 204 and not reply.read()


def test_activity_separates_keepalive_from_work_and_never_records_input():
    with fixture() as (server, entered, release), ThreadPoolExecutor(1) as pool:
        client = http.client.HTTPConnection(*server.server_address, timeout=4)
        idle = http.client.HTTPConnection(*server.server_address, timeout=4)
        try:
            for i in range(48):
                get(idle, f"/private/customer-number-{i}?text=should-not-appear")
            get(idle, "/api/health?do-not-log")
            busy = pool.submit(get, client, "/api/status")
            assert entered.wait(3)
            with server._inflight_cv:
                assert server._inflight_cv.wait_for(lambda: server._active == 1, 1)
            stats = server.shield_stats()
            assert stats["inflight"] == 2 and stats["active"] == 1
            assert stats["requests"] == 50 and stats["max_active"] in (1, 2)
            assert stats["busy"] == {"/api/status": 1}
            assert stats["top"]["/api/health"] == 1 and stats["top"]["other"] == 48
            assert all(word not in json.dumps(stats) for word in ("private", "customer", "do-not-log"))
            release.set()
            busy.result(timeout=3)
        finally:
            release.set()
            client.close()
            idle.close()
        assert server.wait_drain(3)
        final = server.shield_stats()
        assert final["busy"] == {} and final["active"] == final["inflight"] == 0
        assert stats["busy"] == {"/api/status": 1}


def test_reset_during_handler_does_not_leave_phantom_work():
    with fixture() as (server, _, _):
        client = http.client.HTTPConnection(*server.server_address, timeout=4)
        try:
            with pytest.raises(http.client.RemoteDisconnected):
                get(client, "/api/health?fail")
        finally:
            client.close()
        assert server.wait_drain(3)
        stats = server.shield_stats()
        assert stats["active"] == stats["inflight"] == stats["unhandled_errors"] == 0
        assert stats["requests"] == stats["client_resets_suppressed"] == 1
        assert stats["busy"] == {} and stats["top"] == {"/api/health": 1}
