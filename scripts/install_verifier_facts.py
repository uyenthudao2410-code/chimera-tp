"""Build the optional metadata-only MSBuild task. No NuGet restore or PATH changes."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chimera_tp.omega_spine.dotnet_adapter import SDK  # noqa: E402
from chimera_tp.omega_spine.dotnet_facts import TASK_FILE, TASK_SHA256, task_path  # noqa: E402
from chimera_tp.omega_spine.dotnet_graph import digest  # noqa: E402

SOURCE = "29cdddbba76d500042cf50e5428696d49e957d6e71bfdf654ec027f8a0fe374a"
COMPILER = "63f30d26fcc9eac7dac9f8e6c9bb7d1acf70ed1ff0dd4435c19ae2b5336ddd5c"
LIBRARIES = "280c829d95ac00807d16aafe35129f1f58d4e93934011e223edc0dcecdb12819"
REFERENCES = (
    "System.Runtime", "System.Collections", "System.Security.Cryptography", "System.Reflection.Metadata",
    "System.Collections.Immutable", "System.Memory", "System.Text.Encoding.Extensions", "System.IO.FileSystem",
    "System.Linq",
)


def stamp(path):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 32 << 20:
        raise ValueError("unexpected compiler input")
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def verified(path):
    if set(path.parent.iterdir()) != {path} or stamp(path) != TASK_SHA256:
        raise ValueError("unexpected index task contents")
    return {"sdk": SDK, "sha256": TASK_SHA256, "name": TASK_FILE}


def install(dotnet, destination):
    if destination.parent.exists():
        return dict(installed=False, **verified(destination))
    sdk = dotnet.parent / "sdk" / SDK
    csc = sdk / "Roslyn/bincore"
    ref = dotnet.parent / "packs/Microsoft.NETCore.App.Ref/10.0.2/ref/net10.0"
    files = [ref / (name + ".dll") for name in REFERENCES] + [sdk / "Microsoft.Build.Framework.dll"]
    compiler = ("csc", "Microsoft.CodeAnalysis", "Microsoft.CodeAnalysis.CSharp")
    if digest([(n, stamp(csc / (n + ".dll"))) for n in compiler]) != COMPILER:
        raise ValueError("unexpected Roslyn compiler")
    if digest([(p.name, stamp(p)) for p in files]) != LIBRARIES:
        raise ValueError("unexpected reference pack or MSBuild framework")
    source = ROOT / "native/chimera_fact_index/FactIndex.cs"
    if stamp(source) != SOURCE:
        raise ValueError("unexpected task source")
    parent = destination.parent.parent
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".facts-") as scratch:
        output = Path(scratch) / TASK_FILE
        args = [dotnet, csc / "csc.dll", "/noconfig", "/nologo", "/target:library", "/nostdlib+",
                "/optimize+", "/deterministic+", "/warnaserror+", "/out:" + str(output),
                *["/reference:" + str(p) for p in files], source]
        subprocess.run(args, check=True, cwd=scratch, timeout=30)
        verified(output)
        Path(scratch).rename(destination.parent)
    return dict(installed=True, **verified(destination))


if __name__ == "__main__":
    executable = shutil.which("dotnet")
    if os.name != "nt" or not executable:
        sys.exit("requires the Windows .NET 10.0.102 SDK and 10.0.2 reference pack")
    print(json.dumps(install(Path(executable).resolve(strict=True), task_path())))
