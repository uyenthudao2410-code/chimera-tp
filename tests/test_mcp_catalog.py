"""Stateless discovery must preserve the protocol, sessions and request accounting."""
from __future__ import annotations

import concurrent.futures
import hashlib
import http.client
import json
import threading

import pytest

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine import mcp_catalog

EXPECTED_SHA = "d3ade6ed0d87f39b2c59b7ddfb134ea2ef8f8fa6ecbbcbcf7d152581ac258019"


def body(request_id, method="tools/list"):
    return json.dumps(dict(jsonrpc="2.0", id=request_id, method=method, params={})).encode()


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "akashic.sqlite3"))
    config = OpsConfig(
        role="server", node_name="catalog-test", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[], edge_targets={}, phantom_enabled=False,
    )
    app = ChimeraDaemon(config=config, ops_dir=tmp_path / "ops", auto_seed_on_empty=False)
    try:
        yield app
    finally:
        app.close()


def test_catalog_schema_is_the_original_byte_contract():
    from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS

    assert EAGER_SUPER_TOOLS is mcp_catalog.EAGER_SUPER_TOOLS
    assert len(EAGER_SUPER_TOOLS) == len({t["name"] for t in EAGER_SUPER_TOOLS}) == 6
    # Nano extends documentation only. Pin the complete new representation
    # and prove that stripping the exact addition restores the original contract.
    current = json.dumps(EAGER_SUPER_TOOLS, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(current).hexdigest() == "e53849b7acffb5af1c68260cc87b5d43c14e83e59799de7a4c391859e6c9107d"
    assert len(json.dumps(EAGER_SUPER_TOOLS).encode()) == 10744
    previous = json.loads(current)
    field = previous[1]["inputSchema"]["properties"]["ops"]
    review = "|nano_test_zoom(path)|nano_diff_zoom(path)"
    assert field["description"].count(review) == 1
    field["description"] = field["description"].replace(review, "")
    props = previous[3]["inputSchema"]["properties"]
    anchor = "{path,symbol,sha256,new,section?}|"
    assert props["edits"]["description"].count(anchor) == 1
    props["edits"]["description"] = props["edits"]["description"].replace(anchor, "")
    for index in (2, 3, 4):
        previous[index]["inputSchema"]["properties"]["repo"]["description"] = "Repo root."
    props["resume_draft_id"]["description"] = "Draft ID to resume."
    v51 = json.dumps(previous, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(v51).hexdigest() == "00ca693b856528cd207cbb018fabe3b20c83a9d0abe7d561dc0481b23dd73ea8"
    assert len(json.dumps(previous).encode()) == 10793
    zoom = "|nano_projection(detail:summary)|nano_zoom(query)"
    assert field["description"].count(zoom) == 1
    field["description"] = field["description"].replace(
        zoom, "|nano_projection(path,detail:summary,query?|focus?)",
    )
    v5 = json.dumps(previous, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(v5).hexdigest() == "2a5b4a4368ae0ed6223179587aba5458b1c76a79032fc2732d7e8ad0c5c4fa75"
    assert len(json.dumps(previous).encode()) == 10795
    addition = "|nano_projection(path,detail:summary,query?|focus?)"
    assert field["description"].count(addition) == 1
    field["description"] = field["description"].replace(addition, "")
    canonical = json.dumps(previous, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(canonical).hexdigest() == EXPECTED_SHA
    assert len(json.dumps(previous).encode()) == 10744


@pytest.mark.parametrize("request_id", [0, None, -1, 2**62 + 1, "query-λ"])
def test_cold_and_warm_have_identical_replies(daemon, request_id):
    before = daemon._mcp_post(body(request_id), {})
    assert daemon._omega_spine is None and daemon._catalog_requests == 1
    assert before == (200, {"jsonrpc": "2.0", "id": request_id,
                            "result": {"tools": mcp_catalog.EAGER_SUPER_TOOLS}}, {})
    runtime = daemon.omega_spine
    assert runtime.mcp.status()["stats"]["requests"] == 1
    assert daemon._mcp_post(body(request_id), {}) == before
    assert daemon._catalog_requests == 0 and runtime.mcp.status()["stats"]["requests"] == 2


@pytest.mark.parametrize("message", [
    b"", b"not-json", b'{"method":"tools/list",', b'{"method":"tools/list","id":1}',
    b'{"jsonrpc":"2.0","method":"tools/list"}',
    b'{"jsonrpc":"2.0","method":"tools/list","id":1,"method":"tools/call"}',
    b'{"jsonrpc":"2.0","method":"tools/list","id":"\xff"}',
    b"[" + body(1) + b"]", body(1) + b" " * 4096, body(2, "initialize"),
    body(3, "ping"), body(4, "tools/call"), body(5, "notifications/initialized"),
])
def test_stateful_invalid_and_batch_messages_use_the_dispatcher(message):
    assert mcp_catalog.stateless_listing(message, {}) is None


@pytest.mark.parametrize("header", ["mcp-session-id", "Mcp-Session-Id"])
def test_session_header_forces_dispatch_and_is_echoed(daemon, header):
    status, reply, headers = daemon._mcp_post(body(12), {header: "already-attached"})
    assert status == 200 and reply == mcp_catalog.catalog_reply(12)
    assert headers == {"Mcp-Session-Id": "already-attached"}
    assert daemon._omega_spine is not None and daemon._catalog_requests == 0
    assert daemon.omega_spine.mcp.status()["stats"]["requests"] == 1


def test_concurrent_discovery_and_first_session_count_once(daemon):
    count = 16
    barrier = threading.Barrier(count)

    def run(index):
        barrier.wait(timeout=15)
        return daemon._mcp_post(body(index, "initialize" if index == 7 else "tools/list"), {})

    assert daemon._mcp_post(body(-1), {})[0] == 200 and daemon._omega_spine is None
    with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(run, range(count)))
    for index, (code, reply, headers) in enumerate(results):
        assert code == 200 and reply["id"] == index
        if index == 7:
            assert headers["Mcp-Session-Id"].startswith("mcp_")
        else:
            assert headers == {} and reply == mcp_catalog.catalog_reply(index)
    report = daemon.omega_spine.mcp.status()
    assert report["active_mcp_sessions"] == 1 and daemon._catalog_requests == 0
    assert report["stats"]["requests"] == count + 1 and report["stats"]["tool_calls"] == 0


def test_real_http_role_scope_uses_server_transport_not_arguments(daemon, tmp_path):
    from chimera_tp.omega_spine.nano_guard import restricted_session

    daemon.start()

    def request(message, sid=None):
        conn = http.client.HTTPConnection("127.0.0.1", daemon.http_addr[1], timeout=8)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Mcp-Session-Id"] = sid
        try:
            conn.request("POST", "/mcp", json.dumps(message).encode(), headers)
            with conn.getresponse() as res:
                assert res.status == 200
                return json.loads(res.read()), res.getheader("Mcp-Session-Id")
        finally:
            conn.close()

    def read(**fields):
        args = {"repo": str(tmp_path), "ops": [{"op": "list_files", "path": "."}], **fields}
        return dict(jsonrpc="2.0", id=7, method="tools/call",
                    params={"name": "chimera_xray_batch", "arguments": args})

    def blocked(response):
        assert response["result"]["isError"]
        assert response["result"]["structuredContent"]["error"] == "nano_role_isolation"

    init = json.loads(body(1, "initialize"))
    _, normal = request(init, "untrusted")
    assert normal.startswith("mcp_") and normal != "untrusted"
    with restricted_session("author-only", "author"):
        blocked(request(read())[0])
        blocked(request(read(conversation_id="ordinary"), "unknown")[0])
        blocked(request(read(conversation_id="author-only"), normal)[0])
        blocked(request(read(conversation_id=normal, trusted_mcp=True))[0])
        replies, limited = request([init, read(), read(conversation_id="new")])
        assert limited.startswith("nano-")
        for item in replies[1:]:
            blocked(item)
        blocked(request(read(), limited)[0])
        assert not request(read(), normal)[0]["result"]["isError"]
    blocked(request(read(), limited)[0])
    assert not request(read())[0]["result"]["isError"]

    # A broker can bind a role after initializing an HTTP transport.
    _, other = request(init)
    with restricted_session(normal, "tester"):
        blocked(request(read(), normal)[0])
        blocked(request(read(conversation_id=other), normal)[0])
        blocked(request(read(conversation_id=normal), other)[0])
        assert not request(read(), other)[0]["result"]["isError"]
        batch, _ = request([read(), read(conversation_id=other)], normal)
        assert len(batch) == 2
        for result in batch:
            blocked(result)
    assert not request(read(), normal)[0]["result"]["isError"]


def test_nano_projection_http_is_opt_in_scoped_and_read_only(daemon, tmp_path):
    from chimera_tp.omega_spine.nano_guard import restricted_session

    target = tmp_path / "sample.py"
    target.write_bytes(b"def compute(value):\n    return value + 1\n")
    daemon.start()

    def project(**fields):
        args = {"repo": str(tmp_path), "include_psychic_trailer": False,
                "ops": [{"op": "nano_projection", "path": "sample.py", **fields}]}
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "chimera_xray_batch", "arguments": args}}
        conn = http.client.HTTPConnection("127.0.0.1", daemon.http_addr[1], timeout=12)
        try:
            conn.request("POST", "/mcp", json.dumps(message).encode(), {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                assert response.status == 200
                payload = json.loads(response.read())["result"]["structuredContent"]
                return payload["results"][0] if payload.get("results") else payload
        finally:
            conn.close()

    result = project()
    assert result["ok"] and result["content"] == "1-2 def compute(value):"
    detail = project(focus="compute", sha256=result["sha256"])
    assert detail["cache_hit"] and "value + 1" in detail["content"]
    summary = project(detail="summary", query="COMPUTE", sha256=result["sha256"])
    assert summary["kind"] == "summary" and summary["content"] == "1-2 compute"
    assert summary["matched"] == summary["shown"] == 1
    assert summary["next_offset"] is None and summary["omitted"] == 0
    assert project(query="absent")["matched"] == 0
    one = project(op="nano_zoom", query="COMPUTE")
    assert one["kind"] == "source_lines" and one["content"] == detail["content"]
    assert one["sha256"] == result["sha256"]
    assert project(op="nano_zoom", query="absent")["matched"] == 0
    assert project(focus_outline="compute")["kind"] == "focus_outline"
    assert not project(op="nano_zoom", query="compute", path="../outside.py")["ok"]
    assert not project(op="nano_zoom", query="compute", section=1)["ok"]
    assert not project(detail="invalid")["ok"]
    assert not project(detail="summary", focus="compute")["ok"]
    assert not project(query="x" * 129)["ok"]
    assert not project(path="../outside.py")["ok"]
    with restricted_session("projection-test", "author"):
        assert project()["error"] == "nano_role_isolation"
        assert project(op="nano_zoom", query="compute")["error"] == "nano_role_isolation"
    target.write_bytes(target.read_bytes().replace(b"1", b"2"))
    assert not project(sha256=result["sha256"])["ok"]
    assert "value + 2" in project(focus="compute")["content"]
    assert not project(op="nano_zoom", query="compute", sha256=result["sha256"])["ok"]
    assert "value + 2" in project(op="nano_zoom", query="compute")["content"]


def test_real_http_keep_alive_then_initialize_and_notify(daemon):
    daemon.start()
    conn = http.client.HTTPConnection("127.0.0.1", daemon.http_addr[1], timeout=8)

    def send(payload, **headers):
        conn.request("POST", "/mcp", payload, {"Content-Type": "application/json", **headers})
        with conn.getresponse() as response:
            return response.status, response.read(), response.getheader("Mcp-Session-Id")

    try:
        for request_id in range(3):
            status, raw, sid = send(body(request_id))
            assert status == 200 and sid is None and json.loads(raw) == mcp_catalog.catalog_reply(request_id)
            assert daemon._omega_spine is None
        status, _, sid = send(body(4, "initialize"))
        assert status == 200 and sid.startswith("mcp_")
        session = {"Mcp-Session-Id": sid}
        notification = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
        code, raw, _ = send(notification, **session)
        assert code == 202 and raw == b""
        status, raw, current = send(body(5), **session)
        assert status == 200 and current == sid and json.loads(raw) == mcp_catalog.catalog_reply(5)
        assert daemon.omega_spine.mcp.status()["stats"]["requests"] == 6
    finally:
        conn.close()
