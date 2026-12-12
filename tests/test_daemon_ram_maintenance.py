"""Regression coverage for Windows RAM notifications and daemon memory maintenance."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from chimera_tp.autopilot import get_zero_weight_status
from chimera_tp.dashboard import ChimeraDaemon, _ThreadingControlServer
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.platform import win_tray as wt_mod
from chimera_tp.platform.substrate import PlatformSubstrate
from chimera_tp.platform.zygote_worker import purge_process_memory


class TestDaemonRamMaintenance(unittest.TestCase):
    def test_count_inflight_requests_even_when_the_handler_raises(self) -> None:
        with _ThreadingControlServer(("127.0.0.1", 0), Mock(), bind_and_activate=False) as server:
            def fail_handler(request, client_address):
                self.assertEqual(server.shield_stats()["inflight"], 1)
                raise RuntimeError("test handler failure")

            with patch("socketserver.ThreadingMixIn.process_request_thread", side_effect=fail_handler):
                with self.assertRaisesRegex(RuntimeError, "test handler failure"):
                    server.process_request_thread(Mock(), ("127.0.0.1", 1))
            self.assertEqual(server.shield_stats()["inflight"], 0)

    def test_scheduler_leaves_the_windows_trim_to_the_sampler(self) -> None:
        for host, expected in (("nt", []), ("posix", [False, True])):
            daemon = Mock()
            daemon._scheduler_lock = threading.Lock()
            daemon._stop.is_set.return_value = False
            daemon._stop.wait.side_effect = [False, True]
            daemon.auto_seed_on_empty = False
            daemon._ephemeral_mode = False
            daemon.config = SimpleNamespace(role="workstation", search_roots=[], daily_time="23:59")
            daemon.store.has_daily_run_today.return_value = True
            daemon.phantom_status.return_value = {}
            daemon.trinity.snapshot.return_value = {}
            daemon.active_edge_peer_base.return_value = None
            reading = {"daemon_ram_mb": 120.1, "daemon_private_mb": 181.0}
            with (
                self.subTest(host=host),
                patch("chimera_tp.dashboard.os", wraps=os) as host_os,
                patch("chimera_tp.dashboard.get_zero_weight_status", return_value=reading),
            ):
                host_os.name = host
                ChimeraDaemon._scheduler_loop(daemon)
                daemon.store.log_event.assert_not_called()
                daemon.platform.mycelium.harvest_arp_macs.assert_called_once()
                calls = daemon._trim_daemon_memory.call_args_list
                self.assertEqual([call.kwargs["aggressive"] for call in calls], expected)

    def test_private_commit_visible_and_defeats_empty_working_set_blindness(self) -> None:
        zw = get_zero_weight_status()
        self.assertIn("daemon_private_mb", zw)
        self.assertIn("daemon_private_bytes", zw)
        self.assertGreaterEqual(float(zw["daemon_private_mb"]), 0.0)

        sub = object.__new__(PlatformSubstrate)
        sub._trim_tick = 0
        sub._high_rss_streak = 0
        sub._frontier = None
        sub.ephemeral = True
        # A low working set must not hide new private allocation. Equally,
        # one flat allocation must not be treated as 30 separate incidents.
        with (
            patch("chimera_tp.platform.zygote_worker.purge_process_memory",
                  return_value={"after_mib": 34.0}) as purge,
            patch("chimera_tp.platform.substrate.os.name", "nt"),
        ):
            for _ in range(90):
                sub._trim_memory_if_needed(35.0, private_mb=75.0)
            purge.assert_called_once_with(aggressive=True, maintenance=True)
            for _ in range(12):
                sub._trim_memory_if_needed(35.0, private_mb=82.9)
            self.assertEqual(purge.call_count, 1)
            sub._trim_memory_if_needed(35.0, private_mb=83.0)
            self.assertEqual(purge.call_count, 2)
            for _ in range(6):
                sub._trim_memory_if_needed(90.0, private_mb=83.0)
            self.assertEqual(purge.call_count, 4)
            # A decrease followed by real growth also rearms the guard.
            for _ in range(4):
                sub._trim_memory_if_needed(35.0, private_mb=69.0)
            sub._trim_memory_if_needed(35.0, private_mb=77.0)
            self.assertEqual(purge.call_count, 5)
            self.assertTrue(all(call.kwargs["maintenance"] for call in purge.call_args_list))

    def test_windows_maintenance_does_not_fault_in_the_cold_heap(self) -> None:
        from chimera_tp.platform import zygote_worker as worker

        kernel = Mock()
        counters = Mock(return_value=(24.0, 187.0, 179.0))
        with (
            patch.object(worker, "_win_memory_counters", counters),
            patch.object(worker.ctypes, "windll", create=True) as windll,
            patch.object(worker.gc, "collect") as collect,
            patch.object(worker.os, "name", "nt"),
        ):
            windll.kernel32 = kernel
            result = purge_process_memory(aggressive=True, maintenance=True)
            collect.assert_called_once_with(1)
            self.assertEqual(result["gc_generation"], 1)
            self.assertEqual(result["private_before_mib"], 179.0)
            kernel.K32EmptyWorkingSet.assert_not_called()
            counters.return_value = (85.0, 187.0, 179.0)
            purge_process_memory(aggressive=True, maintenance=True)
            kernel.K32EmptyWorkingSet.assert_called_once()
            collect.reset_mock()
            result = purge_process_memory(aggressive=True)
            collect.assert_called_once_with()
            self.assertEqual(result["gc_generation"], 2)

    def test_hook_ephemeral_raw_cache_strictly_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = OmegaSpineRuntime(ops_dir=Path(td), ephemeral=True)
            try:
                hooks = rt.hooks
                big_blob = "X" * 400_000  # 400 KB > 256 KB per-entry cap
                for i in range(25):
                    hooks._store_ephemeral_raw_output(
                        repo=td,
                        cid="cid-test",
                        tool_name="run_command",
                        cmd=f"cmd-{i}",
                        output_text=f"{i}:" + big_blob,
                        exit_code=0,
                    )
                self.assertLessEqual(len(hooks._ephemeral_raw_outputs), hooks._EPHEMERAL_RAW_MAX_ENTRIES)
                self.assertLessEqual(hooks._ephemeral_raw_bytes, hooks._EPHEMERAL_RAW_MAX_TOTAL_BYTES)
                for rec in hooks._ephemeral_raw_outputs.values():
                    self.assertLessEqual(len(rec["full_text"].encode("utf-8")), hooks._EPHEMERAL_RAW_MAX_ENTRY_BYTES)

                ev = hooks.trim_ephemeral_caches()
                self.assertGreater(ev["ephemeral_raw_evicted"], 0)
                self.assertEqual(len(hooks._ephemeral_raw_outputs), 0)
                self.assertEqual(hooks._ephemeral_raw_bytes, 0)
            finally:
                rt.close()

    def test_tray_balloon_cooldown_and_alert_downgrade_suppression(self) -> None:
        ctl = wt_mod.ChimeraTrayController(anchor_url="http://127.0.0.1:9780")
        snap_deg = wt_mod.TraySnapshot(status="degraded", summary="CHIMERA-TP · Cảnh báo (PHANTOM ngắt)")
        snap_alert = wt_mod.TraySnapshot(status="alert", kill_switch=True, summary="CHIMERA-TP · Kill-Switch")
        snap_ok = wt_mod.TraySnapshot(status="healthy", summary="CHIMERA-TP · Ổn định")

        # 1. healthy -> degraded fires once
        self.assertTrue(ctl._should_emit_transition_balloon("healthy", snap_deg, now_mono=100.0))
        # 2. degraded -> alert fires escalation
        self.assertTrue(ctl._should_emit_transition_balloon("degraded", snap_alert, now_mono=120.0))
        # 3. alert -> degraded MUST NOT re-toast redundant yellow warning
        self.assertFalse(ctl._should_emit_transition_balloon("alert", snap_deg, now_mono=130.0))
        # 4. healthy -> degraded again within 600s cooldown MUST be suppressed
        self.assertFalse(ctl._should_emit_transition_balloon("healthy", snap_deg, now_mono=200.0))
        # 5. degraded -> healthy recovery fires info toast
        self.assertTrue(ctl._should_emit_transition_balloon("degraded", snap_ok, now_mono=210.0))
        # 6. After cooldown expires (>700s), degraded can notify again
        self.assertTrue(ctl._should_emit_transition_balloon("healthy", snap_deg, now_mono=750.0))

    def test_memory_trim_cadence_avoids_1hz_purge_between_60_and_74_mib(self) -> None:
        sub = object.__new__(PlatformSubstrate)
        sub._trim_tick = 0
        sub._high_rss_streak = 0
        sub._frontier = None
        sub.ephemeral = True

        calls: list[bool] = []

        def fake_purge(*, aggressive: bool = False, maintenance: bool = False):
            calls.append(aggressive)
            return {"after_mib": 68.5}

        for platform in ("posix", "nt"):
            with (
                self.subTest(platform=platform),
                patch("chimera_tp.platform.zygote_worker.purge_process_memory", side_effect=fake_purge),
                patch("chimera_tp.platform.substrate.os.name", platform),
            ):
                calls.clear()
                for _ in range(30):
                    sub._trim_memory_if_needed(68.5)
                # At 68.5 MiB the existing 15-tick cadence applies to both platforms.
                self.assertEqual(len(calls), 2)
                self.assertTrue(all(calls))

    def test_immortal_molt_anti_thrash_guards(self) -> None:
        sub = object.__new__(PlatformSubstrate)
        sub._trim_tick = 0
        sub._high_rss_streak = 0
        sub._frontier = None
        sub.ephemeral = False
        sub._boot_mono = time.monotonic()  # fresh daemon uptime ~0s
        sub.daemon = SimpleNamespace(
            store=SimpleNamespace(log_event=lambda *_a, **_kw: None),
            _httpd=SimpleNamespace(shield_stats=lambda: {"inflight": 0}),
        )
        kills: list[tuple[int, int]] = []

        def fake_kill(pid: int, sig: int) -> None:
            kills.append((pid, sig))

        # 1) Normal Python 3.14 working set (113.3 MiB < 124 MiB) MUST NOT molt
        with (
            patch("chimera_tp.platform.zygote_worker.purge_process_memory", return_value={"after_mib": 113.3}),
            patch("chimera_tp.platform.substrate.os.name", "posix"),
            patch.dict("os.environ", {"INVOCATION_ID": "test-unit"}, clear=False),
            patch("chimera_tp.platform.substrate.os.kill", side_effect=fake_kill),
        ):
            for _ in range(40):
                sub._trim_memory_if_needed(113.3)
        self.assertEqual(kills, [])

        # 2) Even above 124 MiB, fresh daemon (< 1800s uptime) MUST NOT crash-loop
        with (
            patch("chimera_tp.platform.zygote_worker.purge_process_memory", return_value={"after_mib": 130.0}),
            patch("chimera_tp.platform.substrate.os.name", "posix"),
            patch.dict("os.environ", {"INVOCATION_ID": "test-unit"}, clear=False),
            patch("chimera_tp.platform.substrate.os.kill", side_effect=fake_kill),
        ):
            for _ in range(40):
                sub._trim_memory_if_needed(130.0)
        self.assertEqual(kills, [])

        # Long-lived daemons must also defer restart when handling concurrent requests.
        sub._boot_mono = time.monotonic() - 2000.0
        sub._high_rss_streak = 0
        sub._trim_tick = 0
        with (
            patch("chimera_tp.platform.zygote_worker.purge_process_memory", return_value={"after_mib": 130.0}),
            patch("chimera_tp.platform.substrate.os.name", "posix"),
            patch.dict("os.environ", {"INVOCATION_ID": "test-unit"}, clear=False),
            patch("chimera_tp.platform.substrate.os.kill", side_effect=fake_kill),
            patch.object(sub.daemon._httpd, "shield_stats", return_value={"inflight": 2}),
        ):
            for _ in range(30):
                sub._trim_memory_if_needed(130.0)
        self.assertEqual(kills, [])

        # 3) Sustained >= 124 MiB AFTER 30m uptime when idle DOES trigger safe SIGTERM molt
        sub._boot_mono = time.monotonic() - 2000.0
        sub._high_rss_streak = 0
        sub._trim_tick = 0
        with (
            patch("chimera_tp.platform.zygote_worker.purge_process_memory", return_value={"after_mib": 130.0}),
            patch("chimera_tp.platform.substrate.os.name", "posix"),
            patch.dict("os.environ", {"INVOCATION_ID": "test-unit"}, clear=False),
            patch("chimera_tp.platform.substrate.os.kill", side_effect=fake_kill),
        ):
            for _ in range(30):
                sub._trim_memory_if_needed(130.0)
        self.assertEqual(len(kills), 1)
