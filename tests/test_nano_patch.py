"""End-to-end checks of revision-bound edits on disposable files."""
import hashlib
import os
import sys

import pytest

from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
from chimera_tp.omega_spine.nano_guard import restricted_session


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "sandbox.db"))
    monkeypatch.setenv("CHIMERA_CHRONO_PRECOG", "0")
    mcp = StreamableMcpServer()
    args = dict(repo=str(tmp_path), conversation_id="nano-proof")
    file = tmp_path / "task.py"
    file.write_text("def calc(v):\n    return v + 1\n\nflag = 1\n", encoding="utf8")
    return mcp, args, file


def edit(file, symbol="calc", new="def calc(v):\n    return v + 2", **options):
    return {"path": file.name, "symbol": symbol, "new": new,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(), **options}


def patch(setup, spec=None, **kwargs):
    server, args, file = setup
    return server.call_tool("chimera_atomic_patch", dict(args, edits=[spec or edit(file)], **kwargs))


def zoom(setup, **kwargs):
    server, args, file = setup
    return server.call_tool("chimera_xray_batch", dict(args, ops=[
        dict(op="nano_zoom", query="calc", path=file.name, **kwargs)]))["results"][0]


@pytest.mark.parametrize("eol", [b"\r", b"\r\n", b"\n"])
def test_exact_revision_and_eol(setup, eol):
    _, _, file = setup
    raw = b"\xef\xbb\xbf" + file.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", eol)
    file.write_bytes(raw)
    info = zoom(setup)
    assert info["ok"] and info["kind"] == "source_lines"
    spec = edit(file, sha256=info["sha256"])
    preview = patch(setup, spec, dry_run=True)
    assert preview["ok"] and file.read_bytes() == raw and not preview["written"]
    assert preview["nano_edits"][0]["lines"] == [1, 2]
    made = patch(setup, spec)
    assert made["ok"] and made["nano_edits"][0]["symbol"] == "calc"
    assert file.read_bytes() == raw.replace(b"+ 1", b"+ 2")
    assert patch(setup, spec)["stage"] == "anchor_stale"


def test_real_landmark_and_edge_refusals(setup):
    server, args, file = setup
    prefix = "def calc(v):\n" + "    v += 1\n" * 168
    file.write_text(prefix + "    if v:\n        return 3\n    return 0\n", encoding="utf8")
    info = zoom(setup)
    section = 170
    part = zoom(setup, section=section, sha256=info["sha256"])
    assert part["start_line"] == 170 and part["end_line"] == 171
    spec = edit(file, new="    if v:\n        return 4", section=section)
    before = file.read_bytes()
    for changes in [dict(section=168), dict(section=True), dict(section=-1), dict(new=""), dict(delete=True),
                    dict(sha256=""), dict(symbol="CALC"), dict(symbol=1), dict(old=""), dict(section=300),
                    dict(symbol="ca"), dict(new="    if v:\n        return ("), dict(new="    pass\noutside=3")]:
        result = patch(setup, {**spec, **changes})
        assert not result["ok"] and not result["written"], changes
        assert file.read_bytes() == before
    dup = server.call_tool("chimera_atomic_patch", dict(args, edits=[spec, spec]))
    assert not dup["ok"] and file.read_bytes() == before
    assert patch(setup, spec)["ok"]
    assert file.read_bytes() == before.replace(b"return 3", b"return 4")


def test_ambiguous_role_and_adjacent_statements(setup):
    mcp, args, file = setup
    for text in ("def calc(v): return 1\ndef calc(v): return 2\n",
                 "calc = 1; keep = 3\n", "only_calc=42\n"):
        file.write_text(text, encoding="utf8")
        raw = file.read_bytes()
        assert not patch(setup)["ok"]
        assert file.read_bytes() == raw
    with restricted_session("nano-proof", "author"):
        assert patch(setup)["error"] == "nano_role_isolation"
        attempt = mcp.call_tool("chimera_xray_batch", dict(args, ops=[dict(op="nano_test_zoom", path=file.name)]))
        assert attempt["error"] == "nano_role_isolation"


def transaction(setup, cmd, spec=None):
    mcp, args, file = setup
    return mcp.call_tool("chimera_hive_cortex", dict(
        args, action="turn_transaction", edits=[spec or edit(file)],
        verify={"cmd": cmd, "force": True, "use_cache": False}, rollback_on_verify_fail=True))


def test_real_verify_and_rollback(setup):
    _, _, file = setup
    check = file.with_name("check.py")
    raw = file.read_bytes()
    check.write_text("from task import calc\nassert calc(1) == 2\n", encoding="utf8")
    command = f'"{sys.executable}" -B check.py'
    failed = transaction(setup, command)
    assert not failed["ok"] and failed["verify"]["exit_code"] == 1
    assert failed["rolled_back"] and file.read_bytes() == raw
    check.write_text("from task import calc\nassert calc(1) == 3\n", encoding="utf8")
    passed = transaction(setup, command)
    assert passed["ok"] and passed["verify"]["exit_code"] == 0
    assert not passed["rolled_back"] and b"v + 2" in file.read_bytes()


def test_no_rollback_over_concurrent_edit(setup, monkeypatch):
    server, _, file = setup

    def concurrent(_args):
        file.write_bytes(b"external=42\n")
        return {"ok": False, "exit_code": 1}

    monkeypatch.setattr(server, "_tool_commit_verify", concurrent)
    result = transaction(setup, "simulated")
    assert not result["ok"] and not result["rolled_back"]
    assert result["rollback_conflicts"] == [file.name]
    assert file.read_bytes() == b"external=42\n"


@pytest.mark.skipif(not os.environ.get("CHIMERA_NANO_JS_ADAPTER"), reason="local adapter required")
@pytest.mark.parametrize("format", ["mjs", "ts"])
def test_javascript_ast_gate_and_section(setup, format):
    mcp, args, file = setup
    file = file.with_suffix("." + format)
    setup = mcp, args, file
    typ = ": number" if format == "ts" else ""
    header = f"export function calc(v{typ}) {{\n"
    original = header + "  v++;\n" * 162 + "  if (v) {\n    return 2;\n  }\n  return 1;\n}\n"
    file.write_text(original, encoding="utf8")
    info = zoom(setup)
    section = 164
    spec = edit(file, sha256=info["sha256"], section=section, new="  if (v) {\n    return 5;\n  }")
    assert not patch(setup, {**spec, "new": "  const v = ;"})["ok"]
    assert file.read_text() == original
    result = patch(setup, spec)
    assert result["ok"] and "return 5" in file.read_text()
    assert not patch(setup, edit(file, new=header + "}\nconst injected=1;"))["ok"]
    assert patch(setup, edit(file, new=header + "  return 7;\n}"))["ok"]
    file.write_text(header + "} const keep = 42;", encoding="utf8")
    assert not patch(setup, edit(file, new=header + "}"))["ok"]


def test_multi_symbol_bottom_up_and_timeout_rejection(setup):
    server, args, file = setup
    file.write_bytes(b"def calc(v):\n    return v\n\ndef handle():\n    return 3\n")
    before = file.read_bytes()
    edits = [edit(file, "handle", "def handle():\n    return 4"),
             edit(file, new="def calc(v):\n    z = v + 3\n    return z")]
    for bad in ("not a timeout", -1, "nan"):
        result = server.call_tool("chimera_hive_cortex", dict(
            args, action="turn_transaction", edits=edits, verify={"timeout_s": bad}))
        assert not result["ok"] and file.read_bytes() == before
    result = server.call_tool("chimera_atomic_patch", dict(args, edits=edits))
    assert result["ok"] and len(result["nano_edits"]) == 2
    assert file.read_bytes() == b"def calc(v):\n    z = v + 3\n    return z\n\ndef handle():\n    return 4\n"


@pytest.mark.parametrize("intervene", [False, True])
def test_write_failure_reports_conflict_on_modified_first_file(setup, monkeypatch, intervene):
    from chimera_tp.omega_spine import streamable_mcp as api

    mcp, args, file = setup
    other = file.with_name("peer.py")
    before = file.read_bytes()
    other.write_bytes(before)
    real = api._atomic_write_bytes

    def fail_second(path, data):
        if path == other:
            if intervene:
                file.write_bytes(b"outside=1\n")
            raise PermissionError("cannot write peer")
        real(path, data)

    monkeypatch.setattr(api, "_atomic_write_bytes", fail_second)
    result = mcp.call_tool("chimera_hive_cortex", dict(
        args, action="turn_transaction", edits=[edit(file), edit(other)],
        verify={"cmd": "unused"}, rollback_on_verify_fail=True))
    assert not result["ok"] and result["patch"]["stage"] == "write"
    assert result["rolled_back"] == (not intervene)
    assert file.read_bytes() == (b"outside=1\n" if intervene else before)
    assert other.read_bytes() == before
    assert result["rollback_conflicts"] == ([file.name] if intervene else [])
    assert result["rolled_back_files"] == ([] if intervene else [file.name])


def test_recheck_second_file_after_first_write(setup, monkeypatch):
    from chimera_tp.omega_spine import streamable_mcp as api

    mcp, args, file = setup
    other = file.with_name("peer.py")
    original = file.read_bytes()
    other.write_bytes(original)
    real = api._atomic_write_bytes

    def change_second(path, data):
        real(path, data)
        if path == file and data != original:
            other.write_bytes(b"external=1\n")

    monkeypatch.setattr(api, "_atomic_write_bytes", change_second)
    result = mcp.call_tool("chimera_atomic_patch", dict(args, edits=[edit(file), edit(other)]))
    assert not result["ok"] and result["rolled_back"]
    assert file.read_bytes() == original
    assert other.read_bytes() == b"external=1\n"


def test_verifier_exception_restores_exact_revision(setup, monkeypatch):
    server, _, file = setup
    before = file.read_bytes()

    def raises(_):
        raise OSError("interrupted")

    monkeypatch.setattr(server, "_tool_commit_verify", raises)
    result = transaction(setup, "stub")
    assert not result["ok"] and result["rolled_back"]
    assert file.read_bytes() == before


@pytest.mark.parametrize("verify", [
    {"changed_files": 1}, {"changed_files": "x.py"}, {"changed_files": [None]},
    {"changed_files": [""]}, {"timeout_s": True}, {"cmd": ["wrong"]},
])
def test_bad_verification_options_leave_disk_untouched(setup, verify):
    mcp, args, file = setup
    original = file.read_bytes()
    result = mcp.call_tool("chimera_hive_cortex", dict(
        args, action="turn_transaction", edits=[edit(file)],
        verify=verify, rollback_on_verify_fail=True))
    assert not result["ok"] and result.get("written") == []
    assert file.read_bytes() == original


@pytest.mark.parametrize("mode", ["auto", "transaction"])
@pytest.mark.parametrize("failure", ["nonzero", "changed_then_ok", "exception", "no_result"])
def test_nano_failure_never_certifies_or_erases_concurrent_writes(setup, mode, failure, monkeypatch):
    server, args, file = setup
    other = file.with_name("other.py")
    original = file.read_bytes()
    other.write_bytes(original)
    external = b"external = 1\n"

    def verify(spec):
        assert sorted(spec["changed_files"]) == ["other.py", "task.py"]
        if failure == "exception":
            raise OSError("interrupted")
        if failure == "no_result":
            return None
        if failure == "changed_then_ok":
            file.write_bytes(external)
            return {"ok": True, "exit_code": 0}
        return {"ok": False, "exit_code": 17}

    monkeypatch.setattr(server, "_tool_commit_verify", verify)
    options = dict(args, edits=[edit(file), edit(other)])
    if mode == "transaction":
        result = server.call_tool("chimera_hive_cortex", dict(
            options, action="turn_transaction", verify=True, rollback_on_verify_fail=True))
    else:
        result = server.call_tool("chimera_atomic_patch", dict(options, auto_verify=True))
    assert not result["ok"]
    assert other.read_bytes() == original
    if failure == "changed_then_ok":
        assert not result["rolled_back"]
        assert result["rollback_conflicts"] == [file.name]
        assert result["rolled_back_files"] == [other.name]
        assert file.read_bytes() == external
    else:
        assert result["rolled_back"] and result["rollback_conflicts"] == []
        assert sorted(result["rolled_back_files"]) == ["other.py", "task.py"]
        assert file.read_bytes() == original


def test_failed_legacy_auto_verify_keeps_its_diagnostic_contract(setup, monkeypatch):
    server, _, file = setup
    original = file.read_bytes()
    monkeypatch.setattr(server, "_tool_commit_verify", lambda args: {"ok": False, "exit_code": 1})
    result = patch(setup, {"path": file.name, "old": "v + 1", "new": "v + 3"}, auto_verify=True)
    assert not result["ok"] and not result["rolled_back"]
    assert file.read_bytes() == original.replace(b"+ 1", b"+ 3")


def test_direct_nano_auto_verify_uses_the_new_bytes(setup):
    _, _, file = setup
    check = file.with_name("check.py")
    original = file.read_bytes()
    check.write_text("from task import calc\nassert calc(1) == 2\n", encoding="utf8")
    command = f'"{sys.executable}" -B check.py'
    failed = patch(setup, auto_verify=True, verify_cmd=command, verify_force=True)
    assert not failed["ok"] and failed["verification"]["exit_code"] == 1
    assert failed["rolled_back"] and file.read_bytes() == original
    check.write_text("from task import calc\nassert calc(1) == 3\n", encoding="utf8")
    passed = patch(setup, auto_verify=True, verify_cmd=command, verify_force=True)
    assert passed["ok"] and passed["verification"]["exit_code"] == 0
    assert not passed["rolled_back"] and b"v + 2" in file.read_bytes()
