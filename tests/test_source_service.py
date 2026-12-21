"""The service client must never fall back to a client-side source store."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from benchmarks import source_service
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
from chimera_tp.platform.source_views import SourceViews


@pytest.fixture
def inputs(tmp_path):
    files = []
    for index in range(5):
        root = tmp_path / f"project {index}"
        root.mkdir()
        (root / "test.js").write_bytes(b"const i = 42;\n")
        files.append(dict(repo=str(root), paths=["test.js"]))
    spec = tmp_path / "projects.json"
    spec.write_text(json.dumps(files))
    return ["--manifest", str(spec), "--json"]


def test_service_client_uses_real_rpc_batch(inputs, monkeypatch, capsys):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    server = StreamableMcpServer()
    calls = []

    def post(self, body, *, initialize=False, notify=False):
        assert self._conn.host == "127.0.0.1" and self._conn.port == 9780
        status, result, headers = server.handle_post(
            json.dumps(body).encode(), {"Mcp-Session-Id": self._sid or ""})
        if initialize:
            self._sid = headers["Mcp-Session-Id"]
        if notify:
            assert status == 202
            return
        if isinstance(body, list):
            calls.append(len(body))
        assert status == 200
        return result

    monkeypatch.setattr(SourceViews, "_post", post)
    assert source_service.main(inputs) == 0
    lines = list(map(json.loads, capsys.readouterr().out.splitlines()))
    assert calls == [5, 5, 5]
    assert [row["command"] for row in lines] == ["live", "summary", "refresh"]
    for group in zip(*(r["results"] for r in lines), strict=True):
        assert {row["source"] for row in group} == {"snapshot", "disk"}
        assert [row["disk_checked"] for row in group] == [1, 0, 1]
        assert len({row["snapshot_revision"] for row in group}) == 1
        assert all("snapshot_id" not in row for row in group)

    monkeypatch.setattr(sys, "stdin", io.StringIO("files 1\ninvalid\nonly 2 1\nquit\n"))
    assert source_service.main([*inputs, "--interactive"]) == 0
    lines = list(map(json.loads, capsys.readouterr().out.splitlines()))
    assert lines[1]["paths"] == ["test.js"] and "error" in lines[2]
    assert lines[3]["results"][0]["source"] == "snapshot"


def test_service_client_unavailable(inputs, monkeypatch, capsys):
    calls = []

    def unavailable(self, *args, **kwargs):
        calls.append(self._conn.port)
        raise ConnectionRefusedError("offline")

    monkeypatch.setattr(SourceViews, "_post", unavailable)
    assert source_service.main([*inputs, "--port", "9999"]) == 1
    out, err = capsys.readouterr()
    assert not out and "offline" in json.loads(err)["error"]
    assert calls == [9999]
    with pytest.raises(SystemExit):
        source_service.main([*inputs, "--port", "0"])


@pytest.mark.parametrize(("option", "rc", "expected"), [
    (["--help"], 0, "Mở một phiên đọc mã"),
    (["--port", "0"], 2, "Cổng phải nằm trong khoảng"),
])
def test_vietnamese_cli_with_redirected_legacy_streams(option, rc, expected):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "benchmarks.source_service", *option],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, PYTHONIOENCODING="cp1252:strict"),
        capture_output=True, timeout=15,
    )
    assert result.returncode == rc
    assert expected in (result.stdout if rc == 0 else result.stderr).decode("utf-8")
    assert b"Traceback" not in result.stderr
