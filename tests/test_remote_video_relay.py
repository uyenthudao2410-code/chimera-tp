"""Time-bounded WebSocket route selection, independent of the desktop and network."""
from __future__ import annotations

import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chimera_tp.platform import remote_ws

DIRECT = "http://192.0.2.1:9780"
SECOND = "http://192.0.2.2:9780"
TUNNEL = "http://127.0.0.1:9789"
ACCEPT = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n"


class ScriptedSocket:
    def __init__(self, outcome):
        self.outcome = outcome
        self.timeout = None
        self.connect_budget = None
        self.handshake_budget = None
        self.address = None
        self.requests = []
        self.closed = False

    def settimeout(self, delay):
        self.timeout = delay

    def connect(self, address):
        self.address = address
        self.connect_budget = self.timeout
        if self.outcome == "timeout":
            raise socket.timeout()
        if self.outcome == "refused":
            raise ConnectionRefusedError()

    def setsockopt(self, *args):
        pass

    def sendall(self, payload):
        self.requests.append(bytes(payload))

    def recv(self, size):
        self.handshake_budget = self.timeout
        if self.outcome == "read_timeout":
            raise socket.timeout()
        if self.outcome == "reject":
            return b"HTTP/1.1 403 Forbidden\r\n\r\n"
        return ACCEPT + b"first frame"

    def recv_into(self, view):
        return 0

    def shutdown(self, how):
        pass

    def close(self):
        self.closed = True


def exercise(monkeypatch, endpoints, outcomes, *, success=True, audio=False):
    plan = [ScriptedSocket(state) for state in outcomes]
    connect = Mock(side_effect=plan)
    # Replace only this module's socket namespace. No test opens a port.
    sockets = SimpleNamespace(**{**vars(socket), "socket": connect})
    monkeypatch.setattr(remote_ws, "socket", sockets)
    client = ScriptedSocket(None)
    handler = SimpleNamespace(
        headers={"Sec-WebSocket-Key": "fixture"}, connection=client, _send_json=Mock(),
    )
    path = "/remote/audio-ws" if audio else "/remote/ws"
    remote_ws.proxy_ws_to_peer(handler, endpoints, "local-fixture", "monitor=1", path)
    assert connect.call_count == len(plan)
    assert all(s.closed for s in plan)
    assert not any(s.requests for s in plan if s.outcome in ("refused", "timeout"))
    if success:
        assert handler.close_connection and not handler._send_json.called
        assert client.requests == [ACCEPT, b"first frame"]
        assert len(plan[-1].requests) == 1
        request = plan[-1].requests[0]
        assert request.startswith(f"GET {path}?monitor=1 HTTP/1.1\r\n".encode())
        assert request.count(b"X-Chimera-Peer-Auth: local-fixture\r\n") == 1
    else:
        assert not client.requests and handler._send_json.call_count == 1
        assert handler._send_json.call_args.args[0] == 502
    return plan


@pytest.mark.parametrize("audio", [False, True])
def test_stalled_direct_uses_available_tunnel_promptly(monkeypatch, audio):
    a, b = exercise(monkeypatch, [TUNNEL, DIRECT, DIRECT + "/"], ["timeout", "ok"], audio=audio)
    assert a.address == ("192.0.2.1", 9780)
    assert b.address == ("127.0.0.1", 9789)
    assert 0 < a.connect_budget <= 0.2
    assert b.connect_budget == b.handshake_budget == 4.0


def test_fast_direct_wins_and_handshake_has_normal_timeout(monkeypatch):
    first, second = exercise(monkeypatch, [TUNNEL, DIRECT, SECOND], ["timeout", "ok"])
    assert first.address[0] == "192.0.2.1" and second.address[0] == "192.0.2.2"
    assert 0 < first.connect_budget == second.connect_budget <= 0.2
    assert second.handshake_budget == 2.5


def test_without_tunnel_slow_direct_retains_full_connect_budget(monkeypatch):
    a, b = exercise(monkeypatch, [DIRECT, SECOND], ["timeout", "ok"])
    assert a.connect_budget == b.connect_budget == b.handshake_budget == 2.5


def test_slow_direct_still_reachable_when_tunnel_fails(monkeypatch):
    a, b, c = exercise(monkeypatch, [DIRECT, TUNNEL], ["timeout", "refused", "ok"])
    assert a.address == c.address and b.address != a.address
    assert 0 < a.connect_budget <= 0.2
    assert c.connect_budget == c.handshake_budget == 2.5


@pytest.mark.parametrize("failure", ["refused", "read_timeout", "reject"])
def test_only_connect_timeouts_can_be_retried(monkeypatch, failure):
    exercise(monkeypatch, [DIRECT, TUNNEL], [failure, "refused"], success=False)


def test_all_failed_does_not_retry_the_tunnel_or_loop(monkeypatch):
    a, b, c = exercise(monkeypatch, [TUNNEL, DIRECT], ["timeout"] * 3, success=False)
    assert a.address == c.address and a.address != b.address
    assert c.connect_budget == 2.5 and b.connect_budget == 4.0
