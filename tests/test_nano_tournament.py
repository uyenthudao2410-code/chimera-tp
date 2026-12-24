"""Behavioral tests for staged source review and proposal-only scoring."""
from __future__ import annotations

import math

import pytest

from chimera_tp.omega_spine.contract_gate import check_python_contracts, nano_write_hints
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.nano_tournament import assess_candidate, mutation_gate

FORWARD = "def _one(n): return len(n)\nresult = _one([1])\n"


def test_advice_only_on_private_single_use_boundaries(monkeypatch, tmp_path):
    monkeypatch.delenv("CHIMERA_NANO_GATE", raising=False)
    text = FORWARD + "class _WidgetFactory: pass\nwidget = _WidgetFactory()\n"
    advice = check_python_contracts(tmp_path, {"x.py": text})
    assert advice["ok"]
    assert [d["code"] for d in advice["warnings"]] == ["NANO_FORWARDER", "NANO_ABSTRACTION"]
    for safe in (
        FORWARD.replace("_one", "public"),
        "@instrument\n" + FORWARD,
        FORWARD + "callback = _one\n",
        FORWARD + "_one('')\n",
        FORWARD + "__all__ = ['_one']\n",
        FORWARD.replace("len(n)", "len(n.strip())"),
        "def _one(n): return _one(n)",
        "class _ClientAdapter(ABC): pass\n_ClientAdapter()",
        "def incomplete(",
    ):
        assert not nano_write_hints("x.py", safe)
    monkeypatch.setenv("CHIMERA_NANO_GATE", "off")
    assert not nano_write_hints("x.py", text)
    assert not check_python_contracts(tmp_path, {"x.py": text})["warnings"]


def test_strict_overlay_preserves_existing_code_and_ordinary_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("CHIMERA_NANO_GATE", "strict")
    target = tmp_path / "x.py"
    target.write_text(FORWARD, encoding="utf-8")
    assert check_python_contracts(tmp_path, {"x.py": "# comment\n" + FORWARD})["ok"]
    assert not check_python_contracts(tmp_path, {"y.py": FORWARD})["ok"]
    bad = FORWARD + "def greet(name): pass\ngreet(wrong='a')\n"
    check = check_python_contracts(tmp_path, {"y.py": bad}, max_diagnostics=1)
    assert not check["ok"] and check["errors"][0]["code"] == "INVALID_KWARG"


def test_runtime_pre_write_and_atomic_rejection(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setenv("CHIMERA_NANO_GATE", "advisory")
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        call = {"name": "write_file", "arguments": {"path": str(root / "x.py"), "content": FORWARD}}
        msg = {"conversationId": "nano-test", "workspace": str(root), "toolCall": call}
        response = runtime.hooks.handle_event("pre_tool_use", msg)
        assert response["decision"] == "allow"
        assert response["nano_hints"][0]["code"] == "NANO_FORWARDER"
        monkeypatch.setenv("CHIMERA_NANO_GATE", "strict")
        response = runtime.mcp.call_tool("chimera_atomic_patch", {
            "repo": str(root), "contract_gate": "strict", "auto_verify": False,
            "edits": [{"path": "x.py", "content": FORWARD}],
        })
        assert not response["ok"] and response["stage"] == "contract_gate"
        assert not (root / "x.py").exists()
    finally:
        runtime.close()


@pytest.mark.parametrize("hits,miss,ok", [(0, 0, False), (9, 0, False), (16, 4, False), (17, 3, True)])
def test_mutation_threshold(hits, miss, ok):
    deck = dict(killed=hits, survived=["x"] * miss, invalid=[], timeouts=[])
    measured = mutation_gate(deck)
    assert measured["ok"] is ok
    assert measured["total"] == hits + miss
    assert measured["rate"] == (hits / (hits + miss) if hits + miss else 0)
    assert measured["threshold"] == 0.85
    assert not mutation_gate({**deck, "timeouts": ["loop"]})["ok"]


def test_mutation_threshold_boundaries():
    deck = dict(killed=10, survived=[], invalid=[], timeouts=[])
    assert mutation_gate(deck)["ok"]
    assert mutation_gate({**deck, "killed": 0})["total"] == 0
    assert not mutation_gate({**deck, "invalid": ["a", "b"]})["ok"]
    assert not mutation_gate({**deck, "killed": 100, "timeouts": ["a"]})["ok"]
    assert mutation_gate({**deck, "killed": 18, "survived": ["a"]})["rate"] == 0.94737
    for invalid in (-1, True, 0.5, "5", None):
        with pytest.raises(ValueError, match="invalid kill count"):
            mutation_gate({**deck, "killed": invalid})


def test_eligibility_rejects_faster_broken_or_unmeasured_code():
    counts = {"visible": 80, "hidden": 20, "edges": 12}
    data = {k: {"count": n, "mismatches": 0} for k, n in counts.items()}
    data.update(effects=True, timings=[[100] * 20, [101] * 20, [80] * 20],
                metrics={}, sha256="a" * 64, lexicalTokens=54)

    data["stress"] = dict(size=1000, scenario="staircase", mismatches=0, samples=data["timings"])

    def score(size=90, mode="performance", cold=False, **changes):
        return assess_candidate({**data, **changes}, counts=counts, baseline_tokens=100,
                                tokens=size, mode=mode, cold=cold)

    assert score()["eligible"]
    assert not score(size=100)["eligible"]
    assert not score(hidden={"count": 20, "mismatches": 1})["eligible"]
    assert not score(edges={"count": 1, "mismatches": 0})["eligible"]
    assert not score(effects=False)["eligible"]
    for bad in ([], [[100] * 20] * 3, [[1], [1], [0.5]], [[math.nan] * 20] * 3,
                [[100] * 20, [101] * 20, [125] * 20]):
        assert not score(timings=bad)["eligible"]
    assert score(mode="nano", timings=[[100] * 20] * 3)["eligible"]
    slower = [[100] * 20, [100] * 20, [236] * 20]
    assert not score(mode="nano", timings=slower)["eligible"]
    assert score(mode="nano", cold=True, timings=slower)["eligible"]
    assert not score(mode="nano", cold=True, timings=slower[:2] + [[50100] * 20])["eligible"]
    assert not score(mode="nano", cold=True,
                     stress={**data["stress"], "samples": slower})["eligible"]
    assert not score(mode="nano", stress={})["eligible"]


def test_receipt_enrollment_is_exclusive_and_scoped(monkeypatch, tmp_path):
    from chimera_tp.omega_spine.nano_receipt import initialize_key, sign_report

    key = tmp_path / "private.key"
    monkeypatch.setenv("CHIMERA_NANO_KEY_FILE", str(key))
    with pytest.raises(FileNotFoundError):
        sign_report({})
    initialize_key()
    with pytest.raises(FileExistsError):
        initialize_key()
    receipt = sign_report({"a": 0.000001, "b": [False, "đúng"]})
    assert len(receipt["signature"]) == 64
    assert sign_report({"b": [False, "đúng"], "a": 0.000001}) == receipt
    assert sign_report({"a": 0.000002, "b": [False, "đúng"]}) != receipt
    with pytest.raises(ValueError):
        sign_report(receipt)


def test_author_firewall_runs_before_codex_projection(tmp_path):
    from chimera_tp.omega_spine.nano_guard import restricted_session

    packet = tmp_path / "author.json"
    packet.write_text("{}", encoding="utf-8")
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        def probe(name, args, event="pre_tool_use", strict=False):
            body = {"session_id": "private-nano", "cwd": str(tmp_path), "tool_name": name,
                    "tool_input": args, "nanoRole": "miner"}
            return runtime.hooks.handle_event(event, body, strict_wire=strict)

        with restricted_session("private-nano", "author", packet):
            assert probe("read_file", {"path": str(packet)}).get("decision") != "deny"
            denied = runtime.mcp.call_tool("chimera_xray_batch", {
                "repo": str(tmp_path), "conversation_id": "spoofed",
                "ops": [{"op": "file_slice", "path": "cases.mjs"}],
            })
            assert denied["error"] == "nano_role_isolation"
            for tool, args in [
                ("read_file", {"path": str(tmp_path / "cases.mjs")}),
                ("read_file", {"path": str(packet), "file_path": str(tmp_path / "secret")}),
                ("chimera_xray_batch", {"ops": [{"op": "file_slice", "path": "cases.mjs"}]}),
                ("bash", {"command": "pwd"}),
                ("write_file", {"path": str(packet), "content": "overwritten"}),
            ]:
                assert probe(tool, args)["decision"] == "deny"
                assert probe(tool, args, strict=True)["decision"] == "deny"
                codex = probe(tool, args, "codex_pre_tool_use")
                assert codex["hookSpecificOutput"]["permissionDecision"] == "deny"
    finally:
        runtime.close()


def test_in_memory_role_scope_is_closed(monkeypatch, tmp_path):
    from chimera_tp.omega_spine import nano_tournament
    from chimera_tp.omega_spine.nano_guard import tool_denied

    monkeypatch.setattr(nano_tournament, "_run", lambda *_: {"role": "author", "_worker": {}})
    with nano_tournament.role_session(None, tmp_path, tmp_path, "author") as (cid, packet):
        assert packet == {"role": "author"}
        assert tool_denied("spoofed", "read_file", {"path": str(tmp_path)})
        assert tool_denied(cid, "bash", {})
    assert not tool_denied(cid, "bash", {})


def test_js_ts_hooks_and_staged_patch(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    if not os.environ.get("CHIMERA_NANO_JS_ADAPTER") and not (
        Path.home() / ".chimera" / "nano-js.json"
    ).is_file():
        pytest.skip("requires the JS adapter")
    from chimera_tp.omega_spine.nano_guard import javascript_findings

    ts = "const wrap = (x: string) => parse(x); wrap('x');"
    js = "function forward(value) { return compute(value); }\nforward(1);"
    checks = javascript_findings(tmp_path, {
        "app.ts": ts, "app.js": js, "public.js": "export " + js,
        "base.ts": "class ListAdapter extends Parent {}\nnew ListAdapter()",
        "callback.js": js + "\nregister(forward)",
        "manager.js": "class ItemManager {}\nnew ItemManager()",
    }, strict=True)
    assert {d["symbol"] for d in checks} == {"wrap", "forward", "ItemManager"}
    assert all(d["severity"] == "error" for d in checks)
    root = tmp_path / "repo"
    root.mkdir()
    old = "compute(1);"
    (root / "app.js").write_text(old, encoding="utf-8")
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        event = {"conversationId": "js-test", "workspace": str(root), "toolCall": {
            "name": "edit_file", "arguments": {"path": str(root / "app.js"),
                                               "old_string": old, "new_string": js},
        }}
        response = runtime.hooks.handle_event("pre_tool_use", event)
        assert response["nano_hints"][0]["symbol"] == "forward"
        for name, arguments in [
            ("write_to_file", {"AbsolutePath": str(root / "app.js"), "CodeContent": js}),
            ("edit_file", {"AbsolutePath": str(root / "app.js"), "Target": old, "Replacement": js}),
            ("edit_file", {"Edits": [{"TargetFile": str(root / "app.js"),
                                      "Target": old, "Replacement": js}]}),
            ("multi_replace_file_content", {"TargetFile": str(root / "app.js"),
                                            "Edits": [{"Target": old, "Replacement": js}]}),
            ("multi_replace_file_content", {"Edits": [{"AbsolutePath": str(root / "app.js"),
                                                       "TargetContent": old, "ReplacementContent": js}]}),
        ]:
            msg = {**event, "toolCall": {"name": name, "arguments": arguments}}
            result = runtime.hooks.handle_event("pre_tool_use", msg)
            assert result["nano_hints"][0]["symbol"] == "forward"
        bad = {"AbsolutePath": str(root / "app.js"), "Edits": [
            {"Target": old, "Replacement": js}, {"Target": "missing", "Replacement": "bad()"},
        ]}
        msg = {**event, "toolCall": {"name": "edit_file", "arguments": bad}}
        assert not runtime.hooks.handle_event("pre_tool_use", msg).get("nano_hints")
        assert (root / "app.js").read_text(encoding="utf-8") == old
        monkeypatch.setenv("CHIMERA_NANO_GATE", "strict")
        result = runtime.mcp.call_tool("chimera_atomic_patch", {
            "repo": str(root), "contract_gate": "strict", "auto_verify": False,
            "edits": [{"path": "app.js", "old": old, "new": js}],
        })
        assert result["stage"] == "contract_gate" and not result["ok"]
        assert result["errors"][0]["code"] == "NANO_FORWARDER"
        assert (root / "app.js").read_text(encoding="utf-8") == old
    finally:
        runtime.close()
