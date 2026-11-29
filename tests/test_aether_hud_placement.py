"""Placement, result integrity and lifecycle for the fixed Aether HUD workload."""

import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from chimera_tp.platform import guarded_build
from scripts import aether_hud_probe as probe
from scripts import measure_aether_hud as hud


HTML = "<!doctype html><title>HUD receipt</title>"


def completed(change=None):
    report = {"html_sha256": hashlib.sha256(HTML.encode()).hexdigest(),
              "measurement": {"window_s": 2, "initial": {}, "after_toggle": {}, "script_errors": []},
              "grid_after": {"running": False, "active_sessions": 0},
              "playwright": "test", "python": "test"}
    if change:
        report.update(change)
    raw = json.dumps(report).encode()
    file = {"bytes": len(raw), "base64": base64.b64encode(raw).decode(), "sha256": hashlib.sha256(raw).hexdigest()}
    return {"ok": True, "state": "completed", "ssh_route": "phantom_ssh", "exit_code": 0,
            "artifacts": {probe.REPORT: file}}


class HudPlacementTests(unittest.TestCase):
    def test_windows_default_stages_only_required_files_and_quotes_the_interpreter(self):
        interpreter = "/opt/Team's Tools/bin/python"
        seen = []

        def submit(command, **kwargs):
            workspace = kwargs["cwd"]
            seen.append(workspace)
            files = {p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file()}
            self.assertEqual(files, {"hud.html", *hud.GUEST_FILES})
            self.assertEqual((workspace / "hud.html").read_bytes(), HTML.encode())
            self.assertEqual(shlex.split(command), [interpreter, "-I", "-B", "scripts/aether_hud_probe.py", "2"])
            self.assertEqual(kwargs["expected_ssh_route"], "phantom_ssh")
            self.assertEqual(kwargs["artifacts"], [probe.REPORT])
            self.assertEqual(kwargs["admission_policy"]["job_memory_mib"], 512)
            return completed()

        output = io.StringIO()
        with patch.object(hud.sys, "platform", "win32"), patch.object(hud, "dashboard_html", return_value=HTML), \
             patch.object(hud, "peer_python", return_value=interpreter), patch.object(guarded_build, "submit", submit), \
             patch.object(probe, "with_executable", side_effect=AssertionError("unexpected local browser")), \
             redirect_stdout(output):
            self.assertEqual(hud.main(["--seconds", "2"]), 0)
        self.assertEqual(json.loads(output.getvalue())["placement"]["ssh_route"], "phantom_ssh")
        self.assertFalse(seen[0].exists())

    def test_refusals_propagate_without_using_the_workstation_browser(self):
        for state, code in (("deferred", 75), ("interrupted", 75), ("indeterminate", 1), ("failed", 1)):
            with self.subTest(state=state), patch.object(guarded_build, "submit", return_value={
                "ok": False, "state": state, "error": "unsatisfied budget",
            }), patch.object(probe, "with_executable", side_effect=AssertionError):
                actual, report = hud.measure_peer(HTML, 2)
                self.assertEqual(actual, code)
                self.assertEqual(report["placement"]["error"], "unsatisfied budget")

    def test_rejects_wrong_route_digest_window_or_leaked_browser(self):
        cases = [dict(completed(), ssh_route="ssh_alias"), completed({"html_sha256": "wrong"}),
                 completed({"measurement": {"window_s": 3}}),
                 completed({"grid_after": {"running": True, "active_sessions": 0}}),
                 completed({"grid_after": {"running": False, "active_sessions": 1}})]
        corrupt = completed()
        corrupt["artifacts"][probe.REPORT]["sha256"] = "0" * 64
        for job in [*cases, corrupt]:
            with self.subTest(job=job), patch.object(guarded_build, "submit", return_value=job), \
                 self.assertRaises(ValueError):
                hud.measure_peer(HTML, 2)

    def test_explicit_binary_preserves_the_original_local_entry(self):
        with patch.object(hud.sys, "platform", "win32"), patch.object(hud, "dashboard_html", return_value=HTML), \
             patch.object(hud, "measure_peer", side_effect=AssertionError), \
             patch.object(probe, "with_executable", return_value={"browser": "specified"}) as run, \
             redirect_stdout(io.StringIO()):
            self.assertEqual(hud.main(["--browser", "local-chromium", "--seconds", "300"]), 0)
        run.assert_called_once_with("local-chromium", HTML, 300)

    def test_peer_profile_is_optional_and_validated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            self.assertEqual(hud.peer_python(), "python3")
            profile = Path(tmp) / ".chimera/peers/svhome/playwright-python"
            profile.parent.mkdir(parents=True)
            profile.write_text("/opt/tools/playwright/bin/python\n", encoding="utf-8")
            self.assertEqual(hud.peer_python(), "/opt/tools/playwright/bin/python")
            for value in ("", "relative/name", "/opt/python\n/usr/python"):
                profile.write_text(value, encoding="utf-8")
                with self.subTest(value=value), self.assertRaises(ValueError):
                    hud.peer_python()


if __name__ == "__main__":
    unittest.main()
