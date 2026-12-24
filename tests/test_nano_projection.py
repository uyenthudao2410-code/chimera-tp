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
