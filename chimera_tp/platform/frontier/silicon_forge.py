"""Fixed numerical ISA dispatch. An absent or unavailable sidecar falls back to scalar primitives."""

from __future__ import annotations

import ctypes as C
import os
import platform
from array import array
from functools import lru_cache
from pathlib import Path

P = 998244353


@lru_cache(maxsize=1)
def _lib():
    if platform.machine().lower() not in {"amd64", "x86_64"}:
        return None
    name = "_axiom_numeric.dll" if os.name == "nt" else "_axiom_numeric.so"
    try:
        lib = C.CDLL(str(Path(__file__).with_name(name)))
        ptr, ui, size = C.c_void_p, C.c_uint, C.c_size_t
        for symbol, args in {
            "ax_caps": [],
            "ax_ntt": [ptr, ui, ui, ui],
            "ax_gf64": [ptr, ptr, ptr, size],
            "ax_affine": [ptr, ptr, size, C.c_uint64, C.c_uint8],
            "ax_ntt_numeric": [ptr, ui, ui, ui, ptr],
            "ax_convolve": [ptr, ui, ptr, ui, ptr],
            "ax_wildcard": [ptr, ui, ptr, ui, ui, ptr],
        }.items():
            fn = getattr(lib, symbol)
            fn.argtypes, fn.restype = args, C.c_int
        return lib
    except (OSError, AttributeError):
        return None


def _wx_opt_in(use_wx: bool | None = None) -> bool:
    if use_wx is not None:
        return bool(use_wx)
    return os.environ.get("CHIMERA_AXIOM_ALLOW_WX", "").strip().lower() in {"1", "true", "yes", "on"}


def capabilities(*, use_wx: bool | None = None):
    lib = _lib()
    mask = lib.ax_caps() if lib else 0
    wx_opt_in = _wx_opt_in(use_wx)
    wx_plans: list[str] = []
    if lib and wx_opt_in:
        from .wx_arithmetic import select

        choices = (("gf64", 1), ("affine", 64), ("butterfly", 8), ("butterfly", 16), ("add", 8), ("add", 16))
        wx_plans = [f"{kind}/{lanes}" for kind, lanes in choices if select(kind, lanes, mask, allow_wx=True)]
    return dict(
        native=bool(lib),
        dispatch="wx_opt_in" if (lib and wx_opt_in) else ("native_dll" if lib else "python_fallback"),
        wx_enabled=wx_opt_in,
        pclmul=bool(mask & 1),
        avx2=bool(mask & 2),
        avx512f_bw=bool(mask & 4),
        gfni=bool(mask & 8),
        wx_plans=wx_plans,
    )


def _ptr(a):
    return a.buffer_info()[0]


def gf64_batch(a, b, *, native=True, use_wx: bool | None = None):
    if len(a) != len(b) or len(a) > 1 << 20:
        raise ValueError("expected equally sized uint64 vectors up to 2^20 elements")
    x, y = array("Q", a), array("Q", b)
    if not x:
        return array("Q")
    lib = _lib() if native else None
    if lib:
        out = array("Q", [0]) * len(x)
        if _wx_opt_in(use_wx):
            from .wx_arithmetic import select

            plan = select("gf64", 1, lib.ax_caps(), allow_wx=True)
            if plan:
                plan.run(_ptr(x), _ptr(y), _ptr(out), len(x))
                return out
        if lib.ax_gf64(_ptr(x), _ptr(y), _ptr(out), len(x)):
            return out
    from .hijack_engines import gf64_mul

    return array("Q", (gf64_mul(i, j) for i, j in zip(x, y)))


def affine_bytes(data, matrix, bias=0, *, native=True, use_wx: bool | None = None):
    if not 0 <= matrix < 1 << 64 or not 0 <= bias <= 255 or len(data) > 1 << 20:
        raise ValueError("invalid GFNI input")
    if not data:
        return b""
    lib = _lib() if native else None
    if lib:
        raw = bytes(data)
        if _wx_opt_in(use_wx):
            from .wx_arithmetic import select

            plan = select("affine", 64, lib.ax_caps(), allow_wx=True)
            if plan:
                padded = (len(raw) + 63) // 64 * 64
                source = C.create_string_buffer(raw, padded)
                output = C.create_string_buffer(padded)
                params = (C.c_uint64 * 2)(matrix, bias)
                plan.run(C.addressof(source), C.addressof(params), C.addressof(output), padded // 64)
                return output.raw[: len(raw)]
        source = C.create_string_buffer(raw, len(raw))
        output = C.create_string_buffer(len(raw))
        if lib.ax_affine(C.addressof(source), C.addressof(output), len(raw), matrix, bias):
            return output.raw
    from .hijack_engines import gfni_affine_byte

    return bytes(gfni_affine_byte(x, matrix, bias) for x in data)


def transform(values, *, inverse=False, lanes=16, use_wx: bool | None = None):
    n = len(values)
    if not 1 <= n <= 1 << 20 or n & (n - 1) or lanes not in (0, 1, 8, 16):
        raise ValueError("expected a power-of-two transform and lanes 0/1/8/16")
    a = array("I", (v % P for v in values))
    lib = _lib() if lanes else None
    if lib:
        if _wx_opt_in(use_wx) and lanes >= 8:
            from .wx_arithmetic import select

            mask = lib.ax_caps()
            for width in (16, 8):
                plan = select("butterfly", width, mask, allow_wx=True) if lanes >= width else None
                if plan and lib.ax_ntt_numeric(_ptr(a), n, inverse, width, plan.call):
                    return a.tolist()
        if lib.ax_ntt(_ptr(a), n, inverse, lanes):
            return a.tolist()
    from .hijack_engines import ntt

    return ntt(list(a), invert=inverse)


def residue_add(a, b, modulus=P, *, lanes=16, use_wx: bool | None = None):
    if (
        type(modulus) is not int
        or not 2 <= modulus <= 1 << 30
        or lanes not in (0, 8, 16)
        or len(a) != len(b)
        or len(a) > 1 << 20
    ):
        raise ValueError("invalid residue vector, modulus or width")
    x, y = array("I", (v % modulus for v in a)), array("I", (v % modulus for v in b))
    lib = _lib() if (lanes and _wx_opt_in(use_wx)) else None
    if lib:
        from .wx_arithmetic import select

        mask = lib.ax_caps()
        width = 16 if lanes == 16 and mask & 4 else 8
        plan = select("add", width, mask, allow_wx=True)
        if plan:
            prime = C.c_uint32(modulus)
            blocks, tail = divmod(len(x), width)
            plan.run(_ptr(x), _ptr(y), C.addressof(prime), blocks)
            for i in range(len(x) - tail, len(x)):
                x[i] = (x[i] + y[i]) % modulus
            return x.tolist()
    return [(i + j) % modulus for i, j in zip(x, y)]


def native_wildcard(text, pattern, wildcard):
    n, m = len(text), len(pattern)
    if not 0 < m <= n or n + m - 1 > 1 << 20:
        return None
    lib = _lib()
    if lib is None:
        return None
    # Explicit UTF-32LE preserves astral and unpaired surrogate code points.
    haystack = text.encode("utf-32-le", "surrogatepass")
    needle = pattern.encode("utf-32-le", "surrogatepass")
    marker = ord(wildcard) if isinstance(wildcard, str) and len(wildcard) == 1 else 0xffffffff
    offsets = array("I", [0]) * (n-m+1)
    count = lib.ax_wildcard(haystack, n, needle, m, marker, _ptr(offsets))
    return offsets[:count].tolist() if count >= 0 else None


def convolution(a, b):
    if not a or not b:
        return []
    size = len(a) + len(b) - 1
    if size > 1 << 20:
        raise ValueError("convolution exceeds transform bound")
    lib = _lib()
    if lib:
        x, y = array("I", (v % P for v in a)), array("I", (v % P for v in b))
        out = array("I", [0]) * size
        if lib.ax_convolve(_ptr(x), len(x), _ptr(y), len(y), _ptr(out)):
            return out.tolist()
    from .hijack_engines import ntt_convolve

    return ntt_convolve(a, b)
