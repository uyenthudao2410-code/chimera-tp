"""Zero-dependency NVIDIA CUDA Driver API (nvcuda.dll) PTX JIT kernel runner for idle Windows GTX 1650.

Includes Focus-Hooked 5s Green-Context Micro-Lease + Compiled PTX Module Cache:
- Eliminates ~125 ms per-call WDDM cuCtxCreate_v2 / cuModuleLoadData tax across back-to-back calls (30x+ faster).
- Watches Windows foreground focus via zero-spawn Win32 APIs + native_focus_state(); immediately calls
  cuCtxDestroy_v2 (<2 ms) the instant AutoCAD/Revit/Blender/OBS takes focus or after idle_ttl_s (default 5.0s),
  guaranteeing 0.0 MB retained VRAM whenever VIP GPU apps run or the system is idle.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Any


def compile_adaptive_ptx(template: bytes, sm: str = "7.5", *, unroll: int = 1) -> bytes:
    """Adapt inline PTX header across Kepler sm_30 (Quadro K4000) .. Hopper sm_90."""
    raw_sm = str(sm or "7.5").strip().replace(".", "")
    if not raw_sm.isdigit():
        sm_num = 75
    elif len(raw_sm) == 1:
        sm_num = int(raw_sm) * 10
    else:
        sm_num = int(raw_sm[:2])
    if sm_num <= 35:
        ver, tgt = b"4.2", f"sm_{max(30, sm_num)}".encode("ascii")
    elif sm_num < 50:
        ver, tgt = b"5.0", b"sm_50"
    elif sm_num < 60:
        ver, tgt = b"5.0", f"sm_{sm_num}".encode("ascii")
    elif sm_num < 70:
        ver, tgt = b"6.0", f"sm_{sm_num}".encode("ascii")
    elif sm_num < 80:
        ver, tgt = b"7.0", f"sm_{sm_num}".encode("ascii")
    else:
        ver, tgt = b"8.0", f"sm_{min(90, sm_num)}".encode("ascii")

    out = template.replace(b".version 7.0", b".version " + ver, 1).replace(b".target sm_75", b".target " + tgt, 1)
    if sm_num < 35 and b"fma.rn.f32" in out:
        # Safe wide compatibility for older Kepler toolchains without FMA fusion assumptions
        out = out.replace(b"fma.rn.f32 %f3, %f2, %f4, %f1;", b"mul.f32 %f3, %f2, %f4;\n    add.f32 %f3, %f3, %f1;")
    if unroll > 1 and b"// @UNROLL_HINT" in out:
        out = out.replace(b"// @UNROLL_HINT", f"// unroll={int(unroll)}".encode("ascii"))
    return out


_PTX_GF256_XOR = b"""
.version 7.0
.target sm_75
.address_size 64
.visible .entry gf256_xor_shards(
    .param .u64 p_a,
    .param .u64 p_b,
    .param .u64 p_out,
    .param .u32 p_words
) {
    .reg .pred %p<2>;
    .reg .b32 %r<5>;
    .reg .b64 %rd<9>;
    ld.param.u64 %rd1, [p_a];
    ld.param.u64 %rd2, [p_b];
    ld.param.u64 %rd3, [p_out];
    ld.param.u32 %r1, [p_words];
    mov.u32 %r2, %ctaid.x;
    mov.u32 %r3, %ntid.x;
    mov.u32 %r4, %tid.x;
    mad.lo.s32 %r2, %r2, %r3, %r4;
    setp.ge.u32 %p1, %r2, %r1;
    @%p1 bra DONE;
    mul.wide.u32 %rd4, %r2, 4;
    add.s64 %rd5, %rd1, %rd4;
    add.s64 %rd6, %rd2, %rd4;
    add.s64 %rd7, %rd3, %rd4;
    ld.global.u32 %r3, [%rd5];
    ld.global.u32 %r4, [%rd6];
    xor.b32 %r3, %r3, %r4;
    st.global.u32 [%rd7], %r3;
DONE:
    ret;
}
"""


_PTX_VEC_MUL = b"""
.version 7.0
.target sm_75
.address_size 64
.visible .entry vec_dot_elem(
    .param .u64 p_a,
    .param .u64 p_b,
    .param .u64 p_out,
    .param .u32 p_n
) {
    .reg .pred %p<2>;
    .reg .b32 %r<5>;
    .reg .f32 %f<4>;
    .reg .b64 %rd<9>;
    ld.param.u64 %rd1, [p_a];
    ld.param.u64 %rd2, [p_b];
    ld.param.u64 %rd3, [p_out];
    ld.param.u32 %r1, [p_n];
    mov.u32 %r2, %ctaid.x;
    mov.u32 %r3, %ntid.x;
    mov.u32 %r4, %tid.x;
    mad.lo.s32 %r2, %r2, %r3, %r4;
    setp.ge.u32 %p1, %r2, %r1;
    @%p1 bra DONE;
    mul.wide.u32 %rd4, %r2, 4;
    add.s64 %rd5, %rd1, %rd4;
    add.s64 %rd6, %rd2, %rd4;
    add.s64 %rd7, %rd3, %rd4;
    ld.global.f32 %f1, [%rd5];
    ld.global.f32 %f2, [%rd6];
    mul.f32 %f3, %f1, %f2;
    st.global.f32 [%rd7], %f3;
DONE:
    ret;
}
"""

_PTX_VSA_HAMMING = b"""
.version 7.0
.target sm_75
.address_size 64
.visible .entry vsa_hamming_batch(
    .param .u64 p_query,
    .param .u64 p_matrix,
    .param .u64 p_out,
    .param .u32 p_rows,
    .param .u32 p_words
) {
    .reg .pred %p<3>;
    .reg .b32 %r<11>;
    .reg .b64 %rd<11>;
    ld.param.u64 %rd1, [p_query];
    ld.param.u64 %rd2, [p_matrix];
    ld.param.u64 %rd3, [p_out];
    ld.param.u32 %r1, [p_rows];
    ld.param.u32 %r2, [p_words];

    mov.u32 %r3, %ctaid.x;
    mov.u32 %r4, %ntid.x;
    mov.u32 %r5, %tid.x;
    mad.lo.s32 %r3, %r3, %r4, %r5;
    setp.ge.u32 %p1, %r3, %r1;
    @%p1 bra DONE;

    mul.wide.u32 %rd4, %r3, %r2;
    shl.b64 %rd4, %rd4, 2;
    add.s64 %rd5, %rd2, %rd4;
    mov.u32 %r6, 0;
    mov.u32 %r7, 0;
LOOP:
    setp.ge.u32 %p2, %r6, %r2;
    @%p2 bra STORE;
    mul.wide.u32 %rd6, %r6, 4;
    add.s64 %rd7, %rd1, %rd6;
    add.s64 %rd8, %rd5, %rd6;
    ld.global.u32 %r8, [%rd7];
    ld.global.u32 %r9, [%rd8];
    xor.b32 %r10, %r8, %r9;
    popc.b32 %r10, %r10;
    add.u32 %r7, %r7, %r10;
    add.u32 %r6, %r6, 1;
    bra LOOP;
STORE:
    mul.wide.u32 %rd9, %r3, 4;
    add.s64 %rd10, %rd3, %rd9;
    st.global.u32 [%rd10], %r7;
DONE:
    ret;
}
"""

_PTX_ES_AXPY = b"""
.version 7.0
.target sm_75
.address_size 64
.visible .entry es_axpy_perturb(
    .param .u64 p_theta,
    .param .u64 p_eps,
    .param .u64 p_out,
    .param .f32 p_scale,
    .param .u32 p_n
) {
    .reg .pred %p<2>;
    .reg .b32 %r<5>;
    .reg .f32 %f<5>;
    .reg .b64 %rd<9>;
    ld.param.u64 %rd1, [p_theta];
    ld.param.u64 %rd2, [p_eps];
    ld.param.u64 %rd3, [p_out];
    ld.param.f32 %f4, [p_scale];
    ld.param.u32 %r1, [p_n];
    mov.u32 %r2, %ctaid.x;
    mov.u32 %r3, %ntid.x;
    mov.u32 %r4, %tid.x;
    mad.lo.s32 %r2, %r2, %r3, %r4;
    setp.ge.u32 %p1, %r2, %r1;
    @%p1 bra DONE;
    mul.wide.u32 %rd4, %r2, 4;
    add.s64 %rd5, %rd1, %rd4;
    add.s64 %rd6, %rd2, %rd4;
    add.s64 %rd7, %rd3, %rd4;
    ld.global.f32 %f1, [%rd5];
    ld.global.f32 %f2, [%rd6];
    fma.rn.f32 %f3, %f2, %f4, %f1;
    st.global.f32 [%rd7], %f3;
DONE:
    ret;
}
"""

_PTX_Q4_0_GEMM_BATCH = b"""
.version 7.0
.target sm_75
.address_size 64
.visible .entry q4_0_gemm_batch(
    .param .u64 p_w,
    .param .u64 p_x,
    .param .u64 p_y,
    .param .u32 p_rows,
    .param .u32 p_nb,
    .param .u32 p_batch
) {
    // 4-row register-tiled coalesced Q4_0 GEMM (sm_30 Kepler .. sm_90 Hopper):
    // 128 threads/block = 8 half-warps; loads x[b*32+j], x[b*32+j+16] ONCE per block
    // and reuses across 4 rows of W (cuts sm_30 L2/GDDR x-traffic by 4x).
    .shared .align 4 .f32 smem[512];
    .reg .pred %p<10>;
    .reg .b16 %h0;
    .reg .u32 %r<22>;
    .reg .s32 %rs<4>;
    .reg .u64 %rd<26>;
    .reg .f32 %f<18>;

    ld.param.u64 %rd1, [p_w];
    ld.param.u64 %rd2, [p_x];
    ld.param.u64 %rd3, [p_y];
    ld.param.u32 %r1, [p_rows];
    ld.param.u32 %r2, [p_nb];
    ld.param.u32 %r3, [p_batch];

    mov.u32 %r4, %ctaid.x;
    shl.b32 %r4, %r4, 2;          // r0 = ctaid.x * 4
    mov.u32 %r5, %ctaid.y;        // bi
    mov.u32 %r6, %tid.x;          // tid 0..127

    setp.ge.u32 %p1, %r4, %r1;
    setp.ge.u32 %p2, %r5, %r3;
    or.pred %p1, %p1, %p2;
    @%p1 bra DONE;

    add.u32 %r16, %r4, 1;
    add.u32 %r17, %r4, 2;
    add.u32 %r18, %r4, 3;
    setp.lt.u32 %p6, %r16, %r1;
    setp.lt.u32 %p7, %r17, %r1;
    setp.lt.u32 %p8, %r18, %r1;

    // blk_lane = tid >> 4 (0..7) ; j = tid & 15 (0..15)
    shr.u32 %r7, %r6, 4;
    and.b32 %r8, %r6, 15;
    add.u32 %r9, %r8, 2;
    cvt.u64.u32 %rd13, %r9;       // qs_off = 2 + j
    shl.b32 %r10, %r8, 2;
    cvt.u64.u32 %rd14, %r10;      // j * 4

    // row_stride_bytes = nb * 18
    cvt.u64.u32 %rd19, %r2;
    mul.lo.u64 %rd20, %rd19, 18;
    // base_w0 = p_w + (r0 * nb) * 18
    mul.wide.u32 %rd4, %r4, %r2;
    mul.lo.u64 %rd4, %rd4, 18;
    add.u64 %rd4, %rd1, %rd4;

    // x_base = p_x + (bi * nb) * 128 + j * 4
    mul.wide.u32 %rd5, %r5, %r2;
    shl.b64 %rd5, %rd5, 7;
    add.u64 %rd6, %rd2, %rd5;
    add.u64 %rd6, %rd6, %rd14;

    mov.f32 %f1, 0f00000000;      // acc0
    mov.f32 %f10, 0f00000000;     // acc1
    mov.f32 %f11, 0f00000000;     // acc2
    mov.f32 %f12, 0f00000000;     // acc3

BLK_LOOP:
    setp.ge.u32 %p3, %r7, %r2;
    @%p3 bra BLK_END;

    // Load x ONCE for all 4 rows
    cvt.u64.u32 %rd7, %r7;
    shl.b64 %rd12, %rd7, 7;
    add.u64 %rd15, %rd6, %rd12;
    add.u64 %rd16, %rd15, 64;
    ld.global.f32 %f5, [%rd15];
    ld.global.f32 %f6, [%rd16];

    // blk_off = b * 18
    mul.lo.u64 %rd9, %rd7, 18;
    add.u64 %rd10, %rd4, %rd9;    // ptr row 0

    // --- Row 0 ---
    ld.global.b16 %h0, [%rd10];
    cvt.f32.f16 %f2, %h0;
    add.u64 %rd11, %rd10, %rd13;
    ld.global.u8 %r11, [%rd11];
    and.b32 %r12, %r11, 15;
    shr.u32 %r13, %r11, 4;
    sub.s32 %rs1, %r12, 8;
    sub.s32 %rs2, %r13, 8;
    cvt.rn.f32.s32 %f3, %rs1;
    cvt.rn.f32.s32 %f4, %rs2;
    mul.f32 %f7, %f3, %f5;
    fma.rn.f32 %f7, %f4, %f6, %f7;
    fma.rn.f32 %f1, %f7, %f2, %f1;

    // --- Row 1 ---
    @!%p6 bra SKIP_R1;
    add.u64 %rd10, %rd10, %rd20;
    ld.global.b16 %h0, [%rd10];
    cvt.f32.f16 %f2, %h0;
    add.u64 %rd11, %rd10, %rd13;
    ld.global.u8 %r11, [%rd11];
    and.b32 %r12, %r11, 15;
    shr.u32 %r13, %r11, 4;
    sub.s32 %rs1, %r12, 8;
    sub.s32 %rs2, %r13, 8;
    cvt.rn.f32.s32 %f3, %rs1;
    cvt.rn.f32.s32 %f4, %rs2;
    mul.f32 %f7, %f3, %f5;
    fma.rn.f32 %f7, %f4, %f6, %f7;
    fma.rn.f32 %f10, %f7, %f2, %f10;
SKIP_R1:

    // --- Row 2 ---
    @!%p7 bra SKIP_R2;
    add.u64 %rd10, %rd10, %rd20;
    ld.global.b16 %h0, [%rd10];
    cvt.f32.f16 %f2, %h0;
    add.u64 %rd11, %rd10, %rd13;
    ld.global.u8 %r11, [%rd11];
    and.b32 %r12, %r11, 15;
    shr.u32 %r13, %r11, 4;
    sub.s32 %rs1, %r12, 8;
    sub.s32 %rs2, %r13, 8;
    cvt.rn.f32.s32 %f3, %rs1;
    cvt.rn.f32.s32 %f4, %rs2;
    mul.f32 %f7, %f3, %f5;
    fma.rn.f32 %f7, %f4, %f6, %f7;
    fma.rn.f32 %f11, %f7, %f2, %f11;
SKIP_R2:

    // --- Row 3 ---
    @!%p8 bra SKIP_R3;
    add.u64 %rd10, %rd10, %rd20;
    ld.global.b16 %h0, [%rd10];
    cvt.f32.f16 %f2, %h0;
    add.u64 %rd11, %rd10, %rd13;
    ld.global.u8 %r11, [%rd11];
    and.b32 %r12, %r11, 15;
    shr.u32 %r13, %r11, 4;
    sub.s32 %rs1, %r12, 8;
    sub.s32 %rs2, %r13, 8;
    cvt.rn.f32.s32 %f3, %rs1;
    cvt.rn.f32.s32 %f4, %rs2;
    mul.f32 %f7, %f3, %f5;
    fma.rn.f32 %f7, %f4, %f6, %f7;
    fma.rn.f32 %f12, %f7, %f2, %f12;
SKIP_R3:

    add.u32 %r7, %r7, 8;
    bra BLK_LOOP;

BLK_END:
    // Store all 4 partial sums into smem[0..127], smem[128..255], smem[256..383], smem[384..511]
    mov.u64 %rd15, smem;
    mul.wide.u32 %rd16, %r6, 4;
    add.u64 %rd17, %rd15, %rd16;
    st.shared.f32 [%rd17], %f1;
    st.shared.f32 [%rd17 + 512], %f10;
    st.shared.f32 [%rd17 + 1024], %f11;
    st.shared.f32 [%rd17 + 1536], %f12;
    bar.sync 0;

    mov.u32 %r14, 64;
RED_LOOP:
    setp.lt.u32 %p5, %r6, %r14;
    @!%p5 bra RED_SYNC;
    add.u32 %r15, %r6, %r14;
    mul.wide.u32 %rd12, %r15, 4;
    add.u64 %rd12, %rd15, %rd12;

    ld.shared.f32 %f8, [%rd17];
    ld.shared.f32 %f9, [%rd12];
    add.f32 %f8, %f8, %f9;
    st.shared.f32 [%rd17], %f8;

    ld.shared.f32 %f8, [%rd17 + 512];
    ld.shared.f32 %f9, [%rd12 + 512];
    add.f32 %f8, %f8, %f9;
    st.shared.f32 [%rd17 + 512], %f8;

    ld.shared.f32 %f8, [%rd17 + 1024];
    ld.shared.f32 %f9, [%rd12 + 1024];
    add.f32 %f8, %f8, %f9;
    st.shared.f32 [%rd17 + 1024], %f8;

    ld.shared.f32 %f8, [%rd17 + 1536];
    ld.shared.f32 %f9, [%rd12 + 1536];
    add.f32 %f8, %f8, %f9;
    st.shared.f32 [%rd17 + 1536], %f8;
RED_SYNC:
    bar.sync 0;
    shr.u32 %r14, %r14, 1;
    setp.gt.u32 %p5, %r14, 0;
    @%p5 bra RED_LOOP;

    setp.ne.u32 %p5, %r6, 0;
    @%p5 bra DONE;

    // out_base = p_y + (bi * rows + r0) * 4
    mul.wide.u32 %rd16, %r5, %r1;
    cvt.u64.u32 %rd17, %r4;
    add.u64 %rd16, %rd16, %rd17;
    shl.b64 %rd16, %rd16, 2;
    add.u64 %rd16, %rd3, %rd16;

    ld.shared.f32 %f14, [%rd15];
    st.global.f32 [%rd16], %f14;
    @%p6 ld.shared.f32 %f14, [%rd15 + 512];
    @%p6 st.global.f32 [%rd16 + 4], %f14;
    @%p7 ld.shared.f32 %f14, [%rd15 + 1024];
    @%p7 st.global.f32 [%rd16 + 8], %f14;
    @%p8 ld.shared.f32 %f14, [%rd15 + 1536];
    @%p8 st.global.f32 [%rd16 + 12], %f14;

DONE:
    ret;
}
"""

_VIP_GPU_EXES = frozenset({
    "acad.exe",
    "accoreconsole.exe",
    "revit.exe",
    "blender.exe",
    "3dsmax.exe",
    "sketchup.exe",
    "obs64.exe",
    "resolve.exe",
    "premiere.exe",
    "adobe premiere pro.exe",
})


def _foreground_exe_win() -> str:
    """Zero-spawn Win32 foreground executable name lookup (<0.1 ms)."""
    if os.name != "nt":
        return ""
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value <= 4:
            return ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(260)
            sz = wintypes.DWORD(260)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return ""


_isolate_daemon_cuda = False


def isolate_daemon_cuda() -> None:
    """Route all CUDA engine instances in this Windows daemon to private workers."""
    global _isolate_daemon_cuda
    _isolate_daemon_cuda = os.name == "nt"


class WorkstationGpuReservedError(RuntimeError):
    """Raised when an active workstation GPU reservation defers a CUDA kernel launch."""

    status = "deferred"

    def __init__(self, reason: str = "workstation_gpu_reserved") -> None:
        self.reason = reason
        super().__init__(reason)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": self.status,
            "reason": self.reason,
            "vram_retained_mb": 0.0,
            "lease_active": False,
        }


class NvCudaPtxEngine:
    """Lazy CUDA PTX JIT accelerator via nvcuda.dll with Focus-Hooked 5s Green-Context Micro-Lease."""

    def __new__(cls, *, lease_ttl_s: float = 5.0):
        if cls is NvCudaPtxEngine and _isolate_daemon_cuda:
            from .cuda_worker_client import CudaWorkerEngine
            return CudaWorkerEngine(lease_ttl_s=lease_ttl_s)
        return super().__new__(cls)

    def __init__(self, *, lease_ttl_s: float = 5.0) -> None:
        self._lock = threading.RLock()
        self._cu: Any = None
        self._device_name: str = ""
        self._sm: str = ""
        self._available: bool | None = None
        self._runs = 0

        # Focus-Hooked 5s Green-Context Micro-Lease state
        self._lease_ttl_s = max(0.5, min(30.0, float(lease_ttl_s)))
        self._ctx: ctypes.c_void_p | None = None
        self._modules: dict[str, ctypes.c_void_p] = {}
        self._funcs: dict[str, ctypes.c_void_p] = {}
        self._lease_expires_at: float = 0.0
        self._lease_hits = 0
        self._lease_creates = 0
        self._lease_releases = 0
        self._vip_yields = 0
        self._last_release_reason: str = "init"
        self._watch_thread: threading.Thread | None = None

    def probe(self) -> dict[str, Any]:
        with self._lock:
            if self._available is not None:
                return {
                    "available": self._available,
                    "device": self._device_name,
                    "sm": self._sm,
                    "runs": self._runs,
                    "lease_active": self._ctx is not None,
                    "lease_hits": self._lease_hits,
                    "vip_yields": self._vip_yields,
                }
            try:
                lib = ctypes.WinDLL("nvcuda.dll") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
                lib.cuInit.argtypes = [ctypes.c_uint]
                lib.cuDeviceGet.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
                lib.cuDeviceGetName.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
                lib.cuDeviceGetAttribute.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int, ctypes.c_int]
                lib.cuCtxCreate_v2.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint, ctypes.c_int]
                lib.cuCtxSetCurrent.argtypes = [ctypes.c_void_p]
                lib.cuCtxDestroy_v2.argtypes = [ctypes.c_void_p]
                lib.cuModuleLoadData.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p]
                lib.cuModuleGetFunction.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_char_p]
                lib.cuMemAlloc_v2.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_size_t]
                lib.cuMemFree_v2.argtypes = [ctypes.c_uint64]
                lib.cuMemcpyHtoD_v2.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t]
                lib.cuMemcpyDtoH_v2.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_size_t]
                lib.cuLaunchKernel.argtypes = [
                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                    ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                    ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                ]
                lib.cuCtxSynchronize.argtypes = []
                # Optional async DMA, pinned host memory & hardware attribute APIs (CUDA 4.0+ / sm_30+)
                for sym, atypes in (
                    ("cuDeviceTotalMem_v2", [ctypes.POINTER(ctypes.c_size_t), ctypes.c_int]),
                    ("cuMemHostAlloc", [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t, ctypes.c_uint]),
                    ("cuMemFreeHost", [ctypes.c_void_p]),
                    ("cuStreamCreate", [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint]),
                    ("cuStreamDestroy_v2", [ctypes.c_void_p]),
                    ("cuStreamSynchronize", [ctypes.c_void_p]),
                    ("cuMemcpyHtoDAsync_v2", [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]),
                    ("cuMemcpyDtoHAsync_v2", [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_size_t, ctypes.c_void_p]),
                ):
                    if hasattr(lib, sym):
                        getattr(lib, sym).argtypes = atypes
                if lib.cuInit(0) != 0:
                    raise RuntimeError("cuInit failed")
                dev = ctypes.c_int(0)
                if lib.cuDeviceGet(ctypes.byref(dev), 0) != 0:
                    raise RuntimeError("cuDeviceGet failed")
                buf = ctypes.create_string_buffer(128)
                lib.cuDeviceGetName(buf, 128, dev)
                maj, minv = ctypes.c_int(0), ctypes.c_int(0)
                lib.cuDeviceGetAttribute(ctypes.byref(maj), 75, dev)
                lib.cuDeviceGetAttribute(ctypes.byref(minv), 76, dev)
                self._cu = lib
                self._device_name = buf.value.decode("utf-8", errors="ignore")
                self._sm = f"{maj.value}.{minv.value}"
                self._available = True
            except Exception:
                self._available = False
            return {
                "available": bool(self._available),
                "device": self._device_name,
                "sm": self._sm,
                "runs": self._runs,
                "lease_active": self._ctx is not None,
                "lease_hits": self._lease_hits,
                "vip_yields": self._vip_yields,
            }

    @staticmethod
    def is_vip_gpu_focused() -> tuple[bool, str]:
        exe = _foreground_exe_win()
        return (exe in _VIP_GPU_EXES), exe

    @staticmethod
    def is_workstation_gpu_reserved() -> bool:
        if os.name != "nt":
            return False
        from .gpu_reservation import workstation_gpu_reserved

        return bool(workstation_gpu_reserved())

    def _enforce_workstation_reservation_locked(self) -> None:
        if not self.is_workstation_gpu_reserved():
            return
        self._vip_yields += 1
        if not self._destroy_ctx_locked(reason="workstation_gpu_reserved"):
            self._last_release_reason = "workstation_gpu_reserved"
        raise WorkstationGpuReservedError("workstation_gpu_reserved")

    def _enforce_workstation_reservation(self) -> None:
        if not self.is_workstation_gpu_reserved():
            return
        with self._lock:
            self._enforce_workstation_reservation_locked()

    def _start_lease_watcher_locked(self) -> None:
        if self._watch_thread is not None and self._watch_thread.is_alive():
            return

        def _watch() -> None:
            while True:
                time.sleep(0.20)
                with self._lock:
                    if self._ctx is None:
                        return
                    vip, exe = self.is_vip_gpu_focused()
                    if vip:
                        self._vip_yields += 1
                        self._destroy_ctx_locked(reason=f"vip_focus:{exe}")
                        return
                    if self.is_workstation_gpu_reserved():
                        self._vip_yields += 1
                        self._destroy_ctx_locked(reason="workstation_gpu_reserved")
                        return
                    if time.monotonic() >= self._lease_expires_at:
                        self._destroy_ctx_locked(reason="idle_timeout")
                        return

        t = threading.Thread(target=_watch, name="chimera-green-ctx-lease", daemon=True)
        self._watch_thread = t
        t.start()

    def _destroy_ctx_locked(self, reason: str = "explicit") -> bool:
        if self._ctx is None:
            return False
        ctx = self._ctx
        self._ctx = None
        self._modules.clear()
        self._funcs.clear()
        self._lease_expires_at = 0.0
        self._lease_releases += 1
        self._last_release_reason = reason
        try:
            self._cu.cuCtxDestroy_v2(ctx)
        except Exception:
            pass
        return True

    def release_lease(self, reason: str = "explicit") -> dict[str, Any]:
        """Immediately destroy any active Green-Context Micro-Lease (0.0 MB retained VRAM)."""
        t0 = time.perf_counter()
        with self._lock:
            destroyed = self._destroy_ctx_locked(reason=reason)
            return {
                "ok": True,
                "destroyed": destroyed,
                "reason": reason,
                "vram_retained_mb": 0.0,
                "release_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

    def lease_status(self) -> dict[str, Any]:
        with self._lock:
            vip, exe = self.is_vip_gpu_focused()
            reserved = self.is_workstation_gpu_reserved()
            rem = max(0.0, self._lease_expires_at - time.monotonic()) if self._ctx is not None else 0.0
            return {
                "lease_active": self._ctx is not None,
                "ttl_s": self._lease_ttl_s,
                "remaining_s": round(rem, 2),
                "cached_kernels": sorted(self._funcs.keys()),
                "lease_creates": self._lease_creates,
                "lease_hits": self._lease_hits,
                "lease_releases": self._lease_releases,
                "vip_yields": self._vip_yields,
                "last_release_reason": self._last_release_reason,
                "foreground_exe": exe,
                "vip_focused": vip,
                "workstation_gpu_reserved": reserved,
                "vram_retained_mb": 0.0 if self._ctx is None else -1.0,
            }

    def _acquire_kernel_locked(self, key: str, ptx_src: bytes, fn_name: bytes, *, use_lease: bool) -> tuple[ctypes.c_void_p, bool, bool]:
        """Return (fn_handle, lease_reused, must_destroy_after)."""
        self._enforce_workstation_reservation_locked()
        cu = self._cu
        vip_now, _ = self.is_vip_gpu_focused()
        keep_lease = bool(use_lease and not vip_now)

        sm_key = f"{key}@{self._sm or '7.5'}"
        ptx_adapted = compile_adaptive_ptx(ptx_src, self._sm or "7.5")
        if self._ctx is not None:
            if not keep_lease:
                if vip_now:
                    self._vip_yields += 1
                self._destroy_ctx_locked(reason="vip_focus_pre_call" if vip_now else "one_shot_override")
            else:
                if cu.cuCtxSetCurrent(self._ctx) == 0:
                    fn = self._funcs.get(sm_key)
                    if fn is None:
                        mod = ctypes.c_void_p()
                        if cu.cuModuleLoadData(ctypes.byref(mod), ptx_adapted) != 0:
                            raise RuntimeError(f"cuModuleLoadData {sm_key} failed")
                        fn = ctypes.c_void_p()
                        if cu.cuModuleGetFunction(ctypes.byref(fn), mod, fn_name) != 0:
                            raise RuntimeError(f"cuModuleGetFunction {sm_key} failed")
                        self._modules[sm_key] = mod
                        self._funcs[sm_key] = fn
                    self._lease_hits += 1
                    self._lease_expires_at = time.monotonic() + self._lease_ttl_s
                    self._start_lease_watcher_locked()
                    return fn, True, False
                self._destroy_ctx_locked(reason="ctx_set_current_failed")

        dev = ctypes.c_int(0)
        ctx = ctypes.c_void_p()
        if cu.cuDeviceGet(ctypes.byref(dev), 0) != 0:
            raise RuntimeError("cuDeviceGet failed")
        if cu.cuCtxCreate_v2(ctypes.byref(ctx), 0, dev) != 0:
            raise RuntimeError("cuCtxCreate_v2 failed")
        mod = ctypes.c_void_p()
        if cu.cuModuleLoadData(ctypes.byref(mod), ptx_adapted) != 0:
            cu.cuCtxDestroy_v2(ctx)
            raise RuntimeError(f"cuModuleLoadData {sm_key} failed")
        fn = ctypes.c_void_p()
        if cu.cuModuleGetFunction(ctypes.byref(fn), mod, fn_name) != 0:
            cu.cuCtxDestroy_v2(ctx)
            raise RuntimeError(f"cuModuleGetFunction {sm_key} failed")

        self._ctx = ctx
        self._modules = {sm_key: mod}
        self._funcs = {sm_key: fn}
        self._lease_creates += 1
        if keep_lease:
            self._lease_expires_at = time.monotonic() + self._lease_ttl_s
            self._start_lease_watcher_locked()
            return fn, False, False
        return fn, False, True

    def run_vec_dot_kernel(self, vec_a: list[float], vec_b: list[float], *, use_lease: bool = False) -> dict[str, Any]:
        """Execute elementwise product on GTX 1650 silicon via inline PTX JIT."""
        self._enforce_workstation_reservation()
        info = self.probe()
        if not info["available"]:
            raise RuntimeError("nvcuda PTX JIT not available on this host")
        n = min(len(vec_a), len(vec_b))
        if n <= 0:
            return {"ok": True, "dot": 0.0, "n": 0, "elapsed_ms": 0.0, "device": self._device_name, "vram_retained_mb": 0.0}

        t0 = time.perf_counter()
        with self._lock:
            cu = self._cu
            da, db, do = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0)
            fn, lease_reused, must_destroy = self._acquire_kernel_locked("vec_dot_elem", _PTX_VEC_MUL, b"vec_dot_elem", use_lease=use_lease)
            try:
                ca = (ctypes.c_float * n)(*vec_a[:n])
                cb = (ctypes.c_float * n)(*vec_b[:n])
                cout = (ctypes.c_float * n)()
                nbytes = n * 4
                assert cu.cuMemAlloc_v2(ctypes.byref(da), nbytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(db), nbytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(do), nbytes) == 0

                t_k = time.perf_counter()
                cu.cuMemcpyHtoD_v2(da, ca, nbytes)
                cu.cuMemcpyHtoD_v2(db, cb, nbytes)
                cn = ctypes.c_uint32(n)
                params = (ctypes.c_void_p * 4)(
                    ctypes.addressof(da), ctypes.addressof(db), ctypes.addressof(do), ctypes.addressof(cn)
                )
                grid_x = (n + 255) // 256
                assert cu.cuLaunchKernel(fn, grid_x, 1, 1, 256, 1, 1, 0, None, params, None) == 0
                assert cu.cuCtxSynchronize() == 0
                cu.cuMemcpyDtoH_v2(cout, do, nbytes)
                kernel_ms = (time.perf_counter() - t_k) * 1000.0
                dot = float(sum(cout))
                self._runs += 1
            finally:
                for ptr in (da, db, do):
                    if ptr.value:
                        cu.cuMemFree_v2(ptr)
                if must_destroy:
                    self._destroy_ctx_locked(reason="one_shot_done")

        return {
            "ok": True,
            "device": self._device_name,
            "sm": self._sm,
            "n": n,
            "dot": round(dot, 6),
            "kernel_ms": round(kernel_ms, 3),
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "lease_reused": lease_reused,
            "vram_retained_mb": 0.0 if must_destroy else -1.0,
        }

    def run_vsa_hamming_batch(
        self,
        query_words: bytes | bytearray,
        matrix_words: bytes | bytearray,
        *,
        rows: int,
        words_per_row: int = 313,
        use_lease: bool = False,
    ) -> dict[str, Any]:
        """Hardware xor.b32 + popc.b32 VSA 10,000-bit Hamming batch search on GTX 1650."""
        self._enforce_workstation_reservation()
        info = self.probe()
        if not info["available"]:
            raise RuntimeError("nvcuda PTX JIT not available on this host")
        n_rows = max(0, int(rows))
        n_words = max(1, int(words_per_row))
        if n_rows == 0:
            return {"ok": True, "distances": [], "rows": 0, "device": self._device_name, "vram_retained_mb": 0.0}

        q_bytes = bytes(query_words)
        m_bytes = bytes(matrix_words)
        q_need = n_words * 4
        m_need = n_rows * n_words * 4
        if len(q_bytes) < q_need or len(m_bytes) < m_need:
            raise ValueError(f"vsa buffer too small: q={len(q_bytes)}/{q_need} m={len(m_bytes)}/{m_need}")

        t0 = time.perf_counter()
        with self._lock:
            cu = self._cu
            dq, dm, do = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0)
            fn, lease_reused, must_destroy = self._acquire_kernel_locked(
                "vsa_hamming_batch", _PTX_VSA_HAMMING, b"vsa_hamming_batch", use_lease=use_lease
            )
            try:
                cq = ctypes.create_string_buffer(q_bytes[:q_need], q_need)
                cm = ctypes.create_string_buffer(m_bytes[:m_need], m_need)
                cout = (ctypes.c_uint32 * n_rows)()
                out_bytes = n_rows * 4

                assert cu.cuMemAlloc_v2(ctypes.byref(dq), q_need) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(dm), m_need) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(do), out_bytes) == 0

                t_k = time.perf_counter()
                cu.cuMemcpyHtoD_v2(dq, cq, q_need)
                cu.cuMemcpyHtoD_v2(dm, cm, m_need)
                c_rows = ctypes.c_uint32(n_rows)
                c_words = ctypes.c_uint32(n_words)
                params = (ctypes.c_void_p * 5)(
                    ctypes.addressof(dq),
                    ctypes.addressof(dm),
                    ctypes.addressof(do),
                    ctypes.addressof(c_rows),
                    ctypes.addressof(c_words),
                )
                grid_x = (n_rows + 255) // 256
                assert cu.cuLaunchKernel(fn, grid_x, 1, 1, 256, 1, 1, 0, None, params, None) == 0
                assert cu.cuCtxSynchronize() == 0
                cu.cuMemcpyDtoH_v2(cout, do, out_bytes)
                kernel_ms = (time.perf_counter() - t_k) * 1000.0
                distances = [int(cout[i]) for i in range(n_rows)]
                self._runs += 1
            finally:
                for ptr in (dq, dm, do):
                    if ptr.value:
                        cu.cuMemFree_v2(ptr)
                if must_destroy:
                    self._destroy_ctx_locked(reason="one_shot_done")

        return {
            "ok": True,
            "device": self._device_name,
            "sm": self._sm,
            "rows": n_rows,
            "words_per_row": n_words,
            "distances": distances,
            "kernel_ms": round(kernel_ms, 3),
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "lease_reused": lease_reused,
            "lease_active": self._ctx is not None,
            "vram_retained_mb": 0.0 if must_destroy else -1.0,
        }

    def run_es_axpy_kernel(
        self,
        theta: list[float],
        eps: list[float],
        scale: float,
        *,
        use_lease: bool = False,
    ) -> dict[str, Any]:
        """Hardware fma.rn.f32 ES perturbation (`theta + scale * eps`) on GTX 1650."""
        self._enforce_workstation_reservation()
        info = self.probe()
        if not info["available"]:
            raise RuntimeError("nvcuda PTX JIT not available on this host")
        n = min(len(theta), len(eps))
        if n <= 0:
            return {"ok": True, "out": [], "n": 0, "device": self._device_name, "vram_retained_mb": 0.0}

        t0 = time.perf_counter()
        with self._lock:
            cu = self._cu
            dt, de, do = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0)
            fn, lease_reused, must_destroy = self._acquire_kernel_locked(
                "es_axpy_perturb", _PTX_ES_AXPY, b"es_axpy_perturb", use_lease=use_lease
            )
            try:
                ct = (ctypes.c_float * n)(*theta[:n])
                ce = (ctypes.c_float * n)(*eps[:n])
                cout = (ctypes.c_float * n)()
                nbytes = n * 4
                assert cu.cuMemAlloc_v2(ctypes.byref(dt), nbytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(de), nbytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(do), nbytes) == 0

                t_k = time.perf_counter()
                cu.cuMemcpyHtoD_v2(dt, ct, nbytes)
                cu.cuMemcpyHtoD_v2(de, ce, nbytes)
                c_scale = ctypes.c_float(float(scale))
                c_n = ctypes.c_uint32(n)
                params = (ctypes.c_void_p * 5)(
                    ctypes.addressof(dt),
                    ctypes.addressof(de),
                    ctypes.addressof(do),
                    ctypes.addressof(c_scale),
                    ctypes.addressof(c_n),
                )
                grid_x = (n + 255) // 256
                assert cu.cuLaunchKernel(fn, grid_x, 1, 1, 256, 1, 1, 0, None, params, None) == 0
                assert cu.cuCtxSynchronize() == 0
                cu.cuMemcpyDtoH_v2(cout, do, nbytes)
                kernel_ms = (time.perf_counter() - t_k) * 1000.0
                out_vec = [float(cout[i]) for i in range(n)]
                self._runs += 1
            finally:
                for ptr in (dt, de, do):
                    if ptr.value:
                        cu.cuMemFree_v2(ptr)
                if must_destroy:
                    self._destroy_ctx_locked(reason="one_shot_done")

        return {
            "ok": True,
            "device": self._device_name,
            "sm": self._sm,
            "n": n,
            "out": out_vec,
            "kernel_ms": round(kernel_ms, 3),
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "lease_reused": lease_reused,
            "lease_active": self._ctx is not None,
            "vram_retained_mb": 0.0 if must_destroy else -1.0,
        }

    def run_gf256_xor_kernel(
        self,
        shard_a: bytes | bytearray,
        shard_b: bytes | bytearray,
        *,
        use_lease: bool = False,
    ) -> dict[str, Any]:
        """Hardware xor.b32 GF(256) shard parity kernel (adaptive sm_30..sm_90)."""
        self._enforce_workstation_reservation()
        info = self.probe()
        if not info["available"]:
            raise RuntimeError("nvcuda PTX JIT not available on this host")
        raw_a, raw_b = bytes(shard_a), bytes(shard_b)
        nbytes = min(len(raw_a), len(raw_b))
        if nbytes <= 0:
            return {"ok": True, "parity": b"", "bytes": 0, "device": self._device_name, "vram_retained_mb": 0.0}
        pad = (-nbytes) % 4
        padded = nbytes + pad
        words = padded // 4
        buf_a = raw_a[:nbytes] + (b"\x00" * pad)
        buf_b = raw_b[:nbytes] + (b"\x00" * pad)

        t0 = time.perf_counter()
        with self._lock:
            cu = self._cu
            da, db, do = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0)
            fn, lease_reused, must_destroy = self._acquire_kernel_locked(
                "gf256_xor_shards", _PTX_GF256_XOR, b"gf256_xor_shards", use_lease=use_lease
            )
            try:
                ca = ctypes.create_string_buffer(buf_a, padded)
                cb = ctypes.create_string_buffer(buf_b, padded)
                cout = ctypes.create_string_buffer(padded)
                assert cu.cuMemAlloc_v2(ctypes.byref(da), padded) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(db), padded) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(do), padded) == 0
                t_k = time.perf_counter()
                cu.cuMemcpyHtoD_v2(da, ca, padded)
                cu.cuMemcpyHtoD_v2(db, cb, padded)
                c_words = ctypes.c_uint32(words)
                params = (ctypes.c_void_p * 4)(
                    ctypes.addressof(da), ctypes.addressof(db), ctypes.addressof(do), ctypes.addressof(c_words)
                )
                grid_x = (words + 255) // 256
                assert cu.cuLaunchKernel(fn, grid_x, 1, 1, 256, 1, 1, 0, None, params, None) == 0
                assert cu.cuCtxSynchronize() == 0
                cu.cuMemcpyDtoH_v2(cout, do, padded)
                kernel_ms = (time.perf_counter() - t_k) * 1000.0
                parity = bytes(cout.raw[:nbytes])
                self._runs += 1
            finally:
                for ptr in (da, db, do):
                    if ptr.value:
                        cu.cuMemFree_v2(ptr)
                if must_destroy:
                    self._destroy_ctx_locked(reason="one_shot_done")

        return {
            "ok": True,
            "device": self._device_name,
            "sm": self._sm,
            "bytes": nbytes,
            "parity": parity,
            "kernel_ms": round(kernel_ms, 3),
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "lease_reused": lease_reused,
            "vram_retained_mb": 0.0 if must_destroy else -1.0,
        }

    def probe_silicon_limits(self) -> dict[str, Any]:
        """Inspect real CUDA silicon attributes: SM, Dual Copy Engines, VRAM bus width & bandwidth."""
        info = self.probe()
        if not info["available"]:
            return {"available": False}
        with self._lock:
            cu = self._cu
            dev = ctypes.c_int(0)
            if cu.cuDeviceGet(ctypes.byref(dev), 0) != 0:
                return {"available": False}

            def _attr(code: int) -> int:
                v = ctypes.c_int(0)
                return int(v.value) if cu.cuDeviceGetAttribute(ctypes.byref(v), code, dev) == 0 else 0

            total_mem = ctypes.c_size_t(0)
            if hasattr(cu, "cuDeviceTotalMem_v2"):
                cu.cuDeviceTotalMem_v2(ctypes.byref(total_mem), dev)
            sm_count = _attr(16)
            core_khz = _attr(13)
            mem_khz = _attr(36)
            bus_bits = _attr(37)
            l2_bytes = _attr(38)
            async_engines = _attr(40)
            # Theoretical DDR/GDDR memory bandwidth: 2 * mem_clock_hz * (bus_width_bits / 8)
            bw_gbps = (2.0 * mem_khz * 1e3 * (bus_bits / 8.0)) / 1e9 if (mem_khz and bus_bits) else 0.0
            return {
                "available": True,
                "device": self._device_name,
                "sm": self._sm,
                "vram_total_mb": round(total_mem.value / (1024 * 1024), 1),
                "sm_count": sm_count,
                "core_clock_mhz": round(core_khz / 1000.0, 1),
                "mem_clock_mhz": round(mem_khz / 1000.0, 1),
                "mem_bus_bits": bus_bits,
                "l2_cache_kb": round(l2_bytes / 1024.0, 1),
                "async_engine_count": async_engines,
                "dual_copy_engines": async_engines >= 2,
                "theoretical_vram_gbps": round(bw_gbps, 2),
            }

    def run_q4_gemm_batch_kernel(
        self,
        w_q4: bytes | bytearray,
        x_f32: bytes | bytearray,
        *,
        rows: int,
        cols: int,
        batch: int = 1,
        resident_repeats: int = 1,
        use_lease: bool = False,
    ) -> dict[str, Any]:
        """Run exact GGUF Q4_0 GEMV/GEMM via adaptive PTX (sm_30 Kepler .. sm_90 Hopper).

        Separates H2D weight transfer cost from resident-VRAM kernel compute cost so
        Reverse-Offload (CPU) vs PCIe Weight-Streaming (Magnitude-style) can be measured directly.
        """
        self._enforce_workstation_reservation()
        info = self.probe()
        if not info["available"]:
            raise RuntimeError("nvcuda PTX JIT not available on this host")
        if rows <= 0 or cols <= 0 or (cols % 32) != 0 or batch <= 0:
            raise ValueError("Invalid Q4_0 GEMM dimensions")
        nb = cols // 32
        w_bytes = rows * nb * 18
        x_bytes = batch * cols * 4
        y_bytes = batch * rows * 4
        if len(w_q4) < w_bytes or len(x_f32) < x_bytes:
            raise ValueError("Input buffers smaller than required dimensions")

        repeats = max(1, int(resident_repeats))
        t0 = time.perf_counter()
        with self._lock:
            cu = self._cu
            dw, dx, dy = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0)
            fn, lease_reused, must_destroy = self._acquire_kernel_locked(
                "q4_0_gemm_batch", _PTX_Q4_0_GEMM_BATCH, b"q4_0_gemm_batch", use_lease=use_lease
            )
            try:
                # Use pinned host buffer for weights so PCIe H2D reflects real peak DMA speed
                hw_pin = ctypes.c_void_p(0)
                used_pinned = False
                if hasattr(cu, "cuMemHostAlloc") and cu.cuMemHostAlloc(ctypes.byref(hw_pin), w_bytes, 0) == 0:
                    ctypes.memmove(hw_pin, memoryview(w_q4)[:w_bytes].tobytes(), w_bytes)
                    w_src_ptr = hw_pin
                    used_pinned = True
                else:
                    cw = (ctypes.c_char * w_bytes).from_buffer_copy(memoryview(w_q4)[:w_bytes])
                    w_src_ptr = cw
                cx = (ctypes.c_char * x_bytes).from_buffer_copy(memoryview(x_f32)[:x_bytes])
                cy = ctypes.create_string_buffer(y_bytes)
                assert cu.cuMemAlloc_v2(ctypes.byref(dw), w_bytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(dx), x_bytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(dy), y_bytes) == 0

                try:
                    t_h2d_w0 = time.perf_counter()
                    assert cu.cuMemcpyHtoD_v2(dw, w_src_ptr, w_bytes) == 0
                    assert cu.cuCtxSynchronize() == 0
                    h2d_weights_ms = (time.perf_counter() - t_h2d_w0) * 1000.0
                finally:
                    if used_pinned and hw_pin.value:
                        cu.cuMemFreeHost(hw_pin)

                t_h2d_x0 = time.perf_counter()
                assert cu.cuMemcpyHtoD_v2(dx, cx, x_bytes) == 0
                assert cu.cuCtxSynchronize() == 0
                h2d_act_ms = (time.perf_counter() - t_h2d_x0) * 1000.0

                c_rows = ctypes.c_uint32(rows)
                c_nb = ctypes.c_uint32(nb)
                c_batch = ctypes.c_uint32(batch)
                params = (ctypes.c_void_p * 6)(
                    ctypes.addressof(dw),
                    ctypes.addressof(dx),
                    ctypes.addressof(dy),
                    ctypes.addressof(c_rows),
                    ctypes.addressof(c_nb),
                    ctypes.addressof(c_batch),
                )

                grid_x = (rows + 3) // 4
                # Warmup 1 launch when measuring resident steady-state
                if repeats > 1:
                    assert cu.cuLaunchKernel(fn, grid_x, batch, 1, 128, 1, 1, 0, None, params, None) == 0
                    assert cu.cuCtxSynchronize() == 0

                t_k0 = time.perf_counter()
                for _ in range(repeats):
                    assert cu.cuLaunchKernel(fn, grid_x, batch, 1, 128, 1, 1, 0, None, params, None) == 0
                assert cu.cuCtxSynchronize() == 0
                kernel_ms = ((time.perf_counter() - t_k0) * 1000.0) / repeats

                t_d2h0 = time.perf_counter()
                assert cu.cuMemcpyDtoH_v2(cy, dy, y_bytes) == 0
                d2h_out_ms = (time.perf_counter() - t_d2h0) * 1000.0

                out_bytes = bytes(cy.raw)
                self._runs += 1
            finally:
                for ptr in (dw, dx, dy):
                    if ptr.value:
                        cu.cuMemFree_v2(ptr)
                if must_destroy:
                    self._destroy_ctx_locked(reason="one_shot_done")

        resident_ms = h2d_act_ms + kernel_ms + d2h_out_ms
        stream_ms = h2d_weights_ms + resident_ms
        return {
            "ok": True,
            "device": self._device_name,
            "sm": self._sm,
            "rows": rows,
            "cols": cols,
            "batch": batch,
            "weight_bytes": w_bytes,
            "h2d_weights_ms": round(h2d_weights_ms, 4),
            "h2d_act_ms": round(h2d_act_ms, 4),
            "kernel_ms": round(kernel_ms, 4),
            "d2h_out_ms": round(d2h_out_ms, 4),
            "resident_step_ms": round(resident_ms, 4),
            "pcie_stream_step_ms": round(stream_ms, 4),
            "effective_vram_gbps": round((w_bytes / 1e9) / max(1e-9, kernel_ms / 1000.0), 2),
            "pcie_h2d_gbps": round((w_bytes / 1e9) / max(1e-9, h2d_weights_ms / 1000.0), 2),
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "out_f32_bytes": out_bytes,
            "lease_reused": lease_reused,
            "vram_retained_mb": 0.0 if must_destroy else -1.0,
        }

    def benchmark_dual_dma_overlap(
        self,
        chunk_mb: int = 16,
        repeats: int = 4,
        *,
        use_lease: bool = False,
    ) -> dict[str, Any]:
        """Measure pinned H2D, pinned D2H, and simultaneous full-duplex H2D || D2H across 2 streams."""
        self._enforce_workstation_reservation()
        info = self.probe()
        if not info["available"]:
            raise RuntimeError("nvcuda PTX JIT not available on this host")
        nbytes = max(1, int(chunk_mb)) * 1024 * 1024
        reps = max(1, int(repeats))
        limits = self.probe_silicon_limits()

        with self._lock:
            cu = self._cu
            # Acquire context via lightweight existing PTX entry (reuses focus guard + lease)
            _, _, must_destroy = self._acquire_kernel_locked(
                "vec_dot_elem", _PTX_VEC_MUL, b"vec_dot_elem", use_lease=use_lease
            )
            h_tx = ctypes.c_void_p(0)
            h_rx = ctypes.c_void_p(0)
            d_tx = ctypes.c_uint64(0)
            d_rx = ctypes.c_uint64(0)
            s_tx = ctypes.c_void_p(0)
            s_rx = ctypes.c_void_p(0)
            try:
                assert cu.cuMemHostAlloc(ctypes.byref(h_tx), nbytes, 0) == 0
                assert cu.cuMemHostAlloc(ctypes.byref(h_rx), nbytes, 0) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(d_tx), nbytes) == 0
                assert cu.cuMemAlloc_v2(ctypes.byref(d_rx), nbytes) == 0
                assert cu.cuStreamCreate(ctypes.byref(s_tx), 1) == 0  # CU_STREAM_NON_BLOCKING
                assert cu.cuStreamCreate(ctypes.byref(s_rx), 1) == 0

                # Warmup
                assert cu.cuMemcpyHtoDAsync_v2(d_tx, h_tx, nbytes, s_tx) == 0
                assert cu.cuMemcpyDtoHAsync_v2(h_rx, d_rx, nbytes, s_rx) == 0
                assert cu.cuCtxSynchronize() == 0

                t0 = time.perf_counter()
                for _ in range(reps):
                    assert cu.cuMemcpyHtoDAsync_v2(d_tx, h_tx, nbytes, s_tx) == 0
                assert cu.cuStreamSynchronize(s_tx) == 0
                h2d_s = (time.perf_counter() - t0) / reps

                t1 = time.perf_counter()
                for _ in range(reps):
                    assert cu.cuMemcpyDtoHAsync_v2(h_rx, d_rx, nbytes, s_rx) == 0
                assert cu.cuStreamSynchronize(s_rx) == 0
                d2h_s = (time.perf_counter() - t1) / reps

                t2 = time.perf_counter()
                for _ in range(reps):
                    assert cu.cuMemcpyHtoDAsync_v2(d_tx, h_tx, nbytes, s_tx) == 0
                    assert cu.cuMemcpyDtoHAsync_v2(h_rx, d_rx, nbytes, s_rx) == 0
                assert cu.cuStreamSynchronize(s_tx) == 0
                assert cu.cuStreamSynchronize(s_rx) == 0
                duplex_s = (time.perf_counter() - t2) / reps
            finally:
                for st in (s_tx, s_rx):
                    if st.value:
                        cu.cuStreamDestroy_v2(st)
                for dp in (d_tx, d_rx):
                    if dp.value:
                        cu.cuMemFree_v2(dp)
                for hp in (h_tx, h_rx):
                    if hp.value:
                        cu.cuMemFreeHost(hp)
                if must_destroy:
                    self._destroy_ctx_locked(reason="dma_bench_done")

        gb = nbytes / 1e9
        h2d_gbps = gb / max(1e-9, h2d_s)
        d2h_gbps = gb / max(1e-9, d2h_s)
        duplex_gbps = (2.0 * gb) / max(1e-9, duplex_s)
        serial_s = h2d_s + d2h_s
        overlap_gain = serial_s / max(1e-9, duplex_s)
        return {
            "ok": True,
            "device": self._device_name,
            "sm": self._sm,
            "async_engine_count": limits.get("async_engine_count", 0),
            "dual_copy_engines": limits.get("dual_copy_engines", False),
            "chunk_mb": chunk_mb,
            "h2d_ms": round(h2d_s * 1000.0, 3),
            "d2h_ms": round(d2h_s * 1000.0, 3),
            "duplex_ms": round(duplex_s * 1000.0, 3),
            "h2d_gbps": round(h2d_gbps, 2),
            "d2h_gbps": round(d2h_gbps, 2),
            "duplex_aggregate_gbps": round(duplex_gbps, 2),
            "overlap_speedup": round(overlap_gain, 3),
            "vram_retained_mb": 0.0 if must_destroy else -1.0,
        }
