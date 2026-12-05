"""One bounded HTTP/1 exchange per socket, parsed incrementally by llhttp."""

from __future__ import annotations

import json
import socket
import ssl
from urllib.parse import urlsplit

from . import Rejected, canonical
from .http import WIRE_BYTES

STATUS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
          409: "Conflict", 413: "Content Too Large", 415: "Unsupported Media Type",
          422: "Unprocessable Content", 429: "Too Many Requests", 500: "Internal Server Error",
          502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout"}


class Message:
    def __init__(self, request, admit_headers=None, spool_upload=False):
        from httptools import HttpRequestParser, HttpResponseParser

        self.path = ""
        self.method = ""
        self.headers = {}
        self.status = 0
        self.size = 0
        self.expected = 0
        self.data = bytearray()
        self.received = 0
        self.upload = None
        self.spool_upload = spool_upload
        self.done = False
        self.request = request
        self.gate = admit_headers
        self.failure = None
        self.parser = HttpRequestParser(self) if request else HttpResponseParser(self)

    def on_message_begin(self):
        if self.done:
            raise ValueError("multiple_http_messages")

    def on_url(self, data):
        self.path += data.decode("ascii")
        if len(self.path) > 1024 or not self.path.startswith("/") or self.path.startswith("//"):
            raise ValueError("invalid_request_target")

    def on_header(self, name, value):
        self.size += len(name) + len(value) + 4
        if self.size > 16384 or len(self.headers) >= 64:
            raise ValueError("headers_too_large")
        key = name.decode("ascii").title()
        if key in self.headers:
            raise ValueError("duplicate_header")
        self.headers[key] = value.decode("latin-1")

    def on_headers_complete(self):
        if self.request:
            self.method = self.parser.get_method().decode("ascii")
            self.path = urlsplit(self.path).path
            try:
                self.gate(self.method, self.path, self.headers)
            except Rejected as exc:
                self.failure = exc
                raise
        else:
            self.status = self.parser.get_status_code()
            if self.status != 200:
                self.failure = Rejected("peer_http_" + str(self.status), 502)
                raise self.failure
        if self.headers.get("Transfer-Encoding") or "Upgrade" in self.headers:
            raise ValueError("unsupported_framing")
        length = self.headers.get("Content-Length", "")
        if not length and self.method == "GET":
            length = "0"
        if not length.isascii() or not length.isdigit() or len(length) > 8 or int(length) > WIRE_BYTES:
            raise ValueError("invalid_body_length")
        self.expected = int(length)
        if self.spool_upload and self.method == "POST" and self.path == "/v1/genesis/cas/put" and self.expected >= 65536:
            import tempfile
            self.upload = tempfile.TemporaryFile()  # noqa: SIM115 - receive transfers the handle to the handler.

    def on_body(self, data):
        self.received += len(data)
        if self.received > self.expected:
            raise ValueError("body_too_large")
        if self.upload is None:
            self.data.extend(data)
        else:
            self.upload.write(data)

    def on_message_complete(self):
        self.done = True


def receive(conn, request=False, admit_headers=None, *, spool_upload=False):
    from httptools import HttpParserError

    msg = Message(request, admit_headers, spool_upload)
    complete = False
    try:
        while not msg.done:
            chunk = conn.recv(32768)
            if not chunk:
                raise Rejected("truncated_http_message")
            msg.parser.feed_data(chunk)
        if msg.received != msg.expected:
            raise Rejected("invalid_body_length")
        if msg.upload is not None:
            msg.upload.seek(0)
        complete = True
        return msg
    except HttpParserError as exc:
        raise msg.failure or Rejected("malformed_http_message") from exc
    finally:
        # Break the parser/protocol reference cycle immediately after every poll.
        msg.parser = None
        if not complete and msg.upload is not None:
            msg.upload.close()


def response(conn, status, obj):
    raw = canonical(obj)
    head = (f"HTTP/1.1 {status} {STATUS.get(status, 'Error')}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(raw)}\r\nConnection: close\r\n\r\n")
    conn.sendall(head.encode("ascii"))
    conn.sendall(raw)


def blob_response(conn, raw):
    """Serialize an already verified CAS read directly to the socket."""
    from base64 import b64encode

    prefix, suffix = b'{"data":"', b'"}'
    length = len(prefix) + 4 * ((len(raw) + 2) // 3) + len(suffix)
    conn.sendall((f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {length}\r\nConnection: close\r\n\r\n").encode("ascii"))
    conn.sendall(prefix)
    view = memoryview(raw)
    for start in range(0, len(raw), 3 * 8192):
        conn.sendall(b64encode(view[start:start + 3 * 8192]))
    conn.sendall(suffix)


def exchange(url, *, body=None, timeout=2):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Rejected("invalid_http_origin")
    method = "GET" if body is None else "POST"
    payload = b"" if body is None else canonical(body)
    if len(payload) > WIRE_BYTES:
        raise Rejected("request_too_large", 413)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    head = (f"{method} {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\nContent-Type: application/json\r\n"
            f"User-Agent: CHIMERA/29\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n")
    try:
        with socket.create_connection((parts.hostname, port), timeout=timeout) as raw:
            conn = raw
            if parts.scheme == "https":
                conn = ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname)
            with conn:
                conn.sendall(head.encode("ascii"))
                if payload:
                    conn.sendall(payload)
                decoded = json.loads(receive(conn).data)
                if not isinstance(decoded, dict):
                    raise ValueError("expected a peer response object")
                return decoded
    except Rejected:
        raise
    except ssl.SSLError as exc:
        raise Rejected("peer_tls_error", 502) from exc
    except OSError as exc:
        raise Rejected("peer_unavailable", 503) from exc
    except (ValueError, RecursionError) as exc:
        raise Rejected("peer_invalid_response", 502) from exc
