"""Build and install the optional Windows xUnit host, without modifying PATH.

Use the SDK's own TestPlatform model and the matching net8.0 reference pack.
Tests still execute on the net10.0 runtime selected for the test assembly.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chimera_tp.omega_spine.dotnet_adapter import HOST_FILE, HOST_SHA256, SDK, host_path  # noqa: E402
from chimera_tp.omega_spine.dotnet_graph import digest  # noqa: E402

SOURCE_HASH = "e5cb2327b8be04a28197f57019749bc33ee9a77b3582f282b87e297420c54892"
COMPILER_HASH = "42abc31d23afb97ca2dae1d2059a884f801ae25cc00fe9728f05cfa46687328e"
REFERENCE_HASH = "ca504ceb519c6d798938c2a226ed3d5821b6bc286e05a44178f951251ac429c4"
REFERENCES = (
    "System.Runtime", "System.Console", "System.Linq", "System.Runtime.Loader", "System.Collections",
    "System.ObjectModel", "System.Diagnostics.Process", "System.ComponentModel.Primitives",
    "System.Runtime.Extensions", "System.Diagnostics.TraceSource", "System.Diagnostics.Debug", "System.Threading",
)
MODEL = "Microsoft.VisualStudio.TestPlatform.ObjectModel.dll"


def _read(path):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 32 << 20:
        raise ValueError(f"unexpected input {path}")
    return path.read_bytes()


def _verify(host):
    if (set(host.parent.iterdir()) != {host} or hashlib.sha256(_read(host)).hexdigest() != HOST_SHA256):
        raise ValueError("unexpected test host contents")
    return {"sdk": SDK, "sha256": HOST_SHA256, "name": HOST_FILE}


def install(dotnet, destination):
    if destination.parent.exists():
        return dict(installed=False, **_verify(destination))
    sdk = dotnet.parent / "sdk" / SDK
    ref = dotnet.parent / "packs/Microsoft.NETCore.App.Ref/8.0.23/ref/net8.0"
    source = ROOT / "native/chimera_testhost/Program.cs"
    if hashlib.sha256(_read(source).replace(b"\r\n", b"\n")).hexdigest() != SOURCE_HASH:
        raise ValueError("test host source changed")
    names = [f"Roslyn/bincore/{name}.dll" for name in ("csc", "Microsoft.CodeAnalysis", "Microsoft.CodeAnalysis.CSharp")]
    if digest(sorted((p, hashlib.sha256(_read(sdk / p)).hexdigest()) for p in [*names, MODEL])) != COMPILER_HASH:
        raise ValueError("unexpected compiler or TestPlatform version")
    references = [ref / (name + ".dll") for name in REFERENCES]
    if hashlib.sha256(b"".join(_read(p) for p in references)).hexdigest() != REFERENCE_HASH:
        raise ValueError("unexpected .NET reference pack")
    parent = destination.parent.parent
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".xunit-") as scratch:
        stage = Path(scratch) / "ready"
        stage.mkdir()
        binary = stage / HOST_FILE
        args = [dotnet, sdk / names[0], "/noconfig", "/nologo", "/target:exe", "/nostdlib+", "/optimize+",
                "/deterministic+", "/warnaserror+", "/out:" + str(binary),
                *["/reference:" + str(path) for path in [*references, sdk / MODEL]], source]
        subprocess.run(args, cwd=scratch, timeout=30, check=True)
        _verify(binary)
        stage.rename(destination.parent)
    return dict(installed=True, **_verify(destination))


if __name__ == "__main__":
    driver = shutil.which("dotnet")
    if os.name != "nt" or not driver:
        sys.exit("requires Windows x64 with the .NET 10.0.102 SDK and 8.0.23 reference pack")
    print(json.dumps(install(Path(driver).resolve(strict=True), host_path())))
