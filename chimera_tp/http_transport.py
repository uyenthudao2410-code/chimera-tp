"""Direct urllib connections for daemon traffic with on-demand HTTPS setup."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
import socket
import threading
import time
import urllib.parse
import urllib.request


if hasattr(urllib.request, "HTTPSHandler"):
    class _DeferredHTTPSHandler(urllib.request.HTTPSHandler):
        """Let urllib own TLS configuration, including on HTTP redirects.

        Some interpreters build a default SSL context as soon as an opener is
        assembled. The opener and handlers reference one another, so trust
        stores for plain HTTP polls can survive until cyclic GC. Construct the
        standard handler only for an actual HTTPS request.
        """

        def __init__(self) -> None:
            urllib.request.AbstractHTTPHandler.__init__(self)

        def https_open(self, req):
            return urllib.request.HTTPSHandler(debuglevel=self._debuglevel).https_open(req)

    class _DaemonHTTPSHandler(_DeferredHTTPSHandler):
        """Mirror the default opener's shared TLS handler, including redirects."""

        def __init__(self):
            from threading import Lock

            super().__init__()
            self._lock = Lock()
            self._ready = None

        def https_open(self, req):
            # Construct a single standard handler on first HTTPS, never hold the
            # initialization lock over a network operation. Failure stays retryable.
            with self._lock:
                if self._ready is None:
                    self._ready = urllib.request.HTTPSHandler(debuglevel=self._debuglevel)
                handler = self._ready
            return handler.https_open(req)


@contextmanager
def daemon_urlopen():
    """Defer the default TLS trust store only for a standalone daemon's lifetime.

    Unlike peer-only direct_opener, retain urllib's normal proxy discovery.
    Run once before starting listeners. Respect installed custom openers and
    never discard a replacement installed while the service was running.
    """
    request = urllib.request
    if not hasattr(request, "HTTPSHandler") or getattr(request, "_opener", None) is not None:
        yield
        return
    opener = request.build_opener(_DaemonHTTPSHandler)
    request.install_opener(opener)
    try:
        yield
    finally:
        if request._opener is opener:
            request.install_opener(None)


def direct_opener() -> urllib.request.OpenerDirector:
    """Return an independent opener with the same explicit no-proxy policy.

    Keep redirects, error processors and per-call headers local. Do not
    mutate the global urllib opener or share any request state between peers.
    """
    proxy = urllib.request.ProxyHandler({})
    if hasattr(urllib.request, "HTTPSHandler"):
        return urllib.request.build_opener(proxy, _DeferredHTTPSHandler)
    return urllib.request.build_opener(proxy)


def stream_proxy_reply(handler, response, *, accepts_gzip: bool) -> None:
    """Copy one urllib reply with bounded reads, including on the HTTPError path.

    urllib removes transfer framing, but retains content coding. Forward that
    coding as-is. Only encode known-size representations ourselves so an
    unknown-length event stream can deliver its first bytes immediately.
    """
    import http.client
    import zlib

    code = response.status
    headers = response.headers or {}
    content_type = headers.get("Content-Type") or "application/octet-stream"
    coding = headers.get("Content-Encoding", "").strip()
    length = headers.get("Content-Length", "").strip()
    remaining = None
    if not headers.get("Transfer-Encoding") and length.isascii() and length.isdigit() and len(length) < 20:
        remaining = int(length)

    empty = code in (204, 205, 304) or 100 <= code < 200
    http11 = handler.request_version == "HTTP/1.1"
    compress = (
        http11 and not empty and not coding and accepts_gzip and (remaining or 0) >= 512
        and not content_type.lower().startswith(
            ("image/", "video/", "audio/", "multipart/", "application/octet-stream", "text/event-stream")
        )
    )
    # Bound zlib state per concurrent reply as well as the application buffer.
    encoder = zlib.compressobj(level=5, wbits=31, memLevel=6) if compress else None
    chunked = http11 and not empty and (remaining is None or compress)

    def emit(block: bytes) -> None:
        if not block:
            return
        if chunked:
            handler.wfile.write(b"%x\r\n" % len(block) + block + b"\r\n")
        else:
            handler.wfile.write(block)

    try:
        handler.send_response(code)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Vary", "Accept-Encoding")
        if empty:
            if code == 205:
                handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        if coding or compress:
            handler.send_header("Content-Encoding", coding or "gzip")
        if chunked:
            handler.send_header("Transfer-Encoding", "chunked")
        elif remaining is not None:
            handler.send_header("Content-Length", str(remaining))
        else:
            handler.send_header("Connection", "close")
            handler.close_connection = True
        handler.end_headers()
        read = getattr(response, "read1", response.read)
        while remaining is None or remaining > 0:
            block = read(65536 if remaining is None else min(65536, remaining))
            if not block:
                if remaining:
                    handler.close_connection = True
                    return
                break
            if remaining is not None:
                remaining -= len(block)
            emit(encoder.compress(block) if encoder is not None else block)
        if encoder is not None:
            emit(encoder.flush())
        if chunked:
            handler.wfile.write(b"0\r\n\r\n")
    except (OSError, http.client.HTTPException, zlib.error):
        # Headers are committed. EOF without the terminator tells a client
        # that this response was incomplete. Never retry it on another node.
        handler.close_connection = True


_STALE_KEEPALIVE_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    BrokenPipeError,
    ConnectionAbortedError,
    ConnectionResetError,
)


class KeepAliveHttpPool:
    """Thread-safe HTTP/1.1 keep-alive connection pool with idle TTL and TCP_NODELAY."""

    def __init__(self, max_per_host: int = 16, idle_ttl_s: float = 45.0) -> None:
        self._lock = threading.Lock()
        self._max = max(1, int(max_per_host))
        self._idle_ttl_s = max(0.0, float(idle_ttl_s))
        self._conns: dict[tuple[str, str, int], list[tuple[http.client.HTTPConnection, float]]] = {}

    @staticmethod
    def _close_quiet(conn: http.client.HTTPConnection) -> None:
        try:
            conn.close()
        except Exception:
            pass

    def _checkout(
        self,
        scheme: str,
        host: str,
        port: int,
        timeout_s: float,
    ) -> tuple[http.client.HTTPConnection, bool]:
        hkey = (scheme, host, port)
        now = time.monotonic()
        expired: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None
        with self._lock:
            bucket = self._conns.get(hkey)
            while bucket:
                conn, idle_since = bucket.pop()
                if conn.sock is None or (now - idle_since) > self._idle_ttl_s:
                    expired.append(conn)
                    continue
                chosen = conn
                break
            if bucket is not None and not bucket:
                self._conns.pop(hkey, None)
        for dead in expired:
            self._close_quiet(dead)
        if chosen is not None:
            chosen.timeout = timeout_s
            if chosen.sock is not None:
                try:
                    chosen.sock.settimeout(timeout_s)
                except Exception:
                    pass
            return chosen, True
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout_s), False
        return http.client.HTTPConnection(host, port, timeout=timeout_s), False

    def _checkin(self, scheme: str, host: str, port: int, conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            self._close_quiet(conn)
            return
        hkey = (scheme, host, port)
        now = time.monotonic()
        to_close: list[http.client.HTTPConnection] = []
        stored = False
        with self._lock:
            bucket = self._conns.setdefault(hkey, [])
            live: list[tuple[http.client.HTTPConnection, float]] = []
            for old_conn, idle_since in bucket:
                if old_conn.sock is None or (now - idle_since) > self._idle_ttl_s:
                    to_close.append(old_conn)
                else:
                    live.append((old_conn, idle_since))
            if len(live) < self._max:
                live.append((conn, now))
                stored = True
            else:
                to_close.append(conn)
            if live:
                self._conns[hkey] = live
            else:
                self._conns.pop(hkey, None)
        for dead in to_close:
            self._close_quiet(dead)
        if not stored and conn not in to_close:
            self._close_quiet(conn)

    def close_all(self) -> None:
        conns: list[http.client.HTTPConnection] = []
        with self._lock:
            for bucket in self._conns.values():
                for conn, _ts in bucket:
                    conns.append(conn)
            self._conns.clear()
        for conn in conns:
            self._close_quiet(conn)

    def idle_count(self, host: str | None = None) -> int:
        with self._lock:
            if host is None:
                return sum(len(b) for b in self._conns.values())
            return sum(len(b) for k, b in self._conns.items() if k[1] == host)

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float = 5.0,
    ) -> tuple[int, dict[str, str], bytes]:
        u = urllib.parse.urlparse(url)
        scheme = (u.scheme or "http").lower()
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if scheme == "https" else 80)
        path_qs = (u.path or "/") + (f"?{u.query}" if u.query else "")

        hdrs: dict[str, str] = {"Connection": "keep-alive"}
        if headers:
            hdrs.update(headers)
        if body is not None and not any(k.lower() == "content-length" for k in hdrs):
            hdrs["Content-Length"] = str(len(body))

        meth = method.upper()
        for attempt in range(2):
            conn, reused = self._checkout(scheme, host, port, timeout_s)
            try:
                if conn.sock is None:
                    conn.connect()
                    if conn.sock is not None:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except Exception:
                            pass
                conn.request(meth, path_qs, body=body, headers=hdrs)
                resp = conn.getresponse()
                resp_body = resp.read()
                resp_hdrs = {k: v for k, v in resp.getheaders()}
                status = int(resp.status)
                conn_hdr = next((v for k, v in resp_hdrs.items() if k.lower() == "connection"), "")
                if resp.will_close or "close" in conn_hdr.lower():
                    self._close_quiet(conn)
                else:
                    self._checkin(scheme, host, port, conn)
                return status, resp_hdrs, resp_body
            except Exception as exc:
                self._close_quiet(conn)
                if attempt == 0 and reused and isinstance(exc, _STALE_KEEPALIVE_ERRORS):
                    continue
                raise
        raise RuntimeError("keepalive_request_exhausted")


PEER_KEEPALIVE_POOL = KeepAliveHttpPool(max_per_host=16, idle_ttl_s=45.0)


def keepalive_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    return PEER_KEEPALIVE_POOL.request(
        url,
        method=method,
        body=body,
        headers=headers,
        timeout_s=timeout_s,
    )
