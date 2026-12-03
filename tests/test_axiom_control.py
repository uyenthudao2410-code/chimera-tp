"""Independent oracles for the finite-field, safety, prediction and protocol primitives."""

import itertools
import math
import random
import unittest
from unittest.mock import patch

from chimera_tp.platform.frontier import silicon_forge as forge
from chimera_tp.platform.frontier.cbf_governor import BarrierQP, govern
from chimera_tp.platform.frontier.conformal_shield import AdaptiveConformal
from chimera_tp.platform.frontier.hijack_engines import ntt_wildcard_match
from chimera_tp.platform.frontier.session_pi import compile_protocol
from chimera_tp.platform.frontier.vdf_arithmetic import power_product
from chimera_tp.platform.frontier.vdf_chronos import N, SoakTicket, beacon, prove, seal, unseal, verify
from chimera_tp.platform.frontier.concolic_prover import check, staged_contracts


class WorkstationReservationTests(unittest.TestCase):
    def test_non_windows_reservation_is_passive(self):
        import os
        from chimera_tp.platform.gpu_reservation import reserve_workstation_gpu, workstation_gpu_reserved

        if os.name == "nt":
            self.skipTest("portable fallback only")
        with reserve_workstation_gpu() as acquired:
            self.assertFalse(acquired)
            self.assertFalse(workstation_gpu_reserved())

    def test_cad_harness_defers_other_processes_and_releases_on_failure(self):
        import os
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from chimera_tp.platform import gpu_reservation
        from chimera_tp.platform.app_harness import AutoCadOrgan

        if os.name != "nt":
            self.skipTest("Windows cooperative GPU reservation")
        package_dir = str(Path(gpu_reservation.__file__).resolve().parents[2])
        check = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from chimera_tp.platform.frontier.reactor_worker import invoke; "
            "result = invoke([]); print(result['reason'])"
        )
        run_command = subprocess.run
        with tempfile.TemporaryDirectory() as tmp:
            drawing = Path(tmp, "fixture.dwg")
            drawing.touch()

            def observe(*args, **kwargs):
                self.assertTrue(gpu_reservation.workstation_gpu_reserved())
                with gpu_reservation.reserve_workstation_gpu() as nested:
                    self.assertTrue(nested)
                result = run_command(
                    [sys.executable, "-I", "-S", "-c", check, package_dir],
                    capture_output=True, text=True, check=True, timeout=15,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(result.stdout.strip(), "workstation_gpu_reserved")
                raise subprocess.TimeoutExpired("cad-fixture", 5)

            with (
                patch.object(AutoCadOrgan, "find_accoreconsole", return_value="cad-fixture"),
                patch("chimera_tp.platform.app_harness.subprocess.run", side_effect=observe),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                AutoCadOrgan.accore_script(drawing, ["_.REGEN"])
        self.assertFalse(gpu_reservation.workstation_gpu_reserved())


class NumericKernelTests(unittest.TestCase):
    def test_transform_against_quadratic_dft(self):
        rng = random.Random(255)
        for size in (1, 2, 4, 8, 16, 32, 64):
            data = [rng.randrange(-2*forge.P, 2*forge.P) for _ in range(size)]
            root = pow(3, (forge.P - 1)//size, forge.P)
            expected = [sum(x * pow(root, i*j, forge.P) for i,x in enumerate(data)) % forge.P for j in range(size)]
            for lanes in (0, 1, 8, 16):
                with self.subTest(size=size, lanes=lanes):
                    self.assertEqual(forge.transform(data, lanes=lanes), expected)
                    self.assertEqual(forge.transform(expected, inverse=True, lanes=lanes), [x % forge.P for x in data])

    def test_differential_unicode_and_modular_filter(self):
        rng = random.Random(419)
        alphabet = ["a", "?", "\x00", "ắ", "\U0001f680", "\ud800", "\uffff"]
        for marker in ("?", "a", "", "??"):
            for _ in range(30):
                text = "".join(rng.choices(alphabet, k=23))
                m = rng.randrange(1, 10)
                j = rng.randrange(0, 24-m)
                pattern = text[j:j+m] if j%2 else "".join(rng.choices(alphabet, k=m))
                expected = [i for i in range(len(text)-m+1)
                            if all(p == marker or p == text[i+k] for k,p in enumerate(pattern))]
                self.assertEqual(ntt_wildcard_match(text, pattern, wildcard=marker), expected)

    def test_residue_lanes_tails_and_rx_denied(self):
        from chimera_tp.platform.frontier import wx_arithmetic
        rng = random.Random(771)
        for n in (0, 1, 7, 8, 15, 16, 17, 67):
            a = [rng.randrange(-30000, 1000000) for _ in range(n)]
            b = list(reversed(a))
            for width in (0, 8, 16):
                self.assertEqual(forge.residue_add(a, b, 997, lanes=width), [(x+y)%997 for x,y in zip(a,b)])
        with patch.object(wx_arithmetic, "select", return_value=None):
            data = b"0123456789"
            self.assertEqual(forge.affine_bytes(data, 0x0102040810204080), data)
            self.assertEqual(forge.transform([4, 7]), [11, forge.P-3])
            self.assertEqual(list(forge.gf64_batch([7], [1])), [7])
        self.assertIsNone(wx_arithmetic.select("unrecognized", 1, 15))
        self.assertIsNone(wx_arithmetic.select("affine", 64, 0))

    def test_gf64_independent_polynomial_division(self):
        rng = random.Random(3)
        a = [rng.getrandbits(64) for _ in range(70)] + [0, 1, (1<<64)-1]
        b = a[::-1]
        expected = []
        for x,y in zip(a,b):
            product = 0
            for i in range(64):
                if (x >> i) & 1:
                    product ^= y << i
            while product.bit_length() > 64:
                product ^= ((1<<64) | 0x1b) << (product.bit_length()-65)
            expected.append(product)
        for native in (False, True):
            self.assertEqual(list(forge.gf64_batch(a, b, native=native)), expected)

    def test_affine_and_wildcard_fallback(self):
        with patch.object(forge, "_lib", return_value=None):
            self.assertFalse(forge.capabilities()["native"])
            self.assertEqual(forge.affine_bytes(bytes(range(256)), 0x0102040810204080), bytes(range(256)))
            pair = next((i, math.isqrt(forge.P-i*i)) for i in range(math.isqrt(forge.P)+1)
                        if math.isqrt(forge.P-i*i)**2 + i*i == forge.P)
            self.assertEqual(ntt_wildcard_match("".join(map(chr, pair)), "\0\0"), [])
            self.assertEqual(ntt_wildcard_match("ắ一下ắ你好", "ắ??"), [0, 3])

    def test_direct_dll_default_zero_wx_and_explicit_wx_parity(self):
        import os
        from chimera_tp.platform.frontier import wx_arithmetic

        rng = random.Random(909)
        a64 = [rng.getrandbits(64) for _ in range(32)]
        b64 = [rng.getrandbits(64) for _ in range(32)]
        raw = bytes(rng.randrange(256) for _ in range(131))
        matrix, bias = 0x0102040810204080, 0x5A
        ntt_in = [rng.randrange(forge.P) for _ in range(64)]
        ra = [rng.randrange(997) for _ in range(37)]
        rb = [rng.randrange(997) for _ in range(37)]

        clean_env = {k: v for k, v in os.environ.items() if k != wx_arithmetic.WX_OPT_IN_ENV}
        with patch.dict(os.environ, clean_env, clear=True), patch.dict(wx_arithmetic._PLANS, {}, clear=True):
            caps = forge.capabilities()
            self.assertFalse(caps["wx_enabled"])
            self.assertEqual(caps["wx_plans"], [])
            self.assertIsNone(wx_arithmetic.select("gf64", 1, 15))
            self.assertIsNone(wx_arithmetic.select("affine", 64, 15))
            self.assertIsNone(wx_arithmetic.select("butterfly", 16, 15))

            gf_default = list(forge.gf64_batch(a64, b64))
            aff_default = forge.affine_bytes(raw, matrix, bias)
            ntt_default = forge.transform(ntt_in)
            ntt_inv_default = forge.transform(ntt_default, inverse=True)
            add_default = forge.residue_add(ra, rb, 997)

            # Default direct-DLL/scalar execution must allocate zero W->RX plans.
            self.assertEqual(wx_arithmetic._PLANS, {})
            self.assertEqual(ntt_inv_default, ntt_in)

            # Explicit opt-in W->RX path must match direct-DLL/scalar bit-for-bit.
            self.assertEqual(list(forge.gf64_batch(a64, b64, use_wx=True)), gf_default)
            self.assertEqual(forge.affine_bytes(raw, matrix, bias, use_wx=True), aff_default)
            self.assertEqual(forge.transform(ntt_in, use_wx=True), ntt_default)
            self.assertEqual(forge.transform(ntt_default, inverse=True, use_wx=True), ntt_in)
            self.assertEqual(forge.residue_add(ra, rb, 997, use_wx=True), add_default)

            with patch.dict(os.environ, {wx_arithmetic.WX_OPT_IN_ENV: "1"}):
                self.assertTrue(wx_arithmetic.wx_enabled())
                self.assertTrue(forge.capabilities()["wx_enabled"])


class GovernorTests(unittest.TestCase):
    def test_minimum_distance_and_all_constraints(self):
        for row, bound in [([1, 1], .5), ([1, 2], .8), ([2, -1], .25)]:
            nominal = [.95, .25]
            x = BarrierQP(nominal, [(row, bound)]).project()
            dist = lambda a: sum((c-b)**2 for c,b in zip(a, nominal))
            self.assertTrue(all(0 <= v <= 1 for v in x))
            self.assertLessEqual(sum(v*w for v,w in zip(x,row)), bound+1e-9)
            grid = itertools.product((i/40 for i in range(41)), repeat=2)
            best = min(dist(p) for p in grid if sum(v*w for v,w in zip(p,row)) <= bound)
            self.assertLessEqual(dist(x), best + 1e-10)
        self.assertIsNone(BarrierQP([1], [([1], -.1)]).project())

    def test_hard_guard_and_bounded_disturbance(self):
        barrier = dict(margin=.2, drift=-.1, gains=[-.25], disturbance_bound=.04)
        for guard in (None, {}, dict(accepted=True, decision="defer")):
            self.assertIsNone(govern([1.], [barrier], dt_s=1, gamma=1, guard=guard)["control"])
        u, = govern([1.], [barrier], dt_s=1, gamma=1, guard=dict(accepted=True, decision="accept"))["control"]
        for noise in (-.04, 0, .04):
            self.assertGreaterEqual(.2-.1-.25*u+noise, -1e-12)

    def test_outside_safe_set_and_infeasible_provide_safe_fallback_control(self):
        guard = dict(accepted=True, decision="accept")
        breached = [dict(margin=-0.05, drift=0.0, gains=[-1.0, -0.5], disturbance_bound=0.01)]
        out = govern([0.8, 0.4], breached, dt_s=1.0, gamma=0.5, guard=guard)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "outside_safe_set")
        self.assertIsNone(out["control"])
        self.assertEqual(out["safe_fallback_control"], [0.0, 0.0])
        self.assertFalse(out["auto_activated"])

        infeasible = [dict(margin=0.01, drift=-1.0, gains=[-0.5, -0.5], disturbance_bound=0.01)]
        inf = govern([0.8, 0.4], infeasible, dt_s=1.0, gamma=0.5, guard=guard)
        self.assertFalse(inf["ok"])
        self.assertEqual(inf["reason"], "infeasible")
        self.assertIsNone(inf["control"])
        self.assertEqual(inf["safe_fallback_control"], [0.0, 0.0])

    def test_4d_12_barrier_infeasible_and_feasible_kkt_and_latency(self):
        import statistics
        import time

        def dot(a, b):
            return sum(x * y for x, y in zip(a, b))

        def solve_small(mat, rhs):
            a = [r + [v] for r, v in zip(mat, rhs)]
            sz = len(a)
            for i in range(sz):
                j = max(range(i, sz), key=lambda j: abs(a[j][i]))
                if abs(a[j][i]) < 1e-13:
                    return None
                a[i], a[j] = a[j], a[i]
                scale = a[i][i]
                a[i] = [v / scale for v in a[i]]
                for j in range(sz):
                    if j != i:
                        k = a[j][i]
                        a[j] = [v - k * y for v, y in zip(a[j], a[i])]
            return [r[-1] for r in a]

        # 1. Both anti-parallel and subtle 4D/12-barrier infeasible polytopes must finish well under 5 ms.
        infeas_cases = [
            [
                ([1, 1, 1, 1], 1.5), ([-1, -1, -1, -1], -2.5), ([1, -1, 1, -1], 0.3), ([-1, 1, -1, 1], 0.3),
                ([2, 1, -1, 1], 1.1), ([1, 2, 1, -1], 1.1), ([-1, 1, 2, 1], 1.1), ([1, -1, 1, 2], 1.1),
                ([3, 1, 1, 1], 2.0), ([1, 3, 1, 1], 2.0), ([1, 1, 3, 1], 2.0), ([1, 1, 1, 3], 2.0),
            ],
            [
                ([1, 1, 1, 1], 1.0), ([-1, 0.2, 0.2, 0.2], -0.6), ([0.2, -1, 0.2, 0.2], -0.6),
                ([0.2, 0.2, -1, 0.2], -0.6), ([0.2, 0.2, 0.2, -1], -0.6), ([2, 1, -1, 1], 1.2),
                ([1, 2, 1, -1], 1.2), ([-1, 1, 2, 1], 1.2), ([1, -1, 1, 2], 1.2),
                ([1, 1, -1, -1], 0.4), ([-1, -1, 1, 1], 0.4), ([1, -1, -1, 1], 0.4),
            ],
        ]
        for rows in infeas_cases:
            qp = BarrierQP([0.9, 0.8, 0.7, 0.6], rows)
            samples = []
            for _ in range(15):
                t0 = time.perf_counter_ns()
                res = qp.project()
                samples.append((time.perf_counter_ns() - t0) / 1e6)
                self.assertIsNone(res)
            self.assertLess(statistics.median(samples), 5.0)

        # 2. 120 feasible 1D-4D cases (including 4D/12-barrier) verified against exact KKT conditions (< 1e-11).
        rng = random.Random(202612)
        feas_times = []
        for idx in range(120):
            n = (idx % 4) + 1
            m = 12 if (idx % 4 == 3 and idx >= 60) else rng.randint(1, 12)
            anchor = [rng.uniform(0.05, 0.95) for _ in range(n)]
            nominal = [rng.uniform(-0.3, 1.3) for _ in range(n)]
            cons = []
            for _ in range(m):
                a = [rng.uniform(-2.5, 2.5) for _ in range(n)]
                cons.append((a, dot(a, anchor) + rng.uniform(0.0, 0.35)))
            qp = BarrierQP(nominal, cons)
            t0 = time.perf_counter_ns()
            x = qp.project()
            dt_ms = (time.perf_counter_ns() - t0) / 1e6
            feas_times.append(dt_ms)
            self.assertIsNotNone(x)
            self.assertTrue(all(0.0 <= v <= 1.0 for v in x))
            primal = max(0.0, max(dot(a, x) - b for a, b in qp.rows))
            self.assertLess(primal, 1e-11)
            grad = [ui - xi for ui, xi in zip(qp.u, x)]
            if math.sqrt(dot(grad, grad)) >= 1e-12:
                active_rows = [(a, b) for a, b in qp.rows if abs(dot(a, x) - b) < 1e-9]
                best_stat = float("inf")
                for k in range(1, min(n, len(active_rows)) + 1):
                    for sub in itertools.combinations(active_rows, k):
                        As = [a for a, _ in sub]
                        lam = solve_small([[dot(a, c) for c in As] for a in As], [dot(a, grad) for a in As])
                        if lam is not None and min(lam) >= -1e-11:
                            recon = [sum(l * a[d] for l, a in zip(lam, As)) for d in range(n)]
                            st = math.sqrt(sum((grad[d] - recon[d]) ** 2 for d in range(n)))
                            if st < best_stat:
                                best_stat = st
                self.assertLess(best_stat, 1e-11)
        self.assertLess(statistics.median(feas_times), 5.0)
        self.assertLess(max(feas_times), 5.0)

    def test_conformal_updates_only_after_observation(self):
        state = AdaptiveConformal(alpha=.1, gamma=.05, window=9, calibration=[.25]*9)
        self.assertEqual(state.interval(10.), {"kind":"interval","lower":9.75,"upper":10.25})
        misses = 0
        for error in [2., .1, 10., .01]*20:
            cutoff = state.cutoff()
            misses += error > cutoff
            self.assertEqual(state.update(error), error > cutoff)
        summary = state.report()
        self.assertEqual(summary["misses"], misses)
        self.assertAlmostEqual(misses-.1*summary["steps"], summary["telescoping_error"])
        self.assertEqual(summary["bounded_score_count"], 9)


class SessionAndDelayedWorkTests(unittest.TestCase):
    def test_protocol_choice_and_state_budget(self):
        roles = ["producer","store"]
        send = {"from":"producer","to":"store","tag":"value"}
        receive = {"from":"store","to":"producer","tag":"done"}
        small = compile_protocol(roles, [[send, receive]], max_states=1)
        self.assertFalse(small["complete"])
        self.assertEqual(small["reason"], "state_budget")
        self.assertEqual(compile_protocol(roles, [[send],[receive]])["reason"], "nonprojectable_choice")
        self.assertTrue(compile_protocol(roles, [[send,receive]])["complete"])

    def test_vdf_equation_and_capsule_integrity(self):
        for i in range(6):
            self.assertEqual(power_product(3, 2*i, 44, 67+i, N), pow(3, 2*i, N)*pow(44, 67+i, N)%N)
        capsule = seal(b"payload", 160)
        seed = bytes.fromhex(capsule["seed"])
        proof = prove(seed, 160)
        self.assertEqual(unseal(capsule, proof), b"payload")
        self.assertFalse(verify(seed, 159, proof))
        legacy = {k: v for k,v in proof.items() if k != "challenge"}
        self.assertTrue(verify(seed, 160, legacy))
        self.assertFalse(verify(seed, 160, {**proof, "challenge": "0"*32}))
        with patch("chimera_tp.platform.frontier.vdf_chronos._prime", return_value=int(proof["challenge"],16)+2):
            self.assertFalse(verify(seed, 160, proof))
        with patch("chimera_tp.platform.frontier.vdf_arithmetic._library", return_value=None):
            self.assertTrue(verify(seed, 160, proof))
            self.assertEqual(prove(seed, 160), proof)
        for field in ("nonce", "ciphertext", "tag"):
            raw = bytearray.fromhex(capsule[field])
            raw[0] ^= 1
            with self.assertRaises(ValueError):
                unseal({**capsule, field:raw.hex()}, proof)

    def test_monotonic_soak_and_beacon_replay(self):
        now = [10.]
        ticket = SoakTicket("00"*32, 150, 5, clock=lambda:now[0])
        proof = prove(ticket.seed, 150)
        self.assertFalse(ticket.assess(ticket.policy, proof)["eligible"])
        now[0] = 15.
        self.assertEqual(ticket.assess(ticket.policy, proof), dict(eligible=True,auto_activated=False))
        self.assertFalse(ticket.assess("11"*32, proof)["eligible"])
        proof = prove(b"beacon/"+(73).to_bytes(8,"big")+b"seed", 150)
        self.assertEqual(len(beacon(b"seed", 73, 150, proof)), 64)
        with self.assertRaises(ValueError):
            beacon(b"seed", 74, 150, proof)

    def test_vdf_canonical_quotient_rejects_sign_malleability(self):
        from chimera_tp.platform.frontier.vdf_chronos import _encode, _group, _prime

        steps = 160
        half = N // 2
        seen_raw_signs = set()
        for epoch in range(12):
            seed = b"beacon/" + epoch.to_bytes(8, "big") + b"malleability-probe"
            proof = prove(seed, steps)
            g = _group(seed, steps)
            y_raw = g
            for _ in range(steps):
                y_raw = y_raw * y_raw % N
            seen_raw_signs.add(y_raw <= half)

            y = int(proof["y"], 16)
            pi = int(proof["pi"], 16)
            self.assertTrue(0 < y <= half)
            self.assertTrue(0 < pi <= half)
            self.assertGreater(pi, 1)
            self.assertTrue(verify(seed, steps, proof))
            valid_beacon = beacon(b"malleability-probe", epoch, steps, proof)
            self.assertEqual(len(valid_beacon), 64)

            ym = N - y
            ell_m = _prime(g, ym, steps)
            # 1. Direct (N - y, N - pi) with recomputed ell' = _prime(g, N - y, steps).
            forged_direct = dict(
                steps=steps, y=_encode(ym).hex(), pi=_encode(N - pi).hex(), challenge=f"{ell_m:032x}"
            )
            # 2. Adaptive (N - y, N - g^(floor(2^t / ell'))) satisfying pi'^ell' * g^r == N - y mod N.
            pi_adapt_raw = pow(g, (1 << steps) // ell_m, N)
            forged_adaptive = dict(
                steps=steps, y=_encode(ym).hex(), pi=_encode(N - pi_adapt_raw).hex(), challenge=f"{ell_m:032x}"
            )
            # 3. Canonical pi' paired with non-canonical y' = N - y.
            forged_neg_y = dict(
                steps=steps,
                y=_encode(ym).hex(),
                pi=_encode(min(pi_adapt_raw, N - pi_adapt_raw)).hex(),
                challenge=f"{ell_m:032x}",
            )
            # 4. Canonical y paired with non-canonical pi' = N - pi.
            forged_neg_pi = dict(
                steps=steps, y=proof["y"], pi=_encode(N - pi).hex(), challenge=proof["challenge"]
            )
            for forged in (forged_direct, forged_adaptive, forged_neg_y, forged_neg_pi):
                self.assertFalse(verify(seed, steps, forged))
                with self.assertRaises(ValueError):
                    beacon(b"malleability-probe", epoch, steps, forged)
            if len(seen_raw_signs) == 2:
                break
        self.assertEqual(seen_raw_signs, {False, True})

    def test_vdf_operations_via_public_dispatch(self):
        from chimera_tp.platform.frontier.axiom_zero import dispatch
        call = lambda op, **inputs: dispatch("axiom_vdf", dict(op=op, **inputs))
        ticket = call("start_soak", policy_sha256="aa"*32, steps=160, minimum_seconds=.001)
        proof = call("prove", seed_hex=ticket["seed_hex"], steps=160)["proof"]
        result = call("assess_soak", ticket=ticket["ticket"], policy_sha256="aa"*32, proof=proof)
        self.assertTrue(result["ok"])
        self.assertFalse(result["auto_activated"])
        self.assertFalse(call("assess_soak", ticket=ticket["ticket"], policy_sha256="bb"*32, proof=proof)["eligible"])
        box = call("seal", payload_hex="0011", steps=160)["capsule"]
        proof = call("prove", seed_hex=box["seed"], steps=160)["proof"]
        self.assertEqual(call("unseal", capsule=box, proof=proof)["payload_hex"], "0011")
        preimage = b"beacon/" + (9).to_bytes(8,"big") + b"joint"
        proof = call("prove", seed_hex=preimage.hex(), steps=160)["proof"]
        self.assertEqual(len(call("beacon", seed_hex=b"joint".hex(), epoch=9, steps=160, proof=proof)["value"]), 64)

    def test_numeric_contract_evidence_and_inconclusive_outcomes(self):
        src = "def f(x):\n    return (x or 2) + 1\n"
        domains = {"x":[-3,3]}
        self.assertTrue(check(src,"f",domains,bounds=[-2,4])["ok"])
        reject = check(src,"f",domains,bounds=[0,4])
        self.assertEqual(reject["status"], "counterexample")
        self.assertLess((reject["inputs"]["x"] or 2)+1, 0)
        self.assertEqual(check("def f(x): return abs(x)","f",domains)["status"], "unsupported")
        self.assertFalse(check("def f(x): return x\ndef f(x): return -1","f",domains)["ok"])
        self.assertEqual(check("def f(x): return [1] * x", "f", domains)["status"], "unsupported")
        large = "def f(x):\n" + "    x = x + x\n" * 16 + "    return x"
        self.assertEqual(check(large, "f", domains)["status"], "unsupported")
        case = "def f(x):\n    if x == 41:\n        return 1 / (x - 41)\n    return 0"
        self.assertEqual(check(case, "f", {"x":[0,1000]}, max_probes=1)["status"], "inconclusive")
        blocked = staged_contracts([dict(path="./m.py", numeric_contracts=[dict(function="f",domains={"x":[0,100]})])],
                                   {"m.py":case})
        self.assertEqual(blocked["checks"][0]["inputs"], {"x":41})


if __name__ == "__main__":
    unittest.main()
