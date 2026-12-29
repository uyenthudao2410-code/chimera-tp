"""Regression cases for automatic context. No network or persistent user state."""
import hashlib
import json
from unittest.mock import patch

import pytest

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
from chimera_tp.platform.mnemosyne import MnemosyneCore


@pytest.fixture
def memory():
    core = MnemosyneCore(ephemeral=True)
    try:
        yield core
    finally:
        core.close()


@pytest.fixture
def cortex(tmp_path):
    store = AkashicCortex(tmp_path / "capsules.sqlite")
    try:
        yield store
    finally:
        store.close()


def test_scoped_indexed_preview_does_not_run_fts_or_expose_raw_content(memory, cortex, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    recorded = []
    for i in range(4):
        result = memory.raw.capture_tool_output(
            repo=str(root if i < 3 else tmp_path / "elsewhere" / root.name),
            cid="test", cmd="cmd password=private", output_text=f"private testmarker{i} diagnostic sample",
            exit_code=i,
        )
        recorded.append(result["raw_ref_id"])
    # Windows can assign the same timestamp to several consecutive calls.
    with memory.raw._conn as db:
        db.execute("UPDATE raw_tool_outputs SET ts = 123")
    sql = []
    memory.raw._conn.set_trace_callback(sql.append)
    with patch("chimera_tp.platform.mnemosyne.get_mnemosyne_core", return_value=memory), \
            patch.object(memory.raw, "recall", side_effect=AssertionError("global FTS")):
        result = StreamableMcpServer(cortex=cortex)._tool_bootstrap({"repo": str(root), "quick": False})
    primer = result["primer"]
    assert primer["recall_mode"] == "recent_repo_tools"
    preview = primer["raw_recall"]
    assert [p["raw_ref_id"] for p in preview] == recorded[1:3]
    assert [p["exit_code"] for p in preview] == [1, 2]
    assert "private" not in json.dumps(preview)
    assert not any("raw_chunks" in stmt for stmt in sql)
    stmt = next(s for s in sql if "FROM raw_tool_outputs" in s)
    plan = memory.raw._conn.execute("EXPLAIN QUERY PLAN " + stmt).fetchall()
    assert any("idx_rto_repo_ts" in row[-1] for row in plan)
    assert memory.raw.recent_tool_previews(str(root) + "-extra") == []
    assert memory.raw.recent_tool_previews("") == []
    assert memory.raw.recall("testmarker1", repo=str(root))["count"] > 0
    assert "private" in memory.raw.get_raw_slice(recorded[1])["text"]


def test_preview_skips_busy_store_and_does_not_follow_links(memory, tmp_path):
    with memory.raw._lock:
        assert memory.raw.recent_tool_previews(str(tmp_path)) == []
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "other.pdf").touch()
    (repo / "docs").mkdir()
    (repo / "docs" / "inside.pdf").touch()
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "skip.pdf").touch()
    for n in range(200):
        (repo / f"file-{n}").touch()
    try:
        (repo / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pass  # Unprivileged Windows accounts may lack symlink creation rights.
    tree, docs = memory.primer._repo_tree_and_docs(repo)
    assert len(tree) <= 36
    assert docs == ["docs/inside.pdf"]
    tree.clear()
    assert memory.primer._repo_tree_and_docs(repo)[0]


@pytest.mark.parametrize("pathext", [".CMD;.EXE;.BAT", ".cmd;.bat", ".cmd;.exe"])
def test_windows_inventory_preserves_shims_and_honours_extensions(memory, pathext):
    from chimera_tp.platform import mnemosyne

    def resolve(cmd):
        if cmd.lower() == "node.exe":
            return "node.EXE"
        if cmd == "git":
            return "git.CMD"
        if cmd.lower() == "pytest.exe":
            return "pytest.exe.bat"
        return None

    with patch.object(mnemosyne.sys, "platform", "win32"), \
            patch.dict(mnemosyne.os.environ, {"PATHEXT": pathext}), \
            patch.object(mnemosyne.shutil, "which", side_effect=resolve) as which:
        tools = memory.primer.env_fingerprint()["tools"]
    assert tools["git"] == "ok"
    assert tools["pytest"] == tools["rg"] == "absent"
    names = [call.args[0].lower() for call in which.call_args_list]
    if ".exe" in pathext.lower():
        assert tools["node"] == "ok"
        assert "node" not in names
    else:
        assert tools["node"] == "absent"
        assert not any(name.endswith(".exe") for name in names)


def test_failed_optional_preview_preserves_primer_and_times_slow_phase(memory, cortex, tmp_path):
    from chimera_tp.omega_spine import streamable_mcp

    server = StreamableMcpServer(cortex=cortex)
    now = 0.0

    def slow_preview(_repo):
        nonlocal now
        now += 0.105
        raise RuntimeError("private diagnostic")

    with patch("chimera_tp.platform.mnemosyne.get_mnemosyne_core", return_value=memory), \
            patch.object(streamable_mcp, "time") as clock:
        clock.perf_counter.side_effect = lambda: now
        args = {"repo": str(tmp_path), "quick": False}
        assert "phase_ms" not in server._tool_bootstrap(args)
        with patch.object(memory.raw, "recent_tool_previews", side_effect=slow_preview):
            result = server._tool_bootstrap(args)
    assert result["primer"]["env"]
    assert result["primer"]["raw_recall"] == []
    assert result["phase_ms"]["memory_error"] == 105.0
    assert sum(result["phase_ms"].values()) == result["elapsed_ms"]
    assert "private diagnostic" not in json.dumps(result)


def test_legacy_capsule_keys_preserve_checkout_scope(cortex):
    digest = hashlib.sha256(b"pass").hexdigest()
    cortex.put_symbol_capsule("C:/Case/Work", "x.py", digest, "x", "right", [])
    with cortex._conn as db:
        db.execute("UPDATE symbol_capsules SET repo = ?", ("C:\\Case\\WORK\\",))
    cortex.put_symbol_capsule("C:/Case/Work2", "x.py", digest, "x", "wrong", [])
    cortex.put_symbol_capsule("/case/work", "x.py", digest, "x", "posix", [])
    assert cortex.recent_capsule_paths("c:/case/work") == ["x.py"]
    assert cortex.recent_capsule_paths("/Case/Work") == []
    result = cortex.recall_for_files("C:/CASE/work", {"x.py": digest})
    assert [c["summary"] for c in result] == ["right"]


def test_stale_first_candidate_cannot_hide_the_next_verified_one(cortex, tmp_path):
    digest = hashlib.sha256(b"ok").hexdigest()
    for name in ["valid.py", "modified.py"]:
        (tmp_path / name).write_bytes(b"ok")
        cortex.put_symbol_capsule(str(tmp_path), name, digest, name, name, [])
    with cortex._conn as db:
        db.execute("UPDATE symbol_capsules SET updated_at = 1 WHERE rel_path = 'valid.py'")
    (tmp_path / "modified.py").write_bytes(b"changed")
    server = StreamableMcpServer(cortex=cortex)
    assert [c["summary"] for c in server._recent_capsules(tmp_path, 1)] == ["valid.py"]


def test_stale_edits_are_not_repairs_but_specific_fixes_survive(cortex):
    signature = ("- edit 6: target content not found in the file; "
                 "the Target must exactly match existing file text, including whitespace")
    repo = "E:/Repo"
    args = {"path": "server.js"}
    for hint in ("", "Fixed via edit_file on server.js"):
        cortex.record_tool_outcome("cid", repo, "edit_file", args, False, signature)
        result = cortex.record_tool_outcome("cid", repo, "edit_file", args, True, diff_hint=hint)
        assert result is None
    assert not cortex.repo_antibodies(repo)
    cortex.record_tool_outcome("cid", repo, "edit_file", args, False, signature)
    fix = "Read current revision and anchor on the updated function name"
    assert cortex.record_tool_outcome("cid", repo, "edit_file", args, True, diff_hint=fix)
    assert cortex.repo_antibodies(repo)[0]["fix_hint"] == fix
    with cortex._conn as db:
        db.execute("UPDATE immune_antibodies SET fix_hint='Fixed via edit_file on server.js'")
    assert cortex.repo_antibodies(repo) == []
    assert cortex.match_antibodies("server.js " + signature, repo=repo) == []
    assert cortex._conn.execute("SELECT count(*) FROM immune_antibodies").fetchone()[0] == 1


def test_recent_capsules_still_require_verified_content(cortex, tmp_path):
    server = StreamableMcpServer(cortex=cortex)
    source = tmp_path / "a.py"
    source.write_bytes(b"pass")
    digest = hashlib.sha256(b"pass").hexdigest()
    cortex.put_symbol_capsule(str(tmp_path), "a.py", digest, "f", "verified", [])
    assert server._recent_capsules(tmp_path, 1)[0]["summary"] == "verified"
    source.write_bytes(b"fail")
    assert server._recent_capsules(tmp_path, 1) == []
    source.write_bytes(b"pass")
    assert server._recent_capsules(tmp_path, 1)[0]["summary"] == "verified"
