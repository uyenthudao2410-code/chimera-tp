"""RC2 polish tests: StripedDiamond LRC, wildcard auto-router, device router, and Law-7 tiers."""

from __future__ import annotations

import hashlib
import os
import random
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from chimera_tp.platform.frontier import hijack_engines, reactor_worker, silicon_forge
from chimera_tp.platform.frontier.axiom_zero import dispatch as axiom_dispatch
from chimera_tp.platform.frontier.engine import (
    FRONTIER_PROMOTION_TIERS,
    ChimeraFrontierEngine,
)
from chimera_tp.platform.frontier.lrc_diamond import Diamond, StripedDiamond

REPO_ROOT = Path(__file__).resolve().parents[1]


def _regex_oracle(text: str, pattern: str, wildcard: str = "?") -> list[int]:
    if not pattern or len(pattern) > len(text):
        return []
    expr = "".join("." if c == wildcard else re.escape(c) for c in pattern)
    return [m.start() for m in re.finditer("(?=" + expr + ")", text, re.DOTALL)]


class StripedDiamondTests(unittest.TestCase):
    def test_legacy_diamond_backward_compatibility(self) -> None:
        base = Diamond(groups=6, k=8)
        striped = StripedDiamond(groups=6, k=8)
        self.assertIsInstance(striped, Diamond)
        sample = b"CHIMERA8"
        word = base.encode(sample)
        self.assertEqual(striped.encode(sample), word)
        enc = striped.encode_payload(sample)
        self.assertEqual(bytes(s[0] for s in enc["shards"]), word)

    def test_arbitrary_payload_sizes_repair_group_loss_and_tamper(self) -> None:
        codec = StripedDiamond(groups=6, k=8)
        rng = random.Random(20261203)
        payloads = [
            b"",
            b"\x7f",
            b"chimera-lrc13",
            rng.randbytes(16 * 1024),
        ]

        for payload in payloads:
            with self.subTest(size=len(payload)):
                t0 = time.perf_counter()
                enc = codec.encode_payload(payload)
                encode_ms = (time.perf_counter() - t0) * 1000.0

                shards = enc["shards"]
                expected_sha = hashlib.sha256(payload).hexdigest()
                self.assertEqual(len(shards), 18)
                self.assertEqual(enc["original_len"], len(payload))
                self.assertEqual(enc["stripes"], (len(payload) + 7) // 8)
                self.assertEqual(enc["payload_sha256"], expected_sha)
                self.assertEqual(len(enc["shard_sha256s"]), 18)
                self.assertEqual(
                    enc["shard_sha256s"],
                    [hashlib.sha256(s).hexdigest() for s in shards],
                )
                if len(payload) == 16 * 1024:
                    self.assertLess(encode_ms, 20.0, f"16 KiB encode took {encode_ms:.2f} ms")

                # Single-shard repair must touch ONLY its 2 local coset neighbors.
                for missing in (0, 1, 2, 7, 14, 17):
                    touched: list[int] = []

                    def _reader(idx: int) -> bytes:
                        touched.append(idx)
                        return shards[idx]

                    repaired = codec.repair_payload_shard(missing, _reader)
                    self.assertEqual(repaired, shards[missing])
                    self.assertEqual(len(touched), 2)
                    self.assertEqual(len(set(touched)), 2)
                    self.assertTrue(
                        all(i != missing and (i // 3) == (missing // 3) for i in touched)
                    )

                # Full 3-node-group loss (lose an entire local coset of 3 shards) AND
                # 3-node striped loss (lose 2 full cosets = 6 shards, leaving 12 >= 11).
                for lost_group in range(6):
                    surviving_coset = {
                        i: s for i, s in enumerate(shards) if (i // 3) != lost_group
                    }
                    self.assertEqual(len(surviving_coset), 15)
                    self.assertEqual(
                        codec.recover_payload(
                            surviving_coset,
                            original_len=enc["original_len"],
                            payload_sha256=enc["payload_sha256"],
                        ),
                        payload,
                    )

                for lost_node in range(3):
                    surviving_node = {
                        i: s for i, s in enumerate(shards) if ((i // 3) % 3) != lost_node
                    }
                    self.assertEqual(len(surviving_node), 12)
                    self.assertEqual(
                        codec.recover_payload(
                            surviving_node,
                            original_len=enc["original_len"],
                            payload_sha256=enc["payload_sha256"],
                        ),
                        payload,
                    )

                # Minimum guaranteed survivor count (n - d + 1 = 11).
                min_surviving = {i: shards[i] for i in range(11)}
                self.assertEqual(
                    codec.recover_payload(
                        min_surviving,
                        original_len=enc["original_len"],
                        payload_sha256=enc["payload_sha256"],
                    ),
                    payload,
                )

                # Tamper rejection: wrong digest always raises payload_sha256_mismatch.
                bad_digest = ("0" if expected_sha[0] != "0" else "1") + expected_sha[1:]
                with self.assertRaisesRegex(ValueError, "payload_sha256_mismatch"):
                    codec.recover_payload(
                        min_surviving,
                        original_len=enc["original_len"],
                        payload_sha256=bad_digest,
                    )

                # Tamper rejection: flipping a byte in a pivot shard rejects with payload_sha256_mismatch.
                if payload:
                    tampered = dict(min_surviving)
                    tampered[0] = bytes([tampered[0][0] ^ 0xFF]) + tampered[0][1:]
                    with self.assertRaisesRegex(ValueError, "payload_sha256_mismatch"):
                        codec.recover_payload(
                            tampered,
                            original_len=enc["original_len"],
                            payload_sha256=enc["payload_sha256"],
                        )

    def test_axiom_lrc_payload_dispatch_and_json_bound(self) -> None:
        payload = b"CHIMERA-AXIOM-LRC-PAYLOAD-" * 17
        enc = axiom_dispatch("axiom_lrc", {"op": "encode_payload", "data_hex": payload.hex()})
        self.assertTrue(enc["ok"])
        self.assertEqual(len(enc["shards_hex"]), 18)
        self.assertEqual(enc["original_len"], len(payload))
        self.assertEqual(enc["payload_sha256"], hashlib.sha256(payload).hexdigest())

        # Repair shard 4 using ONLY its 2 local coset neighbors (3 and 5).
        repaired = axiom_dispatch(
            "axiom_lrc",
            {
                "op": "repair_payload_shard",
                "index": 4,
                "present_hex": {"3": enc["shards_hex"][3], "5": enc["shards_hex"][5]},
            },
        )
        self.assertTrue(repaired["ok"])
        self.assertEqual(repaired["shard_hex"], enc["shards_hex"][4])
        self.assertEqual(repaired["shard_sha256"], enc["shard_sha256s"][4])

        # Recover after losing node 1 (cosets 1 and 4 -> shards 3,4,5,12,13,14).
        survivors = {
            str(i): h for i, h in enumerate(enc["shards_hex"]) if ((i // 3) % 3) != 1
        }
        rec = axiom_dispatch(
            "axiom_lrc",
            {
                "op": "recover_payload",
                "present_hex": survivors,
                "original_len": enc["original_len"],
                "payload_sha256": enc["payload_sha256"],
            },
        )
        self.assertTrue(rec["ok"])
        self.assertEqual(bytes.fromhex(rec["data_hex"]), payload)

        # Tampered shard rejected via dispatch.
        bad_survivors = dict(survivors)
        raw0 = bytearray.fromhex(bad_survivors["0"])
        raw0[0] ^= 0x01
        bad_survivors["0"] = raw0.hex()
        tampered = axiom_dispatch(
            "axiom_lrc",
            {
                "op": "recover_payload",
                "present_hex": bad_survivors,
                "original_len": enc["original_len"],
                "payload_sha256": enc["payload_sha256"],
            },
        )
        self.assertFalse(tampered["ok"])
        self.assertEqual(tampered["detail"], "payload_sha256_mismatch")

        # Payloads > 256 KiB are rejected at the JSON hex boundary.
        oversized = axiom_dispatch(
            "axiom_lrc",
            {"op": "encode_payload", "data_hex": "00" * (256 * 1024 + 1)},
        )
        self.assertFalse(oversized["ok"])
        self.assertEqual(oversized["error"], "invalid_axiom_request")

    def test_large_chunked_payload_and_4mib_bound(self) -> None:
        codec = StripedDiamond(groups=6, k=8)
        # 300 KiB -> 38400 stripes (> _XOR_CHUNK=32768), exercises multi-chunk GF(256) path.
        payload = random.Random(99).randbytes(300 * 1024)
        enc = codec.encode_payload(payload)
        self.assertEqual(enc["stripes"], 38400)
        repaired = codec.repair_payload_shard(11, enc["shards"].__getitem__)
        self.assertEqual(repaired, enc["shards"][11])
        survivors = {i: s for i, s in enumerate(enc["shards"]) if ((i // 3) % 3) != 2}
        self.assertEqual(
            codec.recover_payload(
                survivors,
                original_len=enc["original_len"],
                payload_sha256=enc["payload_sha256"],
            ),
            payload,
        )
        with self.assertRaisesRegex(ValueError, "4 MiB"):
            codec.encode_payload(b"\x00" * (4 * 1024 * 1024 + 1))


class WildcardAutoRouterTests(unittest.TestCase):
    def test_short_anchored_routes_to_python_re_and_matches_oracle(self) -> None:
        text = (
            ("def chimera_node_v1(x): return x\n" * 60)
            + "def chimera_APEX_v9(x): return x\n"
            + "chimera_aaaa_v0\n"
        )
        pattern = "chimera_????_v?"
        res = hijack_engines.wildcard_match_auto(text, pattern)
        expected = _regex_oracle(text, pattern)
        self.assertEqual(res["backend"], "python_re")
        self.assertEqual(res["pattern_len"], 15)
        self.assertAlmostEqual(res["wildcard_ratio"], 5 / 15, places=5)
        self.assertEqual(res["matches"], expected)
        self.assertEqual(res["matches"], hijack_engines.ntt_wildcard_match(text, pattern))

        # Overlapping matches + newlines (re.DOTALL) + escaped regex metacharacters.
        overlap_text = "a.a\na.a.a\na"
        overlap_pat = "a?a"
        ov = hijack_engines.wildcard_match_auto(overlap_text, overlap_pat)
        self.assertEqual(ov["backend"], "python_re")
        self.assertEqual(ov["matches"], _regex_oracle(overlap_text, overlap_pat))
        self.assertEqual(ov["matches"], hijack_engines.ntt_wildcard_match(overlap_text, overlap_pat))
        self.assertEqual(ov["matches"], [0, 2, 4, 6, 8])

        meta_text = "a.xa!a.ya"
        meta_pat = "a.?a"
        meta = hijack_engines.wildcard_match_auto(meta_text, meta_pat)
        self.assertEqual(meta["backend"], "python_re")
        self.assertEqual(meta["matches"], [0, 5])
        self.assertEqual(meta["matches"], hijack_engines.ntt_wildcard_match(meta_text, meta_pat))

        # Long pattern with >= 6-char literal anchor and < 0.25 wildcard fraction routes to python_re.
        anchored_pat = ("ABCDEFGH" + "?") * 8 + "IJKL"  # len=76, 8/76=0.105 < 0.25
        anc_text = "zz" + anchored_pat.replace("?", "X") + "qq"
        anc = hijack_engines.wildcard_match_auto(anc_text, anchored_pat)
        self.assertEqual(anc["backend"], "python_re")
        self.assertEqual(anc["matches"], _regex_oracle(anc_text, anchored_pat))

    def test_long_dense_wildcard_routes_to_ntt_native_and_falls_back_cleanly(self) -> None:
        rng = random.Random(20261203)
        base = "".join(rng.choices("acgt", k=256))
        pattern = "".join("?" if (i % 3 == 0) else ch for i, ch in enumerate(base))
        self.assertEqual(len(pattern), 256)
        text = (
            "".join(rng.choices("acgt", k=500))
            + base
            + "".join(rng.choices("acgt", k=300))
            + base
            + "".join(rng.choices("acgt", k=200))
        )
        expected = _regex_oracle(text, pattern)
        self.assertGreaterEqual(len(expected), 2)

        res = hijack_engines.wildcard_match_auto(text, pattern)
        self.assertEqual(res["pattern_len"], 256)
        self.assertGreaterEqual(res["wildcard_ratio"], 0.20)
        self.assertEqual(res["matches"], expected)
        if silicon_forge._lib() is not None:
            self.assertEqual(res["backend"], "ntt_native")
        else:
            self.assertEqual(res["backend"], "python_re")

        # Explicitly verify native absence falls back cleanly to python_re with identical matches.
        with patch.object(silicon_forge, "_lib", return_value=None):
            fallback = hijack_engines.wildcard_match_auto(text, pattern)
        self.assertEqual(fallback["backend"], "python_re")
        self.assertEqual(fallback["matches"], expected)

        # Explicitly verify native presence routes to ntt_native even on hosts lacking a sidecar.
        with (
            patch.object(silicon_forge, "_lib", return_value=object()),
            patch.object(hijack_engines, "ntt_wildcard_match", return_value=expected) as mock_ntt,
        ):
            routed = hijack_engines.wildcard_match_auto(text, pattern)
        self.assertEqual(routed["backend"], "ntt_native")
        self.assertEqual(routed["matches"], expected)
        mock_ntt.assert_called_once()


class DeviceRouterTests(unittest.TestCase):
    def test_crossovers_for_ntt_gemm_rays_polar_and_dispatch(self) -> None:
        with (
            patch("chimera_tp.platform.gpu_reservation.workstation_gpu_reserved", return_value=False),
            patch.object(reactor_worker, "_cuda_available", return_value=True),
        ):
            # Small 24x128 NTT (3072 <= 16384) -> cpu_native
            ntt_small = reactor_worker.recommend_device(
                "ntt", {"rows": [[1] * 128 for _ in range(24)]}
            )
            self.assertTrue(ntt_small["ok"])
            self.assertEqual(ntt_small["device"], "cpu_native")
            self.assertEqual(ntt_small["work_units"], 3072)
            self.assertEqual(ntt_small["reason"], "below_gpu_crossover")

            # Large 256x128 NTT (32768 > 16384) -> gpu
            ntt_large = reactor_worker.recommend_device("ntt", {"rows": 256, "n": 128})
            self.assertEqual(ntt_large["device"], "gpu")
            self.assertEqual(ntt_large["reason"], "above_gpu_crossover")

            # Small 24x64x20 GEMM (30720 <= 65536) -> cpu
            gemm_small = reactor_worker.recommend_device(
                "gemm",
                {
                    "a": [[1] * 20 for _ in range(24)],
                    "b": [[1] * 64 for _ in range(20)],
                },
            )
            self.assertEqual(gemm_small["device"], "cpu")
            self.assertEqual(gemm_small["work_units"], 30720)

            # Large 64x64x64 GEMM (262144 > 65536) -> gpu
            gemm_large = reactor_worker.recommend_device("gemm", {"m": 64, "n": 64, "k": 64})
            self.assertEqual(gemm_large["device"], "gpu")

            # rays(96) >= 32 -> gpu; rays(16) < 32 -> cpu
            rays_big = reactor_worker.recommend_device(
                "rays", {"rays": [(0.0, 0.0, 0.0, 1.0, 0.0, 0.0)] * 96}
            )
            self.assertEqual(rays_big["device"], "gpu")
            self.assertEqual(rays_big["work_units"], 96)
            rays_small = reactor_worker.recommend_device("rays", {"rays": 16})
            self.assertEqual(rays_small["device"], "cpu")

            # polar(16) >= 16 -> gpu; polar(8) < 16 -> cpu
            polar_big = reactor_worker.recommend_device("polar", {"frames": [[1] * 8 for _ in range(16)]})
            self.assertEqual(polar_big["device"], "gpu")
            polar_small = reactor_worker.recommend_device("polar", {"frames": 8})
            self.assertEqual(polar_small["device"], "cpu")

            # Exposed under axiom_silicon op="recommend_device".
            via_disp = axiom_dispatch(
                "axiom_silicon",
                {
                    "op": "recommend_device",
                    "kernel": "rays",
                    "arguments": {"rays": [(0.0, 0.0, 0.0, 1.0, 0.0, 0.0)] * 96},
                },
            )
            self.assertTrue(via_disp["ok"])
            self.assertEqual(via_disp["device"], "gpu")

        # When CUDA is unavailable, large GPU candidates fall back cleanly to CPU.
        with (
            patch("chimera_tp.platform.gpu_reservation.workstation_gpu_reserved", return_value=False),
            patch.object(reactor_worker, "_cuda_available", return_value=False),
        ):
            no_cuda = reactor_worker.recommend_device("rays", {"rays": 96})
            self.assertEqual(no_cuda["device"], "cpu")
            self.assertEqual(no_cuda["reason"], "cuda_unavailable")

    def test_workstation_gpu_reservation_always_defers_to_cpu(self) -> None:
        with (
            patch("chimera_tp.platform.gpu_reservation.workstation_gpu_reserved", return_value=True),
            patch.object(reactor_worker, "_cuda_available", return_value=True),
        ):
            rays_def = reactor_worker.recommend_device("rays", {"rays": 96})
            self.assertEqual(rays_def["device"], "cpu")
            self.assertEqual(rays_def["reason"], "workstation_gpu_reserved")

            ntt_def = reactor_worker.recommend_device("ntt", {"rows": 256, "n": 128})
            self.assertEqual(ntt_def["device"], "cpu_native")
            self.assertEqual(ntt_def["reason"], "workstation_gpu_reserved")

        if os.name == "nt":
            from chimera_tp.platform.gpu_reservation import reserve_workstation_gpu

            with reserve_workstation_gpu() as acquired:
                self.assertTrue(acquired)
                live_rays = reactor_worker.recommend_device("rays", {"rays": 96})
                self.assertEqual(live_rays["device"], "cpu")
                self.assertEqual(live_rays["reason"], "workstation_gpu_reserved")
                live_ntt = reactor_worker.recommend_device("ntt", {"rows": 256, "n": 128})
                self.assertEqual(live_ntt["device"], "cpu_native")
                self.assertEqual(live_ntt["reason"], "workstation_gpu_reserved")


class PromotionTierGovernanceTests(unittest.TestCase):
    def test_status_and_abi_expose_law7_tiers_and_zero_boot_imports(self) -> None:
        engine = ChimeraFrontierEngine(repo_root=REPO_ROOT)
        st = engine.status()
        abi = engine.open_abi_manifest()

        expected_tiers = {
            "tier_a_active_candidates": [
                "gpu_reservation",
                "nvcuda_ptx_yield",
                "guarded_cas",
                "silicon_forge_native_dll",
                "cbf_governor",
                "conformal_shield",
                "oram_store_wal",
            ],
            "tier_b_opt_in_only": [
                "sheaf_cohomology",
                "wasserstein_fluid",
                "noether_invariant",
                "padic_cortex",
                "propagator_mind",
                "maxwell_demon",
                "godel_engine",
                "functor_os",
                "session_pi",
                "vdf_chronos",
                "lrc_diamond",
                "concolic_prover",
                "ptx_reactor",
            ],
        }
        self.assertEqual(
            {k: list(v) for k, v in FRONTIER_PROMOTION_TIERS.items()},
            expected_tiers,
        )
        self.assertTrue(
            set(expected_tiers["tier_a_active_candidates"]).isdisjoint(
                expected_tiers["tier_b_opt_in_only"]
            )
        )

        for payload in (st, abi):
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["subsystems_total"], 42)
            self.assertFalse(payload["auto_activated"])
            self.assertTrue(payload["tier_b_auto_activate_forbidden"])
            self.assertEqual(payload["promotion_tiers"], expected_tiers)
        self.assertEqual(abi["subsystems_count"], 42)

        # Verify importing engine and inspecting status/ABI loads zero frontier submodules.
        probe_code = (
            "import sys; "
            "from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine; "
            "e = ChimeraFrontierEngine(); "
            "s = e.status(); a = e.open_abi_manifest(); "
            "assert s['subsystems_total'] == 42 and a['subsystems_total'] == 42; "
            "assert s['tier_b_auto_activate_forbidden'] is True; "
            "assert a['tier_b_auto_activate_forbidden'] is True; "
            "assert s['auto_activated'] is False and a['auto_activated'] is False; "
            "loaded = [m for m in sys.modules if m.startswith('chimera_tp.platform.frontier.') "
            "and m != 'chimera_tp.platform.frontier.engine']; "
            "assert not loaded, f'Unexpected boot imports: {loaded}'; "
            "print('TIER_GOVERNANCE_ZERO_BOOT_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        self.assertIn("TIER_GOVERNANCE_ZERO_BOOT_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
