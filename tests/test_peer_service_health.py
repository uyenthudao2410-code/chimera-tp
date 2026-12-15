"""Host admission must distinguish a live listener from a healthy service."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from chimera_tp.platform import peer_guard as guard


def test_registry_only_reports_presence_without_a_ready_probe(tmp_path, monkeypatch):
    from chimera_tp.platform import discovery

    registry = discovery.AppRegistry(tmp_path / "apps.json")
    registry.link_entry("idle", {"port": 3300})
    registry.register_live({"app": "direct", "port": 3301})
    leases = {"leased": dict(app="leased", pid=12345, port=3302)}
    monkeypatch.setattr(discovery, "_local_autoload_apps", lambda *args: leases)
    monkeypatch.setattr("socket.create_connection", lambda *args: pytest.fail("no synchronous HTTP in registry"))
    apps = {row["app"]: row for row in registry.list_apps()}
    assert {key: row["presence_basis"] for key, row in apps.items()} == {
        "idle": "none", "direct": "heartbeat", "leased": "process_lease"}
    assert all(row["http_ready"] is None for row in apps.values())
    assert apps["leased"]["online"] and apps["direct"]["online"] and not apps["idle"]["online"]
    assert registry.list_apps(stale_after_s=-1)[0]["presence_basis"] == "none"


@pytest.fixture
def endpoint():
    state = dict(code=200, body=b'{"ok":true}', mime="application/json; charset=utf-8", paths=[])

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            state["paths"].append(self.path)
            self.send_response(state["code"])
            self.send_header("Content-Type", state["mime"])
            self.send_header("Content-Length", str(state.get("length", len(state["body"]))))
            self.end_headers()
            self.wfile.write(state["body"])

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:%s/health?lite=1" % server.server_port, state
        finally:
            server.shutdown()
            thread.join(2)


@pytest.mark.parametrize("body", [
    b'{"ok":false}', b'{"ok":0}', b'{"ok":"true"}', b'{"ok":null}', b"{}", b"[]",
    b'{"ok":true', b"", b'{"ok":false,"ok":true}', b'{"ok":true,"ms":NaN}',
    b'{"ok":true,"ms":1e999}', b'{"ok":true,"nested":{"ms":-1e999}}',
])
def test_failed_or_unverifiable_json_defers_admission(endpoint, body):
    url, state = endpoint
    state.update(body=body)
    with pytest.raises(guard.AdmissionDeferred) as error:
        guard._service_p95(url, guard._config({}), time.monotonic())
    assert error.value.reason in {"service_unhealthy", "service_unverified"}
    assert state["paths"] == ["/health?lite=1"]
    assert "body" not in json.dumps(error.value.as_dict())


def test_timing_receipt_is_bounded_and_has_no_body(endpoint):
    url, state = endpoint
    state.update(body=b'{"ok":true,"other":"not in receipt"}')
    row = guard._service_timing(url, guard._config({"service_samples": 5}), time.monotonic())
    assert state["paths"] == ["/health?lite=1"] * 5
    assert row["samples"] == 5 and 0 < row["p50"] <= row["p95"] <= row["p99"] == row["max"]
    assert "not in receipt" not in json.dumps(row)


def test_non_json_health_remains_compatible(endpoint):
    url, state = endpoint
    state.update(body=b"ok", mime="text/plain")
    assert guard._service_p95(url, guard._config({"service_samples": 2}), time.monotonic()) > 0
    assert len(state["paths"]) == 2


def test_truncated_json_does_not_pass_on_valid_prefix(endpoint):
    url, state = endpoint
    state["length"] = len(state["body"]) + 3
    with pytest.raises(guard.AdmissionDeferred):
        guard._service_p95(url, guard._config({}), time.monotonic())


@pytest.mark.parametrize("body", [b"failed", b"", b"503 OK", b'{"ok":false}', b"<html>not ready</html>"])
def test_plain_text_requires_affirmative_response(endpoint, body):
    url, state = endpoint
    state.update(body=body, mime="text/plain")
    with pytest.raises(guard.AdmissionDeferred):
        guard._service_p95(url, guard._config({}), time.monotonic())


@pytest.mark.parametrize("fault", ["oversize", "html", "slow"])
def test_unexpected_payload_or_status_is_not_health(endpoint, fault):
    url, state = endpoint
    if fault == "oversize":
        state.update(body=b'{"ok":true}' + b" " * (256 << 10))
    elif fault == "html":
        state.update(body=b"<html>landing page</html>", mime="text/html")
    else:
        state.update(code=503)
    with pytest.raises(guard.AdmissionDeferred):
        guard._service_p95(url, guard._config({}), time.monotonic())


@pytest.mark.parametrize("service", [{}, {"one": -1}, {"one": float("nan")}, {"one": True}, {"one": 10**400}])
def test_missing_and_nonfinite_readings_refuse_admission(service):
    health = dict(sample_age_s=1, available_ram_mib=6000, available_disk_mib=30000,
                  load1=.1, temp_c=50, psi_some_avg10={"memory": 0, "cpu": 0, "io": 0},
                  service_p95_ms=service, samples_per_service=5, limits={})
    cfg = guard._config({})
    if service:
        health["service_p95_ms"] = dict.fromkeys(cfg["service_urls"], service["one"])
    assert guard._decision(cfg, health, True) == "service_unverified"


@pytest.mark.parametrize("limits", [None, [], "unavailable"])
def test_invalid_cgroup_evidence_is_a_deferral(limits):
    cfg = guard._config({})
    health = dict(sample_age_s=1, available_ram_mib=6000, available_disk_mib=30000,
                  load1=.1, temp_c=50, psi_some_avg10={"memory": 0, "cpu": 0, "io": 0},
                  service_p95_ms=dict.fromkeys(cfg["service_urls"], 1),
                  samples_per_service=cfg["service_samples"], limits=limits)
    assert guard._decision(cfg, health, True) == "limits_unavailable"
