"""The Linux daemon must not pay for a trust store on plain HTTP probes."""
from concurrent.futures import ThreadPoolExecutor
import http.server
import sys
import threading
import urllib.request

import pytest

from chimera_tp.http_transport import daemon_urlopen


@pytest.fixture
def local_origin(monkeypatch):
    class Endpoint(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "https://example.invalid/target")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.headers.get("X-Test", "anon").encode())

        def log_message(self, *args):
            pass

    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:1"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: True)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield "http://127.0.0.1:%d" % httpd.server_port
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=3)


def test_plain_traffic_retains_proxy_discovery_without_loading_tls(local_origin, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("plain HTTP must not instantiate a TLS handler")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "__init__", unexpected)

    def plain(i):
        request = urllib.request.Request(local_origin, headers={"X-Test": str(i)})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read()

    with daemon_urlopen():
        handlers = urllib.request._opener.handlers
        proxy, = [h for h in handlers if isinstance(h, urllib.request.ProxyHandler)]
        assert proxy.proxies == {"http": "http://127.0.0.1:1"}
        with ThreadPoolExecutor(max_workers=4) as workers:
            assert list(workers.map(plain, range(12))) == [str(i).encode() for i in range(12)]
    assert urllib.request._opener is None


def test_first_redirect_and_direct_https_share_a_standard_handler(local_origin, monkeypatch):
    calls = []
    created = []
    original = urllib.request.HTTPSHandler.__init__

    def init(self, *a, **kw):
        created.append(self)
        original(self, *a, **kw)

    class TransportReached(Exception):
        pass

    def observe(self, req):
        calls.append((self, req.full_url))
        raise TransportReached

    monkeypatch.setattr(urllib.request.HTTPSHandler, "__init__", init)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", observe)
    target = "https://example.invalid/target"

    def visit(i):
        with pytest.raises(TransportReached):
            urllib.request.urlopen(local_origin + "/redirect" if i % 2 else target, timeout=5)

    with daemon_urlopen():
        assert not created
        with ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(visit, range(16)))
        assert len(created) == 1 and type(created[0]) is urllib.request.HTTPSHandler
        assert calls == [(created[0], target)] * 16
    assert urllib.request._opener is None


def test_tls_initialization_failure_propagates_and_can_be_retried(monkeypatch):
    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    attempts = []

    def fail(self, *args, **kwargs):
        attempts.append(self)
        raise RuntimeError("trust store unavailable")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "__init__", fail)
    with daemon_urlopen():
        for _ in range(2):
            with pytest.raises(RuntimeError, match="trust store unavailable"):
                urllib.request.urlopen("https://example.invalid/", timeout=1)
    assert len(attempts) == 2 and urllib.request._opener is None


def test_service_scope_does_not_overwrite_other_owners(monkeypatch):
    previous = urllib.request.OpenerDirector()
    monkeypatch.setattr(urllib.request, "_opener", previous)
    with daemon_urlopen():
        assert urllib.request._opener is previous
    assert urllib.request._opener is previous
    urllib.request.install_opener(None)
    with pytest.raises(RuntimeError, match="stop"):
        with daemon_urlopen():
            with daemon_urlopen():
                urllib.request.install_opener(previous)
            raise RuntimeError("stop")
    assert urllib.request._opener is previous


def test_automatic_installation_is_scoped_to_the_daemon_entry(monkeypatch):
    from chimera_tp import __main__, daemon_entry

    observed = []
    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setattr(daemon_entry, "_configure_utf8", lambda: None)
    monkeypatch.setattr(daemon_entry, "run_daemon", lambda: observed.append(urllib.request._opener))
    __main__.main(["daemon"])
    assert (observed[0] is not None) == sys.platform.startswith("linux")
    assert urllib.request._opener is None
