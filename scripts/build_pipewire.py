"""Build one optional Linux capture or video codec sidecar. No install step."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


def build(source: bytes, output: Path, headers: Path | None = None):
    if not sys.platform.startswith("linux"):
        raise RuntimeError("build with the Linux host compiler")
    if (output.name not in ("_chimera_pipewire.so", "_chimera_x264.so")
            or output.is_symlink() or output.exists()):
        raise ValueError("choose a fresh _chimera_pipewire.so or _chimera_x264.so output")
    codec = output.name == "_chimera_x264.so"
    dependency = "libpipewire-0.3.so.0"
    if codec:
        includes = [f"-I{headers}"] if headers else []
        dependency = ctypes.util.find_library("x264")
        if not dependency or not dependency.startswith("libx264.so.") or "/" in dependency:
            raise RuntimeError("missing host libx264")
    elif headers:
        includes = [f"-I{headers / 'pipewire-0.3'}", f"-I{headers / 'spa-0.2'}"]
    else:
        includes = shlex.split(subprocess.check_output(
            ["pkg-config", "--cflags", "libpipewire-0.3"], text=True,
        ))
    cc = os.environ.get("CC", "cc")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="capture-build-", dir=output.parent) as tmp:
        lib = Path(tmp) / output.name
        args = [cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Wno-missing-field-initializers", "-fPIC", "-fvisibility=hidden",
                "-fstack-protector-strong", "-D_FORTIFY_SOURCE=2", "-shared", *includes,
                "-x", "c", "-", "-Wl,-z,relro,-z,now,-z,noexecstack,--no-undefined",
                f"-l:{dependency}", "-pthread", "-o", str(lib)]
        subprocess.run(args, input=source, check=True, timeout=45)
        dll = ctypes.CDLL(str(lib.resolve()))
        prefix = "chimera_x264_" if codec else "chimera_pw_"
        abi = getattr(dll, prefix + "abi")
        abi.restype = ctypes.c_uint32
        expected = 0x10001 if codec else 0x10000 + ctypes.sizeof(ctypes.c_void_p) + 16
        if abi() != expected:
            raise RuntimeError("sidecar ABI mismatch")
        symbols = ("encode",) if codec else ("acquire", "release")
        for symbol in ("open", "close", *symbols):
            getattr(dll, prefix + symbol)
        os.link(lib, output)
    return {
        "dependency": dependency,
        "source_sha256": hashlib.sha256(source).hexdigest(),
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "bytes": output.stat().st_size,
        "compiler": subprocess.check_output([cc, "--version"], text=True).splitlines()[0],
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--headers", type=Path)
    args = p.parse_args()
    filename = ("chimera_x264/encode.c" if args.output.name == "_chimera_x264.so"
                else "chimera_pipewire/capture.c")
    source = Path(__file__).resolve().parents[1] / "native" / filename
    print(json.dumps(build(source.read_bytes(), args.output, args.headers)))


if __name__ == "__main__":
    main()
