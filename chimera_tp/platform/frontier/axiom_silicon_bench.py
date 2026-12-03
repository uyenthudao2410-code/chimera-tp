"""Hardware benchmarks with exact CPU oracles and end-to-end transfer/dispatch timings."""

import math
import os
import random
import re
import subprocess
import time

from .axiom_bench import measure

_SHORT_WILDCARD_PATTERN = "chimera_????_v?"
_SHORT_WILDCARD_BLOCK = (
    "def chimera_node_v1(x): return x\n" * 60
    + "def chimera_APEX_v9(x): return x\n"
    + "pass\n" * 20
)
_LONG_WILDCARD_PATTERN = ("a?" * 127) + "bb"
_LONG_WILDCARD_CORPUS = ("a" * 1022 + "bb") * 64


def _compile_wildcard_regex(pattern, wildcard="?"):
    body = "".join("." if ch == wildcard else re.escape(ch) for ch in pattern)
    return re.compile(f"(?={body})", flags=re.DOTALL)


def _benchmark_wildcard_vs_regex(corpus, pattern, *, repeats=5):
    from .hijack_engines import ntt_wildcard_match

    regex = _compile_wildcard_regex(pattern)
    ntt_hits, ntt_timing = measure(lambda: ntt_wildcard_match(corpus, pattern), repeats)
    re_hits, re_timing = measure(lambda: [m.start() for m in regex.finditer(corpus)], repeats)
    ntt_ms = ntt_timing["median_ms"]
    re_ms = re_timing["median_ms"]
    return dict(
        chars=len(corpus),
        pattern_len=len(pattern),
        wildcard_count=pattern.count("?"),
        matches=len(re_hits),
        exact_parity=ntt_hits == re_hits,
        ntt=ntt_timing,
        python_re=re_timing,
        ntt_vs_re_speedup=round(re_ms / ntt_ms, 3) if ntt_ms > 0 else None,
        re_vs_ntt_speedup=round(ntt_ms / re_ms, 3) if re_ms > 0 else None,
        winner="ntt" if ntt_ms < re_ms else "python_re",
    )


def benchmark_cpu():
    from . import silicon_forge as forge
    from .hijack_engines import NttFuzzyAndQuasiMonteCarlo, ntt_wildcard_match

    t_isa = time.perf_counter_ns()
    isa = forge.capabilities()
    dll_probe_ms = round((time.perf_counter_ns() - t_isa) / 1e6, 3)

    keys = list(range(2048))
    mask = [0xDEADBEEFDEADBEEF] * len(keys)

    def scalar():
        return forge.gf64_batch(keys, mask, native=False)

    ans, old = measure(scalar, 5)
    out, new = measure(lambda: forge.gf64_batch(keys, mask), 11)
    data = bytes(range(256)) * 16
    ref, slow = measure(lambda: forge.affine_bytes(data, 0x91725F6A7C33EA77, 0x42, native=False), 5)
    val, fast = measure(lambda: forge.affine_bytes(data, 0x91725F6A7C33EA77, 0x42), 11)
    ident = forge.affine_bytes(bytes(range(256)), 0x0102040810204080) == bytes(range(256))
    example = [NttFuzzyAndQuasiMonteCarlo().benchmark_before_after()["ntt_wildcard_ab"] for _ in range(5)]
    wildcard_vs_regex = dict(
        short_literal_anchored=_benchmark_wildcard_vs_regex(_SHORT_WILDCARD_BLOCK * 32, _SHORT_WILDCARD_PATTERN, repeats=5),
        long_dense_wildcard=_benchmark_wildcard_vs_regex(_LONG_WILDCARD_CORPUS, _LONG_WILDCARD_PATTERN, repeats=5),
    )
    p = forge.P
    i = next(i for i in range(math.isqrt(p) + 1) if math.isqrt(p - i * i) ** 2 == p - i * i)
    collision = ntt_wildcard_match(chr(i) + chr(math.isqrt(p - i * i)), "\0\0")
    return dict(
        ok=ans == out
        and ref == val
        and ident
        and not collision
        and all(v["exact_bit_match_with_naive"] for v in example)
        and all(v["exact_parity"] for v in wildcard_vs_regex.values()),
        isa=isa,
        dll_probe_ms=dll_probe_ms,
        gf64_before=old,
        gf64_after=new,
        affine_before=slow,
        affine_after=fast,
        gfni_identity_bytes=int(ident) * 256,
        unicode_spurious=collision,
        wildcard=example,
        wildcard_vs_regex=wildcard_vs_regex,
    )


def _vram():
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        return int(p.stdout.splitlines()[0].strip()) if p.returncode == 0 else None
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def _hit(box, ray):
    low, high = 0.0, float("inf")
    for d in range(3):
        if not ray[d + 3]:
            if not box[d] <= ray[d] <= box[d + 3]:
                return False
            continue
        a = (box[d] - ray[d]) / ray[d + 3]
        b = (box[d + 3] - ray[d]) / ray[d + 3]
        low, high = max(low, min(a, b)), min(high, max(a, b))
    return low <= high


def benchmark_gpu():
    from . import silicon_forge as forge
    from .reactor_worker import invoke
    from .hijack_engines import ntt

    rng = random.Random(672)
    m, k, n = 24, 64, 20
    a = [[rng.randrange(-8, 9) for _ in range(k)] for _ in range(m)]
    b = [[rng.randrange(-8, 9) for _ in range(n)] for _ in range(k)]
    inputs = [[rng.randrange(10000) for _ in range(128)] for _ in range(24)]
    points = [[float(rng.randrange(8)) for _ in range(3)] for _ in range(64)]
    boxes = [p + [x + 1 for x in p] for p in points]
    rays = [
        [rng.randrange(-4, 8) for _ in range(3)] + [rng.randrange(-2, 3) for _ in range(3)] for _ in range(96)
    ]
    information = [3, 5, 6, 7]
    messages = [[rng.randrange(2) for _ in information] for _ in range(32)]
    frames = []
    for msg in messages:
        u = [0] * 8
        for pos, v in zip(information, msg):
            u[pos] = v
        for step in (1, 2, 4):
            for j in range(8):
                if not j & step:
                    u[j] ^= u[j + step]
        channel = [(1 - 2 * v) * 12 for v in u]
        # One wrong hard decision in a distance-four polar code. Exact channel
        # metric still favors the transmitted word by a strict margin.
        disturbed = rng.randrange(8)
        channel[disturbed] *= -1
        frames.append(channel)
    jobs = [
        dict(kernel="gemm", arguments=dict(a=a, b=b)),
        dict(kernel="ntt", arguments=dict(rows=inputs)),
        dict(kernel="rays", arguments=dict(boxes=boxes, rays=rays)),
        dict(kernel="polar", arguments=dict(frames=frames, info_positions=information)),
    ]
    g, cpu_gemm = measure(lambda: [[sum(s * t for s, t in zip(row, col)) for col in zip(*b)] for row in a], 3)
    spectrum, cpu_ntt_python = measure(lambda: [ntt(v.copy()) for v in inputs], 3)
    forge.capabilities()
    spectrum_native, cpu_ntt_native = measure(lambda: [forge.transform(v) for v in inputs], 5)
    hits, cpu_ray = measure(lambda: [sum(_hit(box, r) for box in boxes) for r in rays], 3)
    baseline_vram = _vram()
    start = time.perf_counter_ns()
    cold = invoke(jobs[:1])
    if not cold["ok"]:
        return cold
    hw = invoke(jobs, observe_idle=True)
    duration = (time.perf_counter_ns() - start) / 1e6
    if not hw["ok"]:
        return hw
    done = hw.pop("results")
    correct = [entry["value"] == ref for entry, ref in zip(done, [g, spectrum, hits, messages])]
    native_ntt_parity = spectrum_native == spectrum
    reused = cold["pid"] == hw["pid"] and cold["results"][0]["value"] == g
    ntt_idx = next(i for i, job in enumerate(jobs) if job["kernel"] == "ntt")
    gpu_ntt_call_ms = float(done[ntt_idx]["call_ms"])
    gpu_ntt_kernel_ms = float(done[ntt_idx]["kernel_ms"])
    cpu_ntt_native_ms = float(cpu_ntt_native["median_ms"])
    cpu_ntt_python_ms = float(cpu_ntt_python["median_ms"])
    gpu_vs_cpu_native_ratio = round(gpu_ntt_call_ms / cpu_ntt_native_ms, 3) if cpu_ntt_native_ms > 0 else None
    ntt_device_comparison = dict(
        batch_rows=len(inputs),
        length=len(inputs[0]),
        cpu_python_median_ms=cpu_ntt_python_ms,
        cpu_native_median_ms=cpu_ntt_native_ms,
        gpu_call_ms=gpu_ntt_call_ms,
        gpu_kernel_ms=gpu_ntt_kernel_ms,
        gpu_vs_cpu_native_ratio=gpu_vs_cpu_native_ratio,
        gpu_vs_cpu_native_speedup=round(cpu_ntt_native_ms / gpu_ntt_call_ms, 4) if gpu_ntt_call_ms > 0 else None,
        gpu_kernel_vs_cpu_native_ratio=round(gpu_ntt_kernel_ms / cpu_ntt_native_ms, 3) if cpu_ntt_native_ms > 0 else None,
        recommended_device="cpu_native" if cpu_ntt_native_ms <= gpu_ntt_call_ms else "gpu_ptx",
    )
    return dict(
        ok=all(correct) and native_ntt_parity and reused and not hw["idle"]["lease_active"] and hw["pid"] != os.getpid(),
        reused_worker=reused,
        cold_gemm_call_ms=cold["results"][0]["call_ms"],
        cold_pid=cold["pid"],
        correct=correct,
        native_ntt_parity=native_ntt_parity,
        polar_frames=len(frames),
        wrong_channel_signs_per_frame=1,
        kernels=[j["kernel"] for j in jobs],
        kernel_ms=[x["kernel_ms"] for x in done],
        call_ms=[x["call_ms"] for x in done],
        cpu_gemm=cpu_gemm,
        cpu_ntt=cpu_ntt_python,
        cpu_ntt_python=cpu_ntt_python,
        cpu_ntt_native=cpu_ntt_native,
        gpu_vs_cpu_native_ratio=gpu_vs_cpu_native_ratio,
        ntt_device_comparison=ntt_device_comparison,
        cpu_ray=cpu_ray,
        total_worker_and_idle_ms=duration,
        vram_before_mib=baseline_vram,
        vram_after_mib=_vram(),
        lease=hw,
    )
