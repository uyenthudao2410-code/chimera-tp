"""Roslyn replay may change only a proven leaf and its existing consumer copies."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from chimera_tp.omega_spine import dotnet_replay as replay
from chimera_tp.omega_spine import dotnet_symbols as symbols
from chimera_tp.omega_spine.dotnet_graph import InvalidBuild
from chimera_tp.omega_spine.iron_cage import IronCage


def write(path, data=b"original"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def recipe(tmp_path):
    base = tmp_path / "project with spaces"
    library = SimpleNamespace(path=base / "Calc.csproj", sources={base / "A.cs"},
                              dependencies=set(), packages=())
    output = SimpleNamespace(
        target=base / "bin/Calc.dll", intermediate=base / "obj/Calc.dll",
        refint=base / "obj/refint/Calc.dll", generated=[(base / "obj/Generated.cs", "value")],
        supplementary=[base / "refs/ref.dll", base / "options.editorconfig"],
    )
    args = ["/noconfig", "/target:library", "/debug:portable", "/deterministic+", "/nostdlib+",
            "/reference:refs/ref.dll", "/analyzerconfig:options.editorconfig",
            "/out:obj/Calc.dll", "/refout:obj/refint/Calc.dll", "A.cs", "obj/Generated.cs"]
    return library, output, args


def test_emit_only_to_scratch(recipe, tmp_path):
    scratch = tmp_path / "work with spaces"
    bound = replay.bind(*recipe, scratch)
    assert bound == [*recipe[2][1:7], f'/out:"{scratch / "Calc.dll"}"',
                     f'/refout:"{scratch / "refint" / "Calc.dll"}"', *recipe[2][9:],
                     f'/pathmap:"{scratch}={recipe[1].intermediate.parent}"']


@pytest.mark.parametrize("new_arg", [
    "@other.rsp", "/out:obj/Calc.dll", "/out:other.dll", "/refout:obj/other.dll",
    "/doc:obj/foo.xml", "/resource:outside", "/pathmap:temp=src", "/pdb:other.pdb",
    "/analyzer:untracked.dll", "/reference:other.dll", "/additionalfile:unknown",
    "/define:X /out:other.dll", "/target:exe", "/debug:embedded", "Unknown.cs", "A.cs",
    "/langversion:14.0\n/out:other.dll",
])
def test_reject_new_switches_and_unaccounted_files(recipe, tmp_path, new_arg):
    recipe[2].append(new_arg)
    assert replay.bind(*recipe, tmp_path) is None


@pytest.mark.parametrize("position", range(11))
def test_reject_truncated_response(recipe, tmp_path, position):
    recipe[2].pop(position)
    assert replay.bind(*recipe, tmp_path) is None


def test_only_simple_libraries(recipe, tmp_path):
    library, product, args = recipe
    library.packages = ("xunit",)
    assert replay.bind(*recipe, tmp_path) is None
    library.packages = ()
    library.dependencies = {"another"}
    assert replay.bind(*recipe, tmp_path) is None
    library.dependencies = set()
    library.sources.add(tmp_path / "added.cs")
    assert replay.bind(*recipe, tmp_path) is None
    library.sources.remove(tmp_path / "added.cs")
    assert replay.bind(library, product, args, tmp_path / "path,comma") is None


@pytest.fixture
def publication(tmp_path):
    folder = tmp_path / "compilation"
    targets = {}
    for leaf in ("Core.dll", "Core.pdb"):
        write(folder / leaf, b"verified")
        for base in ("obj", "bin", "test/bin"):
            targets[write(tmp_path / base / leaf)] = leaf
    previous = SimpleNamespace(files={path: sha(b"original") for path in targets})
    return folder, previous, targets, {name: sha(b"verified") for name in targets.values()}


@pytest.mark.parametrize("at", [1, 2, 3, 4, 5, 6])
def test_partial_publish_is_rolled_back(publication, at, monkeypatch):
    folder, previous, targets, hashes = publication
    replace = os.replace
    calls = []

    def fail_once(source, dest):
        calls.append(dest)
        if len(calls) == at:
            raise PermissionError("locked")
        return replace(source, dest)

    monkeypatch.setattr(os, "replace", fail_once)
    with pytest.raises(PermissionError):
        replay._publish(None, previous, folder, targets, hashes)
    assert all(path.read_bytes() == b"original" for path in targets)


def test_postcondition_failure_restores_every_consumer(publication, monkeypatch):
    folder, previous, targets, hashes = publication

    def reject(graph, old, changes):
        assert all(path.read_bytes() == b"verified" for path in targets)
        raise InvalidBuild("concurrent dependency mutation")

    monkeypatch.setattr(replay.artifacts, "check_publication", reject)
    with pytest.raises(InvalidBuild):
        replay._publish(None, previous, folder, targets, hashes)
    assert all(path.read_bytes() == b"original" for path in targets)


def test_preexisting_pdb_edit_is_never_overwritten(publication):
    folder, previous, targets, hashes = publication
    pdb = next(p for p in targets if p.suffix == ".pdb")
    pdb.write_bytes(b"changed!")
    with pytest.raises(InvalidBuild):
        replay._publish(None, previous, folder, targets, hashes)
    assert pdb.read_bytes() == b"changed!"
    assert all(p.read_bytes() == b"original" for p in targets if p != pdb)


def test_replacement_after_attestation_is_refused(publication):
    folder, previous, targets, hashes = publication
    write(folder / "Core.dll", b"another!")
    with pytest.raises(InvalidBuild, match="staged copy"):
        replay._publish(None, previous, folder, targets, hashes)
    assert all(path.read_bytes() == b"original" for path in targets)


@pytest.mark.parametrize("data", [b"", b"MZ", b"A" * 63, b"MZ" + b"\xff" * 126, b"BSJB" + bytes(120)])
def test_missing_metadata_does_not_prove_an_assembly(tmp_path, data):
    dll = write(tmp_path / "A.dll", data)
    write(dll.with_suffix(".pdb"), data)
    with pytest.raises(InvalidBuild):
        symbols.attest(tmp_path, None, None, dll)


@pytest.mark.parametrize(("value", "number"), [
    (b"\x7f", 127), (b"\x81\x00", 256), (b"\xc1\x00\x00\x01", 16777217),
])
def test_portable_pdb_compressed_widths(value, number):
    assert symbols._compressed(value, 0) == (number, len(value))


def test_exact_document_path_and_boundaries():
    heap = b"\x00\x03src\x04A.cs\x03/\x01\x05"
    assert symbols._name(heap, 10) == Path("src/A.cs")
    with pytest.raises(InvalidBuild):
        symbols._blob(heap[:-1], 10)
    with pytest.raises(InvalidBuild):
        symbols._compressed(b"\xe0", 0)


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("fault", ["", "absent", "table", "guid", "path", "duplicate", "bad_checksum"])
def test_document_table_requires_every_source_once(wide, fault):
    # Standalone Portable PDB with a Document entry using either 16- or
    # 32-bit metadata heap offsets. No host SDK required.
    path = Path("src/A.cs")
    blobs = b"\x00\x03src\x04A.cs\x03/\x01\x05" + b"\x20" + b"x" * 32
    table = bytearray(24)
    table[6] = 6 if wide else 0
    mask = 1 << (47 if fault == "table" else 48)
    table[8:16] = mask.to_bytes(8, "little")
    rows = 0 if fault == "absent" else 2 if fault == "duplicate" else 1
    table.extend(rows.to_bytes(4, "little"))
    indexes = [10, 2 if fault == "guid" else 1, 1 if fault == "bad_checksum" else 14, 0]
    table.extend(b"".join(value.to_bytes(4 if wide else 2, "little") for value in indexes) * rows)
    expected = {Path("src/B.cs") if fault == "path" else path}
    args = (table, blobs, symbols._SHA256_GUID, expected)
    if fault:
        with pytest.raises(InvalidBuild):
            symbols._documents(*args)
    else:
        assert symbols._documents(*args) == {path: "78" * 32}


@pytest.mark.skipif(os.name != "nt", reason="Windows work-conserving Job Object")
def test_scheduler_keeps_child_containment_without_affinity_or_eco(tmp_path):
    import sys

    cage = IronCage()
    try:
        result = cage.spawn_caged([sys.executable, "-c", "print('verified')"], cwd=tmp_path,
                                  cpu_rate_pct=100, work_conserving=True)
        assert result["ok"] and result["stdout"].strip() == "verified"
        state = result["caged"]
        assert state["job_attached"] and state["priority_applied"] and state["work_conserving"]
        assert not state["affinity_applied"] and not state["eco_qos_applied"]
        assert state["affinity_mask"] is None
    finally:
        cage.close()
