"""Numeric parity and the lifecycle of the Windows daemon's on-demand CUDA process."""

import os
import time
import unittest
from unittest.mock import patch

from chimera_tp.platform.vgpu_gateway import VgpuParetoGateway


class CpuBenchmarkTests(unittest.TestCase):
    def test_routing_status_does_not_probe_ptx_until_requested(self):
        gateway = VgpuParetoGateway("heartbeat", role="server")
        eligibility = {"gpu_ready": True, "reason": "ready", "gpu": {"present": True}, "governor_mode": "idle"}
        with (
            patch.object(gateway, "evaluate_gpu_eligibility", return_value=eligibility),
            patch.object(gateway.ptx, "probe", return_value={"available": True}) as ptx,
            patch("chimera_tp.platform.vgpu_gateway.probe_gpu_backends", return_value={}) as backends,
        ):
            heartbeat = gateway.routing_status()
            self.assertTrue(heartbeat["gpu_ready"])
            ptx.assert_not_called()
            backends.assert_not_called()
            detail = gateway.status()
            self.assertTrue(detail["ptx_jit"]["available"])
            self.assertEqual(detail["gpu"], heartbeat["gpu"])
            ptx.assert_called_once()
            backends.assert_called_once()

    def test_fallback_preserves_pairwise_and_generated_dot_products(self):
        gateway = VgpuParetoGateway("cpu-test", role="server")
        with patch.object(gateway, "evaluate_gpu_eligibility", return_value={"gpu_ready": False, "reason": "test"}):
            res = gateway.run_ptx_kernel_if_eligible([5., 7.], [-3.])
            self.assertEqual((res["dot"], res["n"], res["engine"]), (-15., 1, "cpu_yield_fallback"))
            for n in (64, 262144):
                expected = sum((i % 13 - 6) * (i % 7 - 3) for i in range(n))
                bench = gateway.run_ptx_benchmark(n)
                self.assertEqual((bench["dot"], bench["n"]), (expected, n))


@unittest.skipUnless(os.name == "nt", "Windows CUDA process boundary")
class CudaWorkerTests(unittest.TestCase):
    def setUp(self):
        from chimera_tp.platform.cuda_worker_client import CudaWorkerEngine
        self.engine = CudaWorkerEngine(lease_ttl_s=1.5)
        self.addCleanup(self.engine.release_lease)
        if not self.engine.probe()["available"]:
            self.skipTest("no CUDA device detected")

    def test_numeric_frames_match_cpu_and_reject_short_input_before_launch(self):
        engine = self.engine
        count = engine.lease_status()["workers_started"]
        with self.assertRaises(ValueError):
            engine.run_vsa_hamming_batch(b"x", b"y", rows=1)
        self.assertEqual(engine.lease_status()["workers_started"], count)
        for a, b, expected in (([], [], 0.), ([2., 5., 90.], [3., -1.], 1.)):
            result = engine.run_vec_dot_kernel(a, b)
            self.assertEqual(result["dot"], expected)
            self.assertTrue(result["worker"]["exited"])
        result = engine.run_es_axpy_kernel([0., 4.], [2., -2.], .25)
        self.assertEqual(result["out"], [.5, 3.5])
        empty = engine.run_vsa_hamming_batch(b"", b"", rows=0)
        self.assertEqual(empty["distances"], [])
        self.assertTrue(empty["worker"]["exited"])

    def test_background_reservation_releases_existing_worker_before_its_ttl(self):
        import json
        from chimera_tp.platform.gpu_reservation import reserve_workstation_gpu

        batch = json.dumps({"jobs": [{"kernel": "ntt", "arguments": {"rows": [[1, 0]]}}]}).encode()
        first = self.engine.run_frontier_batch(batch)
        if first.get("status") == "deferred":
            self.skipTest(first["reason"])
        self.assertEqual(first["results"][0]["value"], [[1, 1]])
        self.assertTrue(first["active"]["lease_active"])
        start = time.monotonic()
        with reserve_workstation_gpu() as acquired:
            self.assertTrue(acquired)
            while not self.engine.lease_status()["worker"]["exited"] and time.monotonic() - start < 1.4:
                time.sleep(.025)
            self.assertTrue(self.engine.lease_status()["worker"]["exited"])
            # Direct worker requests also observe the reservation, past the parent-side gate.
            blocked = self.engine.run_frontier_batch(batch)
            self.assertEqual((blocked["status"], blocked["reason"]), ("deferred", "workstation_gpu_reserved"))
        resumed = self.engine.run_frontier_batch(batch)
        self.assertEqual(resumed["results"][0]["value"], [[1, 1]])

    def test_legacy_cuda_paths_defer_immediately_while_workstation_gpu_reserved(self):
        from chimera_tp.platform.gpu_reservation import reserve_workstation_gpu
        from chimera_tp.platform.nvcuda_ptx import NvCudaPtxEngine, WorkstationGpuReservedError

        legacy = NvCudaPtxEngine(lease_ttl_s=2.0)
        self.addCleanup(legacy.release_lease)
        if not legacy.probe()["available"]:
            self.skipTest("no CUDA device detected")

        q = bytes(1252)
        m = q + b"\xff" * len(q)

        # Warm an active leased context first to prove immediate pre-launch teardown.
        warm = legacy.run_vsa_hamming_batch(q, m, rows=2, use_lease=True)
        self.assertTrue(warm["ok"])
        self.assertEqual(warm["distances"], [0, 10016])
        runs_before = legacy.probe()["runs"]
        creates_before = legacy.lease_status()["lease_creates"]
        yields_before = legacy.lease_status()["vip_yields"]

        cold_legacy = NvCudaPtxEngine(lease_ttl_s=2.0)
        self.addCleanup(cold_legacy.release_lease)

        with reserve_workstation_gpu() as acquired:
            self.assertTrue(acquired)
            with self.assertRaises(WorkstationGpuReservedError) as dot_exc:
                legacy.run_vec_dot_kernel([1.0, 2.0], [3.0, 4.0], use_lease=True)
            self.assertEqual(dot_exc.exception.reason, "workstation_gpu_reserved")
            status = legacy.lease_status()
            self.assertFalse(status["lease_active"])
            self.assertEqual(status["vram_retained_mb"], 0.0)
            self.assertEqual(status["last_release_reason"], "workstation_gpu_reserved")
            self.assertGreater(status["vip_yields"], yields_before)
            self.assertEqual(legacy.probe()["runs"], runs_before)
            self.assertEqual(status["lease_creates"], creates_before)

            with self.assertRaises(WorkstationGpuReservedError):
                legacy.run_vsa_hamming_batch(q, m, rows=2, use_lease=True)
            with self.assertRaises(WorkstationGpuReservedError):
                legacy.run_es_axpy_kernel([1.0, 2.0], [0.5, -0.5], 0.5)
            with self.assertRaises(WorkstationGpuReservedError):
                legacy.run_gf256_xor_kernel(b"\xaa\x55\x00\xff", b"\x0f\xf0\xff\x00")
            with legacy._lock, self.assertRaises(WorkstationGpuReservedError):
                legacy._acquire_kernel_locked("vec_dot_elem", b"", b"vec_dot_elem", use_lease=True)

            # A brand-new legacy engine must never even create a CUDA context while reserved.
            with self.assertRaises(WorkstationGpuReservedError):
                cold_legacy.run_vec_dot_kernel([2.0, 3.0], [4.0, 5.0])
            cold_status = cold_legacy.lease_status()
            self.assertFalse(cold_status["lease_active"])
            self.assertEqual(cold_status["lease_creates"], 0)
            self.assertEqual(cold_status["vram_retained_mb"], 0.0)
            self.assertIsNone(cold_legacy._cu)

            # Isolated worker legacy calls also defer cleanly without hanging or leaking a lease.
            with self.assertRaisesRegex(RuntimeError, "workstation_gpu_reserved"):
                self.engine.run_vec_dot_kernel([1.0, 2.0], [3.0, 4.0])
            with self.assertRaisesRegex(RuntimeError, "workstation_gpu_reserved"):
                self.engine.run_vsa_hamming_batch(q, m, rows=2, use_lease=True)
            self.assertFalse(self.engine.lease_status()["lease_active"])

        # After releasing the reservation, legacy CUDA calls resume normally.
        resumed = legacy.run_vec_dot_kernel([2.0, 5.0], [3.0, -1.0])
        self.assertTrue(resumed["ok"])
        self.assertEqual(resumed["dot"], 1.0)
        self.assertEqual(resumed["vram_retained_mb"], 0.0)

    def test_hamming_lease_expires_or_yields_on_foreground(self):
        q = bytes(1252)
        m = q + b"\xff" * len(q)
        first = self.engine.run_vsa_hamming_batch(q, m, rows=2, use_lease=True)
        second = self.engine.run_vsa_hamming_batch(q, m, rows=2, use_lease=True)
        self.assertEqual(first["distances"], [0, 10016])
        self.assertEqual(second["distances"], first["distances"])
        if first["lease_active"] and second["lease_reused"]:
            self.assertEqual(first["worker"]["pid"], second["worker"]["pid"])
        if not second["lease_active"]:
            self.assertTrue(second["worker"]["exited"])
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and not self.engine.lease_status()["worker"]["exited"]:
            time.sleep(.08)
        status = self.engine.lease_status()
        self.assertTrue(status["worker"]["exited"])
        self.assertFalse(status["lease_active"])
        self.assertEqual(status["vram_retained_mb"], 0.)


class WorkstationGpuReservationDiagnosticsTests(unittest.TestCase):
    def test_non_windows_diagnostics_are_passive(self):
        from chimera_tp.platform import gpu_reservation

        with patch.object(gpu_reservation.os, "name", "posix"):
            self.assertFalse(gpu_reservation.workstation_gpu_reserved())
            self.assertEqual(
                gpu_reservation.reservation_diagnostics(),
                {
                    "supported": False,
                    "reserved": False,
                    "local_reserved": False,
                    "global_reserved": False,
                    "session_id": None,
                },
            )

    @unittest.skipUnless(os.name == "nt", "Windows session reservation diagnostics")
    def test_windows_reservation_diagnostics_and_global_namespace_respect(self):
        from chimera_tp.platform import gpu_reservation

        before = gpu_reservation.reservation_diagnostics()
        self.assertTrue(before["supported"])
        self.assertIsInstance(before["session_id"], int)
        self.assertFalse(before["reserved"])
        self.assertFalse(before["local_reserved"])
        self.assertFalse(before["global_reserved"])

        with gpu_reservation.reserve_workstation_gpu() as acquired:
            self.assertTrue(acquired)
            during = gpu_reservation.reservation_diagnostics()
            self.assertTrue(during["supported"])
            self.assertTrue(during["reserved"])
            self.assertTrue(during["local_reserved"])
            self.assertFalse(during["global_reserved"])
            self.assertEqual(during["session_id"], before["session_id"])

        after = gpu_reservation.reservation_diagnostics()
        self.assertFalse(after["reserved"])

        # A Global\ reservation held by a privileged/service process must also be respected.
        with patch.object(
            gpu_reservation,
            "_event_present",
            side_effect=lambda name: name == gpu_reservation._GLOBAL_EVENT_NAME,
        ):
            self.assertTrue(gpu_reservation.workstation_gpu_reserved())
            glob = gpu_reservation.reservation_diagnostics()
            self.assertTrue(glob["reserved"])
            self.assertFalse(glob["local_reserved"])
            self.assertTrue(glob["global_reserved"])
