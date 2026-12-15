"""Graph invariants independent of the installed .NET toolchain."""
import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import Path

import pytest

from chimera_tp.omega_spine import dotnet_build as build
from chimera_tp.omega_spine import dotnet_graph as graph
from chimera_tp.platform.verification_inputs import capture


def write(path, content=""):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(content, encoding="utf-8")
    return path


def project(root, name, ref=None, linked=None):
    items = []
    if ref:
        items.append(f'<ProjectReference Include="../{ref}/{ref}.csproj" />')
    if linked:
        items.append(f'<Compile Include="../{linked}" Link="Test.cs" />')
    if name.endswith(".Tests"):
        items.append('<PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.14.1"/>')
    path = f"{name}/{name}.csproj"
    write(root / path, f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup>
  <ItemGroup>{''.join(items)}</ItemGroup>
</Project>""")
    write(root / name / "Source.cs", "class C { int M() => 2; }")
    return path


def snapshot(root, tests):
    manifest = {}
    result = capture(root, [], generated_dirs=frozenset({"bin", "obj"}), content_hashes=manifest)
    assert result.reusable
    return graph.discover(root, tests, manifest)


def replace_same_time(path, old="2", new="3"):
    stamp = path.stat()
    updated = path.read_bytes().replace(old.encode(), new.encode())
    path.write_bytes(updated)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert path.stat().st_size == stamp.st_size and path.stat().st_mtime_ns == stamp.st_mtime_ns


def test_content_not_time_and_prior_suite_order(tmp_path):
    project(tmp_path, "Core")
    project(tmp_path, "Api", "Core")
    tests = [project(tmp_path, "A.Tests", "Core"), project(tmp_path, "B.Tests", "Api")]
    initial = snapshot(tmp_path, tests)
    assert initial.projects["B.Tests"].dependencies == {"Core", "Api"}
    assert initial.dirty(None) == set(initial.projects)
    assert initial == snapshot(tmp_path, tests[::-1])
    source = tmp_path / "Core/Source.cs"
    replace_same_time(source)
    changed = snapshot(tmp_path, tests)
    assert changed.metadata == initial.metadata and changed.dirty(initial.inputs()) == {"Core"}
    replace_same_time(source, "3", "2")
    assert snapshot(tmp_path, tests).dirty(initial.inputs()) == set()
    moved = source.rename(tmp_path / "Core/New.cs")
    assert snapshot(tmp_path, tests).dirty(initial.inputs()) == {"Core"}
    moved.rename(tmp_path / "Extra.cs")
    assert snapshot(tmp_path, tests).dirty(initial.inputs()) == {"Core"}


def test_linked_inputs_and_configuration(tmp_path):
    shared = write(tmp_path / "Shared/Value.cs", "2")
    project(tmp_path, "Core", linked="Shared/Value.cs")
    tests = [project(tmp_path, "Api.Tests", "Core", linked="Shared/Value.cs")]
    first = snapshot(tmp_path, tests)
    replace_same_time(shared)
    assert snapshot(tmp_path, tests).dirty(first.inputs()) == {"Core", "Api.Tests"}
    path = write(tmp_path / "global.json", '{"sdk": {"version": "10.0.102"}}')
    configured = snapshot(tmp_path, tests)
    assert configured.metadata != first.metadata
    replace_same_time(path)
    assert snapshot(tmp_path, tests).metadata != configured.metadata


@pytest.mark.parametrize("extension", ("js", "mjs", "cjs", "ts", "mts", "cts"))
def test_external_module_only_changes_transaction_not_sdk_key(tmp_path, extension):
    project(tmp_path, "Core")
    tests = [project(tmp_path, "Suite.Tests", "Core")]
    external = write(tmp_path / "frontend" / ("feature." + extension), "2")
    initial = snapshot(tmp_path, tests)
    before = capture(tmp_path, [])
    replace_same_time(external)
    assert capture(tmp_path, []) != before
    assert snapshot(tmp_path, tests) == initial
    external.rename(tmp_path / ("moved." + extension))
    assert snapshot(tmp_path, tests).metadata != initial.metadata
    for folder in ("Core", "Suite.Tests"):
        inside = write(tmp_path / folder / "subdir" / ("feature." + extension), "2")
        prior = snapshot(tmp_path, tests)
        replace_same_time(inside)
        assert snapshot(tmp_path, tests).metadata != prior.metadata


@pytest.mark.parametrize("name", ["tsconfig.json", "package.json", ".editorconfig", "settings.xml", "build.txt"])
def test_external_non_module_keeps_its_content_in_sdk_key(tmp_path, name):
    tests = [project(tmp_path, "Suite.Tests")]
    path = write(tmp_path / "frontend" / name, "2")
    first = snapshot(tmp_path, tests)
    replace_same_time(path)
    assert snapshot(tmp_path, tests).metadata != first.metadata


def test_partial_capture_never_exports_hashes(tmp_path):
    hashes = {"stale": "stale"}
    write(tmp_path / "a.cs", "2")
    write(tmp_path / "b.cs", "3")
    assert not capture(tmp_path, [], content_hashes=hashes, max_bytes=1).reusable
    assert hashes == {}
    captured = capture(tmp_path, [], content_hashes=hashes)
    assert capture(tmp_path, []) == captured
    assert hashes == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("extra", [
    '<Target Name="Test" />',
    '<PropertyGroup><CustomAfterMicrosoftCommonTargets>x</CustomAfterMicrosoftCommonTargets></PropertyGroup>',
    '<PropertyGroup><TargetFrameworks>net8.0;net9.0</TargetFrameworks></PropertyGroup>',
    '<PropertyGroup><AssemblyName>Alternate</AssemblyName></PropertyGroup>',
    '<ItemGroup><Compile Include="../**/*.cs"/></ItemGroup>',
    '<ItemGroup><ProjectReference Include="$(Other).csproj"/></ItemGroup>',
    '<ItemGroup><PackageReference Include="Other" Version="1"/></ItemGroup>',
    '<Import Project="custom.targets"/>',
])
def test_unsupported_evaluation_uses_existing_path(tmp_path, extra):
    name = project(tmp_path, "Suite.Tests")
    path = tmp_path / name
    write(path, path.read_text().replace("</Project>", extra + "</Project>"))
    with pytest.raises(graph.Unsupported):
        snapshot(tmp_path, [name])


def test_unsupported_project_structure_or_parent_override(tmp_path, monkeypatch):
    root = tmp_path / "root"
    test = project(root, "Suite.Tests")
    with monkeypatch.context() as env:
        env.setenv("CustomAfterMicrosoftCommonTargets", "custom")
        with pytest.raises(graph.Unsupported):
            snapshot(root, [test])
    write(tmp_path / "Directory.Build.targets")
    with pytest.raises(graph.Unsupported):
        snapshot(root, [test])


def test_duplicate_stem_and_cycles(tmp_path):
    a = project(tmp_path / "A", "Suite.Tests")
    b = project(tmp_path / "B", "Suite.Tests")
    with pytest.raises(graph.Unsupported):
        snapshot(tmp_path, ["A/" + a, "B/" + b])
    project(tmp_path, "One", "Two")
    project(tmp_path, "Two", "One")
    suite = project(tmp_path, "Check.Tests", "One")
    with pytest.raises(graph.Unsupported):
        snapshot(tmp_path, [suite])


def test_bounded_generated_files_and_missing_inputs(tmp_path):
    hashes = graph.FileHashes()
    source = write(tmp_path / "x.dll", "abc")
    hashes.remaining = 2
    with pytest.raises(graph.InvalidBuild):
        hashes(source)
    with pytest.raises(graph.InvalidBuild):
        graph.FileHashes()(Path("relative.dll"))
    with pytest.raises(OSError):
        graph.FileHashes()(tmp_path / "missing.dll")


def test_restore_must_match_selected_references_and_declared_versions(tmp_path):
    project(tmp_path, "Core")
    name = project(tmp_path, "A.Tests", "Core")
    current = snapshot(tmp_path, [name])
    suite = current.projects["A.Tests"]
    assets = suite.path.parent / "obj/project.assets.json"
    framework = current.framework
    with pytest.raises(graph.RestoreRequired):
        graph._restore_assets(suite, framework)
    reference = str(current.projects["Core"].path)
    projects = {reference: {"projectPath": reference}}
    packages = {"Microsoft.NET.Test.Sdk": {"version": "[17.14.1, )"}}
    data = {"project": {
        "restore": {"projectPath": str(suite.path), "frameworks": {framework: {"projectReferences": projects}}},
        "frameworks": {framework: {"dependencies": packages}},
    }}
    write(assets, json.dumps(data))
    assert graph._restore_assets(suite, framework) == hashlib.sha256(assets.read_bytes()).hexdigest()
    replace_same_time(assets, "17.14.1", "17.14.2")
    with pytest.raises(graph.RestoreRequired):
        graph._restore_assets(suite, framework)
    projects.clear()
    write(assets, json.dumps(data))
    with pytest.raises(graph.RestoreRequired):
        graph._restore_assets(suite, framework)


def test_build_hook_is_a_release_sidecar(tmp_path):
    from chimera_tp.omega_spine.release_conductor import ReleaseConductor

    epoch = "test_dotnet_graph"
    relative = "chimera_tp/omega_spine/dotnet_receipt.targets"
    source = tmp_path / "workspace"
    file = write(source / relative, "<Project />")
    write(source / "chimera_tp/__init__.py")
    conductor = ReleaseConductor(releases_root=tmp_path)
    # The sender now requires the same manifest as a local promotion.
    with pytest.raises(FileNotFoundError):
        conductor.pack_release_payload(source.name)
    assert conductor.stage_release(source, epoch=epoch, verify=False)["ok"]
    payload = conductor.pack_release_payload(epoch)
    assert payload["packed_artifacts_sha256"][relative] == hashlib.sha256(file.read_bytes()).hexdigest()
    assert not conductor._preserve_platform_binaries(tmp_path / "new", tmp_path / epoch)
    assert not (tmp_path / "new" / relative).exists()


@pytest.mark.parametrize("fault", ["missing", "wrong_bytes", "no_receipt", "no_manifest"])
def test_standby_refuses_missing_build_hook_or_mismatched_digest(tmp_path, fault):
    from chimera_tp.omega_spine.release_conductor import ReleaseConductor

    epoch = "test_wrong_build_hook"
    root = tmp_path / epoch
    relative = "chimera_tp/omega_spine/dotnet_receipt.targets"
    write(root / "chimera_tp/omega_spine/dotnet_build.py")
    expected = hashlib.sha256(b"<Project />").hexdigest()
    if fault != "missing":
        write(root / relative, "<ProjectX/>" if fault == "wrong_bytes" else "<Project />")
    if fault != "no_manifest":
        data = {} if fault == "no_receipt" else {relative: expected}
        write(root / "RELEASE_MANIFEST.json", json.dumps({"binary_sha256": data}))
    conductor = ReleaseConductor(releases_root=tmp_path)
    result = conductor.write_desired_manifest(epoch, verify_first=True)
    assert not result["ok"] and result["verify"]["error"] == "dotnet_receipt_mismatch"
    assert not conductor.desired_manifest_path.exists()


def test_busy_checkout_lease_fails_then_releases(tmp_path):
    with ExitStack() as first, ExitStack() as second:
        build._acquire(first, tmp_path)
        with pytest.raises(build.VerificationError) as error:
            build._acquire(second, tmp_path)
        assert error.value.error == "build_busy"
    with ExitStack() as third:
        build._acquire(third, tmp_path)


@pytest.mark.parametrize("version", ["8.0.401", "9.0.199", "10.0.100-preview.3", "../10.0.102"])
def test_unvalidated_sdk_goes_to_compatibility_path(tmp_path, version):
    with pytest.raises(graph.Unsupported):
        graph.toolchain(str(tmp_path / "dotnet"), version)


def local_sdk(tmp_path):
    exe = write(tmp_path / "dotnet/dotnet.exe", "host")
    home = exe.parent / "sdk/10.0.102"
    for name in ("dotnet.dll", "dotnet.runtimeconfig.json", "dotnet.deps.json",
                 "MSBuild.dll", "Microsoft.Build.dll", "vstest.console.dll",
                 "Microsoft.Common.CurrentVersion.targets", "Roslyn/Microsoft.CSharp.Core.targets",
                 "Roslyn/bincore/VBCSCompiler.exe", "Roslyn/bincore/VBCSCompiler.dll",
                 "Roslyn/bincore/Microsoft.CodeAnalysis.dll", "Roslyn/bincore/Microsoft.CodeAnalysis.CSharp.dll",
                 "Roslyn/bincore/csc.dll", "Roslyn/bincore/csc.runtimeconfig.json"):
        write(home / name, "original")
    write(exe.parent / "host/fxr/10.0.2/hostfxr.dll", "original")
    repo = tmp_path / "checkout/src"
    repo.mkdir(parents=True)
    return repo, exe, home


@pytest.mark.parametrize("fault", ["global", "ancestor", "other_sdk", "missing", "driver", "preview", "host"])
def test_ambiguous_sdk_layout_needs_cli(tmp_path, fault):
    repo, exe, sdk = local_sdk(tmp_path)
    assert graph.single_sdk(repo, exe)[0] == "10.0.102"
    if fault == "global":
        write(repo / "global.json", "{}")
    elif fault == "ancestor":
        write(repo.parent / "global.json", "{}")
    elif fault == "other_sdk":
        write(sdk.parent / "11.0.100/dotnet.dll")
    elif fault == "missing":
        (sdk / "dotnet.dll").rename(tmp_path / "moved.dll")
    elif fault == "driver":
        exe = write(exe.parent / "wrapper.exe")
    elif fault == "preview":
        sdk.rename(sdk.with_name("10.0.102-preview.2"))
    else:
        write(exe.parent / "host/fxr/custom/hostfxr.dll")
    assert graph.single_sdk(repo, exe) is None


@pytest.mark.parametrize("path", [
    "host/fxr/10.0.2/hostfxr.dll", "sdk/10.0.102/dotnet.dll", "sdk/10.0.102/dotnet.deps.json",
    "sdk/10.0.102/dotnet.runtimeconfig.json", "sdk/10.0.102/Roslyn/bincore/csc.dll",
])
def test_same_time_sdk_change_invalidates_receipt(tmp_path, path):
    from types import SimpleNamespace

    repo, exe, sdk = local_sdk(tmp_path)
    plan = SimpleNamespace(repo=repo, projects={}, metadata="configuration", tests=("suite",))
    compiler = graph.toolchain(exe, sdk.name)
    key = graph.configuration(plan, exe, compiler, "env")
    session = SimpleNamespace(verified_key=lambda: key)
    assert build._warm_sdk(session, plan, exe, "env") == (compiler, key)
    assert build._warm_sdk(session, plan, exe, "changed") is None
    file = exe.parent / path
    before = file.stat()
    file.write_bytes(b"replaced")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert file.stat().st_size == before.st_size and file.stat().st_mtime_ns == before.st_mtime_ns
    assert build._warm_sdk(session, plan, exe, "env") is None


def test_layout_changed_during_validation_does_not_authorize_reuse(tmp_path, monkeypatch):
    from types import SimpleNamespace

    repo, exe, sdk = local_sdk(tmp_path)
    plan = SimpleNamespace(repo=repo)
    session = SimpleNamespace(verified_key=lambda: "old")

    def race(*args):
        write(sdk.parent / "10.0.200/dotnet.dll")
        return "old"

    monkeypatch.setattr(graph, "configuration", race)
    assert build._warm_sdk(session, plan, exe, "env") is None


def test_short_read_cannot_issue_a_full_artifact_digest(tmp_path, monkeypatch):
    path = write(tmp_path / "early-eof.dll", "payload")
    original = Path.open

    class Truncated:
        def __enter__(self):
            self.file = original(path, "rb", buffering=0)
            return self

        def fileno(self):
            return self.file.fileno()

        def read(self, n):
            return self.file.read(2) if not self.file.tell() else b""

        def __exit__(self, *exc):
            self.file.close()

    monkeypatch.setattr(Path, "open", lambda file, *a, **kw: (
        Truncated() if file == path else original(file, *a, **kw)))
    hashes = graph.FileHashes()
    with pytest.raises(graph.InvalidBuild, match="artifact"):
        hashes(path)
    assert not hashes.values


def test_artifact_handle_must_match_requested_path(tmp_path):
    path = write(tmp_path / "payload.dll", "payload")
    folder = tmp_path / "subfolder"
    folder.mkdir()
    with pytest.raises(graph.InvalidBuild, match="redirected"):
        graph.FileHashes()(folder / ".." / path.name)
    assert graph.FileHashes()(path) == hashlib.sha256(b"payload").hexdigest()


@pytest.mark.parametrize("timeout,exit_code", [(True, 124), (False, 1)])
def test_failed_version_probe_never_returns_a_version(timeout, exit_code):
    def spawn(argv):
        assert argv == ["dotnet", "--version"]
        return dict(ok=False, timed_out=timeout, exit_code=exit_code, stdout="10.0.102")

    with pytest.raises(build.VerificationError if timeout else graph.Unsupported):
        build._probe_sdk(spawn, "dotnet")


def test_file_hashes_prefetch_matches_serial_and_enforces_limits(tmp_path, monkeypatch):
    paths = [write(tmp_path / f"f{i}.dll", f"payload-{i}" * 64) for i in range(6)]
    serial = graph.FileHashes()
    expected = {p: serial(p) for p in paths}

    parallel = graph.FileHashes()
    parallel.prefetch(paths + [paths[0]])
    assert parallel.values == expected
    assert parallel.remaining == serial.remaining

    monkeypatch.setenv("CHIMERA_DOTNET_PARALLEL_HASH", "0")
    fallback = graph.FileHashes()
    fallback.prefetch(paths)
    assert fallback.values == expected
    monkeypatch.delenv("CHIMERA_DOTNET_PARALLEL_HASH")

    tight = graph.FileHashes()
    tight.remaining = 16
    with pytest.raises(graph.InvalidBuild, match="artifact limit"):
        tight.prefetch(paths)
    assert not tight.values

    (tmp_path / "sub").mkdir()
    bad = graph.FileHashes()
    with pytest.raises(graph.InvalidBuild, match="redirected"):
        bad.prefetch(paths[:4] + [tmp_path / "sub" / ".." / "f0.dll"])
    assert not bad.values
