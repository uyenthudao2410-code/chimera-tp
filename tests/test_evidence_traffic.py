"""Receipts must track completed work, remain scoped, and expire without read-side effects."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlparse
from unittest.mock import patch

from chimera_tp.platform.evidence import EvidenceLedger
from chimera_tp.platform.pulse_bus import PulseBus


class TrafficEvidenceTests(unittest.TestCase):
    def test_concurrent_writes_are_coalesced_without_losing_counts(self):
        with tempfile.TemporaryDirectory() as name:
            ledger = EvidenceLedger(name)
            observe = ledger.activity_observer("test-node", synthetic=True)
            with patch.object(ledger, "_save_locked", wraps=ledger._save_locked) as save:
                with ThreadPoolExecutor(max_workers=8) as workers:
                    list(workers.map(lambda n: observe("pulse.publish", True, n), range(1, 257)))
                self.assertEqual(save.call_count, 1)
                result = ledger.evaluate("pulse")
                self.assertEqual(result["sample_count"], 256)
                self.assertEqual(result["evidence_source"], "fixture_traffic")
                self.assertTrue(re.fullmatch("[0-9a-f]{64}", result["receipt_id"]))
                self.assertEqual(ledger.truth_matrix({"pulse": True})["capabilities"]["pulse"]["basis"], "fixture_traffic")
                ledger.flush_traffic()
                self.assertEqual(save.call_count, 2)
                self.assertEqual(json.loads(ledger.path.read_text())["entries"]["pulse"]["sample_count"], 256)
                ledger.flush_traffic()
                self.assertEqual(save.call_count, 2)
            reloaded = EvidenceLedger(name).evaluate("pulse")
            self.assertEqual(reloaded["verification_status"], "unverified")
            self.assertTrue(reloaded["previous_process"])
            self.assertEqual(reloaded["receipt_id"], result["receipt_id"])

    def test_failure_revokes_a_success_and_reads_do_not_refresh_or_write(self):
        with tempfile.TemporaryDirectory() as name:
            ledger = EvidenceLedger(name)
            observe = ledger.activity_observer("node", ttl_s=0.2, flush_interval_s=0.03)
            observe("egress.forward", True, 200)
            original = ledger.evaluate("egress_membrane")
            observe("egress.forward", False, 503)
            failed = ledger.evaluate("egress_membrane")
            self.assertEqual(failed["verification_status"], "unverified")
            self.assertEqual(failed["last_verified_at"], original["last_verified_at"])
            self.assertEqual(failed["metrics"], {"operation": "egress.forward", "successful": False, "http_status": 503})
            self.assertNotEqual(failed["receipt_id"], original["receipt_id"])
            # The previous on-disk success is already stale on a simulated unclean restart.
            self.assertEqual(EvidenceLedger(name).evaluate("egress_membrane")["verification_status"], "unverified")
            before = ledger.path.stat().st_mtime_ns
            for _ in range(20):
                ledger.snapshot()
                self.assertEqual(ledger.truth_matrix({"egress_membrane": True})["capabilities"]["egress_membrane"]["basis"], "unverified")
            self.assertEqual(ledger.path.stat().st_mtime_ns, before)
            self.assertEqual(failed, ledger.evaluate("egress_membrane"))
            observe("egress.forward", True, 201)
            restored = ledger.evaluate("egress_membrane")
            self.assertEqual(restored["evidence_source"], "runtime_traffic")
            self.assertEqual(restored["verification_status"], "verified")
            expires = datetime.fromisoformat(restored["expires_at"]).timestamp()
            self.assertTrue(ledger.evaluate("egress_membrane", now_epoch=expires + 0.000002)["stale"])
            time.sleep(0.22)
            expired = ledger.evaluate("egress_membrane")
            self.assertEqual(expired["verification_status"], "unverified")
            self.assertEqual(expired["receipt_id"], restored["receipt_id"])

    def test_unmeasured_capabilities_startup_receipts_and_manual_records_remain_distinct(self):
        ledger = EvidenceLedger()
        observe = ledger.activity_observer("node")
        ledger.record("connect", execution_node="node", metrics={"startup_self_check": True})
        ledger.record("exile", execution_node="node", receipt_id="external")
        observe("pulse.publish", True, 3)
        observe("pulse.relay", False, 3)
        matrix = ledger.truth_matrix({"connect": True, "pulse": True, "peer_guard": True})
        self.assertEqual({n: value["basis"] for n, value in matrix["capabilities"].items()}, {
            "connect": "startup_check", "pulse": "runtime_traffic", "peer_guard": "unverified",
            "pulse.relay": "unverified", "exile": "recorded_receipt",
        })
        self.assertEqual(ledger.truth_matrix({"pulse": False})["capabilities"]["pulse.relay"]["basis"], "disabled")
        for invalid in [
            ("pulse.publish", "true", 1), ("pulse.publish", True, False),
            ("egress.forward", True, 503), ("egress.forward", False, 200),
            ("egress.forward", True, 700),
        ]:
            with self.subTest(observation=invalid), self.assertRaises(ValueError):
                observe(*invalid)
        with self.assertRaises(KeyError):
            observe("untracked_operation", True, 1)
        self.assertEqual(ledger.evaluate("egress_membrane")["sample_count"], 0)

    def test_hyperdesk_counts_only_confirmed_windows_batch_demotions(self):
        from types import SimpleNamespace
        from chimera_tp.platform import hyper_desk as hd

        ledger = EvidenceLedger()
        engine = hd.HyperDeskEngine(on_activity=ledger.activity_observer("fixture-win", synthetic=True))
        pids = [241, 242, 243]
        procs = [{"pid": pid, "name": "batch-fixture", "ppid": 0} for pid in pids]
        priorities = dict.fromkeys(pids, hd._NORMAL_PRIORITY_CLASS)
        priorities[243] = 0  # Windows could not read the previous class.
        cpu_class = hd._BELOW_NORMAL_PRIORITY_CLASS

        def set_class(pid, new):
            priorities[pid] = new
            return True

        def shield(dry=False):
            return engine.apply_soft_batch_shield(
                promote_vips=False, extra_batch_pids=pids, dry_run=dry)

        with (patch.object(hd, "os", SimpleNamespace(name="nt")),
              patch.object(hd, "_snapshot_processes", return_value=procs),
              patch.object(hd, "_win_foreground_pid", return_value=0),
              patch.object(engine, "_tcp_immunity_fn", return_value={}),
              patch.object(hd, "_win_get_priority", side_effect=priorities.get),
              patch.object(hd, "_win_set_io_priority", return_value=True),
              patch.object(hd, "_win_set_priority") as setter):
            self.assertEqual(shield(dry=True)["batch_demoted"], 3)
            setter.assert_not_called()
            setter.return_value = False
            self.assertEqual(shield()["batch_demoted"], 0)
            setter.return_value = True  # The setter succeeds but readback still shows the old class.
            shield()
            self.assertEqual(ledger.evaluate("hyper_desk")["sample_count"], 0)
            setter.side_effect = set_class
            self.assertTrue(shield()["ok"])
            self.assertEqual(list(priorities.values()), [cpu_class] * 3)
            row = ledger.evaluate("hyper_desk")
            self.assertEqual(row["sample_count"], 1)
            self.assertEqual(row["metrics"]["cpu_class_demotions"], 2)
            self.assertEqual(row["evidence_source"], "fixture_traffic")
            self.assertEqual(row["execution_node"], "fixture-win")
            self.assertTrue(shield()["ok"])
            self.assertEqual(ledger.evaluate("hyper_desk")["receipt_id"], row["receipt_id"])
            priorities[241] = hd._NORMAL_PRIORITY_CLASS
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda _: shield(), range(2)))
            self.assertTrue(all(r["ok"] for r in replies))
            self.assertEqual(ledger.evaluate("hyper_desk")["sample_count"], 2)
            self.assertEqual(ledger.evaluate("hyper_desk")["metrics"]["cpu_class_demotions"], 1)
            priorities[241] = hd._NORMAL_PRIORITY_CLASS
            with patch.object(engine, "_on_activity", side_effect=OSError("ledger unavailable")):
                self.assertEqual(shield()["batch_demoted"], 1)

    def test_blackbox_evidence_requires_a_persisted_snapshot_with_usable_frames(self):
        from chimera_tp.platform.flight_recorder import FlightRecorderBlackBox
        from chimera_tp.platform.substrate import PlatformSubstrate

        with tempfile.TemporaryDirectory() as name:
            ledger = EvidenceLedger()
            site = object.__new__(PlatformSubstrate)
            recorder = FlightRecorderBlackBox(
                Path(name), lambda: {"apps_online": 3},
                on_activity=ledger.activity_observer("fixture", synthetic=True),
            )
            site.blackbox = recorder
            path = urlparse("/v1/blackbox/freeze")
            recorder.record_once()
            recorder.list_freezes()
            self.assertEqual(ledger.evaluate("blackbox")["sample_count"], 0)

            with patch("chimera_tp.platform.flight_recorder.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    site.handle_post(path, b"{}", {})
            self.assertEqual(recorder.stats()["freezes"], 0)
            self.assertEqual(list(Path(name).iterdir()), [])
            self.assertEqual(ledger.evaluate("blackbox")["sample_count"], 0)

            status, result = site.handle_post(path, b'{"reason":"private fixture","window_frames":2}', {})
            snapshot = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
            row = ledger.evaluate("blackbox")
            self.assertEqual((status, len(snapshot["frames"]), recorder.stats()["freezes"]), (200, 2, 1))
            self.assertEqual((row["sample_count"], row["metrics"]["saved_frames"]), (1, 2))
            self.assertNotIn("private fixture", json.dumps(row))
            self.assertNotIn(name, json.dumps(row))

            with patch.object(recorder, "sample_fn", side_effect=OSError("missing sensor")):
                failed_sample = recorder.freeze(window_frames=1)
            self.assertEqual(failed_sample["frame_count"], 1)
            self.assertEqual(ledger.evaluate("blackbox")["sample_count"], 1)

            with patch.object(recorder, "_on_activity", side_effect=OSError("ledger unavailable")):
                preserved = recorder.freeze(window_frames=1)
            self.assertEqual(json.loads(Path(preserved["path"]).read_bytes())["frame_count"], 1)

    def test_mcp_counts_executed_batches_and_does_not_count_cache_followers(self):
        from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

        with tempfile.TemporaryDirectory() as name:
            ledger = EvidenceLedger()
            server = StreamableMcpServer(on_activity=ledger.activity_observer("fixture", synthetic=True))

            def call(ops, **args):
                request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "chimera_xray_batch", "arguments": {"repo": name, "ops": ops, **args},
                }}
                code, reply, _ = server.handle_post(json.dumps(request).encode())
                self.assertEqual(code, 200)
                return reply["result"]["structuredContent"]

            ops = [{"op": "list_files", "path": "."}]
            self.assertTrue(call(ops)["results"][0]["ok"])
            self.assertTrue(call(ops)["singleflight_hit"])
            first = ledger.evaluate("agent_hyper_bus")
            self.assertEqual((first["sample_count"], first["metrics"]["operations"]), (1, 1))
            mixed = call([*ops, {"op": "no_such_probe"}])
            self.assertFalse(mixed["results"][1]["ok"])
            last = ledger.evaluate("agent_hyper_bus")
            self.assertEqual((last["sample_count"], last["metrics"]["operations"]), (2, 2))
            self.assertFalse(last["metrics"]["successful"])

    def test_colab_receipts_use_hardware_results_on_both_execution_paths(self):
        from subprocess import CompletedProcess
        from chimera_tp.platform.colab_cli_bridge import ColabCliBridge

        with tempfile.TemporaryDirectory() as name, ExitStack() as patches:
            ledger = EvidenceLedger()
            bridge = ColabCliBridge(Path(name), on_activity=ledger.activity_observer("colab", synthetic=True))
            patches.enter_context(patch.object(bridge, "find_colab_bin", return_value="test-colab"))
            patches.enter_context(patch.object(bridge, "ensure_session", return_value={"profile_used": "T4"}))
            patches.enter_context(patch.object(bridge, "stop_session", return_value={"ok": True}))
            runner = patches.enter_context(patch.object(bridge, "_run_colab"))
            patches.callback(bridge.close)
            hardware = {"has_gpu": True, "gpu_name": "Tesla T4"}
            matrix = {"ok": True, "device": "cuda", "hw": hardware, "gpu_name": "Tesla T4",
                      "task_kind": "cuda_matmul", "n": 64}

            def output(result):
                runner.return_value = CompletedProcess([], 0, "===CHIMERA_COLAB_OUT_START===\n"
                    + json.dumps(result) + "\n===CHIMERA_COLAB_OUT_END===", "")

            for change in ({"device": "cpu"}, {"ok": False}, {"task_kind": "probe"}, {"hw": {}},
                           {"gpu_name": "unconfirmed"}, {"n": False}):
                output({**matrix, **change})
                bridge.exec_task("cuda_matmul", profile="L4", keep_session=False)
            self.assertEqual(ledger.evaluate("vgpu_pareto")["sample_count"], 0)
            output(matrix)
            direct = bridge.exec_task("cuda_matmul", profile="L4", keep_session=False)
            self.assertEqual((direct["profile_used"], direct["auto_stopped_cu_guard"]), ("T4", True))
            first = ledger.evaluate("vgpu_pareto")
            self.assertEqual((first["sample_count"], first["execution_node"], first["metrics"]["matrix_order"]),
                             (1, "colab", 64))
            output({**matrix, "task_kind": "cuda_embed", "count": 3})
            self.assertTrue(bridge.auto_execute("cuda_embed", profile="T4")["ok"])
            last = ledger.evaluate("vgpu_pareto")
            self.assertEqual((last["sample_count"], last["metrics"]["embeddings"]), (2, 3))

    def test_connect_evidence_identifies_the_tunnel_handshake(self):
        ledger = EvidenceLedger()
        observe = ledger.activity_observer("test", synthetic=True)
        observe("egress.connect", True, 200)
        row = ledger.evaluate("egress_membrane")
        self.assertEqual(row["metrics"], {"operation": "egress.connect", "successful": True, "tunnel_status": 200})
        with self.assertRaises(ValueError):
            observe("egress.connect", True, 503)
        self.assertEqual(ledger.evaluate("egress_membrane")["sample_count"], 1)

    def test_completed_ghost_ingests_update_both_route_aliases(self):
        from chimera_tp.platform.prometheus import ChimeraPrometheusCore
        from chimera_tp.platform.substrate import PlatformSubstrate

        with tempfile.TemporaryDirectory() as name, ExitStack() as resources:
            ledger = EvidenceLedger()
            site = object.__new__(PlatformSubstrate)
            site._prometheus = ChimeraPrometheusCore(data_dir=Path(name), ephemeral=True)
            resources.callback(site._prometheus.close)
            site._observe_activity = ledger.activity_observer("fixture", synthetic=True)
            page = Path(name) / "source.txt"
            direct = urlparse("/v1/prometheus/ghost/ingest")
            alias = urlparse("/v1/prometheus/dispatch")
            payload = json.dumps({"paths": [str(page)]}).encode()
            self.assertEqual(site.handle_post(direct, payload, {})[1]["ingested"], 0)
            self.assertEqual(ledger.evaluate("prometheus")["sample_count"], 0)
            page.write_text("local fixture", encoding="utf-8")
            self.assertEqual(site.handle_post(direct, payload, {})[1]["ingested"], 1)
            dispatched = json.dumps({"action": "ghost_ingest", "paths": [str(page)]}).encode()
            self.assertEqual(site.handle_post(alias, dispatched, {})[0], 200)
            row = ledger.evaluate("prometheus")
            self.assertEqual((row["sample_count"], row["metrics"]["ingested_files"]), (2, 1))
            self.assertNotIn(str(page), json.dumps(row))

    def test_old_relay_completion_and_empty_polls_cannot_confirm_delivery(self):
        ledger = EvidenceLedger()
        bus = PulseBus("receiver", on_activity=ledger.activity_observer("receiver", synthetic=True))
        bus._observe("pulse.relay", False, 20)
        bus._observe("pulse.relay", True, 19)
        bus.poll("unseen", wait_ms=1)
        bus.stats()
        row = ledger.evaluate("pulse.relay")
        self.assertEqual(row["verification_status"], "unverified")
        self.assertEqual(row["metrics"]["sequence"], 20)
        self.assertEqual(ledger.evaluate("pulse")["sample_count"], 0)

    def test_leaky_or_unavailable_telemetry_does_not_interrupt_publishing(self):
        def unavailable(*args):
            raise OSError("temporary test ledger is unavailable")

        bus = PulseBus("sender", on_activity=unavailable)
        event = bus.publish("internal/topic", {"private-key": "fixture"}, relay=False)
        self.assertEqual(bus.poll()["events"], [event])


if __name__ == "__main__":
    unittest.main()
