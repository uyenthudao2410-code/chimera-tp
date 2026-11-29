"""Bounded HTTP response reads for the loopback Egress proxy."""

from __future__ import annotations

import http.client
from typing import BinaryIO


BLOCK_BYTES = 64 * 1024
PREVIEW_BYTES = 4096


class StreamingResponse:
    """A response owned by one downstream client once its headers are available."""

    def __init__(self, response: http.client.HTTPResponse, connection: http.client.HTTPConnection,
                 length: int | None, prefix: bytes = b"") -> None:
        self.response = response
        self.connection = connection
        self.length = length
        self.prefix = prefix
        self.preview = bytearray()
        self.transferred = 0

    def close(self) -> None:
        try:
            self.response.close()
        finally:
            self.connection.close()

    def write_to(self, output: BinaryIO, *, chunked: bool, capture: bool) -> int:
        prefix, self.prefix = memoryview(self.prefix), b""
        while True:
            if prefix:
                block, prefix = prefix[:BLOCK_BYTES], prefix[BLOCK_BYTES:]
            else:
                block = self.response.read1(BLOCK_BYTES)
                if not block:
                    break
            if capture and len(self.preview) < PREVIEW_BYTES:
                self.preview.extend(block[:PREVIEW_BYTES - len(self.preview)])
            if chunked:
                # One socket write per decoded block also bounds the framing allocation.
                header = f"{len(block):x}\r\n".encode("ascii")
                output.write(b"".join((header, block, b"\r\n")))
            else:
                output.write(block)
            self.transferred += len(block)
        if self.length is not None and self.transferred != self.length:
            raise http.client.IncompleteRead(b"", self.length - self.transferred)
        if chunked:
            output.write(b"0\r\n\r\n")
        return self.transferred


def read_response(response: http.client.HTTPResponse, connection: http.client.HTTPConnection,
                  buffer_limit: int, shareable: bool) -> bytes | StreamingResponse:
    """Read at most one cacheable object. Preserve any prefix already read from the wire."""
    length = response.length
    if length is not None:
        if length <= (buffer_limit if shareable else BLOCK_BYTES):
            return response.read()
        return StreamingResponse(response, connection, length)

    if not shareable:
        return StreamingResponse(response, connection, None)
    prefix = response.read(buffer_limit + 1)
    if len(prefix) <= buffer_limit:
        return prefix
    return StreamingResponse(response, connection, None, prefix)
