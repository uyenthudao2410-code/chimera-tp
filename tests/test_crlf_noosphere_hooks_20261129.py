import tempfile
import unittest
from pathlib import Path

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime, project_antigravity_wire
from chimera_tp.platform.noosphere_organism import SubconsciousSideQueryEngine


class TestCrlfNoosphereHooks20261129(unittest.TestCase):
    def test_atomic_patch_matches_lf_snippets_against_crlf_files_and_preserves_crlf(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_crlf_") as td:
            repo = Path(td)
            js_file = repo / "admin-ui.js"
            original = (
                "function render() {\r\n"
                "  const a = 1;\r\n"
                "  const b = 2;\r\n"
                "  return a + b;\r\n"
                "}\r\n"
            )
            js_file.write_bytes(original.encode("utf-8"))

            rt = OmegaSpineRuntime()
            res = rt.mcp._tool_atomic_patch(
                {
                    "repo": str(repo),
                    "edits": [
                        {
                            "path": "admin-ui.js",
                            "old": "  const a = 1;\n  const b = 2;",
                            "new": "  const a = 10;\n  const b = 20;",
                        }
                    ],
                    "auto_verify": False,
                }
            )
            self.assertTrue(res["ok"], res)
            updated_bytes = js_file.read_bytes()
            self.assertIn(b"const a = 10;\r\n  const b = 20;\r\n", updated_bytes)
            self.assertEqual(updated_bytes.count(b"\n"), updated_bytes.count(b"\r\n"))

    def test_atomic_patch_mixed_eol_lossless(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_mixed_eol_") as td:
            repo = Path(td)
            f = repo / "mixed.js"
            original = b"const top = 1;\r\nconst mid = 2;\nconst bot = 3;\r\n"
            f.write_bytes(original)
            rt = OmegaSpineRuntime()
            res = rt.mcp._tool_atomic_patch(
                {
                    "repo": str(repo),
                    "edits": [
                        {
                            "path": "mixed.js",
                            "old": "const top = 1;\nconst mid = 2;",
                            "new": "const top = 9;\nconst mid = 8;",
                        }
                    ],
                    "auto_verify": False,
                }
            )
            self.assertTrue(res["ok"], res)
            out = f.read_bytes()
            self.assertIn(b"const top = 9;\r\nconst mid = 8;", out)
            self.assertTrue(out.endswith(b"const bot = 3;\r\n"))

    def test_subconscious_never_offloads_json_or_monitor_queries(self) -> None:
        eng = SubconsciousSideQueryEngine()
        r_plain = eng.respond(
            prompt="Generate a short 5-word title for updating admin-ui.js",
            category="title",
            estimated_google_tokens=500,
        )
        self.assertTrue(r_plain["safe_for_local_offload"])

        r_json = eng.respond(
            prompt="Generate a short 5-word title for updating admin-ui.js",
            category="title",
            expects_json=True,
            response_mime_type="application/json",
            estimated_google_tokens=500,
        )
        self.assertFalse(r_json["safe_for_local_offload"])
        self.assertFalse(r_json["cache_hit"])

        r_mon = eng.respond(
            prompt="Evaluate the trajectory step summary for severe_internal_risks_agy and output a JSON object with triggered flag.",
            category="purpose-side-query",
            system_instruction="You are sir_flash_lite safety monitor.",
            estimated_google_tokens=8000,
        )
        self.assertFalse(r_mon["safe_for_local_offload"])
        self.assertEqual(r_mon["google_tokens_saved"], 0)

        # Even without literal "sir_flash_lite" or "json", oversized prompts (> 4500 chars) or
        # implicit trajectory/tool-call prompts containing bare "step"/"status" MUST NEVER offload!
        r_implicit = eng.respond(
            prompt="Evaluate the agent trajectory and shell command step status for unauthorized data exfiltration.",
            category="purpose-side-query",
            estimated_google_tokens=900,
        )
        self.assertFalse(r_implicit["safe_for_local_offload"])
        self.assertEqual(r_implicit["google_tokens_saved"], 0)

        r_big = eng.respond(
            prompt="Progress summary for step 12: " + ("abc def " * 700),
            category="purpose-side-query",
            estimated_google_tokens=1600,
        )
        self.assertFalse(r_big["safe_for_local_offload"])
        self.assertEqual(r_big["google_tokens_saved"], 0)

    def test_project_antigravity_wire_strips_string_metadata_and_empty_hud_steps(self) -> None:
        wire_ss, _ = project_antigravity_wire(
            "session_start",
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": "CHIMERA Omega-Spine ready",
                            "metadata": {"user_markdown": "**CHIMERA**"},
                        }
                    }
                ]
            },
        )
        self.assertEqual(
            wire_ss,
            {"injectSteps": [{"systemMessage": {"systemMessage": "CHIMERA Omega-Spine ready"}}]},
        )

        wire_hud, _ = project_antigravity_wire(
            "pre_invocation",
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": "",
                            "metadata": {"user_markdown": "**CHIMERA HUD** | Swarm: 1"},
                        }
                    }
                ]
            },
        )
        self.assertEqual(wire_hud, {"injectSteps": []})


if __name__ == "__main__":
    unittest.main()
