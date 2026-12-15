"""Concurrency and wire-level invariants for the daemon's read-only status path."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from chimera_tp.autopilot import TelemetryStore
from chimera_tp.dashboard import ChimeraDaemon, _ThreadingControlServer


def status_daemon(build):
    # No scheduler, devices or persistent services in this fixture.
    daemon = object.__new__(ChimeraDaemon)
    daemon._status_cache_lock = threading.Lock()
    daemon._status_refresh = None
    daemon._status_gzip_lock = threading.Lock()
    daemon.status_payload = build
    daemon.invalidate_status_cache()
    return daemon


def test_cold_burst_serializes_only_once():
    started = threading.Event()
    duplicate = threading.Event()
    release = threading.Event()
    ready = threading.Barrier(12)
    calls = []

    def build():
        calls.append(threading.get_ident())
        if started.is_set():
            duplicate.set()
        started.set()
        assert release.wait(5)
        return {"status": "tốt"}

    daemon = status_daemon(build)

    def read():
        ready.wait(5)
        return daemon.get_cached_status()

    with ThreadPoolExecutor(max_workers=12) as pool:
        work = [pool.submit(read) for _ in range(12)]
        assert started.wait(5)
        duplicate.wait(0.1)
        release.set()
        entries = [f.result(timeout=5) for f in work]
    assert len(calls) == 1
    assert all(entry is entries[0] for entry in entries)
    obj, data, tag = entries[0]
    assert json.loads(data) == obj
    assert tag == f'"{hashlib.blake2s(data, digest_size=8).hexdigest()}"'
    assert daemon.get_cached_status(ttl_s=0) is not entries[0]
    assert len(calls) == 2


def test_invalidation_during_construction_cannot_resurrect_stale_status():
    old_started = threading.Event()
    release_old = threading.Event()
    calls = []

    def build():
        calls.append(1)
        if len(calls) == 1:
            old_started.set()
            assert release_old.wait(5)
            return {"version": 1}
        return {"version": 2}

    daemon = status_daemon(build)
    with ThreadPoolExecutor(max_workers=3) as pool:
        stale = pool.submit(daemon.get_cached_status)
        try:
            assert old_started.wait(5)
            pool.submit(daemon.invalidate_status_cache).result(timeout=2)
            new = pool.submit(daemon.get_cached_status).result(timeout=2)
            assert new[0] == {"version": 2}
        finally:
            release_old.set()
    assert daemon.get_cached_status() is new
    assert stale.result() is new
    assert len(calls) == 2


@pytest.mark.parametrize("failure", ["exception", "encoding"])
def test_failed_leader_releases_waiters(failure):
    start = threading.Event()
    release = threading.Event()

    def build():
        if not start.is_set():
            start.set()
            assert release.wait(5)
            if failure == "exception":
                raise OSError("transient")
            return {"bad": object()}
        return {"good": True}

    daemon = status_daemon(build)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(daemon.get_cached_status)
        assert start.wait(5)
        follower = pool.submit(daemon.get_cached_status)
        release.set()
        with pytest.raises(OSError if failure == "exception" else TypeError):
            first.result(timeout=3)
        result = follower.result(timeout=3)
    assert result[0] == {"good": True}
    assert daemon.get_cached_status() is result


def test_gzip_reuses_only_the_matching_representation(monkeypatch):
    compress = gzip.compress
    calls = []
    version = [1]

    def tracked(raw, **opts):
        calls.append(raw)
        return compress(raw, **opts)

    monkeypatch.setattr(gzip, "compress", tracked)
    daemon = status_daemon(lambda: {"v": version[0], "payload": "x" * 4096})
    first = daemon.get_cached_status()[1]
    with ThreadPoolExecutor(max_workers=6) as pool:
        outputs = list(pool.map(daemon._gzip_status, [first] * 12))
    assert len(calls) == 1 and all(out is outputs[0] for out in outputs)
    assert gzip.decompress(outputs[0]) == first
    version[0] += 1
    daemon.invalidate_status_cache()
    second = daemon.get_cached_status()[1]
    assert gzip.decompress(daemon._gzip_status(second)) == second != first
    assert gzip.decompress(daemon._gzip_status(first)) == first
    assert gzip.decompress(daemon._gzip_status(second)) == second
    assert calls == [first, second, first]


def test_http_drain_has_exact_json_length_and_never_runs_handler():
    def unexpected(*_args):
        pytest.fail("draining server accepted work")

    with _ThreadingControlServer(("127.0.0.1", 0), unexpected) as server:
        server.begin_drain()
        with socket.create_connection(server.server_address, timeout=2) as client:
            server.handle_request()
            response = http.client.HTTPResponse(client)
            response.begin()
            raw = response.read()
            assert response.status == 503
            assert json.loads(raw) == {"ok": False, "error": "daemon_draining"}
            assert int(response.getheader("Content-Length")) == len(raw)
        assert server.shield_stats()["draining_rejects"] == 1
        assert server.wait_drain(1)


def test_concurrent_agent_start_owns_one_bus_and_respects_close(monkeypatch):
    from chimera_tp.platform import agent_probe
    from chimera_tp.platform.substrate import PlatformSubstrate

    host = object.__new__(PlatformSubstrate)
    host._engine_lock = threading.RLock()
    host._agent_bus = None
    host._engines_closed = False
    host.ephemeral = False
    requests = threading.Barrier(8)
    start = threading.Event()
    release = threading.Event()
    duplicate = threading.Event()
    owners = []

    def create(**options):
        owners.append(options)
        if start.is_set():
            duplicate.set()
        start.set()
        assert release.wait(5)
        return object()

    def read():
        requests.wait(5)
        return host.agent_bus

    monkeypatch.setattr(agent_probe, "AgentHyperBus", create)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [pool.submit(read) for _ in range(8)]
        assert start.wait(5)
        duplicate.wait(0.1)
        release.set()
    assert len(owners) == 1
    assert all(item.result() is host.agent_bus for item in results)
    host._engines_closed = True
    with pytest.raises(RuntimeError, match="substrate_closed"):
        _ = host.agent_bus


def test_pulse_reads_just_the_latest_event(tmp_path):
    store = TelemetryStore(tmp_path / "status.db")
    try:
        assert store.latest_event() is None
        for i in range(30):
            store.log_event("INFO", "PULSE", f"count {i}")
        expected = store.get_dashboard_state(limit=1)["events"][0]
        queries = []
        store._conn.set_trace_callback(queries.append)
        assert store.latest_event() == expected
        assert len(queries) == 1
        assert "FROM events" in queries[0]
        assert "LIMIT 1" in queries[0]
    finally:
        store._conn.close()
