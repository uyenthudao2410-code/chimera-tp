from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import sys

import pytest

from chimera_tp.omega_spine.nano_projection import _CACHE, _CACHE_LIMIT, project_file
from chimera_tp.omega_spine.py_nano_oracle import scan


def test_multibyte_pagination_focus_and_invalidations(tmp_path):
    code = '''class Panel:
    @staticmethod
    async def draw(
        label: str = "🌳",
    ) -> None:
        print(label)
        return "/api/ok"
'''
    code += "LONG = '" + ("cây🌲" * 300) + "'\n"
    code += "".join(f"def m{i}(v): return {i}\n" for i in range(80))
    target = tmp_path / "tree.py"
    target.write_bytes(code.encode())
    full = project_file(target, full=True)
    assert full["sha256"] == sha256(target.read_bytes()).hexdigest()
    assert "async def Panel.draw(" in full["content"]
    assert 'route /api/ok' in full["content"]
    assert "print(" not in full["content"] and "cây" not in full["content"]
    view = project_file(target, limit=256)
    assert view["cache_hit"] and view["truncated"]
    with pytest.raises(ValueError, match="continuation requires"):
        project_file(target, offset=view["next_offset"])
    chunks = []
    while True:
        chunks.append(view["content"])
        if view["next_offset"] is None:
            break
        view = project_file(target, limit=256, expected=full["sha256"], offset=view["next_offset"])
    assert "".join(chunks) == full["content"]
    assert project_file(target, focus="Panel.draw")["content"] == "\n".join(code.splitlines()[1:7])
    assert project_file(target, focus=6)["symbol"] == "Panel.draw"
    first = project_file(target, focus="LONG", limit=258)
    assert 250 < len(first["content"].encode()) <= 258
    assert first["next_offset"] == len(first["content"].encode())
    original = target.stat()
    target.write_bytes(code.replace("draw", "show").encode())
    os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns))
    with pytest.raises(ValueError, match="source changed"):
        project_file(target, expected=full["sha256"], offset=first["next_offset"])
    assert "Panel.show" in project_file(target, full=True)["content"]
    assert sum(map(len, _CACHE.values())) <= _CACHE_LIMIT


def test_folded_does_not_execute(tmp_path):
    target = tmp_path / "bad.py"
    marker = tmp_path / "marker"
    target.write_text(f"open({str(marker)!r}, 'w')\ndef a(): pass\ndef a(): return 2\n")
    with pytest.raises(ValueError, match="ambiguous"):
        project_file(target, focus="a")
    assert not marker.exists()
    assert project_file(target, focus=3)["content"] == "def a(): return 2"
    target.write_bytes(b"def broken(\n")
    with pytest.raises(ValueError, match="projection_parse_failed"):
        project_file(target)
    target.write_bytes(b" " * 2_500_001)
    with pytest.raises(ValueError, match="exceeds"):
        project_file(target)


def test_import_graph_handles_tests_cycles_aliases_and_unknowns(tmp_path):
    src = tmp_path / "chimera_tp"
    legacy = src / "legacy"
    legacy.mkdir(parents=True)
    tests = tmp_path / "tests"
    tests.mkdir()
    (src / "__init__.py").write_text("")
    (legacy / "__init__.py").write_text("_NAMES = frozenset({'v9_sample'})")
    (legacy / "v9_sample.py").write_text("raise AssertionError('must not import')\n")
    (src / "cli.py").write_text("from . import v9_sample\nfrom .worker import process")
    (src / "worker.py").write_text("import chimera_tp.cli\n__import__(unknown)")
    (src / "solo.py").write_text("def run(): return True")
    (src / "plugin.py").write_text("x = 3")
    (src / "invalid.py").write_text("syntax?")
    (tests / "test_it.py").write_text("from chimera_tp.solo import run\nimport chimera_tp.cli")
    result = scan(tmp_path, entries=("chimera_tp.cli",))
    rows = {Path(r["file"]).name: r for r in result["modules"]}
    assert result["history"] == "unavailable"
    assert rows["v9_sample.py"]["group"] == "production"
    assert rows["v9_sample.py"]["legacy_alias"]
    assert rows["worker.py"]["affected_tests"] == 1
    assert rows["solo.py"]["direct_tests"] == ["tests/test_it.py"]
    assert rows["solo.py"]["group"] == "test_only"
    assert rows["plugin.py"]["group"] == "unresolved"
    assert result["dynamic_files"] == ["chimera_tp/worker.py"]
    assert result["unparsed"] == [{"file": "chimera_tp/invalid.py", "error": "SyntaxError"}]
    assert "chimera_tp.solo" not in sys.modules
    assert scan(tmp_path, entries=("unknown",))["missing"] == ["unknown"]


def test_mcp_page_budget_includes_escaped_characters(tmp_path):
    import json

    target = tmp_path / "quotes.py"
    code = "TEMPLATE = '" + '"' * 8000 + "'"
    target.write_bytes(code.encode())
    view = project_file(target, focus="TEMPLATE", limit=6000)
    parts = []
    while True:
        assert len(json.dumps(view, ensure_ascii=False).encode()) < 7200
        parts.append(view["content"])
        if view["next_offset"] is None:
            break
        view = project_file(target, focus="TEMPLATE", limit=6000, expected=view["sha256"],
                            offset=view["next_offset"])
    assert "".join(parts) == code
    with pytest.raises(ValueError, match="offset"):
        project_file(target, offset=True, expected=view["sha256"])


def test_python_overlay_counts_only_collected_tests_loading_the_target(tmp_path):
    from chimera_tp.omega_spine.py_nano_mutations import evaluate, plan

    src = tmp_path / "chimera_tp"
    src.mkdir()
    (src / "__init__.py").write_bytes(b"")
    code = b"def incr(n):\n    return n + 1\n"
    target = src / "sample.py"
    target.write_bytes(code)
    suite = tmp_path / "tests" / "test_use.py"
    suite.parent.mkdir()
    name = suite.relative_to(tmp_path).as_posix()
    suite.write_text("from chimera_tp.sample import incr\ndef test_it(): assert incr(2) == 3\n")
    report = evaluate(tmp_path, "chimera_tp.sample", "incr", [name], jobs=2)
    assert report["stable"] and report["tested"] == report["killed"] == 3
    assert report["status"] == "needs_stronger_tests"  # fewer than ten variants
    assert [m["site"] for m in report["mutations"]] == plan(code, "*", 48)
    assert target.read_bytes() == code
    assert not (src / "__pycache__").exists()
    assert not (tmp_path / ".pytest_cache").exists()
    for content in [
        "def test_it(): pass\n",
        "import pytest\nfrom chimera_tp.sample import incr\ndef test_it(): pytest.skip('unavailable')\n",
        "from chimera_tp.sample import incr\ndef test_it(): assert incr(2) == 9\n",
    ]:
        suite.write_text(content)
        rejected = evaluate(tmp_path, "chimera_tp.sample", "incr", [name])
        assert rejected["status"] == "baseline_rejected"
        assert "mutations" not in rejected
    with pytest.raises(ValueError):
        evaluate(tmp_path, "chimera_tp.sample", "incr", ["chimera_tp/sample.py"])
    with pytest.raises(ValueError):
        evaluate(tmp_path, "chimera_tp.sample", "incr", [name], jobs=5)
    with pytest.raises(ValueError):
        plan(code, "incr", 49)


def test_summary_is_one_page_searches_complete_index_and_keeps_routes(tmp_path):
    target = tmp_path / "large.py"
    code = ["LABEL = 'hidden'", "class View:", "    def show(self): return '/api/ping'"]
    code.extend(f"def count_{n}(value): return value + {n}" for n in range(600))
    target.write_text("\n".join(code), encoding="utf-8")
    import json

    default = project_file(target, detail="summary")
    assert default["complete"] and default["omitted"]
    assert len(json.dumps(default, ensure_ascii=False).encode()) <= 4500
    summary = project_file(target, detail="summary", limit=256)
    assert summary["complete"] and summary["next_offset"] is None
    assert len(summary["content"].encode()) <= 256
    assert summary["categories"] == {"class": 1, "function": 601, "route": 1}
    assert summary["shown"] + summary["omitted"] == 603
    assert summary["bindings_skipped"] == 1 and summary["omitted"] > 0
    assert "LABEL" not in summary["content"]
    assert "2-3 View" in summary["content"] and "3 /api/ping" in summary["content"]
    assert "603 count_599" in summary["content"]
    missing = next(f"count_{n}" for n in range(500, 599) if f"count_{n}" not in summary["content"])
    matched = project_file(target, query=missing.upper(), detail="summary")
    assert matched["matched"] == matched["shown"] == 1 and missing in matched["content"]
    assert missing in project_file(target, focus=missing, expected=summary["sha256"])["content"]
    assert project_file(target, query=".*")["matched"] == 0
    assert project_file(target, query="LABEL")["matched"] == 1
    for kwargs in ({"query": 23}, {"query": "a\nb"}, {"focus": "LABEL", "query": "label"},
                   {"offset": 1, "detail": "summary"}, {"detail": "headers"}):
        with pytest.raises(ValueError):
            project_file(target, **kwargs)
    chunks = []
    offset = 0
    while offset is not None:
        page = project_file(target, query="count_4", offset=offset, limit=512,
                            expected=summary["sha256"])
        chunks.append(page["content"])
        offset = page["next_offset"]
    assert len(chunks) > 1
    assert "".join(chunks) == project_file(target, query="COUNT_4", full=True)["content"]


def test_summary_shares_space_and_keeps_exact_search_hit(tmp_path):
    source = tmp_path / "many_routes.py"
    routes = [f"ROUTE_{i} = '/api/find/{i}'" for i in range(500)]
    methods = [f"    def find_{i}(self): return {i}" for i in range(300)]
    source.write_text("\n".join(["class Api:", *methods, "def find(): pass", *routes]))
    summary = project_file(source, detail="summary", limit=256)
    assert summary["omitted"] > 500
    assert "1-301 Api" in summary["content"].splitlines()
    assert " Api.find_0" in summary["content"]
    assert " /api/find/0" in summary["content"]
    hit = project_file(source, detail="summary", query="FIND", limit=256)
    assert "302 find" in hit["content"].splitlines()
    assert hit["matched"] == 801
    assert len(hit["content"].encode()) <= 256
    assert hit["shown"] + hit["omitted"] + hit["bindings_skipped"] == hit["matched"]


def test_five_default_roots_separate_dispatcher_hooks_and_cli(tmp_path):
    src = tmp_path / "chimera_tp"
    spine = src / "omega_spine"
    spine.mkdir(parents=True)
    for f in ("__init__", "cli", "__main__"):
        (src / f"{f}.py").write_text("")
    (src / "daemon_entry.py").write_text("from . import server_only")
    (src / "server_only.py").write_text("raise RuntimeError('do not run')")
    (spine / "__init__.py").write_text("")
    (spine / "streamable_mcp.py").write_text("from . import hook_router")
    (spine / "hook_router.py").write_text("")
    report = scan(tmp_path)
    assert len(report["entries"]) == 5 and not report["missing"]
    rows = {row["file"]: row for row in report["modules"]}
    assert rows["chimera_tp/server_only.py"]["roots"] == ["chimera_tp.daemon_entry"]
    assert len(rows["chimera_tp/omega_spine/hook_router.py"]["roots"]) == 2
    assert report["counts"] == {"production": 8}
    (src / "daemon_entry.py").write_text("def bad(:")
    assert scan(tmp_path)["missing"] == ["chimera_tp.daemon_entry"]


def test_reachability_distinguishes_script_launch_lazy_api_and_static_dispatch(tmp_path):
    package = tmp_path / "chimera_tp"
    for folder in [package, tmp_path / "tests", tmp_path / "scripts"]:
        folder.mkdir()
    (package / "__init__.py").write_text(
        "_MODULE_EXPORTS = {'api': ('load',), 'public': ('call',)}\n"
    )
    for module in ("api", "renderer", "worker", "sidecar", "helper", "public", "orphan"):
        (package / f"{module}.py").write_text("raise RuntimeError('never import')")
    (package / "cli.py").write_text(
        "from chimera_tp import load\n"
        "name = __package__ + '.renderer'\n"
        "spec = importlib.util.find_spec(name)\n"
        "args = [sys.executable, '-m', 'chimera_tp.worker']\n"
    )
    (tmp_path / "chimera_genesis.py").write_text("import chimera_tp.sidecar\n")
    (tmp_path / "scripts" / "local.py").write_text("import chimera_tp.helper\n")
    (tmp_path / "tests" / "test_all.py").write_text(
        "from chimera_tp import helper, sidecar, public, orphan\n"
    )
    report = scan(tmp_path, entries=("chimera_tp.cli",))
    rows = {Path(row["file"]).stem: row for row in report["modules"]}
    for key in ("api", "renderer", "worker"):
        assert rows[key]["group"] == "production"
    assert rows["helper"]["script_callers"] == ["scripts/local.py"]
    assert rows["sidecar"]["script_callers"] == ["chimera_genesis.py"]
    assert rows["public"]["lazy_public"]
    assert report["tests_without_known_script_or_public_export"] == ["chimera_tp/orphan.py"]


def test_read_hints_never_override_a_guard_or_read_arbitrary_paths(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.hook_router import _nano_read_hint
    from chimera_tp.omega_spine.nano_guard import restricted_session
    from chimera_tp.omega_spine.runtime import OmegaSpineRuntime

    root = tmp_path / "repo"
    root.mkdir()
    target = root / "client.mjs"
    data = b" " * (30 * 1024)
    target.write_bytes(data)
    assert not _nano_read_hint("view_file", {"Path": str(target)}, str(root))
    target.write_bytes(data + b"x")
    (tmp_path / "outside.py").write_bytes(data + b"x")
    for args in ({"path": "../outside.py"}, {"path": "missing.py"},
                 {"path": target.name, "StartLine": 5}, {"path": target.name, "limit": 4}):
        assert not _nano_read_hint("read_file", args, str(root))
    codex = dict(tool_name="read_file", tool_input={"path": target.name},
                 session_id="test-session", cwd=str(root))
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        hooks = runtime.hooks
        response = hooks.handle_event("codex_pre_tool_use", codex)["hookSpecificOutput"]
        assert "permissionDecision" not in response and "nano_projection" in response["additionalContext"]
        assert '"detail":"summary"' in response["additionalContext"]
        agy = dict(toolCall={"name": "view_file", "arguments": {"Path": str(target)}},
                   conversationId="other", cwd=str(root))
        advised = hooks.handle_event("pre_tool_use", agy, strict_wire=False)
        assert advised["decision"] == "allow" and "nano_projection" in advised["advisory"]
        wire = hooks.handle_event("pre_tool_use", agy, strict_wire=True)
        assert wire == {"decision": "allow"}
        assert any("nano_projection" in hint for hint in hooks._pop_tail_whispers("other"))
        with restricted_session("test-session", "author"):
            limited = hooks.handle_event("codex_pre_tool_use", codex)["hookSpecificOutput"]
            assert limited["permissionDecision"] == "deny" and "additionalContext" not in limited
        monkeypatch.setenv("CHIMERA_NANO_HINTS", "0")
        assert not _nano_read_hint("read", {"path": target.name}, str(root))
    finally:
        runtime.close()
