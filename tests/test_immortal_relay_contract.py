"""End-to-end loopback checks for admission, dispatch ownership and SSE."""
from __future__ import annotations

import contextlib
import http.client
import json
import socket
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from chimera_tp.platform.immortal_relay import ImmortalSocketShield, SwarmMaintenanceLock


def health(pid=101, boot="epoch-a"):
    return {
        "service": "tquota", "ok": True, "pid": pid, "bootId": boot,
        "admission": {"active": 0, "paused": True},
        "offline": {
            "pending": 0, "phase": "sealed", "offlineRequested": True,
            "cleanupFailures": 0, "quiesced": True,
            "identity": {"pid": pid, "bootId": boot, "service": "tquota", "scope": "daemon-writers"},
        },
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            payload = json.dumps(self.server.health).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.server.accepts += 1
        if self.path == "/read":
            if self.server.drop:
                self.disconnect()
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        first = b"data: first\n\n"
        last = b"data: second\n\n"
        chunked = self.path in ("/chunks", "/idle-cut")
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(len(first + last)))
        self.end_headers()

        def frame(payload):
            if chunked:
                payload = b"%x\r\n" % len(payload) + payload + b"\r\n"
            self.wfile.write(payload)
            self.wfile.flush()

        frame(first)
        if self.path == "/cut":
            self.disconnect()
            return
        if not self.server.resume.wait(4):
            self.server.timed_out.set()
        if self.path == "/idle-cut":
            self.close_connection = True
            return
        frame(last)
        if chunked:
            frame(b"")

    def disconnect(self):
        self.close_connection = True
        self.connection.shutdown(socket.SHUT_RDWR)
        self.connection.close()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.accepts += 1
        if self.path == "/delayed":
            if not self.server.resume.wait(3):
                self.server.timed_out.set()
                self.disconnect()
                return
        if self.server.drop:
            self.disconnect()
            return
        self.send_response(204)
        self.end_headers()

    do_PUT = do_POST
    do_DELETE = do_POST


@contextlib.contextmanager
def backend(drop=False):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.url = f"http://127.0.0.1:{server.server_port}"
        server.health = health()
        server.accepts = 0
        server.drop = drop
        server.resume = threading.Event()
        server.timed_out = threading.Event()
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .04}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.resume.set()
            server.shutdown()
            thread.join(2)


class TestRelayLifetime(unittest.TestCase):
    def test_sealed_acknowledgement_must_match_two_probes(self):
        lock = SwarmMaintenanceLock()
        with backend() as live:
            self.assertTrue(lock.check(admin_base=live.url)["force_kill_allowed"])
            for field in ["queued", "active"]:
                live.health = health()
                live.health["admission"][field] = 1
                self.assertFalse(lock.check(admin_base=live.url)["force_kill_allowed"])
            for name, value in [
                ("phase", "open"), ("quiesced", False), ("pending", 1),
                ("cleanupFailures", 1), ("identity", {"pid": 102}), ("offlineRequested", False),
            ]:
                live.health = health()
                live.health["offline"][name] = value
                self.assertFalse(lock.check(admin_base=live.url)["force_kill_allowed"], name)
            live.health = health()
            live.health["activeDetached"] = 1
            self.assertFalse(lock.check(admin_base=live.url)["force_kill_allowed"])
            live.health = health()
            live.health["admission"]["paused"] = False
            self.assertFalse(lock.check(admin_base=live.url)["force_kill_allowed"])

        first = lock._inspect(health())
        for change in [health(pid=102), health(boot="epoch-b")]:
            with patch.object(lock, "probe_active_streams", side_effect=[first, lock._inspect(change)]):
                self.assertFalse(lock.check()["force_kill_allowed"])
        lock.set_blue_green_required()
        with patch.object(lock, "probe_active_streams", return_value=first):
            self.assertFalse(lock.check()["force_kill_allowed"])

    def test_live_admission_and_unknown_are_never_grants(self):
        with backend() as live:
            lock = SwarmMaintenanceLock(tquota_admin_base=live.url)
            live.health = health()
            live.health["admission"]["active"] = 2
            probe = lock.check()["probe"]
            self.assertTrue(probe["known"])
            self.assertEqual(probe["active_streams"], 2)
            self.assertTrue(probe["busy"])
            for n in (-1, True, 0.3, "zero", None):
                live.health["admission"]["active"] = n
                self.assertFalse(lock.check()["force_kill_allowed"])
            live.health = {"ok": True, "service": "tquota", "pid": 101}
            self.assertFalse(lock.check()["force_kill_allowed"])
            self.assertFalse(lock.wait_until_idle(timeout_s=.5, poll_interval_s=.1)["idle_reached"])
        self.assertFalse(lock.check()["force_kill_allowed"])
        self.assertFalse(lock.check(override_active_streams=0)["force_kill_allowed"])

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)

    def start_pair(self, **options):
        self.main = self.stack.enter_context(backend(drop=True))
        self.standby = self.stack.enter_context(backend())
        self.proxy = ImmortalSocketShield(
            blue_url=self.main.url, green_url=self.standby.url, failover_url=self.standby.url,
            **options,
        )
        self.port = urllib.parse.urlsplit(self.proxy.start()).port
        self.stack.callback(self.proxy.close)

    def send(self, method, path, body=None, headers=None):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        self.stack.callback(client.close)
        client.request(method, path, body=body, headers=headers or {})
        response = client.getresponse()
        self.stack.callback(response.close)
        return response

    def test_lost_ack_never_replays_mutations(self):
        self.start_pair()
        for method in ("POST", "PUT", "DELETE"):
            response = self.send(method, "/fake-only", b"probe")
            self.assertEqual(response.status, 409)
            self.assertEqual(json.load(response), {"error": "relay_dispatch_uncertain", "retryable": False})
        self.assertEqual(self.main.accepts, 3)
        self.assertEqual(self.standby.accepts, 0)
        self.assertEqual(self.proxy.status()["uncertain_dispatches"], 3)

    def test_only_uncredentialed_reads_may_fail_over(self):
        self.start_pair()
        self.assertEqual(self.send("GET", "/read").read(), b"ok")
        auth = self.send("GET", "/read", headers={"Authorization": "fake"})
        self.assertEqual(auth.status, 503)
        self.assertEqual(self.standby.accepts, 1)
        self.assertEqual(self.proxy.status()["failover_hits"], 1)

    def test_sse_first_event_arrives_before_release_and_survives_flip(self):
        self.start_pair()
        for path in ["/frames", "/chunks"]:
            with self.subTest(path=path):
                self.assertTrue(self.proxy.flip_active("blue", verify_health=True)["ok"])
                self.main.resume.clear()
                with self.send("GET", path) as response:
                    self.assertEqual(response.readline(), b"data: first\n")
                    self.assertFalse(self.main.timed_out.is_set())
                    self.assertGreater(self.proxy.flip_active("green")["draining_on_previous"], 0)
                    self.assertEqual(self.send("GET", "/read").read(), b"ok")
                    self.main.resume.set()
                    self.assertEqual(response.read(), b"\ndata: second\n\n")

    def test_stream_inactivity_is_bounded_and_separate_from_normal_reads(self):
        for value in (float("nan"), float("inf"), -1, 0, True, "3", 3601):
            with self.assertRaises(ValueError):
                ImmortalSocketShield(upstream_idle_s=value)
        self.assertGreater(ImmortalSocketShield().status()["event_stream_idle_s"], 420)
        self.start_pair(upstream_idle_s=.15)
        with self.send("POST", "/delayed", b"probe", {
            "Accept": "application/json, Text/Event-Stream; charset=utf-8",
        }) as response:
            self.assertEqual(response.status, 409)
            self.assertFalse(json.load(response)["retryable"])
        self.assertFalse(self.main.resume.is_set())
        self.assertFalse(self.main.timed_out.is_set())
        self.assertEqual(self.main.accepts, 1)
        self.assertEqual(self.standby.accepts, 0)
        self.main.resume.set()

    def test_normal_response_does_not_inherit_short_stream_timeout(self):
        self.start_pair(upstream_idle_s=.05)
        self.main.drop = False
        ready = threading.Timer(.32, self.main.resume.set)
        ready.start()
        self.addCleanup(ready.cancel)
        with self.send("POST", "/delayed", b"probe", {"Accept": "application/json"}) as res:
            self.assertEqual(res.status, 204)
        self.assertEqual(self.main.accepts, 1)
        self.assertEqual(self.standby.accepts, 0)

    def test_content_type_selects_event_timeout_without_accept_hint(self):
        self.start_pair(upstream_idle_s=.15)
        with self.send("GET", "/idle-cut") as response:
            self.assertEqual(response.readline(), b"data: first\n")
            with self.assertRaises(http.client.IncompleteRead):
                response.read()
        self.assertFalse(self.main.timed_out.is_set())
        self.main.resume.set()
        self.assertEqual(self.main.accepts, 1)
        self.assertEqual(self.standby.accepts, 0)

    def test_no_concatenation_on_midstream_disconnect(self):
        self.start_pair()
        with self.send("GET", "/cut") as response:
            self.assertEqual(response.readline(), b"data: first\n")
            with self.assertRaises(http.client.IncompleteRead):
                response.read()
        self.assertEqual(self.standby.accepts, 0)

    def test_reject_ambiguous_request_before_forwarding(self):
        self.start_pair()
        for _ in range(16):
            with self.send("POST", "/fake", b"test", {"Transfer-Encoding": "chunked"}) as res:
                self.assertEqual(res.status, 400)
                self.assertEqual(json.load(res), {"error": "unsupported_request_framing", "retryable": False})
        self.assertEqual(self.main.accepts + self.standby.accepts, 0)

    def test_rejection_is_complete_when_client_retains_its_write_end(self):
        self.start_pair()
        # A response is required even if a client waits for a reply before
        # closing. A read to EOF here would stall indefinitely.
        with socket.create_connection(("127.0.0.1", self.port), timeout=2) as client:
            client.sendall(b"POST /fake HTTP/1.1\r\nHost: localhost\r\n"
                           b"Content-Length: 3\r\nContent-Length: 2\r\n\r\nabc")
            with http.client.HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(response.status, 400)
                self.assertEqual(json.load(response)["error"], "unsupported_request_framing")
            self.assertEqual(client.recv(1), b"")
        self.assertEqual(self.main.accepts + self.standby.accepts, 0)
        self.assertEqual(self.proxy.status()["requests_proxied"], 0)


if __name__ == "__main__":
    unittest.main()
