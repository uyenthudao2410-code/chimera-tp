"""A/B materialized versus absorbed integer arithmetic (legacy list & zero-JSON packed binary) on CPU/GPU."""

import argparse
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.frontier import tala_silicon as ts
from chimera_tp.platform.frontier.tala_inference import invoke as infer
from chimera_tp.platform.gpu_reservation import reserve_workstation_gpu


def profile(rows, latent, heads, queries, rng):
    import numpy as np

    b, w, q = [
        rng.integers(-128, 128, size=shape, dtype=np.int16).astype(np.int8)
        for shape in ((rows, latent), (latent, heads), (queries, heads))
    ]
    bank, decoder, batch = [m.tolist() for m in (b, w, q)]
    reg = ts.register_bank(b.tobytes(), rows=rows, cols=latent)
    bank_id = reg["bank_id"]
    dec_m = ts.pack_matrix(w.tobytes(), rows=latent, cols=heads, label="decoder")
    qry_m = ts.pack_matrix(q.tobytes(), rows=queries, cols=heads, label="queries")

    def materialized():
        keys = b.astype(np.int64) @ w.astype(np.int64)
        return q.astype(np.int64) @ keys.T

    def absorbed():
        projected = q.astype(np.int64) @ w.astype(np.int64).T
        return projected @ b.astype(np.int64).T

    sample = {
        "materialized_numpy": [],
        "absorbed_numpy": [],
        "cpu_list": [],
        "gpu_list": [],
        "cpu_packed": [],
        "gpu_packed": [],
    }
    got_cpu, got_gpu, kernel, uploads = None, None, [], []
    first_gpu = None
    oracle = materialized().tolist()

    for iteration in range(6):
        # 1. Legacy list API (backward-compatible)
        for backend in (("cpu", "gpu") if iteration % 2 else ("gpu", "cpu")):
            value = ts.scores(bank, decoder, batch, backend=backend)
            if not value.get("ok"):
                raise RuntimeError(str(value))
            if value["scores"] != oracle:
                raise ArithmeticError("independent int64 matmul disagrees (list)")
            if backend == "cpu":
                got_cpu = value["backend"]
            else:
                got_gpu = value["backend"]
                if iteration == 0:
                    first_gpu = value["wall_ms"]
            if iteration:
                sample[backend + "_list"].append(value["wall_ms"])

        # 2. Zero-JSON packed binary API with registered bank_id
        for backend in (("cpu", "gpu") if iteration % 2 else ("gpu", "cpu")):
            value = ts.scores(bank_id=bank_id, decoder=dec_m, queries=qry_m, backend=backend, return_flat=True)
            if not value.get("ok"):
                raise RuntimeError(str(value))
            flat = value["scores"]
            rebuilt = [flat[i : i + rows].tolist() for i in range(0, len(flat), rows)]
            if rebuilt != oracle:
                raise ArithmeticError("independent int64 matmul disagrees (packed)")
            if backend == "gpu":
                kernel.append(value["kernel_ms"])
                uploads.append(dict(bank_hit=value["bank_hit"], bytes=value["upload_bytes"]))
            if iteration:
                sample[backend + "_packed"].append(value["wall_ms"])

        # 3. NumPy baselines
        for backend, fn in (("materialized_numpy", materialized), ("absorbed_numpy", absorbed)):
            t0 = time.perf_counter_ns()
            actual = fn()
            elapsed = (time.perf_counter_ns() - t0) / 1e6
            if actual.tolist() != oracle:
                raise ArithmeticError("int64 matrix identities disagree")
            if iteration:
                sample[backend].append(elapsed)

    medians = {k: round(statistics.median(v), 4) for k, v in sample.items()}
    return dict(
        rows=rows,
        latent_width=latent,
        head_width=heads,
        queries=queries,
        cpu_backend=got_cpu,
        gpu_backend=got_gpu,
        checked_scores=rows * queries,
        median_ms=medians,
        samples_ms=sample,
        first_gpu_ms=round(first_gpu, 4) if first_gpu is not None else None,
        kernel_median_ms=round(statistics.median(kernel), 4),
        gpu_uploads=uploads,
        gpu_wins_packed=medians["gpu_packed"] < medians["cpu_packed"],
        cpu_packed_vs_numpy_x=round(medians["absorbed_numpy"] / max(1e-6, medians["cpu_packed"]), 2),
    )


def run():
    import numpy as np

    rng = np.random.default_rng(681)
    cases = [
        profile(*shape, rng)
        for shape in ((17, 17, 8, 1), (256, 32, 24, 8), (1024, 48, 32, 16), (2048, 64, 64, 32))
    ]
    idle = ts.scores([[1, 2]], [[3], [-4]], [[9]], backend="gpu", observe_idle=True)
    blocks, neural = 0, 0
    with reserve_workstation_gpu() as acquired:
        if not acquired:
            raise RuntimeError("could not acquire physical Windows reservation event")
        for _ in range(10):
            blocks += ts.scores([[1]], [[1]], [[1]], backend="gpu").get("status") == "deferred"
            neural += infer([[1, 2]], device="cuda").get("status") == "deferred"
    return dict(
        cases=cases,
        idle=idle["idle"],
        idle_after_s=idle["observed_idle_s"],
        reserved_requests=10,
        kernel_deferred=blocks,
        model_deferred=neural,
        automatic_gpu_min_products=None,
        promotion="shadow_ready",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--receipt", type=Path)
    args = p.parse_args()
    result = run()
    if args.receipt:
        with args.receipt.open("w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, allow_nan=False)
    print(json.dumps(result, allow_nan=False))
