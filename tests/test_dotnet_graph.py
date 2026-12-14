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
    file = write(tmp_path / epoch / relative, "<Project />")
    conductor = ReleaseConductor(releases_root=tmp_path)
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
