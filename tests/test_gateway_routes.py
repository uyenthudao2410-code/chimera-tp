"""Affinity may reorder a marked candidate, never invent or unmark one."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from chimera_tp.platform import gateway_routes as routes
from chimera_tp.platform.substrate import PlatformSubstrate

PEER = "http://127.0.0.1:9790/v1/openai"
LOCAL = "http://127.0.0.1:12500"
HOP = {"X-Chimera-OpenAI-Hop": "1"}


@pytest.fixture()
def host():
    value = object.__new__(PlatformSubstrate)
    value.daemon = SimpleNamespace(
        http_addr=("0.0.0.0", 9780),
        config=SimpleNamespace(peer_ipv4="127.0.0.1", tquota_relay_url=LOCAL),
        active_edge_peer_base=lambda: PEER.removesuffix("/v1/openai"),
    )
    value.ephemeral = False
    value.registry = SimpleNamespace(list_apps=lambda: [])
    value._openai_models_lock = threading.Lock()
    value._openai_models_cache = []
    value._openai_models_ts = 0.0
    value._openai_models_refreshing = False
    value._openai_model_routes = {"test": (PEER, time.monotonic() + 180)}
    return value


@pytest.mark.parametrize("marker", ["X-Chimera-OpenAI-Hop", "X-chimera-openai-hop", "X-CHIMERA-OPENAI-HOP"])
@pytest.mark.parametrize("raw", ["1", " 1 ", "0", ""])
def test_hop_blocks_an_affinity_relay(host, marker, raw):
    assert routes.discover(host, {marker: raw}, "test") == [(LOCAL, {})]


def test_first_hop_and_override_keep_their_role(host):
    assert routes.discover(host, {}, "test") == [(PEER, HOP), (LOCAL, {})]
    override = "http://localhost:9444"
    assert routes.discover(host, {"x-chimera-upstream": override}, "test") == [
        (override, {}), (PEER, HOP), (LOCAL, {}),
    ]
    assert routes.discover(host, {"X-Chimera-Upstream": PEER}, "test") == [(PEER, HOP), (LOCAL, {})]
    assert routes.discover(host, {**HOP, "X-Chimera-Upstream": PEER}, "test") == [(LOCAL, {})]


def test_changing_peer_or_expiry_revalidates_affinity(host):
    host.daemon.active_edge_peer_base = lambda: "http://127.0.0.1:9999"
    current = "http://127.0.0.1:9999/v1/openai"
    assert routes.discover(host, {}, "test") == [(LOCAL, {}), (current, HOP)]
    host._openai_model_routes["test"] = (current, time.monotonic() - 1)
    assert routes.discover(host, {}, "test") == [(LOCAL, {}), (current, HOP)]
    host.daemon.config.peer_ipv4 = ""
    assert routes.discover(host, {}, "test") == [(LOCAL, {})]


@pytest.mark.parametrize("name", ["localhost", "127.0.0.1", "[::1]", "0.0.0.0", "[::ffff:127.0.0.1]"])
def test_self_route_cannot_be_supplied_by_registry_config_or_override(host, name):
    target = f"http://{name}:9780/v1/openai"
    host.daemon.active_edge_peer_base = lambda: target.removesuffix("/v1/openai")
    host.daemon.config.tquota_relay_url = target
    host.registry.list_apps = lambda: [
        {"port": "bad", "capabilities": ["openai"]}, {"port": 9780, "adapter": {"role": "openai_gateway"}},
    ]
    assert routes.discover(host, {"X-Chimera-Upstream": target}, "test") == []


def test_untrusted_override_and_peer_cannot_publish_or_borrow_merged_cache(host, monkeypatch):
    cached = [{"id": "other-host"}]
    host._openai_models_ts = time.monotonic()
    host._openai_models_cache = cached
    previous = host._openai_model_routes.copy()
    calls = []

    def scan(_, hdr):
        calls.append(hdr)
        return [{"id": "local"}], {}

    monkeypatch.setattr(routes, "_scan", scan)
    for headers in (HOP, {"X-Chimera-Upstream": LOCAL}):
        assert routes.catalog(host, headers)[1]["data"] == [{"id": "local"}]
        assert host._openai_model_routes == previous
        assert host._openai_models_cache is cached
    assert routes.catalog(host, {})[1]["data"] == cached
    assert len(calls) == 2


def test_swr_reserves_one_worker_and_unwedges_on_start_error(host, monkeypatch):
    host._openai_models_ts = time.monotonic() - 90
    host._openai_models_cache = [{"id": "prior"}]

    def fail(_):
        raise RuntimeError("no thread")

    monkeypatch.setattr(threading.Thread, "start", fail)
    assert routes.catalog(host, {})[1]["chimera_cache"] == "stale"
    assert not host._openai_models_refreshing
    waiting = []
    monkeypatch.setattr(threading.Thread, "start", lambda worker: waiting.append(worker))
    monkeypatch.setattr(routes, "_scan", lambda *_: ([{"id": "new"}], {"new": (LOCAL, time.monotonic() + 1)}))
    for _ in range(20):
        assert routes.catalog(host, {})[1]["chimera_cache"] == "stale_revalidating"
    assert len(waiting) == 1
    waiting[0].run()
    assert routes.catalog(host, {})[1]["data"] == [{"id": "new"}]
    assert list(host._openai_model_routes) == ["new"]


def test_cold_discovery_has_one_owner_and_explicit_backpressure(host, monkeypatch):
    def refresh(*_):
        assert routes.catalog(host, {}) == (503, {"error": "model_discovery_busy"})
        raise ValueError("interrupted")

    monkeypatch.setattr(routes, "_scan", refresh)
    with pytest.raises(ValueError, match="interrupted"):
        routes.catalog(host, {})
    assert not host._openai_models_refreshing
