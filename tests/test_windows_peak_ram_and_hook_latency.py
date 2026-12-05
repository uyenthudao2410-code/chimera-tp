"""Wave 7A regressions for bounded native scans and the read-hook hot path."""

from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from pathlib import Path

import pytest

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.omega_spine import native_xray as xray
from chimera_tp.omega_spine.streamable_mcp import canonical_file_key
from chimera_tp.platform.prometheus import ChimeraPrometheusCore, GhostReadRing


BLOCK = 64 * 1024
INLINE_LIMIT = 512 * 1024


def _check_native_parity(monkeypatch, repo, pattern, *, mode, fallback=False, **kwargs):
    status = xray.native_xray_status()
    assert status["native_loaded"] is True and status["enabled"] is True, status
    assert xray.classify_regex_for_native(pattern, kwargs.get("ignore_case", False))[0] == mode
    reference_scan = xray.regex_search_dir_python
    expected = reference_scan(repo, repo, pattern, **kwargs)
    fallback_calls = []

    def python_fallback(*args, **kw):
        assert fallback, f"Unexpected full Python fallback for {pattern!r}"
        fallback_calls.append(1)
        return reference_scan(*args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(xray, "regex_search_dir_python", python_fallback)
        actual = xray.regex_search_dir(repo, repo, pattern, **kwargs)
    assert fallback_calls == ([1] if fallback else [])
    assert actual == expected  # Exact text, file/line order, hit count and files scanned.
    return actual


def test_streaming_search_modes_and_universal_newlines(tmp_path, monkeypatch):
    first = b"prefix" + b" " * (BLOCK - 1 - len(b"prefix")) + b"\r\n"
    data = first + b"foo 123 bar\rword word\rprefixed\rMIXED\n" + b"noop\n" * 112640 + b"foo 456 tail"
    assert len(data) > INLINE_LIMIT and data[BLOCK - 1 : BLOCK + 1] == b"\r\n"
    (tmp_path / "a.txt").write_bytes(data)
    (tmp_path / "b.txt").write_bytes(b"foo 789 second file\n")
    for pattern, mode, ignore_case, hit_count in (
        ("foo", xray.MODE_EXACT_LITERAL, False, 3),
        ("foo|bar", xray.MODE_EXACT_LITERAL, False, 3),
        (r"\bword\b", xray.MODE_WORD_LITERAL, False, 1),
        ("^prefix", xray.MODE_ANCHORED_START, False, 2),
        (r"foo\s+\d+", xray.MODE_PREFILTER_CANDIDATES, False, 3),
        ("mixed", xray.MODE_EXACT_LITERAL, True, 1),
    ):
        result = _check_native_parity(
            monkeypatch, tmp_path, pattern, mode=mode, ignore_case=ignore_case,
        )
        assert result["hit_count"] == hit_count
    assert _check_native_parity(
        monkeypatch, tmp_path, "foo|bar", mode=xray.MODE_EXACT_LITERAL, max_hits=2,
    )["files_scanned"] == 1


def test_long_line_preview_word_boundary_and_hit_order(tmp_path, monkeypatch):
    # The stream owns match starts below BLOCK + 7, then slides. Exercise both
    # ownership windows, including a complete UTF-8 neighbor across that seam.
    lines = [
        b" " * (BLOCK + 5) + b"word word " + b"z" * 25000,
        b" " * (BLOCK + 3) + "🚀word–".encode() + b" trailing " + b"z" * 25000,
        b" " * (BLOCK + 6) + "wordé".encode() + b" nonboundary " + b"z" * 25000,
        b" " * (BLOCK + 2) + "é exactSLIDE".encode() + b" " * 25000,
        b" " * (BLOCK + 2) + b"\xf0\x9f exactSLIDE " + b" " * 25000,
        b"abc" + b" " * 70000 + b"Z",
        b"abc" + b" " * 70000,
        b" " * (70 * 1024) + b"needle_foo needle_foo final",
    ]
    data = b"\n".join(lines)
    assert len(data) > INLINE_LIMIT
    (tmp_path / "long.txt").write_bytes(data)
    words = _check_native_parity(monkeypatch, tmp_path, r"\bword\b", mode=xray.MODE_WORD_LITERAL)
    assert words["hit_count"] == 2
    slides = _check_native_parity(monkeypatch, tmp_path, "exactSLIDE", mode=xray.MODE_EXACT_LITERAL)
    assert [hit["text"] for hit in slides["hits"]] == ["é exactSLIDE", "� exactSLIDE"]
    trimmed = _check_native_parity(monkeypatch, tmp_path, "abc", mode=xray.MODE_EXACT_LITERAL)
    assert [hit["text"] for hit in trimmed["hits"]] == ["abc" + " " * 217, "abc"]
    assert _check_native_parity(
        monkeypatch, tmp_path, "needle_foo", mode=xray.MODE_EXACT_LITERAL,
    )["hit_count"] == 1


@pytest.mark.parametrize(
    ("pattern", "mode", "ignore_case", "tail"),
    [
        ("kelvin", xray.MODE_EXACT_LITERAL, True, "Kelvin".encode()),
        (r"\bword\b", xray.MODE_WORD_LITERAL, False, b"\x80word "),
    ],
    ids=["kelvin_ignore_case", "malformed_utf8_word_boundary"],
)
def test_streaming_unicode_fallback_after_inline_limit(tmp_path, monkeypatch, pattern, mode, ignore_case, tail):
    prefix = b"noop\n" * 110000
    assert len(prefix) > INLINE_LIMIT
    if mode == xray.MODE_WORD_LITERAL:
        tail = b" " * (BLOCK + 6) + tail
    (tmp_path / "unicode.txt").write_bytes(prefix + tail)
    result = _check_native_parity(
        monkeypatch, tmp_path, pattern, mode=mode, ignore_case=ignore_case, fallback=True,
    )
    assert result["hit_count"] == 1


def test_native_bloom_carry_includes_cross_block_trigram(tmp_path, monkeypatch):
    source = tmp_path / "seam.txt"
    source.write_bytes(b"x" * (BLOCK - 2) + b"QrV\n" + b"padding\n" * 70000)
    assert source.stat().st_size > INLINE_LIMIT
    xray.bloom_invalidate(source)
    try:
        cold = _check_native_parity(monkeypatch, tmp_path, "QrV", mode=xray.MODE_EXACT_LITERAL)
        assert cold["hit_count"] == 1
        populated = xray.bloom_stats()
        assert populated["entries"] > 0
        miss = _check_native_parity(monkeypatch, tmp_path, "NoSuchTrigram", mode=xray.MODE_EXACT_LITERAL)
        assert miss["hit_count"] == 0
        assert xray.bloom_stats()["skips"] > populated["skips"]
        warm = _check_native_parity(monkeypatch, tmp_path, "QrV", mode=xray.MODE_EXACT_LITERAL)
        assert warm == cold
        before_invalidate = xray.bloom_stats()
        assert before_invalidate["hits"] > populated["hits"]
        xray.bloom_invalidate(source)
        assert xray.bloom_stats()["entries"] == before_invalidate["entries"] - 1
    finally:
        xray.bloom_invalidate(source)


def test_ghost_engine_default_and_override(tmp_path, monkeypatch):
    monkeypatch.delenv("CHIMERA_GHOST_RING_MAX_BYTES", raising=False)
    engine = ChimeraPrometheusCore(data_dir=tmp_path / "default", ephemeral=True)
    try:
        assert engine.ghost.max_bytes == 4 * 1024 * 1024
    finally:
        engine.close()
    monkeypatch.setenv("CHIMERA_GHOST_RING_MAX_BYTES", str(6 * 1024 * 1024))
    engine = ChimeraPrometheusCore(data_dir=tmp_path / "override", ephemeral=True)
    try:
        assert engine.ghost.max_bytes == 6 * 1024 * 1024
        assert GhostReadRing().max_bytes == 16 * 1024 * 1024
    finally:
        engine.close()


def test_ghost_reuses_only_unchanged_disk_observations(tmp_path, monkeypatch):
    ring = GhostReadRing(tmp_path / "ghost.sqlite3", max_bytes=256 * 1024)
    path = tmp_path / "sample.txt"
    path.write_bytes(b"first\n" * 1000)
    try:
        first = ring.put_file(path, passive=True)
        assert first["ok"] and first["compressed"]

        def no_read(*args, **kwargs):
            pytest.fail("unchanged passive ingest reopened the file")

        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", no_read)
            assert ring.put_file(path, passive=True) == first
        assert ring._stats["puts"] == 1

        old = path.stat()
        data = b"later\n" * 1000
        path.write_bytes(data)
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 2_000_000_000))
        assert not ring.get_file(path)[1]["hit"]
        changed = ring.put_file(path, passive=True)
        assert changed["ok"] and changed["sha256"] != first["sha256"]
        assert ring.get_file(path)[0] == data

        explicit = ring.put_file(path, content=b"explicit input", passive=True)
        assert explicit["ok"] and ring.get_file(path)[0] == b"explicit input"
        assert ring.put_file(path, passive=True) == changed
        assert ring.get_file(path)[0] == data and ring._stats["puts"] == 4
    finally:
        ring.close()


def test_ghost_passive_reuse_updates_lru_without_exceeding_cap(tmp_path):
    ring = GhostReadRing(max_bytes=256 * 1024)
    paths = [tmp_path / f"file-{i}.txt" for i in range(3)]
    for path in paths:
        path.write_bytes(b"x" * (100 * 1024))
    for i in (0, 1, 0, 2):
        assert ring.put_file(paths[i], passive=True)["ok"]
    assert ring.get_file(paths[0])[1]["hit"]
    assert not ring.get_file(paths[1])[1]["hit"]
    assert ring.get_file(paths[2])[1]["hit"]
    stats = ring.status()
    assert stats["evictions"] == 1 and stats["mem_bytes"] == 200 * 1024 <= stats["max_bytes"]


@pytest.fixture
def offline_daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "akashic.sqlite3"))
    monkeypatch.setenv("TQUOTA_ADMIN_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("CHIMERA_PSYCHIC_TRAILER", "1")
    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    repo = tmp_path / "workspace"
    repo.mkdir()
    cfg = OpsConfig(
        role="server", node_name="w7a-offline-gates", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(repo)], search_roots=[str(repo)], edge_targets={}, phantom_enabled=False,
    )
    daemon = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        yield daemon, repo
    finally:
        daemon.close()


def _read_event(repo, path, cid, **read_args):
    return {
        "conversationId": cid,
        "cwd": str(repo),
        "toolCall": {"name": "read_file", "arguments": {"Path": str(path), **read_args}},
    }


def test_speculative_hook_five_under_5ms_and_lazy_stigmergy(offline_daemon):
    daemon, repo = offline_daemon
    calc = repo / "calc.py"
    calc.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "companion.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    hooks = daemon.omega_spine.hooks
    base = f"http://127.0.0.1:{daemon.http_addr[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(route, payload):
        req = urllib.request.Request(
            base + route, json.dumps(payload).encode(), {"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=10) as response:
            assert response.status == 200
            return json.load(response)

    nrepo = repo.resolve().as_posix()
    assert hooks.build_psychic_trailer(nrepo, calc.name) is None
    memory = post("/v1/omega/mnemosyne/record", {
        "tier": "causal_chain", "repo": nrepo,
        "content": "calc.add must return integer sum without float coercion.",
        "file_path": calc.name, "symbol": "add",
        "symbol_sha256": hashlib.sha256(calc.read_bytes()).hexdigest(),
    })
    assert memory["ok"], memory
    spec = post("/v1/omega/speculate", {
        "repo": nrepo, "paths": [calc.name], "symbols": ["add"], "sync": True,
    })
    assert spec["ok"] and spec["warmed_files"] == 1
    samples = []
    for _ in range(5):
        result = post("/v1/omega/hooks/post_tool_use", _read_event(repo, calc, "wave7a-latency"))
        assert result["whisper"]["speculative_hit"] is True
        samples.append(hooks.status()["stats"]["by_event"]["post_tool_use"]["last_ms"])
    print(f"post_tool_use server-side ms: {samples}")
    assert max(samples) < 5.0, samples
    assert hooks._stigmergy_ref is None
    assert not list(repo.parent.rglob("stigmergy.sqlite3"))

    hooks.record_stigmergic_coedit(nrepo, [calc.name, "companion.py"])
    assert hooks._stigmergy_ref is not None
    trailer = hooks.build_psychic_trailer(nrepo, calc.name)
    assert trailer is not None and trailer["companions"][0]["path"] == "companion.py"


@pytest.mark.parametrize("case", ["regular", "outside", "symlink"])
def test_read_dedup_keeps_workspace_and_symlink_checks(offline_daemon, case):
    daemon, repo = offline_daemon
    hooks = daemon.omega_spine.hooks
    file = (repo.parent if case == "outside" else repo) / "data.txt"
    text = "row payload " * 8 + "\n"
    file.write_text(text * 20, encoding="utf-8")
    read_path = file
    if case == "symlink":
        read_path = repo / "link.txt"
        try:
            read_path.symlink_to(file)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlink creation unavailable: {exc}")
    cid = "wave7a-confined-read"
    payload = _read_event(repo, read_path, cid, StartLine=1, EndLine=20)
    payload["output"] = text * 20
    hooks.handle_event("post_tool_use", payload)
    st = file.stat()
    result = hooks.read_dedup.find_subsuming_range(cid, canonical_file_key(file), st.st_mtime_ns, st.st_size, 1, 20)
    assert result == ((1, 20) if case == "regular" else None)
