"""Only complete, request-bound streams are eligible for a detached retry."""
from __future__ import annotations

from datetime import datetime
import hashlib
import io
import json
import math
import os
import re
import socket

# In-memory entries have process lifetime. A keyed digest avoids exposing stable
# fingerprints of individual headers, request bodies, or credentials in telemetry.
_SALT = os.urandom(32)
_MAX_BYTES = 2 * 1024 * 1024
_CONTEXT = (
    "Accept", "Content-Type", "Authorization", "X-Api-Key", "OpenAI-Organization", "OpenAI-Project", "OpenAI-Beta",
    "X-Chimera-App", "X-Chimera-Token", "X-Chimera-Session", "X-Chimera-Workspace",
    "X-Chimera-Swarm-Group", "X-Chimera-Upstream", "X-Chimera-Upstream-Protocol",
    "X-Chimera-OpenAI-Hop", "X-Chimera-Self-Heal", "X-Chimera-Verbatim",
)


def request_key(endpoint, original, effective, headers):
    key = hashlib.blake2s(key=_SALT, digest_size=32)
    for item in (endpoint, *(headers.get(name) for name in _CONTEXT)):
        raw = str(item or "").encode("utf-8")
        key.update(len(raw).to_bytes(8, "big"))
        key.update(raw)
    key.update(len(original).to_bytes(8, "big"))
    key.update(original)
    if effective != original:
        key.update(effective)
    return key.hexdigest()


def _finite(token):
    val = float(token)
    if not math.isfinite(val):
        raise ValueError("non-finite SSE number")
    return val


def _object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate SSE field")
    return value


def complete_sse(content):
    """Require an explicit terminal event and an unbroken series of complete frames.

    Parse only on detach. The live pass-through retains its original bytes and timing.
    """
    if not content or len(content) > _MAX_BYTES:
        return False
    parts = []
    event = b""
    count = 0
    done = completed = False
    try:
        for raw in io.BytesIO(content):
            if not raw.endswith(b"\n"):
                return False
            line = raw.removesuffix(b"\n").removesuffix(b"\r")
            if b"\r" in line:
                return False
            if line:
                if line.startswith(b":"):
                    line.decode("utf8")
                    continue
                name, _, data = line.partition(b":")
                if name == b"data":
                    parts.append(data.removeprefix(b" "))
                elif name == b"event":
                    if event:
                        return False
                    event = data.strip()
                    event.decode("utf8")
                elif name == b"id":
                    data.decode("utf8")
                elif name != b"retry" or not data.strip().isdigit():
                    return False
                continue
            if not parts:
                if event:
                    return False
                continue
            data = b"\n".join(parts).strip()
            parts.clear()
            if done or event in (b"error", b"response.failed", b"response.incomplete", b"response.cancelled"):
                return False
            if data == b"[DONE]":
                if event not in (b"", b"message", b"done"):
                    return False
                done = True
            else:
                if completed:
                    return False
                row = json.loads(data.decode("utf8"), parse_float=_finite, parse_constant=_finite,
                                 object_pairs_hook=_object)
                if not isinstance(row, dict) or not row or row.get("error") is not None:
                    return False
                kind = row.get("type")
                if kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
                    return False
                if event.startswith(b"response.") and event.decode("utf8") != kind:
                    return False
                if row.get("status") in ("error", "failed", "incomplete", "cancelled"):
                    return False
                if kind == "response.completed":
                    status = row.get("response", {})
                    if (not isinstance(status, dict) or status.get("status", "completed") != "completed"
                            or status.get("incomplete_details") is not None or status.get("error") is not None):
                        return False
                    completed = True
                count += 1
            event = b""
    except (ValueError, RecursionError, OverflowError):
        return False
    return count > 0 and (done or completed) and not parts and not event


class Capture:
    """Never append a suffix after an overflow, even if later chunks are small."""
    __slots__ = ("_buffer",)

    def __init__(self, enabled):
        self._buffer = bytearray() if enabled else None

    def extend(self, chunk):
        if self._buffer is None:
            return
        if len(self._buffer) + len(chunk) > _MAX_BYTES:
            self._buffer = None
            return
        self._buffer.extend(chunk)

    def finish(self):
        data, self._buffer = self._buffer, None
        # The engine checks the SSE framing once before making a replay
        # entry visible. Other users of the blob store may hold arbitrary bytes.
        return bytes(data) if data else None


_DONE = re.compile(rb"\ndata: ?\[DONE\]\r?\n\r?\n")


class Terminal:
    """Recognize the actual terminal frame across HTTP chunks, including CRLF."""
    __slots__ = ("_tail", "seen")

    def __init__(self):
        self._tail = b"\n"
        self.seen = False

    def feed(self, chunk):
        if self.seen:
            return
        if b"\n" in chunk and (_DONE.search(self._tail + chunk[:24])
                               or (len(chunk) > 24 and _DONE.search(chunk))):
            self.seen = True
        else:
            self._tail = (self._tail + chunk[-24:])[-24:]


def write_all(stream, packet):
    """A short write is an aborted delivery, even if no OS exception was raised."""
    if stream.write(packet) != len(packet):
        raise BrokenPipeError("short HTTP write")


def _headers(handler, turn_id, clean, prefix, sticky):
    try:
        handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Transfer-Encoding", "chunked")
    handler.send_header("Connection", "close")
    handler.send_header("X-Chimera-Conduit", "hydra-sse")
    handler.send_header("X-Chimera-Immortal", "HIT")
    handler.send_header("X-Chimera-Turn-Id", turn_id)
    handler.send_header("X-Chimera-Prefix-Clean", "1" if clean else "0")
    if prefix:
        handler.send_header("X-Chimera-Prefix-Root", prefix)
    if sticky:
        handler.send_header("X-Chimera-Prefix-Sticky", sticky)
    handler.end_headers()


def replay(owner, engine, handler, key, turn_id, clean, prefix, sticky):
    """A miss can reach the upstream. A write failure can only close this response."""
    snapshot = engine.detached_snapshot(key)
    if snapshot is None:
        return False
    content, ticket = snapshot
    count = len(content)
    delivered = 0
    booked = False
    completed = False
    try:
        _headers(handler, turn_id, clean, prefix, sticky)
        for off in range(0, count, 16384):
            part = content[off:off + 16384]
            write_all(handler.wfile, f"{len(part):x}\r\n".encode("ascii") + part + b"\r\n")
            delivered += len(part)
        handler.wfile.flush()
        # A consumer can immediately inspect metrics upon seeing the zero-length
        # HTTP chunk. Publish first and roll back on a failed terminal write.
        with owner._openai_conduit_lock:
            stats = owner._openai_conduit_stats
            stats["streams_total"] += 1
            stats["immortal_replays"] += 1
            stats["bytes_streamed"] += count
            booked = True
        write_all(handler.wfile, b"0\r\n\r\n")
        handler.wfile.flush()
        completed = True
        engine.consume_detached(key, ticket)
    except (OSError, ValueError):
        handler.close_connection = True
        if booked and not completed:
            with owner._openai_conduit_lock:
                stats["streams_total"] -= 1
                stats["immortal_replays"] -= 1
                stats["bytes_streamed"] -= count
    owner._record_turn_state(turn_id, {
        "status": "replayed" if completed else "replay_aborted",
        "bytes_streamed": delivered,
        "ended_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    return True
