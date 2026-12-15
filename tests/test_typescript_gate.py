"""Positive and negative compiler evidence on a real isolated workspace."""
from __future__ import annotations

import os
import shutil
import sys

import pytest

from chimera_tp.omega_spine import OmegaSpineRuntime
from chimera_tp.omega_spine import typescript_gate as compiler
from chimera_tp.platform import peer_guard


def test_compiler_follows_the_actual_guest_budget(tmp_path, monkeypatch):
    """Use the real lease when running inside the Linux test harness."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "typescript.js").touch()
    monkeypatch.setattr(compiler, "TOOLCHAIN", tmp_path)
    monkeypatch.delenv("CHIMERA_TYPESCRIPT_SINGLE_THREAD", raising=False)

    def command():
        return next(compiler.commands("node", tmp_path, ["a.tsx"], check_types=False))

    quota = peer_guard.verified_cpu_quota_pct()
    expected = sys.platform.startswith("linux") and quota is not None and 0 < quota <= 100
    args = command()
    assert args.count("--single-threaded") == int(expected)
    assert ("--max-old-space-size=384" if os.name == "nt" else "--max-old-space-size=176") in args
    monkeypatch.setenv("CHIMERA_TYPESCRIPT_SINGLE_THREAD", "0")
    assert command() == [arg for arg in args if arg != "--single-threaded"]


@pytest.mark.parametrize("quota, enabled", [(None, False), (50, True), (100, True), (150, False)])
def test_single_thread_only_for_small_linux_guests(quota, enabled):
    assert compiler._single_thread("linux", quota) is enabled
    assert not compiler._single_thread("win32", quota)
    assert not compiler._single_thread("darwin", quota)


@pytest.fixture
def api(tmp_path):
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        pytest.skip("requires verified receiver slot")
    if not shutil.which("node"):
        pytest.skip("requires Node")
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    root = tmp_path / "ts"
    root.mkdir()
    (root / "green.test.cjs").write_text("require('node:test')('unrelated', () => {});", encoding="utf8")
    (root / "tsconfig.json").write_text(
        '{"compilerOptions":{"strict":true,"skipLibCheck":true,"jsx":"preserve"},'
        '"include":["*.tsx","*.ts"]}', encoding="utf8")
    try:
        yield rt.mcp, root
    finally:
        rt.close()


def run(api, file, *, route="agent", **options):
    mcp, root = api
    params = dict(repo=str(root), changed_files=[file], offload="local", auto_harvest=False,
                  conversation_id="type-gate", action="agent_cycle", goal="verify")
    params.update(options)
    name = "chimera_hive_cortex" if route == "agent" else "chimera_commit_verify"
    result = mcp.call_tool(name, params)
    return result, result.get("verify") or result


def available():
    if not (compiler.TOOLCHAIN / "lib/typescript.js").exists():
        pytest.skip("requires the optional pinned compiler")


@pytest.mark.parametrize("extension", ["tsx", "jsx"])
def test_real_jsx_is_not_executed_or_mislabeled_as_typechecked(api, extension):
    available()
    _, root = api
    name = "Component." + extension
    path = root / name
    path.write_text("throw Error('not executed'); export const e = <span>hello</span>;", encoding="utf8")
    row, proof = run(api, name)
    assert row["ok"] and not proof["cache_hit"], row
    checks = proof["checks"]
    assert checks["syntax_verified"] and checks["tests_verified"] and not checks["types_verified"]
    assert checks["syntax_files"] == 1 and checks["typescript"] == compiler.VERSION
    assert checks["directories_scanned"] == checks["directory_hashes_reused"] > 0
    path.write_text("export const e = <x>oops</y>;", encoding="utf8")
    row, proof = run(api, name, previous=row["context_id"])
    assert not row["ok"] and proof["error"] == "syntax_error"
    assert proof["stage"] == "syntax_gate" and not proof["suites"]


@pytest.mark.parametrize("route", ["direct", "agent"])
def test_typecheck_is_explicit_and_a_failed_typecheck_must_be_retried(api, route):
    available()
    _, root = api
    name = "Widget.tsx"
    file = root / name
    file.write_text("export const count: number = 'x';", encoding="utf8")
    stamp = file.stat()
    initial, proof = run(api, name, route=route)
    assert initial["ok"] and not proof["checks"]["types_verified"]
    failed, proof = run(api, name, route=route, typecheck=True)
    assert not failed["ok"] and proof["error"] == "type_error", failed
    assert not proof["suites"] and not proof["checks"]["tests_verified"]
    if route == "agent":
        again, proof = run(api, name, route=route, typecheck=False, previous=failed["context_id"])
        assert not again["ok"] and proof["error"] == "type_error"
        opts = dict(previous=again["context_id"])
    else:
        opts = dict(typecheck=True)
    file.write_text("export const count: number = 123;", encoding="utf8")
    os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert file.stat().st_size == stamp.st_size
    repaired, proof = run(api, name, route=route, **opts)
    assert repaired["ok"] and proof["checks"]["types_verified"], repaired
    assert proof["checks"]["syntax_verified"] and proof["checks"]["tests_verified"]
    assert not (root / "Widget.js").exists() and not (root / "Widget.jsx").exists()


def test_missing_or_modified_parser_cannot_execute_or_pass(api, monkeypatch, tmp_path):
    _, root = api
    monkeypatch.setattr(compiler, "TOOLCHAIN", tmp_path / "empty")
    name = "Widget.tsx"
    (root / name).write_text("export const widget = <x/>;", encoding="utf8")
    row, proof = run(api, name)
    assert not row["ok"] and proof["error"] == "unsupported_syntax" and not proof["suites"]
    bad = root / "node_modules/typescript/lib/typescript.js"
    bad.parent.mkdir(parents=True)
    bad.write_text("require('node:fs').writeFileSync('executed', 'bad');", encoding="utf8")
    row, proof = run(api, name, route="direct")
    assert not row["ok"] and proof["error"] == "unsupported_syntax"
    assert not (root / "executed").exists()


@pytest.mark.parametrize("config", [
    '{"include":["other.ts"]}',
    '{"compilerOptions":{"noCheck":true}}',
])
def test_unchecked_scope_cannot_be_certified(api, config):
    available()
    _, root = api
    (root / "tsconfig.json").write_text(config, encoding="utf8")
    (root / "other.ts").write_text("export const count = 0;", encoding="utf8")
    (root / "ignored.ts").write_text("export const count: number = 'wrong';", encoding="utf8")
    row, proof = run(api, "ignored.ts", typecheck=True)
    assert not row["ok"] and not proof["checks"]["types_verified"]
    assert proof["error"] in {"type_error", "incomplete_typecheck"}


def test_corrupt_standard_declarations_cannot_certify_types(api, monkeypatch, tmp_path):
    available()
    _, root = api
    name = "Widget.ts"
    (root / name).write_text("export const n: number = 1;", encoding="utf8")
    shadow = tmp_path / "ts-copy"
    lib = shadow / "lib"
    lib.mkdir(parents=True)
    for file in (compiler.TOOLCHAIN / "lib").iterdir():
        if file.name == "typescript.js" or file.name.endswith(".d.ts"):
            shutil.copy2(file, lib)
    monkeypatch.setattr(compiler, "TOOLCHAIN", shadow)
    declaration = lib / "lib.es5.d.ts"
    stamp = declaration.stat()
    data = declaration.read_bytes()
    changed = data.replace(b"Copyright", b"CopyrighT", 1)
    assert changed != data
    declaration.write_bytes(changed)
    os.utime(declaration, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    row, proof = run(api, name, typecheck=True)
    assert not row["ok"] and proof["error"] == "incomplete_typecheck" and not proof["suites"]
    assert not proof["checks"]["types_verified"]
    declaration.write_bytes(data)
    os.utime(declaration, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    row, proof = run(api, name, previous=row["context_id"])
    assert row["ok"] and proof["checks"]["types_verified"], proof


def test_compiler_exit_zero_requires_completion(api, monkeypatch):
    available()
    server, root = api
    (root / "a.ts").write_text("export const a: number = 1;", encoding="utf8")
    original = server.iron_cage.spawn_caged

    def intercept(argv, **options):
        if compiler.SHA256 in argv:
            return dict(ok=True, exit_code=0, stdout="", stderr="", timed_out=False)
        return original(argv, **options)

    monkeypatch.setattr(server.iron_cage, "spawn_caged", intercept)
    row, proof = run(api, "a.ts", route="direct", typecheck=True)
    assert not row["ok"] and proof["error"] == "incomplete_typecheck" and not proof["suites"]
    assert not proof["checks"]["types_verified"]
