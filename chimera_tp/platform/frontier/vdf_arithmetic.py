"""Optional OpenSSL acceleration for the public RSA-group verification equation."""

import ctypes
import os
import sys
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _library():
    if os.name == "nt":
        names = [Path(sys.base_prefix) / "DLLs" / "libcrypto-3.dll"]
    else:
        names = ["libcrypto.so.3", "libcrypto.so.1.1"]
    ptr = ctypes.c_void_p
    specs = {
        "BN_CTX_new": ([], ptr),
        "BN_CTX_free": ([ptr], None),
        "BN_new": ([], ptr),
        "BN_free": ([ptr], None),
        "BN_bin2bn": ([ctypes.c_char_p, ctypes.c_int, ptr], ptr),
        "BN_bn2binpad": ([ptr, ptr, ctypes.c_int], ctypes.c_int),
        "BN_mod_exp2_mont": ([ptr] * 8, ctypes.c_int),
        "BN_mod_exp_mont": ([ptr] * 6, ctypes.c_int),
        "BN_MONT_CTX_new": ([], ptr),
        "BN_MONT_CTX_free": ([ptr], None),
        "BN_MONT_CTX_set": ([ptr] * 3, ctypes.c_int),
    }
    for name in names:
        try:
            lib = ctypes.CDLL(str(name))
            for symbol, (args, result) in specs.items():
                func = getattr(lib, symbol)
                func.argtypes, func.restype = args, result
            return lib
        except (AttributeError, OSError):
            continue
    return None


def probable_prime(n, d, s, witnesses):
    """Test the same Fiat–Shamir witnesses on both backends; no challenge memoization."""
    lib = _library()
    if lib is None:
        for a in witnesses:
            x = pow(a, d, n)
            if not _accept_witness(x, n, s):
                return False
        return True
    ctx, mont = lib.BN_CTX_new(), lib.BN_MONT_CTX_new()
    numbers = []
    try:
        for _ in range(4):
            number = lib.BN_new()
            if not number:
                raise MemoryError("BIGNUM allocation failed")
            numbers.append(number)
        base, exp, mod, result = numbers
        size = (n.bit_length() + 7) // 8
        data = ctypes.create_string_buffer(size)
        if not ctx or not mont:
            raise MemoryError("Montgomery allocation failed")
        if not lib.BN_bin2bn(n.to_bytes(size, "big"), size, mod) or not lib.BN_bin2bn(
            d.to_bytes(size, "big"), size, exp
        ):
            raise MemoryError("BIGNUM input conversion failed")
        if lib.BN_MONT_CTX_set(mont, mod, ctx) != 1:
            raise ArithmeticError("invalid Montgomery modulus")
        for a in witnesses:
            if not lib.BN_bin2bn(a.to_bytes(size, "big"), size, base):
                raise MemoryError("BIGNUM base conversion failed")
            if lib.BN_mod_exp_mont(result, base, exp, mod, ctx, mont) != 1:
                raise ArithmeticError("BIGNUM witness exponentiation failed")
            if lib.BN_bn2binpad(result, data, size) != size:
                raise ArithmeticError("BIGNUM witness export failed")
            if not _accept_witness(int.from_bytes(data.raw, "big"), n, s):
                return False
        return True
    finally:
        for item in numbers:
            lib.BN_free(item)
        lib.BN_MONT_CTX_free(mont)
        lib.BN_CTX_free(ctx)


def _accept_witness(x, n, s):
    if x in (1, n - 1):
        return True
    for _ in range(s - 1):
        x = x * x % n
        if x == n - 1:
            return True
    return False


def power_product(a, p, b, q, modulus):
    """Return a**p * b**q modulo modulus. The verifier only supplies public integers."""
    lib = _library()
    if lib is None:
        return pow(a, p, modulus) * pow(b, q, modulus) % modulus
    handles = []
    ctx = lib.BN_CTX_new()
    out = lib.BN_new()
    try:
        if not ctx or not out:
            raise MemoryError("BIGNUM allocation failed")
        for integer in (a, p, b, q, modulus):
            value = integer.to_bytes(max(1, (integer.bit_length() + 7) // 8), "big")
            number = lib.BN_bin2bn(value, len(value), None)
            if not number:
                raise MemoryError("BIGNUM conversion failed")
            handles.append(number)
        if lib.BN_mod_exp2_mont(out, *handles, ctx, None) != 1:
            raise ArithmeticError("BIGNUM exponentiation failed")
        size = (modulus.bit_length() + 7) // 8
        data = ctypes.create_string_buffer(size)
        if lib.BN_bn2binpad(out, data, size) != size:
            raise ArithmeticError("BIGNUM export failed")
        return int.from_bytes(data.raw, "big")
    finally:
        for item in handles:
            lib.BN_free(item)
        lib.BN_free(out)
        lib.BN_CTX_free(ctx)
