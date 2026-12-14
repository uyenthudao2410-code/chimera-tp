"""Bounded reverse dependency walks for Node sources and .NET projects."""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import stat
from collections import defaultdict, deque
from pathlib import Path

NODE = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx")
DOTNET = (".cs", ".csproj", ".sln", ".slnx", ".props", ".targets")
_SKIP = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules",
         "obj", "bin", "TestResults", ".next", "coverage", ".vs"}


def language(path):
    name = posixpath.basename(path).lower()
    if name.endswith(NODE) or name.startswith(("tsconfig", "jsconfig")) or name in (
            "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
        return "node"
    if name.endswith(DOTNET) or name in ("global.json", "nuget.config", "packages.lock.json"):
        return "dotnet"
    if name.endswith(".py"):
        return "python"
    return ""


def _sources(repo, groups, warnings):
    pending = [repo]
    entries = size = count = 0
    try:
        while pending:
            with os.scandir(pending.pop()) as children:
                for child in children:
                    entries += 1
                    if entries > 16000:
                        warnings.add("directory_limit")
                        return
                    if (child.name in _SKIP and (child.name not in {"obj", "bin"} or "dotnet" in groups)
                            and child.is_dir(follow_symlinks=False)):
                        continue
                    info = child.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                        warnings.add("linked_entry")
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(child.path)
                        continue
                    if language(child.name) not in groups or not stat.S_ISREG(info.st_mode):
                        continue
                    count += 1
                    size += info.st_size
                    if count > 2048 or size > 32 * 1024 * 1024 or info.st_size > 4 * 1024 * 1024:
                        warnings.add("scan_limit")
                        return
                    with open(child.path, "rb") as stream:
                        raw = stream.read(info.st_size + 1)
                        end = os.fstat(stream.fileno())
                    if len(raw) != info.st_size or end.st_mtime_ns != info.st_mtime_ns:
                        warnings.add("unstable_read")
                        return
                    yield Path(child.path).relative_to(repo).as_posix(), raw
    except OSError:
        warnings.add("unreadable_paths")


_TOKEN = re.compile(r"""//|/\*|['"\x60]|[\w$]+|[^\s]""")
_TEMPLATE_DELIMITER = re.compile(r"\\[\s\S]|\x60|\$\{")


def _tokens(source):
    """Visit the code inside interpolations, skipping literal text and comments."""
    pos = 0
    # Each entry holds the brace depth of one active template expression.
    # Scan forwards even when literals, object expressions and templates nest.
    expressions = []
    while match := _TOKEN.search(source, pos):
        token = match[0]
        pos = match.end()
        if token in ("//", "/*"):
            end = "\n" if token == "//" else "*/"
            stop = source.find(end, pos)
            if stop < 0:
                return
            pos = stop + len(end)
        elif token == "\x60" or (token == "}" and expressions and expressions[-1] == 0):
            literal = token == "\x60"
            if not literal:
                expressions.pop()
            start = pos
            while delimiter := _TEMPLATE_DELIMITER.search(source, pos):
                pos = delimiter.end()
                if delimiter[0].startswith("\\"):
                    continue
                if delimiter[0] == "\x60":
                    if literal:
                        yield None, source[start:delimiter.start()]
                    else:
                        yield "}", ""
                else:
                    if len(expressions) >= 128:
                        raise ValueError("nested template limit")
                    expressions.append(0)
                    # A computed import specifier requires conservative selection.
                    yield "{", ""
                break
            else:
                raise ValueError("unterminated template")
        elif token in ("'", '"'):
            start = pos
            while pos < len(source):
                ch = source[pos]
                if ch == token:
                    yield None, source[start:pos]
                    pos += 1
                    break
                if ch in "\r\n":
                    break
                pos += 2 if ch == "\\" else 1
        else:
            if expressions:
                if token == "{":
                    expressions[-1] += 1
                elif token == "}":
                    expressions[-1] -= 1
            yield token, ""
    if expressions:
        raise ValueError("unterminated interpolation")


def _imports(source):
    recent = deque(maxlen=3)
    pending = None
    for token, value in _tokens(source):
        if pending is not None:
            # A quoted prefix plus an expression is not a literal specifier.
            yield pending if token in (")", ",") else ""
            pending = None
        call = len(recent) >= 2 and recent[-1] == "(" and recent[-2] in (
            "import", "require", "resolve")
        if call or (token is None and recent and recent[-1] in ("from", "import")):
            spec = value if token is None and "${" not in value and "\\" not in value else ""
            if call:
                pending = spec
            else:
                yield spec
        recent.append(token)
    if pending is not None:
        yield ""


def _aliases(path, raw, aliases, warnings):
    """Index local package names and literal compilerOptions.paths entries."""
    folder = posixpath.dirname(path)
    if len(raw) > 256 * 1024:
        warnings.add("graph_limit")
        return
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        if posixpath.basename(path).lower() == "package.json":
            name = doc.get("name")
            if name:
                entry = doc.get("source") or doc.get("module") or doc.get("main") or "index"
                if len(aliases) >= 127 or len(name) + len(entry) > 1024:
                    warnings.add("graph_limit")
                    return
                aliases.append((name, posixpath.join(folder, entry)))
                aliases.append((name + "/*", posixpath.join(folder, "*")))
                if doc.get("exports"):
                    warnings.add("package_exports")
            return
        if doc.get("extends"):
            warnings.add("extended_config")
        options = doc.get("compilerOptions", {})
        base = posixpath.join(folder, options.get("baseUrl", ""))
        for pattern, destinations in options.get("paths", {}).items():
            if not isinstance(destinations, list):
                raise ValueError("paths")
            for dest in destinations:
                if len(aliases) >= 128 or len(pattern) + len(dest) > 1024 or pattern.count("*") > 1:
                    warnings.add("graph_limit")
                    return
                aliases.append((pattern, posixpath.join(base, dest)))
        if options.get("baseUrl"):
            aliases.append(("*", posixpath.join(base, "*")))
    except (TypeError, AttributeError, ValueError, RecursionError):
        warnings.add("unresolved_config")


def _targets(path, spec, known, warnings, aliases):
    if not spec:
        warnings.add("dynamic_or_alias")
        return
    if spec.startswith("node:"):
        return
    bases = []
    if spec.startswith("."):
        bases.append(posixpath.join(posixpath.dirname(path), spec))
    else:
        for pattern, dest in aliases:
            left, star, right = pattern.partition("*")
            if not star and spec == pattern:
                bases.append(dest)
            elif star and spec.startswith(left) and spec.endswith(right):
                bases.append(dest.replace("*", spec[len(left):len(spec)-len(right)]))
        if not bases and spec.startswith(("@/", "~/", "#", "/")):
            warnings.add("dynamic_or_alias")
    found = set()
    for name in bases:
        base = posixpath.normpath(name)
        stem, ext = posixpath.splitext(base)
        variants = [base, *(base + suffix for suffix in NODE),
                    *(base + "/index" + suffix for suffix in NODE)]
        if ext in (".js", ".mjs", ".cjs", ".jsx"):
            variants.extend(stem + suffix for suffix in NODE)
        found.update(known.intersection(variants))
    if bases and not found:
        warnings.add("unresolved_relative")
    yield from found


def reverse_paths(changed, callers):
    """Shortest witnesses, including indirect dependents in cyclic graphs."""
    parent = dict.fromkeys(sorted(changed))
    pending = deque(parent)
    while pending:
        path = pending.popleft()
        for user in sorted(callers.get(path, ())):
            if user not in parent:
                parent[user] = path
                pending.append(user)
    return parent


def _node_graph(items, changed, warnings):
    files, aliases, config_warnings = items
    warnings.update(config_warnings)
    known = set(files).union(changed)
    callers = defaultdict(set)
    tests = set()
    edges = 0
    for path, imports in files.items():
        if re.search(r"(?:^|/)(?:(?:__tests__|test)/.*|[^/]+[._-](?:test|spec)|test-[^/]+|test)\.[^.]+$",
                     path, re.IGNORECASE):
            tests.add(path)
        for spec in imports:
            for target in _targets(path, spec, known, warnings, aliases):
                callers[target].add(path)
                edges += 1
                if edges > 32000:
                    warnings.add("graph_limit")
                    return tests, {}
    if any(not f.lower().endswith(NODE) for f in changed):
        warnings.add("node_config_changed")
    return tests, reverse_paths(changed, callers)


def _projects(projects, changed, warnings):
    callers = defaultdict(set)
    owners = defaultdict(set)
    tests = set()
    index = {path.casefold(): path for path in projects}
    for path, (is_test, refs, linked) in projects.items():
        owners[posixpath.dirname(path)].add(path)
        for source in linked:
            if any(mark in source for mark in ("*", "?", "$", "@(", ";")):
                warnings.add("project_scope_unknown")
            else:
                callers[source].add(path)
        if is_test:
            tests.add(path)
        for ref in refs:
            dest = index.get(ref.casefold())
            if dest:
                callers[dest].add(path)
            else:
                warnings.add("unresolved_reference")
    for path in changed:
        if path in projects:
            continue
        folder = posixpath.dirname(path)
        while folder and folder not in owners:
            parent = posixpath.dirname(folder)
            if folder == parent:
                break
            folder = parent
        if (folder not in owners and not callers.get(path)) or not path.lower().endswith(".cs"):
            warnings.add("project_scope_unknown")
        callers[path].update(owners.get(folder, ()))
    return tests, reverse_paths(changed, callers)


def _project(path, source):
    from xml.etree import ElementTree
    root = ElementTree.fromstring(source)
    is_test = bool(re.search(r"(?:^|[./_-])(?:\w*tests?|specs?)\.csproj$", path, re.I))
    refs, linked = [], []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        inc = element.get("Include", "").replace("\\", "/")
        if tag == "ProjectReference":
            refs.append(posixpath.normpath(posixpath.join(posixpath.dirname(path), inc)))
        if tag == "Compile" and inc:
            linked.append(posixpath.normpath(posixpath.join(posixpath.dirname(path), inc)))
        if tag == "IsTestProject" and (element.text or "").strip().lower() == "true":
            is_test = True
        if tag == "PackageReference" and inc.lower() in {
                "microsoft.net.test.sdk", "xunit", "xunit.v3", "nunit", "mstest.testframework", "mstest"}:
            is_test = True
    return is_test, refs, linked


def impact(repo, changed, *, limit=12, previous_failures=()):
    groups = defaultdict(list)
    for path in changed:
        groups[language(path)].append(path)
    if set(groups) == {"python"}:
        from .python_impact import impact as python_impact
        return python_impact(repo, changed, limit=limit, previous_failures=previous_failures)

    warnings = set()
    hashes, nodes, projects = {}, {}, {}
    aliases, config_warnings = [], set()
    edges = 0
    if "" in groups:
        warnings.add("unsupported_input")
    for path, raw in _sources(repo, groups.keys() - {"python", ""}, warnings):
        hashes[path] = hashlib.sha256(raw).hexdigest()
        try:
            if path.lower().endswith(NODE):
                imports = []
                for spec in _imports(raw.decode("utf-8-sig")):
                    if len(imports) >= 1024 or len(spec) > 1024:
                        warnings.add("graph_limit")
                        break
                    edges += 1
                    if edges > 32000:
                        warnings.add("graph_limit")
                        break
                    imports.append(spec)
                nodes[path] = imports
            elif (language(path) == "node" and path.lower().endswith(".json")
                  and not path.lower().endswith("package-lock.json")):
                _aliases(path, raw, aliases, config_warnings)
            elif path.lower().endswith(".csproj"):
                projects[path] = _project(path, raw)
        except (UnicodeError, SyntaxError, ValueError):
            warnings.add("unparsed_source")

    evidence = []
    discovered = 0
    prior = set(previous_failures)
    node_inputs = (nodes, aliases, config_warnings)
    for kind, graph, items in (("node", _node_graph, node_inputs), ("dotnet", _projects, projects)):
        if kind not in groups:
            continue
        issues = set()
        tests, parents = graph(items, groups[kind], issues)
        discovered += len(tests)
        if not tests:
            warnings.add("no_" + kind + "_tests")
        if tests.isdisjoint(parents):
            issues.add("no_static_match")
        warnings.update(issues)
        for test in sorted(tests):
            if test not in parents and test not in prior and not issues:
                continue
            chain = [test]
            while parents.get(chain[-1]) is not None:
                chain.append(parents[chain[-1]])
            reason = ("project_reference" if kind == "dotnet" else "imports") if len(chain) > 1 else (
                "changed_test" if test in changed else "prior_failure" if test in prior else "fallback")
            evidence.append(dict(test=test, reason=reason, path=chain[::-1][:8],
                                 hops=len(chain)-1, previously_failed=test in prior))

    if "python" in groups:
        from .python_impact import impact as python_impact
        py = python_impact(repo, groups["python"], limit=24,
                           previous_failures=[p for p in prior if p.endswith(".py")])
        hashes.update(py["context"])
        discovered += py["discovered"]
        warnings.update(py["warnings"])
        evidence.extend(py["evidence"])
        if not py["tests"]:
            warnings.add("no_python_tests")

    evidence.sort(key=lambda row: (not row["previously_failed"], row["reason"] == "fallback",
                                   row["hops"], row["test"]))
    cap = min(24, max(1, int(limit)))
    if len(evidence) > cap:
        warnings.add("test_limit")
    if prior.difference(row["test"] for row in evidence):
        warnings.add("prior_test_missing")
    selected = [row["test"] for row in evidence[:cap]]
    relevant = dict.fromkeys([*changed, *selected, *(p for row in evidence[:cap] for p in row["path"])])
    blockers = warnings - {"no_static_match", "node_config_changed", "project_scope_unknown",
                           "dynamic_or_alias", "unresolved_relative", "unresolved_reference",
                           "extended_config", "unresolved_config", "package_exports"}
    return dict(tests=selected, evidence=evidence[:cap], matched=len(evidence), discovered=discovered,
                scope="static_" + "_".join(sorted(groups)), warnings=sorted(warnings),
                files_scanned=len(hashes), complete=not blockers,
                context={p: hashes.get(p) for p in list(relevant)[:96]},
                source_digest=hashlib.sha256(repr(sorted(hashes.items())).encode()).hexdigest())
