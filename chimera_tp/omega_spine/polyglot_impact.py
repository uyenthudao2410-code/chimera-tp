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


_LINE_END = re.compile(r"[\r\n\u2028\u2029]")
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
            if token == "//":
                end = _LINE_END.search(source, pos)
                if end is None:
                    return
                pos = end.end()
            else:
                stop = source.find("*/", pos)
                if stop < 0:
                    raise ValueError("unterminated comment")
                pos = stop + 2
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
        # A loader used as a value can be rebound anywhere, even in another
        # module. Without binding analysis the only sound choice is all suites.
        if ((recent and recent[-1] == "require" and token != "(")
                or (recent and recent[-1] == "module" and token == "[")
                or token == "createRequire"
                or (token is None and value in {"require", "createRequire"}
                    and recent and recent[-1] == "[")):
            yield ""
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
    if pending is not None or (recent and recent[-1] == "require"):
        yield ""


def _aliases(path, raw, aliases, mains, warnings):
    """Index local package names and literal compilerOptions.paths entries."""
    folder = posixpath.dirname(path)
    if len(raw) > 256 * 1024:
        warnings.add("graph_limit")
        return
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        if posixpath.basename(path).lower() == "package.json":
            name = doc.get("name")
            entries = list(dict.fromkeys(doc[key] for key in ("main", "module", "source") if doc.get(key)))
            if any(not isinstance(item, str) or len(item) > 1024 for item in entries):
                raise ValueError("package entry")
            if doc.get("main"):
                mains[posixpath.normpath(folder)] = posixpath.join(folder, doc["main"])
            if name:
                if not isinstance(name, str) or len(name) > 1024 or len(aliases) + max(1, len(entries)) + 1 > 128:
                    warnings.add("graph_limit")
                    return
                for entry in entries or ["index"]:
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


def _targets(path, spec, known, warnings, aliases, mains):
    if not spec or spec.lower().startswith(("file:", "data:")):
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
    # CommonJS resolves a folder through package.json before index.*.
    # Record both if a decoy index and an explicit entry point coexist.
    for name in tuple(bases):
        main = mains.get(posixpath.normpath(name))
        if main:
            bases.append(main)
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
    repo, files, aliases, mains, config_warnings = items
    warnings.update(config_warnings)
    for name in changed:
        try:
            if (repo / name).stat().st_nlink > 1 or (name.lower().endswith(NODE) and name not in files):
                warnings.add("dynamic_or_alias")
        except FileNotFoundError:
            # Retain the graph edge for a deleted file.
            pass
        except OSError:
            warnings.add("unreadable_paths")
    known = set(files).union(changed)
    callers = defaultdict(set)
    tests = set()
    edges = 0
    for path, imports in files.items():
        if re.search(r"(?:^|/)(?:(?:__tests__|test)/.*|[^/]+[._-](?:test|spec)|test-[^/]+|test)\.[^.]+$",
                     path, re.IGNORECASE):
            tests.add(path)
        for spec in imports:
            for target in _targets(path, spec, known, warnings, aliases, mains):
                callers[target].add(path)
                edges += 1
                if edges > 32000:
                    warnings.add("graph_limit")
                    return tests, {}
    if any(not f.lower().endswith(NODE) for f in changed):
        warnings.add("node_config_changed")
    return tests, reverse_paths(changed, callers)


def _projects(projects, changed, warnings, *, repo, files):
    """Prefer exact graph edges. Unmodelled evaluation widens the entire test set."""
    callers = defaultdict(set)
    owners = defaultdict(set)
    tests = set()
    if any(name.lower().endswith((".props", ".targets")) for name in files):
        warnings.add("project_scope_unknown")
    try:
        if any((parent / name).exists() for parent in repo.parents
               for name in ("Directory.Build.props", "Directory.Build.targets", "Directory.Packages.props")):
            warnings.update(("project_scope_unknown", "test_inventory_unknown"))
    except OSError:
        warnings.update(("project_scope_unknown", "test_inventory_unknown"))

    # Use spelling only as an index. In particular, Linux can have both
    # Core and core, and NTFS can enable case sensitivity per directory.
    folded = defaultdict(list)
    for name in files:
        folded[name.casefold()].append(name)

    def canonical(name):
        if name in files:
            return name
        if (name.startswith(("/", "../")) or ":" in name
                or any(mark in name for mark in ("*", "?", "$", "@(", ";", "%"))):
            return None
        try:
            for candidate in folded.get(name.casefold(), ()):
                if (repo / candidate).samefile(repo / name):
                    return candidate
        except OSError:
            pass
        return None

    for path, (is_test, refs, linked, imported) in projects.items():
        owners[posixpath.dirname(path)].add(path)
        if imported:
            warnings.add("project_scope_unknown")
        for source in linked:
            target = canonical(source)
            if target is None:
                warnings.add("project_scope_unknown")
            else:
                callers[target].add(path)
        if is_test:
            tests.add(path)
        for ref in refs:
            dest = canonical(ref)
            if dest in projects:
                callers[dest].add(path)
            else:
                warnings.add("unresolved_reference")
    for path in changed:
        target = canonical(path)
        if target is None:
            # An absent file could have been a linked input or project.
            warnings.add("project_scope_unknown")
            continue
        if path != target:
            callers[path].add(target)
        try:
            if (repo / target).stat().st_nlink > 1:
                warnings.add("project_scope_unknown")
        except OSError:
            warnings.add("project_scope_unknown")
        if target in projects:
            continue
        folder = posixpath.dirname(target)
        # An SDK's default Compile glob may include a nested project.
        while True:
            callers[target].update(owners.get(folder, ()))
            if not folder:
                break
            folder = posixpath.dirname(folder)
        if not callers[target] or not target.lower().endswith(".cs"):
            warnings.add("project_scope_unknown")
    return tests, reverse_paths(changed, callers)


_TEST_PACKAGES = {
    "microsoft.net.test.sdk", "microsoft.testing.platform", "xunit", "xunit.v3", "xunit.runner.visualstudio",
    "nunit", "nunit3testadapter", "mstest.testadapter", "mstest.testframework", "mstest",
}


def _project(path, source):
    from xml.etree import ElementTree
    root = ElementTree.fromstring(source)
    is_test = bool(re.search(r"(?:^|[./_-])(?:\w*tests?|specs?)\.csproj$", path, re.I))
    sdks = root.get("Sdk", "").lower().split(";")
    is_test |= any(name.strip().split("/")[0] == "mstest.sdk" for name in sdks)
    refs, linked, imports = [], [], []
    imported = unknown = False
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1].lower()
        inc = element.get("Include", "").replace("\\", "/")
        if tag in ("import", "importgroup", "target", "usingtask"):
            imported = True
        if tag == "import":
            imports.append(element.get("Project", "").replace("\\", "/"))
        if tag == "projectreference":
            refs.append(posixpath.normpath(posixpath.join(posixpath.dirname(path), inc)))
        if tag == "compile" and inc:
            linked.append(posixpath.normpath(posixpath.join(posixpath.dirname(path), inc)))
        if tag == "sdk":
            is_test |= element.get("Name", "").lower() == "mstest.sdk"
        if tag in ("istestproject", "istestingplatformapplication"):
            value = (element.text or "").strip().lower()
            is_test |= value == "true"
            unknown |= value not in {"true", "false"}
        if tag == "packagereference":
            is_test |= inc.lower() in _TEST_PACKAGES
            unknown |= any(mark in inc for mark in ("$", "@", "%", ";"))
        if tag == "target" and element.get("Name", "").lower() == "vstest":
            is_test = True
    return is_test, refs, linked, imported, imports, unknown


def _inventory(repo, projects, hashes, warnings):
    """Include test markers supplied by local MSBuild imports.

    Widening the graph alone is insufficient if an import is the only thing
    declaring a project as a suite. Treat conditional declarations as possible
    tests and require actual TRX evidence. Never evaluate an MSBuild expression.
    """
    shared = {path for path in hashes if posixpath.basename(path).lower() in
              {"directory.build.props", "directory.build.targets", "directory.packages.props"}}
    parsed = {}
    budget = 4 << 20

    def visit(name, parents):
        nonlocal budget
        if name in parents or len(parents) >= 16:
            raise ValueError("cyclic or deep import")
        if name in parsed:
            return parsed[name]
        path = repo / name
        if (not name or len(parsed) >= 128 or name.startswith(("/", "../"))
                or any(mark in name for mark in (":", "$", "@", "%", "*", "?", ";"))
                or any(part in _SKIP for part in path.relative_to(repo).parts)
                or path.resolve(strict=True) != path or not path.is_file()):
            raise ValueError("external or dynamic import")
        with path.open("rb") as stream:
            raw = stream.read(min(budget, 1 << 20) + 1)
        if len(raw) > min(budget, 1 << 20):
            raise ValueError("large import")
        budget -= len(raw)
        sha = hashlib.sha256(raw).hexdigest()
        if hashes.setdefault(name, sha) != sha:
            raise ValueError("import changed")
        test, _, _, _, imports, unknown = _project(name, raw)
        if unknown:
            raise ValueError("dynamic test declaration")
        for item in imports:
            child = posixpath.normpath(posixpath.join(posixpath.dirname(name), item))
            test |= visit(child, parents | {name})
        parsed[name] = test
        return test

    result = {}
    for path, (test, refs, linked, imported, imports, unknown) in projects.items():
        if unknown:
            warnings.add("test_inventory_unknown")
        try:
            folder = posixpath.dirname(path)
            names = {posixpath.normpath(posixpath.join(folder, item)) for item in imports}
            names.update(name for name in shared if not posixpath.dirname(name)
                         or path.startswith(posixpath.dirname(name) + "/"))
            for name in sorted(names):
                test |= visit(name, set())
            imported |= bool(names)
        except (OSError, ValueError, RuntimeError, SyntaxError, LookupError):
            warnings.add("test_inventory_unknown")
        result[path] = test, refs, linked, imported
    return result


def impact(repo, changed, *, limit=12, previous_failures=()):
    groups = defaultdict(list)
    for path in changed:
        groups[language(path)].append(path)
    if set(groups) == {"python"}:
        from .python_impact import impact as python_impact
        return python_impact(repo, changed, limit=limit, previous_failures=previous_failures)

    warnings = set()
    hashes, nodes, projects = {}, {}, {}
    aliases, mains, config_warnings = [], {}, set()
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
                _aliases(path, raw, aliases, mains, config_warnings)
            elif path.lower().endswith(".csproj"):
                projects[path] = _project(path, raw)
        except (UnicodeError, SyntaxError, ValueError, LookupError):
            warnings.add("unparsed_source")

    if projects:
        projects = _inventory(repo, projects, hashes, warnings)
    evidence = []
    discovered = 0
    prior = set(previous_failures)
    node_inputs = (repo, nodes, aliases, mains, config_warnings)
    for kind, graph, items in (("node", _node_graph, node_inputs), ("dotnet", _projects, projects)):
        if kind not in groups:
            continue
        issues = set()
        extra = dict(repo=repo, files=hashes) if kind == "dotnet" else {}
        tests, parents = graph(items, groups[kind], issues, **extra)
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
