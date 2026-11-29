"""Guard, frame identity and controller timing for the PHANTOM JPEG round trip."""

import base64
import hashlib
import io
import json
import unittest
from unittest.mock import patch

from PIL import Image

from scripts import remote_surface_controller as controller
from scripts import remote_surface_probe as probe


def line(obj):
    return json.dumps(obj).encode() + b"\n"


class Reader:
    def __init__(self, changes=None):
        self.stdin = io.BytesIO()
        frames = [line({"type": "ready", "browser": "test"})]
        for i, color in enumerate(probe.COLORS):
            out = io.BytesIO()
            Image.new("RGB", (640, 360), color).save(out, format="JPEG", quality=65)
            data = out.getvalue()
            row = {"type": "frame", "index": i, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                   "remote_render_ms": 0.5, "jpeg": base64.b64encode(data).decode("ascii")}
            if changes and i == 1:
                row.update(changes)
            frames.append(line(row))
        self.stdout = io.BytesIO(b"".join(frames))


class SurfaceTests(unittest.TestCase):
    def test_controller_requests_each_frame_and_validates_the_returned_image(self):
        reader = Reader()
        browser, rows = controller.receive(reader)
        self.assertEqual(browser, "test")
        self.assertEqual(reader.stdin.getvalue(), b"0\n1\n2\n")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["bytes"] > 0 and row["ms"] >= 0 for row in rows))
        self.assertEqual(len({row["sha256"] for row in rows}), 3)

    def test_frame_corruption_and_reordering_fail_before_sending_next_request(self):
        for change in ({"index": 2}, {"bytes": 0}, {"sha256": "0" * 64}, {"jpeg": "!!!!"}):
            reader = Reader(change)
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                controller.receive(reader)
            self.assertEqual(reader.stdin.getvalue(), b"0\n1\n")

    def test_refused_route_starts_neither_worker_nor_transport(self):
        with patch.object(controller, "peer_ssh_route", return_value=(["ssh", "svhome"], "ssh_alias")), \
             patch.object(controller, "submit", side_effect=AssertionError), \
             patch.object(controller.subprocess, "Popen", side_effect=AssertionError):
            code, result = controller.measure()
        self.assertEqual(code, 75)
        self.assertEqual(result["state"], "deferred")

    def test_success_requires_matching_worker_artifact_and_browser_cleanup(self):
        browser, frames = controller.receive(Reader())
        nonce = "a" * 32
        rows = [{"index": i, **{k: row[k] for k in ("bytes", "sha256", "remote_render_ms")}}
                for i, row in enumerate(frames)]
        report = {"frames": rows, "run": nonce, "browser": browser,
                  "grid_after": {"running": False, "active_sessions": 0}}

        def receipt(changes, route="phantom_ssh"):
            raw = json.dumps({**report, **changes}).encode()
            file = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                    "base64": base64.b64encode(raw).decode("ascii")}
            return {"ssh_route": route, "exit_code": 0, "artifacts": {probe.REPORT: file}}

        self.assertEqual(controller.check_report(receipt({}), nonce, browser, frames), report["grid_after"])
        for value in (receipt({"frames": list(reversed(rows))}), receipt({"run": "b" * 32}),
                      receipt({"grid_after": {"running": False, "active_sessions": 1}}),
                      receipt({}, "ssh_alias")):
            with self.subTest(fields=list(value)), self.assertRaises(ValueError):
                controller.check_report(value, nonce, browser, frames)

    def test_frame_and_runtime_names_are_bounded(self):
        with self.assertRaises(ValueError):
            controller.event(io.BytesIO(b"X" * (probe.MAX_LINE + 1)), "frame")
        for invalid in ("", "../bad", "A" * 32):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                probe.socket_name(invalid)


if __name__ == "__main__":
    unittest.main()
