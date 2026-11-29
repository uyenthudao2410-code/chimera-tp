"""Checks for the Linux browser budget shared with a guarded worker."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from chimera_tp.platform import browser_scope, peer_guard


class BrowserScopeTests(TestCase):
    slice_name = "app-chimeraguest_m512_c100_t128.slice"

    def test_only_a_provisioned_matching_budget_changes_worker_placement(self):
        with TemporaryDirectory() as tmp, patch.object(sys, "platform", "linux"), patch.dict(
            peer_guard.os.environ, {"XDG_CONFIG_HOME": tmp},
        ):
            config = Path(tmp) / "systemd" / "user"
            config.mkdir(parents=True)
            flag = "--slice=" + self.slice_name
            self.assertNotIn(flag, peer_guard.limited_command(["true"]))
            (config / self.slice_name).touch()
            self.assertIn(flag, peer_guard.limited_command(["true"]))
            self.assertNotIn(flag, peer_guard.limited_command(["true"], {"job_memory_mib": 1024}))
            io_policy = {"require_io_cap": True, "disk_path": "/srv"}
            self.assertNotIn(flag, peer_guard.limited_command(["true"], io_policy))

    def test_guest_cannot_launch_in_an_unlimited_or_different_slice(self):
        unit = "chimera-peer-guest.service"
        with patch.object(browser_scope, "_group", return_value=Path("/app.slice", unit)):
            with self.assertRaisesRegex(RuntimeError, "No shared Chromium budget"):
                browser_scope.SnapScope.for_caller()
        worker = Path("/sys/fs/cgroup/app.slice", self.slice_name, unit)
        caps = dict(memory_max=536870912, memory_high=429494272, swap_max=0,
                    cpu_quota_pct=100, tasks_max=128, io_write_bps=None)
        for key in ("memory_max", "memory_high", "swap_max", "cpu_quota_pct", "tasks_max"):
            with self.subTest(key=key), patch.object(browser_scope, "_group", return_value=worker), patch.object(
                peer_guard, "_limits", side_effect=[caps, {**caps, key: None}],
            ), self.assertRaisesRegex(RuntimeError, key):
                browser_scope.SnapScope.for_caller()
        with patch.object(browser_scope, "_group", return_value=worker), patch.object(
            peer_guard, "_limits", return_value=caps,
        ):
            scope = browser_scope.SnapScope.for_caller()
            command = scope.command(["/snap/bin/chromium", "--headless=new"])
            self.assertIn("--slice=" + self.slice_name, command)
            self.assertIn("--property=BindsTo=" + unit, command)
            self.assertIn("--property=After=" + unit, command)
            self.assertEqual(command[-3:], ["--", "/snap/bin/chromium", "--headless=new"])
            with self.assertRaisesRegex(RuntimeError, "outside its reserved scope"):
                scope.check_process(17)
