"""Version identity, transport parity, failure behavior and parser equivalence."""
from __future__ import annotations

import ast
import base64
import copy
import json
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
from chimera_tp.platform import syntax_worker
from chimera_tp.platform.client import ChimeraClient
from chimera_tp.platform.source_views import SourceViewError, SourceViews, _unpack


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    roots = []
    for i in range(5):
        root = tmp_path / f"code {i}"
        root.mkdir()
        (root / "a.ts").write_bytes(b"const example = 3\n" * (i + 1))
        (root / "b.js").write_bytes(b"function bar() {}\n")
        roots.append(root.resolve())
    return roots


def use_rpc(monkeypatch, views):
    """Exercise the real RPC decoder and deliberately reverse every result list."""
    server = StreamableMcpServer()
    calls = []

    def post(body, *, initialize=False, notify=False):
        code, result, headers = server.handle_post(
            json.dumps(body).encode(), {"Mcp-Session-Id": views._sid or ""})
        if initialize:
            views._sid = headers["Mcp-Session-Id"]
        if notify:
            assert code == 202
            return None
        assert code == 200
        if isinstance(body, list):
            calls.append(len(body))
            return result[::-1]
        return result

    monkeypatch.setattr(views, "_post", post)
    return calls


@pytest.mark.parametrize("http", [False, True])
def test_five_snapshots_and_select(folders, monkeypatch, http):
    with SourceViews("http://127.0.0.1:9999" if http else None) as client:
        calls = use_rpc(monkeypatch, client) if http else []
        initial = client.query([dict(repo=f, paths=["a.ts", "b.js"]) for f in folders])
        assert all(row["ok"] for row in initial)
        assert [r["summary"]["symbols"] for r in initial] == [2, 3, 4, 5, 6]
        queries = [dict(repo=root, action="pinned", snapshot_id=item["snapshot_id"], select=["a.ts"])
                   for root, item in zip(folders, initial, strict=True)]
        (folders[0] / "a.ts").write_text("const a = 1\nconst b = 2\n")
        result = client.query(queries)
        assert [r["summary"]["symbols"] for r in result] == [1, 2, 3, 4, 5]
        mixed = client.query([dict(queries[1], repo=folders[0]), queries[0]])
        assert mixed[0]["error"] == "snapshot_unavailable" and mixed[1]["ok"]
        refresh = client.query([
            dict(repo=folders[0], action="refresh", snapshot_id=initial[0]["snapshot_id"]),
        ])[0]
        assert refresh["analyzed"] == 1 and refresh["disk_checked"] == 2
        assert refresh["summary"]["symbols"] == 3
        assert client.posts == (4 if http else 0)
        assert calls == ([5, 5, 2, 1] if http else [])
    with pytest.raises(SourceViewError, match="closed"):
        client.query(queries)


def test_sdk_offline_scope_and_server_failure(folders, monkeypatch):
    sdk = object.__new__(ChimeraClient)
    sdk.available = False
    sdk.anchor_url = "http://127.0.0.1:9999"
    with sdk.source_views() as client, sdk.source_views() as other:
        req = [dict(repo=folders[0], paths=["b.js"])]
        row, = client.query(req)
        assert row["ok"] and client.scope != other.scope
        with ThreadPoolExecutor(5) as group:
            reads = [dict(repo=folders[0], snapshot_id=row["snapshot_id"], action="pinned")]
            assert all(out[0]["ok"] for out in group.map(client.query, [reads] * 25))
        assert other.query(reads)[0]["error"] == "snapshot_unavailable"

    sdk.available = True
    with sdk.source_views() as http:
        calls = []

        def failure(*args, **kwargs):
            calls.append(1)
            raise TimeoutError("timeout")

        monkeypatch.setattr(http, "_post", failure)
        with pytest.raises(TimeoutError):
            http.query(req)
        assert calls == [1] and http._store is None and http._sid is None


@pytest.mark.parametrize("address", [
    "https://127.0.0.1:8899", "http://127.0.0.1", "http://127.0.0.1:0",
    "http://name@127.0.0.1:8899", "http://192.0.2.1:80", "http://127.0.0.1:8888/mcp",
    "http://127.0.0.1:8888?different",
])
def test_client_is_loopback_only(address):
    with pytest.raises(ValueError):
        SourceViews(address)


@pytest.mark.parametrize("scope", ["mcp", "mcp-client", "default", "", " x", "s" * 257])
def test_ambiguous_conversation_is_rejected(scope):
    with pytest.raises(ValueError):
        SourceViews(conversation_id=scope)


def test_bad_client_request_fails_before_io(folders):
    with SourceViews() as client:
        for body in ([], {}, [None], [{"repo": "./here"}], [{"op": "file_slice", "repo": folders[0]}],
                     [{"repo": folders[0]}] * 9):
            with pytest.raises(ValueError):
                client.query(body)
        assert not client._store.stats()["frames"]


def test_transport_rejects_truncated_spoofed_or_incomplete_results():
    token = "1" * 32
    expected = {1: ("pinned", token)}
    row = {"op": "source_facts", "ok": True, "action": "pinned", "source": "snapshot",
           "disk_checked": 0, "snapshot_id": token, "snapshot_revision": "2" * 64, "summary": {"files": 1}}
    msg = dict(jsonrpc="2.0", id=1, result=dict(structuredContent=dict(ok=True, results=[row])))
    assert _unpack([msg], expected) == [row]
    for invalid in (None, [], [msg, msg], [dict(msg, id=True)], [dict(msg, error={})],
                    [dict(msg, result={})], [dict(msg, jsonrpc="1.0")]):
        with pytest.raises(SourceViewError):
            _unpack(invalid, expected)
    with pytest.raises(SourceViewError):
        _unpack([msg, msg], {1: ("pinned", token), 2: ("pinned", token)})
    for patch in (dict(snapshot_id="3" * 32), dict(disk_checked=1), dict(source="disk"),
                  dict(action="live"), dict(summary=None), dict(truncated=True), dict(op="other")):
        bad = copy.deepcopy(msg)
        bad["result"]["structuredContent"]["results"][0].update(patch)
        with pytest.raises(SourceViewError):
            _unpack([bad], expected)


def test_full_language_statement_suites_in_isolated_worker():
    snippets = [
        "class Plain:\n    def method(self): pass",
        "if foo:\n    def a(): pass\nelif bar:\n    def b(): pass\nelse:\n    class C: pass",
        "for _ in []:\n    def f(): pass\nelse:\n    def g(): pass",
        "while False:\n    def f(): pass\nelse:\n    def g(): pass",
        "with ctx():\n    def x(): pass",
        "match v:\n    case 1:\n        def one(): pass\n    case _:\n        def other(): pass",
        "try:\n    def a(): pass\nexcept OSError:\n    def b(): pass\n"
        "else:\n    def c(): pass\nfinally:\n    def d(): pass",
        "try:\n    def a(): pass\nexcept* Exception:\n    def b(): pass",
        textwrap.dedent("""
            @dec
            async def coro():
                async with lock:
                    async for x in stream:
                        class Nested:
                            async def act(self): pass
                    else:
                        def end(): pass
        """),
        "message = 'class Fake: def also_fake'\n# def foo\nf = lambda x: x+2",
        "",
    ]
    expected = [sum(isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                    for node in ast.walk(ast.parse(code))) for code in snippets]
    assert all(n > 0 for n in expected[:-2])
    packet = [base64.b64encode(code.encode()).decode() for code in [*snippets, "def (", "x = "]]
    assert syntax_worker.definition_counts(packet) == expected + [-1, -1]


def test_prevalidated_selection_never_resolves_disk_paths(folders, monkeypatch):
    root = folders[0]
    (root / "sub").mkdir()
    (root / "sub" / "more.js").write_text("function a() {}")
    with SourceViews() as client:
        base = client.query([dict(repo=root, paths=["a.ts", "sub/more.js"])])[0]
        q = dict(repo=root, action="pinned", snapshot_id=base["snapshot_id"])
        with monkeypatch.context() as patch:
            patch.setattr(Path, "resolve", lambda *_a, **_k: pytest.fail("historical query hit disk"))
            a, b, c = client.query([
                dict(q, select=["sub\\more.js", "a.ts"]), dict(q, select=["a.ts"]),
                dict(q, select=["sub/more.js", "sub\\more.js"])])
            assert a["ok"] and a["summary"]["files"] == 2 and b["ok"]
            assert c["error"] == "duplicate_path"
        for names in ([], [None], ["../a.ts"], ["sub/more.js", "a.ts", "b.js"], ["other.js"]):
            assert not client.query([dict(q, select=names)])[0]["ok"]
