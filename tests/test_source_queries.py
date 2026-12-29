"""Check accelerators against the raw byte searches they replace."""
from __future__ import annotations

import os
import random
import re

import pytest

from chimera_tp.omega_spine import csharp_xray as xray
from chimera_tp.omega_spine import source_blocks as blocks


def test_quick_orientation_does_not_imply_clean_git(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    for name in (".git", "src", "tests", "scripts", "docs", "src/.chimera-pyc-old"):
        (tmp_path / name).mkdir()
    for i in range(24):
        (tmp_path / f".chimera-pyc-{i}").mkdir()
    server = StreamableMcpServer()
    monkeypatch.setattr(server.iron_cage, "spawn_caged", lambda *a, **kw: pytest.fail("spawn"))
    row = server.call_tool("chimera_xray_batch", dict(
        repo=str(tmp_path), ops=[dict(op="quick_bootstrap")]))["results"][0]
    assert row["ok"] and row["quick"]
    assert row["git"]["dirty"] is None and not row["git"]["status_checked"]
    assert set(row["repo_tree"]) == {"docs/", "scripts/", "src/", "tests/"}


@pytest.mark.parametrize("eol", ["\r", "\n", "\r\n"])
def test_anchor_checks_interior_rewrites_and_preserves_eol(tmp_path, eol):
    import hashlib
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    src = tmp_path / "a.txt"
    original = eol.join(["begin", "v1", "end", "tail"]).encode()
    src.write_bytes(original)
    initial = src.stat()
    server = StreamableMcpServer()
    args = dict(repo=str(tmp_path), conversation_id="anchors")
    row = server.call_tool("chimera_xray_batch", dict(args, ops=[
        dict(op="file_slice", path=src.name, anchors=True, end_line=3)]))["results"][0]
    hashes = [line.split("|")[0] for line in row["content"].splitlines()]
    assert hashes[0] == "1#" + hashlib.sha256(b"begin").hexdigest()[:2]
    assert row["base_sha256"] == hashlib.sha256(original).hexdigest()
    edit = dict(path=src.name, anchor_start=hashes[0], anchor_end=hashes[2],
                base_sha256=row["base_sha256"], new="one\ntwo")

    def patch(**options):
        return server.call_tool("chimera_atomic_patch", dict(
            args, edits=[dict(edit, **options)], auto_verify=False))

    src.write_bytes(original.replace(b"v1", b"v2"))
    os.utime(src, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert patch()["stage"] == "anchor_stale"
    assert b"v2" in src.read_bytes()
    src.write_bytes(original)
    assert not patch(anchor_end="3#" + ("00" if hashes[2] != "3#00" else "01"))["ok"]
    assert src.read_bytes() == original
    assert patch()["ok"]
    assert src.read_bytes() == eol.join(["one", "two", "tail"]).encode()


def test_anchor_rejects_a_writer_during_validation(tmp_path, monkeypatch):
    from chimera_tp.omega_spine import streamable_mcp as m

    src = tmp_path / "a.txt"
    src.write_text("a\n")
    row = _batch(tmp_path)(dict(op="file_slice", path=src.name, anchors=True))["results"][0]

    def gate(*args, **kwargs):
        src.write_bytes(b"external")
        return {"ok": True}

    monkeypatch.setattr(m, "syntax_gate_content", gate)
    edit = dict(path=src.name, anchor_start=row["content"].split("|")[0], new="b",
                base_sha256=row["base_sha256"])
    result = m.StreamableMcpServer().call_tool("chimera_atomic_patch", dict(
        repo=str(tmp_path), edits=[edit], auto_verify=False))
    assert result["stage"] == "anchor_stale" and src.read_bytes() == b"external"


def test_typed_json_never_leaks_full_value_after_truncation(tmp_path):
    import json

    target = tmp_path / "fixture.json"
    target.write_text(json.dumps({"result": [1, 2], "payload": "a" * 3_500_000}), encoding="utf8")
    query = dict(op="json_query", path=target.name, max_bytes=96)
    a, b = _batch(tmp_path)(dict(query, query="result[1]"), dict(query, query="payload"))["results"]
    assert a["value"] == 2 and not a["truncated"]
    assert b["truncated"] and b["value"] is None and len(b["compact"].encode()) <= 96


def test_typed_git_limits_records_and_handles_spaces(tmp_path):
    import subprocess

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    target = tmp_path / "with spaces.txt"
    target.write_bytes(b"one\n")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "first")
    target.write_bytes(b"one\ntwo\n")
    git("add", ".")
    target.write_bytes(b"three\n")
    log, staged, unstaged = _batch(tmp_path)(
        dict(op="git_log", limit=1), dict(op="git_diff_stat", staged=True), dict(op="git_diff_stat")
    )["results"]
    for label, result in (("log", log), ("staged", staged), ("unstaged", unstaged)):
        assert result.get("ok") and "rows" in result, (
            label, result.get("error"), result.get("exit_code")
        )
    assert log["rows"][0]["subject"] == "first" and not log["truncated"]
    assert staged["rows"] == [dict(path=target.name, added=1, deleted=0)]
    assert unstaged["rows"] == [dict(path=target.name, added=1, deleted=2)]


def test_declaration_windows_match_the_original_search():
    rng = random.Random(577)
    white = [b"", b" ", b"\r\n\t", b"\f" * 300, b"\x0b \t", b"\xc2\xa0"]
    for word in (b"XY", b"FooBar", b"_target", b"123", b"word$", "Mỡ".encode(), b""):
        escaped = re.escape(word)
        declaration = re.compile(rb"(?:class|struct|record|interface|enum)\s+"
                                 rb"(?:(?:class|struct)\s+)?" + escaped + rb"\b")
        definition = re.compile(rb"(?:class|struct|record|interface|enum|def|function|void|static|"
                                rb"public|private|internal|protected)\s+[^\n;]{0,80}\b" + escaped + rb"\b")
        for _ in range(250):
            raw = b"".join((
                rng.choice((b"X", b" ", word * 65, b"\r\n", b"")) + rng.choice(
                    (b"interface", b"record", b"struct", b"protected", b"def", b"not_a_class", b"class")),
                rng.choice(white), rng.choice((b"", b"struct", b"class", b"ok\n", b"foo;")),
                rng.choice(white), rng.choice((b"", b"% " * 40, b"~" * 81, b"")),
                word, rng.choice((b"", b"Z", b".", b"\n", b"_", b"1", b"\xff")),
            ))
            for regex, span in ((declaration, 0), (definition, 80)):
                assert blocks.declaration_hint(raw, word, regex, span) == bool(regex.search(raw))


@pytest.mark.parametrize("spill", [False, True])
def test_priorities_are_decided_by_the_whole_file_not_the_first_block(tmp_path, monkeypatch, spill):
    content = b"low" + b"-" * (blocks.BLOCK_BYTES - 5) + b"middle high"
    path = tmp_path / "dense.py"
    path.write_bytes(content)
    monkeypatch.setattr(xray, "_REPO_CACHE_MIN_FILES", 1)
    if spill:
        monkeypatch.setattr(xray._SnapshotSources, "_INLINE_FILE", 1)
    snapshot = xray._SnapshotSources([path])
    assert snapshot.first_group(path, ((b"high",), (b"middle",), (b"low",))) == 0
    assert snapshot.first_group(path, ((), (b"miss", b"middle"), (b"low",))) == 1
    assert snapshot.first_group(path, ((b"absent",), (), (b"low",))) == 2
    assert snapshot.first_group(path, ((), (), ())) is None
    assert snapshot.first_group(path, ((content + b"!",), (b"",))) == 1
    assert snapshot.first_group(path, ((b"unknown",), (content,))) == 1


def test_absent_groups_never_require_an_inflate(tmp_path, monkeypatch):
    path = tmp_path / "z.py"
    path.write_bytes(b"pass\n" * 7000)
    monkeypatch.setattr(xray, "_REPO_CACHE_MIN_FILES", 1)
    snapshot = xray._SnapshotSources([path])
    assert isinstance(snapshot._entries[path], tuple)
    monkeypatch.setattr(xray.zlib, "decompress", lambda *_: pytest.fail("unnecessary decompression"))
    assert not snapshot.contains_any(path, ())
    assert snapshot.first_group(path, ((), (), ())) is None


def _same_stamp(path, stamp, number):
    path.write_bytes(f"def proof():\n    return {number:03d}\n".encode())
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (stamp.st_size, stamp.st_mtime_ns)


def test_exact_rewrites_change_content_in_outline_snapshot_and_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(xray, "_REPO_CACHE_MIN_FILES", 1)
    path = tmp_path / "source.py"
    path.write_bytes(b"def proof():\n    return 111\n")
    stamp = path.stat()
    old = xray._get_repo_snapshot(tmp_path)
    original = xray._outline_entry(path)
    keys = {xray.code_tree_fingerprint(tmp_path)}
    for number in range(112, 152):
        _same_stamp(path, stamp, number)
        key = xray.code_tree_fingerprint(tmp_path)
        assert key not in keys
        keys.add(key)
        current = xray.surgical_bundle(tmp_path, "proof")
        assert f"return {number}" in current["definitions"][0]["body"]
        assert f"return {number}" in xray._outline_entry(path).source_text()
        assert xray._outline_entry(path, snapshot=old["raw"]) is original
    assert "return 111" in original.source_text()


def test_speculation_and_outer_mcp_cache_do_not_survive_an_exact_rewrite(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    monkeypatch.setattr(xray, "_REPO_CACHE_MIN_FILES", 1)
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "leaf.py"
    target.write_bytes(b"def proof():\n    return 111\n")
    stamp = target.stat()
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        call = rt.mcp.call_tool
        params = dict(repo=str(root), symbol="proof")
        batch = dict(repo=str(root), ops=[dict(op="surgical_bundle", symbol="proof")])
        rt.ingest_speculation(str(root), symbols=["proof"], paths=[], sync=True)
        assert call("chimera_surgical_bundle", params)["speculative_hit"]
        assert "return 111" in call("chimera_xray_batch", batch)["results"][0]["definitions"][0]["body"]
        _same_stamp(target, stamp, 222)
        reply = call("chimera_surgical_bundle", params)
        assert not reply["speculative_hit"] and "return 222" in reply["definitions"][0]["body"]
        assert "return 222" in call("chimera_xray_batch", batch)["results"][0]["definitions"][0]["body"]
        assert call("chimera_surgical_bundle", params)["singleflight_hit"]
    finally:
        rt.close()


def test_large_snapshot_avoids_speculative_compression_and_unbounded_heap(tmp_path, monkeypatch):
    files = []
    for i in range(160):
        path = tmp_path / f"generated{i}.js"
        path.write_bytes((b"const someVariable = 'abcdefgh';\n" * 750) + str(i).encode())
        files.append(path)
    monkeypatch.setattr(xray.zlib, "compress", lambda *a, **k: pytest.fail("speculative compression"))
    snap = xray._SnapshotSources(files)
    assert len(snap) == len(files)
    assert sum(len(e) for e in snap._entries.values() if isinstance(e, bytes)) <= 512 * 1024
    assert all(snap[path] == path.read_bytes() for path in files)


@pytest.mark.parametrize("remove_alias", [False, True])
def test_a_link_created_after_capture_can_edit_outside_the_watched_tree(tmp_path, monkeypatch, remove_alias):
    monkeypatch.setattr(xray, "_REPO_CACHE_MIN_FILES", 1)
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "leaf.py"
    target.write_bytes(b"def proof():\n    return 111\n")
    stamp = target.stat()
    other = tmp_path / "outside.py"
    before = xray.code_tree_fingerprint(root)
    old = xray._get_repo_snapshot(root)
    os.link(target, other)
    _same_stamp(other, stamp, 222)
    if remove_alias:
        other.unlink()
    assert xray.code_tree_fingerprint(root) != before
    assert b"return 222" in xray._get_repo_snapshot(root)["raw"][target]
    assert b"return 111" in old["raw"][target]


def _batch(root, **params):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    server = StreamableMcpServer()
    return lambda *ops: server.call_tool("chimera_xray_batch", dict(repo=str(root), ops=list(ops), **params))


@pytest.mark.parametrize("directory", [False, True])
def test_mixed_batch_proves_exact_bytes_even_without_a_bundle(tmp_path, directory):
    import hashlib

    sub = tmp_path / "nested"
    sub.mkdir()
    target = sub / "leaf.py"
    target.write_bytes(b"def first():\n    return 111\n")
    stamp = target.stat()
    read = _batch(tmp_path)
    rel = "nested/leaf.py"
    ops = [
        dict(op="file_slice", path=rel), dict(op="file_hash", paths=[rel]),
        dict(op="outline", path=rel), dict(op="regex_search", path="." if directory else rel, pattern="return"),
    ]
    assert "return 111" in read(*ops)["results"][0]["content"]
    assert read(*ops)["singleflight_hit"]
    target.write_bytes(b"def final():\n    return 222\n")
    os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    reply = read(*ops)
    assert not reply["singleflight_hit"]
    sliced, hashed, outline, search = reply["results"]
    assert "return 222" in sliced["content"]
    assert hashed["hashes"][rel]["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert outline["symbols"][0]["name"] == "final"
    assert "return 222" in search["hits"][0]["text"]


def test_batch_tracks_last_file_all_hash_paths_and_directory_membership(tmp_path):
    import hashlib

    folder = tmp_path / "lib"
    folder.mkdir()
    names = [f"lib/p{index:02d}.txt" for index in range(40)]
    for name in names:
        (tmp_path / name).write_bytes(b"present")
    target = tmp_path / names[-1]
    stamp = target.stat()
    read = _batch(tmp_path, raw_unshaped=True)
    probes = [dict(op="file_slice", path=p) for p in names]
    multi = dict(op="sha256", paths=names)
    assert read(*probes)["results"][-1]["content"] == "present"
    assert read(multi)["results"][0]["count"] == 40
    target.write_bytes(b"updated")
    os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert read(*probes)["results"][-1]["content"] == "updated"
    sha = read(multi)["results"][0]["hashes"][names[-1]]["sha256"]
    assert sha == hashlib.sha256(b"updated").hexdigest()
    listing = dict(op="list_files", path=".", id="src")
    assert read(listing)["results"][0]["count"] == 40
    (folder / "a.txt").write_text("new", encoding="utf8")
    assert read(listing)["results"][0]["count"] == 41
    piped = dict(op="file_slice", path="$src.files[0]")
    assert read(listing, piped)["results"][1]["content"] == "new"
    (folder / "a.txt").write_text("now", encoding="utf8")
    assert read(listing, piped)["results"][1]["content"] == "now"


def test_dedup_requires_the_content_of_the_original_inline_response(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    monkeypatch.setenv("CHIMERA_DIFF_DELTA_READ", "0")
    path = tmp_path / "rows.txt"
    path.write_bytes(b"old line\n" * 190)
    stamp = path.stat()
    read = _batch(tmp_path, conversation_id="test-cid", raw_unshaped=True)
    op = dict(op="file_slice", path=path.name, start_line=1, end_line=190)
    assert "old line" in read(op)["results"][0]["content"]
    assert read(op)["results"][0]["dedup_cached_in_context"]
    path.write_bytes(b"new line\n" * 190)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert "new line" in read(op)["results"][0]["content"]


def test_one_snapshot_per_bundle_batch(tmp_path, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(xray, "_REPO_CACHE_MIN_FILES", 1)
    (tmp_path / "lib.py").write_bytes(b"def a1(): pass\ndef b2(): pass\n")
    read = _batch(tmp_path)
    ops = [dict(op="surgical_bundle", symbol=name) for name in ("a1", "b2")]
    with patch.object(xray, "_get_repo_snapshot", wraps=xray._get_repo_snapshot) as capture:
        assert all(r["definitions"] for r in read(*ops)["results"])
        assert capture.call_count == 1
        assert read(*ops)["singleflight_hit"]
        assert capture.call_count == 2


def test_hook_and_mcp_share_one_content_proof_across_crlf_rewrites(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "rows.txt"
    target.write_bytes(b"first row\r\n" * 180)
    stamp = target.stat()
    cid = "same-size-rewrite"
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        event = dict(conversationId=cid, workspace=str(root), toolCall=dict(
            name="read_file", arguments=dict(Path=str(target), StartLine=1, EndLine=180),
        ))

        def pre():
            return rt.hooks.handle_event("pre_tool_use", event, strict_wire=True)["decision"]

        rt.hooks.handle_event("session_start", dict(workspace=str(root), conversationId=cid))
        op = dict(op="file_slice", path=target.name, start_line=1, end_line=180)
        args = dict(repo=str(root), ops=[op], conversation_id=cid, raw_unshaped=True)
        reply = rt.mcp.call_tool("chimera_xray_batch", args)
        assert "first row" in reply["results"][0]["content"]
        assert pre() == "deny"
        target.write_bytes(b"final row\r\n" * 180)
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert pre() == "allow"
        rt.hooks.handle_event("post_tool_use", dict(event, output="final row\r\n" * 180))
        assert rt.mcp.call_tool("chimera_xray_batch", args)["results"][0]["dedup_cached_in_context"]
        target.write_bytes(b"other row\r\n" * 180)
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert "other row" in rt.mcp.call_tool("chimera_xray_batch", args)["results"][0]["content"]
    finally:
        rt.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_post_read_delta_does_not_require_the_retrieval_stack(tmp_path, monkeypatch, enabled):
    import sys

    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    from chimera_tp.omega_spine.read_delta import shared_delta

    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    monkeypatch.setenv("CHIMERA_DIFF_DELTA_READ", "1" if enabled else "0")
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "sample.py"
    text = "".join(f"item_{i:03d} = {i:04d}\n" for i in range(120))
    target.write_bytes(text.encode())
    stamp = target.stat()
    cid = f"delta-{tmp_path.name}"
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        event = dict(conversationId=cid, workspace=str(root), output=text, toolCall=dict(
            name="read_file", arguments=dict(Path=str(target), StartLine=1, EndLine=120),
        ))
        runtime.hooks.handle_event("session_start", dict(workspace=str(root), conversationId=cid))
        with monkeypatch.context() as stripped:
            stripped.setitem(sys.modules, "chimera_tp.omega_spine.hyper_retrieval", None)
            stripped.setitem(sys.modules, "difflib", None)
            prior = shared_delta.stats()["snapshots_stored"]
            runtime.hooks.handle_event("post_tool_use", event)
            assert shared_delta.stats()["snapshots_stored"] == prior + int(enabled)

        from chimera_tp.omega_spine.hyper_retrieval import HyperRetrievalCore, get_hyper_retrieval_core

        assert get_hyper_retrieval_core().delta_engine is shared_delta
        assert HyperRetrievalCore().delta_engine is not shared_delta
        target.write_bytes(text.replace("item_027 = 0027", "item_027 = 9999").encode())
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert target.stat().st_size == stamp.st_size
        args = dict(repo=str(root), conversation_id=cid, raw_unshaped=True,
                    ops=[dict(op="file_slice", path=target.name, start_line=1, end_line=120)])
        result = runtime.mcp.call_tool("chimera_xray_batch", args)["results"][0]
        assert result["ok"] and not result.get("dedup_cached_in_context")
        assert bool(result.get("delta_read")) is enabled
        if enabled:
            assert "-item_027 = 0027" in result["content"]
            assert "+item_027 = 9999" in result["content"]
        else:
            assert "item_027 = 9999" in result["content"]
            assert shared_delta.stats()["snapshots_stored"] == prior
    finally:
        runtime.close()


def test_proof_budget_and_racing_editor_never_publish_under_the_wrong_key(tmp_path, monkeypatch):
    from chimera_tp.omega_spine import source_revisions as revisions
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    target = tmp_path / "source.py"
    target.write_bytes(b"def proof():\n    return 111\n")
    stamp = target.stat()
    server = StreamableMcpServer()
    args = dict(repo=str(tmp_path), ops=[dict(op="file_slice", path=target.name)])

    def read():
        return server.call_tool("chimera_xray_batch", args)

    original = server._run_xray_op

    def rewrite(*args, **kwargs):
        _same_stamp(target, stamp, 222)
        return original(*args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(server, "_run_xray_op", rewrite)
        assert "return 222" in read()["results"][0]["content"]
    _same_stamp(target, stamp, 111)
    assert "return 111" in read()["results"][0]["content"]
    assert read()["singleflight_hit"]
    monkeypatch.setattr(revisions, "_MAX_FILE", 12)
    monkeypatch.setattr(revisions, "_hashes", lambda *_: pytest.fail("over-budget proof"))
    assert not read()["singleflight_hit"]
    _same_stamp(target, stamp, 333)
    assert "return 333" in read()["results"][0]["content"]


@pytest.mark.parametrize("size", (0, 1, 65535, 65536, 65537, 270113))
def test_portable_digests_stream_every_byte_across_short_reads(monkeypatch, size):
    import hashlib
    import io
    from chimera_tp.omega_spine import source_revisions as versions

    content = random.Random(size).randbytes(size)
    reads = []

    class Short(io.BytesIO):
        def readinto(self, buffer):
            reads.append(id(buffer))
            return super().readinto(memoryview(buffer)[:331])

    monkeypatch.setattr(versions, "open", lambda *_args, **_kw: Short(content), raising=False)
    monkeypatch.setenv("CHIMERA_NATIVE_XRAY_DISABLE", "1")
    observed = versions._hashes(["a", "b"])
    assert observed == [(hashlib.sha256(content).hexdigest(), size)] * 2
    assert len(set(reads)) == 1


def test_hash_batch_does_not_confuse_missing_and_empty_files(tmp_path):
    import hashlib
    from chimera_tp.omega_spine import source_revisions as versions

    empty = tmp_path / "empty.py"
    empty.touch()
    missing = tmp_path / "absent.py"
    assert versions._hashes([str(missing), str(empty)]) == [
        ("", -1), (hashlib.sha256(b"").hexdigest(), 0),
    ]


@pytest.mark.parametrize("limit", [512, 1200, 1800])
def test_only_a_delivered_delta_advances_read_history(tmp_path, monkeypatch, limit):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    monkeypatch.setenv("CHIMERA_DIFF_DELTA_READ", "1")
    monkeypatch.setenv("CHIMERA_XRAY_ANTISPILL", "1")
    path = tmp_path / "sample.py"
    old = "".join(f"item_{i:04d} = {i:04d}\n" for i in range(420))
    path.write_bytes(old.encode())
    stamp = path.stat()
    server = StreamableMcpServer()
    op = dict(op="file_slice", path=path.name, start_line=1, end_line=420)

    def request(cap, count=1):
        args = dict(repo=str(tmp_path), ops=[op] * count, max_bytes=cap,
                    conversation_id=f"spill-delta-{limit}")
        return server.call_tool("chimera_xray_batch", args)

    assert request(64000)["results"][0]["content"] == old.rstrip("\n")
    new = old
    for i in range(50, 390, 25):
        new = new.replace(f"item_{i:04d} = {i:04d}", f"item_{i:04d} = 9999")
    path.write_bytes(new.encode())
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    spill = request(limit)
    row = spill["results"][0]
    assert spill["wire_shaped"] and (row.get("omitted_for_wire_cap") or row.get("truncated"))
    # Both operations must use the last response actually visible to this session.
    rows = request(64000, 2)["results"]
    assert len(rows) == 2
    for result in rows:
        assert result.get("delta_mode") == "unified_diff"
        assert result["content"].count(" = 9999") == 14
    repeat = request(64000)["results"][0]
    assert repeat.get("dedup_cached_in_context") or repeat.get("delta_mode") == "unchanged"


def test_diff_of_a_subrange_does_not_delete_lines_outside_the_request(tmp_path):
    from chimera_tp.omega_spine.read_delta import DiffDeltaReadEngine

    engine = DiffDeltaReadEngine()
    path = tmp_path / "narrow.py"
    lines = [f"value_{i:04d} = {i:04d}" for i in range(420)]
    lines[91] += "  # a\u2028b"
    assert engine.record_snapshot("narrow", path, text="\n".join(lines), start_line=1, end_line=420)
    lines[109] = "value_0109 = 9999"
    reply = engine.compute_delta("narrow", path, new_text="\n".join(lines[40:360]),
                                 start_line=41, end_line=360)
    assert reply["delta_mode"] == "unified_diff"
    assert reply["content"].count("-value_") == 1 and "-value_0109" in reply["content"]
    assert "+value_0109 = 9999" in reply["content"] and "value_0360" not in reply["content"]
    assert "@@ -68,5 +68,5 @@" in reply["content"]


@pytest.mark.parametrize("proof", ["absent", "summary", "partial", "stale", "stderr", "bad_utf8"])
def test_native_hook_cannot_claim_unseen_content(tmp_path, monkeypatch, proof):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    monkeypatch.setenv("CHIMERA_DIFF_DELTA_READ", "1")
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "view.txt"
    current = "final row\r\n" * 180
    target.write_bytes(current.encode() if proof != "bad_utf8" else b"\xffinal row\r\n" * 180)
    cid = f"unproved-native-{proof}"
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        event = dict(conversationId=cid, workspace=str(root), toolCall=dict(
            name="read_file", arguments=dict(Path=str(target), StartLine=1, EndLine=180),
        ))
        event.update({
            "absent": {}, "summary": {"output": "180 lines, 1980 bytes"},
            "partial": {"output": current[:-11]}, "stale": {"output": "first row\r\n" * 180},
            "stderr": {"stderr": current}, "bad_utf8": {"output": "\ufffdinal row\r\n" * 180},
        }[proof])
        runtime.hooks.handle_event("session_start", dict(workspace=str(root), conversationId=cid))
        runtime.hooks.handle_event("post_tool_use", event)
        args = dict(repo=str(root), conversation_id=cid, raw_unshaped=True,
                    ops=[dict(op="file_slice", path=target.name, start_line=1, end_line=180)])
        row = runtime.mcp.call_tool("chimera_xray_batch", args)["results"][0]
        assert not row.get("dedup_cached_in_context") and not row.get("delta_read")
        assert row["content"] == "\n".join(target.read_text(encoding="utf-8", errors="replace").splitlines())
    finally:
        runtime.close()


def test_delta_bound_counts_compressed_bytes_on_replacement_and_eviction(tmp_path):
    from chimera_tp.omega_spine.read_delta import DiffDeltaReadEngine

    engine = DiffDeltaReadEngine(max_compressed_bytes=4096)
    rng = random.Random(37)
    for index in range(64):
        text = rng.randbytes(1050).hex()
        path = tmp_path / f"file-{index // 2}.py"
        assert engine.record_snapshot("bounded", path, text=text, start_line=1, end_line=1)
        stats = engine.stats()
        assert 0 < stats["compressed_bytes"] <= 4096
        assert stats["compressed_bytes"] == sum(len(row["comp"]) for rows in engine._snaps.values()
                                                for row in rows.values())
    assert engine.compute_delta("bounded", path, new_text=text, start_line=1, end_line=1)["delta_mode"] == "unchanged"
    assert engine.compute_delta("bounded", tmp_path / "file-0.py", new_text=text, start_line=1, end_line=1) is None


@pytest.mark.parametrize("limit", [512, 1024, 3800, 7600])
def test_spill_budget_counts_every_stub_and_utf8_byte(tmp_path, monkeypatch, limit):
    import json

    from chimera_tp.omega_spine.streamable_mcp import get_xray_overflow_raw

    monkeypatch.setenv("CHIMERA_XRAY_ANTISPILL", "1")
    monkeypatch.setenv("CHIMERA_READ_DEDUP_GUARD", "1")
    path = tmp_path / ("nguồn-" + "đ" * 74 + ".txt")
    path.write_bytes(("nội dung\n" * 160).encode())
    read = _batch(tmp_path, conversation_id=f"budget-{limit}", max_bytes=limit)
    op = dict(op="file_slice", path=path.name, start_line=1, end_line=160)
    result = read(*([op] * 40))
    assert result["wire_shaped"] and result["count"] == 40
    assert len(json.dumps(result, ensure_ascii=False).encode()) == result["wire_bytes_after"] <= limit
    assert len(result["results"]) + result.get("results_omitted", 0) == 40
    restored = json.loads(get_xray_overflow_raw(result["overflow_raw_ref"]))
    assert len(restored["results"]) == 40
    assert all(row["content"].count("nội dung") == 160 for row in restored["results"])


@pytest.mark.parametrize(("code", "blocked", "calls"), [(32, 2, 3), (33, 1, 2), (32, 9, 6), (5, 1, 1)])
def test_atomic_replace_retries_only_transient_sharing_errors(tmp_path, monkeypatch, code, blocked, calls):
    from chimera_tp.omega_spine import streamable_mcp as mcp

    path = tmp_path / "locked.txt"
    path.write_bytes(b"old")
    seen = []
    replace = os.replace

    def sharing(source, target):
        seen.append((source, target))
        if len(seen) <= blocked:
            error = PermissionError("locked by reader")
            error.winerror = code
            raise error
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(mcp.os, "replace", sharing)
        if calls <= blocked:
            with pytest.raises(PermissionError):
                mcp._atomic_write_bytes(path, b"new")
            assert path.read_bytes() == b"old"
        else:
            mcp._atomic_write_bytes(path, b"new")
            assert path.read_bytes() == b"new"
    assert len(seen) == calls
    assert not list(tmp_path.glob("*.tmp"))


def test_atomic_replace_preserves_intervening_writer(tmp_path, monkeypatch):
    from chimera_tp.omega_spine import streamable_mcp as mcp

    path = tmp_path / "file.txt"
    path.write_bytes(b"old")

    def changed(source, target):
        target.write_bytes(b"external edit")
        error = PermissionError("locked by reader")
        error.winerror = 32
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(mcp.os, "replace", changed)
        with pytest.raises(OSError, match="Target changed"):
            mcp._atomic_write_bytes(path, b"new")
    assert path.read_bytes() == b"external edit"
    assert not list(tmp_path.glob("*.tmp"))


def test_anchor_edit_preserves_single_final_cr(tmp_path):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    src = tmp_path / "tail.txt"
    src.write_bytes(b"a = 1\rb = 2\r")
    server = StreamableMcpServer()
    row = server.call_tool("chimera_xray_batch", dict(
        repo=str(tmp_path), ops=[dict(op="file_slice", path=src.name, anchors=True,
                                     start_line=1, end_line=2)]))["results"][0]
    h2 = row["content"].splitlines()[1].split("|")[0]
    edit = dict(path=src.name, anchor_start=h2, anchor_end=h2,
                base_sha256=row["base_sha256"], new="b = 99")
    res = server.call_tool("chimera_atomic_patch", dict(
        repo=str(tmp_path), edits=[edit], auto_verify=False))

    assert res["ok"] is True
    assert src.read_bytes() == b"a = 1\rb = 99\r"

    edit = dict(path=src.name, start_line=2, end_line=2, new="b = 100")
    res = server.call_tool("chimera_atomic_patch", dict(
        repo=str(tmp_path), edits=[edit], auto_verify=False))

    assert res["ok"] is True
    assert b"\r\r" not in src.read_bytes()
    assert src.read_bytes() == b"a = 1\rb = 100\r"


@pytest.fixture
def fake_csharp_session(tmp_path):
    class FakeSession:
        def __init__(self):
            self.calls = []

        def note_csharp_activity(self, repo):
            self.calls.append(repo)
            return True

    (tmp_path / "App.cs").write_text(
        "public class DemoTarget { public int Run() => 1; }\n", encoding="utf-8")
    (tmp_path / "helper.py").write_text("def demo_py(): return 1\n", encoding="utf-8")
    return FakeSession()


def test_surgical_bundle_csharp_activity_on_live_and_speculative_hits(
        tmp_path, monkeypatch, fake_csharp_session):
    from types import SimpleNamespace

    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    monkeypatch.delenv("CHIMERA_DOTNET_ACTIVITY_LEASE", raising=False)
    server = StreamableMcpServer()
    fake = fake_csharp_session
    server.iron_cage._dotnet_session = fake
    args = dict(repo=str(tmp_path), symbol="DemoTarget")
    out = server.call_tool("chimera_surgical_bundle", args)
    assert out["ok"] is True
    assert "compiler_activity" not in out
    assert fake.calls == []

    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    out = server.call_tool("chimera_surgical_bundle", args)
    assert out.get("compiler_activity") == "renewed"
    assert len(fake.calls) == 1

    class SpeculativeCache:
        def make_symbol_key(self, repo, sym):
            return sym

        def get(self, key):
            assert key == "DemoTarget"
            return {
                "source_fp": xray.code_tree_fingerprint(
                    tmp_path, snapshot=xray._get_repo_snapshot(tmp_path)),
                "bundle": {
                    "ok": True,
                    "bytes": 100,
                    "definitions": [{"file": "App.cs", "body": "class DemoTarget {}"}],
                },
            }

    server._runtime_ref = SimpleNamespace(speculative_cache=SpeculativeCache())
    out = server.call_tool("chimera_surgical_bundle", args)
    assert out["speculative_hit"] is True
    assert out.get("compiler_activity") == "renewed"
    assert len(fake.calls) == 2


def test_xray_csharp_activity_follows_matched_files(tmp_path, monkeypatch, fake_csharp_session):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    server = StreamableMcpServer()
    fake = fake_csharp_session
    server.iron_cage._dotnet_session = fake

    def query(**op):
        return server.call_tool("chimera_xray_batch", dict(
            repo=str(tmp_path), ops=[op]))

    resp = query(op="regex_search", pattern="DemoTarget")
    assert "App.cs" in str(resp["results"][0])
    assert resp.get("compiler_activity") == "renewed"
    assert len(fake.calls) == 1

    resp = query(op="surgical_bundle", symbol="DemoTarget")
    assert resp.get("compiler_activity") == "renewed"
    assert len(fake.calls) == 2

    resp = query(op="regex_search", pattern="demo_py")
    assert resp["results"][0]["ok"] is True
    assert "helper.py" in str(resp["results"][0])
    assert "compiler_activity" not in resp
    assert len(fake.calls) == 2


def test_post_tool_use_only_renews_existing_csharp_session(tmp_path, monkeypatch, fake_csharp_session):
    from chimera_tp.omega_spine.runtime import OmegaSpineRuntime

    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    (tmp_path / "App.csproj").write_text("<Project />\n", encoding="utf-8")
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    cage = runtime.hooks.iron_cage

    def post_tool(name, path):
        runtime.hooks.handle_event("post_tool_use", {
            "workspace": str(tmp_path),
            "toolCall": {"name": name, "arguments": {"Path": str(tmp_path / path)}},
            "output": "ok",
        })

    cage._dotnet_session = None
    post_tool("read_file", "App.cs")
    assert cage._dotnet_session is None

    fake = fake_csharp_session
    cage._dotnet_session = fake
    post_tool("read_file", "App.cs")
    assert len(fake.calls) == 1
    post_tool("edit_file", "App.csproj")
    assert len(fake.calls) == 2
    post_tool("read_file", "helper.py")
    assert len(fake.calls) == 2


def test_git_diff_stat_truncated_mid_record_keeps_complete_rows(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    server = StreamableMcpServer()
    monkeypatch.setattr(server.iron_cage, "spawn_caged", lambda *args, **kwargs: {
        "ok": True,
        "exit_code": 0,
        "stdout": "10\t2\ta.py\0-\t-\tbin.dat\0" "5\t",
        "truncated": False,
    })
    row = server.call_tool("chimera_xray_batch", dict(
        repo=str(tmp_path), ops=[dict(op="git_diff_stat")]))["results"][0]
    assert row["ok"] is True
    assert row["truncated"] is True
    assert row["rows"] == [
        {"path": "a.py", "added": 10, "deleted": 2},
        {"path": "bin.dat", "added": None, "deleted": None},
    ]


def test_git_diff_stat_handles_renames_spaces_tabs_and_malformed_records(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    server = StreamableMcpServer()
    monkeypatch.setattr(server.iron_cage, "spawn_caged", lambda *args, **kwargs: {
        "ok": True,
        "exit_code": 0,
        "stdout": (
            "3\t1\t\0old dir/a.py\0new dir/b\t1.py\0"
            "bad\trecord\0"
            "x\t2\tskip.py\0"
            "4\t0\tspaced file.py\0"
            "2\t0\t\0dangling_old.py\0"
        ),
        "truncated": False,
    })
    row = server.call_tool("chimera_xray_batch", dict(
        repo=str(tmp_path), ops=[dict(op="git_diff_stat")]))["results"][0]
    assert row["ok"] is True
    assert row["truncated"] is True
    assert row["rows"] == [
        {"path": "old dir/a.py -> new dir/b\t1.py", "added": 3, "deleted": 1},
        {"path": "spaced file.py", "added": 4, "deleted": 0},
    ]
    for nul_truncated in ("1\t2\t\0", "1\t2\t\0old.cs\0"):
        monkeypatch.setattr(server.iron_cage, "spawn_caged", lambda *args, out=nul_truncated, **kwargs: {
            "ok": True,
            "exit_code": 0,
            "stdout": out,
            "truncated": False,
        })
        t_row = server.call_tool("chimera_xray_batch", dict(
            repo=str(tmp_path), ops=[dict(op="git_diff_stat")]))["results"][0]
        assert t_row["ok"] is True
        assert t_row["truncated"] is True
        assert t_row["rows"] == []


def test_bootstrap_skips_background_git_refresh_on_stub_git_dir_without_head(tmp_path, monkeypatch):
    from chimera_tp.omega_spine import streamable_mcp as m

    (tmp_path / ".git").mkdir()
    server = m.StreamableMcpServer()
    spawned = []
    monkeypatch.setattr(server.iron_cage, "spawn_caged", lambda *args, **kwargs: spawned.append(args) or {"ok": True})
    git = server.call_tool("chimera_bootstrap", {"repo": str(tmp_path)})["git"]
    assert git["is_git"] is True
    assert git["status_checked"] is False
    assert git["dirty"] is None
    assert spawned == []


def test_bootstrap_returns_before_git_status_then_uses_cache(tmp_path, monkeypatch):
    import shutil
    import time

    from chimera_tp.omega_spine import streamable_mcp as m

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    server = m.StreamableMcpServer()
    for name in ("_BOOTSTRAP_GIT_CACHE", "_BOOTSTRAP_GIT_INFLIGHT"):
        monkeypatch.setattr(m, name, type(getattr(m, name))())

    def slow_git(*args, **kwargs):
        time.sleep(0.35)
        return {"ok": True, "exit_code": 0, "stdout": " M a.py\n"}

    monkeypatch.setattr(shutil, "which", lambda cmd: "git")
    monkeypatch.setattr(server.iron_cage, "spawn_caged", slow_git)
    args = {"repo": str(tmp_path)}
    start = time.perf_counter()
    git = server.call_tool("chimera_bootstrap", args)["git"]
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert git["status_checked"] is False
    assert git["dirty"] is None
    assert elapsed_ms < 250

    deadline = time.monotonic() + 2
    while m._BOOTSTRAP_GIT_INFLIGHT or not m._BOOTSTRAP_GIT_CACHE:
        if time.monotonic() >= deadline:
            pytest.fail("Git status did not reach the bootstrap cache within 2s")
        time.sleep(0.01)

    git = server.call_tool("chimera_bootstrap", args)["git"]
    assert git["status_checked"] is True
    assert git["dirty"] is True
    assert git["modified"] == ["a.py"]
