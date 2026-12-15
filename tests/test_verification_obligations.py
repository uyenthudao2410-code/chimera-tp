"""Regressions from the differential v47e review. Exercise the public workflows."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from xml.etree import ElementTree as xml

import pytest

from chimera_tp.omega_spine import OmegaSpineRuntime
from chimera_tp.omega_spine.polyglot_impact import impact
from chimera_tp.platform import peer_guard


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    return root


@pytest.fixture
def server(tmp_path):
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        pytest.skip("requires guarded execution")
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        yield runtime.mcp
    finally:
        runtime.close()


def put(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def check(server, repo, changed, route="agent", **options):
    params = dict(repo=str(repo), changed_files=changed, offload="local", auto_harvest=False,
                  conversation_id="obligations", goal="verify")
    params.update(options)
    if route == "direct":
        return server.call_tool("chimera_commit_verify", params)
    return server.call_tool("chimera_hive_cortex", dict(params, action="agent_cycle"))


def project(repo, name, body=""):
    path = f"{name}/{name}.csproj"
    put(repo, path, f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
                    f'<TargetFramework>net10.0</TargetFramework></PropertyGroup>{body}</Project>')
    return path


@pytest.mark.parametrize("file", ["Directory.Build.props", "Directory.Build.targets", "config.xml"])
@pytest.mark.parametrize("marker", [
    "<PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup>",
    '<ItemGroup><PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.14.1"/></ItemGroup>',
])
def test_unnamed_test_project_from_an_import_cannot_disappear(repo, file, marker):
    project(repo, "Core")
    visible = project(repo, "Visible.Tests")
    reference = '<ItemGroup><ProjectReference Include="../Core/Core.csproj"/></ItemGroup>'
    if file == "config.xml":
        reference += '<Import Project="config.xml"/>'
    hidden = project(repo, "Contracts", reference)
    put(repo, "Contracts/" + file, "<Project>" + marker + "</Project>")
    put(repo, "Core/Source.cs", "class Core {}")
    plan = impact(repo, ["Core/Source.cs"])
    assert plan["complete"] and set(plan["tests"]) == {visible, hidden}, plan


@pytest.mark.parametrize("extra", [
    '<Import Project="$(CustomRoot)/config.props"/>',
    '<Import Project="../../custom.props"/>',
    '<Import Project="missing.props"/>',
    '<PropertyGroup><IsTestProject>$(EnableTests)</IsTestProject></PropertyGroup>',
])
def test_unknown_test_inventory_blocks_confirmation(repo, extra):
    project(repo, "Visible.Tests")
    project(repo, "Contracts", extra)
    put(repo, "Contracts/Source.cs", "class Calc {}")
    plan = impact(repo, ["Contracts/Source.cs"])
    assert not plan["complete"] and "test_inventory_unknown" in plan["warnings"]


@pytest.mark.parametrize("element", [
    '<Sdk Name="MSTest.Sdk" Version="3.8.0"/>',
    '<PropertyGroup><IsTestingPlatformApplication>true</IsTestingPlatformApplication></PropertyGroup>',
    '<ItemGroup><PackageReference Include="MSTest.TestAdapter" Version="3.8.0"/></ItemGroup>',
    '<ItemGroup><PackageReference Include="Microsoft.Testing.Platform" Version="1.6.0"/></ItemGroup>',
])
def test_sdk_markers_cannot_silently_omit_an_unnamed_suite(repo, element):
    visible = project(repo, "Visible.Tests")
    hidden = project(repo, "Contracts", element)
    plan = impact(repo, [visible, hidden])
    assert hidden in plan["tests"] or not plan["complete"], plan


def test_unknown_xml_encoding_is_incomplete(repo):
    project(repo, "Visible.Tests")
    put(repo, "Unknown.csproj", '<?xml version="1.0" encoding="not-real"?><Project/>')
    assert not impact(repo, ["Unknown.csproj"])["complete"]


def test_nested_local_imports_are_part_of_the_graph_evidence(repo):
    project(repo, "Visible.Tests")
    hidden = project(repo, "Contracts", '<Import Project="first.props"/>')
    put(repo, "Contracts/first.props", '<Project><Import Project="nested.xml"/></Project>')
    path = put(repo, "Contracts/nested.xml",
               "<Project><PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup></Project>")
    before = impact(repo, [hidden])
    assert hidden in before["tests"] and before["complete"], before
    path.write_text("<Project/>", encoding="utf-8")
    after = impact(repo, [hidden])
    assert before["source_digest"] != after["source_digest"] and hidden not in after["tests"]
    path.write_text('<Project><Import Project="first.props"/></Project>', encoding="utf-8")
    assert not impact(repo, [hidden])["complete"]


@pytest.mark.parametrize("source", ["case", "props", "targets", "import", "hardlink"])
def test_linked_source_also_selects_indirect_suite(repo, source):
    core = put(repo, "Core/Calc.cs", "class Calc {}")
    project(repo, "Core")
    direct = project(repo, "Direct.Tests", '<ItemGroup><ProjectReference Include="../Core/Core.csproj"/>'
                                          '</ItemGroup>')
    indirect = project(repo, "Indirect.Tests", '<ItemGroup><ProjectReference Include="../Api/Api.csproj"/>'
                                              '</ItemGroup>')
    project(repo, "Other.Tests")
    include = "../Core/Calc.cs"
    if source == "case":
        if not (repo / "core/Calc.cs").exists():
            pytest.skip("requires a case-insensitive volume")
        include = "../core/Calc.cs"
    if source == "hardlink":
        os.link(core, repo / "alias.cs")
        include = "../alias.cs"
    item = f'<ItemGroup><Compile Include="{include}" Link="Calc.cs"/></ItemGroup>'
    if source in {"props", "targets", "import"}:
        path = "extra.xml" if source == "import" else "Directory.Build." + source
        put(repo, path, f"<Project>{item}</Project>")
        item = '<Import Project="../extra.xml"/>' if source == "import" else ""
    project(repo, "Api", item)
    plan = impact(repo, ["Core/Calc.cs"])
    assert plan["complete"] and {direct, indirect} <= set(plan["tests"]), plan
    assert not impact(repo, ["Core/Calc.cs"], limit=1)["complete"]


def test_case_sensitive_volume_keeps_distinct_files(repo):
    put(repo, "Core/Calc.cs", "class Calc {}")
    if (repo / "core/Calc.cs").exists():
        pytest.skip("requires a case-sensitive volume")
    put(repo, "core/Calc.cs", "class Other {}")
    project(repo, "Core")
    direct = project(repo, "Direct.Tests", '<ItemGroup><ProjectReference Include="../Core/Core.csproj"/>'
                                          '</ItemGroup>')
    project(repo, "Other.Tests", '<ItemGroup><Compile Include="../core/Calc.cs"/></ItemGroup>')
    assert impact(repo, ["Core/Calc.cs"])["tests"] == [direct]


@pytest.mark.parametrize("source", ["directory", "entry", "hardlink", "file_url", "line_comment"])
def test_alternate_node_paths_do_not_hide_an_indirect_suite(repo, source):
    path = put(repo, "pkg/core.cjs", "module.exports = 1;")
    put(repo, "direct.test.cjs", "require('./pkg/core.cjs');")
    put(repo, "pkg/index.js", "module.exports = 0;")
    if source == "hardlink":
        try:
            os.link(path, repo / "alias.cjs")
        except OSError:
            pytest.skip("requires hard links")
        body = "require('./alias.cjs');"
    elif source == "directory":
        put(repo, "pkg/package.json", '{"main":"./core.cjs"}')
        body = "require('./pkg');"
    elif source == "entry":
        put(repo, "pkg/package.json", '{"name":"pkg","module":"index.js","main":"core.cjs"}')
        body = "require('pkg');"
    elif source == "file_url":
        body = f"import('{path.as_uri()}');"
    else:
        body = "// header\rrequire('./pkg/core.cjs');"
    put(repo, "api.cjs", body)
    put(repo, "indirect.test.cjs", "require('./api.cjs');")
    plan = impact(repo, ["pkg/core.cjs"])
    assert plan["complete"] and plan["tests"] == ["direct.test.cjs", "indirect.test.cjs"], plan


@pytest.mark.parametrize("expression", [
    "const load = require; load('./core.cjs')",
    "const r = module.require.bind(module); r('./core.cjs')",
    "const {createRequire} = require('node:module'); createRequire(__filename)('./core.cjs')",
    "const load = require\nload('./core.cjs')",
    "require.call(null, './core.cjs')",
    "const load = module['require']; load('./core.cjs')",
    "const key = 'require'; module[key]('./core.cjs')",
    "module['re' + 'quire']('./core.cjs')",
    "import('file:///workspace/core.cjs')",
])
def test_loader_indirection_forces_complete_selection(repo, expression):
    put(repo, "core.cjs", "module.exports = 1")
    put(repo, "a.test.cjs", "require('./core.cjs')")
    put(repo, "api.cjs", expression)
    put(repo, "b.test.cjs", "require('./api.cjs')")
    plan = impact(repo, ["core.cjs"])
    assert plan["complete"] and plan["tests"] == ["a.test.cjs", "b.test.cjs"]
    assert "dynamic_or_alias" in plan["warnings"]
    assert not impact(repo, ["core.cjs"], limit=1)["complete"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
@pytest.mark.parametrize("route", ["direct", "agent"])
@pytest.mark.parametrize("ext", ["cjs", "cts"])
def test_require_alias_matches_real_execution(server, repo, route, ext):
    name = "core." + ext
    path = put(repo, name, "module.exports = 2;")
    stamp = path.stat()
    put(repo, "api." + ext, f"const load = require; module.exports = load('./{name}');")
    for suite, condition in (("core", "> 0"), ("api", "=== 3")):
        put(repo, f"{suite}.test.{ext}", f"""
const n = require('./{suite}.{ext}');
require('node:test')('value', () => require('node:assert').ok(n {condition}));
""")
    for value in (2, 3):
        path.write_text(f"module.exports = {value};", encoding="utf-8")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        result = check(server, repo, [name], route)
        proof = result.get("verify") or result
        assert result["ok"] is (value == 3), result
        assert len(proof["suites"]) == 2 and proof["cache_hit"] is False
        assert proof.get("error") == (None if value == 3 else "tests_failed")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
@pytest.mark.parametrize("route", ["direct", "agent"])
@pytest.mark.parametrize("ext", ["jsx", "tsx"])
def test_bad_jsx_cannot_hide_behind_an_unrelated_green_test(server, repo, route, ext):
    name = f"Widget.{ext}"
    put(repo, name, "export const broken = ;")
    put(repo, "green.test.cjs", "require('node:test')('green', () => {})")
    result = check(server, repo, [name], route)
    proof = result.get("verify") or result
    assert not result["ok"] and proof["stage"] == "syntax_gate"
    assert proof["error"] in {"unsupported_syntax", "syntax_error"}
    assert not proof["suites"]


def trx(folder, assembly, missing):
    root = xml.Element("TestRun")
    results = xml.SubElement(root, "Results")
    entries = xml.SubElement(root, "TestEntries")
    definitions = xml.SubElement(root, "TestDefinitions")
    for i in ("1", "2"):
        attrs = dict(testId=i, executionId="run-" + i)
        if i == "1" or not missing:
            xml.SubElement(results, "UnitTestResult", **attrs, outcome="Passed")
        xml.SubElement(entries, "TestEntry", **attrs)
        test = xml.SubElement(definitions, "UnitTest", id=i, storage=str(assembly))
        xml.SubElement(test, "Execution", id=attrs["executionId"])
        xml.SubElement(test, "TestMethod", codeBase=str(assembly))
    summary = xml.SubElement(root, "ResultSummary", outcome="Completed")
    xml.SubElement(summary, "Counters", total="2", executed="2", passed="2", failed="0")
    xml.ElementTree(root).write(folder / "unit.trx", encoding="utf-8")


@pytest.mark.parametrize("route", ["direct", "agent"])
@pytest.mark.parametrize("missing", [True, False])
def test_fallback_requires_full_evidence(server, repo, route, missing, monkeypatch):
    test = project(repo, "Unit.Tests")
    dll = put(repo, "Unit.Tests/bin/Debug/net10.0/Unit.Tests.dll", "fixture")
    monkeypatch.setenv("CHIMERA_DOTNET_INCREMENTAL", "0")
    monkeypatch.setattr(shutil, "which", lambda _: sys.executable)

    def spawn(argv, **kwargs):
        if argv[1] == "test":
            trx(Path(argv[argv.index("--results-directory") + 1]), dll, missing)
            output = (f"Test run for {dll} (.NETCoreApp,Version=v10.0)\n"
                      "Passed!  - Failed: 0, Passed: 2, Skipped: 0, Total: 2, "
                      "Duration: 1 ms - Unit.Tests.dll (net10.0)")
        else:
            output = f"  Unit.Tests -> {dll}\n"
        return dict(ok=True, exit_code=0, stdout=output, stderr="", timed_out=False)

    monkeypatch.setattr(server.iron_cage, "spawn_caged", spawn)
    result = check(server, repo, [test], route)
    proof = result.get("verify") or result
    assert result["ok"] is (not missing), result
    if missing:
        assert proof["stage"] == "test_evidence" and proof["error"] == "no_tests_run"
    else:
        assert proof["suites"][0]["passed"] == 2


def test_expired_task_cannot_be_revalidated_through_inspection(server, repo):
    put(repo, "unit.js", "export const n = 0")
    put(repo, "unit.test.js", "import './unit.js'")
    first = check(server, repo, ["unit.js"], goal="inspect")
    token = first["context_id"]
    with server._lock:
        server._cycle_contexts[token]["at"] -= 1801
    assert check(server, repo, ["unit.js"], previous=token)["error"] == "context_unavailable"
    for _ in range(2):
        row = check(server, repo, ["unit.js"], goal="inspect", previous=token)
        assert row["ok"] and row["evidence"]["context_unavailable"]
        token = row["context_id"]
    assert check(server, repo, ["unit.js"], previous=token)["error"] == "context_unavailable"


def test_pending_source_limit_does_not_consume_context(server, repo):
    put(repo, "unresolved.js", "export const x=1;")
    first = check(server, repo, ["unresolved.js"])
    assert first["error"] == "no_tests_selected"
    incoming = [f"extra{i}.js" for i in range(24)]
    token = first["context_id"]
    limited = check(server, repo, incoming, previous=token)
    assert limited["error"] == "pending_scope_limit" and limited["context_id"] == token
    preview = check(server, repo, incoming[:-1], previous=token, goal="inspect")
    assert preview["evidence"]["pending_files"] == ["unresolved.js"]
    assert preview["evidence"]["verification_files"] == [*incoming[:-1], "unresolved.js"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_prior_failure_cannot_escape_by_switching_languages(server, repo):
    source = put(repo, "a.cjs", "module.exports = 2")
    put(repo, "a.test.cjs", """
const value = require('./a.cjs');
require('node:test')('value', () => require('node:assert').strictEqual(value, 3));
""")
    put(repo, "b.py", "value = 3")
    put(repo, "test_b.py", "import b\ndef test_value():\n    assert b.value == 3\n")
    failure = check(server, repo, ["a.cjs"])
    assert failure["verify"]["error"] == "tests_failed"
    switched = check(server, repo, ["b.py"], previous=failure["context_id"])
    assert not switched["ok"] and switched["verify"]["runner"] == "polyglot"
    assert switched["evidence"]["outstanding_tests"] == ["a.test.cjs"]
    source.write_text("module.exports = 3")
    repaired = check(server, repo, ["a.cjs"], previous=switched["context_id"])
    assert repaired["ok"] and not repaired["evidence"]["pending_files"], repaired
    assert set(repaired["plan"]["tests"]) == {"test_b.py", "a.test.cjs"}
    assert not repaired["verify"]["cache_hit"]


@pytest.mark.parametrize("bad", [1, "true", ["true"], None, True])
def test_typecheck_cannot_be_silently_ignored_on_other_inputs(server, repo, bad):
    put(repo, "b.py", "value = 3")
    result = check(server, repo, ["b.py"], "direct", typecheck=bad)
    assert not result["ok"] and result["error"] == "invalid_typecheck"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_task_keeps_old_failure_on_scope_changes_and_inspection(server, repo):
    for name in "ab":
        put(repo, name + ".cjs", "module.exports = 3;")
        put(repo, name + ".test.cjs", f"""
const n = require('./{name}.cjs');
require('node:test')('{name}', () => require('node:assert').strictEqual(n, 3));
""")
    previous = ""
    for i, (name, value) in enumerate([("a", 2), ("b", 4), ("b", 3), ("a", 3)]):
        file = name + ".cjs"
        path = repo / file
        before = path.stat()
        path.write_text(f"module.exports = {value};", encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        if previous:
            preview = check(server, repo, [file], goal="inspect", previous=previous)
            previous = preview["context_id"]
        row = check(server, repo, [file], previous=previous)
        assert row["ok"] is (i == 3), row
        if i in (1, 2):
            assert set(row["plan"]["tests"]) == {"a.test.cjs", "b.test.cjs"}
            assert "a.test.cjs" in row["evidence"]["outstanding_tests"]
        assert row["verify"]["cache_hit"] is False
        previous = row["context_id"]
    assert not row["evidence"]["outstanding_tests"] and row["evidence"]["verified_after_change"]
