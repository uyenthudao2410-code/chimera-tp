"""CHIMERA Sovereign Silicon-Stream: Reverse-Offload MoE Fabric, Direct-IO Streaming & Roofline Oracle.

100% lazy-loaded (0 B daemon startup RSS — Law 7 compliant).
Unifies:
  1. Rust native `_silicon_stream.dll` / `.so` (`FILE_FLAG_NO_BUFFERING`/`O_DIRECT`,
     AVX2+FMA3 GGUF `Q4_0` coalesced batch GEMM, lossless Progressive Bit-Plane `Q4_BP22`).
  2. `NvCudaPtxEngine` adaptive PTX (`sm_30` Kepler Quadro K4000 .. `sm_90` Hopper) Q4_0 GEMM
     + Dual Copy Engine full-duplex DMA benchmark with VIP AutoCAD focus guard.
  3. `ReverseOffloadRouter` & `run_full_silicon_evaluation()` — empirical roofline placement
     deciding between GPU-resident, PCIe weight-streaming, CPU Compute-Near-Weight Reverse-Offload,
     and Progressive 2-bit/4-bit direct-from-disk execution.
"""

from __future__ import annotations

import array
import ctypes
import hashlib
import math
import os
import platform
import random
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

Q4_BLOCK_ELEMS = 32
Q4_BLOCK_BYTES = 18
BP_PLANE_A_BYTES = 10
BP_PLANE_B_BYTES = 8
SECTOR_ALIGN = 4096


# ============================================================================
# Native ctypes structures & lazy loader
# ============================================================================

class _SiliconCapsC(ctypes.Structure):
    _fields_ = [
        ("isa_mask", ctypes.c_uint32),
        ("logical_cores", ctypes.c_uint32),
        ("q4_block_bytes", ctypes.c_uint32),
        ("bp_plane_a_bytes", ctypes.c_uint32),
        ("bp_plane_b_bytes", ctypes.c_uint32),
        ("sector_align", ctypes.c_uint32),
    ]


class _L3ProbeResultC(ctypes.Structure):
    _fields_ = [
        ("bytes_touched", ctypes.c_uint64),
        ("elapsed_ns", ctypes.c_uint64),
        ("effective_gbps", ctypes.c_double),
        ("checksum", ctypes.c_float),
    ]


class _ByteRangeC(ctypes.Structure):
    _fields_ = [
        ("offset", ctypes.c_uint64),
        ("length", ctypes.c_uint64),
    ]


class _DirectReadReportC(ctypes.Structure):
    _fields_ = [
        ("logical_bytes", ctypes.c_uint64),
        ("aligned_bytes", ctypes.c_uint64),
        ("raw_ranges", ctypes.c_uint32),
        ("coalesced_ops", ctypes.c_uint32),
        ("elapsed_ns", ctypes.c_uint64),
        ("checksum_fnv", ctypes.c_uint64),
        ("os_error", ctypes.c_uint32),
    ]


class _DualStreamReportC(ctypes.Structure):
    _fields_ = [
        ("bytes_a", ctypes.c_uint64),
        ("bytes_b", ctypes.c_uint64),
        ("elapsed_a_ns", ctypes.c_uint64),
        ("elapsed_b_ns", ctypes.c_uint64),
        ("wall_elapsed_ns", ctypes.c_uint64),
        ("os_error_a", ctypes.c_uint32),
        ("os_error_b", ctypes.c_uint32),
    ]


class _DirectBitplaneGemvReportC(ctypes.Structure):
    _fields_ = [
        ("bytes_read_disk", ctypes.c_uint64),
        ("io_elapsed_ns", ctypes.c_uint64),
        ("compute_elapsed_ns", ctypes.c_uint64),
        ("total_elapsed_ns", ctypes.c_uint64),
        ("tiles", ctypes.c_uint32),
        ("os_error", ctypes.c_uint32),
    ]


_LIB_LOCK = threading.Lock()
_LIB_HANDLE: ctypes.CDLL | None = None
_LIB_CHECKED = False


def _load_native() -> ctypes.CDLL | None:
    global _LIB_HANDLE, _LIB_CHECKED
    with _LIB_LOCK:
        if _LIB_CHECKED:
            return _LIB_HANDLE
        _LIB_CHECKED = True
        here = Path(__file__).resolve().parent
        repo = Path(__file__).resolve().parents[2]
        if os.name == "nt":
            candidates = [
                here / "_silicon_stream.dll",
                repo / "native" / "silicon_stream" / "target" / "release" / "silicon_stream.dll",
            ]
        else:
            candidates = [
                here / "_silicon_stream.so",
                repo / "native" / "silicon_stream" / "target" / "release" / "libsilicon_stream.so",
            ]
        for path in candidates:
            if not path.is_file():
                continue
            try:
                lib = ctypes.CDLL(str(path))
                _bind(lib)
                _LIB_HANDLE = lib
                return lib
            except (OSError, AttributeError):
                continue
        return None


def _bind(lib: ctypes.CDLL) -> None:
    c_vp = ctypes.c_void_p
    c_sz = ctypes.c_size_t
    c_u32 = ctypes.c_uint32
    c_u64 = ctypes.c_uint64
    c_i32 = ctypes.c_int32

    lib.chimera_silicon_caps.argtypes = [ctypes.POINTER(_SiliconCapsC)]
    lib.chimera_silicon_caps.restype = c_i32

    lib.chimera_q4_0_quantize.argtypes = [c_vp, c_sz, c_vp]
    lib.chimera_q4_0_quantize.restype = c_i32

    lib.chimera_bitplane_pack_from_q4.argtypes = [c_vp, c_sz, c_vp, c_vp]
    lib.chimera_bitplane_pack_from_q4.restype = c_i32

    lib.chimera_bitplane_unpack_to_q4.argtypes = [c_vp, c_vp, c_sz, c_vp]
    lib.chimera_bitplane_unpack_to_q4.restype = c_i32

    lib.chimera_q4_gemm_batch_mt.argtypes = [
        c_vp, c_vp, c_vp, c_sz, c_sz, c_sz, c_sz, ctypes.POINTER(c_u64)
    ]
    lib.chimera_q4_gemm_batch_mt.restype = c_i32

    lib.chimera_bitplane_gemv_mt.argtypes = [
        c_vp, c_vp, c_vp, c_vp, c_sz, c_sz, c_u32, c_sz, ctypes.POINTER(c_u64)
    ]
    lib.chimera_bitplane_gemv_mt.restype = c_i32

    lib.chimera_l3_draft_bench.argtypes = [c_sz, c_sz, c_sz, ctypes.POINTER(_L3ProbeResultC)]
    lib.chimera_l3_draft_bench.restype = c_i32

    lib.chimera_direct_read_ranges.argtypes = [
        ctypes.c_char_p, c_sz, ctypes.POINTER(_ByteRangeC), c_sz,
        c_u64, c_sz, c_u32, c_vp, c_sz, ctypes.POINTER(_DirectReadReportC)
    ]
    lib.chimera_direct_read_ranges.restype = c_i32

    lib.chimera_direct_dual_stream.argtypes = [
        ctypes.c_char_p, c_sz, c_u64,
        ctypes.c_char_p, c_sz, c_u64,
        c_sz, ctypes.POINTER(_DualStreamReportC),
    ]
    lib.chimera_direct_dual_stream.restype = c_i32

    lib.chimera_direct_bitplane_gemv.argtypes = [
        ctypes.c_char_p, c_sz, ctypes.c_char_p, c_sz,
        c_vp, c_vp, c_sz, c_sz, c_u32, c_sz,
        ctypes.POINTER(_DirectBitplaneGemvReportC),
    ]
    lib.chimera_direct_bitplane_gemv.restype = c_i32

    if hasattr(lib, "chimera_evict_page_cache"):
        lib.chimera_evict_page_cache.argtypes = [ctypes.c_char_p, c_sz]
        lib.chimera_evict_page_cache.restype = c_i32


# ============================================================================
# Pure-Python Exact Mathematical Oracles (fallback & differential parity)
# ============================================================================

def f16_to_f32_py(bits: int) -> float:
    return struct.unpack("<e", struct.pack("<H", bits & 0xFFFF))[0]


def f32_to_f16_py(val: float) -> int:
    return struct.unpack("<H", struct.pack("<e", float(val)))[0]


def q4_0_quantize_py(weights: list[float] | array.array) -> bytes:
    n = len(weights)
    if n % Q4_BLOCK_ELEMS != 0:
        raise ValueError("weight count must be a multiple of 32")
    nb = n // Q4_BLOCK_ELEMS
    out = bytearray(nb * Q4_BLOCK_BYTES)
    for b in range(nb):
        blk = weights[b * 32 : (b + 1) * 32]
        max_val = max(blk, key=abs)
        d = max_val / -8.0
        inv_d = (1.0 / d) if d != 0.0 else 0.0
        off = b * Q4_BLOCK_BYTES
        struct.pack_into("<H", out, off, f32_to_f16_py(d))
        for j in range(16):
            q0 = max(0, min(15, int(blk[j] * inv_d + 8.5)))
            q1 = max(0, min(15, int(blk[j + 16] * inv_d + 8.5)))
            out[off + 2 + j] = q0 | (q1 << 4)
    return bytes(out)


def q4_0_gemm_py(
    w_q4: bytes | bytearray,
    x_f32: list[float] | array.array,
    rows: int,
    cols: int,
    batch: int = 1,
) -> list[float]:
    nb = cols // Q4_BLOCK_ELEMS
    row_bytes = nb * Q4_BLOCK_BYTES
    out = [0.0] * (batch * rows)
    for bi in range(batch):
        xb = x_f32[bi * cols : (bi + 1) * cols]
        for r in range(rows):
            acc = 0.0
            r_off = r * row_bytes
            for b in range(nb):
                off = r_off + b * Q4_BLOCK_BYTES
                d = f16_to_f32_py(w_q4[off] | (w_q4[off + 1] << 8))
                s = 0.0
                x_off = b * 32
                for j in range(16):
                    byte = w_q4[off + 2 + j]
                    s += ((byte & 0x0F) - 8) * xb[x_off + j] + (((byte >> 4) & 0x0F) - 8) * xb[x_off + j + 16]
                acc += s * d
            out[bi * rows + r] = acc
    return out


# ============================================================================
# Public High-Level API (Native + Exact Fallback)
# ============================================================================

def silicon_caps() -> dict[str, Any]:
    lib = _load_native()
    if lib is None:
        return {
            "native_loaded": False,
            "arch": platform.machine(),
            "logical_cores": os.cpu_count() or 1,
            "avx2": False,
            "fma": False,
            "f16c": False,
            "avx512f": False,
            "avx512vnni": False,
            "gfni": False,
            "popcnt": False,
        }
    c = _SiliconCapsC()
    lib.chimera_silicon_caps(ctypes.byref(c))
    m = int(c.isa_mask)
    return {
        "native_loaded": True,
        "arch": platform.machine(),
        "logical_cores": int(c.logical_cores),
        "avx2": bool(m & (1 << 0)),
        "fma": bool(m & (1 << 1)),
        "f16c": bool(m & (1 << 2)),
        "avx512f": bool(m & (1 << 3)),
        "avx512vnni": bool(m & (1 << 4)),
        "gfni": bool(m & (1 << 5)),
        "popcnt": bool(m & (1 << 6)),
        "q4_block_bytes": int(c.q4_block_bytes),
        "bp_plane_a_bytes": int(c.bp_plane_a_bytes),
        "bp_plane_b_bytes": int(c.bp_plane_b_bytes),
        "sector_align": int(c.sector_align),
    }


def q4_0_quantize(weights_f32: array.array | bytes | list[float]) -> bytes:
    if isinstance(weights_f32, (bytes, bytearray, memoryview)):
        raw = bytes(weights_f32)
        n = len(raw) // 4
        arr = array.array("f")
        arr.frombytes(raw)
    elif isinstance(weights_f32, array.array) and weights_f32.typecode == "f":
        arr = weights_f32
        n = len(arr)
    else:
        arr = array.array("f", weights_f32)
        n = len(arr)
    if n % Q4_BLOCK_ELEMS != 0:
        raise ValueError("weight count must be a multiple of 32")
    lib = _load_native()
    if lib is None:
        return q4_0_quantize_py(arr)
    nb = n // Q4_BLOCK_ELEMS
    dst = ctypes.create_string_buffer(nb * Q4_BLOCK_BYTES)
    rc = lib.chimera_q4_0_quantize(arr.buffer_info()[0], n, dst)
    if rc != 0:
        raise RuntimeError(f"chimera_q4_0_quantize failed: {rc}")
    return dst.raw


def bitplane_pack_from_q4(w_q4: bytes | bytearray) -> tuple[bytes, bytes]:
    if len(w_q4) % Q4_BLOCK_BYTES != 0:
        raise ValueError("w_q4 length must be a multiple of 18 bytes")
    nb = len(w_q4) // Q4_BLOCK_BYTES
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    src = ctypes.create_string_buffer(bytes(w_q4), len(w_q4))
    pa = ctypes.create_string_buffer(nb * BP_PLANE_A_BYTES)
    pb = ctypes.create_string_buffer(nb * BP_PLANE_B_BYTES)
    rc = lib.chimera_bitplane_pack_from_q4(src, nb, pa, pb)
    if rc != 0:
        raise RuntimeError(f"chimera_bitplane_pack_from_q4 failed: {rc}")
    return pa.raw, pb.raw


def bitplane_unpack_to_q4(plane_a: bytes | bytearray, plane_b: bytes | bytearray) -> bytes:
    if len(plane_a) % BP_PLANE_A_BYTES != 0:
        raise ValueError("plane_a length must be a multiple of 10 bytes")
    nb = len(plane_a) // BP_PLANE_A_BYTES
    if len(plane_b) != nb * BP_PLANE_B_BYTES:
        raise ValueError("plane_b length mismatch")
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    sa = ctypes.create_string_buffer(bytes(plane_a), len(plane_a))
    sb = ctypes.create_string_buffer(bytes(plane_b), len(plane_b))
    dst = ctypes.create_string_buffer(nb * Q4_BLOCK_BYTES)
    rc = lib.chimera_bitplane_unpack_to_q4(sa, sb, nb, dst)
    if rc != 0:
        raise RuntimeError(f"chimera_bitplane_unpack_to_q4 failed: {rc}")
    return dst.raw


def q4_gemm_batch(
    w_q4: bytes | bytearray,
    x_f32: bytes | bytearray | array.array,
    *,
    rows: int,
    cols: int,
    batch: int = 1,
    max_threads: int = 0,
) -> dict[str, Any]:
    lib = _load_native()
    if isinstance(x_f32, array.array):
        x_bytes = x_f32.tobytes()
    else:
        x_bytes = bytes(x_f32)
    nb = cols // Q4_BLOCK_ELEMS
    w_bytes = rows * nb * Q4_BLOCK_BYTES
    if lib is None:
        t0 = time.perf_counter()
        xa = array.array("f")
        xa.frombytes(x_bytes)
        vals = q4_0_gemm_py(w_q4, xa, rows, cols, batch)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        out_arr = array.array("f", vals)
        return {
            "ok": True,
            "backend": "python_scalar",
            "elapsed_ms": round(elapsed_ms, 4),
            "effective_gbps": round((w_bytes / 1e9) / max(1e-9, elapsed_ms / 1000.0), 2),
            "out_f32_bytes": out_arr.tobytes(),
        }
    cw = (ctypes.c_char * w_bytes).from_buffer_copy(memoryview(w_q4)[:w_bytes])
    cx = (ctypes.c_char * (batch * cols * 4)).from_buffer_copy(memoryview(x_bytes)[: batch * cols * 4])
    cy = ctypes.create_string_buffer(batch * rows * 4)
    ns = ctypes.c_uint64(0)
    rc = lib.chimera_q4_gemm_batch_mt(cw, cx, cy, rows, cols, batch, max_threads, ctypes.byref(ns))
    if rc != 0:
        raise RuntimeError(f"chimera_q4_gemm_batch_mt failed: {rc}")
    elapsed_ms = ns.value / 1e6
    return {
        "ok": True,
        "backend": "rust_avx2_fma3",
        "rows": rows,
        "cols": cols,
        "batch": batch,
        "weight_bytes": w_bytes,
        "elapsed_ms": round(elapsed_ms, 4),
        "ms_per_token": round(elapsed_ms / batch, 4),
        "effective_gbps": round((w_bytes / 1e9) / max(1e-9, elapsed_ms / 1000.0), 2),
        "effective_token_bw_gbps": round(((w_bytes * batch) / 1e9) / max(1e-9, elapsed_ms / 1000.0), 2),
        "out_f32_bytes": cy.raw,
    }


def bitplane_gemv(
    plane_a: bytes | bytearray,
    plane_b: bytes | bytearray | None,
    x_f32: bytes | bytearray | array.array,
    *,
    rows: int,
    cols: int,
    precision_bits: int = 4,
    max_threads: int = 0,
) -> dict[str, Any]:
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    x_bytes = x_f32.tobytes() if isinstance(x_f32, array.array) else bytes(x_f32)
    nb = cols // Q4_BLOCK_ELEMS
    pa_bytes = rows * nb * BP_PLANE_A_BYTES
    pb_bytes = rows * nb * BP_PLANE_B_BYTES
    ca = (ctypes.c_char * pa_bytes).from_buffer_copy(memoryview(plane_a)[:pa_bytes])
    cb = (
        (ctypes.c_char * pb_bytes).from_buffer_copy(memoryview(plane_b)[:pb_bytes])
        if (precision_bits == 4 and plane_b is not None)
        else None
    )
    cx = (ctypes.c_char * (cols * 4)).from_buffer_copy(memoryview(x_bytes)[: cols * 4])
    cy = ctypes.create_string_buffer(rows * 4)
    ns = ctypes.c_uint64(0)
    rc = lib.chimera_bitplane_gemv_mt(
        ca, cb, cx, cy, rows, cols, int(precision_bits), max_threads, ctypes.byref(ns)
    )
    if rc != 0:
        raise RuntimeError(f"chimera_bitplane_gemv_mt failed: {rc}")
    elapsed_ms = ns.value / 1e6
    bytes_read = pa_bytes if precision_bits == 2 else (pa_bytes + pb_bytes)
    return {
        "ok": True,
        "precision_bits": int(precision_bits),
        "bytes_read": bytes_read,
        "elapsed_ms": round(elapsed_ms, 4),
        "effective_gbps": round((bytes_read / 1e9) / max(1e-9, elapsed_ms / 1000.0), 2),
        "out_f32_bytes": cy.raw,
    }


def direct_read_ranges(
    path: str | Path,
    ranges: list[tuple[int, int]],
    *,
    gap_merge_bytes: int = 65536,
    chunk_bytes: int = 2 * 1024 * 1024,
    random_access: bool = False,
    capture_bytes: bool = False,
) -> dict[str, Any]:
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    p_bytes = str(Path(path)).encode("utf-8")
    arr = (_ByteRangeC * len(ranges))(*(_ByteRangeC(int(o), int(l)) for o, l in ranges))
    total_req = sum(max(0, int(l)) for _, l in ranges)
    out_buf = ctypes.create_string_buffer(total_req) if (capture_bytes and total_req > 0) else None
    rep = _DirectReadReportC()
    rc = lib.chimera_direct_read_ranges(
        p_bytes,
        len(p_bytes),
        arr,
        len(ranges),
        int(gap_merge_bytes),
        int(chunk_bytes),
        1 if random_access else 0,
        out_buf,
        total_req if out_buf is not None else 0,
        ctypes.byref(rep),
    )
    elapsed_ms = rep.elapsed_ns / 1e6
    mb_logical = rep.logical_bytes / (1024.0 * 1024.0)
    mb_aligned = rep.aligned_bytes / (1024.0 * 1024.0)
    res: dict[str, Any] = {
        "ok": rc == 0 and rep.os_error == 0,
        "rc": int(rc),
        "os_error": int(rep.os_error),
        "logical_bytes": int(rep.logical_bytes),
        "aligned_bytes": int(rep.aligned_bytes),
        "raw_ranges": int(rep.raw_ranges),
        "coalesced_ops": int(rep.coalesced_ops),
        "elapsed_ms": round(elapsed_ms, 3),
        "throughput_logical_mbs": round(mb_logical / max(1e-9, elapsed_ms / 1000.0), 2),
        "throughput_aligned_mbs": round(mb_aligned / max(1e-9, elapsed_ms / 1000.0), 2),
        "checksum_fnv": f"0x{rep.checksum_fnv:016x}",
    }
    if out_buf is not None:
        res["data"] = out_buf.raw[: rep.logical_bytes]
    return res


def direct_dual_stream(
    path_a: str | Path,
    bytes_a: int,
    path_b: str | Path,
    bytes_b: int,
    *,
    chunk_bytes: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    pa = str(Path(path_a)).encode("utf-8")
    pb = str(Path(path_b)).encode("utf-8")
    rep = _DualStreamReportC()
    rc = lib.chimera_direct_dual_stream(
        pa, len(pa), int(bytes_a), pb, len(pb), int(bytes_b), int(chunk_bytes), ctypes.byref(rep)
    )
    wall_s = max(1e-9, rep.wall_elapsed_ns / 1e9)
    a_s = max(1e-9, rep.elapsed_a_ns / 1e9)
    b_s = max(1e-9, rep.elapsed_b_ns / 1e9)
    a_mb = rep.bytes_a / (1024.0 * 1024.0)
    b_mb = rep.bytes_b / (1024.0 * 1024.0)
    return {
        "ok": rc == 0,
        "os_error_a": int(rep.os_error_a),
        "os_error_b": int(rep.os_error_b),
        "drive_a_mb": round(a_mb, 2),
        "drive_b_mb": round(b_mb, 2),
        "drive_a_mbs": round(a_mb / a_s, 2),
        "drive_b_mbs": round(b_mb / b_s, 2),
        "wall_ms": round(wall_s * 1000.0, 2),
        "aggregate_mbs": round((a_mb + b_mb) / wall_s, 2),
    }


def direct_bitplane_gemv_from_disk(
    path_plane_a: str | Path,
    path_plane_b: str | Path | None,
    x_f32: bytes | bytearray | array.array,
    *,
    rows: int,
    cols: int,
    precision_bits: int = 4,
    max_threads: int = 0,
) -> dict[str, Any]:
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    pa = str(Path(path_plane_a)).encode("utf-8")
    pb = str(Path(path_plane_b)).encode("utf-8") if (precision_bits == 4 and path_plane_b) else b""
    x_bytes = x_f32.tobytes() if isinstance(x_f32, array.array) else bytes(x_f32)
    cx = (ctypes.c_char * (cols * 4)).from_buffer_copy(memoryview(x_bytes)[: cols * 4])
    cy = ctypes.create_string_buffer(rows * 4)
    rep = _DirectBitplaneGemvReportC()
    rc = lib.chimera_direct_bitplane_gemv(
        pa,
        len(pa),
        pb if pb else None,
        len(pb),
        cx,
        cy,
        rows,
        cols,
        int(precision_bits),
        max_threads,
        ctypes.byref(rep),
    )
    total_ms = rep.total_elapsed_ns / 1e6
    io_ms = rep.io_elapsed_ns / 1e6
    comp_ms = rep.compute_elapsed_ns / 1e6
    mb_disk = rep.bytes_read_disk / (1024.0 * 1024.0)
    return {
        "ok": rc == 0 and rep.os_error == 0,
        "rc": int(rc),
        "os_error": int(rep.os_error),
        "precision_bits": int(precision_bits),
        "bytes_read_disk": int(rep.bytes_read_disk),
        "tiles": int(rep.tiles),
        "io_ms": round(io_ms, 3),
        "compute_ms": round(comp_ms, 3),
        "total_ms": round(total_ms, 3),
        "disk_mbs": round(mb_disk / max(1e-9, io_ms / 1000.0), 2),
        "end_to_end_mbs": round(mb_disk / max(1e-9, total_ms / 1000.0), 2),
        "out_f32_bytes": cy.raw,
    }


def l3_draft_bench(working_set_bytes: int, passes: int = 8, max_threads: int = 0) -> dict[str, Any]:
    lib = _load_native()
    if lib is None:
        raise RuntimeError("_silicon_stream native library unavailable")
    res = _L3ProbeResultC()
    rc = lib.chimera_l3_draft_bench(int(working_set_bytes), int(passes), int(max_threads), ctypes.byref(res))
    if rc != 0:
        raise RuntimeError(f"chimera_l3_draft_bench failed: {rc}")
    return {
        "working_set_mib": round(working_set_bytes / (1024.0 * 1024.0), 2),
        "passes": int(passes),
        "bytes_touched": int(res.bytes_touched),
        "elapsed_ms": round(res.elapsed_ns / 1e6, 3),
        "effective_gbps": round(float(res.effective_gbps), 2),
    }


# ============================================================================
# Reverse-Offload Roofline Router (Organ 2 + Organ 4)
# ============================================================================

class ReverseOffloadRouter:
    """Empirical silicon placement router grounded in measured hardware roofline.

    Decides per MoE expert invocation between:
      - `gpu_resident`: Hot expert pinned in VRAM (GDDR5/GDDR6)
      - `cpu_reverse_offload_q4`: Cold expert stays in RAM; send tiny activation vector to CPU
      - `cpu_reverse_offload_bp2`: Low-surprise cold expert streams 2-bit Plane-A only
      - `gpu_pcie_stream`: Magnitude-style weight push over PCIe (only wins at large batch sizes)
    """

    def __init__(
        self,
        *,
        gpu_resident_gbps: float = 80.0,
        gpu_pcie_h2d_gbps: float = 6.0,
        gpu_launch_ms: float = 0.08,
        cpu_q4_batch1_gbps: float = 25.0,
        cpu_q4_batch_scale: dict[int, float] | None = None,
        disk_ssd_mbs: float = 500.0,
        surprise_threshold_bp2: float = 0.35,
    ) -> None:
        self.gpu_resident_gbps = max(1.0, float(gpu_resident_gbps))
        self.gpu_pcie_h2d_gbps = max(0.5, float(gpu_pcie_h2d_gbps))
        self.gpu_launch_ms = max(0.0, float(gpu_launch_ms))
        self.cpu_q4_batch1_gbps = max(1.0, float(cpu_q4_batch1_gbps))
        # Relative cost multiplier for batched compute relative to batch=1
        self.cpu_q4_batch_scale = dict(cpu_q4_batch_scale or {1: 1.0, 2: 1.12, 4: 1.32, 6: 1.55, 8: 1.85})
        self.disk_ssd_mbs = max(50.0, float(disk_ssd_mbs))
        self.surprise_threshold_bp2 = float(surprise_threshold_bp2)

    def _batch_time_factor(self, batch_size: int) -> float:
        b = max(1, int(batch_size))
        if b in self.cpu_q4_batch_scale:
            return self.cpu_q4_batch_scale[b]
        keys = sorted(self.cpu_q4_batch_scale)
        if b > keys[-1]:
            return self.cpu_q4_batch_scale[keys[-1]] * (b / keys[-1])
        return 1.0 + 0.12 * (b - 1)

    def route_expert(
        self,
        expert_bytes: int,
        *,
        batch_size: int = 1,
        resident_in_vram: bool = False,
        surprise_score: float = 1.0,
        vip_gpu_focused: bool = False,
        storage_tier: str = "ram",
    ) -> dict[str, Any]:
        gb = max(1, int(expert_bytes)) / 1e9
        mb = max(1, int(expert_bytes)) / (1024.0 * 1024.0)
        b = max(1, int(batch_size))
        disk_read_q4_ms = (mb / self.disk_ssd_mbs) * 1000.0 if storage_tier == "ssd" else 0.0
        disk_read_bp2_ms = disk_read_q4_ms * (BP_PLANE_A_BYTES / Q4_BLOCK_BYTES)

        cpu_q4_ms = ((gb / self.cpu_q4_batch1_gbps) * 1000.0) * self._batch_time_factor(b) + disk_read_q4_ms
        cpu_bp2_ms = (
            ((gb * (BP_PLANE_A_BYTES / Q4_BLOCK_BYTES)) / self.cpu_q4_batch1_gbps) * 1000.0
            * self._batch_time_factor(b)
            + disk_read_bp2_ms
        )

        # Law 2 / AutoCAD VIP Focus Guard: never touch GPU VRAM while VIP app is focused
        if vip_gpu_focused:
            if surprise_score < self.surprise_threshold_bp2:
                return {
                    "route": "cpu_reverse_offload_bp2",
                    "reason": "vip_gpu_yield_low_surprise",
                    "predicted_ms": round(cpu_bp2_ms, 4),
                    "cpu_q4_ms": round(cpu_q4_ms, 4),
                    "cpu_bp2_ms": round(cpu_bp2_ms, 4),
                }
            return {
                "route": "cpu_reverse_offload_q4",
                "reason": "vip_gpu_yield",
                "predicted_ms": round(cpu_q4_ms, 4),
                "cpu_q4_ms": round(cpu_q4_ms, 4),
            }

        gpu_kernel_ms = self.gpu_launch_ms + (gb / self.gpu_resident_gbps) * 1000.0 * (1.0 + 0.08 * (b - 1))
        gpu_pcie_ms = disk_read_q4_ms + (gb / self.gpu_pcie_h2d_gbps) * 1000.0 + gpu_kernel_ms

        if resident_in_vram:
            return {
                "route": "gpu_resident",
                "reason": "hot_expert_in_vram",
                "predicted_ms": round(gpu_kernel_ms, 4),
                "gpu_resident_ms": round(gpu_kernel_ms, 4),
                "cpu_q4_ms": round(cpu_q4_ms, 4),
            }

        if surprise_score < self.surprise_threshold_bp2 and cpu_bp2_ms <= gpu_pcie_ms:
            return {
                "route": "cpu_reverse_offload_bp2",
                "reason": "low_surprise_progressive_2bit",
                "predicted_ms": round(cpu_bp2_ms, 4),
                "gpu_pcie_stream_ms": round(gpu_pcie_ms, 4),
                "cpu_q4_ms": round(cpu_q4_ms, 4),
                "cpu_bp2_ms": round(cpu_bp2_ms, 4),
                "speedup_vs_pcie_stream": round(gpu_pcie_ms / max(1e-6, cpu_bp2_ms), 2),
            }

        if cpu_q4_ms <= gpu_pcie_ms:
            return {
                "route": "cpu_reverse_offload_q4",
                "reason": "compute_near_weight_beats_pcie",
                "predicted_ms": round(cpu_q4_ms, 4),
                "gpu_pcie_stream_ms": round(gpu_pcie_ms, 4),
                "cpu_q4_ms": round(cpu_q4_ms, 4),
                "speedup_vs_pcie_stream": round(gpu_pcie_ms / max(1e-6, cpu_q4_ms), 2),
            }

        return {
            "route": "gpu_pcie_stream",
            "reason": "large_batch_amortizes_pcie",
            "predicted_ms": round(gpu_pcie_ms, 4),
            "gpu_pcie_stream_ms": round(gpu_pcie_ms, 4),
            "cpu_q4_ms": round(cpu_q4_ms, 4),
        }


# ============================================================================
# Full Empirical Hardware Evaluation Harness
# ============================================================================

def _vec_stats(ref: list[float], cand: list[float]) -> dict[str, float]:
    max_abs = 0.0
    sq_err = 0.0
    dot = 0.0
    n_ref = 0.0
    n_cand = 0.0
    for a, b in zip(ref, cand):
        diff = abs(a - b)
        if diff > max_abs:
            max_abs = diff
        sq_err += diff * diff
        dot += a * b
        n_ref += a * a
        n_cand += b * b
    rmse = math.sqrt(sq_err / max(1, len(ref)))
    cos = dot / max(1e-12, math.sqrt(n_ref) * math.sqrt(n_cand))
    return {"max_abs_err": round(max_abs, 6), "rmse": round(rmse, 6), "cosine_sim": round(cos, 6)}


def _bytes_to_f32_list(raw: bytes) -> list[float]:
    a = array.array("f")
    a.frombytes(raw)
    return list(a)


def _process_rss_mb() -> float:
    if os.name == "nt":
        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        try:
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.argtypes = []
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), ctypes.c_uint32]
            k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 2)
        except Exception:
            pass
    else:
        try:
            for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 2)
        except OSError:
            pass
    return 0.0


def evict_page_cache(path: str | Path) -> bool:
    """Linux POSIX_FADV_DONTNEED eviction so cold scans never pollute svhome RAM / zram0."""
    lib = _load_native()
    if lib is None or not hasattr(lib, "chimera_evict_page_cache"):
        return False
    p = str(Path(path)).encode("utf-8")
    return lib.chimera_evict_page_cache(p, len(p)) == 0


def evict_tree_page_cache(
    root: str | Path,
    *,
    min_bytes: int = 65536,
    max_files: int = 20000,
) -> dict[str, Any]:
    """Non-destructively drop cold files under `root` from Linux Page Cache (0 disk writes)."""
    t0 = time.perf_counter()
    root_p = Path(root).expanduser()
    if not root_p.exists():
        return {"ok": False, "error": "path_not_found", "path": str(root_p)}
    lib = _load_native()
    if lib is None or not hasattr(lib, "chimera_evict_page_cache"):
        return {"ok": False, "supported": False, "path": str(root_p)}
    evicted = 0
    bytes_total = 0
    scanned = 0
    if root_p.is_file():
        sz = root_p.stat().st_size
        if evict_page_cache(root_p):
            evicted = 1
            bytes_total = sz
        scanned = 1
    else:
        for dirpath, _, filenames in os.walk(root_p):
            for fn in filenames:
                if scanned >= max_files:
                    break
                scanned += 1
                fp = os.path.join(dirpath, fn)
                try:
                    st = os.lstat(fp)
                    if st.st_size >= min_bytes and evict_page_cache(fp):
                        evicted += 1
                        bytes_total += int(st.st_size)
                except OSError:
                    continue
            if scanned >= max_files:
                break
    return {
        "ok": True,
        "path": str(root_p),
        "scanned": scanned,
        "evicted_files": evicted,
        "evicted_mb": round(bytes_total / (1024.0 * 1024.0), 2),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


class SiliconExocortexEngine:
    """Lazy-loaded Organ 2/4 Sovereign Silicon & LAN Exocortex Controller (0 B boot RSS)."""

    def __init__(self, *, node_name: str = "local", exocortex_peer_url: str | None = None) -> None:
        self.node_name = node_name
        self.exocortex_peer_url = (
            str(exocortex_peer_url).rstrip("/")
            if exocortex_peer_url
            else os.environ.get("CHIMERA_EXOCORTEX_URL", "").strip().rstrip("/")
        )
        self._lock = threading.Lock()
        self._router = ReverseOffloadRouter()
        self._blob_cache: dict[str, bytes] = {}
        self._blob_cache_max_bytes = 32 * 1024 * 1024  # 32 MiB hard ceiling (Law 7 safe)
        self._blob_cache_bytes = 0
        self._stats = {"gemm_local": 0, "gemm_remote": 0, "evict_calls": 0, "blob_puts": 0, "blob_gets": 0}

    def status(self) -> dict[str, Any]:
        caps = silicon_caps()
        gpu_limits: dict[str, Any] = {"available": False}
        try:
            from .nvcuda_ptx import NvCudaPtxEngine

            gpu_limits = NvCudaPtxEngine(lease_ttl_s=2.0).probe_silicon_limits()
        except Exception:
            pass
        return {
            "ok": True,
            "node": self.node_name,
            "silicon_caps": caps,
            "gpu_limits": gpu_limits,
            "exocortex_peer_url": self.exocortex_peer_url or None,
            "blob_cache_mb": round(self._blob_cache_bytes / (1024.0 * 1024.0), 2),
            "stats": dict(self._stats),
            "process_rss_mb": _process_rss_mb(),
        }

    def route(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "decision": self._router.route_expert(
                int(payload.get("expert_bytes") or 9 * 1024 * 1024),
                batch_size=int(payload.get("batch_size") or 1),
                resident_in_vram=bool(payload.get("resident_in_vram", False)),
                surprise_score=float(payload.get("surprise_score", 1.0)),
                vip_gpu_focused=bool(payload.get("vip_gpu_focused", False)),
                storage_tier=str(payload.get("storage_tier") or "ram"),
            ),
        }

    def evict_cache(self, payload: dict[str, Any]) -> dict[str, Any]:
        path = str(payload.get("path") or "").strip()
        if not path:
            return {"ok": False, "error": "missing_path"}
        res = evict_tree_page_cache(
            path,
            min_bytes=int(payload.get("min_bytes") or 65536),
            max_files=int(payload.get("max_files") or 20000),
        )
        with self._lock:
            self._stats["evict_calls"] += 1
        return res

    def exocortex_gemm(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run Q4_0 batched GEMM on remote LAN Exocortex (if configured & reachable) or local AVX2."""
        import base64
        import json as _json
        import urllib.request as _ur

        rows = int(payload.get("rows") or 0)
        cols = int(payload.get("cols") or 0)
        batch = int(payload.get("batch") or 1)
        w_b64 = str(payload.get("w_q4_b64") or "")
        x_b64 = str(payload.get("x_f32_b64") or "")
        allow_remote = bool(payload.get("allow_remote", True))
        if rows <= 0 or cols <= 0 or (cols % 32) != 0 or not w_b64 or not x_b64:
            return {"ok": False, "error": "invalid_gemm_payload"}

        if allow_remote and self.exocortex_peer_url:
            try:
                fwd = dict(payload, allow_remote=False)
                raw = _json.dumps(fwd).encode("utf-8")
                req = _ur.Request(
                    f"{self.exocortex_peer_url}/v1/silicon/stream/gemm",
                    data=raw,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                opener = _ur.build_opener(_ur.ProxyHandler({}))
                with opener.open(req, timeout=4.0) as resp:
                    data = _json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("ok"):
                    with self._lock:
                        self._stats["gemm_remote"] += 1
                    data["served_via"] = f"lan_exocortex:{self.exocortex_peer_url}"
                    return data
            except Exception:
                pass  # Fail-open to local AVX2 immediately

        w_bytes = base64.b64decode(w_b64)
        x_bytes = base64.b64decode(x_b64)
        res = q4_gemm_batch(
            w_bytes,
            x_bytes,
            rows=rows,
            cols=cols,
            batch=batch,
            max_threads=int(payload.get("max_threads") or 0),
        )
        out_b64 = base64.b64encode(res.pop("out_f32_bytes")).decode("ascii")
        with self._lock:
            self._stats["gemm_local"] += 1
        res["out_f32_b64"] = out_b64
        res["served_via"] = f"local:{self.node_name}"
        return res

    def blob_put(self, key: str, raw: bytes) -> dict[str, Any]:
        import zlib

        comp = zlib.compress(raw, level=1)
        if len(comp) > self._blob_cache_max_bytes:
            return {"ok": False, "error": "blob_exceeds_32mib_cap"}
        with self._lock:
            old = self._blob_cache.pop(key, None)
            if old is not None:
                self._blob_cache_bytes -= len(old)
            while self._blob_cache and (self._blob_cache_bytes + len(comp)) > self._blob_cache_max_bytes:
                _, evicted = self._blob_cache.popitem()
                self._blob_cache_bytes -= len(evicted)
            self._blob_cache[key] = comp
            self._blob_cache_bytes += len(comp)
            self._stats["blob_puts"] += 1
        return {
            "ok": True,
            "key": key,
            "raw_bytes": len(raw),
            "compressed_bytes": len(comp),
            "ratio": round(len(raw) / max(1, len(comp)), 2),
        }

    def blob_get(self, key: str) -> dict[str, Any]:
        import base64
        import zlib

        with self._lock:
            comp = self._blob_cache.get(key)
            self._stats["blob_gets"] += 1
        if comp is None:
            return {"ok": False, "found": False, "key": key}
        raw = zlib.decompress(comp)
        return {
            "ok": True,
            "found": True,
            "key": key,
            "raw_bytes": len(raw),
            "data_b64": base64.b64encode(raw).decode("ascii"),
        }


def run_full_silicon_evaluation(
    *,
    ssd_dir: str | Path | None = None,
    hdd_dir: str | Path | None = None,
    io_size_mb: int = 128,
    max_cpu_threads: int = 0,
) -> dict[str, Any]:
    """Run complete real-hardware evaluation across CPU, GPU (PTX sm_30..sm_90), L3, and Direct-IO drives."""
    from .nvcuda_ptx import NvCudaPtxEngine

    caps = silicon_caps()
    gpu = NvCudaPtxEngine(lease_ttl_s=5.0)
    gpu_limits = gpu.probe_silicon_limits()
    rss_start_mb = _process_rss_mb()

    # 1. Exact Differential Numerical Parity (Python FP32 == Rust AVX2 Q4 == Bit-Plane 4-bit == GPU PTX)
    rng = random.Random(20261206)
    p_rows, p_cols, p_batch = 128, 256, 6
    w_f32_parity = array.array("f", (rng.gauss(0.0, 0.35) for _ in range(p_rows * p_cols)))
    x_f32_parity = array.array("f", (rng.gauss(0.0, 0.5) for _ in range(p_batch * p_cols)))
    w_q4_parity = q4_0_quantize(w_f32_parity)
    pa_parity, pb_parity = bitplane_pack_from_q4(w_q4_parity)
    w_q4_roundtrip = bitplane_unpack_to_q4(pa_parity, pb_parity)

    py_ref = q4_0_gemm_py(w_q4_parity, x_f32_parity, p_rows, p_cols, p_batch)
    cpu_q4_res = q4_gemm_batch(w_q4_parity, x_f32_parity, rows=p_rows, cols=p_cols, batch=p_batch)
    cpu_q4_vec = _bytes_to_f32_list(cpu_q4_res["out_f32_bytes"])

    bp4_res = bitplane_gemv(pa_parity, pb_parity, x_f32_parity[:p_cols], rows=p_rows, cols=p_cols, precision_bits=4)
    bp2_res = bitplane_gemv(pa_parity, None, x_f32_parity[:p_cols], rows=p_rows, cols=p_cols, precision_bits=2)
    bp4_vec = _bytes_to_f32_list(bp4_res["out_f32_bytes"])
    bp2_vec = _bytes_to_f32_list(bp2_res["out_f32_bytes"])

    parity: dict[str, Any] = {
        "bitplane_lossless_sha256_exact": w_q4_roundtrip == w_q4_parity,
        "cpu_avx2_vs_python_batch6": _vec_stats(py_ref, cpu_q4_vec),
        "bitplane4_vs_python_batch1": _vec_stats(py_ref[:p_rows], bp4_vec),
        "bitplane2_vs_q4_accuracy": _vec_stats(py_ref[:p_rows], bp2_vec),
    }

    gpu_parity_ok = False
    dma_report: dict[str, Any] = {"available": False}
    if gpu_limits.get("available"):
        gpu_p = gpu.run_q4_gemm_batch_kernel(
            w_q4_parity, x_f32_parity.tobytes(), rows=p_rows, cols=p_cols, batch=p_batch, use_lease=True
        )
        gpu_vec = _bytes_to_f32_list(gpu_p["out_f32_bytes"])
        st = _vec_stats(py_ref, gpu_vec)
        parity["gpu_ptx_vs_python_batch6"] = st
        gpu_parity_ok = st["max_abs_err"] < 1e-3
        dma_report = gpu.benchmark_dual_dma_overlap(chunk_mb=16, repeats=6, use_lease=True)

    # 2. Reverse-Offload Crossover Matrix on Realistic MoE Expert Dimensions
    #    - 2048 x 4096 (Q4_0 = 4.50 MiB -> typical Qwen3-30B-A3B / DeepSeek-Lite expert)
    #    - 4096 x 4096 (Q4_0 = 9.00 MiB -> typical Mixtral / 30B projection)
    #    - 4096 x 11008 (Q4_0 = 24.19 MiB -> large 70B-class FFN expert)
    shapes = [
        ("moe_small_2048x4096", 2048, 4096),
        ("moe_mid_4096x4096", 4096, 4096),
        ("moe_large_4096x11008", 4096, 11008),
    ]
    crossover_matrix: list[dict[str, Any]] = []
    for label, rows, cols in shapes:
        nb = cols // Q4_BLOCK_ELEMS
        w_bytes = rows * nb * Q4_BLOCK_BYTES
        # Fast deterministic Q4 payload with valid f16 scale (0x2800 = 0.03125)
        pat = bytearray(Q4_BLOCK_BYTES)
        pat[0], pat[1] = 0x00, 0x28
        for j in range(16):
            pat[2 + j] = ((j * 17 + 3) & 0xFF)
        w_buf = bytes(pat) * (rows * nb)
        x_buf = array.array("f", (((i % 19) - 9) * 0.0625 for i in range(6 * cols))).tobytes()

        # Warmup CPU
        q4_gemm_batch(w_buf, x_buf, rows=rows, cols=cols, batch=1, max_threads=max_cpu_threads)
        cpu_b1 = q4_gemm_batch(w_buf, x_buf, rows=rows, cols=cols, batch=1, max_threads=max_cpu_threads)
        cpu_b4 = q4_gemm_batch(w_buf, x_buf, rows=rows, cols=cols, batch=4, max_threads=max_cpu_threads)
        cpu_b6 = q4_gemm_batch(w_buf, x_buf, rows=rows, cols=cols, batch=6, max_threads=max_cpu_threads)

        entry: dict[str, Any] = {
            "shape": label,
            "rows": rows,
            "cols": cols,
            "weight_mib": round(w_bytes / (1024.0 * 1024.0), 2),
            "cpu_b1_ms": cpu_b1["elapsed_ms"],
            "cpu_b1_gbps": cpu_b1["effective_gbps"],
            "cpu_b4_ms": cpu_b4["elapsed_ms"],
            "cpu_b4_ms_per_tok": cpu_b4["ms_per_token"],
            "cpu_b6_ms": cpu_b6["elapsed_ms"],
            "cpu_b6_ms_per_tok": cpu_b6["ms_per_token"],
            "batch6_coalescing_speedup": round(cpu_b1["elapsed_ms"] / max(1e-6, cpu_b6["ms_per_token"]), 2),
        }
        if gpu_limits.get("available"):
            g_b1 = gpu.run_q4_gemm_batch_kernel(
                w_buf, x_buf, rows=rows, cols=cols, batch=1, resident_repeats=4, use_lease=True
            )
            g_b6 = gpu.run_q4_gemm_batch_kernel(
                w_buf, x_buf, rows=rows, cols=cols, batch=6, resident_repeats=3, use_lease=True
            )
            entry.update({
                "gpu_h2d_weights_ms": g_b1["h2d_weights_ms"],
                "gpu_pcie_h2d_gbps": g_b1["pcie_h2d_gbps"],
                "gpu_b1_resident_ms": g_b1["resident_step_ms"],
                "gpu_b1_vram_gbps": g_b1["effective_vram_gbps"],
                "gpu_b1_pcie_stream_ms": g_b1["pcie_stream_step_ms"],
                "gpu_b6_resident_ms_per_tok": round(g_b6["resident_step_ms"] / 6.0, 4),
                "gpu_b6_pcie_stream_ms_per_tok": round(g_b6["pcie_stream_step_ms"] / 6.0, 4),
                "reverse_offload_vs_pcie_b1_speedup": round(
                    g_b1["pcie_stream_step_ms"] / max(1e-6, cpu_b1["elapsed_ms"]), 2
                ),
                "reverse_offload_vs_pcie_b6_speedup": round(
                    (g_b6["pcie_stream_step_ms"] / 6.0) / max(1e-6, cpu_b6["ms_per_token"]), 2
                ),
                "b1_cold_winner": (
                    "cpu_reverse_offload" if cpu_b1["elapsed_ms"] < g_b1["pcie_stream_step_ms"] else "gpu_pcie_stream"
                ),
                "b6_cold_winner": (
                    "cpu_reverse_offload"
                    if cpu_b6["ms_per_token"] < (g_b6["pcie_stream_step_ms"] / 6.0)
                    else "gpu_pcie_stream"
                ),
            })
        crossover_matrix.append(entry)

    # Release GPU Green-Context Micro-Lease cleanly -> verify 0.0 MB VRAM retained!
    gpu_release = gpu.release_lease(reason="eval_complete") if gpu_limits.get("available") else {"vram_retained_mb": 0.0}

    # 3. 32 MiB L3 Cache vs DDR4 Roofline Cliff
    l3_cliff = [
        l3_draft_bench(mb * 1024 * 1024, passes=12 if mb <= 16 else 4, max_threads=max_cpu_threads)
        for mb in (2, 8, 16, 24, 64, 128)
    ]

    # 4. Direct-IO Uncached Streaming (FILE_FLAG_NO_BUFFERING / O_DIRECT) on SSD + HDD + Bit-Plane
    ssd_root = Path(ssd_dir) if ssd_dir else Path(tempfile.gettempdir())
    hdd_root = Path(hdd_dir) if hdd_dir else (Path("E:/") if (os.name == "nt" and Path("E:/").exists()) else None)
    io_eval: dict[str, Any] = {}
    tmp_files: list[Path] = []
    try:
        rss_before_io = _process_rss_mb()
        sz_bytes = max(16, int(io_size_mb)) * 1024 * 1024
        chunk_1m = os.urandom(1024 * 1024)

        ssd_file = ssd_root / f".chimera_direct_bench_ssd_{os.getpid()}.bin"
        tmp_files.append(ssd_file)
        with ssd_file.open("wb") as fh:
            for _ in range(sz_bytes // len(chunk_1m)):
                fh.write(chunk_1m)
            fh.flush()
            os.fsync(fh.fileno())

        ssd_seq = direct_read_ranges(ssd_file, [(0, sz_bytes)], chunk_bytes=2 * 1024 * 1024)

        # Coalesced 64-expert fetch (64 × 512 KiB scattered with 32 KiB gaps -> coalesces heavily)
        ex_ranges = []
        stride = 544 * 1024
        for idx in range(64):
            off = (idx * stride) % max(1, sz_bytes - 512 * 1024)
            ex_ranges.append((off, 512 * 1024))
        ssd_raw_random = direct_read_ranges(
            ssd_file, ex_ranges, gap_merge_bytes=0, chunk_bytes=2 * 1024 * 1024, random_access=True
        )
        ssd_coalesced = direct_read_ranges(
            ssd_file, ex_ranges, gap_merge_bytes=65536, chunk_bytes=2 * 1024 * 1024, random_access=False
        )

        # Direct-from-disk Progressive Bit-Plane GEMV (4096 x 8192 = 18 MiB Q4 -> 10 MiB Plane A + 8 MiB Plane B)
        # Build non-degenerate pseudo-random rows (64 distinct quantized row templates tiled) so cosine is honest.
        bp_rows, bp_cols = 4096, 8192
        bp_nb = bp_cols // Q4_BLOCK_ELEMS
        bp_templates_q4 = bytearray()
        for t_i in range(64):
            w_row = array.array("f", (rng.gauss(0.0, 0.35) for _ in range(bp_cols)))
            bp_templates_q4.extend(q4_0_quantize(w_row))
        pa_64, pb_64 = bitplane_pack_from_q4(bp_templates_q4)
        pa_file = ssd_root / f".chimera_bp_plane_a_{os.getpid()}.bin"
        pb_file = ssd_root / f".chimera_bp_plane_b_{os.getpid()}.bin"
        tmp_files.extend([pa_file, pb_file])
        with pa_file.open("wb") as fa:
            for _ in range(bp_rows // 64):
                fa.write(pa_64)
            fa.flush()
            os.fsync(fa.fileno())
        with pb_file.open("wb") as fb:
            for _ in range(bp_rows // 64):
                fb.write(pb_64)
            fb.flush()
            os.fsync(fb.fileno())

        x_bp = array.array("f", (((i % 13) - 6) * 0.05 for i in range(bp_cols)))
        bp2_disk = direct_bitplane_gemv_from_disk(
            pa_file, None, x_bp, rows=bp_rows, cols=bp_cols, precision_bits=2, max_threads=max_cpu_threads
        )
        bp4_disk = direct_bitplane_gemv_from_disk(
            pa_file, pb_file, x_bp, rows=bp_rows, cols=bp_cols, precision_bits=4, max_threads=max_cpu_threads
        )
        bp_disk_acc = _vec_stats(_bytes_to_f32_list(bp4_disk["out_f32_bytes"]), _bytes_to_f32_list(bp2_disk["out_f32_bytes"]))
        bp2_disk.pop("out_f32_bytes", None)
        bp4_disk.pop("out_f32_bytes", None)

        io_eval["ssd_sequential_direct"] = ssd_seq
        io_eval["ssd_64experts_uncoalesced"] = ssd_raw_random
        io_eval["ssd_64experts_coalesced"] = ssd_coalesced
        io_eval["direct_disk_bitplane_2bit"] = bp2_disk
        io_eval["direct_disk_bitplane_4bit"] = bp4_disk
        io_eval["direct_disk_bp2_vs_bp4_speedup"] = round(
            bp4_disk["total_ms"] / max(1e-6, bp2_disk["total_ms"]), 2
        )
        io_eval["direct_disk_bp2_vs_bp4_cosine"] = bp_disk_acc["cosine_sim"]

        if hdd_root is not None and hdd_root.exists():
            try:
                hdd_file = hdd_root / f".chimera_direct_bench_hdd_{os.getpid()}.bin"
                tmp_files.append(hdd_file)
                with hdd_file.open("wb") as fh:
                    for _ in range(sz_bytes // len(chunk_1m)):
                        fh.write(chunk_1m)
                    fh.flush()
                    os.fsync(fh.fileno())
                hdd_seq = direct_read_ranges(hdd_file, [(0, sz_bytes)], chunk_bytes=2 * 1024 * 1024)
                # Bandwidth-proportional split (SSD : HDD ~= 2.2:1) so both controllers finish together
                ssd_bw = max(1.0, float(ssd_seq["throughput_aligned_mbs"]))
                hdd_bw = max(1.0, float(hdd_seq["throughput_aligned_mbs"]))
                hdd_share_bytes = max(
                    4 * 1024 * 1024,
                    int((sz_bytes * (hdd_bw / ssd_bw)) // (4 * 1024 * 1024)) * (4 * 1024 * 1024),
                )
                hdd_share_bytes = min(sz_bytes, hdd_share_bytes)
                dual = direct_dual_stream(
                    ssd_file, sz_bytes, hdd_file, hdd_share_bytes, chunk_bytes=2 * 1024 * 1024
                )
                io_eval["hdd_sequential_direct"] = hdd_seq
                io_eval["dual_drive_ssd_plus_hdd"] = dual
            except OSError as exc:
                io_eval["hdd_error"] = str(exc)

        rss_after_io = _process_rss_mb()
        io_eval["process_rss_before_io_mb"] = rss_before_io
        io_eval["process_rss_after_io_mb"] = rss_after_io
        io_eval["process_rss_delta_mb"] = round(rss_after_io - rss_before_io, 2)
    finally:
        for fp in tmp_files:
            try:
                if fp.exists():
                    fp.unlink()
            except OSError:
                pass

    # 5. Grounded Hybrid MoE tok/s Projection using ONLY measured speeds from this run
    mid = crossover_matrix[1]  # 4096x4096
    gpu_vram_gbps = float(mid.get("gpu_b1_vram_gbps") or 80.0)
    gpu_pcie_gbps = float(mid.get("gpu_pcie_h2d_gbps") or 5.5)
    cpu_ram_gbps = float(mid["cpu_b1_gbps"])
    cpu_b6_speedup = float(mid["batch6_coalescing_speedup"])
    ssd_gbps = float(io_eval["ssd_sequential_direct"]["throughput_aligned_mbs"]) / 1024.0
    bp2_disk_factor = float(io_eval["direct_disk_bp2_vs_bp4_speedup"])

    def _project_moe(name: str, active_gb: float, vram_share: float, ram_share: float, ssd_share: float) -> dict[str, Any]:
        # Baseline: Magnitude-style PCIe weight streaming for non-VRAM experts, batch=1
        v_gb = active_gb * vram_share
        r_gb = active_gb * ram_share
        s_gb = active_gb * ssd_share
        base_ms = (v_gb / gpu_vram_gbps + r_gb / gpu_pcie_gbps + s_gb / min(ssd_gbps, gpu_pcie_gbps)) * 1000.0
        # CHIMERA Reverse-Offload (batch=1): cold RAM experts stay on CPU, SSD streamed directly to CPU
        rev_b1_ms = (v_gb / gpu_vram_gbps + r_gb / cpu_ram_gbps + s_gb / max(0.1, ssd_gbps)) * 1000.0
        # CHIMERA Reverse-Offload + L3 Draft Batch-6 Coalescing (assuming 4.0 effective accepted tokens per 6-draft verify)
        eff_accept = 4.0
        rev_spec_ms = (
            (v_gb / gpu_vram_gbps) * 1.35
            + (r_gb / (cpu_ram_gbps * min(cpu_b6_speedup, eff_accept))) * eff_accept / eff_accept
            + (s_gb / max(0.1, ssd_gbps)) / eff_accept
        ) * 1000.0
        # Add 65% low-surprise 2-bit progressive plane reduction on SSD share
        ssd_bp_factor = 0.65 * (BP_PLANE_A_BYTES / Q4_BLOCK_BYTES) + 0.35 * 1.0
        rev_spec_bp_ms = (
            (v_gb / gpu_vram_gbps)
            + (r_gb / (cpu_ram_gbps * min(cpu_b6_speedup, eff_accept)))
            + ((s_gb * ssd_bp_factor) / max(0.1, ssd_gbps)) / eff_accept
        ) * 1000.0
        return {
            "model_class": name,
            "active_q4_gb_per_tok": active_gb,
            "tier_split": f"VRAM {int(vram_share*100)}% / RAM {int(ram_share*100)}% / SSD {int(ssd_share*100)}%",
            "pcie_stream_b1_tok_s": round(1000.0 / max(0.1, base_ms), 2),
            "chimera_reverse_b1_tok_s": round(1000.0 / max(0.1, rev_b1_ms), 2),
            "chimera_reverse_spec4_tok_s": round(1000.0 / max(0.1, rev_spec_ms), 2),
            "chimera_reverse_spec4_bp2_tok_s": round(1000.0 / max(0.1, rev_spec_bp_ms), 2),
        }

    projections = [
        _project_moe("MoE-16B-A2.4B (Q4_0)", 1.35, 0.70, 0.30, 0.00),
        _project_moe("MoE-30B-A3.0B (Q4_0)", 1.69, 0.35, 0.55, 0.10),
        _project_moe("MoE-70B-A6.0B (Q4_0)", 3.38, 0.20, 0.45, 0.35),
    ]

    return {
        "ok": (
            parity["bitplane_lossless_sha256_exact"]
            and parity["cpu_avx2_vs_python_batch6"]["max_abs_err"] < 1e-3
            and parity["bitplane4_vs_python_batch1"]["max_abs_err"] < 1e-3
            and (gpu_parity_ok if gpu_limits.get("available") else True)
            and io_eval["ssd_sequential_direct"]["ok"]
        ),
        "silicon_caps": caps,
        "gpu_limits": gpu_limits,
        "parity": parity,
        "dual_dma": dma_report,
        "reverse_offload_crossover": crossover_matrix,
        "l3_vs_ddr4_cliff": l3_cliff,
        "direct_io": io_eval,
        "moe_tok_s_projections": projections,
        "gpu_vram_release": gpu_release,
        "rss_start_mb": rss_start_mb,
        "rss_end_mb": _process_rss_mb(),
    }
