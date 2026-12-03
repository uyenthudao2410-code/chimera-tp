"""Compile the four reviewed CUDA sources into one shipped PTX library (build tool only)."""

import argparse
import ctypes as C
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(library):
    if os.name == "nt":
        directory = library.resolve().parent
        dll_dir = os.add_dll_directory(str(directory))
        os.environ["PATH"] = str(directory)+os.pathsep+os.environ.get("PATH", "")
        builtins = next(directory.glob("nvrtc-builtins64_*.dll"))
        runtime_builtins = C.CDLL(str(builtins))
    nv = C.CDLL(str(library.resolve()))
    handle = C.c_void_p()
    source = (ROOT/"native"/"axiom_numeric"/"reactor.cu").read_bytes()
    if nv.nvrtcCreateProgram(C.byref(handle), source, b"reactor.cu", 0, None, None):
        raise RuntimeError("nvrtcCreateProgram")
    try:
        opts = (C.c_char_p*2)(b"--gpu-architecture=compute_75", b"--std=c++14")
        err = nv.nvrtcCompileProgram(handle, len(opts), opts)
        n = C.c_size_t()
        nv.nvrtcGetProgramLogSize(handle,C.byref(n))
        log = C.create_string_buffer(n.value)
        nv.nvrtcGetProgramLog(handle,log)
        if err:
            raise RuntimeError(log.value.decode())
        if nv.nvrtcGetPTXSize(handle,C.byref(n)):
            raise RuntimeError("nvrtcGetPTXSize")
        out = C.create_string_buffer(n.value)
        if nv.nvrtcGetPTX(handle,out):
            raise RuntimeError("nvrtcGetPTX")
        dest = ROOT/"chimera_tp"/"platform"/"frontier"/"axiom_reactor.ptx"
        dest.write_bytes(out.value)
        print(dest, len(out.value), "bytes")
    finally:
        nv.nvrtcDestroyProgram(C.byref(handle))
        if os.name == "nt":
            dll_dir.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path, help="absolute path to the NVRTC build-time library")
    build(parser.parse_args().library)
