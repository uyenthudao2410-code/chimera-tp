from concurrent.futures import ThreadPoolExecutor
import http.server
import ssl
import threading
import time
from types import SimpleNamespace

import pytest

from chimera_tp.platform.egress_membrane import EgressMembraneProxy
from chimera_tp.platform.genesis import Rejected, peers, wire
from chimera_tp.platform.genesis.evolution import Evolution
from chimera_tp.platform.genesis.service import Genesis
from chimera_tp.platform.genesis.triad_planner import plan_triad_offload


PHANTOM = "http://127.0.0.1:9789"
DIRECT = "http://192.0.2.5:9780"
FIXTURE_UPSTREAM = "https://fixture.example/read"


def _link(*, ring=1, origin=DIRECT, resolver=lambda pin: PHANTOM):
    pin = {"ring": ring, "url": origin, "key": "peer"}
    auth = SimpleNamespace(id="self", pin=lambda key: dict(pin), seal=lambda *a: ({"sealed": True}, "nonce"))
    def unseal(response, *, expected_peer, reply_to):
        assert expected_peer == "peer" and reply_to == "nonce"
        if response is None or response.get("invalid"):
            raise Rejected("invalid_signature", 403)
        return pin, {"action": "heartbeat", "body": {"served": response["served"]}}
    auth.unseal = unseal
    link = object.__new__(peers.PeerLink)
    link.s = SimpleNamespace(mode="federated", auth=auth, discovery=None, phantom_route_resolver=resolver)
    link.last_route_kind = {}
    link._routes_lock = threading.Lock()
    return link


def test_phantom_first_transport_failure_only_fallback(monkeypatch):
    calls = []
    def exchange(url, *, body, timeout):
        calls.append(url)
        assert body == {"sealed": True}
        if url.startswith(PHANTOM) and len(calls) == 2:
            raise Rejected("peer_unavailable", 503)
        return {"served": url}
    monkeypatch.setattr(peers, "exchange", exchange)
    link = _link()
    endpoint = "/v1/genesis/peer"
    assert link.call("peer", "heartbeat", {}) == {"served": PHANTOM + endpoint}
    assert link.route_snapshot() == {"peer": "phantom"}
    assert link.call("peer", "heartbeat", {}) == {"served": DIRECT + endpoint}
    assert link.route_snapshot() == {"peer": "direct"}
    assert calls == [PHANTOM + endpoint, PHANTOM + endpoint, DIRECT + endpoint]


@pytest.mark.parametrize("reason", ["peer_http_401", "peer_http_403", "peer_tls_error", "peer_invalid_response", "invalid_signature"])
def test_auth_and_response_failures_do_not_retry(monkeypatch, reason):
    calls = []
    def exchange(url, **kw):
        calls.append(url)
        if reason == "invalid_signature":
            return {"invalid": True}
        raise Rejected(reason, 502)
    monkeypatch.setattr(peers, "exchange", exchange)
    link = _link()
    with pytest.raises(Rejected, match=reason):
        link.call("peer", "heartbeat", {})
    assert calls == [PHANTOM + "/v1/genesis/peer"] and not link.route_snapshot()


@pytest.mark.parametrize("origin,ring,result", [(DIRECT, 2, None), ("https://peer.example:9780", 1, None),
                                                 (DIRECT, 1, "http://[::1]:9789")])
def test_phantom_eligibility(origin, ring, result):
    def resolver(pin):
        assert ring == 1 and origin == DIRECT
        return "http://[::1]:9789"
    link = _link(ring=ring, origin=origin, resolver=resolver)
    assert link._resolve_phantom_origin(link.s.auth.pin("peer")) == result
    if result:
        for bad in (PHANTOM + "/", PHANTOM + "?", PHANTOM + "#", "http://u@127.0.0.1:9789",
                    "http://localhost:9789", "https://127.0.0.1:9789", "http://127.0.0.1:0"):
            link.s.phantom_route_resolver = lambda pin: bad
            assert link._resolve_phantom_origin(link.s.auth.pin("peer")) is None


def test_forward_uses_same_phantom_transport_after_authorization(monkeypatch):
    link = _link()
    link.s.members = SimpleNamespace(elect=lambda rows: {"primary": "self", "standby": None})
    link.s.rows = lambda: []
    calls = []
    def exchange(url, *, body, timeout):
        calls.append(url)
        assert body == {"sender": "caller", "box": "fixture"}
        if url.startswith(PHANTOM):
            raise Rejected("peer_unavailable", 503)
        return {"served": "forwarded"}
    monkeypatch.setattr(peers, "exchange", exchange)
    payload = {"destination": "peer", "wire": {"sender": "caller", "box": "fixture"}, "timeout": 1}
    with pytest.raises(Rejected, match="personal_hub_required"):
        link.forward({"key": "caller", "ring": 2}, payload)
    assert calls == []
    assert link.forward({"key": "caller", "ring": 1}, payload) == {"wire": {"served": "forwarded"}}
    assert link.route_snapshot() == {"peer": "direct"}
    assert calls == [p + "/v1/genesis/peer" for p in (PHANTOM, DIRECT)]


def test_tls_pinned_link_does_not_use_discovery_hub_or_plaintext(monkeypatch):
    link = _link(origin="https://peer.example:9780")
    link.s.discovery = SimpleNamespace(route=lambda pin: pytest.fail("discovery must not run"))
    link._via_hub = lambda *a: pytest.fail("hub must not run")
    calls = []
    def exchange(url, **kw):
        calls.append(url)
        raise Rejected("peer_unavailable", 503)
    monkeypatch.setattr(peers, "exchange", exchange)
    with pytest.raises(Rejected, match="peer_unavailable"):
        link.call("peer", "heartbeat", {})
    assert calls == ["https://peer.example:9780/v1/genesis/peer"]


def test_wire_distinguishes_tls_json_and_socket_errors(monkeypatch):
    class FakeSocket:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def sendall(self, data):
            pass
    def fail(exc):
        def raising(*a, **kw):
            raise exc
        return raising
    monkeypatch.setattr(wire.socket, "create_connection", lambda *a, **kw: FakeSocket())
    monkeypatch.setattr(wire.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=fail(ssl.SSLError())))
    with pytest.raises(Rejected, match="peer_tls_error"):
        wire.exchange("https://peer.example/v1/genesis/peer")
    monkeypatch.setattr(wire, "receive", lambda sock: SimpleNamespace(data=b"invalid json"))
    with pytest.raises(Rejected, match="peer_invalid_response"):
        wire.exchange("http://peer.example/v1/genesis/peer")
    monkeypatch.setattr(wire.socket, "create_connection", fail(TimeoutError()))
    with pytest.raises(Rejected, match="peer_unavailable"):
        wire.exchange("http://peer.example/v1/genesis/peer")


def _node(name, *, tensor=None, **row):
    return {"id": name, "name": name, "ring": 1, "online": True, "local": False, "rtt_ms": 2,
            "tensor": {"os": "windows", "arch": "amd64", "tools": ["pytest"], "power": "daytime",
                       "cpu_threads": 8, "cpu_pct": 12, "free_ram_gb": 8, "temp_c": 52, "idle_s": 20,
                       **(tensor or {})}, **row}


def test_triad_advisory_soft_ranking_and_hard_guards():
    rows = [_node("self", local=True), _node("other-win", rtt_ms=6), _node("DaoChienThang"),
            _node("svhome", rtt_ms=1, tensor={"cpu_threads": 4, "os": "linux", "arch": "arm64",
                                              "free_ram_gb": 2, "tools": []}),
            _node("warm-busy", rtt_ms=0, tensor={"cpu_pct": 36, "temp_c": 70, "idle_s": 14}),
            _node("project-offline", ring=2, online=False, tensor={"temp_c": None, "power": "battery"})]
    result = plan_triad_offload(rows)
    assert result["advisory_only"] and not result["dispatch_performed"]
    assert result["recommended"]["id"] == "DaoChienThang"
    blocked = {row["id"]: set(row["blocked_reasons"]) for row in result["blocked"]}
    assert blocked["svhome"] == {"weak_cpu_threads", "abi_os_mismatch", "abi_arch_mismatch", "ram_below_reserve",
                                 "ram_below_min", "missing_tools:pytest"}
    assert blocked["warm-busy"] == {"cpu_busy", "thermal_guard", "peer_not_idle"}
    assert blocked["project-offline"] == {"offline", "not_ring_1", "battery_power", "telemetry_incomplete"}
    svc = object.__new__(Genesis)
    svc.rows = lambda: rows
    assert svc.dispatch("GET", "/v1/genesis/triad-plan", {}) == result
    assert svc.dispatch("POST", "/v1/genesis/triad-plan", {"min_idle_s": 30})["recommended"] is None
    with pytest.raises(Rejected, match="invalid_max_temp_c"):
        svc.dispatch("POST", "/v1/genesis/triad-plan", {"max_temp_c": 71})


def test_friction_proposals_bounded_deduplicated_and_not_activated():
    svc = object.__new__(Genesis)
    auth = {}
    svc.evolution = evo = Evolution(auth)
    for _ in range(27):
        evo.observe("private-key-label", ms=501, error="fixture error")
    data = svc.dispatch("POST", "/v1/genesis/friction-proposals", {})
    assert not data["auto_activated"]
    assert {p["kind"]: p["count"] for p in data["proposals"]} == {"cache_hot_key": 25, "latency_investigation": 27}
    assert all(p["state"] == "shadow" and not p["auto_activated"] for p in data["proposals"])
    assert svc.dispatch("POST", "/v1/genesis/friction-proposals", {}) == data
    for i in range(300):
        evo.observe(f"fixture {i}")
    snapshot = evo.snapshot()
    assert len(evo._friction_counts) == 256
    assert snapshot["friction_proposal_count"] == 2
    assert "private-key-label" not in str(snapshot) and "fixture error" not in str(snapshot)
    assert snapshot["cache_entries"] == 0 and snapshot["proposals"] == [] and not auth


def test_cooperative_etag_partition_and_429_cooldown():
    proxy = EgressMembraneProxy()
    calls = []
    def transport(method, url, headers, timeout):
        calls.append((method, dict(headers)))
        if url.endswith("/limited"):
            return 429, [("Retry-After", "999")], b"slow down"
        if headers.get("if-none-match") == '"token"':
            return 304, [("Cache-Control", "max-age=50")], b""
        return 200, [("ETag", '"token"'), ("Cache-Control", "max-age=0")], b"" if method == "HEAD" else b"data"
    opts = {"_transport": transport, "allowlist": ["fixture.example"], "require_allowlist": True}
    result = proxy.cooperative_fetch(FIXTURE_UPSTREAM, **opts)
    assert result["body"] == b"data"
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM, **opts)["status"] == 200
    assert calls[-1][1]["if-none-match"] == '"token"'
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM, **opts)["body"] == b"data"
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM, method="HEAD", **opts)["body"] == b""
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM, headers={"Accept": "text/plain"}, **opts)["body"] == b"data"
    assert len(calls) == 4
    assert proxy.cooperative_fetch("https://fixture.example/limited", **opts)["status"] == 429
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM, **opts)["error"] == "cooperative_cooldown"
    cooldown = proxy.export_cooldowns()
    assert 599 < cooldown["fixture.example"] <= 600
    assert not proxy.import_cooldowns({"Fixture.Example.": 5, "127.0.0.1": 40, "invalid/host": 6})
    assert proxy.import_cooldowns({"second.example": 1}) == 1
    assert 4 < proxy.export_cooldowns()["second.example"] <= 5
    st = proxy.stats()["l7_cooperative"]
    assert (st["hits"], st["etag_304"], st["cooldown_short_circuits"]) == (1, 1, 1)


@pytest.mark.parametrize("header", ["Authorization", "Cookie", "X-Api-Key", "X-Auth-Token", "X-Custom-Credential", "Range", "Cache-Control"])
def test_sensitive_requests_never_coalesce_even_with_identical_headers(header):
    proxy = EgressMembraneProxy()
    both, release = threading.Event(), threading.Event()
    calls = []
    def transport(*args):
        calls.append(1)
        if len(calls) == 2:
            both.set()
        assert release.wait(3)
        return 200, [], b"data"
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(proxy.cooperative_fetch, FIXTURE_UPSTREAM,
                            headers={header: "no-cache" if header == "Cache-Control" else "fixture"},
                            _transport=transport) for _ in range(2)]
        try:
            assert both.wait(2)
        finally:
            release.set()
        assert all(job.result()["ok"] for job in jobs)
    assert proxy.stats()["l7_cooperative"]["cache_entries"] == 0


@pytest.mark.parametrize("response_headers,expected_calls", [([], 1), ([("Cache-Control", "private")], 2),
                                                            ([("Cache-Control", "no-store")], 2),
                                                            ([("Set-Cookie", "fixture")], 2)])
def test_cooperative_singleflight_releases_only_public_result(response_headers, expected_calls):
    proxy = EgressMembraneProxy()
    begun, release = threading.Event(), threading.Event()
    calls = []
    def transport(*args):
        calls.append(1)
        begun.set()
        assert release.wait(3)
        return 200, response_headers, b"data"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(proxy.cooperative_fetch, FIXTURE_UPSTREAM, _transport=transport)
        assert begun.wait(2)
        second = pool.submit(proxy.cooperative_fetch, FIXTURE_UPSTREAM, _transport=transport)
        deadline = time.monotonic() + 2
        try:
            while proxy.stats()["l7_cooperative"]["requests"] < 2 and time.monotonic() < deadline:
                time.sleep(0.001)
        finally:
            release.set()
        assert first.result()["body"] == second.result()["body"] == b"data"
    assert len(calls) == expected_calls


def test_cooperative_cache_weight_and_entry_limits():
    proxy = EgressMembraneProxy()
    def small(*args):
        return 200, [], b"x"
    def large(*args):
        return 200, [], b"x" * 400_000
    for i in range(140):
        assert proxy.cooperative_fetch(f"{FIXTURE_UPSTREAM}?small={i}", _transport=small)["ok"]
    assert proxy.stats()["l7_cooperative"]["cache_entries"] == 128
    for i in range(16):
        assert proxy.cooperative_fetch(f"{FIXTURE_UPSTREAM}?large={i}", _transport=large)["ok"]
    assert proxy.stats()["l7_cooperative"]["cache_bytes"] <= 4 * 1024**2


@pytest.mark.parametrize("rejected_ip", ["127.0.0.1", "169.254.169.254", "10.0.0.1", "239.1.2.3", "ff0e::1"])
def test_cooperative_rejects_nonpublic_dns_without_attempting_connection(monkeypatch, rejected_ip):
    import chimera_tp.platform.egress_membrane as module
    proxy = EgressMembraneProxy(custom_resolver=lambda host: [rejected_ip])
    monkeypatch.setattr(module.socket, "create_connection", lambda *a, **kw: pytest.fail("private connect"))
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM)["error"] == "nonpublic_target"


def test_cooperative_checks_connected_peer_before_sending(monkeypatch):
    class UnexpectedPeer:
        closed = False
        def getpeername(self):
            return ("127.0.0.1", 443)
        def close(self):
            self.closed = True
        def sendall(self, data):
            pytest.fail("sent to a private address")
    proxy = EgressMembraneProxy()
    raw = UnexpectedPeer()
    def dial(host, port, **kw):
        assert kw["public_unicast_only"] and not kw["allow_peer_failover"] and not kw["allow_standby"]
        return raw, "8.8.8.8", "direct", 1
    monkeypatch.setattr(proxy, "_hedged_connect", dial)
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM)["status"] == 403 and raw.closed


def test_cooperative_redirect_from_http_fixture_is_not_followed():
    paths = []
    class Upstream(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/not-followed")
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *a):
            pass
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            proxy = EgressMembraneProxy()
            url = f"http://127.0.0.1:{server.server_port}/redirect"
            assert proxy.cooperative_fetch(url)["status"] == 403
            assert proxy.cooperative_fetch(url, _allow_loopback_for_test=True)["status"] == 302
            assert paths == ["/redirect"]
        finally:
            server.shutdown()
            thread.join(2)


def test_cooperative_rejects_dlp_userinfo_and_unallowlisted_hosts():
    proxy = EgressMembraneProxy()
    opts = {"_transport": lambda *a: pytest.fail("unexpected transport")}
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM, require_allowlist=True, **opts)["status"] == 403
    assert proxy.cooperative_fetch("https://name@fixture.example/read", **opts)["status"] == 400
    assert proxy.cooperative_fetch("file:///fixture", **opts)["status"] == 400
    # A generated fixture token, not an actual credential.
    assert proxy.cooperative_fetch(FIXTURE_UPSTREAM + "?token=ghp_" + "0" * 24, **opts)["status"] == 403
    assert proxy.stats()["l7_cooperative"]["dlp_blocked"] == 1
