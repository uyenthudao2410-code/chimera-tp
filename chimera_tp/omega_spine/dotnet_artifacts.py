"""Bind compiler receipts, reference assemblies and test-local runtime copies."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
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
    portable: bool


@dataclass(frozen=True)
class Proof:
    inputs: dict[str, str]
    products: dict[str, Product]
    references: dict[str, str]
    binaries: dict[str, str]
    stamp: str
    files: dict[Path, str]
    commands: dict[str, tuple[str, ...]]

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
    require(len(rows) >= 8 and Path(rows[0]) == project.path and rows[1] == version,
            "project or SDK mismatch")
    target, intermediate, refint, reference, assets = map(Path, rows[2:7])
    base = project.path.parent
    obj = base / "obj"
    require(target.is_relative_to(base / "bin") and target.name == project.path.stem + ".dll"
            and all(p.is_relative_to(obj) and p.name == target.name for p in (intermediate, refint, reference))
            and len({intermediate, refint, reference}) == 3 and assets == obj / "project.assets.json",
            "unexpected build output")
    compiled, refs, inputs = {}, set(), set()
    require(rows[7].startswith("P="), "missing debug format")
    portable = rows[7].lower() == "p=portable"
    for row in rows[8:]:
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
    return Product(target, intermediate, refint, reference, tuple(sorted(inputs)), generated, portable), refs


def _measure(graph, products, commands=None):
    hashes = FileHashes()
    references, binaries = {}, {}
    for name, item in products.items():
        binaries[name] = hashes(item.intermediate)
        references[name] = hashes(item.refint)
        require(hashes(item.target) == binaries[name] and hashes(item.reference) == references[name],
                "published assembly differs from compiler output")
        if item.portable:
            require(hashes(item.intermediate.with_suffix(".pdb")) == hashes(item.target.with_suffix(".pdb")),
                    "published PDB differs from compiler output")
        else:
            for path in (item.intermediate, item.target):
                symbols = path.with_suffix(".pdb")
                if symbols.is_file():
                    hashes(symbols)
        for path in item.supplementary:
            hashes(path)
        for path, expected in item.generated:
            require(hashes(path) == expected, "generated source changed")
    for name, project in graph.projects.items():
        output = products[name].target.parent
        for dep in project.dependencies:
            local = output / products[dep].target.name
            require(hashes(local) == binaries[dep], "stale dependency copy")
            symbols = local.with_suffix(".pdb")
            if products[dep].portable:
                require(hashes(symbols) == hashes(products[dep].intermediate.with_suffix(".pdb")),
                        "stale dependency PDB")
            elif symbols.is_file():
                hashes(symbols)
    for test in graph.tests:
        item = products[Path(test).stem]
        hashes(item.target.with_suffix(".deps.json"))
        hashes(item.target.with_suffix(".runtimeconfig.json"))
        # Cover adapter and testhost binaries as well as local project outputs.
        for dll in item.target.parent.glob("*.dll"):
            hashes(dll)
    stamp = digest(sorted((str(path), value) for path, value in hashes.values.items()))
    return Proof(graph.inputs(), products, references, binaries, stamp, hashes.values, commands or {})


def check_publication(graph, previous, changes):
    """Every file outside the verified DLL/PDB fan-out must be byte-identical."""
    proof = _measure(graph, previous.products, previous.commands)
    require(proof.files == {**previous.files, **changes}, "unexpected build output change")
    return proof


def _commands(folder, graph, previous, compiled, digests):
    # A response is optional. Bound the retained data across all eligible
    # libraries, and never inherit arguments after a fresh compilation.
    commands = {}
    budget = 512 << 10
    for name, project in graph.projects.items():
        if project.references or project.packages:
            continue
        if name not in compiled and previous is not None:
            args = previous.commands.get(name, ())
        else:
            path = folder / (name + ".args")
            if name not in digests or path.stat().st_size > budget:
                continue
            require(path.is_file() and not path.is_symlink(), "redirected compiler arguments")
            with path.open("rb") as stream:
                raw = stream.read(budget + 1)
            require(hashlib.sha256(raw).hexdigest() == digests[name], "compiler arguments mismatch")
            args = tuple(raw.decode("utf-8-sig").splitlines())
        size = sum(len(arg.encode("utf-8")) + 1 for arg in args)
        if args and size <= budget:
            commands[name] = args
            budget -= size
    return commands


def _check_symbols(graph, proof, name):
    """Tie small portable MSBuild products to the same source proof as direct Csc."""
    product = proof.products[name]
    dll = product.intermediate
    pdb = dll.with_suffix(".pdb")
    if not product.portable or max(dll.stat().st_size, pdb.stat().st_size) > 4 << 20:
        # Large products stay on the SDK receipt path and cannot be replayed.
        return
    from .dotnet_symbols import attest

    actual = attest(graph.repo, graph.projects[name], product, dll)
    require(actual == {p.name: proof.files[p] for p in (dll, pdb)}, "compiler output changed")


def collect(graph: Graph, folder: Path, dirty, previous, version):
    """Reject absent builds and changed API dependencies that MSBuild skipped."""
    products, refs, compiled, digests = {}, {}, set(), {}
    actual = {p.stem for p in folder.glob("*.outputs")}
    require(actual == set(graph.projects), "missing or unexpected project")
    for name, project in graph.projects.items():
        marker = folder / (name + ".compiled")
        if marker.exists():
            require(list(map(Path, _lines(marker))) == [project.path], "invalid compiler receipt")
            compiled.add(name)
        rows = _lines(folder / (name + ".outputs"))
        if rows and rows[-1].startswith("A="):
            require(name in compiled, "unexpected compiler arguments")
            digests[name] = rows.pop()[2:].lower()
        products[name], refs[name] = _product(project, rows, graph, version)
    require(dirty <= compiled, "compiler skipped changed source")
    proof = _measure(graph, products)
    for name, project in graph.projects.items():
        require(refs[name] == {products[dep].reference for dep in project.dependencies},
                "resolved references differ from build graph")
        if name in compiled:
            _check_symbols(graph, proof, name)
        else:
            require(previous is not None and previous.inputs[name] == project.content
                    and previous.products[name] == products[name]
                    and previous.binaries[name] == proof.binaries[name]
                    and previous.references[name] == proof.references[name], "unverified assembly reuse")
            for dep in project.dependencies:
                if previous.references[dep] != proof.references[dep]:
                    raise InvalidBuild("compiler skipped changed reference")
    return replace(proof, commands=_commands(folder, graph, previous, compiled, digests)), compiled
