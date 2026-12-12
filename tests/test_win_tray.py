"""Unit, GDI handle-leak, invariant, and RAM-budget tests for chimera_tp.platform.win_tray."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from chimera_tp.cli import _add_daemon_parser, _add_tray_parser, main as cli_main
from chimera_tp.platform import win_tray as wt_mod


class TestTrayRamNotifications(unittest.TestCase):
    def setUp(self) -> None:
        self.ctl = wt_mod.ChimeraTrayController()
        self.ctl._last_status = "healthy"
        self.sent = []
        self.ctl._show_balloon_now = lambda title, text, icon: self.sent.append((text, icon))

    def poll(self, now, ram, *, kill=False, budget=80, extra=None):
        pulse = {
            "zero_weight": {
                "daemon_ram_mb": ram,
                "ram_budget_mb": budget,
                "zero_weight_ok": 0 < ram < budget,
                "peak_within_budget": False,
                "daemon_peak_rss_bytes": 187 * 1024**2,
            },
            "trinity": {"kill_switch": kill},
            **(extra or {}),
        }
        snap = wt_mod.build_snapshot_from_pulse(pulse, pid=23528)
        with (
            patch.object(self.ctl, "_poll_snapshot", return_value=snap),
            patch.object(wt_mod.time, "monotonic", return_value=now),
        ):
            self.ctl._refresh_state_ui()
        return snap

    def test_lifetime_peak_is_history_and_transient_spikes_are_silent(self) -> None:
        normal = self.poll(0, 26.2)
        self.assertEqual(normal.status, "healthy")
        self.assertIn("Đỉnh 187.0M", normal.tooltip)
        self.assertLessEqual(len(normal.tooltip), 127)
        for n, value in enumerate([120.1, 18.1, 120.3, 75.0, 27, 118, 78, 80, 20], start=1):
            snap = self.poll(5 * n, value)
            if value >= 80:
                self.assertEqual(snap.status, "alert")
                self.assertIn(f"{value:.1f}", snap.detail_line1)
        self.assertEqual(self.sent, [])

    def test_incident_latches_until_stable_recovery_and_honors_cooldown(self) -> None:
        for ts in (0, 0.01, 0.02, 5, 9.99):
            self.poll(ts, 80 + ts)
        self.assertEqual(self.sent, [])
        self.poll(10, 120.1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1], wt_mod.NIIF_ERROR)
        for t in range(15, 700, 5):
            self.poll(t, 78 if t % 20 == 0 else 94.3)
        self.assertEqual(len(self.sent), 1)
        for t in (700, 705, 710):
            self.poll(t, 40)
        self.assertEqual([flag for _, flag in self.sent], [wt_mod.NIIF_ERROR, wt_mod.NIIF_INFO])
        for t in (715, 720, 725):
            self.poll(t, 96)
        self.assertEqual(len(self.sent), 3)
        for t in (730, 735, 740):
            self.poll(t, 31)
        for t in (745, 750, 755):
            self.poll(t, 121.5)
        self.assertEqual(len(self.sent), 4)

    def test_missing_samples_gaps_and_custom_budget(self) -> None:
        self.poll(0, 71, budget=64)
        self.poll(5, 0, budget=64)
        self.poll(10, 68, budget=64)
        self.poll(40, 66, budget=64)
        self.poll(45, 68, budget=64)
        self.assertEqual(self.sent, [])
        self.poll(50, 65, budget=64)
        self.assertEqual(len(self.sent), 1)

    def test_kill_switch_and_stop_do_not_wait_for_ram(self) -> None:
        self.poll(0, 120.1)
        self.poll(1, 120.1, kill=True)
        self.poll(2, 119.4, kill=True)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Kill-Switch", self.sent[0][0])
        stopped = wt_mod.build_snapshot_from_pulse(None)
        with patch.object(self.ctl, "_poll_snapshot", return_value=stopped):
            self.ctl._refresh_state_ui()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[-1][1], wt_mod.NIIF_ERROR)

    def test_advisory_cannot_mask_a_disconnected_peer(self) -> None:
        self.poll(0, 76)
        self.poll(5, 77, extra={"peer": {"node_name": "svhome", "online": False}})
        self.assertEqual(len(self.sent), 1)
        self.assertIn("svhome offline", self.sent[0][0])

    def test_tray_state_tracks_changes_and_delayed_ram_alerts_without_poll_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            self.ctl.ops_dir = Path(temp)
            self.ctl._active = True
            state = Path(temp) / "tray_state.json"
            with patch.object(self.ctl, "_write_tray_state", wraps=self.ctl._write_tray_state) as write:
                self.poll(0, 76)
                initial = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual(initial["status"], "degraded")
                self.poll(5, 25)
                self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["status"], "healthy")
                self.poll(10, 29)
                self.assertEqual(write.call_count, 2)
                self.poll(15, 120.1)
                red = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual(red["status"], "alert")
                self.assertEqual(red["ram_alert_requests"], 0)
                self.poll(20, 115)
                self.poll(25, 116)
                self.poll(30, 117)
                final = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual(final["started_at"], initial["started_at"])
                self.assertGreaterEqual(final["updated_at"], initial["updated_at"])
                self.assertEqual(final["ram_alert_requests"], 1)
                self.assertEqual(write.call_count, 4)

    def test_embedded_poll_does_not_invoke_full_dashboard_probes(self) -> None:
        from chimera_tp.platform.substrate import PlatformSubstrate
        from threading import Lock

        plat = object.__new__(PlatformSubstrate)
        plat._pulse_cache_lock = Lock()
        plat._pulse_cache_val = {"apps_total": 9, "apps_online": ["a", "b"], "gpu_temp_c": 46}
        plat._pulse_cache_ts = wt_mod.time.monotonic()
        plat.registry = Mock()
        plat.registry.list_apps.return_value = [{"online": True}, {"online": False}]
        plat.pulse_summary = Mock(side_effect=AssertionError("full probe on tray thread"))
        daemon = SimpleNamespace(platform=plat)
        cached = wt_mod.collect_daemon_snapshot(daemon)
        self.assertIn("2/9 apps", cached.detail_line2)
        plat.registry.list_apps.assert_not_called()
        plat._pulse_cache_ts -= 20
        self.assertIn("1/2 apps", wt_mod.collect_daemon_snapshot(daemon).detail_line2)
        plat.pulse_summary.assert_not_called()


class TestWinTrayInvariantsAndState(unittest.TestCase):
    def test_01_zero_third_party_deps_and_zero_powershell(self) -> None:
        src = Path(wt_mod.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        forbidden_mods = {"PIL", "pystray", "tkinter", "PyQt5", "PySide6", "wx", "win32gui"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertNotIn(top, forbidden_mods, f"Forbidden GUI import: {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                self.assertNotIn(top, forbidden_mods, f"Forbidden GUI import: {node.module}")
            elif isinstance(node, ast.Call):
                # Enforce Zero-Console-Popup: every Popen must pass creationflags
                fn = node.func
                if isinstance(fn, ast.Attribute) and fn.attr == "Popen":
                    kw_names = {kw.arg for kw in node.keywords}
                    self.assertIn("creationflags", kw_names, "subprocess.Popen must pass creationflags")
        # Never spawn powershell.exe / pwsh in executable code (skip docstrings)
        docstrings: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                    docstrings.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                low = node.value.lower()
                if "powershell" in low or "pwsh" in low:
                    self.fail(f"Forbidden shell string literal found: {node.value[:80]!r}")

    def test_02_snapshot_healthy_degraded_alert_stopped_busy(self) -> None:
        base_pulse = {
            "zero_weight": {"daemon_ram_mb": 26.4, "ram_budget_mb": 80.0, "zero_weight_ok": True},
            "phantom": {"client": {"connected": True, "mode": "PHANTOM_5MS_DIRECT", "direct_rtt_ms": 6.4}},
            "peer": {"online": True, "node_name": "svhome", "probe_ms": 21.0},
            "platform": {"apps_online": ["a", "b"], "apps_total": 3, "host_cpu_pct": 25.0, "gpu_temp_c": 48.0},
            "trinity": {"kill_switch": False},
        }
        s_ok = wt_mod.build_snapshot_from_pulse(base_pulse, pid=31324, version="18.0.0")
        self.assertEqual(s_ok.status, "healthy")
        self.assertTrue(s_ok.running)
        self.assertEqual(s_ok.version, "v18.0")
        self.assertIn("26.4 / 80 MiB", s_ok.detail_line1)
        self.assertIn("PHANTOM 6.4ms", s_ok.detail_line2)
        self.assertIn("svhome OK", s_ok.detail_line2)
        self.assertLessEqual(len(s_ok.tooltip), 127)

        # Degraded: PHANTOM disconnected
        deg_pulse = json.loads(json.dumps(base_pulse))
        deg_pulse["phantom"]["client"]["connected"] = False
        s_deg = wt_mod.build_snapshot_from_pulse(deg_pulse, pid=31324)
        self.assertEqual(s_deg.status, "degraded")
        self.assertIn("PHANTOM ngắt", s_deg.summary)

        # Alert: kill-switch or over 80 MiB
        alert_pulse = json.loads(json.dumps(base_pulse))
        alert_pulse["trinity"]["kill_switch"] = True
        s_al = wt_mod.build_snapshot_from_pulse(alert_pulse, pid=31324)
        self.assertEqual(s_al.status, "alert")

        over_pulse = json.loads(json.dumps(base_pulse))
        over_pulse["zero_weight"]["daemon_ram_mb"] = 84.2
        over_pulse["zero_weight"]["zero_weight_ok"] = False
        s_over = wt_mod.build_snapshot_from_pulse(over_pulse, pid=31324)
        self.assertEqual(s_over.status, "alert")

        # Stopped
        s_stop = wt_mod.build_snapshot_from_pulse(None, anchor_port=9780)
        self.assertEqual(s_stop.status, "stopped")
        self.assertFalse(s_stop.running)

        # Busy transition
        s_busy = wt_mod.build_snapshot_from_pulse(None, transition_label="Đang dọn RAM...")
        self.assertEqual(s_busy.status, "busy")

    def test_03_menu_items_reflect_running_vs_stopped(self) -> None:
        s_run = wt_mod.TraySnapshot(status="healthy", running=True, anchor_port=9780)
        run_items = {it.item_id: it for it in wt_mod.build_menu_items(s_run)}
        self.assertIn("restart", run_items)
        self.assertNotIn("start", run_items)
        self.assertTrue(run_items["dashboard"].enabled)
        self.assertTrue(run_items["trim"].enabled)
        self.assertTrue(run_items["stop_all"].danger)
        self.assertTrue(run_items["stop_all"].enabled)

        s_off = wt_mod.TraySnapshot(status="stopped", running=False, anchor_port=9780)
        off_items = {it.item_id: it for it in wt_mod.build_menu_items(s_off)}
        self.assertIn("start", off_items)
        self.assertNotIn("restart", off_items)
        self.assertTrue(off_items["start"].enabled)
        self.assertFalse(off_items["dashboard"].enabled)
        self.assertFalse(off_items["trim"].enabled)
        self.assertFalse(off_items["stop_all"].enabled)
        self.assertTrue(off_items["hide_tray"].enabled)

    def test_04_tooltip_truncation_and_vector_rasterizer(self) -> None:
        long_tip = "CHIMERA-TP: " + ("x" * 200)
        trimmed = wt_mod.truncate_tray_tip(long_tip)
        self.assertLessEqual(len(trimmed), 127)
        self.assertTrue(trimmed.endswith("..."))

        icons = {st: wt_mod.render_chimera_icon_bgra(st, size=32) for st in wt_mod.STATUS_THEMES}
        for st, raw in icons.items():
            self.assertEqual(len(raw), 32 * 32 * 4, f"Unexpected icon byte len for {st}")
            self.assertGreater(sum(raw[3::4]), 0, f"Empty alpha for {st}")
        self.assertNotEqual(icons["healthy"], icons["alert"])
        self.assertNotEqual(icons["healthy"], icons["degraded"])

        for shape in ("dot", "dash", "bios", "tunnel", "trim", "reload", "restart", "play", "folder", "hide", "exit"):
            g = wt_mod.render_menu_glyph_bgra(shape, "#38BDF8", size=16)
            self.assertEqual(len(g), 16 * 16 * 4)
            self.assertGreater(sum(g[3::4]), 0, f"Empty glyph for {shape}")

    def test_05_cli_parsers_and_preview_png(self) -> None:
        import argparse
        import tempfile

        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="command", required=True)
        _add_daemon_parser(sub)
        _add_tray_parser(sub)
        ns_d = p.parse_args(["daemon", "--no-tray", "--notify-ready", "--bind", "127.0.0.1:9780"])
        self.assertTrue(ns_d.no_tray)
        self.assertTrue(ns_d.notify_ready)

        ns_t = p.parse_args(["tray", "--url", "http://127.0.0.1:9780", "--poll-ms", "3000"])
        self.assertEqual(ns_t.poll_ms, 3000)

        with tempfile.TemporaryDirectory() as td:
            out_png = Path(td) / "tray_preview.png"
            rc = cli_main(["tray", "--preview-png", str(out_png)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_png.is_file())
            raw = out_png.read_bytes()
            self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertGreater(len(raw), 1000)

    @unittest.skipUnless(os.name == "nt", "Win32 GDI handle-leak and RAM checks run on Windows")
    def test_06_win32_gdi_zero_leak_and_ram_budget(self) -> None:
        import ctypes
        import ctypes.wintypes as wt

        k32 = ctypes.WinDLL("kernel32")
        u32 = ctypes.WinDLL("user32")
        k32.GetCurrentProcess.restype = wt.HANDLE
        u32.GetGuiResources.argtypes = [wt.HANDLE, wt.DWORD]
        u32.GetGuiResources.restype = wt.DWORD
        hproc = k32.GetCurrentProcess()

        api = wt_mod._Win32Api()
        # Cycle 1 warms Win32's one-time process GDI/icon/font subsystem caches
        warm_ic = api.create_hicon_from_bgra(wt_mod.render_chimera_icon_bgra("healthy", 32), 32)
        api.user32.DestroyIcon(warm_ic)
        warm_r = wt_mod._PopupRenderer(api, dpi_scale=1.0)
        warm_s = wt_mod.TraySnapshot(status="healthy", running=True, ram_mb=26.4)
        warm_hbm, _, _, _ = warm_r.render_to_dib(warm_s, wt_mod.build_menu_items(warm_s), hover_index=0)
        api.gdi32.DeleteObject(warm_hbm)
        warm_r.close()

        # Verify strictly 0 GDI & USER handle leaks across 5 full icon + popup render/close cycles
        gdi_before = int(u32.GetGuiResources(hproc, 0))
        user_before = int(u32.GetGuiResources(hproc, 1))

        for _ in range(5):
            hicons = [api.create_hicon_from_bgra(wt_mod.render_chimera_icon_bgra(st, 32), 32) for st in wt_mod.STATUS_THEMES]
            self.assertTrue(all(hicons))
            for hi in hicons:
                api.user32.DestroyIcon(hi)

            renderer = wt_mod._PopupRenderer(api, dpi_scale=1.0)
            for st, running, hover in (("healthy", True, 0), ("degraded", True, 3), ("stopped", False, -1)):
                snap = wt_mod.TraySnapshot(status=st, running=running, ram_mb=28.0 if running else 0.0)
                items = wt_mod.build_menu_items(snap)
                hbm, _, w, h = renderer.render_to_dib(snap, items, hover_index=hover)
                self.assertTrue(hbm)
                self.assertGreater(w, 250)
                self.assertGreater(h, 350)
                api.gdi32.DeleteObject(hbm)
            renderer.close()

        gdi_after = int(u32.GetGuiResources(hproc, 0))
        user_after = int(u32.GetGuiResources(hproc, 1))
        self.assertEqual(gdi_after, gdi_before, f"GDI handle leak: {gdi_before} -> {gdi_after}")
        self.assertEqual(user_after, user_before, f"USER handle leak: {user_before} -> {user_after}")

    @unittest.skipUnless(os.name == "nt", "Win32 RAM delta measurement runs on Windows")
    def test_07_inproc_ram_delta_under_budget(self) -> None:
        probe = (
            "import ctypes, ctypes.wintypes as wt, json\n"
            "class PMC(ctypes.Structure):\n"
            "    _fields_=[('cb',wt.DWORD),('pf',wt.DWORD),('pws',ctypes.c_size_t),('ws',ctypes.c_size_t),"
            "('qpp',ctypes.c_size_t),('qp',ctypes.c_size_t),('qnp',ctypes.c_size_t),('qn',ctypes.c_size_t),"
            "('pfu',ctypes.c_size_t),('ppfu',ctypes.c_size_t),('priv',ctypes.c_size_t)]\n"
            "psapi=ctypes.WinDLL('psapi'); k32=ctypes.WinDLL('kernel32')\n"
            "k32.GetCurrentProcess.restype=wt.HANDLE\n"
            "psapi.GetProcessMemoryInfo.argtypes=[wt.HANDLE,ctypes.POINTER(PMC),wt.DWORD]\n"
            "def mem():\n"
            "    c=PMC(); c.cb=ctypes.sizeof(c); psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(),ctypes.byref(c),c.cb)\n"
            "    return (c.ws/1048576.0, c.priv/1048576.0)\n"
            "import chimera_tp.dashboard\n"
            "ws0, pr0 = mem()\n"
            "from chimera_tp.platform import win_tray as m\n"
            "api = m._Win32Api()\n"
            "icons = [api.create_hicon_from_bgra(m.render_chimera_icon_bgra(st, 32), 32) for st in m.STATUS_THEMES]\n"
            "ws_idle, pr_idle = mem()\n"
            "r = m._PopupRenderer(api, 1.0)\n"
            "snap = m.TraySnapshot(status='healthy', running=True, ram_mb=26.4)\n"
            "items = m.build_menu_items(snap)\n"
            "hbm, _, _, _ = r.render_to_dib(snap, items, 0)\n"
            "ws_pop, pr_pop = mem()\n"
            "api.gdi32.DeleteObject(hbm); r.close()\n"
            "for hi in icons: api.user32.DestroyIcon(hi)\n"
            "print(json.dumps({'idle_d_ws': round(ws_idle-ws0, 3), 'idle_d_priv': round(pr_idle-pr0, 3), "
            "'pop_d_ws': round(ws_pop-ws0, 3), 'pop_d_priv': round(pr_pop-pr0, 3)}))\n"
        )
        out = subprocess.check_output(
            [sys.executable, "-c", probe],
            cwd=str(Path(__file__).resolve().parents[1]),
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        res = json.loads(out.strip().splitlines()[-1])
        self.assertLess(res["idle_d_ws"], 2.5, f"Idle tray WS overhead too high: {res}")
        self.assertLess(res["idle_d_priv"], 0.6, f"Idle tray Private overhead too high: {res}")
        self.assertLess(res["pop_d_ws"], 4.5, f"Popup tray WS overhead too high: {res}")
        self.assertLess(res["pop_d_priv"], 1.5, f"Popup tray Private overhead too high: {res}")

    def test_08_headless_controller_exits_cleanly(self) -> None:
        # When Shell_TrayWnd is absent (or non-Windows), controller must not hang or crash
        if os.name == "nt":
            import unittest.mock as mock

            ctrl = wt_mod.ChimeraTrayController(anchor_url="http://127.0.0.1:9780")
            with mock.patch.object(wt_mod, "_Win32Api") as fake_api_cls:
                fake_api_cls.return_value.user32.FindWindowW.return_value = 0
                ok = ctrl.start(blocking=False)
                self.assertFalse(ok)
                self.assertFalse(ctrl.active)
                ctrl.stop()
        else:
            ctrl = wt_mod.ChimeraTrayController(anchor_url="http://127.0.0.1:9780")
            self.assertFalse(ctrl.start(blocking=False))


if __name__ == "__main__":
    unittest.main()
