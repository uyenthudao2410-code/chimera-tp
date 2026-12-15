"""Read fresh test declarations from the SDK build, before running any test.

Only the supported xUnit v2 package set and pinned SDK get this optional MSBuild
task. An explicit unsupported receipt selects VSTest. A missing or
inconsistent declaration never grants an empty inventory.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re

from .dotnet_graph import FileHashes, InvalidBuild, require

TASK_FILE = "Chimera.FactIndex.dll"
TASK_SHA256 = "3e2d675146f73e41ff0a21a864957d5b62be7d9951ebb6407c96b02a3b756ce9"
_FRAMEWORK_HASH = "d26cd8c1966a75d6f5e0f51633327fd43775e8f84f70b7ccc1b0412112b7845c"
_HEADER = re.compile(rb"CHIMERA-FACTS-1\t([a-f0-9]{64})\t([1-9][0-9]{0,3})")
_METHOD = re.compile(rb"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)+")


def task_path():
    return Path.home() / ".chimera" / "toolchains" / ("dotnet-facts-" + TASK_SHA256[:16]) / TASK_FILE


def prepare(sdk, graph, folder):
    """Use the pinned task when installed, unless disabled by CHIMERA_DOTNET_FACTS=0."""
    if (os.environ.get("CHIMERA_DOTNET_FACTS", "1") != "1"
            or os.environ.get("CHIMERA_DOTNET_ADAPTER") == "0"
            or not 1 <= len(graph.tests) <= 4):
        return False
    from .dotnet_adapter import SDK, _PACKAGES, host_path

    if sdk.name != SDK or graph.framework != "net10.0" or not host_path().is_file():
        return False
    if any(graph.projects[Path(test).stem].packages != _PACKAGES for test in graph.tests):
        return False
    task = task_path()
    try:
        if (task.resolve(strict=True) != task or task.stat().st_size > 128 * 1024
                or FileHashes()(sdk / "Microsoft.Build.Framework.dll") != _FRAMEWORK_HASH):
            return False
        raw = task.read_bytes()
    except (OSError, ValueError, RuntimeError):
        return False
    if hashlib.sha256(raw).hexdigest() != TASK_SHA256:
        return False
    with (folder / TASK_FILE).open("xb") as output:
        output.write(raw)
    return True


def _read(path, expected, receipt):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size <= 512 * 1024,
            "invalid fact index file")
    with path.open("rb") as source:
        raw = source.read(512 * 1024 + 1)
    require(len(raw) <= 512 * 1024 and raw.endswith(b"\n"), "incomplete fact index")
    require(hashlib.sha256(raw).hexdigest() == receipt, "fact index changed")
    header, *names = raw[:-1].split(b"\n")
    match = _HEADER.fullmatch(header)
    require(match and match[1].decode("ascii") == expected, "fact index assembly mismatch")
    require(1 <= len(names) == int(match[2]) <= 8192 and names == sorted(set(names)),
            "fact count or order mismatch")
    require(all(len(n) <= 512 and _METHOD.fullmatch(n) for n in names), "invalid fact name")
    return frozenset(n.decode("ascii") for n in names)


def collect(folder, sdk, graph, proof):
    """Bind every declaration to the exact assembly recorded by the build."""
    hashes = FileHashes()
    require(hashes(folder / TASK_FILE) == TASK_SHA256
            and hashes(sdk / "Microsoft.Build.Framework.dll") == _FRAMEWORK_HASH,
            "fact reader changed")
    result = {}
    for test, assembly in proof.assemblies(graph).items():
        stem = Path(test).stem
        path = folder / (stem + ".facts")
        status = folder / (stem + ".fact-receipt")
        require(status.resolve(strict=True) == status and status.is_file() and status.stat().st_size <= 72,
                "invalid fact receipt")
        with status.open("rb") as stream:
            raw = stream.read(73)
        match = re.fullmatch(rb"(?:\xef\xbb\xbf)?([0-9a-f]{64}|unsupported)\r?\n", raw)
        require(match, "invalid fact receipt")
        receipt = match[1].decode("ascii")
        if receipt == "unsupported":
            require(not os.path.lexists(path), "unexpected fact index")
            continue
        expected = proof.files.get(assembly)
        if not expected:
            raise InvalidBuild("missing test assembly digest")
        result[test] = _read(path, expected, receipt)
    return result if result.keys() == set(graph.tests) else None
