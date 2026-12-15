"""Direct urllib connections for daemon traffic with on-demand HTTPS setup."""
from __future__ import annotations

from contextlib import contextmanager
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
