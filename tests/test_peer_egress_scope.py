"""Real proxy requests through both PHANTOM directions and the ordinary loopback listener."""

from contextlib import closing
import http.client
import http.server
import json
import threading
import unittest

from chimera_tp.phantom_tunnel import PhantomTunnelClient, PhantomTunnelServer
from chimera_tp.platform.egress_membrane import EgressMembraneProxy
from chimera_tp.platform.peer_egress_scope import PeerEgressScope


class Origin(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.command, self.path, self.headers.get_all("Host")))
        body = self.server.label.encode("ascii")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/api/phantom/offer":
            self.send_error(404)
            return
        length = int(self.headers["Content-Length"])
        response = self.server.tunnel.accept_offer(json.loads(self.rfile.read(length)))
        body = json.dumps(response).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def fetch(port, method, target, headers=None):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request(method, target, headers=headers or {})
        response = conn.getresponse()
        if method == "CONNECT" and response.status == 200:
            return response.status, b""
        return response.status, response.read()


class PeerEgressTests(unittest.TestCase):
    def origin(self, name):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        server.label, server.seen = name, []
        return server

    def proxy(self, app, discovery, tls):
        config = {
            app.label: f"http://127.0.0.1:{app.server_port}",
            "office": f"https://127.0.0.1:{tls.server_port}",
        }
        scope = PeerEgressScope(config, discovery.server_port)
        proxy = EgressMembraneProxy(listen_port=0).start(peer_scope=scope)
        self.addCleanup(proxy.close)
        return proxy

    def test_both_receivers_scope_only_tunneled_egress(self):
        left, right = self.origin("left"), self.origin("right")
        discovery, tls, private = self.origin("discovery"), self.origin("tls"), self.origin("private")
        left_proxy = self.proxy(left, discovery, tls)
        right_proxy = self.proxy(right, discovery, tls)
        left_port, right_port = left_proxy.addr[1], right_proxy.addr[1]

        server = PhantomTunnelServer(fallback_port=0, allowed_forward_ports=[right_port],
                                     reverse_forwards={0: left_port}, peer_egress=right_proxy.peer_ingress).start()
        self.addCleanup(server.close)
        offer = self.origin("offer")
        offer.tunnel = server
        client = PhantomTunnelClient(
            f"http://127.0.0.1:{offer.server_port}", "127.0.0.1",
            peer_fallback_port=server.fallback_addr[1], forwards={0: right_port}, local_test_mode=True,
            allowed_reverse_ports=[left_port], peer_egress=left_proxy.peer_ingress,
        ).start_listeners()
        self.addCleanup(client.close)
        status = client.connect(local_test_mode=True, num_sockets=8, spray_count=64, timeout_s=2.0)
        self.assertTrue(status["connected"])
        beacon = f"http://127.0.0.1:{discovery.server_port}/.well-known/chimera.json"
        internal = f"http://127.0.0.1:{private.server_port}/health"
        controls = {"Host": "unrelated.invalid", "X-Chimera-App": "another-app",
                    "X-Chimera-Bypass": "1", "X-Chimera-Hemisphere": "dual"}
        for ingress, app, opposite in [(client.bound_ports[right_port], right, left),
                                        (server.reverse_bound_ports[left_port], left, right)]:
            with self.subTest(app=app.label):
                url = f"http://localhost:{app.server_port}/health"
                self.assertEqual(fetch(ingress, "GET", url, controls), (200, app.label.encode()))
                self.assertEqual(app.seen[-1], ("GET", "/health", [f"127.0.0.1:{app.server_port}"]))
                self.assertEqual(fetch(ingress, "GET", beacon, controls), (200, b"discovery"))
                self.assertEqual(fetch(ingress, "POST", beacon)[0], 403)
                for suffix in ("?mode=full", "/other", "#fragment"):
                    self.assertEqual(fetch(ingress, "GET", beacon + suffix)[0], 403)
                self.assertEqual(fetch(ingress, "GET", internal, controls)[0], 403)
                self.assertEqual(fetch(ingress, "GET", f"http://127.0.0.1:{opposite.server_port}/")[0], 403)
                self.assertEqual(fetch(ingress, "CONNECT", f"127.0.0.1:{private.server_port}")[0], 403)
                self.assertEqual(fetch(ingress, "CONNECT", f"127.0.0.1:{tls.server_port}")[0], 200)
                self.assertEqual(private.seen, [])
        self.assertEqual(fetch(left_port, "GET", internal), (200, b"private"))
        self.assertEqual(len(private.seen), 1)

    def test_reject_unsafe_configuration(self):
        for url in ("http://other.invalid:8600", "http://0.0.0.0:8600", "http://127.0.0.1:9780",
                    "http://127.0.0.1:8080/extra", "https://user@127.0.0.1:8080", "http://127.0.0.1:0"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                PeerEgressScope({"test": url}, discovery_port=9780)
