"""The dashboard streams proxy replies without changing the buffered client API."""

from __future__ import annotations

import gzip
import http.client
import io
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import pytest

from chimera_tp import http_transport
from chimera_tp.platform.substrate import PlatformSubstrate


class Response(io.BytesIO):
    def __init__(self, data, content_type="text/plain", status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Type": content_type, **headers}
        self.reads = []

    def read(self, size=-1):
        assert 0 < size <= 65536
        self.reads.append(size)
        return super().read(size)

    read1 = read


def exchange(response, accept="identity", version="1.1"):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            http_transport.stream_proxy_reply(self, response, accepts_gzip=accept == "gzip")

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        with socket.create_connection(server.server_address, timeout=4) as sock:
            sock.sendall((f"GET / HTTP/{version}\r\nHost: localhost\r\nConnection: close\r\n\r\n").encode())
            result = http.client.HTTPResponse(sock)
            result.begin()
            data = result.read()
            worker.join(3)
            assert not worker.is_alive()
            return result, data


@pytest.mark.parametrize("version", ["1.0", "1.1"])
@pytest.mark.parametrize("length", [False, True])
@pytest.mark.parametrize("accept", ["gzip", "identity"])
def test_chunk_bound_and_decoded_bytes(version, length, accept):
    data = b"sample " * 180_000
    headers = {"Content-Length": str(len(data))} if length else {}
    source = Response(data, **headers)
    response, body = exchange(source, accept, version)
    assert len(source.reads) >= len(data) // 65536
    if response.getheader("Content-Encoding") == "gzip":
        assert accept == "gzip"
        assert gzip.decompress(body) == data
    else:
        assert body == data
    if response.chunked:
        assert version == "1.1" and response.getheader("Content-Length") is None
    elif response.getheader("Content-Length") is not None:
        assert int(response.getheader("Content-Length")) == len(body)
    else:
        assert response.will_close


def test_already_compressed_and_error_bodies_are_not_encoded_twice():
    wire = gzip.compress(b"message" * 100_000, compresslevel=0)
    source = Response(wire, status=503, **{"Content-Encoding": "gzip", "Content-Length": str(len(wire))})
    response, body = exchange(source, "gzip")
    assert response.status == 503
    assert response.getheader("Content-Encoding") == "gzip"
    assert body == wire


@pytest.mark.parametrize("status", [204, 304])
def test_bodyless_replies_ignore_upstream_representation_length(status):
    response = Response(b"", status=status, **{"Content-Length": "1234"})
    result, data = exchange(response)
    assert result.status == status
    assert not result.chunked and not data and not response.reads


def test_short_reply_is_visible_to_the_http_client():
    with pytest.raises(http.client.IncompleteRead):
        exchange(Response(b"short", **{"Content-Length": "256"}))


def test_failed_chunked_reply_never_emits_a_success_terminator():
    class Interrupted(Response):
        def read1(self, size=-1):
            if self.tell():
                raise http.client.IncompleteRead(b"gone")
            return self.read(size)

    with pytest.raises(http.client.IncompleteRead):
        exchange(Interrupted(b"begin"))


@pytest.mark.parametrize("is_error", [False, True])
def test_open_response_is_delivered_once_without_retry(is_error):
    site = SimpleNamespace(
        ephemeral=False,
        daemon=SimpleNamespace(config=SimpleNamespace(peer_ipv4="127.0.0.2"),
                               active_edge_peer_base=lambda: "http://127.0.0.1:9790"),
        registry=SimpleNamespace(list_apps=lambda: [{"app": "demo", "port": 8088}]),
    )
    source = Response(b"item")
    opener = Mock()
    if is_error:
        opener.open.side_effect = HTTPError("http://localhost/", 422, "error", source.headers, source)
    else:
        opener.open.return_value = source

    def broken_writer(stream):
        assert stream.read(4) == b"item"
        raise BrokenPipeError("viewer closed")

    with patch("chimera_tp.platform.substrate.direct_opener", return_value=opener):
        with pytest.raises(BrokenPipeError):
            PlatformSubstrate.handle_host_proxy(
                site, "GET", "/", {"Host": "demo.chimera.local"}, response_writer=broken_writer,
            )
    assert source.closed
    opener.open.assert_called_once()
