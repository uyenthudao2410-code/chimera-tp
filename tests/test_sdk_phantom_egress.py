"""Exercise SDK routing through a forwarded anchor without addressing the caller's loopback."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch

from chimera_tp.platform import client as sdk


@contextmanager
def serving(callback):
    class Handler(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            callback("CONNECT " + self.path)
            self.send_error(502)

        def do_GET(self):
            status, data = callback(self.path)
            raw = json.dumps(data).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", data["target"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Chimera-Membrane", "MISS")
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025})
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class ForwardedEgressTests(unittest.TestCase):
    def setUp(self):
        self.origin_requests = []
        self.proxy_requests = []
        self.control_requests = []
        self.remote = {"node_name": "worker", "peer_name": "desktop"}
        self.transport = {"client": None, "server": {}}
        self.origin = self.listen(self.origin_requests, {"from": "caller"})
        self.proxy = self.listen(self.proxy_requests, {"from": "peer"})
        self.control = self.enterContext(serving(self.control_request))
        self.anchor = self.enterContext(serving(lambda path: (200, self.remote)))
        self.local = {"node_name": "desktop", "peer_name": "worker", "anchor_url": self.url(self.control)}
        self.remote.update(anchor_url=self.url(self.control), egress_proxy_url=self.url(self.origin))
        self.mapping = {str(self.control): self.anchor, str(self.origin): self.proxy}
        self.transport["client"] = {"connected": True, "pong_stale": False, "listeners": self.mapping}
        self.enterContext(patch.object(sdk, "discover_runtime_file", return_value=self.local))

    def listen(self, requests, data):
        def record(path):
            requests.append(path)
            return 200, data
        return self.enterContext(serving(record))

    def control_request(self, path):
        self.control_requests.append(path)
        return (200, self.transport) if path == "/api/phantom/status" else (404, {})

    @staticmethod
    def url(port):
        return f"http://127.0.0.1:{port}"

    def connect(self):
        return sdk.connect(app="route-test", anchor_url=self.url(self.anchor), auto_register=False)

    def test_forwarded_loopback_reaches_peer_even_with_workstation_proxy_bypass(self):
        client = self.connect()
        self.assertTrue(client.available)
        self.assertEqual(client.proxy_url, self.url(self.proxy))
        with patch("urllib.request.proxy_bypass", return_value=True):
            response = client.fetch(self.url(self.origin) + "/health")
        self.assertEqual(json.loads(response["body"]), {"from": "peer"})
        self.assertEqual((response["via"], response["membrane"]), ("chimera_egress", "MISS"))
        self.assertEqual(self.origin_requests, [])
        self.assertEqual(self.proxy_requests, [self.url(self.origin) + "/health"])

    def test_private_ipv4_stays_on_explicit_peer_with_a_workstation_bypass(self):
        client = self.connect()
        target = "http://192.0.2.15:8463/health"
        with patch("urllib.request.proxy_bypass", return_value=True):
            response = client.fetch(target)
        self.assertEqual(response["via"], "chimera_egress")
        self.assertEqual(self.proxy_requests, [target])
        self.assertEqual(self.origin_requests, [])

    def test_https_uses_connect_to_the_mapped_peer_for_loopback(self):
        from urllib.error import URLError

        client = self.connect()
        with patch("urllib.request.proxy_bypass", return_value=True), self.assertRaises(URLError):
            client.fetch(f"https://127.0.0.1:{self.origin}/health")
        self.assertEqual(self.proxy_requests, [f"CONNECT 127.0.0.1:{self.origin}"])
        self.assertEqual(self.origin_requests, [])

    def test_redirect_to_loopback_stays_on_the_peer(self):
        start = self.url(self.origin) + "/start"
        end = self.url(self.origin) + "/end"

        def redirect(path):
            self.proxy_requests.append(path)
            if path == start:
                return 302, {"target": end}
            return 200, {"final": path}

        self.mapping[str(self.origin)] = self.enterContext(serving(redirect))
        client = self.connect()
        with patch("urllib.request.proxy_bypass", return_value=True):
            response = client.fetch(start)
        self.assertEqual(json.loads(response["body"]), {"final": end})
        self.assertEqual(self.proxy_requests, [start, end])
        self.assertEqual(self.origin_requests, [])

    def test_reverse_mapping_requires_one_peer_session(self):
        self.local["peer_name"] = ""
        self.transport["client"] = None
        sessions = [{"punched": True}]
        self.transport["server"] = {"reverse_listeners": self.mapping, "sessions": sessions}
        client = self.connect()
        self.assertEqual(client.proxy_url, self.url(self.proxy))
        sessions.append({"punched": True})
        with self.assertRaises(ConnectionError):
            client.fetch(self.url(self.origin) + "/health")
        self.assertEqual(self.origin_requests, [])
        self.assertEqual(self.proxy_requests, [])

    def test_changed_mapping_is_checked_before_each_request(self):
        client = self.connect()
        self.mapping[str(self.origin)] = self.listen(self.proxy_requests, {"from": "remapped-peer"})
        with patch("urllib.request.proxy_bypass", return_value=False):
            result = client.fetch(self.url(self.origin))
        self.assertEqual(json.loads(result["body"]), {"from": "remapped-peer"})
        self.assertEqual(self.origin_requests, [])
        self.transport["client"]["pong_stale"] = True
        with self.assertRaises(ConnectionError):
            client.fetch(self.url(self.origin))
        self.assertEqual(len(self.proxy_requests), 1)

    def test_bad_or_missing_maps_cannot_fall_through_to_local_proxy(self):
        variants = (
            ("peer-name", lambda: self.local.update(peer_name="another-worker")),
            ("anchor-port", lambda: self.mapping.update({str(self.control): self.origin})),
            ("boolean-port", lambda: self.mapping.update({str(self.origin): True})),
            ("no-proxy-port", lambda: self.mapping.pop(str(self.origin))),
            ("disconnected", lambda: self.transport["client"].update(connected=False)),
        )
        for name, change in variants:
            with self.subTest(name):
                self.local["peer_name"] = "worker"
                self.mapping.update({str(self.control): self.anchor, str(self.origin): self.proxy})
                self.transport["client"]["connected"] = True
                change()
                client = self.connect()
                self.assertTrue(client.available)
                self.assertEqual(client.proxy_url, "")
                with self.assertRaises(ConnectionError):
                    client.fetch(self.url(self.origin))
        self.assertEqual(self.origin_requests, [])
        self.assertEqual(self.proxy_requests, [])

    def test_same_node_alias_keeps_normal_no_proxy_behavior(self):
        self.remote["node_name"] = self.local["node_name"]
        client = self.connect()
        self.assertEqual(client.proxy_url, self.url(self.origin))
        with patch("urllib.request.proxy_bypass", return_value=True):
            result = client.fetch(self.url(self.origin) + "/local")
        self.assertEqual((result["via"], json.loads(result["body"])), ("direct_fallback", {"from": "caller"}))
        self.assertEqual(self.control_requests, [])
        self.assertEqual(self.proxy_requests, [])


if __name__ == "__main__":
    unittest.main()
