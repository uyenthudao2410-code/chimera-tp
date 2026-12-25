"""BOM-marked files must pass the same gates before and after a verified edit."""
import hashlib
import sys

import pytest

from chimera_tp.omega_spine.contract_gate import check_python_contracts, python_syntax
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


@pytest.mark.parametrize("padding", [0, 180_000])
@pytest.mark.parametrize("text,ok", [
    ("\ufeffdef greeting(): return 'Chào'\r\n", True),
    ("\ufeff# coding: utf-8\nanswer = '🧪'\n", True),
    ("\ufeff\ufeffx = 1\n", False),
    ("\ufeff# coding: latin-1\nx = 1\n", False),
    ("\ufeffx = 1\n\ufeffy = 2\n", False),
    ("\ufeffdef f(:\n    return 1\n", False),
    ("message = 'a\ufeffb'\n", True),
])
def test_python_bom_matches_cpython_byte_semantics(text, ok, padding):
    source = text + "#" + "b" * padding
    try:
        compile(source.encode(), "mod.py", "exec", dont_inherit=True)
        expected = True
    except SyntaxError:
        expected = False
    assert expected is ok
    result = python_syntax(source, "mod.py")
    assert result["ok"] is expected, result
    if not expected:
        assert result["diagnostics"][0]["code"] == "PY_SYNTAX"


@pytest.mark.parametrize("padding", [0, 180_000])
def test_python_bom_does_not_hide_contract_errors(tmp_path, padding):
    bad = "\ufeffdef greet(name): pass\ngreet(wrong='a')\n#" + "x" * padding
    result = check_python_contracts(tmp_path, {"greet.py": bad})
    assert not result["ok"] and result["errors"][0]["code"] == "INVALID_KWARG"


@pytest.mark.parametrize("via_tx", [False, True])
def test_verified_python_round_trip_preserves_one_bom_and_crlf(tmp_path, monkeypatch, via_tx):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "local.db"))
    monkeypatch.setenv("CHIMERA_CHRONO_PRECOG", "0")
    mcp = StreamableMcpServer()
    common = dict(repo=str(tmp_path), conversation_id="bom-round-trip")
    file = tmp_path / "task.py"
    data = b"\xef\xbb\xbfdef calc(v):\r\n    return v + 1\r\n\r\noutside = 42\r\n"
    file.write_bytes(data)
    query = dict(op="nano_zoom", query="calc", path=file.name)
    zoom = mcp.call_tool("chimera_xray_batch", dict(common, ops=[query]))["results"][0]
    assert zoom["sha256"] == hashlib.sha256(data).hexdigest()
    edits = [dict(path=file.name, symbol="calc", sha256=zoom["sha256"],
                  new="def calc(v):\n    return v + 2")]
    verifier = tmp_path / "verify.py"
    marker = tmp_path / "ran"
    cmd = f'"{sys.executable}" -B verify.py'
    for value in (2, 3):
        verifier.write_text(
            f"from pathlib import Path\nPath('ran').write_text('{value}')\n"
            f"from task import calc\nassert calc(1) == {value}\n", encoding="utf8")
        if via_tx:
            result = mcp.call_tool("chimera_hive_cortex", dict(
                common, action="turn_transaction", edits=edits, rollback_on_verify_fail=True,
                verify=dict(cmd=cmd, use_cache=False, force=True, offload="local")))
            verification = result["verify"]
        else:
            result = mcp.call_tool("chimera_atomic_patch", dict(
                common, edits=edits, auto_verify=True, verify_cmd=cmd, verify_force=True))
            verification = result["verification"]
        assert marker.is_file() and marker.read_text() == str(value), verification
        assert result["ok"] == (value == 3) and verification["exit_code"] == 3 - value
        assert result["rolled_back"] == (value == 2)
        assert file.read_bytes() == (data if value == 2 else data.replace(b"+ 1", b"+ 2"))
    stale = mcp.call_tool("chimera_atomic_patch", dict(common, edits=edits))
    assert stale["stage"] == "anchor_stale" and not stale["written"]
