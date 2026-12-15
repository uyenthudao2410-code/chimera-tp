"""Peer discovery and dashboard pulses share work inside one cache lifetime."""
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from chimera_tp.platform import substrate


def platform():
    host = object.__new__(substrate.PlatformSubstrate)
    host.registry = SimpleNamespace(list_apps=lambda: [{"app": "local", "online": True}])
    host.daemon = SimpleNamespace(
        config=SimpleNamespace(peer_ipv4="127.0.0.1", peer_name="neighbor"),
        active_edge_peer_base=lambda: "http://127.0.0.1:9999",
    )
    host.ephemeral = False
    host._peer_apps_lock = threading.Lock()
    host._peer_apps_refresh = None
    host._peer_apps_ts = -100.0
    host._peer_apps_cache = []
    host._peer_apps_retry = 0.0
    host._pulse_cache_lock = threading.Lock()
    host._pulse_cache_ts = -100.0
    host._pulse_cache_val = None
    host._pulse_refresh = None
    host._pulse_beat = 0
    return host


def burst(call, n=12):
    ready = threading.Barrier(n)
    def task(_):
        ready.wait(3)
        return call()
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(task, range(n)))


@pytest.mark.parametrize("reply", [
    b'{"apps":[{"app":"remote","online":true}]}',
    b'{"apps":[null]}', b'{"apps":{}}', b'{"ok":false,"apps":[{"app":"unverified"}]}',
    b"not JSON", b"timeout",
])
def test_peer_discovery_collapses_a_burst_and_backs_off_on_invalid_replies(monkeypatch, reply):
    host = platform()
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        assert timeout <= 1.5
        time.sleep(.08)
        if reply == b"timeout":
            raise TimeoutError()
        return io.BytesIO(reply)

    monkeypatch.setattr(substrate, "direct_opener", lambda: SimpleNamespace(open=fetch))
    good = b'"remote"' in reply
    snapshots = burst(host.merged_apps)
    snapshots.append(host.merged_apps())
    assert calls == ["http://127.0.0.1:9999/v1/apps/list?view=registry"]
    for entries in snapshots:
        assert [a["app"] for a in entries] == (["local", "remote"] if good else ["local"])
    assert host._peer_apps_refresh is None
    if good:
        snapshots[0][1]["app"] = "mutated"
        assert host.merged_apps()[1]["app"] == "remote"
    else:
        assert host._peer_apps_ts == -100.0
        host._peer_apps_retry = 0.0
        host.merged_apps()
        assert len(calls) == 2


def test_slow_discovery_is_not_holding_the_local_registry_or_cache(monkeypatch):
    host = platform()
    host._peer_apps_ts = time.monotonic() - 12
    host._peer_apps_cache = [{"app": "last", "online": True}]
    started, release = threading.Event(), threading.Event()
    def fetch(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return io.BytesIO(b'{"ok":true,"apps":[]}')
    monkeypatch.setattr(substrate, "direct_opener", lambda: SimpleNamespace(open=fetch))
    with ThreadPoolExecutor(2) as pool:
        leader = pool.submit(host.merged_apps)
        try:
            assert started.wait(1)
            follower = pool.submit(host.merged_apps).result(1)
            assert [a["app"] for a in follower] == ["last", "local"]
        finally:
            release.set()
        assert [a["app"] for a in leader.result(2)] == ["local"]
    assert host._peer_apps_cache == []


def test_registry_view_skips_unrelated_work_and_preserves_default_response():
    from urllib.parse import urlparse

    host = platform()
    host.daemon.http_addr = ("localhost", 9780)
    host.egress = SimpleNamespace(addr=("localhost", 9781))
    lookups = []
    host.port_scanner = SimpleNamespace(scan=lambda **kw: lookups.append(kw) or [])
    route = "/v1/apps/list"
    status, compact = host.handle_get(urlparse(route + "?view=registry"), {})
    assert status == 200 and compact == {"ok": True, "apps": host.registry.list_apps()}
    assert not lookups
    status, normal = host.handle_get(urlparse(route), {})
    assert status == 200 and normal == {**compact, "unlinked_ports": []}
    assert len(lookups) == 1


def test_expired_peer_cannot_be_reported_as_live_after_outage(monkeypatch):
    host = platform()
    host._peer_apps_cache = [{"app": "stale", "online": True}]
    host._peer_apps_ts = time.monotonic() - 60
    monkeypatch.setattr(substrate, "direct_opener", lambda: SimpleNamespace(
        open=lambda *args, **kwargs: io.BytesIO(b'{"ok":false}')))
    for _ in range(2):
        assert host.merged_apps() == host.registry.list_apps()
    assert host._peer_apps_cache == []


def test_pulses_share_metrics_but_not_heartbeat_numbers():
    host = platform()
    calls = []
    def collect(now):
        calls.append(now)
        time.sleep(.08)
        return {"apps_online": 2}
    host._collect_pulse = collect
    values = burst(host.pulse_summary)
    assert sorted(row["heartbeat"] for row in values) == list(range(1, 13))
    assert all(row["apps_online"] == 2 for row in values)
    assert len(calls) == 1 and host._pulse_refresh is None
    values[0]["apps_online"] = 0
    assert host.pulse_summary() == {"apps_online": 2, "heartbeat": 13}


def test_topology_change_during_pulse_cannot_publish_stale_values():
    host = platform()
    calls = []
    started, release = threading.Event(), threading.Event()
    def collect(now):
        calls.append(now)
        if len(calls) == 1:
            started.set()
            assert release.wait(3)
            return {"apps_online": 1}
        return {"apps_online": 3}
    host._collect_pulse = collect
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(host.pulse_summary)
        try:
            assert started.wait(2)
            host._invalidate_pulse()
            fresh = pool.submit(host.pulse_summary).result(1)
        finally:
            release.set()
        assert first.result(2)["apps_online"] == fresh["apps_online"] == 3
    assert host.pulse_summary()["apps_online"] == 3 and len(calls) == 2


def test_failed_collection_releases_waiters():
    host = platform()
    def fail(_):
        raise RuntimeError("failed probe")
    host._collect_pulse = fail
    with pytest.raises(RuntimeError, match="failed probe"):
        host.pulse_summary()
    assert host._pulse_refresh is host._pulse_cache_val is None
    host._collect_pulse = lambda _: {"apps_online": 4}
    assert host.pulse_summary()["apps_online"] == 4
