"""Verify dependency selection, bounded work and honest execution receipts."""
import json
import os
import shutil
import sys

import pytest

from chimera_tp.omega_spine import OmegaSpineRuntime
from chimera_tp.omega_spine.csharp_xray import impacted_dotnet_tests
from chimera_tp.omega_spine.polyglot_impact import impact
from chimera_tp.omega_spine.dotnet_trx import EvidenceError, read_suites
from chimera_tp.omega_spine.polyglot_verify import _node_count
from chimera_tp.platform import peer_guard


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    return path


@pytest.fixture
def mcp(tmp_path):
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        yield rt.mcp
    finally:
        rt.close()


def cycle(mcp, root, changed, goal="inspect", **options):
    return mcp.call_tool("chimera_hive_cortex", dict(
        repo=str(root), conversation_id="test", action="agent_cycle",
        goal=goal, changed_files=changed, **options,
    ))


def project(root, name, ref=None, test=False):
    path = f"{name}/{name}.csproj"
    deps = f'<ProjectReference Include="..\\{ref}\\{ref}.csproj"/>' if ref else ""
    flag = "<IsTestProject>true</IsTestProject>" if test else ""
    write(root, path, f'<Project><PropertyGroup>{flag}</PropertyGroup><ItemGroup>{deps}</ItemGroup></Project>')
    return path


def test_multiple_projects_and_reference_cycles(repo):
    core = project(repo, "Core", "Shared")
    project(repo, "Shared", "Core")
    api = project(repo, "Api", "Core")
    direct = project(repo, "Direct.Tests", "Core", True)
    indirect = project(repo, "Feature.Tests", "Api", True)
    project(repo, "Unrelated.Tests", test=True)
    write(repo, "Core/lib/Math.cs", "public class Math { }")
    changed = ["Core/lib/Math.cs"]
    plan = impact(repo, changed)
    assert plan["complete"] and plan["tests"] == [direct, indirect]
    assert plan["evidence"][1]["path"] == [*changed, core, api, indirect]
    legacy = impacted_dotnet_tests(repo, changed)
    assert {p["project"] for p in legacy["impacted_projects"]} == {direct, indirect}
    assert impact(repo, [core])["tests"] == [direct, indirect]
    assert impact(repo, changed, previous_failures=[indirect])["tests"][0] == indirect
    assert not impact(repo, changed, limit=1)["complete"]


@pytest.mark.parametrize("ext", ["js", "mjs", "cjs", "ts", "mts", "cts", "jsx", "tsx"])
def test_node_resolution_and_deletion(repo, ext):
    source = f"src/a.{ext}"
    write(repo, source, "export const n = 1;")
    write(repo, "src/lib/index.ts", "export{n}from'../a'; import '../back';")
    write(repo, "src/back.ts", "export * from './lib'")
    write(repo, "z.spec.ts", "const test = await import('./src/back');")
    write(repo, "y.test.cjs", "const mod = require('./src/lib');")
    write(repo, "other.test.js", r"""/* import './src/a' */ const t = "require('./src/a')" """)
    for _ in range(2):
        plan = impact(repo, [source])
        assert plan["tests"] == ["y.test.cjs", "z.spec.ts"]
        assert plan["complete"] and "no_static_match" not in plan["warnings"]
        if (repo / source).exists():
            (repo / source).unlink()


def test_aliases_workspace_extension_mapping_and_dynamic_fallback(repo):
    src = "pkg/src/calc.ts"
    write(repo, src, "export const n = 2")
    write(repo, "tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["pkg/src/*"]}}}))
    write(repo, "pkg/package.json", '{"name":"@local/calc","main":"src/calc.js"}')
    write(repo, "alias.spec.ts", "import {n} from '@/calc.js'")
    write(repo, "workspace.test.ts", "import {n} from '@local/calc'")
    write(repo, "wrong.test.ts", "const n = 1")
    plan = impact(repo, [src])
    assert plan["tests"] == ["alias.spec.ts", "workspace.test.ts"]
    write(repo, "dynamic.test.ts", "require(variable)")
    complete = impact(repo, [src])
    assert complete["complete"] and "dynamic_or_alias" in complete["warnings"]
    assert len(complete["tests"]) == 4
    assert len(impact(repo, ["tsconfig.json"])["tests"]) == 4


def test_template_expressions_are_code_and_literal_portions_are_not(repo):
    write(repo, "core.cjs", "module.exports = 1;")
    write(repo, "direct.test.cjs", "require('./core.cjs');")
    write(repo, "nested.test.js", """
        const text = `data ${ {n: `${require('./core.cjs')}`}.n } tail`;
    """)
    write(repo, "multiple.test.mjs", """
        const text = `data ${42} tail ${(await import('./core.cjs')).default}`;
    """)
    write(repo, "decoy.test.js", r"""
        const text = `require('./core.cjs') \` \${require('./core.cjs')} ${'literal'}`;
    """)
    plan = impact(repo, ["core.cjs"])
    assert plan["complete"] and not plan["warnings"]
    assert plan["tests"] == ["direct.test.cjs", "multiple.test.mjs", "nested.test.js"]
    write(repo, "computed.test.mjs", "await import(`./${name}.cjs`);")
    broad = impact(repo, ["core.cjs"])
    assert broad["complete"] and len(broad["tests"]) == 5
    assert "dynamic_or_alias" in broad["warnings"]
    write(repo, "deep.js", "`x${" * 129 + "0" + "}`" * 129)
    assert not impact(repo, ["core.cjs"])["complete"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_batched_js_gate_and_real_template_dependency(mcp, repo, monkeypatch):
    if not guarded():
        pytest.skip("requires receiver admission")
    core = write(repo, "core.cjs", "module.exports = 2;")
    write(repo, "direct.test.cjs", """
        const test = require('node:test');
        const n = require('./core.cjs');
        test('direct', () => require('node:assert').ok(n > 0));
    """)
    write(repo, "indirect.test.cjs", """
        const test = require('node:test');
        const value = `value: ${require('./core.cjs')}`;
        test('value', () => require('node:assert').strictEqual(value, 'value: 3'));
    """)
    write(repo, "package.json", '{"type":"module"}')
    write(repo, "unused file.js", "export const n = 1; throw Error('never run');")
    write(repo, "entry.mjs", "#!/usr/bin/env node\nexport const n = 1;")
    write(repo, "strict/package.json", '{"type":"commonjs"}')
    write(repo, "strict/file.js", "const n = 1; module.exports = n;")
    changed = ["core.cjs", "unused file.js", "entry.mjs", "strict/file.js"]
    commands = []
    spawn = mcp.iron_cage.spawn_caged

    def counted(argv, **kwargs):
        commands.append(argv)
        return spawn(argv, **kwargs)

    monkeypatch.setattr(mcp.iron_cage, "spawn_caged", counted)
    metadata = core.stat()
    for value in (2, 3, 2):
        core.write_text(f"module.exports = {value};")
        os.utime(core, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        commands.clear()
        result = verify(mcp, repo, changed)
        assert result["ok"] is (value == 3), result
        assert result["selection"]["tests"] == ["direct.test.cjs", "indirect.test.cjs"]
        assert len(commands) == 2 and "--eval" in commands[0]
        assert "--test" in commands[1] and "--test-concurrency=1" in commands[1]
        assert commands[1][-2:] == ["./direct.test.cjs", "./indirect.test.cjs"]
        assert result["checks"]["node_launches"] == 1
        assert result["checks"]["node_files_verified"] == 2
        assert result["suites"][0]["ok"] and result["suites"][1]["ok"] is (value == 3)
        commands.clear()
        with monkeypatch.context() as single:
            single.setenv("CHIMERA_NODE_BATCH", "0")
            serial = verify(mcp, repo, changed)
        assert len(commands) == 3 and all("--test" in argv for argv in commands[1:])
        assert serial["checks"]["node_launches"] == serial["checks"]["node_files_verified"] == 2
        assert serial["ok"] is result["ok"] and serial["suites"] == result["suites"]
    for file, invalid in [("unused file.js", "return 1;"), ("entry.mjs", "const x = ;"),
                          ("strict/file.js", "export const n = 1;"), ("core.cjs", "import x from 'x';")]:
        commands.clear()
        valid = (repo / file).read_bytes()
        write(repo, file, invalid)
        row = verify(mcp, repo, changed)
        assert row["error"] == "syntax_error" and not row["ok"] and not row["suites"], row
        assert len(commands) == 1
        (repo / file).write_bytes(valid)


def test_mixed_languages_and_budgets(mcp, repo):
    write(repo, "a.py", "n = 1")
    write(repo, "test_a.py", "import a")
    write(repo, "api.js", "export const n=1")
    write(repo, "api.spec.js", "import './api.js'")
    project(repo, "Core")
    check = project(repo, "Unit.Tests", "Core", True)
    changed = ["a.py", "api.js", "Core/a.cs"]
    combined = cycle(mcp, repo, changed)
    assert set(combined["plan"]["tests"]) == {"api.spec.js", "test_a.py", check}
    limited = cycle(mcp, repo, changed, test_limit=2)
    assert not limited["plan"]["complete"] and "test_limit" in limited["plan"]["warnings"]
    assert not cycle(mcp, repo, ["../outside.ts"])["ok"]
    assert not cycle(mcp, repo, ["app.rst"])["ok"]
    write(repo, "big.ts", " " * (4 * 1024 * 1024 + 1))
    assert "scan_limit" in impact(repo, ["api.js"])["warnings"]


def test_empty_tap_skips_and_trx_do_not_count(repo):
    assert _node_count("# Subtest: x.test.ts\n# pass 1\n# fail 0\n", "x.test.ts") == 0
    assert _node_count("# Subtest: todo\n# pass 0\n# fail 0\n", "x.test.ts") == 0
    assert _node_count("# Subtest: real\n# pass 2\n# fail 0\n", "x.test.ts") == 0
    with pytest.raises(EvidenceError):
        read_suites(repo, {"Suite": repo / "Suite.dll"}, 0)
    p = write(repo, "results.trx", "<TestRun/>")
    with pytest.raises(EvidenceError):
        read_suites(repo, {"Suite": repo / "Suite.dll"}, 0)
    for outcome in ("Passed", "NotExecuted", "Failed"):
        p.write_text(f'<TestRun><UnitTestResult outcome="{outcome}"/></TestRun>')
        with pytest.raises(EvidenceError):
            read_suites(repo, {"Suite": repo / "Suite.dll"}, 0)
        p.rename(repo / "closed")
        (repo / "closed").rename(p)


def verify(mcp, repo, changed):
    return mcp.call_tool("chimera_commit_verify", dict(repo=str(repo), changed_files=changed))


def guarded():
    return not sys.platform.startswith("linux") or peer_guard.in_verified_slot()


def test_missing_runner_or_admission(mcp, repo, monkeypatch):
    write(repo, "a.js", "export const n=1")
    write(repo, "a.test.js", "import './a.js'")
    monkeypatch.setattr(shutil, "which", lambda exe: None)
    row = verify(mcp, repo, ["a.js"])
    assert not row["ok"]
    assert row["error"] == ("runner_unavailable" if guarded() else "guarded_build_required")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_node_mutation_retry_deleted_failure_and_no_tests(mcp, repo):
    if not guarded():
        pytest.skip("requires receiver admission")
    target = write(repo, "a.mjs", "export const v=1")
    meta = target.stat()
    for i in range(7):
        write(repo, f"a{i}.test.mjs", "import t from 'node:test'; t('decoy',()=>{})")
    suite = write(repo, "z.test.mjs", """
import test from 'node:test'
import assert from 'node:assert'
import {v} from './a.mjs'
test('value',()=>assert.equal(v,2))
""")
    before = cycle(mcp, repo, ["a.mjs"], "verify")
    assert not before["ok"] and before["plan"]["tests"] == ["z.test.mjs"]
    target.write_text("export const v=2")
    os.utime(target, ns=(meta.st_atime_ns, meta.st_mtime_ns))
    after = cycle(mcp, repo, ["a.mjs"], "verify", previous=before["context_id"])
    assert after["ok"] and after["evidence"]["verified_after_change"]
    assert not after["verify"]["receipt"]["reusable"]
    suite.write_text("import './a.mjs'\n")
    assert verify(mcp, repo, ["a.mjs"])["error"] == "no_tests_run"
    suite.unlink()
    no_retry = cycle(mcp, repo, ["a.mjs"], "verify", previous=before["context_id"])
    assert no_retry["error"] == "prior_tests_not_verified"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_typed_commonjs_and_esm_are_parsed_without_executing_sources(mcp, repo, monkeypatch):
    if not guarded():
        pytest.skip("requires receiver admission")
    import subprocess

    available = subprocess.run(
        [shutil.which("node"), "-p", "typeof require('node:module').stripTypeScriptTypes"],
        capture_output=True, timeout=8, text=True,
    )
    if available.stdout.strip() != "function":
        pytest.skip("requires native TypeScript stripping")
    write(repo, "entry.cts", "const x: number = 1; module.exports = {x};")
    write(repo, "script.mts", "const count: number = 1;")
    write(repo, "loose.ts", "const count: number = 1;")
    write(repo, "strict/package.json", '{"type":"commonjs"}')
    write(repo, "strict/API one.ts", "const count: number = 1; module.exports = count;")
    write(repo, "strict/sub/package.json", '{"type":"module"}')
    write(repo, "strict/sub/lib.ts", "export const counter: number = 1;")
    write(repo, "unused.cts", "require('node:fs').writeFileSync('executed', 'bad');")
    changed = ["entry.cts", "script.mts", "loose.ts", "strict/API one.ts",
               "strict/sub/lib.ts", "unused.cts"]
    write(repo, "real.test.cjs", """
const test = require('node:test');
const assert = require('node:assert/strict');
const {x} = require('./entry.cts');
if (false) require('./unused.cts');
test('typed export', () => assert.equal(x, 1));
""")
    commands = []
    spawn = mcp.iron_cage.spawn_caged

    def counted(argv, **kwargs):
        commands.append(argv)
        return spawn(argv, **kwargs)

    monkeypatch.setattr(mcp.iron_cage, "spawn_caged", counted)
    result = verify(mcp, repo, changed)
    assert result["ok"], result
    assert result["suites"][0]["passed"] == 1
    assert not (repo / "executed").exists()
    assert len(commands) == 2 and "--test" in commands[1]
    for path, invalid in [
        ("strict/API one.ts", "export const x: number = 1;"),
        ("unused.cts", "export const x: number = 1;"),
        ("script.mts", "const n: number = ;"),
        ("strict/sub/lib.ts", "return 3;"),
    ]:
        before = (repo / path).read_bytes()
        write(repo, path, invalid)
        commands.clear()
        failure = verify(mcp, repo, changed)
        assert not failure["ok"] and failure["error"] == "syntax_error", failure
        assert failure["stage"] == "syntax_gate" and not failure["suites"]
        assert len(commands) == 1
        (repo / path).write_bytes(before)


@pytest.mark.parametrize("stdout", ["", "Chimera syntax 1", "Chimera syntax 2\nextra"])
def test_incomplete_syntax_batch_stops_before_execution(mcp, repo, monkeypatch, stdout):
    if not guarded():
        pytest.skip("requires receiver admission")
    write(repo, "a.js", "module.exports = 1;")
    write(repo, "b.js", "module.exports = 2;")
    write(repo, "ok.spec.js", "require('./a.js')")
    monkeypatch.setattr(shutil, "which", lambda exe: sys.executable)

    def execute(argv, **kwargs):
        assert "--eval" in argv and "--test" not in argv
        assert kwargs["bypass_cache"] and not kwargs["use_singleflight"]
        if os.name == "nt":
            assert kwargs["work_conserving"] and kwargs["cpu_rate_pct"] == 100
        return dict(ok=True, exit_code=0, stdout=stdout, stderr="")

    monkeypatch.setattr(mcp.iron_cage, "spawn_caged", execute)
    row = verify(mcp, repo, ["a.js", "b.js"])
    assert not row["ok"] and not row["suites"] and row["stage"] == "syntax_gate"


def test_inputs_changed_during_execution(mcp, repo, monkeypatch):
    if not guarded():
        pytest.skip("requires receiver admission")
    write(repo, "a.js", "export const x=0")
    write(repo, "ok.spec.js", "import './a.js'")
    config = write(repo, "package.json", '{"type":"module"}')
    monkeypatch.setattr(shutil, "which", lambda exe: sys.executable)

    def execute(argv, **kwargs):
        if "--test" in argv:
            config.write_text('{"type":"commonjs"}')
        return dict(ok=True, exit_code=0, stdout="# Subtest: test\n# pass 1\n# fail 0\n", stderr="")

    monkeypatch.setattr(mcp.iron_cage, "spawn_caged", execute)
    row = verify(mcp, repo, ["a.js"])
    assert row["error"] == "inputs_changed" and row["retryable"] and not row["ok"]


def test_minified_heads_are_bounded_and_never_enter_read_cache(repo, mcp, monkeypatch):
    from chimera_tp.omega_spine import agent_cycle

    original = "export const value = 10; //" + "x" * 192000
    source = write(repo, "long.mts", original)
    write(repo, "long.test.mts", "import './long.mts'")
    monkeypatch.setattr(mcp, "_tool_xray_batch", lambda *a: pytest.fail("unbounded slice"))
    first = cycle(mcp, repo, ["long.mts"])
    assert first["ok"] and first["context"][0]["head"] == original[:420]
    assert not cycle(mcp, repo, ["long.mts"], previous=first["context_id"])["context"]
    meta = source.stat()
    actual = agent_cycle.context_batch

    def race(repo, reads, hashes):
        source.write_text(original[:-1] + "y")
        os.utime(source, ns=(meta.st_atime_ns, meta.st_mtime_ns))
        return actual(repo, reads, hashes)

    monkeypatch.setattr(agent_cycle, "context_batch", race)
    bad = cycle(mcp, repo, ["long.mts"])
    assert not bad["ok"] and bad["error"] == "inputs_changed"
    assert bad["retryable"] and not bad["context"]
    monkeypatch.setattr(agent_cycle, "context_batch", actual)
    retry = cycle(mcp, repo, ["long.mts"], previous=bad["context_id"])
    assert retry["ok"] and retry["files_read"] == 2


def test_linked_compile_item_also_affects_second_project(repo):
    shared = "Core/Value.cs"
    write(repo, shared, "public class Value {}")
    project(repo, "Core")
    a = project(repo, "One.Tests", "Core", True)
    write(repo, "Linked/Linked.csproj", """
        <Project><ItemGroup>
            <Compile Include="../Core/Value.cs" Link="Value.cs"/>
        </ItemGroup></Project>
    """)
    b = project(repo, "Two.Tests", "Linked", True)
    project(repo, "Other.Tests", test=True)
    plan = impact(repo, [shared])
    assert plan["complete"] and set(plan["tests"]) == {a, b}
    witness = next(ev for ev in plan["evidence"] if ev["test"] == b)
    assert witness["path"] == [shared, "Linked/Linked.csproj", b]


def test_node_plain_test_folder_and_computed_suffix(repo):
    write(repo, "a.js", "export const n=1")
    write(repo, "test/unit/value.js", "import '../../a.js'")
    write(repo, "suite-test.mjs", "import './a.js'")
    write(repo, "other.spec.js", "import 'node:test'")
    assert impact(repo, ["a.js"])["tests"] == ["suite-test.mjs", "test/unit/value.js"]
    write(repo, "lib/index.js", "export const n=1")
    write(repo, "dynamic.test.js", "import('./lib/' + name)")
    plan = impact(repo, ["a.js"])
    assert "dynamic_or_alias" in plan["warnings"]
    assert len(plan["tests"]) == 4 and plan["complete"]


def test_no_execution_with_partial_snapshot_or_omitted_suite(repo, mcp, monkeypatch):
    if not guarded():
        pytest.skip("requires receiver admission")
    from chimera_tp.omega_spine import polyglot_verify
    from chimera_tp.platform.verification_inputs import Inputs

    write(repo, "a.js", "export const n=1")
    for name in ("first", "second"):
        write(repo, name + ".test.js", "import './a.js'")
    monkeypatch.setattr(shutil, "which", lambda exe: sys.executable)
    monkeypatch.setattr(mcp.iron_cage, "spawn_caged", lambda *a, **kw: pytest.fail("unexpected execution"))
    row = polyglot_verify.verify(mcp, repo, ["a.js"], {"_selected_tests": ["first.test.js"]}, 5)
    assert row["error"] == "inputs_changed" and not row["ok"]
    partial = Inputs("00" * 32, 0, 0, "byte_limit")
    monkeypatch.setattr(polyglot_verify, "capture", lambda *a, **kw: partial)
    row = polyglot_verify.verify(mcp, repo, ["a.js"], {}, 5)
    assert row["error"] == "incomplete_snapshot" and row["snapshot_error"] == "byte_limit"
    assert not row["ok"] and not row["receipt"]["reusable"]
