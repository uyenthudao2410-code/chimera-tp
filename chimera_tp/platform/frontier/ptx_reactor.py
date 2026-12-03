"""Typed requests for the four fixed PTX kernels. CUDA state is owned by a local worker."""

import ctypes as C
import math
import time
from array import array
from pathlib import Path

from ..nvcuda_ptx import NvCudaPtxEngine
from .silicon_forge import P


class GPUDeferred(RuntimeError):
    pass


class BankCacheMiss(RuntimeError):
    pass


class LocalReactor:
    def __init__(self, engine=None):
        self.engine = NvCudaPtxEngine(lease_ttl_s=2.0) if engine is None else engine
        self.source = Path(__file__).with_name("axiom_reactor.ptx").read_bytes() + b"\0"
        self.last_ms = None
        self.last_upload_bytes = 0
        self.last_bank_hit = False

    def _launch(self, name, args, grid, threads, out, *, source=None, retain_first=None):
        """Each buffer is a typed host array; integer scalars occupy four kernel-parameter bytes."""
        eng = self.engine
        if not eng.probe()["available"] or not hasattr(eng, "_acquire_kernel_locked"):
            raise GPUDeferred("worker_no_cuda")
        if float(eng.probe()["sm"]) < 7.5:
            raise GPUDeferred("requires_sm75")

        def check(code, action):
            if code:
                raise RuntimeError(f"{action}: CUDA error {code}")

        from ..gpu_reservation import workstation_gpu_reserved

        def check_workstation():
            if workstation_gpu_reserved():
                raise GPUDeferred("workstation_gpu_reserved")
            if eng.is_vip_gpu_focused()[0]:
                raise GPUDeferred("foreground_gpu_reserved")

        with eng._lock:
            cu = eng._cu
            self.last_upload_bytes = 0
            self.last_bank_hit = False
            alloc, params = [], []
            try:
                check_workstation()
                fn, _, once = eng._acquire_kernel_locked(name, source or self.source, name.encode(), use_lease=True)
                if once:
                    raise GPUDeferred("foreground_gpu_reserved")
                check_workstation()
                for index, arg in enumerate(args):
                    if index == 0 and arg is None and retain_first is not None:
                        cached = getattr(eng, "_tala_bank", None)
                        if cached and cached[0] == eng._lease_creates and cached[1] == retain_first:
                            params.append(cached[2])
                            self.last_bank_hit = True
                            continue
                        raise BankCacheMiss("resident_bank_miss")
                    if isinstance(arg, array):
                        cacheable = index == 0 and retain_first is not None
                        cached = getattr(eng, "_tala_bank", None) if cacheable else None
                        if cached and cached[0] == eng._lease_creates:
                            if cached[1] == retain_first:
                                params.append(cached[2])
                                self.last_bank_hit = True
                                continue
                            check(cu.cuMemFree_v2(cached[2]), "replace resident bank")
                            eng._tala_bank = None
                        ptr = C.c_uint64(0)
                        size = len(arg) * arg.itemsize
                        check(cu.cuMemAlloc_v2(C.byref(ptr), C.c_size_t(size)), "alloc")
                        alloc.append(ptr)
                        if arg is not out:
                            check(
                                cu.cuMemcpyHtoD_v2(ptr, C.c_void_p(arg.buffer_info()[0]), C.c_size_t(size)),
                                "upload",
                            )
                            self.last_upload_bytes += size
                            if cacheable:
                                # Context destruction frees this pointer. The monotonically
                                # increasing lease generation prevents stale-pointer reuse.
                                eng._tala_bank = (eng._lease_creates, retain_first, ptr)
                                alloc.pop()
                        else:
                            outptr = ptr
                        params.append(ptr)
                    else:
                        params.append(C.c_uint32(arg))
                handles = (C.c_void_p * len(params))(*(C.addressof(v) for v in params))
                check_workstation()
                start = time.perf_counter_ns()
                check(cu.cuLaunchKernel(fn, grid, 1, 1, threads, 1, 1, 0, None, handles, None), "launch")
                check(cu.cuCtxSynchronize(), "synchronize")
                self.last_ms = (time.perf_counter_ns() - start) / 1e6
                check(
                    cu.cuMemcpyDtoH_v2(
                        C.c_void_p(out.buffer_info()[0]), outptr, C.c_size_t(len(out) * out.itemsize)
                    ),
                    "download",
                )
                eng._runs += 1
                eng._lease_expires_at = time.monotonic() + 2
            except BankCacheMiss:
                for ptr in alloc:
                    cu.cuMemFree_v2(ptr)
                alloc.clear()
                raise
            except BaseException:
                for ptr in alloc:
                    cu.cuMemFree_v2(ptr)
                alloc.clear()
                eng._destroy_ctx_locked(reason="reactor_deferred_or_failed")
                raise
            finally:
                for ptr in alloc:
                    cu.cuMemFree_v2(ptr)
        return out

    def gemm(self, a, b, mods=(97, 101, 103)):
        """Exact signed integer limb GEMM for Ozaki, with modular dp4a and CRT reconstruction."""
        m, k = len(a), len(b)
        n = len(b[0]) if k else 0
        if (
            not 1 <= min(m, k, n)
            or max(m, n) > 256
            or k > 1024
            or m * n * k > 2**23
            or any(len(row) != k for row in a)
            or any(len(row) != n for row in b)
        ):
            raise ValueError("invalid GEMM shape")
        if not 1 <= len(mods) <= 8 or any(type(p) is not int or not 2 <= p <= 127 for p in mods):
            raise ValueError("invalid residue moduli")
        M = math.prod(mods)
        if any(math.gcd(M // p, p) != 1 for p in mods):
            raise ValueError("moduli must be pairwise coprime")
        if any(type(x) is not int for row in (*a, *b) for x in row):
            raise ValueError("integer limb matrices required")
        bound = k * max(abs(x) for row in a for x in row) * max(abs(x) for row in b for x in row)
        if 2 * bound >= M:
            raise ValueError("insufficient CRT range")
        words = (k + 3) // 4

        def pack(rows):
            blob = bytearray()
            for p in mods:
                for row in rows:
                    blob.extend(x % p for x in row)
                    blob.extend(bytes(words * 4 - k))
            packed = array("i")
            packed.frombytes(blob)
            return packed

        x, bt = pack(a), pack(list(zip(*b)))
        out = array("i", [0]) * (len(mods) * m * n)
        self._launch(
            "residue_gemm",
            [x, bt, array("i", mods), out, m, n, words, len(mods)],
            (len(out) + 127) // 128,
            128,
            out,
        )
        weights = [(M // p) * pow(M // p, -1, p) for p in mods]
        result = []
        for i in range(m * n):
            v = sum(w * out[j * m * n + i] for j, w in enumerate(weights)) % M
            result.append(v - M if 2 * v > M else v)
        return [result[i * n : (i + 1) * n] for i in range(m)]

    def ntt(self, rows, *, inverse=False):
        n = len(rows[0]) if rows else 0
        if not 2 <= n <= 256 or n & (n - 1) or len(rows) > 4096 or any(len(v) != n for v in rows):
            raise ValueError("NTT requires power-of-two rows in [2,256]")
        w = pow(3, (P - 1) // n, P)
        if inverse:
            w = pow(w, -1, P)
        x = array("I", (v % P for row in rows for v in row))
        out = array("I", [0]) * len(x)
        powers = array("I", (pow(w, j, P) for j in range(n)))
        self._launch(
            "ntt_batch",
            [x, powers, out, n, n.bit_length() - 1, pow(n, -1, P) if inverse else 1],
            len(rows),
            n,
            out,
        )
        return [out[i : i + n].tolist() for i in range(0, len(out), n)]

    def polar(self, frames, info_positions, *, width=4):
        n = len(frames[0]) if frames else 0
        if (
            n not in (4, 8, 16, 32)
            or width not in (1, 2, 4)
            or len(frames) > 8192
            or any(len(v) != n for v in frames)
        ):
            raise ValueError("invalid Polar SCL configuration")
        if any(type(x) is not int or abs(x) > 32767 for row in frames for x in row):
            raise ValueError("bounded integer channel LLR required")
        if len(set(info_positions)) != len(info_positions) or any(not 0 <= v < n for v in info_positions):
            raise ValueError("invalid information set")
        mask = sum(1 << p for p in info_positions)
        buf = array("i", (v for row in frames for v in row))
        out = array("I", [0]) * len(frames)
        self._launch("polar_scl", [buf, out, n, mask, width, len(out)], (len(out) + 63) // 64, 64, out)
        return [[(v >> p) & 1 for p in info_positions] for v in out]

    def rays(self, boxes, rays):
        n = len(boxes)
        if not 1 <= n <= 32768 or n & (n - 1) or not 1 <= len(rays) <= 65536:
            raise ValueError("power-of-two leaf array required")
        if any(len(v) != 6 or any(not math.isfinite(x) or abs(x) > 1e20 for x in v) for v in (*boxes, *rays)):
            raise ValueError("invalid boxes or rays")
        if any(any(v[j] > v[j + 3] for j in range(3)) for v in boxes):
            raise ValueError("empty box")
        tree = [[0.0] * 6 for _ in range(n)] + list(boxes)
        for i in reversed(range(1, n)):
            a, b = tree[2 * i : 2 * i + 2]
            tree[i] = [min(a[j], b[j]) if j < 3 else max(a[j], b[j]) for j in range(6)]
        xs = array("f", (v for row in tree for v in row))
        rs = array("f", (v for row in rays for v in row))
        out = array("i", [0]) * len(rays)
        return self._launch("ray_bvh", [xs, rs, out, n, len(out)], (len(out) + 127) // 128, 128, out).tolist()
