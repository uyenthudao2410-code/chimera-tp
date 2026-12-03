"""Exact absorbed content-key scoring and value mixing, with zero-JSON native CPU & GPU routing."""

from __future__ import annotations

import ctypes
import hashlib
import threading
import time
from array import array
from collections import OrderedDict
from dataclasses import dataclass

from . import silicon_forge


@dataclass(frozen=True)
class PackedMatrix:
    rows: int
    cols: int
    raw: array  # contiguous array("b") of length rows * cols
    padded: array  # 4-byte-padded row-major array("b") for dp4a
    sha256: str  # SHA-256 of padded bytes (matches GPU resident bank key)


_BANK_LOCK = threading.Lock()
_BANK_REGISTRY: OrderedDict[str, PackedMatrix] = OrderedDict()
_MAX_REGISTERED_BANKS = 16


def _pad_bank_bytes(raw: array, rows: int, cols: int) -> array:
    words = (cols + 3) // 4
    stride = words * 4
    if stride == cols:
        return raw
    pad = bytes(stride - cols)
    buf = bytearray()
    mv = memoryview(raw).cast("B")
    for r in range(rows):
        off = r * cols
        buf.extend(mv[off : off + cols])
        buf.extend(pad)
    out = array("b")
    out.frombytes(buf)
    return out


def _matrix(rows, limit_rows, limit_cols, label):
    if not isinstance(rows, (list, tuple)) or not 1 <= len(rows) <= limit_rows:
        raise ValueError("invalid " + label + " row count")
    width = len(rows[0])
    if not 1 <= width <= limit_cols or any(
        len(row) != width or any(type(v) is not int or not -128 <= v <= 127 for v in row)
        for row in rows
    ):
        raise ValueError("invalid signed int8 matrix: " + label)
    return width


def pack_matrix(
    data,
    *,
    rows: int | None = None,
    cols: int | None = None,
    limit_rows: int = 4096,
    limit_cols: int = 1024,
    label: str = "matrix",
    with_padded: bool = False,
) -> PackedMatrix:
    """Pack int8 matrix from PackedMatrix, contiguous bytes/array/memoryview, or list[list[int]]."""
    if isinstance(data, PackedMatrix):
        if not (1 <= data.rows <= limit_rows and 1 <= data.cols <= limit_cols):
            raise ValueError("invalid " + label + " dimensions")
        if with_padded and not data.sha256:
            padded = _pad_bank_bytes(data.raw, data.rows, data.cols)
            return PackedMatrix(
                data.rows, data.cols, data.raw, padded, hashlib.sha256(memoryview(padded).cast("B")).hexdigest()
            )
        return data
    if isinstance(data, (bytes, bytearray, memoryview, array)):
        if type(rows) is not int or type(cols) is not int or not (1 <= rows <= limit_rows and 1 <= cols <= limit_cols):
            raise ValueError("packed " + label + " requires valid rows and cols")
        mv = memoryview(data).cast("B")
        if len(mv) != rows * cols:
            raise ValueError("packed " + label + " byte length mismatch")
        if isinstance(data, array) and data.typecode == "b":
            raw = data
        else:
            raw = array("b")
            raw.frombytes(mv)
        padded = _pad_bank_bytes(raw, rows, cols) if with_padded else raw
        digest = hashlib.sha256(memoryview(padded).cast("B")).hexdigest() if with_padded else ""
        return PackedMatrix(rows, cols, raw, padded, digest)
    width = _matrix(data, limit_rows, limit_cols, label)
    nrows = len(data)
    raw = array("b")
    for row in data:
        raw.extend(row)
    padded = _pad_bank_bytes(raw, nrows, width) if with_padded else raw
    digest = hashlib.sha256(memoryview(padded).cast("B")).hexdigest() if with_padded else ""
    return PackedMatrix(nrows, width, raw, padded, digest)


def register_bank(bank, *, rows: int | None = None, cols: int | None = None) -> dict:
    """Pin a packed int8 bank in bounded host memory for zero-revalidation / zero-JSON scoring."""
    packed = pack_matrix(bank, rows=rows, cols=cols, limit_rows=4096, limit_cols=1024, label="bank", with_padded=True)
    if packed.rows * packed.cols > 2**19:
        raise ValueError("latent batch exceeds worker bounds")
    with _BANK_LOCK:
        _BANK_REGISTRY[packed.sha256] = packed
        _BANK_REGISTRY.move_to_end(packed.sha256)
        while len(_BANK_REGISTRY) > _MAX_REGISTERED_BANKS:
            _BANK_REGISTRY.popitem(last=False)
    return {
        "bank_id": packed.sha256,
        "rows": packed.rows,
        "width": packed.cols,
        "bytes": len(packed.raw),
        "padded_bytes": len(packed.padded),
    }


def get_registered_bank(bank_id: str) -> PackedMatrix:
    with _BANK_LOCK:
        item = _BANK_REGISTRY.get(str(bank_id))
        if item is None:
            raise KeyError("unknown bank_id")
        _BANK_REGISTRY.move_to_end(str(bank_id))
        return item


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def project(queries, decoder):
    return [[_dot(row, query) for row in decoder] for query in queries]


def _native_fns():
    lib = silicon_forge._lib()
    if lib is None:
        return None, None
    ptr, ui = ctypes.c_void_p, ctypes.c_uint
    fns = {}
    specs = {
        "ax_tala_scores_batch": [ptr, ptr, ptr, ptr, ui, ui, ui, ui],
        "ax_tala_project": [ptr, ptr, ptr, ui, ui, ui],
        "ax_tala_dot_batch": [ptr, ptr, ptr, ui, ui, ui],
        "ax_tala_pack_digits": [ptr, ptr, ui, ui, ui],
        "ax_tala_dot": [ptr, ptr, ptr, ui, ui],
    }
    for name, argtypes in specs.items():
        fn = getattr(lib, name, None)
        if fn is not None:
            fn.argtypes = argtypes
            fn.restype = ctypes.c_int
            fns[name] = fn
    return lib, fns


def _pack_digits_py(projected_flat: array, n_queries: int, width: int) -> array:
    words = (width + 3) // 4
    pad = [0] * (4 * words - width)
    digits = array("b")
    for qi in range(n_queries):
        off = qi * width
        higher = [projected_flat[off + i] for i in range(width)]
        for _ in range(4):
            digit = [(v + 64) % 128 - 64 for v in higher]
            digits.extend(digit)
            digits.extend(pad)
            higher = [(v - d) // 128 for v, d in zip(higher, digit)]
    return digits


def _project_and_digits(
    decoder_m: PackedMatrix,
    queries_m: PackedMatrix,
    *,
    native: bool = True,
) -> tuple[array, array]:
    width, head_dim, n_queries = decoder_m.rows, decoder_m.cols, queries_m.rows
    words = (width + 3) // 4
    _, fns = _native_fns() if native else (None, {})
    proj_fn = fns.get("ax_tala_project") if fns else None
    pack_fn = fns.get("ax_tala_pack_digits") if fns else None
    projected = array("i", [0]) * (n_queries * width)
    if proj_fn is not None and proj_fn(
        decoder_m.raw.buffer_info()[0],
        queries_m.raw.buffer_info()[0],
        projected.buffer_info()[0],
        width,
        head_dim,
        n_queries,
    ):
        pass
    else:
        d_raw, q_raw = decoder_m.raw, queries_m.raw
        for qi in range(n_queries):
            q_off = qi * head_dim
            p_off = qi * width
            for w in range(width):
                d_off = w * head_dim
                acc = 0
                for h in range(head_dim):
                    acc += d_raw[d_off + h] * q_raw[q_off + h]
                projected[p_off + w] = acc
    digits = array("b", [0]) * (n_queries * 4 * words * 4)
    if pack_fn is not None and pack_fn(
        projected.buffer_info()[0],
        digits.buffer_info()[0],
        n_queries,
        width,
        words,
    ):
        return projected, digits
    return projected, _pack_digits_py(projected, n_queries, width)


def _cpu_scores_packed(
    bank_m: PackedMatrix,
    decoder_m: PackedMatrix,
    queries_m: PackedMatrix,
    *,
    native: bool,
    return_flat: bool = False,
):
    rows, width = bank_m.rows, bank_m.cols
    head_dim, n_queries = decoder_m.cols, queries_m.rows
    lib, fns = _native_fns() if native else (None, {})
    batch_fn = fns.get("ax_tala_scores_batch") if fns else None
    if batch_fn is not None:
        out = array("q", [0]) * (rows * n_queries)
        rc = batch_fn(
            bank_m.raw.buffer_info()[0],
            decoder_m.raw.buffer_info()[0],
            queries_m.raw.buffer_info()[0],
            out.buffer_info()[0],
            rows,
            width,
            head_dim,
            n_queries,
        )
        if not rc:
            raise ValueError("native latent score bounds failed")
        backend_name = "avx512" if rc == 2 else ("avx2" if rc == 1 else "c_scalar")
        if return_flat:
            return out, backend_name
        return [out[i : i + rows].tolist() for i in range(0, len(out), rows)], backend_name
    # Legacy single-query ax_tala_dot fallback (older DLL without batch export)
    dot_fn = fns.get("ax_tala_dot") if fns else None
    if dot_fn is not None and lib is not None and (lib.ax_caps() & 4):
        projected, _ = _project_and_digits(decoder_m, queries_m, native=False)
        results = []
        for qi in range(n_queries):
            q = projected[qi * width : (qi + 1) * width]
            out = array("q", [0]) * rows
            if not dot_fn(bank_m.raw.buffer_info()[0], q.buffer_info()[0], out.buffer_info()[0], rows, width):
                raise ValueError("native latent score bounds failed")
            results.append(out.tolist())
        return results, "avx512"
    # Pure Python scalar fallback
    projected, _ = _project_and_digits(decoder_m, queries_m, native=False)
    b_raw = bank_m.raw
    if return_flat:
        out = array("q", [0]) * (rows * n_queries)
        for qi in range(n_queries):
            p_off = qi * width
            o_off = qi * rows
            for r in range(rows):
                b_off = r * width
                acc = 0
                for i in range(width):
                    acc += b_raw[b_off + i] * projected[p_off + i]
                out[o_off + r] = acc
        return out, "scalar"
    results = []
    for qi in range(n_queries):
        p_off = qi * width
        q_slice = projected[p_off : p_off + width]
        results.append([_dot(b_raw[r * width : (r + 1) * width], q_slice) for r in range(rows)])
    return results, "scalar"


def scores(
    bank=None,
    decoder=None,
    queries=None,
    *,
    bank_id: str | None = None,
    backend="auto",
    gpu_min_products=None,
    observe_idle=False,
    return_flat: bool = False,
):
    """Exact absorbed scoring: (queries @ decoder.T) @ bank.T.

    Accepts PackedMatrix, registered bank_id, raw bytes/array, or legacy list[list[int]].
    CPU runs batched AVX-512/AVX2 in C; GPU uses zero-JSON binary pipe with resident VRAM bank_id.
    """
    tick = time.perf_counter_ns()
    if backend not in ("auto", "gpu", "cpu", "scalar"):
        raise ValueError("unknown backend")
    if gpu_min_products is not None and (type(gpu_min_products) is not int or gpu_min_products < 1):
        raise ValueError("crossover must be a positive number of products")

    is_gpu_requested = backend == "gpu"
    bank_m = (
        get_registered_bank(bank_id)
        if bank_id is not None
        else pack_matrix(
            bank,
            limit_rows=4096,
            limit_cols=1024,
            label="bank",
            with_padded=(is_gpu_requested or gpu_min_products is not None),
        )
    )
    decoder_m = pack_matrix(decoder, limit_rows=1024, limit_cols=256, label="decoder")
    queries_m = pack_matrix(queries, limit_rows=64, limit_cols=256, label="queries")
    rows, width = bank_m.rows, bank_m.cols
    dims, n_queries = decoder_m.cols, queries_m.rows
    if decoder_m.rows != width or queries_m.cols != dims:
        raise ValueError("query, decoder and bank dimensions disagree")
    if rows * width > 2**19 or rows * n_queries > 65536:
        raise ValueError("latent batch exceeds worker bounds")

    work = n_queries * rows * width
    auto_gpu = backend == "auto" and gpu_min_products is not None and work >= gpu_min_products
    fallback = None
    if backend == "gpu" or auto_gpu:
        from . import reactor_worker

        use_binary = reactor_worker.invoke is reactor_worker._DEFAULT_INVOKE
        if use_binary:
            if not bank_m.sha256:
                bank_m = pack_matrix(bank_m, limit_rows=4096, limit_cols=1024, label="bank", with_padded=True)
            _, digits = _project_and_digits(decoder_m, queries_m, native=True)
            run = reactor_worker.invoke_tala_scores_binary(
                bank_sha256=bank_m.sha256,
                bank_padded=bank_m.padded,
                digits_bytes=digits,
                rows=rows,
                width=width,
                queries=n_queries,
                observe_idle=observe_idle,
            )
            if run is not None:
                if run.get("ok"):
                    flat = run["scores_flat"]
                    vals = flat if return_flat else [flat[i : i + rows].tolist() for i in range(0, len(flat), rows)]
                    return dict(
                        ok=True,
                        scores=vals,
                        backend="dp4a_bin",
                        kernel_ms=run["kernel_ms"],
                        wall_ms=(time.perf_counter_ns() - tick) / 1e6,
                        idle=run["idle"],
                        bank_hit=run["bank_hit"],
                        upload_bytes=run["upload_bytes"],
                        observed_idle_s=run["observed_idle_s"],
                    )
                if backend == "gpu":
                    return run
                fallback = run.get("reason", run.get("status"))
        if fallback is None:
            # Fallback to JSON reactor_worker.invoke (Linux or monkeypatched unit test)
            bank_list = (
                bank
                if isinstance(bank, (list, tuple))
                else [bank_m.raw[r * width : (r + 1) * width].tolist() for r in range(rows)]
            )
            proj_flat, _ = _project_and_digits(decoder_m, queries_m, native=True)
            projected_list = [proj_flat[qi * width : (qi + 1) * width].tolist() for qi in range(n_queries)]
            run = reactor_worker.invoke(
                [dict(kernel="tala_scores", arguments=dict(bank=bank_list, projected=projected_list))],
                observe_idle=observe_idle,
            )
            if run.get("ok"):
                item = run["results"][0]
                return dict(
                    ok=True,
                    scores=item["value"],
                    backend="dp4a",
                    kernel_ms=item["kernel_ms"],
                    wall_ms=(time.perf_counter_ns() - tick) / 1e6,
                    idle=run["idle"],
                    bank_hit=item["bank_hit"],
                    upload_bytes=item["upload_bytes"],
                    observed_idle_s=run["observed_idle_s"],
                )
            if backend == "gpu":
                return run
            fallback = run.get("reason", run.get("status"))

    values, device = _cpu_scores_packed(bank_m, decoder_m, queries_m, native=(backend != "scalar"), return_flat=return_flat)
    return dict(
        ok=True,
        scores=values,
        backend=device,
        wall_ms=(time.perf_counter_ns() - tick) / 1e6,
        gpu_fallback=fallback,
    )


def mix_values(weights, bank, value_decoder):
    """Compute (attention_weights @ latent_bank) @ Wv without forming full token V."""
    import math

    width = _matrix(bank, 4096, 1024, "bank")
    _matrix(value_decoder, 1024, 256, "value_decoder")
    if (
        len(value_decoder) != width
        or len(weights) != len(bank)
        or not all(math.isfinite(x) and 0 <= x <= 1 for x in weights)
        or not math.isclose(sum(weights), 1.0)
    ):
        raise ValueError("invalid attention weights or value decoder")
    pooled = [sum(w * x for w, x in zip(weights, col)) for col in zip(*bank)]
    return [_dot(pooled, col) for col in zip(*value_decoder)]
