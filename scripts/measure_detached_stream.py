"""Local deterministic SSE tests and resource measurements, with no external gateway."""
from __future__ import annotations

import argparse
from collections import Counter, OrderedDict
import hashlib
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit


DONE = b"data: [DONE]\n\n"
ITEM = b'data: {"choices":[{"delta":{"content":"text"}}]}\n\n'
DEFAULT = dict(model="local", stream=True, messages=[{"role": "user", "content": "hello"}])
HEADERS = {"X-Chimera-Session": "local-test", "X-Chimera-Precog": "0",
           "X-Chimera-Verbatim": "1", "X-Chimera-Tquota-Pace": "0"}


class Payload:
    """Local upstream with arbitrary wire cuts and optional mid-stream errors."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.calls = 0
        self.closed = threading.Event()

    def connection(self, *args, **kwargs):
        chunks = iter(self.chunks)
        self.calls += 1

        def read(n):
            chunk = next(chunks, b"")
            if isinstance(chunk, Exception):
                raise chunk
            if len(chunk) > n:
                raise AssertionError("fixture chunk too large")
            return chunk

        response = SimpleNamespace(status=200, read1=read, getheader=lambda name: "text/event-stream")
        return SimpleNamespace(sock=None, connect=lambda: None, request=lambda *a, **k: None,
                               getresponse=lambda: response, close=self.closed.set)


class Receiver:
    """Drop data or record commit counters inside the terminal write itself."""

    def __init__(self, owner, fail, retain):
        self.owner, self.fail = owner, fail
        self.connection = SimpleNamespace(setsockopt=lambda *a: None)
        self.wfile = self
        self.close_connection = False
        self.responses = []
        self.headers = {}
        self.committed = []
        self.received = bytearray() if retain else None
        self.digest = hashlib.sha256()
        self.size = 0

    def send_response(self, status):
        self.responses.append(status)

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        if self.fail == "headers":
            raise BrokenPipeError("closed during headers")

    def write(self, data):
        if self.fail == "body" or (self.fail == "terminal" and data == b"0\r\n\r\n"):
            raise BrokenPipeError("closed during write")
        if data == b"0\r\n\r\n":
            self.committed.append(self.owner._openai_conduit_stats["immortal_replays"])
            return len(data)
        length, frame = data.split(b"\r\n", 1)
        if int(length, 16) != len(frame) - 2 or not frame.endswith(b"\r\n"):
            raise ValueError("invalid HTTP chunk")
        payload = frame[:-2]
        self.digest.update(payload)
        self.size += len(payload)
        if self.received is not None:
            self.received.extend(payload)
        return len(data)

    def flush(self):
        pass


class Case:
    def __init__(self, root, chunks):
        from chimera_tp.platform.substrate import PlatformSubstrate
        from chimera_tp.symbiote_engine import ChimeraSymbioteEngine

        class Subject(PlatformSubstrate):
            @property
            def _dna(self):
                return SimpleNamespace(get=lambda *a: None, record_runtime_outcome=lambda *a, **kw: None)

        self.engine = ChimeraSymbioteEngine(root)
        self.owner = Subject.__new__(Subject)
        self.owner._turn_ledger = OrderedDict()
        self.owner._openai_conduit_lock = threading.Lock()
        self.owner._openai_conduit_stats = Counter()
        self.owner._detached_harvest_sem = threading.Semaphore(4)
        self.owner._ensure_symbiote_engine = lambda: self.engine
        self.owner._discover_openai_gateways = lambda *a, **kw: [("http://127.0.0.1:1", {})]
        self.upstream = Payload(chunks)

    def call(self, *, fail="", headers=None, changes=None, retain=True):
        stream = Receiver(self.owner, fail, retain)
        body = json.dumps({**DEFAULT, **(changes or {})}).encode()
        parsed = urlsplit("/v1/openai/v1/chat/completions")
        with patch.object(http.client, "HTTPConnection", self.upstream.connection):
            ok = self.owner.handle_openai_post_stream(stream, parsed, body, {**HEADERS, **(headers or {})})
            if not ok:
                raise RuntimeError("request was not handled")
        return stream

    def drop(self, **options):
        self.call(fail="body", **options)
        if not self.upstream.closed.wait(5):
            raise RuntimeError("upstream was not closed")
        return self.owner._openai_conduit_stats["immortal_completed"]


def controls(root):
    outcomes = {}
    for name, parts in (
        ("incomplete", [ITEM]),
        ("read_failed", [ITEM, ConnectionResetError("upstream reset")]),
        ("oversized", [ITEM] + [b":" + b"a" * 8189 + b"\n\n"] * 257 + [DONE]),
        ("terminated", [ITEM, DONE]),
        ("divided", [ITEM, DONE[:8], DONE[8:]]),
    ):
        case = Case(root, parts)
        outcomes[name] = case.drop()
    for name, args in (
        ("replay", {}), ("retry_dropped", {"fail": "body"}),
        ("session", {"headers": {"X-Chimera-Session": "other"}}),
        ("changed", {"changes": {"temperature": 0.8}}),
    ):
        case = Case(root, [ITEM, DONE])
        assert case.drop() == 1
        stream = case.call(**args)
        outcomes[name] = dict(calls=case.upstream.calls, responses=stream.responses, counters=stream.committed,
                              replay=stream.headers.get("X-Chimera-Immortal"), received=stream.size)
    return outcomes


def profile(root, count):
    block = b'data: {"delta":"' + b"x" * 4000 + b'"}\n\n'
    parts = [block] * 384 + [DONE]
    data = b"".join(parts)
    stamp = hashlib.sha256(data).hexdigest()
    rows = []
    for i in range(count + 1):
        case = Case(root, parts)
        assert case.drop() == 1
        tracemalloc.start()
        t0 = time.perf_counter_ns()
        reply = case.call(retain=False)
        elapsed = time.perf_counter_ns() - t0
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert reply.headers["X-Chimera-Immortal"] == "HIT" and case.upstream.calls == 1
        assert reply.responses == [200] and reply.digest.hexdigest() == stamp and reply.size == len(data)
        assert case.owner._openai_conduit_stats["immortal_replays"] == 1
        if i:
            rows.append(dict(ns=elapsed, peak_bytes=peak, resident_blob=case.engine._current_compressed_bytes,
                             at_terminal=reply.committed))
    return dict(size=len(data), sha256=stamp, samples=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--n", type=int, default=12)
    args = parser.parse_args()
    if not __debug__ or not 1 <= args.n <= 100:
        parser.error("run with assertions enabled, 1 to 100 trials")
    release = args.release.resolve(strict=True)
    sys.path.insert(0, str(release))
    from chimera_tp.platform import substrate

    assert Path(substrate.__file__).resolve().parents[2] == release
    with tempfile.TemporaryDirectory(prefix="replay-check-") as scratch:
        root = Path(scratch)
        result = dict(controls=controls(root), data=profile(root, args.n), release=release.name,
                      source=hashlib.sha256(Path(substrate.__file__).read_bytes()).hexdigest(),
                      script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        with args.out.open("x", encoding="utf8") as stream:
            json.dump(result, stream, allow_nan=False, separators=(",", ":"))
        print(result["controls"])


if __name__ == "__main__":
    main()
