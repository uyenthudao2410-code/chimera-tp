"""Check snapshot lifetimes, MCP scope, limits and mode isolation."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from chimera_tp.omega_spine import source_facts as api
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


@pytest.fixture
def case(monkeypatch, tmp_path):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    root = tmp_path.resolve()
    (root / "a.ts").write_text("const name = 123\n")
    server = StreamableMcpServer()
    return root, server


def read(server, root, spec, scope="source-test", **opts):
    result = server.call_tool("chimera_xray_batch", {
        "repo": str(root), "conversation_id": scope,
        "ops": [{"op": "source_facts", **spec}], **opts,
    })
    assert len(result["results"]) == 1
    return result["results"][0]


@pytest.mark.parametrize("mode", ["shadow", "legacy", "", "wrong"])
def test_only_lab_can_initialize(case, monkeypatch, mode):
    root, server = case
    monkeypatch.setenv("CHIMERA_BATCH_MODE", mode)
    reply = read(server, root, {"paths": ["a.ts"]})
    assert reply["error"] == "source_facts_requires_lab"
    assert server._source_facts is None


def test_mcp_scope_and_mutable_results(case, monkeypatch):
    root, server = case
    sub = root / "other"
    sub.mkdir()
    row = read(server, root, {"paths": ["a.ts"], "literals": ["name"]})
    assert row["ok"] and row["source"] == "disk"
    spec = {"snapshot_id": row["snapshot_id"], "action": "pinned"}
    for other, folder, scope in [(server, root, "another"), (server, sub, "source-test"),
                                 (StreamableMcpServer(), root, "source-test")]:
        assert read(other, folder, spec, scope)["error"] == "snapshot_unavailable"
    assert read(server, root, {"snapshot_id": "x" * 32, "action": "pinned"})["error"] == "snapshot_unavailable"
    row["summary"]["literal_counts"]["name"] = 55
    first = read(server, root, spec)
    assert first["summary"]["literal_counts"]["name"] == 1
    first["summary"]["symbols"] = 1000
    assert read(server, root.as_posix(), spec)["summary"]["symbols"] == 1
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "legacy")
    assert read(server, root, spec)["error"] == "source_facts_requires_lab"


def test_pinned_fast_path_only_for_single_explicit_historical_read(case, monkeypatch):
    root, server = case
    row = read(server, root, {"paths": ["a.ts"]})
    op = dict(op="source_facts", action="pinned", snapshot_id=row["snapshot_id"])
    from unittest.mock import Mock
    resolve = Mock(wraps=server._resolve_repo_for_call)
    monkeypatch.setattr(server, "_resolve_repo_for_call", resolve)
    assert read(server, root, op)["ok"]
    resolve.assert_not_called()
    assert read(server, root, dict(op, action="refresh"))["disk_checked"] == 1
    resolve.assert_called_once()
    resolve.reset_mock()
    response = server.call_tool("chimera_xray_batch", {
        "repo": str(root), "conversation_id": "source-test",
        "ops": [op, {"op": "file_hash", "path": "a.ts"}],
    })
    resolve.assert_called_once()
    assert all(row["ok"] for row in response["results"])


def test_snapshot_can_feed_one_batch_and_cannot_escape_cache(case):
    root, server = case
    response = server.call_tool("chimera_xray_batch", {
        "repo": str(root), "conversation_id": "source-test",
        "ops": [
            {"op": "source_facts", "id": "base", "paths": ["a.ts"]},
            {"op": "source_facts", "action": "pinned", "snapshot_id": "$base.snapshot_id"},
        ],
    })
    a, b = response["results"]
    assert a["ok"] and b["ok"] and a["summary"] == b["summary"]
    assert b["source"] == "snapshot"
    second = read(server, root, {"paths": ["a.ts"]})
    assert second["snapshot_id"] != a["snapshot_id"]
    assert second["snapshot_revision"] == a["snapshot_revision"]


def test_delta_deadline_not_extended_and_evicted_scope_fails(case, monkeypatch):
    root, _ = case
    seconds = [100.0]
    index = api.SourceFacts(clock=lambda: seconds[0])
    monkeypatch.setattr(api, "_TTL", 10.0)
    a = index.query(root, {"paths": ["a.ts"]})
    seconds[0] += 9.75
    b = index.query(root, {"action": "derive", "snapshot_id": a["snapshot_id"], "update": ["a.ts"]})
    c = index.query(root, {"action": "refresh", "snapshot_id": a["snapshot_id"]})
    assert b["expires_in_ms"] == 250 and c["expires_in_ms"] == 10_000
    seconds[0] += 0.25
    for row in [a, b]:
        assert index.query(root, {"action": "pinned", "snapshot_id": row["snapshot_id"]}) == {
            "ok": False, "error": "snapshot_unavailable",
        }
    assert index.stats()["frames"] == 1
    monkeypatch.setattr(index, "_owner", -1)
    assert not index.query(root, {"action": "pinned", "snapshot_id": c["snapshot_id"]})["ok"]


@pytest.mark.parametrize("extra", [
    {"action": ["pinned"]}, {"action": "latest"}, {"top": -1}, {"top": 6}, {"top": True},
    {"literals": [""]}, {"literals": ["\n"]}, {"literals": ["x" * 81]},
    {"literals": ["abc", "abc"]}, {"literals": [str(i) for i in range(9)]},
    {"literals": ["\ud800"]}, {"update": ["a.ts"]}, {"select": ["a.ts"]},
    {"snapshot_id": "a" * 32}, {"arbitrary": "test"},
])
def test_bad_requests_are_not_cached(case, extra):
    root, _ = case
    store = api.SourceFacts()
    assert not store.query(root, {"paths": ["a.ts"], **extra})["ok"]
    assert store.stats()["frames"] == 0


def test_same_token_reads_and_invalidations_under_load(case):
    root, server = case
    base = read(server, root, {"paths": ["a.ts"]})
    token = base["snapshot_id"]
    expected = base["summary"]
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(
            lambda _: read(server, root, {"snapshot_id": token, "action": "pinned"}), range(200)))
    assert all(row["summary"] == expected and row["disk_checked"] == 0 for row in replies)
    assert server._source_facts.stats()["frames"] == 1
