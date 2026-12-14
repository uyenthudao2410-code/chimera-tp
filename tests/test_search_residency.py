"""Search metadata stays fresh across worker commits and peer restarts."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from chimera_tp import dashboard
from chimera_tp.code_search import CodeSearchIndex


def test_cached_metadata_is_immutable_and_not_stale_after_worker_commit(tmp_path):
    index = CodeSearchIndex(tmp_path / "index.db")
    try:
        assert not index.has_files() and index.stats()["indexed_files"] == 0
        source = tmp_path / "src"
        source.mkdir()
        (source / "entry.py").write_text("value = 1")
        index.incremental_index([source])
        assert index.has_files()
        history = []
        index._conn.set_trace_callback(history.append)
        first = index.stats()
        assert first["indexed_files"] == 1
        first["repos"].clear()
        for _ in range(8):
            assert index.stats()["repos"] == [{"repo": "src", "files": 1}]
        assert sum("GROUP BY" in op for op in history) == 1

        with closing(sqlite3.connect(index.db_path)) as worker, worker:
            worker.executemany(
                "INSERT INTO files VALUES(?, ?, ?, ?, ?, ?)",
                [(str(i), str(source), "external" + str(i), 5, i, "stamp") for i in range(41)],
            )
        after = index.stats()
        assert after["indexed_files"] == after["repos_count"] == 42
        assert len(after["repos"]) == 30
        assert sum("GROUP BY" in op for op in history) == 2
    finally:
        index.close()


def test_peer_stats_cannot_loop_and_do_not_hide_failed_connections(monkeypatch):
    local = {"indexed_files": 0, "repos_count": 0}
    remote = {"indexed_files": 45, "repos_count": 6}
    daemon = SimpleNamespace(
        code_search=SimpleNamespace(stats=Mock(return_value=local)),
        peer_http_base=lambda: "http://example.invalid",
        config=SimpleNamespace(peer_ipv4="test"),
    )
    fetch = Mock(side_effect=[ConnectionRefusedError(), remote])
    monkeypatch.setattr(dashboard, "_http_get_json", fetch)
    assert dashboard.ChimeraDaemon.search_stats(daemon, local_only=True) == local
    assert not fetch.called
    assert dashboard.ChimeraDaemon.search_stats(daemon) == remote
    assert fetch.call_count == 2
    assert all(call.args[0].endswith("/api/search/stats?local=1") for call in fetch.call_args_list)
    assert fetch.call_args_list[1].kwargs["timeout_s"] < fetch.call_args_list[0].kwargs["timeout_s"]
    fetch.reset_mock()
    fetch.side_effect = ConnectionRefusedError()
    fallback = dashboard.ChimeraDaemon.search_stats(daemon)
    assert fetch.call_count == 2 and fallback["fallback"] == "peer_unavailable"
    assert fallback["indexed_files"] == 0 and "fallback" not in local
    fetch.reset_mock()
    fetch.side_effect = None
    fetch.return_value = local
    assert dashboard.ChimeraDaemon.search_stats(daemon) == local
    assert fetch.call_count == 1
