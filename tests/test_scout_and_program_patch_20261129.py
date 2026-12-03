import tempfile
import unittest
from pathlib import Path

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.streamable_mcp import build_surgical_scout_packet


class TestScoutAndProgramPatch20261129(unittest.TestCase):
    def test_program_as_patch_regex_sub_and_py_transform_preserve_crlf(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_prog_crlf_") as td:
            repo = Path(td)
            js_file = repo / "admin-ui.js"
            original = (
                "function renderHub() {\r\n"
                "  const gap = 12;\r\n"
                "  const pad = 16;\r\n"
                "  return gap + pad;\r\n"
                "}\r\n"
            )
            js_file.write_bytes(original.encode("utf-8"))
            rt = OmegaSpineRuntime()

            # 1) regex_sub with multiline $ and \n on CRLF file
            r1 = rt.mcp._tool_atomic_patch(
                {
                    "repo": str(repo),
                    "edits": [
                        {
                            "path": "admin-ui.js",
                            "regex_sub": {
                                "pattern": r"const gap = 12;\n  const pad = 16;",
                                "repl": "const gap = 8;\n  const pad = 10;",
                                "flags": "m",
                            },
                        }
                    ],
                    "auto_verify": False,
                }
            )
            self.assertTrue(r1["ok"], r1)
            b1 = js_file.read_bytes()
            self.assertIn(b"const gap = 8;\r\n  const pad = 10;\r\n", b1)
            self.assertEqual(b1.count(b"\n"), b1.count(b"\r\n"))

            # 2) py_transform using standard \n strings on CRLF file
            r2 = rt.mcp._tool_atomic_patch(
                {
                    "repo": str(repo),
                    "edits": [
                        {
                            "path": "admin-ui.js",
                            "py_transform": 'out = src.replace("const gap = 8;\\n  const pad = 10;", "const gap = 6;\\n  const pad = 8;")',
                        }
                    ],
                    "auto_verify": False,
                }
            )
            self.assertTrue(r2["ok"], r2)
            b2 = js_file.read_bytes()
            self.assertIn(b"const gap = 6;\r\n  const pad = 8;\r\n", b2)
            self.assertEqual(b2.count(b"\n"), b2.count(b"\r\n"))

            # 3) line_ops on CRLF file
            r3 = rt.mcp._tool_atomic_patch(
                {
                    "repo": str(repo),
                    "edits": [
                        {
                            "path": "admin-ui.js",
                            "line_ops": [{"op": "replace", "start_line": 4, "end_line": 4, "text": "  return gap * 2 + pad;"}],
                        }
                    ],
                    "auto_verify": False,
                }
            )
            self.assertTrue(r3["ok"], r3)
            b3 = js_file.read_bytes()
            self.assertIn(b"  return gap * 2 + pad;\r\n", b3)
            self.assertEqual(b3.count(b"\n"), b3.count(b"\r\n"))

    def test_build_surgical_scout_packet_flags_monoliths_maps_lines_and_tests(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_scout_") as td:
            repo = Path(td)
            (repo / "src").mkdir()
            (repo / "test").mkdir()
            # Build a 1,600-line CRLF monolith containing hubRoutingPanel
            lines = [f"// line {i}" for i in range(1, 1601)]
            lines[499] = "function toggleHubRoutingPanel() { return 'hubRoutingPanel'; }"
            (repo / "src" / "admin-ui.js").write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
            (repo / "test" / "admin-ui.test.js").write_text("test('admin-ui', () => {});\n", encoding="utf-8")

            res = build_surgical_scout_packet(
                repo,
                "Fix compact layout in admin-ui.js around `toggleHubRoutingPanel`",
                max_chars=3000,
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["google_tokens_used"], 0)
            self.assertIn("src/admin-ui.js", res["files_matched"])
            self.assertIn("src/admin-ui.js", res["monolith_files"])
            self.assertIn("test/admin-ui.test.js", res["test_files"])
            self.assertIn("@L500:", res["packet"])
            self.assertIn("Program-as-Patch", res["packet"])
            self.assertIn("CRLF", res["packet"])


if __name__ == "__main__":
    unittest.main()
