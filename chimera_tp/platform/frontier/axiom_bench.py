"""Controlled before/after workloads for the seven non-device AXIOM-ZERO primitives."""

import hashlib
import math
import random
import statistics
import time
from zlib import crc32


def measure(fn, repeats=9):
    samples = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        result = fn()
        samples.append(time.perf_counter_ns() - start)
    return result, dict(
        median_ms=statistics.median(samples) / 1e6,
        p95_ms=sorted(samples)[math.ceil(0.95 * repeats) - 1] / 1e6,
        samples_ns=samples,
    )


def control():
    from .cbf_governor import BarrierQP, govern

    yes = dict(accepted=True, decision="accept")

    def episode(adaptive):
        temp, free, load = 67.0, 3.6, 1.2
        work = breaches = 0
        enabled = True
        peak, low, high_load = temp, free, load
        for t in range(600):
            hot = (t % 100) >= 50
            heat = 1.25 if hot else 0.85
            mem = 0.14 if hot else 0.1
            load_gain = 0.1 if hot else 0.07
            ambient = 54.0
            dt_temp = -(temp - ambient) * 0.05
            dt_ram = (4.5 - free) * 0.05
            dt_load = (0.4 - load) * 0.05
            if adaptive:
                b = [
                    dict(margin=70 - temp, drift=-dt_temp, gains=[-heat], disturbance_bound=0.005),
                    dict(margin=free - 2.5, drift=dt_ram, gains=[-mem], disturbance_bound=0.0001),
                    dict(margin=1.8 - load, drift=-dt_load, gains=[-load_gain], disturbance_bound=0.0001),
                    dict(margin=80 - 50, drift=0, gains=[-0.1], disturbance_bound=0),
                    dict(margin=4 - 1.4, drift=0, gains=[-0.1], disturbance_bound=0),
                ]
                r = govern([1], b, dt_s=1, gamma=0.8, guard=yes)
                u = r["control"][0] if r["ok"] else 0
            else:
                if temp >= 70 or free <= 2.5 or load >= 1.8:
                    enabled = False
                elif temp <= 67 and free >= 2.8 and load <= 1.5:
                    enabled = True
                u = float(enabled)
            temp += dt_temp + heat * u
            free += dt_ram - mem * u
            load += dt_load + load_gain * u
            work += u
            peak, low, high_load = max(peak, temp), min(low, free), max(high_load, load)
            breaches += temp > 70 or free < 2.5 or load > 1.8
        return dict(
            work_units=work, breached_samples=breaches, peak_deg_c=peak, min_free_gib=low, peak_load=high_load
        )

    before, after = episode(False), episode(True)
    qp = BarrierQP([1.0] * 4, [([1, 0, 0, 0], 0.98)])
    _, fast = measure(qp.project, 101)
    coupled = BarrierQP([1.0, 1.0], [([1.0, 1.0], 1.0)])
    solution, slow = measure(coupled.project, 51)
    _, build_and_project = measure(lambda: BarrierQP([1.0, 1.0], [([1.0, 1.0], 1.0)]).project(), 51)
    return dict(
        init_and_coupled_qp=build_and_project,
        ok=after["breached_samples"] == 0 and before["breached_samples"] > 0 and solution == [0.5, 0.5],
        before=before,
        after=after,
        box_qp=fast,
        coupled_qp=slow,
    )


def adaptive():
    from .conformal_shield import evaluate

    rng = random.Random(2070)
    calibration = [rng.gauss(0, 1) for _ in range(256)]
    sigma = statistics.stdev(calibration)
    seq = [rng.gauss(0, 1 if t < 400 else 4) + (12 if t % 23 == 0 else 0) for t in range(4800)]
    result = evaluate([(60.0, 60 + x) for x in seq], calibration=list(map(abs, calibration)), mode="thermal")
    quota = evaluate(
        [(7.0, 7 + x / 10) for x in seq], calibration=[abs(x) / 10 for x in calibration], mode="quota"
    )
    labels = [
        ([0.98, 0.02], int(rng.random() < 0.02)) if i % 3 else ([0.51, 0.49], rng.randrange(2))
        for i in range(4800)
    ]
    raw_labels = evaluate(labels, calibration=[0.02, 0.49, 0.51] * 85, mode="labels")
    categorical = evaluate(
        labels, calibration=[0.02, 0.49, 0.51] * 85, mode="labels", min_accept_probability=0.95
    )
    return dict(
        swarm_before=raw_labels,
        min_accept_probability=0.95,
        ok=categorical["accepted_error_rate"] <= 0.05
        and abs(result["coverage"] - 0.95) < 0.01
        and abs(quota["coverage"] - 0.95) < 0.01,
        gaussian_coverage=sum(abs(x) <= 1.96 * sigma for x in seq) / len(seq),
        thermal=result,
        quota=quota,
        swarm=categorical,
        always_escalate=len(labels),
    )


def oram():
    from .path_oram import PathORAM

    rng = random.Random(2070)
    n = 1024
    obj = PathORAM(n, 64)
    # Populate the logical blocks before the trace experiment (includes path writeback).
    for i in range(n):
        obj.access(i, i.to_bytes(64, "big"))
    bins = [[0] * 16 for _ in range(2)]
    before = [[0] * 16 for _ in range(2)]
    reference = [i.to_bytes(64, "big") for i in range(n)]
    wire = peak_heap = 0
    correct = True
    order = [0, 1] * 2048
    rng.shuffle(order)
    for idx, label in enumerate(order):
        k = 0 if label == 0 else rng.randrange(n)
        new = None if not label else idx.to_bytes(64, "big")
        old, stats = obj.access(k, new, measure_stash=True)
        peak_heap = max(peak_heap, stats["path_stash_heap_bytes"])
        correct &= old == reference[k]
        if new:
            reference[k] = new
        bucket = (stats["path"][-1] - n) * 16 // n
        bins[label][bucket] += 1
        before[label][k * 16 // n] += 1
        wire = stats["transferred_bytes"]

    def mi(rows):
        total = sum(map(sum, rows))
        return sum(
            v / total * math.log2(v * total / (sum(row) * (rows[0][j] + rows[1][j])))
            for row in rows
            for j, v in enumerate(row)
            if v
        )

    chi = sum((bins[0][i] - bins[1][i]) ** 2 / max(1, bins[0][i] + bins[1][i]) for i in range(16))
    return dict(
        ok=correct and peak_heap < 65536 and obj.peak_stash_blocks * 68 < 65536,
        peak_path_stash_heap_bytes=peak_heap,
        physical_bins=16,
        samples=len(order),
        direct_mi_bits=mi(before),
        path_mi_bits=mi(bins),
        chi_square=chi,
        degrees_freedom=15,
        full_scan_bytes=n * 64,
        request_and_reply_bytes=wire,
        peak_stash_payload_bytes=obj.peak_stash_blocks * 68,
        trusted_metadata_entries=len(obj.positions) + len(obj._versions),
        counts=bins,
    )


def large_oram():
    """Measure wire bytes on a real 65,536-block tree in the caller's benchmark process."""
    from .path_oram import PathORAM

    size, n = 64, 65536
    tree = PathORAM(n, size)
    indices = random.Random(391).sample(range(n), 128)
    good, wire, pending_bytes = True, 0, 0
    for write in (True, False):
        for i in indices:
            value = i.to_bytes(size, "big")
            seen, stats = tree.access(i, value if write else None, measure_stash=True)
            good &= seen == (bytes(size) if write else value)
            wire = stats["transferred_bytes"]
            pending_bytes = max(pending_bytes, stats["path_stash_heap_bytes"])
    return dict(
        ok=good,
        blocks=n,
        block_bytes=size,
        calls=2 * len(indices),
        populated=len(indices),
        full_scan_bytes=size * n,
        path_wire_bytes=wire,
        ratio=size * n / wire,
        peak_path_stash_heap_bytes=pending_bytes,
    )


def protocols():
    from .session_pi import project, check_endpoints
    import copy

    def msg(a, b, t, **kw):
        return dict(zip(("from", "to", "tag"), (a, b, t)), **kw)

    roles = ["coordinator", "worker", "peer", "cloud"]
    prefix = [
        msg("coordinator", "worker", "grant", on_recv=["open", "gpu"]),
        msg("worker", "peer", "dispatch"),
        msg("peer", "cloud", "compute"),
    ]
    traces = []
    for branch in ("success", "timeout", "abort"):
        traces.append(
            prefix
            + [
                msg("cloud", "peer", branch),
                msg("peer", "worker", branch),
                msg("worker", "coordinator", branch, on_send=["close", "gpu"]),
            ]
        )
    endpoint = project(roles, traces)
    valid, timing = measure(lambda: check_endpoints(project(roles, traces)))
    leak = copy.deepcopy(endpoint)
    leak["worker"][-1][-1] = (*leak["worker"][-1][-1][:4], "none", "")
    skew = copy.deepcopy(endpoint)
    skew["worker"][0][-1] = (*skew["worker"][0][-1][:3], 2, *skew["worker"][0][-1][4:])
    cycle = {
        p: [
            [
                ("recv", roles[(i - 1) % 3], "go", 1, "none", ""),
                ("send", roles[(i + 1) % 3], "go", 1, "none", ""),
            ]
        ]
        for i, p in enumerate(roles[:3])
    }
    mutations = {
        name: measure(lambda: check_endpoints(case), 9)
        for name, case in [("leak", leak), ("version", skew), ("cycle", cycle)]
    }
    checks = {name: result for name, (result, _) in mutations.items()}
    return dict(
        ok=valid["ok"] and all(not x["ok"] for x in checks.values()),
        valid=valid,
        happy_path_only_passes=True,
        mutants=checks,
        timing=timing,
        mutant_timings={name: clock for name, (_, clock) in mutations.items()},
    )


def chronos(steps):
    from .vdf_chronos import prove, verify

    seed = b"law-six/axiom-zero/baseline-v1"
    proof, slow = measure(lambda: prove(seed, steps), 1)
    yes, fast = measure(lambda: verify(seed, steps, proof), 9)
    cases = [(seed, steps - 1, proof), (seed + b"x", steps, proof)]
    for field in ("pi", "y"):
        for i in (0, 73, 245, 511):
            value = proof[field]
            cases.append(
                (
                    seed,
                    steps,
                    dict(proof, **{field: value[:i] + ("1" if value[i] == "0" else "0") + value[i + 1 :]}),
                )
            )
    measured = [measure(lambda: verify(*case), 5) for case in cases]
    mutants = [accepted for accepted, _ in measured]
    return dict(
        mutant_verify_ms=[clock["median_ms"] for _, clock in measured],
        ok=yes and not any(mutants),
        steps=steps,
        prove=slow,
        verify=fast,
        ratio=slow["median_ms"] / fast["median_ms"],
        rejected=sum(not x for x in mutants),
        total=len(mutants),
        proof=proof,
    )


def storage():
    from .lrc_diamond import Diamond, _eval, unique_polynomial

    d = Diamond()
    data = b"abcdefgh"
    encoded = d.encode(data)
    calls = []

    def read(i):
        calls.append(i)
        return encoded[i]

    exact = all(d.repair(i, read) == encoded[i] for i in range(d.n))
    losses = [
        d.recover({i: v for i, v in enumerate(encoded) if (i // 3) % 3 != node}) == data for node in range(3)
    ]
    positions = (1, 4, 6, 9, 13, 16)
    corruption = (37, 18, 241, 84, 3, 198)
    noisy = bytearray(encoded)
    rs = bytearray(_eval(data, x) for x in d.points)
    for i, mask in zip(positions, corruption):
        noisy[i] ^= mask
        rs[i] ^= mask
    radius = (d.n - d.k) // 2
    rs_result = unique_polynomial(d.points, rs, d.k - 1, set(), radius)
    recovered, timing = measure(lambda: d.list_decode(bytes(noisy), len(positions), crc32(data)), 3)
    return dict(
        ok=exact and all(losses) and rs_result is None and recovered.get("data_hex") == data.hex(),
        n=d.n,
        k=d.k,
        d=d.distance,
        baseline_repair_shards=d.k,
        local_repair_shards=len(calls) // d.n,
        three_node_losses=losses,
        unique_radius=(d.distance - 1) // 2,
        rs_radius=radius,
        rs_unique_result="unrecoverable" if rs_result is None else bytes(rs_result).hex(),
        injected=len(positions),
        indices=positions,
        masks=corruption,
        list_result=recovered,
        list_timing=timing,
    )


def mutation_cases():
    return [
        ("ratio", "return 1/(x-37)", {"x": [0, 50]}),
        ("floor", "return 10//(x+5)", {"x": [-12, 12]}),
        ("modulo", "return 3%(x-11)", {"x": [1, 25]}),
        ("index", "return [3,4,5][x]", {"x": [0, 3]}),
        ("negative_index", "return [1,4][x]", {"x": [-3, 0]}),
        ("other_axis", "return 1/(x-y-1)", {"x": [0, 9], "y": [0, 9]}),
        ("ram", "assert x != 2.49\nreturn x", {"x": [240, 260, 100]}),
        ("mask", "assert (x & 7) != 5\nreturn x", {"x": [0, 16]}),
        ("branch", "if x > 3:\n    return 1/(x-7)\nreturn 2", {"x": [0, 10]}),
        ("overwrite", "y = x*2\nassert y != 18\nreturn y", {"x": [0, 20]}),
    ]


def concolic():
    from .concolic_prover import check

    results = []
    for name, body, domains in mutation_cases():
        source = "def f(" + ",".join(domains) + "):\n    " + body.replace("\n", "\n    ")
        # Only the ten static, repository-owned fixtures above reach the Python oracle.
        # User-supplied numeric contracts are only interpreted by concolic_prover.
        env = {"__builtins__": {}}
        exec(compile(source, "<fixed-arithmetic-fixture>", "exec"), env)
        fn = env["f"]
        nominal = {
            k: ((span[0] + span[1]) // 2) / (span[2] if len(span) == 3 else 1) for k, span in domains.items()
        }
        nominal = {k: int(x) if len(domains[k]) == 2 else x for k, x in nominal.items()}
        nominal_value = fn(**nominal)
        res, t = measure(lambda: check(source, "f", domains), 3)
        confirmed = False
        if res.get("status") == "counterexample":
            try:
                fn(**res["inputs"])
            except (IndexError, AssertionError, ZeroDivisionError) as exc:
                confirmed = type(exc).__name__ == res["violation"]
        results.append(
            dict(
                case=name,
                status=res["status"],
                inputs=res.get("inputs"),
                nominal=nominal,
                nominal_value=nominal_value,
                oracle_confirmed=confirmed,
                median_ms=t["median_ms"],
            )
        )
    return dict(
        ok=all(x["oracle_confirmed"] for x in results),
        syntax_rejected=0,
        nominal_passed=len(results),
        found=sum(x["status"] == "counterexample" for x in results),
        cases=results,
    )


def benchmark(*, hardware=False, steps=4096):
    from .axiom_silicon_bench import benchmark_cpu, benchmark_gpu

    if type(steps) is not int or not 1 <= steps <= 100000:
        raise ValueError("expected a bounded work factor")
    results = dict(
        silicon=benchmark_cpu(),
        cbf=control(),
        aci=adaptive(),
        oram=oram(),
        mpst=protocols(),
        vdf=chronos(steps),
        lrc=storage(),
        concolic=concolic(),
    )
    if hardware:
        results["silicon"]["gpu"] = benchmark_gpu()
        results["silicon"]["ok"] &= results["silicon"]["gpu"]["ok"]
    return dict(ok=all(v["ok"] for v in results.values()), results=results, auto_activated=False)
