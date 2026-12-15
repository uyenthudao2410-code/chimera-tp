"""Falsify compiler receipts and runtime DLLs without requiring a host SDK."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from chimera_tp.omega_spine import dotnet_artifacts as artifacts
from chimera_tp.omega_spine import dotnet_build as build
from chimera_tp.omega_spine import dotnet_graph as graph
from chimera_tp.omega_spine.dotnet_compiler import Lease
from chimera_tp.platform.verification_inputs import capture


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(value), encoding="utf-8")
    return path


def source(root, project):
    return root / project / "Value.cs"


def output(root, name):
    return root / name / "bin" / (name + ".dll")


def reference(root, name):
    return root / name / "obj" / "ref" / (name + ".dll")


def plan(root):
    manifest = {}
    assert capture(root, [], content_hashes=manifest, generated_dirs=frozenset({"bin", "obj"})).reusable
    return graph.discover(root, ["Suite.Tests/Suite.Tests.csproj"], manifest)


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "workspace"
    for name, dep in (("Core", None), ("Api", "Core"), ("Suite.Tests", "Api")):
        refs = f'<ProjectReference Include="../{dep}/{dep}.csproj"/>' if dep else ""
        if name == "Suite.Tests":
            sdk = '<PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.14.1"/>'
        else:
            sdk = ""
        put(root / name / (name + ".csproj"), f"""<Project Sdk="Microsoft.NET.Sdk">
            <PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup>
            <ItemGroup>{refs}{sdk}</ItemGroup></Project>""")
        put(source(root, name), "2")
    return plan(root)


def emit(folder, current, compiled, *, public="api", omit=None):
    for name, project in current.projects.items():
        base = project.path.parent
        dll = name + ".dll"
        target = put(output(current.repo, name), project.content)
        obj = base / "obj"
        intermediate = put(obj / dll, project.content)
        api = public if name == "Core" else name
        refint = put(obj / "refint" / dll, api)
        ref = put(reference(current.repo, name), api)
        assets = put(obj / "project.assets.json", "{}")
        generated = put(obj / "Generated.cs", "generated")
        rows = [project.path, "10.0.102", target, intermediate, refint, ref, assets, "P=none"]
        if name in compiled:
            put(folder / (name + ".compiled"), project.path)
        for dep in project.dependencies:
            put(target.parent / (dep + ".dll"), current.projects[dep].content)
            rows.append(f"R={reference(current.repo, dep)}")
        for path in (*project.sources, generated):
            rows.append(f"C={hashlib.sha256(path.read_bytes()).hexdigest()}|{path}")
        if name.endswith(".Tests"):
            for suffix in (".deps.json", ".runtimeconfig.json"):
                put(target.with_suffix(suffix), "{}")
            put(target.parent / "adapter.dll", "adapter")
        if name != omit:
            put(folder / (name + ".outputs"), "\n".join(map(str, rows)))


def cold(current, folder):
    emit(folder, current, current.projects)
    proof, compiled = artifacts.collect(current, folder, set(current.projects), None, "10.0.102")
    assert compiled == set(current.projects)
    assert proof.unchanged(current)
    return proof


def _damaged_copy(graph, tmp_path):
    proof = cold(graph, tmp_path / "initial")
    proof.inventory[graph.tests[0]] = "7" * 64
    path = graph.repo / "Suite.Tests/bin/Core.dll"
    before = path.read_bytes()
    stamp = path.stat()
    changed = before[:-1] + bytes([before[-1] ^ 1])
    path.write_bytes(changed)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert not proof.unchanged(graph)
    return proof, path, before, changed


def test_exact_repair_never_waives_product_or_inventory_checks(checkout, tmp_path):
    proof, path, expected, damaged = _damaged_copy(checkout, tmp_path)
    plan = artifacts.plan_copy_repair(checkout, proof)
    assert plan is not None and path.read_bytes() == damaged
    receipt = plan.publish(checkout, proof, lambda: True)
    assert receipt == {
        "dependency": "Core", "consumer": "Suite.Tests", "bytes": len(expected),
        "sha256": hashlib.sha256(expected).hexdigest(),
        "replaced_sha256": hashlib.sha256(damaged).hexdigest(),
    }
    assert path.read_bytes() == expected and proof.unchanged(checkout)
    assert artifacts.plan_copy_repair(checkout, proof) is None
    assert list(path.parent.glob("chimera-repair-*")) == []


@pytest.mark.parametrize("case", [
    "source", "compiler", "original", "second_copy", "adapter", "extra_dll", "pdb", "target", "deleted",
    "hardlink", "skip_mask", "proof", "different_size", "disabled", "new_reference",
])
def test_copy_repair_declines_ambiguous_damage(case, checkout, tmp_path, monkeypatch):
    proof, path, _, damaged = _damaged_copy(checkout, tmp_path)
    if case == "source":
        put(source(checkout.repo, "Core"), "9")
        checkout = plan(checkout.repo)
    elif case == "compiler":
        put(proof.products["Core"].intermediate, "changed")
    elif case == "original":
        put(proof.products["Core"].target, "changed")
    elif case == "second_copy":
        put(checkout.repo / "Api/bin/Core.dll", "changed")
    elif case == "adapter":
        put(path.parent / "adapter.dll", "changed")
    elif case == "extra_dll":
        put(path.parent / "unlisted.dll", "changed")
    elif case == "pdb":
        put(path.with_suffix(".pdb"), "unexpected")
    elif case == "target":
        put(proof.products["Suite.Tests"].target, "changed")
    elif case == "deleted":
        path.rename(tmp_path / "saved.dll")
    elif case == "hardlink":
        os.link(path, tmp_path / "alias.dll")
    elif case == "skip_mask":
        proof.inventory.clear()
    elif case == "proof":
        proof.files[path] = "d" * 64
    elif case == "different_size":
        path.write_bytes(damaged + b"1")
    elif case == "disabled":
        monkeypatch.setenv("CHIMERA_DOTNET_COPY_REPAIR", "0")
    elif case == "new_reference":
        put(reference(checkout.repo, "Core"), "changed")
    assert artifacts.plan_copy_repair(checkout, proof) is None
    assert not proof.unchanged(checkout)
    if case not in {"deleted", "different_size"}:
        assert path.read_bytes() == damaged


@pytest.mark.parametrize("case", ["dest", "compiler", "unstable", "publish", "concurrent_edit"])
def test_copy_repair_fails_closed_during_publication(case, checkout, tmp_path, monkeypatch):
    proof, path, _, damaged = _damaged_copy(checkout, tmp_path)
    repair = artifacts.plan_copy_repair(checkout, proof)
    other = b"X" * len(damaged)

    def stable():
        if case == "dest":
            path.write_bytes(other)
        if case == "compiler":
            proof.products["Core"].intermediate.write_bytes(other)
        return case != "unstable"

    def fail(*args):
        if case == "concurrent_edit":
            path.write_bytes(other)
        raise graph.InvalidBuild("publication invalidated")

    if case in {"publish", "concurrent_edit"}:
        monkeypatch.setattr(artifacts, "check_publication", fail)
    with pytest.raises(graph.InvalidBuild):
        repair.publish(checkout, proof, stable)
    assert path.read_bytes() == (other if case in {"dest", "concurrent_edit"} else damaged)
    assert not list(path.parent.glob("chimera-repair-*"))


@pytest.mark.parametrize("mutation", [
    "eligible", "different_sdk", "source_edit", "expired", "scope_off", "switch_off", "lost_inventory",
])
def test_retired_copy_uses_only_an_exact_live_ticket(checkout, tmp_path, monkeypatch, mutation):
    from dataclasses import replace
    from types import SimpleNamespace

    from chimera_tp.omega_spine.dotnet_idle import ParkedBuild

    proof, path, _, damaged = _damaged_copy(checkout, tmp_path)
    key = graph.BuildIdentity("worker", "sdk", checkout.tests, str(checkout.repo))
    if mutation == "lost_inventory":
        proof.inventory.clear()
    ticket = ParkedBuild.pack(key, proof, 10)
    if mutation == "expired":
        ticket = replace(ticket, expires=0)
    if mutation == "source_edit":
        put(source(checkout.repo, "Api"), "3")
        checkout = plan(checkout.repo)
    if mutation == "scope_off":
        monkeypatch.setenv("CHIMERA_DOTNET_RETIRED_SCOPE", "0")
    if mutation == "switch_off":
        monkeypatch.setenv("CHIMERA_DOTNET_COPY_REPAIR", "0")
    current = replace(key, products="different") if mutation == "different_sdk" else key
    monkeypatch.setattr(graph, "configuration", lambda *_: current)
    session = SimpleNamespace(parked_hint=lambda repo: ticket)
    hint = build._retired_scope(session, checkout, {}, "dotnet", None, "env")
    assert path.read_bytes() == damaged
    if mutation == "eligible":
        assert hint.ticket is ticket and hint.proof == proof and hint.test_only
        assert hint.repair.destination == path
    else:
        assert hint is None


@pytest.mark.parametrize("which", ["original", "destination"])
def test_late_size_change_does_not_publish_or_leave_partial_files(checkout, tmp_path, which):
    proof, path, _, damaged = _damaged_copy(checkout, tmp_path)
    repair = artifacts.plan_copy_repair(checkout, proof)
    getattr(repair, which).write_bytes(damaged + b"x")
    with pytest.raises(graph.InvalidBuild, match="size changed"):
        repair.publish(checkout, proof, lambda: True)
    assert path.read_bytes() == (damaged if which == "original" else damaged + b"x")
    assert not list(path.parent.glob("chimera-repair-*"))


def test_body_change_and_public_constant(checkout, tmp_path):
    first = cold(checkout, tmp_path / "cold")
    put(source(checkout.repo, "Core"), "3")
    updated = plan(checkout.repo)
    dirty = updated.dirty(first.inputs)
    assert dirty == {"Core"}
    emit(tmp_path / "next", updated, dirty)
    proof, compiled = artifacts.collect(updated, tmp_path / "next", dirty, first, "10.0.102")
    assert compiled == dirty and proof.stamp != first.stamp and proof.references == first.references

    emit(tmp_path / "public", updated, dirty, public="new")
    with pytest.raises(graph.InvalidBuild, match="skipped changed reference"):
        artifacts.collect(updated, tmp_path / "public", dirty, first, "10.0.102")


@pytest.mark.parametrize("filename", [
    "Core/obj/Core.dll", "Core/obj/ref/Core.dll", "Core/obj/refint/Core.dll", "Core/bin/Core.dll",
    "Api/bin/Core.dll", "Api/obj/Generated.cs", "Suite.Tests/bin/Core.dll", "Suite.Tests/bin/Api.dll",
    "Suite.Tests/bin/Suite.Tests.dll", "Suite.Tests/bin/Suite.Tests.runtimeconfig.json",
    "Suite.Tests/bin/Suite.Tests.deps.json", "Suite.Tests/bin/adapter.dll",
])
def test_equal_timestamp_damage_and_missing_outputs(checkout, tmp_path, filename):
    first = cold(checkout, tmp_path / "cold")
    file = checkout.repo / filename
    info = file.stat()
    file.write_bytes(b"X" * info.st_size)
    os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert not first.unchanged(checkout)
    file.rename(tmp_path / "missing")
    assert not first.unchanged(checkout)


def test_missing_project_or_compilation_receipt(checkout, tmp_path):
    emit(tmp_path, checkout, checkout.projects, omit="Core")
    with pytest.raises(graph.InvalidBuild, match="project"):
        artifacts.collect(checkout, tmp_path, {"Core"}, None, "10.0.102")
    emit(tmp_path / "second", checkout, {"Api", "Suite.Tests"})
    with pytest.raises(graph.InvalidBuild, match="skipped changed source"):
        artifacts.collect(checkout, tmp_path / "second", {"Core"}, None, "10.0.102")


@pytest.mark.parametrize(("pattern", "replacement", "message"), [
    ("10.0.102", "9.0.300", "SDK mismatch"),
    ("R=", "D=", "resolved references"),
    ("C=", "D=", "missing compiler input"),
    (hashlib.sha256(b"2").hexdigest(), "a" * 64, "digest mismatch"),
])
def test_contradictory_receipts(checkout, tmp_path, pattern, replacement, message):
    emit(tmp_path, checkout, checkout.projects)
    file = tmp_path / "Api.outputs"
    put(file, file.read_text().replace(pattern, replacement))
    with pytest.raises(graph.InvalidBuild, match=message):
        artifacts.collect(checkout, tmp_path, set(checkout.projects), None, "10.0.102")


@pytest.mark.parametrize("problem", ["match", "no_digest", "same_timestamp", "not_compiled"])
def test_only_store_matching_compiler_arguments(checkout, tmp_path, problem):
    emit(tmp_path, checkout, checkout.projects)
    response = put(tmp_path / "Core.args", "/noconfig\n/define:DEBUG")
    digest = hashlib.sha256(response.read_bytes()).hexdigest()
    receipt = tmp_path / "Core.outputs"
    if problem != "no_digest":
        put(receipt, receipt.read_text() + "\nA=" + digest.upper())
    if problem == "same_timestamp":
        info = response.stat()
        response.write_bytes(response.read_bytes().replace(b"DEBUG", b"TRACE"))
        os.utime(response, ns=(info.st_atime_ns, info.st_mtime_ns))
    if problem == "not_compiled":
        (tmp_path / "Core.compiled").rename(tmp_path / "saved")
    if problem in ("same_timestamp", "not_compiled"):
        with pytest.raises(graph.InvalidBuild, match="compiler arguments"):
            artifacts.collect(checkout, tmp_path, set(checkout.projects), None, "10.0.102")
    else:
        proof, _ = artifacts.collect(checkout, tmp_path, set(checkout.projects), None, "10.0.102")
        assert proof.commands == ({"Core": ("/noconfig", "/define:DEBUG")} if problem == "match" else {})


@pytest.mark.parametrize("problem", ["format", "missing", "stale", "consumer", "invalid"])
def test_reject_incomplete_msbuild_symbols(checkout, tmp_path, problem):
    emit(tmp_path, checkout, checkout.projects)
    receipt = tmp_path / "Core.outputs"
    put(receipt, receipt.read_text().replace("P=none", "" if problem == "format" else "P=portable"))
    if problem != "missing":
        put(checkout.repo / "Core/obj/Core.pdb", "invalid")
        put(checkout.repo / "Core/bin/Core.pdb", "old" if problem == "stale" else "invalid")
        for name in ("Api", "Suite.Tests"):
            put(checkout.repo / name / "bin/Core.pdb", "old" if problem == "consumer" else "invalid")
    with pytest.raises((graph.InvalidBuild, FileNotFoundError)):
        artifacts.collect(checkout, tmp_path, set(checkout.projects), None, "10.0.102")


def test_stale_copy_is_never_a_proof(checkout, tmp_path):
    emit(tmp_path, checkout, checkout.projects)
    put(checkout.repo / "Suite.Tests/bin/Core.dll", "old")
    with pytest.raises(graph.InvalidBuild, match="stale dependency"):
        artifacts.collect(checkout, tmp_path, set(checkout.projects), None, "10.0.102")


def test_declared_external_module_is_still_part_of_the_artifact_proof(checkout, tmp_path):
    script = put(checkout.repo / "web/config.ts", "2")
    current = plan(checkout.repo)
    emit(tmp_path, current, current.projects)
    receipt = tmp_path / "Core.outputs"
    put(receipt, receipt.read_text() + f"\nD={script}")
    proof, _ = artifacts.collect(current, tmp_path, set(current.projects), None, "10.0.102")
    assert proof.unchanged(current)
    stamp = script.stat()
    put(script, "3")
    os.utime(script, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    changed = plan(checkout.repo)
    assert changed.metadata == current.metadata
    assert not proof.unchanged(changed)


def test_reuse_skips_only_msbuild_and_corruption_rebuilds(checkout, tmp_path):
    previous = cold(checkout, tmp_path / "first")
    lease = Lease(previous=previous)
    sdk = tmp_path / "10.0.102"
    calls = []

    def spawn(argv):
        calls.append(argv)
        folder = Path(argv[2]).parent
        emit(folder, checkout, checkout.projects)
        return dict(ok=True, exit_code=0)

    proof, compiled, dirty = build._build(spawn, "dotnet", sdk, checkout, lease, {})
    assert proof == previous and not compiled and not dirty and not calls
    put(checkout.repo / "Suite.Tests/bin/Core.dll", "wrong")
    info = {}
    proof, compiled, dirty = build._build(spawn, "dotnet", sdk, checkout, lease, info)
    assert len(calls) == 1 and "-target:Rebuild" in calls[0]
    assert info["recovery"] == "artifacts_changed"
    assert proof.unchanged(checkout) and compiled == dirty == set(checkout.projects)


@pytest.mark.parametrize(("code", "timed_out", "error", "attempts"), [
    (1, False, "build_failed", 1),
    (124, True, "timeout", 1),
    (0, False, "unverified_build", 2),
])
def test_failure_is_bounded_and_never_runs_tests(checkout, tmp_path, code, timed_out, error, attempts):
    calls = []

    def spawn(argv):
        calls.append(argv)
        return dict(ok=not code, exit_code=code, timed_out=timed_out)

    with pytest.raises(build.VerificationError) as caught:
        build._build(spawn, "dotnet", tmp_path / "10.0.102", checkout, Lease(), {})
    assert caught.value.error == error and len(calls) == attempts
    assert all(Path(argv[1]).name == "MSBuild.dll" for argv in calls)
