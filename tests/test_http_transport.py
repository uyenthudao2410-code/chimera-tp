"""Check request isolation and lazy HTTPS handling against a loopback origin."""
from concurrent.futures import ThreadPoolExecutor
import http.server
import threading
import urllib.error
import urllib.request

import pytest

from chimera_tp.http_transport import direct_opener


@pytest.fixture
def origin():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "https://example.invalid/target")
            else:
                self.send_response(200 if self.path == "/ok" else 404)
            self.end_headers()
            self.wfile.write(self.headers.get("X-Peer", "anonymous").encode("ascii"))

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:%d" % server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_concurrent_plain_http_opens_no_tls_context_and_shares_no_headers(monkeypatch, origin):
    old = urllib.request._opener
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:0")
    monkeypatch.setenv("no_proxy", "")
    tls_creations = []
    standard = urllib.request.HTTPSHandler.__init__

    def observed(self, *args, **kwargs):
        tls_creations.append(True)
        return standard(self, *args, **kwargs)

    monkeypatch.setattr(urllib.request.HTTPSHandler, "__init__", observed)

    def probe(i):
        op = direct_opener()
        op.addheaders = [("X-Peer", str(i))]
        with op.open(origin + "/ok", timeout=4) as response:
            return response.read()

    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(probe, range(12))) == [str(i).encode() for i in range(12)]
    with pytest.raises(urllib.error.HTTPError) as exc:
        direct_opener().open(origin + "/missing", timeout=4)
    assert exc.value.code == 404
    exc.value.close()
    assert not tls_creations
    assert urllib.request._opener is old


@pytest.mark.parametrize("redirect", [False, True])
def test_https_uses_stock_handler_even_after_redirect(monkeypatch, origin, redirect):
    calls = []

    class ReachedTransport(Exception):
        pass

    def intercept(self, req):
        calls.append((type(self), req.full_url))
        raise ReachedTransport

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", intercept)
    url = "https://example.invalid/target"
    with pytest.raises(ReachedTransport):
        direct_opener().open(origin + "/redirect" if redirect else url, timeout=4)
    assert calls == [(urllib.request.HTTPSHandler, url)]
