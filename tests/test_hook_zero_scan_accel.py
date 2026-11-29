"""Unit tests for the 4-part Zero-Scan Hook Acceleration Engine in HookRouter & installer."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from chimera_tp.omega_spine.hook_router import (  # noqa: E402
    ANTIGRAVITY_PROTOJSON_FIELDS,
    OmegaSpineRuntime,
    _parse_readonly_search_cmd,
)
import install_omega_spine_clients as installer  # noqa: E402


def _make_big_js(path: Path, *, total_lines: int = 1050) -> None:
    lines = ["// synthetic big js module for zero-scan hook tests"]
    lines.append("class GeminiSideQueryDedupeCache {")
    lines.append("  constructor() { this.map = new Map(); }")
    lines.append("}")
    lines.append("function evaluateGeminiRetryPolicy(ctx) {")
    lines.append("  return ctx && ctx.derived === 'derived-g4-test';")
    lines.append("}")
    for i in range(1, 25):
        lines.append(f"function helperBlock_{i}(x) {{ return x + {i}; }}")
    while len(lines) < total_lines - 5:
        lines.append("// filler line to exceed 800-line read_file cap and 40KiB threshold " + ("x" * 35))
    lines.append("function prismSideQueryDedupe(req) { return req; }")
    lines.append("module.exports = { GeminiSideQueryDedupeCache, evaluateGeminiRetryPolicy, prismSideQueryDedupe };")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestHookZeroScanAccel(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "demo_repo"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()
        self.src = self.repo / "local-relay" / "src"
        self.big_a = self.src / "gemini-prism.js"
        self.big_b = self.src / "gemini-context-optimizer.js"
        _make_big_js(self.big_a, total_lines=1050)
        _make_big_js(self.big_b, total_lines=1150)

        self.ops_dir = self.root / "ops"
        self.ops_dir.mkdir()
        self.rt = OmegaSpineRuntime(ops_dir=self.ops_dir, ephemeral=True, enable_dotnet_build=False)

    def tearDown(self) -> None:
        try:
            self.rt.close()
        finally:
            self._tmp.cleanup()

    def test_01_session_start_injects_inline_mcp_sig_and_big_file_radar(self) -> None:
        res = self.rt.hooks.handle_event(
            "session_start",
            {"conversationId": "conv-ss-1", "cwd": str(self.repo)},
            strict_wire=True,
        )
        self.assertTrue(set(res.keys()) <= ANTIGRAVITY_PROTOJSON_FIELDS["session_start"])
        msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("CHIMERA MCP (call_mcp_tool ServerName='chimera', NO schema read)", msg)
        self.assertIn("chimera_surgical_bundle", msg)
        self.assertIn("BIG FILES (>800L", msg)
        self.assertIn("gemini-context-optimizer.js", msg)
        self.assertIn("gemini-prism.js", msg)

    def test_02_pre_tool_use_hijacks_select_string_with_quoted_regex_pipe_and_falls_back_safely(self) -> None:
        # Exact screenshot-style PowerShell Select-String with quoted regex alternation `|`
        sub = self.repo / "local-relay"
        cmd_ps = (
            "$ErrorActionPreference = 'Stop'; "
            f"Set-Location '{sub}'; "
            "Select-String -Path src\\*.js -Pattern 'class GeminiSideQueryDedupeCache|derived-g4-|prismSideQueryDedupe'"
        )
        res_raw = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "conv-ss-2",
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": cmd_ps}},
            },
            strict_wire=False,
        )
        self.assertEqual(res_raw["decision"], "allow")
        self.assertTrue(res_raw.get("inram_search_hijacked"))
        self.assertGreaterEqual(res_raw.get("total_matches", 0), 6)
        self.assertIn("GeminiSideQueryDedupeCache", res_raw.get("search_output", ""))
        self.assertIn("prismSideQueryDedupe", res_raw.get("search_output", ""))
        self.assertIn("overwrite", res_raw)
        self.assertIn("CommandLine", res_raw["overwrite"])

        # Strict Antigravity wire must contain ONLY allowed protojson fields
        res_wire = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "conv-ss-2",
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": cmd_ps}},
            },
            strict_wire=True,
        )
        self.assertTrue(set(res_wire.keys()) <= ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"])
        self.assertEqual(res_wire["decision"], "allow")
        self.assertIn("CommandLine", res_wire.get("overwrite") or {})

        # Multi-file comma-separated Select-String (2nd screenshot command!)
        cmd_multi = (
            f"Set-Location '{sub}'\n"
            "Select-String -Path src\\gemini-context-optimizer.js, src\\gemini-prism.js -Pattern 'function evaluateGemini'"
        )
        res_multi = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "conv-ss-2",
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": cmd_multi}},
            },
            strict_wire=False,
        )
        self.assertTrue(res_multi.get("inram_search_hijacked"))
        self.assertEqual(res_multi.get("files_scanned"), 2)
        self.assertEqual(res_multi.get("total_matches"), 2)

        # Safety gate: unquoted pipe, redirection, or unsupported -Context flag MUST fall back cleanly
        for unsafe_cmd in (
            f"Set-Location '{sub}'; Select-String -Path src\\*.js -Pattern 'foo' | Out-File out.txt",
            f"Set-Location '{sub}'; Select-String -Path src\\*.js -Pattern 'foo' > out.txt",
            f"Set-Location '{sub}'; Select-String -Path src\\*.js -Pattern 'foo' -Context 2",
        ):
            self.assertIsNone(_parse_readonly_search_cmd(unsafe_cmd, str(self.repo)))

    def test_03_post_read_big_file_injects_symbol_map_once_and_pins_coords_next_turn(self) -> None:
        cid = "conv-ss-3"
        # Turn 1 start
        self.rt.hooks.handle_event(
            "session_start",
            {"conversationId": cid, "cwd": str(self.repo)},
            strict_wire=True,
        )
        pre1 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Phan tich 4 loi quota"},
            strict_wire=True,
        )
        self.assertTrue(set(pre1.keys()) <= ANTIGRAVITY_PROTOJSON_FIELDS["pre_invocation"])

        # Agent reads big JS file (truncated at 800L)
        post = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(self.big_a), "StartLine": 1, "EndLine": 800}},
            },
            strict_wire=True,
        )
        self.assertEqual(post, {})

        # Immediately following PreInvocation receives ONE-SHOT Big-File Symbol Map
        pre2 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Phan tich 4 loi quota"},
            strict_wire=True,
        )
        steps2 = pre2.get("injectSteps") or []
        self.assertEqual(len(steps2), 1)
        msg2 = steps2[0]["systemMessage"]["systemMessage"]
        self.assertIn("[CHIMERA BIG-FILE SYMBOL MAP", msg2)
        self.assertIn("GeminiSideQueryDedupeCache@L", msg2)
        self.assertIn("prismSideQueryDedupe@L", msg2)

        # Next PreInvocation in the SAME turn must inject 0 LLM tokens (zero KV-cache drift!)
        pre3 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Phan tich 4 loi quota"},
            strict_wire=True,
        )
        for st in pre3.get("injectSteps") or []:
            self.assertEqual(st.get("systemMessage", {}).get("systemMessage", ""), "")

        # Turn 2: User sends approval ("Dong y trien khai") -> Pinned Coords injected ONCE!
        pre_turn2 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Dong y cho trien khai toan dien"},
            strict_wire=True,
        )
        steps_t2 = pre_turn2.get("injectSteps") or []
        self.assertEqual(len(steps_t2), 1)
        msg_t2 = steps_t2[0]["systemMessage"]["systemMessage"]
        self.assertIn("[CHIMERA PINNED COORDS", msg_t2)
        self.assertIn("gemini-prism.js", msg_t2)

        # Subsequent step in Turn 2 stays silent
        pre_turn2_step2 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Dong y cho trien khai toan dien"},
            strict_wire=True,
        )
        for st in pre_turn2_step2.get("injectSteps") or []:
            self.assertEqual(st.get("systemMessage", {}).get("systemMessage", ""), "")

    def test_04_installer_dedupes_plugin_mcp_and_writes_inline_signatures(self) -> None:
        fake_home = self.root / "fake_home"
        t3_prof = fake_home / ".t3" / "userdata" / "providers" / "antigravity" / "abc123profile"
        (fake_home / ".gemini" / "config").mkdir(parents=True)
        (t3_prof / "config").mkdir(parents=True)
        (t3_prof / "antigravity-acp").mkdir(parents=True)
        (fake_home / ".gemini" / "GEMINI.md").write_text("# User Rules\n", encoding="utf-8")

        fake_hook = self.root / ("chimera-hook.exe" if sys.platform == "win32" else "chimera-hook")
        fake_hook.write_bytes(b"stub-hook-binary")

        res = installer.run_installer(
            mode="install",
            home_dir=fake_home,
            repo_root=REPO_ROOT,
            hook_bin_override=str(fake_hook),
        )
        self.assertTrue(res["ok"])

        # Global mcp_config registers `chimera`; plugin mcp_config is empty to prevent duplicate mount
        global_mcp = json.loads((t3_prof / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        plugin_mcp = json.loads(
            (t3_prof / "config" / "plugins" / "chimera-cortex" / "mcp_config.json").read_text(encoding="utf-8")
        )
        self.assertIn("chimera", global_mcp["mcpServers"])
        self.assertEqual(plugin_mcp, {"mcpServers": {}})

        # Inline signatures present in BOTH plugin AGENTS.md and GEMINI.md
        plugin_agents = (
            t3_prof / "config" / "plugins" / "chimera-cortex" / "rules" / "AGENTS.md"
        ).read_text(encoding="utf-8")
        gemini_md = (fake_home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
        self.assertIn("Zero-Lookup Inline", plugin_agents)
        self.assertIn("call_mcp_tool(ServerName=\"chimera\"", plugin_agents)
        self.assertIn("call_mcp_tool(ServerName=\"chimera\"", gemini_md)


if __name__ == "__main__":
    unittest.main()
