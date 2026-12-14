"""Bind compiler receipts, reference assemblies and test-local runtime copies."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as xml

from .dotnet_graph import FileHashes, Graph, InvalidBuild, digest, require


def prepare(graph: Graph, folder: Path, dirty):
    solution = xml.Element("Solution")
    for test in graph.tests:
        xml.SubElement(solution, "Project", Path=(graph.repo / test).as_posix())
    xml.ElementTree(solution).write(folder / "Selected.slnx", encoding="utf-8")
    for name in dirty:
        (folder / (name + ".dirty")).touch(exist_ok=False)


@dataclass(frozen=True)
class Product:
    target: Path
    intermediate: Path
    refint: Path
    reference: Path
    supplementary: tuple[Path, ...]
    generated: tuple[tuple[Path, str], ...]


@dataclass(frozen=True)
class Proof:
    inputs: dict[str, str]
    products: dict[str, Product]
    references: dict[str, str]
    binaries: dict[str, str]
    stamp: str

    def assemblies(self, graph):
        return {path: self.products[Path(path).stem].target for path in graph.tests}

    def unchanged(self, graph):
        try:
            return _measure(graph, self.products).stamp == self.stamp
        except (OSError, ValueError, RuntimeError):
            return False


def _lines(path):
    require(not path.is_symlink() and path.stat().st_size <= 1 << 20, "invalid build receipt")
    return [line.strip() for line in path.read_text("utf-8-sig").splitlines() if line.strip()]


def _product(project, rows, graph, version):
    require(len(rows) >= 7 and Path(rows[0]) == project.path and rows[1] == version,
            "project or SDK mismatch")
    target, intermediate, refint, reference, assets = map(Path, rows[2:7])
    base = project.path.parent
    obj = base / "obj"
    require(target.is_relative_to(base / "bin") and target.name == project.path.stem + ".dll"
            and all(p.is_relative_to(obj) and p.name == target.name for p in (intermediate, refint, reference))
            and len({intermediate, refint, reference}) == 3 and assets == obj / "project.assets.json",
            "unexpected build output")
    compiled, refs, inputs = {}, set(), set()
    for row in rows[7:]:
        if row.startswith("C="):
            value, separator, raw_path = row[2:].partition("|")
            path = Path(raw_path)
            require(separator and len(value) == 64 and path not in compiled, "invalid source digest")
            compiled[path] = value.lower()
        else:
            require(row.startswith(("R=", "D=")), "unknown build item")
            (refs if row.startswith("R=") else inputs).add(Path(row[2:]))
    require(project.sources <= compiled.keys(), "missing compiler input")
    actual = digest(sorted((p.relative_to(graph.repo).as_posix(), compiled[p]) for p in project.sources))
    require(project.content == actual, "compiler source digest mismatch")
    extras = compiled.keys() - project.sources
    # Standard SDK-generated files live in obj. Test.Sdk also includes one
    # Program.cs from the restored package. No arbitrary linked source here.
    require(all(path.is_relative_to(obj) or
                (path.name == "Microsoft.NET.Test.Sdk.Program.cs" and not path.is_relative_to(graph.repo))
                for path in extras), "unexpected compiler input")
    generated = tuple(sorted((path, compiled[path]) for path in extras))
    return Product(target, intermediate, refint, reference, tuple(sorted(inputs)), generated), refs


def _measure(graph, products):
    hashes = FileHashes()
    references, binaries = {}, {}
    for name, item in products.items():
        binaries[name] = hashes(item.intermediate)
        references[name] = hashes(item.refint)
        require(hashes(item.target) == binaries[name] and hashes(item.reference) == references[name],
                "published assembly differs from compiler output")
        for path in item.supplementary:
            hashes(path)
        for path, expected in item.generated:
            require(hashes(path) == expected, "generated source changed")
    for name, project in graph.projects.items():
        output = products[name].target.parent
        for dep in project.dependencies:
            require(hashes(output / products[dep].target.name) == binaries[dep], "stale dependency copy")
    for test in graph.tests:
        item = products[Path(test).stem]
        hashes(item.target.with_suffix(".deps.json"))
        hashes(item.target.with_suffix(".runtimeconfig.json"))
        # Cover adapter and testhost binaries as well as local project outputs.
        for dll in item.target.parent.glob("*.dll"):
            hashes(dll)
    stamp = digest(sorted((str(path), value) for path, value in hashes.values.items()))
    return Proof(graph.inputs(), products, references, binaries, stamp)


def collect(graph: Graph, folder: Path, dirty, previous, version):
    """Reject absent builds and changed API dependencies that MSBuild skipped."""
    products, refs, compiled = {}, {}, set()
    actual = {p.stem for p in folder.glob("*.outputs")}
    require(actual == set(graph.projects), "missing or unexpected project")
    for name, project in graph.projects.items():
        marker = folder / (name + ".compiled")
        if marker.exists():
            require(list(map(Path, _lines(marker))) == [project.path], "invalid compiler receipt")
            compiled.add(name)
        rows = _lines(folder / (name + ".outputs"))
        products[name], refs[name] = _product(project, rows, graph, version)
    require(dirty <= compiled, "compiler skipped changed source")
    proof = _measure(graph, products)
    for name, project in graph.projects.items():
        require(refs[name] == {products[dep].reference for dep in project.dependencies},
                "resolved references differ from build graph")
        if name not in compiled:
            require(previous is not None and previous.inputs[name] == project.content
                    and previous.products[name] == products[name]
                    and previous.binaries[name] == proof.binaries[name]
                    and previous.references[name] == proof.references[name], "unverified assembly reuse")
            for dep in project.dependencies:
                if previous.references[dep] != proof.references[dep]:
                    raise InvalidBuild("compiler skipped changed reference")
    return proof, compiled
