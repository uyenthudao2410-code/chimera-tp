"""Regression checks for allocation and release of a shared headless browser."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from unittest import TestCase
from unittest.mock import MagicMock, patch

from chimera_tp.platform import browser_grid


class BrowserGridLifecycleTests(TestCase):
    def test_discovery_stays_available_while_browser_is_starting(self):
        with patch.object(browser_grid, "find_browser_binary", return_value="chromium"):
            grid = browser_grid.SharedBrowserGrid()
        done = Event()
        found = []

        def read_capability():
            found.append(grid.binary_found)
            done.set()

        with grid._lock:
            reader = Thread(target=read_capability)
            reader.start()
            self.assertTrue(done.wait(0.5))
        reader.join()
        self.assertEqual(found, [True])

    def test_last_session_is_reaped_without_a_status_request(self):
        with patch.object(browser_grid, "find_browser_binary", return_value="chromium"):
            grid = browser_grid.SharedBrowserGrid(idle_shutdown_s=0.02)
        exited = Event()
        proc = MagicMock()
        proc.poll.return_value = None
        proc.wait.side_effect = lambda **kwargs: exited.set()
        grid._proc = proc
        grid._sessions["lease"] = {"expires_at": time.monotonic() + 30}
        try:
            grid.release_session("lease")
            self.assertTrue(exited.wait(1))
            proc.terminate.assert_called_once()
        finally:
            grid.close()

    def test_launch_error_removes_only_the_new_profile(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            profile = parent / "owned"
            profile.mkdir()
            unrelated = parent / "personal"
            unrelated.mkdir()
            with (
                patch.object(browser_grid, "find_browser_binary", return_value="chromium"),
                patch.object(browser_grid.tempfile, "mkdtemp", return_value=str(profile)),
                patch.object(browser_grid.subprocess, "Popen", side_effect=OSError("cannot spawn")),
            ):
                grid = browser_grid.SharedBrowserGrid(cdp_port=0)
                with self.assertRaisesRegex(OSError, "cannot spawn"):
                    grid.acquire_session("unit")
            self.assertFalse(profile.exists())
            self.assertTrue(unrelated.is_dir())
            self.assertEqual(grid.status()["active_sessions"], 0)
            self.assertFalse(grid.status()["running"])

    def test_unresponsive_but_live_browser_preserves_existing_session(self):
        with patch.object(browser_grid, "find_browser_binary", return_value="chromium"):
            grid = browser_grid.SharedBrowserGrid(cdp_port=0)
        proc = MagicMock()
        proc.poll.return_value = None
        grid._proc = proc
        grid._sessions["existing"] = {"expires_at": float("inf")}
        with patch.object(grid, "_probe_cdp_version", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
                grid.acquire_session("second")
        proc.terminate.assert_not_called()
        self.assertTrue(grid.release_session("existing", shutdown_if_empty=True)["released"])
        proc.terminate.assert_called_once()
