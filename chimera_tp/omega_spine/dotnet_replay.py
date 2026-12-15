"""Replay one attested SDK Csc invocation when only a library's source bytes change.

The SDK owns project evaluation. Reuse its response only for the same inputs,
toolchain and outputs, and only while its reference assembly stays identical.
A changed reference always returns to MSBuild before running any tests.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

from . import dotnet_artifacts as artifacts
from .dotnet_graph import FileHashes, InvalidBuild, require


# These compiler switches carry no file inputs or outputs. New SDK options
# must be classified before replay. Reject aliases, nested responses, path
# maps, custom files and emit options rather than inferring their semantics.
_FLAGS = frozenset((
    "/unsafe-", "/unsafe+", "/checked-", "/checked+", "/fullpaths", "/nostdlib+",
    "/errorreport:prompt", "/highentropyva+", "/debug+", "/debug:portable",
    "/filealign:512", "/optimize-", "/optimize+", "/target:library", "/warnaserror+",
    "/warnaserror-", "/utf8output", "/deterministic+",
))
_VALUES = re.compile(r'/(?:nowarn|warn|define|features|langversion|warnaserror[+-]|nullable):\S+')
_MANDATORY = {"/target:library", "/deterministic+", "/debug:portable", "/nostdlib+"}


def _path(base, text):
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    elif any(char.isspace() for char in text):
        return None
    if not text or any(char in text for char in '"@*?|<>'):
        return None
    return Path(os.path.abspath(base / text))


def bind(project, product, args, folder, *, references=()):
    """Require an exact source set, including the SDK-generated source files."""
    remaining = set(references)
    if (project.packages or len(remaining) != len(project.dependencies) or not args or args[0] != "/noconfig"
            or not _MANDATORY.issubset(args) or any(c in str(folder) + str(product.intermediate) for c in ',="')):
        return None
    base = project.path.parent
    output = {"out": product.intermediate, "refout": product.refint}
    sources = set(project.sources) | {path for path, _ in product.generated}
    supplementary = set(product.supplementary)
    bound = []
    for arg in args[1:]:
        if not arg or "\n" in arg or "\r" in arg or "\0" in arg:
            return None
        if arg.startswith(("/out:", "/refout:")):
            flag, value = arg[1:].split(":", 1)
            if flag not in output or _path(base, value) != output.pop(flag):
                return None
            dest = folder / ("refint" if flag == "refout" else "") / product.target.name
            arg = f'/{flag}:"{dest}"'
        elif arg.startswith(("/reference:", "/analyzer:", "/analyzerconfig:")):
            path = _path(base, arg.split(":", 1)[1])
            if arg.startswith("/reference:") and path in remaining:
                remaining.remove(path)
            elif path in supplementary:
                supplementary.remove(path)
            else:
                return None
        elif arg in _FLAGS or _VALUES.fullmatch(arg):
            pass
        else:
            path = _path(base, arg)
            if arg.startswith(("-", "/", "#")) or path not in sources:
                return None
            sources.remove(path)
        bound.append(arg)
    if sources or output or supplementary or remaining:
        return None
    # Keep the original PDB path in the deterministic PE debug directory.
    bound.append(f'/pathmap:"{folder}={product.intermediate.parent}"')
    return bound


def _targets(graph, previous, name):
    product = previous.products[name]
    paths = [product.intermediate, product.target]
    paths.extend(previous.products[owner].target.parent / product.target.name
                 for owner, project in graph.projects.items() if name in project.dependencies)
    debug = previous.files.get(product.intermediate.with_suffix(".pdb"))
    if not debug:
        return None
    destinations = {}
    for path in paths:
        pdb = path.with_suffix(".pdb")
        if (previous.files.get(path) != previous.binaries[name]
                or previous.files.get(pdb) != debug):
            return None
        for file in (path, pdb):
            if file.stat().st_nlink != 1 or not os.access(file, os.W_OK):
                return None
            destinations[file] = file.name
    return destinations


def _publish(graph, previous, folder, targets, attested):
    """Stage on the same filesystem, check again and roll back a partial copy."""
    hashes = FileHashes()
    changes = {dest: attested[filename] for dest, filename in targets.items()}
    if sum((folder / key).stat().st_size for key in targets.values()) > 64 << 20:
        return None
    copies, backups = {}, {}
    for i, (dest, filename) in enumerate(targets.items()):
        status = dest.stat()
        if status.st_dev != folder.stat().st_dev or status.st_nlink != 1:
            return None
        temp = folder / f"publish-{i}"
        shutil.copyfile(folder / filename, temp)
        require(hashes(temp) == changes[dest], "staged copy mismatch")
        copies[dest] = temp
        original = folder / f"saved-{i}"
        shutil.copy2(dest, original)
        require(hashes(original) == previous.files[dest], "assembly changed during compile")
        backups[dest] = original
    committed = []
    try:
        for dest, temp in copies.items():
            require(hashes(dest) == previous.files[dest], "assembly changed during publish")
            os.replace(temp, dest)
            committed.append(dest)
        return artifacts.check_publication(graph, previous, changes)
    except BaseException:
        # Do not overwrite a third party's edit that followed our replacement.
        failed = False
        for dest in reversed(committed):
            try:
                if FileHashes()(dest) == changes[dest]:
                    os.replace(backups[dest], dest)
            except (OSError, InvalidBuild):
                failed = True
        if failed:
            raise InvalidBuild("incomplete rollback, rebuild required")
        raise


def _wait_compiler_pipe(lease):
    """Avoid launching /shared:csc before a freshly spawned private VBCSCompiler opens its pipe."""
    if (os.name != "nt" or lease.reused or os.environ.get("CHIMERA_DOTNET_PIPE_WAIT", "1") == "0"
            or type(lease.pid) is not int or lease.pid <= 0
            or not re.fullmatch(r"chimera_[0-9a-f]{32}", lease.pipe or "")):
        return
    import ctypes
    import time
    from ctypes import wintypes

    wait = ctypes.WinDLL("kernel32", use_last_error=True).WaitNamedPipeW
    wait.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    wait.restype = wintypes.BOOL
    deadline = time.monotonic() + 0.35
    pipe_name = "\\\\.\\pipe\\" + lease.pipe
    while time.monotonic() < deadline:
        if wait(pipe_name, 5):
            return
        time.sleep(0.002)


def replay(spawn, exe, sdk, graph, lease, name, stable, info):
    """A declined optimization leaves normal MSBuild in charge of the transaction."""
    previous = lease.previous
    args = previous.commands.get(name)
    if not args or not lease.pipe:
        return None
    project, product = graph.projects[name], previous.products[name]
    if not product.portable or any(path.stat().st_size > 4 << 20 for path in
                                   (product.intermediate, product.intermediate.with_suffix(".pdb"))):
        info["replay"] = "output_shape"
        return None
    # The scratch tree is unique and never touches the old build before
    # compilation, source stability and API compatibility are established.
    with tempfile.TemporaryDirectory(prefix="chimera-csc-", dir=product.intermediate.parent) as work:
        folder = Path(work)
        # The previous publication already covers each reference and its
        # compiler-side refint. Consume exactly this set, as /reference only.
        references = set()
        for dep in project.dependencies:
            reference = previous.products[dep].reference
            if previous.files.get(reference) != previous.references[dep]:
                return None
            references.add(reference)
        options = bind(project, product, args, folder, references=references)
        if not options:
            info["replay"] = "input_shape"
            return None
        targets = _targets(graph, previous, name)
        if not targets:
            info["replay"] = "output_shape"
            return None
        (folder / "refint").mkdir()
        response = folder / "compiler.rsp"
        expected_args = ("\n".join(options) + "\n").encode("utf-8-sig")
        response.write_bytes(expected_args)
        _wait_compiler_pipe(lease)
        result = spawn([exe, str(sdk / "Roslyn" / "bincore" / "csc.dll"), "/noconfig",
                        "/shared:" + lease.pipe, "@" + str(response)], cwd=project.path.parent)
        if result.get("timed_out") or not result.get("ok") or result.get("exit_code") != 0:
            from .dotnet_build import VerificationError
            raise VerificationError("timeout" if result.get("timed_out") else "build_failed", "build",
                                    str(result.get("stdout", "")) + str(result.get("stderr", "")))
        require(response.stat().st_size == len(expected_args) and response.read_bytes() == expected_args,
                "compiler response mismatch")
        if not stable():
            from .dotnet_build import VerificationError
            raise VerificationError("inputs_changed", "build")
        reference = folder / "refint" / product.target.name
        if FileHashes()(reference) != previous.references[name]:
            require(previous.unchanged(graph), "concurrent build during Roslyn replay")
            info["replay"] = "reference_changed"
            return None
        from .dotnet_symbols import attest

        dll = folder / product.target.name
        if any(path.stat().st_size > 4 << 20 for path in (dll, dll.with_suffix(".pdb"))):
            require(previous.unchanged(graph), "concurrent build during Roslyn replay")
            info["replay"] = "output_size"
            return None
        attested = attest(graph.repo, project, product, dll)
        # _publish checks every replaced byte before each swap, then
        # check_publication measures the entire graph while rollback is
        # still possible. Only a declined publication needs a separate pass.
        proof = _publish(graph, previous, folder, targets, attested)
        if proof is None:
            require(previous.unchanged(graph), "concurrent build during Roslyn replay")
        info["replay"] = "verified" if proof else "output_shape"
        return proof
