"""Conservative local Python test selection with explainable import paths.

This is a prioritizer, never a proof that an unselected test cannot fail.
Only compact import facts are retained. A full input receipt is still required
to reuse a verification result.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
import threading
from collections import OrderedDict, defaultdict, deque
from pathlib import Path

_SKIP = {".git", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache",
         ".tox", ".nox", "node_modules", "build", "dist", "target", ".eggs"}
# A line of prose beginning with 'from' is not an import. Accept
# backslash continuations, including before the import keyword.
_START = re.compile(
    rb"(?m)^[ \t]*(?:from(?=[ \t.])(?=[^\r\n]*(?:\bimport\b|\\[ \t]*\r?$))|import[ \t]+)"
)
_CONTINUATION = re.compile(rb"\\[ \t]*\r?$")
_MAX_FILES = 2048
_MAX_BYTES = 32 * 1024 * 1024
_FACTS = OrderedDict()
_LOCK = threading.Lock()
# Approximate weight for compact tuples, names and metadata. Bound both
# large import hubs and many small revisions in a long-lived daemon.
_MAX_WEIGHT = 4 * 1024 * 1024
_weight = 0


def _imports(data: bytes, sha: str):
    global _weight
    with _LOCK:
        hit = _FACTS.get(sha)
        if hit is not None:
            _FACTS.move_to_end(sha)
            return hit, True

    facts = set()
    incomplete = False
    # Parse only import statements. Parsing a whole source file in the
    # daemon can consume tens of MiB for one large class.
    for match in _START.finditer(data):
        start = match.start()
        end = data.find(b"\n", start)
        if end < 0:
            end = len(data)
        while end - start <= 8192:
            chunk = data[start:end].strip()
            if not (_CONTINUATION.search(chunk) or chunk.count(b"(") > chunk.count(b")")):
                break
            if end >= len(data):
                break
            end = data.find(b"\n", end + 1)
            if end < 0:
                end = len(data)
        if end - start > 8192 or len(facts) > 256:
            incomplete = True
            break
        try:
            statements = ast.parse(chunk).body
        except (SyntaxError, ValueError, RecursionError):
            incomplete = True
            continue
        for statement in statements:
            if isinstance(statement, ast.Import):
                facts.update((0, alias.name, "") for alias in statement.names)
            elif isinstance(statement, ast.ImportFrom):
                facts.update((statement.level, statement.module or "", alias.name)
                             for alias in statement.names)
    if len(facts) > 256:
        incomplete = True
    compact = tuple(sorted(facts)[:256])
    weight = 256 + sum(192 + 4 * (len(mod) + len(member)) for _, mod, member in compact)
    result = (compact, incomplete, weight)
    with _LOCK:
        if sha not in _FACTS and weight <= _MAX_WEIGHT:
            _FACTS[sha] = result
            _weight += weight
            while len(_FACTS) > 768 or _weight > _MAX_WEIGHT:
                _, evicted = _FACTS.popitem(last=False)
                _weight -= evicted[2]
    return result, False


def _modules(path: str):
    module = path[:-3].replace("/", ".")
    if module.endswith(".__init__"):
        module = module[:-9]
    yield module
    if module.startswith("src."):
        yield module[4:]


def _targets(path: str, facts, modules):
    parents = path.split("/")[:-1]
    for level, module, member in facts:
        if level and level > len(parents):
            continue
        prefix = parents[:len(parents) + 1 - level] if level else []
        name = ".".join(prefix + ([module] if module else []))
        for key in (name, f"{name}.{member}" if member and member != "*" else ""):
            if key:
                yield from modules.get(key, ())


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (not path.startswith(("scripts/", "examples/", "benchmarks/"))
            and (name.startswith("test_") or name.endswith("_test.py")))


def _workspace(root: Path):
    seen = size = count = hits = weight = 0
    hashes, facts, warnings = {}, {}, set()
    queue = [(str(root), "")]
    while queue:
        folder, prefix = queue.pop()
        try:
            with os.scandir(folder) as children:
                for entry in children:
                    count += 1
                    if count > 16000:
                        warnings.add("directory_limit")
                        return hashes, facts, hits, warnings
                    if entry.is_symlink() or (os.name == "nt" and
                            entry.stat(follow_symlinks=False).st_file_attributes & 0x400):
                        warnings.add("linked_entry")
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in _SKIP and not entry.name.startswith("."):
                            queue.append((entry.path, prefix + entry.name + "/"))
                        continue
                    if not entry.name.endswith(".py") or not entry.is_file(follow_symlinks=False):
                        continue
                    seen += 1
                    file_size = entry.stat(follow_symlinks=False).st_size
                    if seen > _MAX_FILES or size + file_size > _MAX_BYTES:
                        warnings.add("scan_limit")
                        return hashes, facts, hits, warnings
                    if file_size > 1024 * 1024:
                        warnings.add("large_source")
                        continue
                    rel = prefix + entry.name
                    with open(entry.path, "rb") as src:
                        content = src.read(file_size + 1)
                    size += len(content)
                    if len(content) != file_size:
                        warnings.add("unstable_read")
                        continue
                    sha = hashlib.sha256(content).hexdigest()
                    hashes[rel] = sha
                    (facts[rel], partial, cost), hit = _imports(content, sha)
                    weight += cost
                    if weight > _MAX_WEIGHT:
                        warnings.add("graph_limit")
                        return hashes, facts, hits, warnings
                    hits += hit
                    if partial:
                        warnings.add("unparsed_imports")
        except OSError:
            warnings.add("unreadable_paths")
    return hashes, facts, hits, warnings


def impact(repo: Path, changed: list[str], *, limit: int = 12, previous_failures=()) -> dict:
    """Find tests in reverse import order, including relative imports and cycles."""
    root = repo.resolve()
    hashes, facts, hits, warnings = _workspace(root)
    modules = defaultdict(list)
    for rel in set(hashes).union(changed):
        if rel.endswith(".py"):
            for name in _modules(rel):
                modules[name].append(rel)
    callers = defaultdict(set)
    for rel, imports in facts.items():
        for dep in _targets(rel, imports, modules):
            if dep != rel:
                callers[dep].add(rel)

    # One shortest explanation per impacted file, even in a cycle.
    parent = dict.fromkeys(sorted(set(changed)))
    queue = deque(parent)
    while queue:
        path = queue.popleft()
        for caller in sorted(callers.get(path, ())):
            if caller not in parent:
                parent[caller] = path
                queue.append(caller)

    names = {name for path in changed for name in (
        f"test_{Path(path).stem}.py", f"{Path(path).stem}_test.py")}
    failed = set(previous_failures)
    tests = sorted(path for path in hashes if _is_test(path))
    reasons = {}
    for test in tests:
        if test in parent:
            chain = [test]
            while parent[chain[-1]] is not None:
                chain.append(parent[chain[-1]])
            reasons[test] = ("imports" if len(chain) > 1 else "changed_test", chain[::-1])
        elif test.rsplit("/", 1)[-1] in names:
            reasons[test] = ("filename", [test])
        elif test in failed:
            reasons[test] = ("prior_failure", [test])
    if failed.difference(tests):
        warnings.add("prior_test_missing")
    if not reasons:
        warnings.add("no_static_match")
        reasons = {path: ("fallback", [path]) for path in tests}

    # A shared dispatcher can add hundreds of short paths. Never let
    # alphabetical order there displace a project's own regression test.
    order = sorted(reasons, key=lambda test: (
        test not in failed, reasons[test][0] != "changed_test",
        test.rsplit("/", 1)[-1] not in names, len(reasons[test][1]), test,
    ))
    cap = min(24, max(1, int(limit)))
    selected = order[:cap]
    if len(order) > cap:
        warnings.add("test_limit")
    evidence = []
    relevant = set(changed)
    for test in selected:
        reason, chain = reasons[test]
        relevant.update(chain)
        evidence.append(dict(test=test, reason=reason, path=chain[:8], hops=len(chain) - 1,
                             previously_failed=test in failed))
    context = dict.fromkeys([*changed, *selected, *sorted(relevant)])
    return dict(
        tests=selected, evidence=evidence, matched=len(order), discovered=len(tests),
        scope="static_python", warnings=sorted(warnings), files_scanned=len(hashes),
        reused_imports=hits, reparsed=len(hashes) - hits,
        context={path: hashes.get(path) for path in list(context)[:96]},
    )
