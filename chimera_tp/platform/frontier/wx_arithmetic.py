"""Assemble only fixed finite-field arithmetic loops for local x86-64 data buffers.

The instruction stencils implement three mathematical operations. The only
variable branch destination is the beginning of the numeric loop. The mapping
becomes read/execute before its first call and never becomes writable again.
"""

import ctypes as C
import mmap
import os
import threading
import weakref


class _Buffers(C.Structure):
    _fields_ = [("left", C.c_void_p), ("right", C.c_void_p), ("aux", C.c_void_p), ("blocks", C.c_size_t)]


_ABI = C.CFUNCTYPE(None, C.POINTER(_Buffers))
_LOCK = threading.Lock()
_PLANS = {}

# Verified x86-64 stencils. r8=left, r9=right, rdx=aux, rcx=block count.
# All register writes are caller-saved under both x64 ABIs.
_GF_POLY = "b81b000000 66480f6ee0"  # x^64 + x^4 + x^3 + x + 1
_GF_BODY = """
    f3410f7e00 f3410f7e09 660f3a44c100
    660f6fd0 660f3a44d401 660f6fda 660f3a44dc01
    660fefc2 660fefc3 660fd602 4983c008 4983c108 4883c208
"""
_AFFINE_SETUP = "62d2fd485909 62d27d48785108"  # broadcast matrix and XOR bias
_AFFINE_BODY = "62d1fe486f00 62f3fd48cec100 62f17d48efc2 62f1fe487f02 4983c040 4883c240"
# Load, add, subtract p, take unsigned minimum, store. The difference uses the
# original two inputs still in vector registers 0 and 1.
_VECTOR = {
    8: (
        "c4e27d5822",
        "c4c17e6f00 c4c17e6f09 c5fdfed1 c5ed fadc c4e26d3bd3 c4c17e7f10",
        "c5fdfed4 c5edfad1 c5edfadc c4e26d3bd3 c4c17e7f11",
    ),
    16: (
        "62f27d485822",
        "62d17e486f00 62d17e486f09 62f17d48fed1 62f16d48fadc 62f26d483bd3 62d17e487f10",
        "62f17d48fed4 62f16d48fad1 62f16d48fadc 62f26d483bd3 62d17e487f11",
    ),
}


def _article(kind, lanes):
    if kind == "gf64" and lanes == 1:
        setup, body = _GF_POLY, _GF_BODY
    elif kind == "affine" and lanes == 64:
        setup, body = _AFFINE_SETUP, _AFFINE_BODY
    elif kind in {"add", "butterfly"} and lanes in _VECTOR:
        setup, add, difference = _VECTOR[lanes]
        stride = (lanes * 4).to_bytes(1, "little").hex()
        body = add + (difference if kind == "butterfly" else "") + "4983c0" + stride + "4983c1" + stride
    else:
        raise ValueError("unknown arithmetic stencil")
    # One pointer to the typed descriptor enters through RCX (Win64) or RDI (SysV).
    argument = bytes.fromhex("4989ca" if os.name == "nt" else "4989fa")
    registers = bytes.fromhex("4d8b02 4d8b4a08 498b5210 498b4a18")
    loop = bytes.fromhex(body) + bytes.fromhex("48ffc9")
    distance = -(len(loop) + 2)
    tail = bytes.fromhex("c3" if kind == "gf64" else "c5f877 c3")
    # ENDBR64 supports systems with indirect branch tracking.
    return (
        bytes.fromhex("f30f1efa")
        + argument
        + registers
        + bytes.fromhex(setup)
        + loop
        + bytes([0x75, distance & 255])
        + tail
    )


class _Plan:
    def __init__(self, kind, lanes):
        image = _article(kind, lanes)
        if os.name == "nt":
            win = C.WinDLL("kernel32", use_last_error=True)
            allocate, protect = win.VirtualAlloc, win.VirtualProtect
            allocate.argtypes, allocate.restype = [C.c_void_p, C.c_size_t, C.c_uint32, C.c_uint32], C.c_void_p
            protect.argtypes = [C.c_void_p, C.c_size_t, C.c_uint32, C.POINTER(C.c_uint32)]
            free = win.VirtualFree
            free.argtypes = [C.c_void_p, C.c_size_t, C.c_uint32]
            address = allocate(None, len(image), 0x3000, 0x04)
            if not address:
                raise OSError(C.get_last_error(), "numeric page allocation failed")
            self._finalizer = weakref.finalize(self, free, address, 0, 0x8000)
            C.memmove(address, image, len(image))
            old = C.c_uint32()
            if not protect(address, len(image), 0x20, C.byref(old)):
                raise OSError(C.get_last_error(), "numeric executable pages disabled")
            flush = win.FlushInstructionCache
            flush.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t]
            if not flush(C.c_void_p(-1), address, len(image)):
                raise OSError(C.get_last_error(), "numeric instruction cache flush failed")
        else:
            page = mmap.mmap(
                -1,
                mmap.PAGESIZE,
                flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS,
                prot=mmap.PROT_READ | mmap.PROT_WRITE,
            )
            self._finalizer = weakref.finalize(self, page.close)
            page.write(image)
            address = C.addressof(C.c_char.from_buffer(page))
            protect = C.CDLL(None, use_errno=True).mprotect
            protect.argtypes = [C.c_void_p, C.c_size_t, C.c_int]
            if protect(address, mmap.PAGESIZE, mmap.PROT_READ | mmap.PROT_EXEC):
                raise OSError(C.get_errno(), "numeric executable pages disabled")
        self.call = _ABI(address)

    def run(self, left, right, aux, blocks):
        if blocks:
            self.call(C.byref(_Buffers(left, right, aux, blocks)))


WX_OPT_IN_ENV = "CHIMERA_AXIOM_ALLOW_WX"


def wx_enabled(*, allow_wx=None):
    """Runtime W->RX page synthesis is strictly opt-in via parameter or env var."""
    if allow_wx is not None:
        return bool(allow_wx)
    return os.environ.get(WX_OPT_IN_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def select(kind, lanes, mask, *, allow_wx=None):
    """Unavailable or non-opted-in CPU/OS combinations use the compiled DLL or Python path."""
    if not wx_enabled(allow_wx=allow_wx):
        return None
    requirement = {
        "gf64": 1,
        "affine": 12,
        "butterfly": 4 if lanes == 16 else 2,
        "add": 4 if lanes == 16 else 2,
    }.get(kind)
    if requirement is None or mask & requirement != requirement:
        return None
    key = (kind, lanes)
    with _LOCK:
        if key not in _PLANS:
            try:
                _PLANS[key] = _Plan(*key)
            except (OSError, PermissionError, AttributeError):
                _PLANS[key] = None
        return _PLANS[key]
