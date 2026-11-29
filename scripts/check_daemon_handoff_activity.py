"""Exercise the incumbent's real HTTP handlers and durable job journal before native parking."""

from __future__ import annotations

from contextlib import closing
import http.client
import json
import select
import socket
import time

from measure_established_native_session import frame, read_bytes


def _activity(control):
    control.sendall(b"H")
    return json.loads(frame(control, 8192)[4:])


def _wait_for_handlers(control, expected):
    deadline = time.monotonic() + 4
    while True:
        observed = _activity(control)["handlers"]
        if observed == expected:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"expected HTTP handlers {expected}, observed {observed}")
        time.sleep(0.01)


def _assert_refused(control, expected_reason):
    control.sendall(b"P")
    if read_bytes(control, 1) != b"B":
        raise RuntimeError("the daemon lent its sockets while work was active")
    reason = _activity(control)["last_refusal"]
    if reason != expected_reason:
        raise RuntimeError(f"expected refusal {expected_reason!r}, observed {reason!r}")
    return reason


def _post(port, route, body, secret):
    headers = {"Content-Type": "application/json", "Connection": "close", "X-Chimera-Peer-Auth": secret}
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
        conn.request("POST", route, json.dumps(body).encode(), headers)
        with conn.getresponse() as response:
            data = json.loads(response.read())
            if response.status != 200:
                raise RuntimeError(f"private journal request {route} returned {response.status}")
            return data


class QueuedDatagrams:
    """Probe every inherited datagram queue using the manager's descriptor for that socket."""

    def __init__(self, stack, listeners):
        from chimera_tp.hyper_wire import _PTYPE_RPC_REQ, _pack_frame

        self.listeners = {name: sock for name, sock in listeners.items() if sock.type == socket.SOCK_DGRAM}
        self.senders = {}
        self.packets = {}
        self.rpc_bodies = {}
        for name, listener in self.listeners.items():
            sender = stack.enter_context(socket.socket(listener.family, socket.SOCK_DGRAM))
            sender.settimeout(4)
            sender.connect(listener.getsockname())
            self.senders[name] = sender
            marker = ("readiness-" + name).encode("ascii")
            if name in ("rpc4", "rpc6"):
                self.rpc_bodies[name] = marker
                marker = _pack_frame(_PTYPE_RPC_REQ, 1, 1, 0, 1, 1, marker)
            sender.send(marker)
            self.packets[name] = marker

    def check(self, *, remove_markers=False):
        preserved = []
        missing = []
        for name, listener in self.listeners.items():
            flags = socket.MSG_DONTWAIT
            if not remove_markers or name in self.rpc_bodies:
                flags |= socket.MSG_PEEK
            try:
                packet = listener.recv(1024, flags)
            except BlockingIOError:
                missing.append(name)
                continue
            if packet != self.packets[name]:
                raise RuntimeError(f"queued datagram changed on {name}")
            preserved.append(name)
        if missing:
            raise RuntimeError(f"missing queued UDP datagrams: {', '.join(sorted(missing))}")
        return sorted(preserved)

    def collect_rpc(self):
        from chimera_tp.hyper_wire import _PTYPE_RPC_RESP, _unpack_frame

        replies = []
        for name, body in self.rpc_bodies.items():
            parsed = _unpack_frame(self.senders[name].recv(1024))
            if parsed != (_PTYPE_RPC_RESP, 1, 1, 0, 1, 1, b"CHIMERA-PONG:" + body):
                raise RuntimeError(f"wrong queued RPC response on {name}")
            replies.append(name)
        return sorted(replies)


def queue_http_clients(stack, ports):
    """Submit full requests before the next generation can accept from the shared queues."""
    anchor = ports["anchor"]
    endpoint = "/.well-known/chimera.json?fixture=queued-handoff"
    clients = {}
    for name, target in (("anchor", endpoint), ("egress", f"http://127.0.0.1:{anchor}{endpoint}"),
                         ("peer-egress", "http://127.0.0.1:8766/")):
        client = stack.enter_context(socket.create_connection(("127.0.0.1", ports[name]), timeout=10))
        clients[name] = (client, time.perf_counter())
        request = (f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{anchor}\r\n"
                   "Connection: close\r\nCache-Control: no-store\r\n\r\n")
        client.sendall(request.encode("ascii"))
    return clients


def assert_http_still_queued(clients):
    # A response, connection reset or EOF here means an unready generation touched the socket.
    ready, _, _ = select.select([client for client, _ in clients.values()], [], [], 0)
    if ready:
        raise RuntimeError("a queued HTTP client was consumed before readiness")


def collect_http_clients(clients, expected_pid):
    result = {}
    for name, (client, start) in clients.items():
        with http.client.HTTPResponse(client) as response:
            response.begin()
            data = response.read()
            status = response.status
            elapsed = round(1000 * (time.perf_counter() - start), 3)
        if name == "peer-egress":
            if status != 403:
                raise RuntimeError("peer destination restrictions changed across startup")
        elif status != 200 or json.loads(data).get("pid") != expected_pid:
            raise RuntimeError(f"{name} did not reach the ready generation")
        result[name] = {"http": status, "bytes": len(data), "queue_to_observed_ms": elapsed}
    return result


def exercise_activity(control, ports, secret, pid):
    """A refused transition must finish the original request on its original socket."""
    anchor = ports["anchor"]
    endpoint = "/.well-known/chimera.json"
    cases = [
        ("anchor", endpoint, 200),
        ("egress", f"http://127.0.0.1:{anchor}{endpoint}", 200),
        ("peer-egress", "http://127.0.0.1:8766/", 403),
    ]
    results = {}
    for name, target, expected in cases:
        with socket.create_connection(("127.0.0.1", ports[name]), timeout=4) as client:
            # Leave the header section open so the actual handler owns this connection.
            request = (f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{anchor}\r\n"
                       "Connection: close\r\nCache-Control: no-store\r\n")
            client.sendall(request.encode("ascii"))
            _wait_for_handlers(control, {name: 1})
            reason = _assert_refused(control, f"HTTP connections are still open: {{{name!r}: 1}}")
            client.sendall(b"\r\n")
            with http.client.HTTPResponse(client) as response:
                response.begin()
                data = response.read()
                if response.status != expected:
                    raise RuntimeError(f"incumbent {name} returned {response.status}, expected {expected}")
                if expected == 200 and json.loads(data).get("pid") != pid:
                    raise RuntimeError("a different generation answered the original connection")
                results[name] = {"refused": reason, "http": response.status, "response_bytes": len(data)}
        _wait_for_handlers(control, {})

    # The client has left, but the fixture job has not completed its step.
    job = _post(anchor, "/v1/jobs/create", {"app": "handoff-fixture", "total_steps": 1}, secret)
    if job["status"] != "running":
        raise RuntimeError("fixture job failed to enter the running state")
    _wait_for_handlers(control, {})
    reason = _assert_refused(control, "a durable job is still running")
    step = _post(anchor, "/v1/jobs/step", {"job_id": job["job_id"], "step_key": "done"}, secret)
    if not step.get("ok"):
        raise RuntimeError("the running job could not checkpoint on its incumbent")
    _wait_for_handlers(control, {})
    results["job"] = {"refused": reason, "checkpoint_ok": True, "open_http_at_refusal": 0}
    return results
