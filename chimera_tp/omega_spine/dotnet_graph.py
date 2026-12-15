"""Bounded, content-keyed C# projects for the SDK/VSTest verification path.

The impact walk chooses suites. This graph has a different job: account for
every compiler input and project reference used to produce those suites.
Unsupported MSBuild evaluation stays on the normal full-build path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as xml


class Unsupported(ValueError):
    """Use the original project runner before any optimized build is started."""


class RestoreRequired(ValueError):
    """NuGet assets do not describe the selected projects."""


class InvalidBuild(ValueError):
    """The build cannot attest its inputs or outputs. Do not execute its DLLs."""


def digest(rows):
    return hashlib.sha256(json.dumps(rows, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _eligible(condition):
    if not condition:
        raise Unsupported("requires standard SDK evaluation")


def require(condition, message):
    if not condition:
        raise InvalidBuild(message)


if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    _final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    _final_path.restype = wintypes.DWORD


def _check_path(path: Path, stream):
    if os.name != "nt":
        require(path.resolve(strict=True) == path, "redirected artifact")
        return
    # Check the actual handle we hash, including junctions in parent folders.
    # Reopening the same pathname with Path.resolve() both races the open and
    # performs two extra path lookups per file on Windows.
    buffer = ctypes.create_unicode_buffer(len(str(path)) + 16)
    size = _final_path(msvcrt.get_osfhandle(stream.fileno()), buffer, len(buffer), 0)
    require(0 < size < len(buffer), "unknown artifact path")
    actual = buffer.value
    if actual.startswith("\\\\?\\UNC\\"):
        actual = "\\\\" + actual[8:]
    elif actual.startswith("\\\\?\\"):
        actual = actual[4:]
    require(actual == str(path) or Path(actual) == path, "redirected artifact")


def _hash_one(path: Path, max_bytes: int):
    require(path.is_absolute(), "redirected artifact")
    # The Windows CRT handle denies delete/replace until close. Get both
    # measurements on that very handle, avoiding an extra lookup (and
    # its path/open race). POSIX still needs an identity check by name.
    with path.open("rb", buffering=0) as stream:
        fd = stream.fileno()
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_size <= max_bytes, "artifact limit")
        _check_path(path, stream)
        h = hashlib.sha256()
        remaining = info.st_size
        while chunk := stream.read(131072):
            remaining -= len(chunk)
            require(remaining >= 0, "artifact grew during read")
            h.update(chunk)
        require(remaining == 0, "short artifact read")
        after = os.fstat(fd)
        require((info.st_size, info.st_mtime_ns, info.st_ino) ==
                (after.st_size, after.st_mtime_ns, after.st_ino), "artifact changed during read")
        if os.name != "nt":
            require(os.path.samestat(after, path.stat()), "artifact replaced during read")
    return h.hexdigest(), info.st_size


class FileHashes:
    """One bounded pass over real files, including generated and restore inputs."""

    def __init__(self):
        self.values = {}
        self.remaining = 256 << 20

    def __call__(self, path: Path):
        value = self.values.get(path)
        if value is not None:
            return value
        require(len(self.values) < 4096, "artifact limit")
        digest_hex, size = _hash_one(path, self.remaining)
        self.remaining -= size
        self.values[path] = digest_hex
        return digest_hex

    def prefetch(self, paths):
        """Hash a bounded batch of real files concurrently without weakening checks."""
        unique = [path for path in dict.fromkeys(paths) if path not in self.values]
        if not unique:
            return
        require(len(self.values) + len(unique) <= 4096, "artifact limit")
        workers = min(4, os.cpu_count() or 1, len(unique))
        if len(unique) < 4 or workers <= 1 or os.environ.get("CHIMERA_DOTNET_PARALLEL_HASH") == "0":
            for path in unique:
                self(path)
            return
        from concurrent.futures import ThreadPoolExecutor

        budget = self.remaining
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sdk-file-hash") as pool:
            futures = [pool.submit(_hash_one, path, budget) for path in unique]
            results = [(path, future.result()) for path, future in zip(unique, futures)]
        total_size = sum(size for _, (_, size) in results)
        require(total_size <= self.remaining, "artifact limit")
        self.remaining -= total_size
        for path, (digest_hex, _) in results:
            self.values[path] = digest_hex


@dataclass(frozen=True)
class Project:
    path: Path
    dependencies: frozenset[str]
    sources: frozenset[Path]
    content: str
    references: frozenset[Path]
    packages: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Graph:
    repo: Path
    projects: dict[str, Project]
    tests: tuple[str, ...]
    framework: str
    metadata: str

    def dirty(self, previous):
        return {name for name, project in self.projects.items()
                if previous is None or previous.get(name) != project.content}

    def inputs(self):
        return {name: project.content for name, project in self.projects.items()}


_PROPERTIES = {
    "TargetFramework", "IsTestProject", "Nullable", "LangVersion", "RootNamespace", "ImplicitUsings",
    "IsPackable", "TreatWarningsAsErrors", "AllowUnsafeBlocks", "DefineConstants", "NoWarn",
    "WarningsAsErrors", "CheckForOverflowUnderflow", "GenerateDocumentationFile", "AnalysisLevel",
}
_PACKAGES = {
    "microsoft.net.test.sdk", "xunit", "xunit.runner.visualstudio", "nunit", "nunit3testadapter",
    "mstest.testadapter", "mstest.testframework", "coverlet.collector",
}


def _evaluate(path, files, is_test):
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == files[path], "changed project")
    root = xml.fromstring(raw)
    _eligible(root.tag == "Project" and root.attrib == {"Sdk": "Microsoft.NET.Sdk"})
    refs, links, packages = [], [], {}
    framework = None
    for group in root:
        _eligible(group.tag in ("PropertyGroup", "ItemGroup") and not group.attrib)
        for node in group:
            if group.tag == "PropertyGroup":
                _eligible(node.tag in _PROPERTIES and not node.attrib and not len(node)
                          and "$(" not in (node.text or ""))
                if node.tag == "TargetFramework":
                    _eligible(not framework)
                    framework = (node.text or "").strip()
                continue
            inc = node.get("Include", "")
            _eligible(inc and not any(mark in inc for mark in ("*", "?", "$", "@", ";", "%")))
            if node.tag == "PackageReference":
                _eligible(inc.lower() in _PACKAGES and node.get("Version")
                          and set(node.attrib) <= {"Include", "Version", "PrivateAssets", "IncludeAssets"}
                          and all(x.tag in ("PrivateAssets", "IncludeAssets") for x in node))
                version = node.get("Version")
                _eligible(inc.lower() not in packages and re.fullmatch(r"\d+\.\d+\.\d+", version))
                packages[inc.lower()] = version
                continue
            _eligible(not len(node))
            target = (path.parent / inc.replace("\\", "/")).resolve()
            _eligible(target in files)
            if node.tag == "ProjectReference":
                _eligible(set(node.attrib) == {"Include"} and target.suffix.lower() == ".csproj")
                refs.append(target)
            else:
                _eligible(node.tag == "Compile" and set(node.attrib) <= {"Include", "Link"}
                          and target.suffix.lower() == ".cs")
                links.append(target)
    _eligible(framework and re.fullmatch(r"net(?:[6-9]|[1-9]\d)\.0", framework))
    _eligible(("microsoft.net.test.sdk" in packages) == is_test)
    return framework, refs, links, tuple(sorted(packages.items()))


def discover(repo: Path, tests, manifest: dict[str, str]):
    """Read only selected project XML. Reuse SHA-256 from the bounded input scan."""
    _eligible(tests and len(tests) <= 24 and not any(c in str(repo) for c in ";%$*?"))
    _eligible(not any(key.lower() in {"customaftermicrosoftcommontargets",
                                      "custombeforemicrosoftcommontargets", "msbuildsdkspath",
                                      "vstesttestcasefilter", "runsettingsfilepath",
                                      "vstestsettingfile", "vstestsettings", "vstesttestrunparameters"}
                      for key in os.environ))
    files = {repo / name: value for name, value in manifest.items()}
    _eligible(len(files) == len(manifest) and not any(
        p.suffix.lower() in {".props", ".targets", ".runsettings", ".rsp", ".resx"}
        or p.name.lower() in {"directory.build.rsp", "directory.packages.props"} for p in files))
    for parent in repo.parents:
        _eligible(not any((parent / name).exists() for name in
                          ("Directory.Build.props", "Directory.Build.targets", "Directory.Packages.props",
                           "Directory.Build.rsp", "global.json")))
    global_json = repo / "global.json"
    if global_json in files:
        try:
            config = json.loads(global_json.read_text("utf-8-sig"))
        except ValueError as exc:
            raise Unsupported("nonstandard SDK selection") from exc
        _eligible(isinstance(config, dict) and set(config) <= {"sdk", "msbuild-sdks"})
    selected = {repo / test for test in tests}
    projects, visiting, names, frameworks = {}, set(), {}, set()
    cs = {p for p in files if p.suffix.lower() == ".cs"}

    def visit(path):
        name = path.stem
        key = name.casefold()
        _eligible(path in files and path not in visiting and re.fullmatch(r"[\w.-]+", name))
        _eligible(names.setdefault(key, path) == path and len(names) <= 64)
        if name in projects:
            return name
        visiting.add(path)
        framework, refs, links, packages = _evaluate(path, files, path in selected)
        frameworks.add(framework)
        _eligible(len(frameworks) == 1)
        deps = set()
        for ref in refs:
            dep = visit(ref)
            deps.add(dep)
            deps.update(projects[dep].dependencies)
        sources = {p for p in cs if path.parent in p.parents} | set(links)
        fingerprint = digest(sorted((p.relative_to(repo).as_posix(), files[p]) for p in sources))
        projects[name] = Project(path, frozenset(deps), frozenset(sources), fingerprint,
                                 frozenset(refs), packages)
        visiting.remove(path)
        return name

    for test in sorted(selected):
        visit(test)
    # One standard output tree per project. Never redirect build artifacts
    # through a linked bin/obj directory excluded by the workspace snapshot.
    parents = [project.path.parent for project in projects.values()]
    _eligible(len(set(parents)) == len(parents))
    for folder in parents:
        _eligible(not any(parent in folder.parents for parent in parents))
        for leaf in ("bin", "obj"):
            path = folder / leaf
            require(path.resolve() == path, "redirected output tree")
    # The workspace transaction still hashes every byte, including JavaScript
    # and TypeScript. An edit outside *all* selected SDK project trees cannot
    # change Csc inputs in the supported project subset. Keep path membership
    # in the build key, and still hash any MSBuild-declared supplementary input
    # in the product proof. Any additions, moves or config edits remain cold.
    roots = set(parents)
    metadata_rows = []
    for name in sorted(manifest):
        if name.lower().endswith(".cs"):
            continue
        value = manifest[name]
        if name.lower().endswith((".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")):
            if roots.isdisjoint((repo / name).parents):
                value = None
        metadata_rows.append((name, value))
    metadata = digest(metadata_rows)
    return Graph(repo, projects, tuple(sorted(tests)), frameworks.pop(), metadata)


def single_sdk(repo: Path, exe: str):
    """Allow a proven SDK to skip a repeat CLI probe only for one local SDK.

    A global.json anywhere above the working directory may change the search
    paths or roll-forward policy. Treat unreadable or unusual layouts as
    ambiguous and leave selection to the host.
    """
    try:
        driver = Path(exe)
        if driver.name.lower() != "dotnet.exe" or driver.resolve(strict=True) != driver:
            return None
        for folder in (repo, *repo.parents):
            try:
                (folder / "global.json").lstat()
                return None
            except FileNotFoundError:
                pass
        root = driver.parent
        sdk, = (root / "sdk").iterdir()
        if sdk.resolve(strict=True) != sdk or not re.fullmatch(r"\d+\.\d+\.\d+", sdk.name):
            return None
        host = root / "host" / "fxr"
        resolver = []
        for version in host.iterdir():
            if len(resolver) >= 16 or not re.fullmatch(r"\d+\.\d+\.\d+", version.name):
                return None
            resolver.append(version / "hostfxr.dll")
        if not resolver:
            return None
        files = (sdk / "dotnet.dll", sdk / "dotnet.deps.json", sdk / "dotnet.runtimeconfig.json",
                 *sorted(resolver))
        if all(p.is_file() for p in files):
            return sdk.name, files
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def toolchain(exe: str, version: str):
    """Resolve the SDK selected in this checkout, even with a pinned global.json."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    _eligible(match and tuple(map(int, match.groups())) >= (9, 0, 200))
    sdk = Path(exe).resolve().parent / "sdk" / version
    compiler = sdk / "Roslyn" / "bincore" / "VBCSCompiler.exe"
    _eligible(compiler.is_file() and (sdk / "MSBuild.dll").is_file()
              and (sdk / "vstest.console.dll").is_file())
    return compiler


def _restore_assets(project, framework):
    """Changing project references or packages requires a matching restore."""
    assets = project.path.parent / "obj" / "project.assets.json"
    try:
        if assets.stat().st_size > 4 << 20 or assets.resolve() != assets:
            raise ValueError("invalid restore manifest")
        raw = assets.read_bytes()
        data = json.loads(raw)
        restore = data["project"]["restore"]
        refs = restore["frameworks"][framework].get("projectReferences", {})
        actual = {Path(ref["projectPath"]) for ref in refs.values()}
        deps = data["project"]["frameworks"][framework].get("dependencies", {})
        versions = {name.lower(): value["version"] for name, value in deps.items()}
        expected = {name: f"[{version}, )" for name, version in project.packages}
        if Path(restore["projectPath"]) != project.path or actual != project.references or versions != expected:
            raise ValueError("restore does not match project")
        return hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError) as exc:
        raise RestoreRequired(f"Run dotnet restore for {project.path.name}") from exc


@dataclass(frozen=True)
class BuildIdentity:
    """A process can be compatible even when none of its products are."""

    worker: str
    products: str
    tests: tuple[str, ...]
    workspace: str = ""


def configuration(graph, exe, compiler, env):
    """Keep the workspace and toolchain boundary independent of the suite subset."""
    sdk = compiler.parents[2]
    paths = [Path(exe).resolve(), Path(__file__).with_name("dotnet_receipt.targets"),
             compiler, compiler.with_suffix(".dll"), sdk / "MSBuild.dll", sdk / "Microsoft.Build.dll",
             compiler.parent / "csc.dll", compiler.parent / "csc.runtimeconfig.json",
             sdk / "vstest.console.dll",
             sdk / "Roslyn" / "Microsoft.CSharp.Core.targets", sdk / "Microsoft.Common.CurrentVersion.targets",
             compiler.parent / "Microsoft.CodeAnalysis.dll", compiler.parent / "Microsoft.CodeAnalysis.CSharp.dll"]
    single = single_sdk(graph.repo, exe)
    if single is not None:
        paths.extend(single[1])
    hashes = FileHashes()
    hashes.prefetch(paths)
    worker = digest(["roslyn-worker-v1", env, str(graph.repo), graph.metadata,
                     single[0] if single else None, [(str(p), hashes(p)) for p in paths]])
    restore = {}
    generated = []
    for name, project in graph.projects.items():
        obj = project.path.parent / "obj"
        restore[name] = _restore_assets(project, graph.framework)
        generated.extend([obj / (project.path.name + ".nuget.g.props"),
                          obj / (project.path.name + ".nuget.g.targets")])
    sorted_generated = sorted(generated)
    hashes.prefetch(sorted_generated)
    products = digest(["sdk-graph-v5", worker, graph.tests, restore,
                       [(str(p), hashes(p)) for p in sorted_generated]])
    return BuildIdentity(worker, products, graph.tests, str(graph.repo))
