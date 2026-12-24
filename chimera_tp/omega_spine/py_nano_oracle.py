"""Static Python import reachability, independent tests and change priority.

Run only as a CLI. This scanner neither imports the inspected modules nor
executes their tests. Dynamic dispatch and external callers remain unknown.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import tokenize


def _changes(root, days):
    try:
        log = subprocess.run(
            ["git", "--no-pager", "log", "--no-merges", "--no-renames", "--relative",
             f"--since={days} days ago", "--format=", "--name-only", "-z", "--", "chimera_tp"],
            cwd=root, timeout=15, check=True, capture_output=True,
        )
        return Counter(log.stdout.decode("utf-8", "replace").split("\0"))
    except (OSError, subprocess.SubprocessError):
        return None


def _walk(edges, seeds):
    todo = list(seeds)
    seen = set()
    while todo:
        file = todo.pop()
        if file not in seen:
            seen.add(file)
            todo.extend(edges.get(file, ()))
    return seen


def _references(tree, package):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = "." * node.level + (node.module or "")
            try:
                base = importlib.util.resolve_name(name, package)
            except (ValueError, ImportError):
                yield None
                continue
            yield base
            for alias in node.names:
                if alias.name != "*":
                    yield base + "." + alias.name
        elif isinstance(node, ast.Call):
            func = node.func
            if getattr(func, "attr", None) != "import_module" and getattr(func, "id", None) not in {
                "__import__", "import_module"
            }:
                continue
            target = node.args[0] if node.args else None
            value = target.value if isinstance(target, ast.Constant) else None
            if isinstance(value, str) and not value.startswith("."):
                yield value
            else:
                yield None


def scan(root, entries=("chimera_tp.cli", "chimera_tp.__main__"), days=30, limit=25):
    root = Path(root).resolve(strict=True)
    if not 1 <= days <= 90 or not 1 <= limit <= 250 or not entries:
        raise ValueError("provide roots, 1..90 days and 1..250 results")
    files, packages = {}, {}
    for folder in ("chimera_tp", "tests"):
        for target in sorted((root / folder).rglob("*.py")):
            if target.is_symlink() or not target.resolve().is_relative_to(root) or not target.is_file():
                continue
            rel = target.relative_to(root)
            parts = rel.with_suffix("").parts
            is_init = parts[-1] == "__init__"
            name = ".".join(parts[:-1] if is_init else parts)
            files[name] = rel.as_posix()
            packages[name] = ".".join(parts[:-1])

    # The package supplies compatibility aliases for engines moved under legacy/.
    aliases = {}
    legacy = files.get("chimera_tp.legacy")
    if legacy:
        try:
            init = ast.parse((root / legacy).read_bytes())
            for node in init.body:
                if (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "_NAMES"
                        and isinstance(node.value, ast.Call) and node.value.args):
                    for short in ast.literal_eval(node.value.args[0]):
                        canonical = "chimera_tp.legacy." + short
                        if canonical in files:
                            aliases["chimera_tp." + short] = canonical
        except (OSError, SyntaxError, TypeError, ValueError):
            pass
    edges, reverse = defaultdict(set), defaultdict(set)
    dynamic, invalid, facts = [], [], {}
    for name, file in files.items():
        target = root / file
        try:
            data = target.read_bytes()
            tree = ast.parse(data, filename=file)
            with tokenize.open(target) as handle:
                lexical = sum(1 for t in tokenize.generate_tokens(handle.readline)
                              if t.type not in {tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT,
                                                tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT})
        except (SyntaxError, UnicodeError, OSError, tokenize.TokenError, RecursionError) as exc:
            invalid.append({"file": file, "error": type(exc).__name__})
            continue
        facts[file] = dict(file=file, bytes=len(data), sha256=sha256(data).hexdigest(), tokens=lexical)
        refs = set(_references(tree, packages[name]))
        if None in refs:
            dynamic.append(file)
            refs.remove(None)
        refs.add(packages[name])
        for ref in refs:
            ref = aliases.get(ref, ref)
            while ref:
                if ref in files and files[ref] != file:
                    edges[file].add(files[ref])
                    reverse[files[ref]].add(file)
                ref = ref.rpartition(".")[0]

    missing = sorted(set(entries) - files.keys())
    production = _walk(edges, (files[name] for name in entries if name in files))
    lazy = {files[name] for name in aliases.values()}
    tests = {f for f in files.values() if f.startswith("tests/") and
             (Path(f).name.startswith("test_") or f.endswith("_test.py"))}
    tested = _walk(edges, tests)
    history = _changes(root, days)
    rows = []
    for file, item in facts.items():
        if not file.startswith("chimera_tp/"):
            continue
        group = "production" if file in production else (
            "test_only" if file in tested and not missing else "unresolved"
        )
        count = history[file] if history is not None else None
        rows.append(dict(**item, changes=count, group=group, legacy_alias=file in lazy,
                         direct_tests=sorted(reverse[file] & tests),
                         affected_tests=len(_walk(reverse, [file]) & tests)))
    rows.sort(key=lambda row: row["file"])
    return {
        "schema": 1, "review_only": True, "entries": list(entries), "missing": missing,
        "days": days, "history": "git_non_merge" if history is not None else "unavailable",
        "unparsed": invalid, "dynamic_files": sorted(dynamic), "sources": len(rows), "tests": len(tests),
        "counts": dict(Counter(r["group"] for r in rows)), "source_bytes": sum(r["bytes"] for r in rows),
        "priority_basis": "Python lexical tokens * (1 + non-merge changed commits), not reads",
        "top": [r["file"] for r in sorted(
            rows, key=lambda r: -r["tokens"] * (1 + (r["changes"] or 0))
        )[:limit]], "modules": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--entry", action="append")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = scan(args.root, entries=args.entry or ["chimera_tp.cli", "chimera_tp.__main__"], days=args.days)
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k != "modules"} if args.output else report))
