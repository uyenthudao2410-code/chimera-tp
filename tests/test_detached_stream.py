"""End-to-end local detached SSE transaction tests. No remote API or paid requests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import threading

import pytest

from scripts.measure_detached_stream import Case, DONE, ITEM


@pytest.mark.parametrize("bad", [
    [ITEM],
    [ITEM, ConnectionResetError("read failed")],
    [ITEM, DONE, TimeoutError("end of stream unknown")],
    [ITEM, b'data: {"error":{"message":"no"}}\n\n', DONE],
    [ITEM, b'data: {"type":"response.incomplete"}\n\n', DONE],
    [ITEM, b'data: {"delta":"[DONE]"}\n\n'],
    [ITEM, b'data: {"delta":1,"delta":2}\n\n', DONE],
    [ITEM, b'data: {"delta":1e999}\n\n', DONE],
    [ITEM, b"data: \xff\n\n", DONE],
    [ITEM, b":\xff\n\n", DONE],
    [ITEM, b'event: response.cancelled\ndata: {"ok":1}\n\n', DONE],
    [ITEM, b'event: error\nevent: next\ndata: {"ok":1}\n\n', DONE],
    [ITEM, b'data: {"status":"failed"}\n\n', DONE],
    [ITEM, b"data: {unfinished\n\n", DONE],
    [ITEM, b"data: [DONE]\n"],
    [ITEM, DONE, ITEM],
    [DONE],
    [ITEM] + [b":" + b"a" * 8189 + b"\n\n"] * 257 + [DONE],
], ids=lambda parts: f"{len(parts)}-chunks")
def test_partial_stream_is_not_a_completion(tmp_path, bad):
    turn = Case(tmp_path, bad)
    assert turn.drop() == 0
    assert turn.engine._immortal_completed == 0
    assert not turn.engine._blobs
    assert turn.upstream.calls == 1


@pytest.mark.parametrize("parts", [
    [ITEM, DONE], [ITEM + b"da", b"ta: [DO", b"NE]\n", b"\n"],
    [ITEM, b"data: [DONE]\r\n\r\n"], [ITEM, b'data: {"type":"response.completed"}\n\n'],
    [ITEM, b'data: {"type":"response.completed"}\n\n', DONE],
    [ITEM, b": keep-alive\n\n", DONE, b": trailing comment\n\n"],
])
def test_terminal_chunk_observes_the_commit(tmp_path, parts):
    turn = Case(tmp_path, parts)
    assert turn.drop() == 1
    reply = turn.call()
    assert reply.headers["X-Chimera-Immortal"] == "HIT"
    assert reply.responses == [200] and reply.committed == [1]
    assert reply.received == b"".join(parts)
    assert turn.upstream.calls == 1
    assert turn.engine._current_compressed_bytes == 0
    assert not turn.engine._immortal
    assert turn.call().headers["X-Chimera-Immortal"] == "LIVE"
    assert turn.upstream.calls == 2


@pytest.mark.parametrize("failure", ["headers", "body", "terminal"])
def test_writing_replay_never_falls_through_to_an_upstream_call(tmp_path, failure):
    turn = Case(tmp_path, [ITEM, DONE])
    assert turn.drop() == 1
    partial = turn.call(fail=failure)
    assert partial.responses == [200]
    assert partial.close_connection is True
    assert turn.upstream.calls == 1 and not partial.committed
    assert turn.owner._openai_conduit_stats["immortal_replays"] == 0
    complete = turn.call()
    assert complete.committed == [1] and complete.received == ITEM + DONE
    assert turn.upstream.calls == 1


@pytest.mark.parametrize("change", [
    {"headers": {"X-Chimera-Session": "other"}},
    {"headers": {"X-Chimera-Workspace": "different"}},
    {"headers": {"X-Chimera-Upstream": "http://127.0.0.1:2"}},
    {"headers": {"OpenAI-Organization": "fixture"}},
    {"headers": {"Authorization": "synthetic-principal"}},
    {"headers": {"X-Chimera-No-Replay": "true"}},
    {"headers": {"X-Chimera-No-Replay": "YeS"}},
    {"headers": {"Content-Type": "application/demo"}},
    {"headers": {"Accept": "application/json"}},
    {"changes": {"temperature": 0.7}},
    {"changes": {"tools": [{"type": "function", "name": "mock"}]}},
    {"changes": {"reasoning_effort": "high"}},
])
def test_distinct_requests_never_share_completion(tmp_path, change):
    turn = Case(tmp_path, [ITEM, DONE])
    assert turn.drop() == 1
    result = turn.call(**change)
    assert result.headers["X-Chimera-Immortal"] == "LIVE"
    assert turn.upstream.calls == 2
    assert "synthetic-principal" not in repr(turn.engine._immortal)
    assert "synthetic-principal" not in repr(turn.owner._turn_ledger)


def test_opt_out_does_not_seed_a_future_hit(tmp_path):
    turn = Case(tmp_path, [ITEM, DONE])
    assert turn.drop(headers={"X-Chimera-No-Replay": "true"}) == 0
    assert turn.call().headers["X-Chimera-Immortal"] == "LIVE"


def test_no_base64_round_trip_or_unconditional_pop_on_local_replay(tmp_path, monkeypatch):
    turn = Case(tmp_path, [ITEM, DONE])
    assert turn.drop() == 1
    key, = turn.engine._immortal
    entered, resume = threading.Event(), threading.Event()
    inner = turn.engine._decompress_payload

    def delayed(blob, codec):
        entered.set()
        assert resume.wait(3)
        return inner(blob, codec)

    monkeypatch.setattr(turn.engine, "_decompress_payload", delayed)
    replacement = b'data: {"delta":"next"}\n\n' + DONE
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(turn.call)
        assert entered.wait(3)
        turn.engine.complete_immortal(key, replacement, detached_harvest=True, require_sse=True)
        resume.set()
        first = pending.result(timeout=5)
    assert first.received == ITEM + DONE
    second = turn.call()
    assert second.received == replacement and second.committed == [2]
    assert turn.upstream.calls == 1
    assert turn.engine._current_compressed_bytes == 0


def test_corrupt_entry_cannot_be_returned(tmp_path):
    turn = Case(tmp_path, [ITEM, DONE])
    assert turn.drop() == 1
    blob, = turn.engine._blobs.values()
    size = blob["raw_len"]
    blob.update(data=b"!" * size, codec="raw")
    response = turn.call()
    assert response.headers["X-Chimera-Immortal"] == "LIVE"
    assert response.digest.digest() == hashlib.sha256(ITEM + DONE).digest()
    assert turn.upstream.calls == 2


@pytest.mark.parametrize("fail", ["headers", "body", "terminal"])
def test_write_failure_on_one_chunk_including_terminal_is_recoverable(tmp_path, fail):
    turn = Case(tmp_path, [ITEM + DONE])
    reply = turn.call(fail=fail)
    assert reply.close_connection and turn.upstream.closed.wait(3)
    assert turn.owner._turn_ledger[reply.headers["X-Chimera-Turn-Id"]]["status"] == "detached_completed"
    assert turn.owner._openai_conduit_stats["immortal_completed"] == 1
    assert turn.call().received == ITEM + DONE
    assert turn.upstream.calls == 1


def test_terminal_signals_across_every_chunk_boundary(tmp_path):
    from chimera_tp.platform.detached_stream import Terminal

    for ending in (DONE, b"data:[DONE]\r\n\r\n"):
        data = ITEM + ending
        for i in range(len(data)):
            signal = Terminal()
            signal.feed(data[:i])
            assert not signal.seen
            signal.feed(data[i:])
            assert signal.seen
        signal = Terminal()
        for c in data:
            signal.feed(bytes([c]))
        assert signal.seen
    turn = Case(tmp_path, [b'data: {"text":"[DONE]"}\n\n', ITEM])
    reply = turn.call()
    assert turn.owner._turn_ledger[reply.headers["X-Chimera-Turn-Id"]]["saw_done"] is False


def test_dropped_upstream_does_not_publish_live_or_detached_success(tmp_path):
    case = Case(tmp_path, [ITEM, ConnectionResetError("test")])
    reply = case.call()
    assert reply.close_connection and not reply.committed
    assert case.owner._turn_ledger[reply.headers["X-Chimera-Turn-Id"]]["status"] == "error"
    assert case.drop() == 0
    assert all(r["status"] == "error" for r in case.owner._turn_ledger.values())


def test_unchecked_raw_blob_cannot_be_read_by_internal_replay(tmp_path):
    case = Case(tmp_path, [ITEM, DONE])
    assert case.drop() == 1
    key, = case.engine._immortal
    assert case.engine.complete_immortal(key, ITEM, cut="completed")["ok"]
    assert case.engine.detached_snapshot(key) is None
    assert case.engine.lookup_immortal(key, include_bytes=True)["found"]
    assert not case.engine.complete_immortal(key, ITEM, require_sse=True)["ok"]
    assert case.call().headers["X-Chimera-Immortal"] == "LIVE"


def test_corrupt_encoded_length_never_reaches_decoder(tmp_path, monkeypatch):
    case = Case(tmp_path, [ITEM] * 10 + [DONE])
    assert case.drop() == 1
    key, = case.engine._immortal
    blob, = case.engine._blobs.values()
    blob["data"] = b"\xff" * 4 + blob["data"][4:]
    monkeypatch.setattr(case.engine, "_decompress_payload", lambda *a: pytest.fail("invalid bytes reached codec"))
    assert case.engine.detached_snapshot(key) is None


def test_full_queue_eof_cannot_be_lost(tmp_path, monkeypatch):
    import queue

    real = queue.Queue
    sentinel_attempted = threading.Event()
    released = threading.Event()

    class SmallQueue(real):
        def __init__(self, maxsize=0):
            super().__init__(1 if maxsize == 64 else maxsize)

        def put(self, item, *a, **kw):
            if self.maxsize == 1 and item is None and self.full():
                sentinel_attempted.set()
            return super().put(item, *a, **kw)

        def get(self, *a, **kw):
            if self.maxsize == 1 and not released.is_set():
                assert sentinel_attempted.wait(2)
                released.set()
            if kw.get("timeout") == 300.0:
                kw["timeout"] = 1
            return super().get(*a, **kw)

    case = Case(tmp_path, [ITEM + DONE])
    monkeypatch.setattr(queue, "Queue", SmallQueue)
    response = case.call()
    assert released.is_set() and sentinel_attempted.is_set()
    assert response.received == ITEM + DONE and response.committed == [0]
    assert not response.close_connection


def test_short_writes_never_consume_replay(tmp_path, monkeypatch):
    from scripts.measure_detached_stream import Receiver

    case = Case(tmp_path, [ITEM, DONE])
    assert case.drop() == 1
    with monkeypatch.context() as change:
        change.setattr(Receiver, "write", lambda self, data: len(data) - 1)
        assert case.call().close_connection
    assert case.call().received == ITEM + DONE and case.upstream.calls == 1


def test_eviction_releases_unreachable_blobs(tmp_path):
    case = Case(tmp_path, [ITEM, DONE])
    for i in range(145):
        assert case.engine.complete_immortal(str(i), ITEM + DONE, require_sse=True)["ok"]
    assert len(case.engine._immortal) == len(case.engine._blobs) == 128
    assert case.engine._current_compressed_bytes == sum(e["comp_len"] for e in case.engine._blobs.values())
