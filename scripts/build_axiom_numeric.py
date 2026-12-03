"""Build the fixed arithmetic sidecar. Ordinary callers only load a packaged OS image."""

import argparse
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(zig_linux=None):
    if platform.machine().lower() not in {"amd64", "x86_64"}:
        raise SystemExit("x86-64 sidecar only; the Python backend is available")
    src = ROOT/"native"/"axiom_numeric"/"kernels.c"
    windows = os.name == "nt" and zig_linux is None
    dest = ROOT/"chimera_tp"/"platform"/"frontier"/("_axiom_numeric.dll" if windows else "_axiom_numeric.so")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        project = Path(temp)
        if windows:
            cf = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
            where = cf/"Microsoft Visual Studio"/"Installer"/"vswhere.exe"
            install = subprocess.check_output([str(where), "-latest", "-products", "*", "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"], text=True).strip()
            if not install:
                raise SystemExit("MSVC x64 toolchain unavailable")
            envfile = Path(install)/"VC"/"Auxiliary"/"Build"/"vcvars64.bat"
            # Only these two fixed commands occur in the temporary developer shell.
            script = project/"build.cmd"
            shutil.copyfile(src, project/"kernels.c")
            script.write_text(f'@call "{envfile}"\n@if errorlevel 1 exit /b 1\n'
                              '@cl /nologo /O2 /LD kernels.c /link /out:fixed.dll\n', encoding="ascii")
            subprocess.run(["cmd.exe", "/d", "/c", "build.cmd"], cwd=project, check=True)
            built = project/"fixed.dll"
        else:
            built = project/"fixed.so"
            compiler = [zig_linux, "cc", "-target", "x86_64-linux-gnu.2.28"] if zig_linux else ["cc"]
            subprocess.run([*compiler, "-O3", "-std=c11", "-fPIC", "-shared", "-fvisibility=hidden",
                            "-Werror", str(src), "-o", str(built)], check=True)
        os.replace(built, dest)
    print(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zig-linux", metavar="ZIG", help="cross-build the Linux x86-64 sidecar with Zig cc")
    build(parser.parse_args().zig_linux)
