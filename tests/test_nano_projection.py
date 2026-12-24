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
    found = project_file(target, focus="a")
    assert found["kind"] == "candidates" and found["matched"] == 2 and found["ambiguous"]
    assert found["content"] == "2-2 a\n3-3 a"
    assert "pass" not in found["content"] and "return 2" not in found["content"]
    assert not marker.exists()
    assert project_file(target, focus=3)["content"] == "def a(): return 2"
    target.write_bytes(b"def broken(\n")
    with pytest.raises(ValueError, match="projection_parse_failed"):
        project_file(target)
    target.write_bytes(b" " * 2_500_001)
    with pytest.raises(ValueError, match="exceeds"):
        project_file(target)


def test_zoom_outlines_long_functions_and_requires_stable_sections(tmp_path):
    file = tmp_path / "matrix.py"
    code = ["def select(x):"] + ["    x += 2"] * 149
    code += ["    if enabled:", "        return sanitize(x)", "    return x"]
    source = "\n".join(code)
    file.write_text(source)
    view = project_file(file, zoom=True, query="select")
    assert view["kind"] == "focus_outline" and view["complete"]
    assert view["end_line"] == len(code) and "151-152 if enabled" in view["content"]
    assert len(view["content"].encode()) <= 1200 and "x +=" not in view["content"]
    assert project_file(file, focus="select", focus_outline=True)["content"] == view["content"]
    assert project_file(file, focus="select", detail="focus_outline")["content"] == view["content"]
    filtered = project_file(file, zoom=True, query="SELECT", where="sanitize")
    assert filtered["landmarks"] == 1 and "152 return sanitize" in filtered["content"]
    assert project_file(file, focus="select", full=True)["content"] == source
    selected = project_file(file, zoom=True, query="select", section=151, expected=view["sha256"])
    assert selected["kind"] == "source_lines" and selected["end_line"] == 152
    assert selected["content"] == "\n".join(code[150:152])
    for fields in ({"section": True}, {"section": 1000}, {"section": 0}, {"where": "\x00"},
                   {"section": 23, "where": "x"}, {"focus_outline": 2}):
        with pytest.raises(ValueError):
            project_file(file, zoom=True, query="select", expected=view["sha256"], **fields)
    with pytest.raises(ValueError, match="sha256"):
        project_file(file, zoom=True, query="select", section=151)
    file.write_text(source.replace("enabled", "blocked"))
    with pytest.raises(ValueError, match="source changed"):
        project_file(file, zoom=True, query="select", section=151, expected=view["sha256"])


def test_zoom_boundary_exact_and_ambiguous_prefix(tmp_path):
    f = tmp_path / "symbols.py"
    f.write_text("def do():\n" + "    pass\n" * 149 + "def done(): return 0\n")
    short = project_file(f, zoom=True, query="do")
    assert short["kind"] == "source_lines" and short["end_line"] == 150
    both = project_file(f, zoom=True, query="D")
    assert both["kind"] == "candidates" and both["matched"] == 2 and both["ambiguous"]
    fallback = project_file(f, zoom=True, query="unknown")
    assert fallback["kind"] == "summary" and fallback["fallback"] and fallback["matched"] == 0
    assert fallback["shown"] == 2 and "done" in fallback["content"] and "return" not in fallback["content"]
    assert fallback["complete"] and len(fallback["content"].encode()) <= 1200
    f.write_text("def do():\n" + "    pass\n" * 150)
    long = project_file(f, zoom=True, query="do")
    assert long["kind"] == "focus_outline" and "1-60 lines" in long["content"]
    assert project_file(f, zoom=True, query="do", where="absent")["landmarks"] == 0
    for fields in ({"query": ""}, {"query": " "}, {"focus": False},
                   {"query": "ok", "focus": 1}, {"focus": "bad\n"}):
        with pytest.raises(ValueError):
            project_file(f, zoom=True, **fields)


def test_page_receipts_only_certify_delivered_lines(tmp_path):
    f = tmp_path / "utf8.py"
    source = "def code():\n    a = '" + "💡" * 220 + "'\n    return a"
    f.write_bytes(source.replace("\n", "\r\n").encode())
    offset, digest, chunks, covered = 0, "", [], []
    while offset is not None:
        page = project_file(f, focus="code", offset=offset, expected=digest, limit=256)
        digest = page["sha256"]
        assert page["truncated"] and not page["complete"] and page["content"]
        if page["next_offset"] is None:
            assert offset > 0 and offset + len(page["content"].encode()) == page["view_bytes"]
        span = page["page"]
        assert span["end"] - span["start"] == page["content"].count("\n")
        assert span["start"] == 1 + "".join(chunks).count("\n")
        covered.extend(range(span["start"] + span["left_cut"], span["end"] + 1 - span["right_cut"]))
        chunks.append(page["content"])
        offset = page["next_offset"]
    assert "".join(chunks) == source
    assert covered == [1, 3]  # The long second line was never delivered in a single page.


def test_simultaneous_cold_reads_share_parse_and_edits_reclaim_index(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from chimera_tp.omega_spine import nano_projection as module

    file = tmp_path / "one.py"
    content = b"def unique_six(): return 711"
    file.write_bytes(content)
    module.invalidate_content(content)
    calls = []
    real = module._worker
    gate = threading.Barrier(6)

    def worker(*args):
        calls.append(1)
        return real(*args)

    def read(_):
        gate.wait(timeout=6)
        return project_file(file, zoom=True, query="unique_six")

    monkeypatch.setattr(module, "_worker", worker)
    with ThreadPoolExecutor(6) as pool:
        rows = list(pool.map(read, range(6)))
    assert len(calls) == 1 and sum(r["cache_hit"] for r in rows) == 5
    assert all(r["content"].encode() == content for r in rows)
    module.invalidate_content(content)
    assert not project_file(file)["cache_hit"] and not module._PENDING
    assert sum(map(len, module._CACHE.values())) <= module._CACHE_LIMIT


def test_operator_opt_in_is_local_scoped_and_independently_reversible(tmp_path, monkeypatch):
    import json
    from chimera_tp.omega_spine.nano_projection import enabled_for_workspace

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for key in ("CHIMERA_NANO_INTERCEPT", "CHIMERA_NANO_PREWARM"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "approved"
    root.mkdir()
    marker = tmp_path / ".chimera" / "nano-intercept.json"
    marker.parent.mkdir()
    assert not enabled_for_workspace(root, "intercept")
    for raw in ('{}', '0', '{', 'x' * 5000, '{"roots":[true]}', '{"roots":["approved"]}'):
        marker.write_text(raw)
        assert not enabled_for_workspace(root, "intercept")
    marker.write_text(json.dumps({"roots": [str(root)]}))
    assert enabled_for_workspace(root, "intercept")
    assert not enabled_for_workspace(root, "prewarm")
    assert not enabled_for_workspace(tmp_path, "intercept")
    marker.write_text(json.dumps({"roots": [str(root)], "prewarm": True}))
    monkeypatch.setenv("CHIMERA_NANO_INTERCEPT", "0")
    assert not enabled_for_workspace(root, "intercept")
    assert enabled_for_workspace(root, "prewarm")
    assert not enabled_for_workspace(root, "other")


def test_verified_atomic_write_refreshes_only_previously_requested_files(tmp_path, monkeypatch):
    import threading
    from chimera_tp.omega_spine import nano_projection as module
    from chimera_tp.omega_spine.runtime import OmegaSpineRuntime
    from chimera_tp.platform import process_memory

    monkeypatch.setenv("CHIMERA_NANO_PREWARM", "1")
    monkeypatch.setattr(process_memory, "current_rss_mib", lambda: 40.0)
    entered, done = threading.Event(), threading.Event()
    release = threading.Event()
    original = module._worker

    def observe(*args):
        if threading.current_thread().name == "nano-prewarm":
            entered.set()
            assert release.wait(10)
        return original(*args)

    original_warm = module._prewarm

    def finish(*args):
        try:
            original_warm(*args)
        finally:
            done.set()

    monkeypatch.setattr(module, "_worker", observe)
    monkeypatch.setattr(module, "_prewarm", finish)
    root = tmp_path / "repo"
    root.mkdir()
    file = root / "client.py"
    file.write_bytes(b"def sample():\r\n    return 1101\r\n#" + b"q" * 34000)
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)

    def patch(a, b):
        return runtime.mcp.call_tool("chimera_atomic_patch", {
            "repo": str(root), "conversation_id": "warm-test", "auto_verify": True,
            "verify_cmd": "python -m py_compile client.py",
            "edits": [{"path": "client.py", "old": str(a), "new": str(b)}],
        })

    try:
        assert patch(1101, 1102)["ok"]
        assert not entered.is_set()
        old = project_file(file)
        assert patch(1102, 1103)["ok"]
        assert entered.wait(5) and not done.is_set()
        assert not module.warm_after_patch(root, {file: file.read_bytes()}, [file])
        release.set()
        assert done.wait(10)
        new = project_file(file, zoom=True, query="sample")
        assert new["cache_hit"] and "return 1103" in new["content"]
        assert old["sha256"] != new["sha256"]
        assert not any(key[1] == old["sha256"] for key in module._CACHE)
        assert not module._PENDING
        assert not module.warm_after_patch(root, {file: None}, [file])
        assert not module.warm_after_patch(root, {file: b"x" * 2048}, [file])
        assert not module.warm_after_patch(root, {file: b"x" * 1048577}, [file])
        done.clear()
        entered.clear()
        monkeypatch.setattr(process_memory, "current_rss_mib", lambda: 65)
        assert patch(1103, 1104)["ok"]
        assert done.wait(5) and not entered.is_set()
        assert not project_file(file)["cache_hit"]
    finally:
        release.set()
        runtime.close()


def test_mcp_zoom_wire_summary_source_and_sections(tmp_path):
    import json
    from chimera_tp.omega_spine.runtime import OmegaSpineRuntime
    from chimera_tp.omega_spine import nano_projection as module

    file = tmp_path / "zoom.py"
    code = "def lengthy(n):\n" + "    n += 1\n" * 155 + "    return processor(n)\n"
    file.write_bytes((code + "def tiny(): return 1").encode())
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)

    def query(**overrides):
        op = {"path": "zoom.py", "op": "nano_zoom", "query": "lengthy", **overrides}
        args = {"repo": str(tmp_path), "ops": [op], "conversation_id": "test-wire"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "chimera_xray_batch", "arguments": args}}
        status, reply, _ = runtime.mcp.handle_post(json.dumps(body).encode(), headers={"Accept": "application/json"})
        assert status == 200
        batch = json.loads(reply["result"]["content"][0]["text"])
        return batch["results"][0]

    try:
        first = query(where="processor")
        assert first["kind"] == "focus_outline" and "157 return processor" in first["content"]
        outline = query(query="", op="nano_projection", focus_outline="lengthy")
        assert outline["kind"] == "focus_outline"
        assert query(section=157, sha256=first["sha256"])["content"] == "    return processor(n)"
        assert not query(section=157)["ok"]
        assert not query(section=158, sha256=first["sha256"])["ok"]
        assert query(query="tiny")["content"] == "def tiny(): return 1"
        assert query(query="missing")["fallback"]
        assert len(module._CACHE) <= module._CACHE_ITEMS
        assert sum(map(len, module._CACHE.values())) <= module._CACHE_LIMIT
    finally:
        runtime.close()


def test_soft_intercept_has_one_scoped_retry_and_safe_fallback(tmp_path, monkeypatch):
    from chimera_tp.omega_spine import hook_router, nano_projection
    from chimera_tp.omega_spine.nano_guard import restricted_session
    from chimera_tp.omega_spine.runtime import OmegaSpineRuntime

    monkeypatch.setenv("CHIMERA_NANO_INTERCEPT", "1")
    monkeypatch.setenv("CHIMERA_NANO_HINTS", "1")
    f = tmp_path / "large.py"
    f.write_text("def large(): return 3\n#" + "sample" * 7200)
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    hooks = runtime.hooks

    def pre(session="sample", tool="read_file", name="large.py", **extra):
        request = {"cwd": str(tmp_path), "tool_name": tool,
                   "tool_input": {"path": name, **extra}, "session_id": session}
        return hooks.handle_event("codex_pre_tool_use", request).get("hookSpecificOutput", {})

    try:
        result = pre()
        assert result["permissionDecision"] == "deny"
        reason = result["permissionDecisionReason"]
        assert "1 large" in reason and "nano_zoom" in reason and "30s" in reason and "return 3" not in reason
        assert pre("other")["permissionDecision"] == "deny"
        assert not pre(start_line=1, end_line=10).get("permissionDecision")
        assert not pre().get("permissionDecision")
        assert pre()["permissionDecision"] == "deny"
        with hooks._lock:
            for key in hooks._nano_retry:
                hooks._nano_retry[key] = 0
        assert pre()["permissionDecision"] == "deny"
        f.write_text(f.read_text().replace("large()", "large_updated()"))
        assert "large_updated" in pre()["permissionDecisionReason"]
        assert not pre(session="").get("permissionDecision")
        assert not pre(session="default").get("permissionDecision")
        assert not pre(name="../hidden.py").get("permissionDecision")
        assert not pre(paths=["second.py"]).get("permissionDecision")
        assert not pre(ranges=[1, 10]).get("permissionDecision")
        for arg in ("end_line", "viewRange", "line", "range", "maxBytes", "StartLine", "offset"):
            assert not pre(**{arg: 0}).get("permissionDecision")
        agy = dict(toolCall={"name": "view_file", "arguments": {"Path": str(f)}},
                   conversationId="strict-client", cwd=str(tmp_path))
        strict = hooks.handle_event("pre_tool_use", agy, strict_wire=True)
        assert strict["decision"] == "deny" and "large_updated" in strict["reason"]
        assert hooks.handle_event("pre_tool_use", agy, strict_wire=True) == {"decision": "allow"}
        with restricted_session("author-session", "author"):
            block = pre(session="author-session")
            assert "role isolation" in block["permissionDecisionReason"]
            assert "large_updated" not in str(block)
        for ext in ("ts", "tsx", "mts", "cts"):
            target = tmp_path / ("typed." + ext)
            target.write_text("export const x = 1\n//" + "a" * 31_000)
            assert "nano_projection" in hook_router._nano_read_hint("read", {"path": target.name}, str(tmp_path))

        def timeout(*args, **options):
            raise TimeoutError("must not disclose parse details")

        monkeypatch.setattr(nano_projection, "project_file", timeout)
        fallback = pre("fresh")
        assert "permissionDecision" not in fallback and "nano_projection" in fallback["additionalContext"]
        assert "disclose" not in str(fallback)
        monkeypatch.setenv("CHIMERA_NANO_INTERCEPT", "0")
        assert "nano_projection" in pre("disabled")["additionalContext"]
        monkeypatch.setenv("CHIMERA_NANO_HINTS", "0")
        assert not pre("off")
    finally:
        runtime.close()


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
