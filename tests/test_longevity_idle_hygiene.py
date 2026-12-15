"""Regression tests for 24h workstation longevity audit, immune reset, and daemon idle-wakeup/keep-alive fixes."""

from __future__ import annotations

import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from chimera_tp.phantom_tunnel import PhantomTunnelClient, _TunnelStream
from chimera_tp.platform.hyper_desk import HyperDeskEngine
from chimera_tp.platform.pulse_bus import PulseBus


class _DummySock:
    def close(self) -> None:
        pass


class TestPhantomIdleFastTick(unittest.TestCase):
    def _client(self) -> PhantomTunnelClient:
        return PhantomTunnelClient(
            peer_http_base="http://127.0.0.1:9780",
            peer_udp_ip="127.0.0.1",
            local_test_mode=True,
            auto_reconnect=False,
        )

    def test_idle_acked_streams_do_not_trigger_125hz_spin(self) -> None:
        cli = self._client()
        idle = _TunnelStream(conn_id=1, tcp_sock=_DummySock(), open_acked=True, open_target_port=9780)
        self.assertFalse(cli._needs_fast_tick({}))
        self.assertFalse(cli._needs_fast_tick({1: idle}))

    def test_timer_driven_stream_states_trigger_fast_tick(self) -> None:
        cli = self._client()

        unacked_open = _TunnelStream(conn_id=1, tcp_sock=_DummySock(), open_acked=False, open_target_port=9780)
        self.assertTrue(cli._needs_fast_tick({1: unacked_open}))

        pending_tx = _TunnelStream(conn_id=2, tcp_sock=_DummySock(), open_acked=True, open_target_port=9780)
        pending_tx.tx_buffer[0] = (0, b"hi", 1.0, 0, 1.0)
        self.assertTrue(cli._needs_fast_tick({2: pending_tx}))

        half_closed = _TunnelStream(conn_id=3, tcp_sock=_DummySock(), open_acked=True, open_target_port=9780)
        half_closed.tx_eof_local = True
        self.assertTrue(cli._needs_fast_tick({3: half_closed}))

        ooo_rx = _TunnelStream(conn_id=4, tcp_sock=_DummySock(), open_acked=True, open_target_port=9780)
        ooo_rx.rx_chunks[2] = b"pkt"
        self.assertTrue(cli._needs_fast_tick({4: ooo_rx}))

        missing_before_fin = _TunnelStream(conn_id=5, tcp_sock=_DummySock(), open_acked=True, open_target_port=9780)
        missing_before_fin.rx_fin_seq = 4
        missing_before_fin.rx_next_seq = 3
        self.assertTrue(cli._needs_fast_tick({5: missing_before_fin}))

        closed_stream = _TunnelStream(conn_id=6, tcp_sock=_DummySock(), open_acked=True, closed=True)
        self.assertTrue(cli._needs_fast_tick({6: closed_stream}))


class TestHyperDeskLongevityAndImmuneReset(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.engine = HyperDeskEngine(ops_dir=Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_aether_autonomic_sleep_backs_off_to_15s_instead_of_1_5s(self) -> None:
        self.assertTrue(self.engine.aether_active)
        self.engine._last_aether_shield_mono = 100.0
        self.engine._last_aether_hygiene_mono = 100.0
        self.assertAlmostEqual(self.engine._next_autonomic_sleep_s(now=100.0), 15.0, places=3)
        self.assertAlmostEqual(self.engine._next_autonomic_sleep_s(now=110.0), 5.0, places=3)
        self.assertAlmostEqual(self.engine._next_autonomic_sleep_s(now=114.8), 1.0, places=3)

        self.engine._autonomic_policy["interactive_profile"] = "legacy"
        self.assertAlmostEqual(self.engine._next_autonomic_sleep_s(now=100.0), 1.5, places=3)

    def test_longevity_audit_clean_host_returns_ok(self) -> None:
        clean_procs = [
            {"pid": 100, "ppid": 4, "name": "dwm", "ws_mb": 110.0, "priv_mb": 140.0},
            {"pid": 101, "ppid": 100, "name": "ctfmon", "ws_mb": 14.0, "priv_mb": 16.0},
            {"pid": 102, "ppid": 100, "name": "onedrive", "ws_mb": 90.0, "priv_mb": 48.0},
            {"pid": 103, "ppid": 100, "name": "chrome", "ws_mb": 220.0, "priv_mb": 260.0},
            {"pid": 104, "ppid": 4, "name": "memory compression", "ws_mb": 180.0, "priv_mb": 8.0},
        ]
        res = self.engine.audit_24h_longevity(
            procs=clean_procs,
            dwm_vram_mb=320.0,
            gpu_vram_total_mb=4096.0,
            time_wait_count=12,
            nonpaged_pool_mb=280.0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "OK")
        self.assertEqual(res["finding_count"], 0)

    def test_longevity_audit_flags_all_six_24h_lag_signatures(self) -> None:
        degraded_procs = [
            {"pid": 1980, "ppid": 4, "name": "dwm", "ws_mb": 137.0, "priv_mb": 431.0},
            {"pid": 16072, "ppid": 3388, "name": "ctfmon", "ws_mb": 105.0, "priv_mb": 624.4},
            {"pid": 20076, "ppid": 12528, "name": "onedrive", "ws_mb": 181.0, "priv_mb": 947.4},
            {"pid": 28304, "ppid": 26400, "name": "msedgewebview2", "ws_mb": 1033.0, "priv_mb": 1361.1},
            {"pid": 17932, "ppid": 18312, "name": "chrome", "ws_mb": 267.0, "priv_mb": 884.0},
            {"pid": 24132, "ppid": 12528, "name": "ms-teams", "ws_mb": 65.0, "priv_mb": 106.2},
            {"pid": 25100, "ppid": 12528, "name": "deepseek harness", "ws_mb": 316.0, "priv_mb": 282.5},
            {"pid": 3928, "ppid": 4, "name": "memory compression", "ws_mb": 1796.5, "priv_mb": 6.6},
            {"pid": 12528, "ppid": 4, "name": "explorer", "ws_mb": 306.0, "priv_mb": 280.0, "handles": 5475},
            {"pid": 31316, "ppid": 4, "name": "explorer", "ws_mb": 250.0, "priv_mb": 231.0, "handles": 2986},
            {"pid": 10160, "ppid": 4, "name": "rtkbtmanserv", "ws_mb": 8.9, "priv_mb": 2.1, "handles": 2578},
        ]
        res = self.engine.audit_24h_longevity(
            procs=degraded_procs,
            dwm_vram_mb=4977.8,
            gpu_vram_total_mb=4096.0,
            time_wait_count=617,
            nonpaged_pool_mb=1006.2,
        )
        codes = {f["code"] for f in res["findings"]}
        self.assertEqual(res["status"], "CRITICAL")
        self.assertEqual(
            codes,
            {
                "ctfmon_ime_leak",
                "onedrive_spinloop_bloat",
                "chromium_hydra_bloat",
                "dwm_vram_bloat",
                "loopback_time_wait_storm",
                "kernel_memory_pressure",
                "explorer_handle_bloat",
                "bt_service_handle_leak",
            },
        )
        hydra_f = next(f for f in res["findings"] if f["code"] == "chromium_hydra_bloat")
        self.assertIn("ms-teams", hydra_f["families"])
        self.assertIn("deepseek harness", hydra_f["families"])
        self.assertEqual(len(hydra_f["bloated_renderers"]), 2)

    def test_diagnose_includes_longevity_audit_without_extra_subprocesses(self) -> None:
        sample = [
            {"pid": 16072, "ppid": 3388, "name": "ctfmon", "ws_mb": 100.0, "priv_mb": 420.0},
            {"pid": 1980, "ppid": 4, "name": "dwm", "ws_mb": 120.0, "priv_mb": 150.0},
        ]
        with patch("chimera_tp.platform.hyper_desk._snapshot_processes", return_value=sample), \
             patch("chimera_tp.platform.hyper_desk._win_foreground_pid", return_value=0), \
             patch.object(self.engine, "_refresh_socket_immunity", return_value=set()):
            diag = self.engine.diagnose()
        self.assertTrue(diag["ok"])
        self.assertIn("longevity_audit", diag)
        self.assertEqual(diag["longevity_audit"]["finding_count"], 1)
        self.assertEqual(diag["longevity_audit"]["findings"][0]["code"], "ctfmon_ime_leak")

    def test_immune_hygiene_skips_when_user_active_and_heals_with_cooldown_when_idle(self) -> None:
        bloated = [
            {"pid": 20076, "ppid": 12528, "name": "onedrive", "ws_mb": 200.0, "priv_mb": 890.0},
            {"pid": 16072, "ppid": 3388, "name": "ctfmon", "ws_mb": 110.0, "priv_mb": 520.0},
            {"pid": 1980, "ppid": 4, "name": "dwm", "ws_mb": 140.0, "priv_mb": 410.0},
        ]
        with patch.object(self.engine, "_user_idle_seconds", return_value=12.0):
            skipped = self.engine.run_longevity_immune_hygiene(dry_run=False, min_idle_s=300.0, procs=bloated)
        self.assertTrue(skipped["ok"])
        self.assertEqual(skipped["skipped"], "user_active")
        self.assertEqual(skipped["actions"], [])

        with patch.object(self.engine, "_user_idle_seconds", return_value=420.0), \
             patch.object(self.engine, "_recycle_onedrive_safe", return_value={"ok": True, "remediated": True, "pruned_files": 5}) as od_mock, \
             patch.object(self.engine, "_recycle_ctfmon_safe", return_value={"ok": False, "remediated": False, "elevation_required": True}) as ctf_mock, \
             patch.object(self.engine, "_prune_stale_chimera_temp", return_value={"removed": 0, "dry_run": False}), \
             patch.object(self.engine, "_checkpoint_hot_sqlite_wals", return_value={"checkpointed": 0, "reclaimed_mb": 0.0, "dry_run": False}):
            first = self.engine.run_longevity_immune_hygiene(dry_run=False, min_idle_s=300.0, cooldown_s=1800.0, procs=bloated)
            second = self.engine.run_longevity_immune_hygiene(dry_run=False, min_idle_s=300.0, cooldown_s=1800.0, procs=bloated)

        self.assertEqual(first["actions_count"], 3)
        od_mock.assert_called_once()
        ctf_mock.assert_called_once()
        ctf_act = next(a for a in first["actions"] if a["code"] == "ctfmon_ime_leak")
        self.assertTrue(ctf_act["result"]["elevation_required"])
        # Cooldown suppresses repeated triggers inside 30 minutes
        self.assertEqual(second["actions_count"], 0)


class TestPulseBusKeepAliveRelay(unittest.TestCase):
    def test_five_relayed_events_reuse_single_keepalive_tcp_connection(self) -> None:
        seen_ports: list[int] = []
        seen_auth: list[str] = []
        received_events: list[dict] = []
        seq_lock = threading.Lock()
        seq = [0]

        class _KeepAlivePeerHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                return

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(n)
                data = json.loads(raw.decode("utf-8"))
                with seq_lock:
                    seq[0] += 1
                    cur_seq = seq[0]
                    seen_ports.append(int(self.client_address[1]))
                    seen_auth.append(str(self.headers.get("X-Test-Auth") or ""))
                    received_events.append(data)
                reply = json.dumps({
                    "ok": True,
                    "event": {
                        "seq": cur_seq,
                        "topic": data["topic"],
                        "payload": data["payload"],
                        "app": data["app"],
                        "origin": data["origin_node"],
                    },
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _KeepAlivePeerHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        bus = PulseBus(
            node_name="win-desktop",
            peer_base_resolver=lambda: f"http://127.0.0.1:{port}",
            authorize_peer_request=lambda req: req.add_header("X-Test-Auth", "ok-token"),
        )
        try:
            for i in range(5):
                bus.publish("perf.test", {"n": i}, app="test", relay=True)
            deadline = time.monotonic() + 5.0
            while bus.stats()["relayed_to_peer"] < 5 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(bus.stats()["relayed_to_peer"], 5)
            self.assertEqual(len(received_events), 5)
            self.assertEqual(set(seen_auth), {"ok-token"})
            # All 5 relayed HTTP POSTs reused the exact same TCP client port (zero TIME_WAIT churn!)
            self.assertEqual(len(set(seen_ports)), 1, f"Expected 1 reused keep-alive port, got {seen_ports}")
        finally:
            bus.close()
            srv.shutdown()
            srv.server_close()


class TestSubstrateLongevityRoute(unittest.TestCase):
    def test_get_and_post_longevity_routes_delegate_to_hyper_desk(self) -> None:
        import urllib.parse
        from types import SimpleNamespace
        from chimera_tp.platform.substrate import PlatformSubstrate

        with tempfile.TemporaryDirectory() as tmp:
            engine = HyperDeskEngine(ops_dir=Path(tmp))
            stub = SimpleNamespace(hyper_desk=engine, _cartridge_enabled={"hyper_desk": True})
            sample = [{"pid": 16072, "ppid": 3388, "name": "ctfmon", "ws_mb": 100.0, "priv_mb": 350.0}]
            parsed = urllib.parse.urlparse("/v1/hyperdesk/longevity")
            payload = json.dumps({"dry_run": True, "min_idle_s": 300.0}).encode("utf-8")
            with patch("chimera_tp.platform.hyper_desk._snapshot_processes", return_value=sample), \
                 patch.object(engine, "_user_idle_seconds", return_value=400.0), \
                 patch.object(engine, "_recycle_ctfmon_safe", return_value={"ok": True, "remediated": True, "dry_run": True}), \
                 patch.object(engine, "_prune_stale_chimera_temp", return_value={"ok": True, "remediated": False, "dry_run": True}), \
                 patch.object(engine, "_checkpoint_hot_sqlite_wals", return_value={"ok": True, "remediated": False, "dry_run": True}):
                c_get, r_get = PlatformSubstrate.handle_get(stub, parsed, {})
                c_post, r_post = PlatformSubstrate.handle_post(stub, parsed, payload, {})
        self.assertEqual(c_get, 200)
        self.assertTrue(r_get["ok"])
        self.assertEqual(r_get["finding_count"], 1)
        self.assertEqual(c_post, 200)
        self.assertTrue(r_post["ok"])
        self.assertTrue(r_post["dry_run"])
        self.assertEqual(r_post["actions_count"], 1)


class TestAgentSiliconShieldAndCompactor(unittest.TestCase):
    def test_codex_computer_use_swift_is_strictly_protected_from_demotion(self) -> None:
        from chimera_tp.platform.hyper_desk import _PROTECTED_PROCS, _SOFT_VIP_EXES

        self.assertIn("codex-computer-use-swift", _PROTECTED_PROCS)
        self.assertIn("codex-computer-use-swift", _SOFT_VIP_EXES)
        with tempfile.TemporaryDirectory() as tmp:
            engine = HyperDeskEngine(ops_dir=Path(tmp))
            sample = [
                {"pid": 21688, "ppid": 6860, "name": "codex-computer-use-swift", "ws_mb": 42.0, "priv_mb": 58.0},
                {"pid": 18836, "ppid": 2724, "name": "node_repl", "ws_mb": 30.0, "priv_mb": 15.0},
            ]
            with patch("chimera_tp.platform.hyper_desk._snapshot_processes", return_value=sample), \
                 patch("chimera_tp.platform.hyper_desk._win_foreground_pid", return_value=0), \
                 patch.object(engine, "_refresh_socket_immunity", return_value=set()):
                res = engine.apply_soft_batch_shield(dry_run=True)
            demoted_names = {d["name"] for d in res["demoted_sample"]}
            promoted_names = {p["name"] for p in res["promoted_sample"]}
            self.assertNotIn("codex-computer-use-swift", demoted_names)
            self.assertIn("codex-computer-use-swift", promoted_names)
            self.assertIn("node_repl", demoted_names)

    def test_office_apps_are_protected_in_soft_vip_sanctuary(self) -> None:
        from chimera_tp.platform.hyper_desk import _SOFT_VIP_EXES

        for app in ("excel", "winword", "powerpnt"):
            self.assertIn(app, _SOFT_VIP_EXES)
        with tempfile.TemporaryDirectory() as tmp:
            engine = HyperDeskEngine(ops_dir=Path(tmp))
            sample = [
                {"pid": 12924, "ppid": 4000, "name": "excel", "ws_mb": 720.0, "priv_mb": 760.0},
                {"pid": 12925, "ppid": 4000, "name": "winword", "ws_mb": 210.0, "priv_mb": 240.0},
                {"pid": 12926, "ppid": 4000, "name": "powerpnt", "ws_mb": 190.0, "priv_mb": 220.0},
                {"pid": 18836, "ppid": 2724, "name": "node_repl", "ws_mb": 30.0, "priv_mb": 15.0},
            ]
            with patch("chimera_tp.platform.hyper_desk._snapshot_processes", return_value=sample), \
                 patch("chimera_tp.platform.hyper_desk._win_foreground_pid", return_value=0), \
                 patch.object(engine, "_refresh_socket_immunity", return_value=set()):
                res = engine.apply_soft_batch_shield(dry_run=True)
            demoted_names = {d["name"] for d in res["demoted_sample"]}
            promoted_names = {p["name"] for p in res["promoted_sample"]}
            for app in ("excel", "winword", "powerpnt"):
                self.assertIn(app, promoted_names)
                self.assertNotIn(app, demoted_names)

    def test_compactor_prunes_only_stale_office_wef_cache(self) -> None:
        import os
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import chimera_agent_compactor as comp

        with tempfile.TemporaryDirectory() as tmp:
            wef = Path(tmp) / "webview2"
            old_dir = wef / "old_adal" / "cache"
            old_dir.mkdir(parents=True)
            old_file = old_dir / "stale.bin"
            old_file.write_bytes(b"x" * 4096)
            old_ts = time.time() - 45 * 86400
            os.utime(old_file, (old_ts, old_ts))

            fresh_dir = wef / "live_id"
            fresh_dir.mkdir(parents=True)
            fresh_file = fresh_dir / "recent.bin"
            fresh_file.write_bytes(b"y" * 2048)

            res_dry = comp.prune_stale_office_wef_cache(wef_webview2_root=wef, older_than_days=30.0, dry_run=True)
            self.assertTrue(res_dry["ok"])
            self.assertEqual(res_dry["removed_files"], 1)
            self.assertTrue(old_file.is_file())

            res_apply = comp.prune_stale_office_wef_cache(wef_webview2_root=wef, older_than_days=30.0, dry_run=False)
            self.assertTrue(res_apply["ok"])
            self.assertEqual(res_apply["removed_files"], 1)
            self.assertFalse(old_file.exists())
            self.assertTrue(fresh_file.is_file())

    def test_onedrive_silicon_jail_overrides_loopback_socket_immunity(self) -> None:
        from chimera_tp.platform.hyper_desk import _PROTECTED_PROCS, _SYNC_JAIL_EXES

        self.assertIn("onedrive", _SYNC_JAIL_EXES)
        self.assertIn("filecoauth", _SYNC_JAIL_EXES)
        self.assertIn("unikeynt", _PROTECTED_PROCS)
        with tempfile.TemporaryDirectory() as tmp:
            engine = HyperDeskEngine(ops_dir=Path(tmp))
            sample = [
                {"pid": 11848, "ppid": 4000, "name": "onedrive", "ws_mb": 620.0, "priv_mb": 840.0},
                {"pid": 10428, "ppid": 11848, "name": "filecoauth", "ws_mb": 14.0, "priv_mb": 14.0},
                {"pid": 5660, "ppid": 4000, "name": "node", "ws_mb": 320.0, "priv_mb": 340.0},
                {"pid": 12924, "ppid": 4000, "name": "excel", "ws_mb": 720.0, "priv_mb": 760.0},
                {"pid": 21688, "ppid": 6860, "name": "codex-computer-use-swift", "ws_mb": 42.0, "priv_mb": 58.0},
            ]
            # Simulate OneDrive holding a local loopback IPC socket (which previously promoted it to AboveNormal!)
            with patch("chimera_tp.platform.hyper_desk._snapshot_processes", return_value=sample), \
                 patch("chimera_tp.platform.hyper_desk._win_foreground_pid", return_value=0), \
                 patch.object(engine, "_refresh_socket_immunity", return_value={11848, 5660}):
                engine._immune_gateway_pids = {11848, 5660}
                res = engine.apply_soft_batch_shield(dry_run=True)
            demoted = {d["name"]: d["reason"] for d in res["demoted_sample"]}
            promoted = {p["name"] for p in res["promoted_sample"]}
            self.assertEqual(demoted.get("onedrive"), "sync_silicon_jail")
            self.assertEqual(demoted.get("filecoauth"), "sync_silicon_jail")
            self.assertNotIn("onedrive", promoted)
            self.assertNotIn("node", demoted)
            self.assertIn("excel", promoted)
            self.assertIn("codex-computer-use-swift", promoted)
            self.assertEqual(res["sync_jailed"], 2)

    def test_standby_prewarm_and_workspace_mode_routes(self) -> None:
        import urllib.parse
        from types import SimpleNamespace
        from chimera_tp.platform.substrate import PlatformSubstrate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "EXCEL.EXE"
            fake_bin.write_bytes(b"\x4d\x5a" + b"\x00" * (256 * 1024))
            engine = HyperDeskEngine(ops_dir=root)
            stub = SimpleNamespace(hyper_desk=engine, _cartridge_enabled={"hyper_desk": True})

            engine.host_governor = SimpleNamespace(get_host_metrics=lambda: {"free_ram_gb": 16.0})
            warm = engine.prewarm_standby_cache(targets=[str(fake_bin)], max_total_mb=32.0, dry_run=False)
            self.assertTrue(warm["ok"])
            self.assertEqual(warm["files_warmed"], 1)
            self.assertGreater(warm["warmed_mb"], 0.2)

            # Low RAM safety skip gate
            engine.host_governor = SimpleNamespace(get_host_metrics=lambda: {"free_ram_gb": 2.0})
            skipped = engine.prewarm_standby_cache(targets=[str(fake_bin)], min_free_ram_mb=4096.0, dry_run=False)
            self.assertTrue(skipped["ok"])
            self.assertEqual(skipped.get("skipped"), "low_available_ram")
            engine.host_governor = SimpleNamespace(get_host_metrics=lambda: {"free_ram_gb": 16.0})

            # Substrate GET/POST /v1/hyperdesk/mode and /v1/hyperdesk/prewarm
            sample = [
                {"pid": 11848, "ppid": 4000, "name": "onedrive", "ws_mb": 600.0, "priv_mb": 800.0},
                {"pid": 12924, "ppid": 4000, "name": "excel", "ws_mb": 700.0, "priv_mb": 750.0},
            ]
            with patch("chimera_tp.platform.hyper_desk._snapshot_processes", return_value=sample), \
                 patch("chimera_tp.platform.hyper_desk._win_foreground_pid", return_value=0), \
                 patch.object(engine, "_refresh_socket_immunity", return_value={11848}):
                engine._immune_gateway_pids = {11848}
                c_post, r_post = PlatformSubstrate.handle_post(
                    stub,
                    urllib.parse.urlparse("/v1/hyperdesk/mode"),
                    json.dumps({"mode": "office", "dry_run": True}).encode("utf-8"),
                    {},
                )
                c_get, r_get = PlatformSubstrate.handle_get(stub, urllib.parse.urlparse("/v1/hyperdesk/mode"), {})
                c_pw, r_pw = PlatformSubstrate.handle_post(
                    stub,
                    urllib.parse.urlparse("/v1/hyperdesk/prewarm"),
                    json.dumps({"targets": [str(fake_bin)], "dry_run": True}).encode("utf-8"),
                    {},
                )
            self.assertEqual(c_post, 200)
            self.assertTrue(r_post["ok"])
            self.assertEqual(r_post["mode"], "office")
            self.assertEqual(r_post["soft_shield"]["sync_jailed"], 1)
            self.assertEqual(c_get, 200)
            self.assertIn("office", r_get["valid_modes"])
            self.assertEqual(c_pw, 200)
            self.assertEqual(r_pw["files_warmed"], 1)

    def test_win32_cpuset_and_sandbox_job_helpers_work_cleanly(self) -> None:
        import os
        from chimera_tp.platform.hyper_desk import _win_close_handle, _win_get_background_cpuset_ids, create_agent_sandbox_job

        if os.name == "nt":
            ids = _win_get_background_cpuset_ids()
            self.assertIsInstance(ids, tuple)
            jh = create_agent_sandbox_job(max_memory_mb=2048)
            self.assertIsNotNone(jh)
            self.assertGreater(int(jh), 0)
            _win_close_handle(int(jh))

    def test_agent_compactor_preserves_live_release_and_verifies_brain_archive(self) -> None:
        import os
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import chimera_agent_compactor as comp

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rels = root / "releases"
            rels.mkdir()
            (rels / ".cas").mkdir()
            old_ts = time.time() - 30 * 86400
            for idx in range(10):
                d = rels / f"rel_v{idx:02d}"
                d.mkdir()
                (d / "dummy.py").write_text("x=1\n", encoding="utf-8")
                t = old_ts + idx * 3600
                os.utime(d, (t, t))
            res_rel = comp.prune_old_releases(releases_root=rels, keep_newest=3, active_name="rel_v01", dry_run=False)
            self.assertTrue(res_rel["ok"])
            self.assertTrue((rels / ".cas").is_dir())
            self.assertTrue((rels / "rel_v01").is_dir())  # live release strictly kept even though old!
            self.assertTrue((rels / "rel_v09").is_dir())  # newest kept
            self.assertEqual(res_rel["removed"], 6)

            brain = root / "brain"
            brain.mkdir()
            old_conv = brain / "conv-old-1"
            old_conv.mkdir()
            (old_conv / "note.md").write_text("archived content", encoding="utf-8")
            os.utime(old_conv / "note.md", (old_ts, old_ts))
            os.utime(old_conv, (old_ts, old_ts))
            new_conv = brain / "conv-active"
            new_conv.mkdir()
            (new_conv / "note.md").write_text("active", encoding="utf-8")

            arch_dir = root / "archive"
            res_b = comp.archive_old_brain_dirs(brain_root=brain, archive_dir=arch_dir, older_than_days=14.0, dry_run=False)
            self.assertTrue(res_b["ok"])
            self.assertEqual(res_b["archived"], 1)
            self.assertFalse(old_conv.exists())
            self.assertTrue(new_conv.exists())
            self.assertTrue(Path(res_b["archive_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
