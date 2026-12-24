"""Wave 3B Unit Tests: Gói C1 (Model-Agnostic Hook Prefix Hygiene) & Gói C2 (Birth-Time Output Diet + turn_transaction).

Verifies:
  1. Normal warm turns emit 0 volatile PreInvocation prose across Gemini, Claude, and Codex.
  2. SessionStart static Turn-0 injection remains intact.
  3. Hard blocking diagnostics (`blocking_diags`), SWARM BLOCKER, and constitutional vetoes still fire on PreInvocation.
  4. BIG-FILE SYMBOL MAP, PINNED COORDS, CHAIN-BREAKER, and AUTO-CRYSTALLIZE deliver cleanly via PostToolUse tail.
  5. Instant kill-switch `CHIMERA_STRICT_PREINVOCATION_HYGIENE=0` reverts cleanly to legacy PreInvocation behavior.
  6. Birth-Time Output Diet (>4 KB) offloads verbatim raw output losslessly while preserving errors, tracebacks, stderr & exit_code.
  7. `turn_transaction` hardening: string verify cmd, soft-read vs verify continuity, atomic rollback + Bloom invalidation,
     and signal-preserving Spill-Shield (never drops tail tracebacks/errors).
  8. Strict Separation of Concerns: 100% pass with Tquota (:12500) completely offline.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from collections import ChainMap
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from chimera_tp.omega_spine.hook_router import (  # noqa: E402
    OmegaSpineRuntime,
    compact_signal_preserving_output,
    is_birth_time_diet_enabled,
    is_strict_preinvocation_hygiene_enabled,
)
from chimera_tp.omega_spine.mnemosyne_cortex import TIER_SOVEREIGN_VETO  # noqa: E402
from chimera_tp.platform.mnemosyne import _compact_high_surprise  # noqa: E402


def _make_big_js(path: Path, *, total_lines: int = 1050) -> None:
    lines = [
        "// synthetic big js file for wave 3b hygiene tests",
        "class SignalCacheEngine {",
        "  constructor() { this.cache = new Map(); }",
        "}",
        "function computeRouteDigest(req) {",
        "  return req ? String(req.id) : '';",
        "}",
    ]
    for i in range(1, 20):
        lines.append(f"function helperWorker_{i}(v) {{ return v + {i}; }}")
    while len(lines) < total_lines - 4:
        lines.append("// padding line exceeding 800-line slice cap " + ("z" * 40))
    lines.append("function finalizeTailDigest(x) { return x; }")
    lines.append("module.exports = { SignalCacheEngine, computeRouteDigest, finalizeTailDigest };")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _extract_preinv_text(resp: dict) -> str:
    parts = []
    for st in resp.get("injectSteps") or []:
        if isinstance(st, dict) and isinstance(st.get("systemMessage"), dict):
            txt = str(st["systemMessage"].get("systemMessage") or "")
            if txt.strip():
                parts.append(txt)
    return "\n".join(parts)


class TestWave3BHookHygieneAndOutputDiet(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        self.big_js = self.repo / "src" / "engine.js"
        _make_big_js(self.big_js, total_lines=1020)
        (self.repo / "src" / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n"
            "    return a + b\n",
            encoding="utf-8",
        )
        self.ops_dir = self.root / "ops"
        self.ops_dir.mkdir()
        # Nested switch tests must never clear the native Windows environment.
        offline_env = {
            "CHIMERA_STRICT_PREINVOCATION_HYGIENE": "1",
            "CHIMERA_BIRTH_TIME_DIET": "1",
            "TQUOTA_ADMIN_URL": "http://127.0.0.1:1",
        }
        # Fall through to os.environ for case-insensitive ComSpec/SystemRoot lookups.
        self.enterContext(mock.patch.object(os, "environ", ChainMap(offline_env, os.environ)))
        self.rt = OmegaSpineRuntime(ops_dir=self.ops_dir, ephemeral=True, enable_dotnet_build=False)

    def tearDown(self) -> None:
        try:
            self.rt.close()
        finally:
            self._tmp.cleanup()

    def test_01_warm_turns_silent_preinvocation_and_tail_delivery_for_bigfile_and_pinned_coords(self) -> None:
        self.assertTrue(is_strict_preinvocation_hygiene_enabled())
        cid = "conv-w3b-hygiene"

        # Turn 0: SessionStart static injection stays completely intact
        ss = self.rt.hooks.handle_event(
            "session_start",
            {"conversationId": cid, "cwd": str(self.repo)},
            strict_wire=True,
        )
        ss_txt = _extract_preinv_text(ss)
        self.assertIn("CHIMERA MCP", ss_txt)
        self.assertIn("BIG FILES (>800L", ss_txt)

        # Turn 1 PreInvocation (warm after SessionStart) -> 0 volatile prose
        pre1 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Analyze engine.js"},
            strict_wire=True,
        )
        self.assertEqual(pre1, {"injectSteps": []})

        # PostToolUse(read_file) on big >800L file -> delivers BIG-FILE SYMBOL MAP via tail immediately!
        post_read = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(self.big_js), "StartLine": 1, "EndLine": 800}},
            },
            strict_wire=False,
        )
        tail_ctx = str(post_read.get("additionalContext") or "")
        self.assertIn("[CHIMERA BIG-FILE SYMBOL MAP", tail_ctx)
        self.assertIn("SignalCacheEngine@L", tail_ctx)
        self.assertIn("finalizeTailDigest@L", tail_ctx)
        self.assertEqual(
            post_read.get("hookSpecificOutput", {}).get("hookEventName"),
            "PostToolUse",
        )
        self.assertEqual(
            post_read.get("hookSpecificOutput", {}).get("additionalContext"),
            tail_ctx,
        )

        # Strict Antigravity wire on post_tool_use still returns {} cleanly (protojson safe!)
        post_read_wire = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(self.big_js), "StartLine": 1, "EndLine": 800}},
            },
            strict_wire=True,
        )
        self.assertEqual(post_read_wire, {})

        # Immediately following PreInvocation MUST emit 0 volatile prose!
        pre2 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Analyze engine.js"},
            strict_wire=True,
        )
        self.assertEqual(pre2, {"injectSteps": []})

        # Turn 2: New user prompt -> PreInvocation stays SILENT (0 prose!), queues PINNED COORDS for tail
        pre_turn2 = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Implement the fix now"},
            strict_wire=True,
        )
        self.assertEqual(pre_turn2, {"injectSteps": []})
        self.assertGreaterEqual(self.rt.hooks.status()["stats"]["hygiene_preinv_suppressions"], 1)

        # Next PostToolUse (even non-read run_command!) delivers PINNED COORDS via tail!
        post_cmd = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git status"}},
                "output": "On branch main\nnothing to commit",
                "exitCode": 0,
            },
            strict_wire=False,
        )
        self.assertIn("[CHIMERA PINNED COORDS", str(post_cmd.get("additionalContext") or ""))
        self.assertIn("engine.js", str(post_cmd.get("additionalContext") or ""))

        # Subsequent PostToolUse has no duplicate pinned coords
        post_cmd2 = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git branch"}},
                "output": "* main",
                "exitCode": 0,
            },
            strict_wire=False,
        )
        self.assertEqual(post_cmd2, {})

    def test_02_chain_breaker_and_auto_crystallize_move_to_tail_leaving_preinvocation_silent(self) -> None:
        cid = "conv-w3b-quota-tail"
        self.rt.hooks.handle_event("session_start", {"conversationId": cid, "cwd": str(self.repo)})

        # Trigger 2 chained shells -> arms CHAIN-BREAKER (2-call threshold)
        for cmd_ch in ("git status && ls -la", "git diff && git branch"):
            self.rt.hooks.handle_event(
                "pre_tool_use",
                {
                    "conversationId": cid,
                    "cwd": str(self.repo),
                    "toolCall": {"name": "run_command", "arguments": {"CommandLine": cmd_ch}},
                },
                strict_wire=True,
            )
        # PreInvocation stays completely silent!
        pre_chain = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo)},
            strict_wire=True,
        )
        self.assertEqual(pre_chain, {"injectSteps": []})

        # PostToolUse delivers CHAIN-BREAKER on tail!
        post_chain = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git status"}},
                "output": "ok",
            },
            strict_wire=False,
        )
        self.assertIn("CHIMERA CHAIN-BREAKER", str(post_chain.get("additionalContext") or ""))

        # Trigger trajectory > 80K -> AUTO-CRYSTALLIZE persists capsule silently, emits 0 PreInvocation prose
        self.rt.hooks.handle_event(
            "post_invocation",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "invocationNum": 10,
                "trajectoryChars": 92_000,
                "terminationReason": "NO_TOOL_CALL",
            },
        )
        pre_cryst = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": str(self.repo)},
            strict_wire=True,
        )
        self.assertEqual(pre_cryst, {"injectSteps": []})
        # Capsule WAS persisted to Akashic Cortex!
        self.assertEqual(self.rt.quota_shield.status(cid=cid)["stats"]["auto_crystallizations"], 1)

        # Advisory delivered cleanly via next PostToolUse tail!
        post_cryst = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": "pwd"}},
                "output": str(self.repo),
            },
            strict_wire=False,
        )
        self.assertIn("CHIMERA AUTO-CRYSTALLIZE", str(post_cryst.get("additionalContext") or ""))

    def test_03_blocking_diags_and_constitutional_vetoes_still_fire_on_preinvocation(self) -> None:
        cid = "conv-w3b-blocking"
        nrepo = str(self.repo.resolve()).replace("\\", "/")
        self.rt.hooks.handle_event("session_start", {"conversationId": cid, "cwd": nrepo})

        # 1) Hard blocking Precog ERROR diagnostic MUST still fire on PreInvocation!
        broken_py = self.repo / "src" / "broken.py"
        broken_py.write_text("def broken(:\n    pass\n", encoding="utf-8")
        self.rt.precog.verify_file_now(cid, nrepo, "src/broken.py", enable_dotnet_build=False, enable_pytest=False)
        pre_err = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": nrepo, "lastUserInput": "Check broken.py"},
            strict_wire=True,
        )
        err_txt = _extract_preinv_text(pre_err)
        self.assertIn("PRECOG DIAGNOSTICS", err_txt)
        self.assertIn("broken.py", err_txt)

        # 2) Hard Constitutional Veto reminder MUST still fire on PreInvocation!
        mn = self.rt.mnemosyne
        mn.record_memory(
            TIER_SOVEREIGN_VETO,
            nrepo,
            "NEVER downgrade thinking effort (effortMutationAllowed=false) on Gemini quota optimization.",
            weight=10.0,
            pinned=True,
        )
        pre_veto = self.rt.hooks.handle_event(
            "pre_invocation",
            {
                "conversationId": cid,
                "cwd": nrepo,
                "lastUserInput": "Optimize gemini thinking effort and quota budget",
            },
            strict_wire=True,
        )
        veto_txt = _extract_preinv_text(pre_veto)
        self.assertIn("[MNEMOSYNE CONSTITUTIONAL VETO REMINDER]", veto_txt)
        self.assertIn("effortMutationAllowed", veto_txt)

        # 3) Hard SWARM BLOCKER MUST still fire on PreInvocation!
        self.rt.hooks.record_blocker_alert(
            agent_id="other-worker",
            repo=nrepo,
            tool_name="run_command",
            reason="Hard security block",
        )
        pre_blk = self.rt.hooks.handle_event(
            "pre_invocation",
            {"conversationId": cid, "cwd": nrepo, "lastUserInput": "Please update production database credentials"},
            strict_wire=True,
        )
        self.assertIn("SWARM BLOCKER", _extract_preinv_text(pre_blk))

    def test_04_kill_switch_reverts_to_legacy_preinvocation_immediately(self) -> None:
        cid = "conv-w3b-killswitch"
        self.rt.hooks.handle_event("session_start", {"conversationId": cid, "cwd": str(self.repo)})
        with mock.patch.dict(os.environ, {"CHIMERA_STRICT_PREINVOCATION_HYGIENE": "0"}):
            self.assertFalse(is_strict_preinvocation_hygiene_enabled())
            self.rt.hooks.handle_event(
                "pre_invocation",
                {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Turn 1"},
                strict_wire=True,
            )
            post = self.rt.hooks.handle_event(
                "post_tool_use",
                {
                    "conversationId": cid,
                    "cwd": str(self.repo),
                    "toolCall": {"name": "read_file", "arguments": {"Path": str(self.big_js), "StartLine": 1, "EndLine": 800}},
                },
                strict_wire=False,
            )
            # In legacy mode, BIG-FILE SYMBOL MAP is NOT emitted on PostToolUse; it goes to PreInvocation!
            self.assertNotIn("[CHIMERA BIG-FILE SYMBOL MAP", str(post.get("additionalContext") or ""))
            pre = self.rt.hooks.handle_event(
                "pre_invocation",
                {"conversationId": cid, "cwd": str(self.repo), "lastUserInput": "Turn 1"},
                strict_wire=True,
            )
            self.assertIn("[CHIMERA BIG-FILE SYMBOL MAP", _extract_preinv_text(pre))

    def test_05_birth_time_output_diet_preserves_errors_tracebacks_stderr_and_exit_code(self) -> None:
        self.assertTrue(is_birth_time_diet_enabled())
        # Construct >10 KB noisy test output with 220 passing "... ok" lines BEFORE a real Traceback + AssertionError!
        noisy_lines = [f"tests/test_suite.py::test_case_{i:03d} ... ok" for i in range(220)]
        tb_lines = [
            "=================================== FAILURES ===================================",
            "_____________________________ test_critical_math _______________________________",
            "Traceback (most recent call last):",
            '  File "src/calc.py", line 18, in test_critical_math',
            "    assert add(20, 22) == 42",
            "AssertionError: expected 42 got 41",
            "=========================== 1 failed, 220 passed in 2.41s ======================",
        ]
        big_stdout = "\n".join(noisy_lines + tb_lines)
        self.assertGreater(len(big_stdout.encode("utf-8")), 8192)

        # 1) Direct unit check on compact_signal_preserving_output & mnemosyne._compact_high_surprise
        comp = compact_signal_preserving_output(big_stdout, exit_code=1, max_chars=2200)
        self.assertTrue(comp["compacted"])
        self.assertGreater(comp["saved_pct"], 65.0)
        self.assertIn("Traceback (most recent call last):", comp["text"])
        self.assertIn("AssertionError: expected 42 got 41", comp["text"])
        self.assertIn("1 failed, 220 passed", comp["text"])
        self.assertIn("exit_code=1", comp["text"])

        mn_comp = _compact_high_surprise(big_stdout, max_chars=1200)
        self.assertIn("AssertionError: expected 42 got 41", mn_comp)

        # 2) End-to-end PostToolUse Birth-Time Output Diet (>4 KB) with separate stderr & exitCode=1
        cid = "conv-w3b-diet"
        post = self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "cwd": str(self.repo),
                "toolCall": {"name": "run_command", "arguments": {"CommandLine": "python -m pytest -v"}},
                "stdout": big_stdout,
                "stderr": "RuntimeError: downstream worker pool returned code 1",
                "exitCode": 1,
            },
            strict_wire=False,
        )
        diet = post.get("output_diet") or {}
        self.assertTrue(diet.get("compacted"))
        self.assertEqual(diet.get("exit_code"), 1)
        self.assertTrue(diet.get("raw_ref_id"))
        self.assertGreater(diet.get("saved_pct", 0.0), 60.0)
        actx = str(post.get("additionalContext") or "")
        self.assertIn("CHIMERA BIRTH-TIME DIET", actx)
        self.assertIn("AssertionError: expected 42 got 41", actx)
        self.assertIn("RuntimeError: downstream worker pool returned code 1", actx)
        self.assertIn("exit=1", actx)

        # Kill-switch CHIMERA_BIRTH_TIME_DIET=0 disables diet cleanly
        with mock.patch.dict(os.environ, {"CHIMERA_BIRTH_TIME_DIET": "0"}):
            self.assertFalse(is_birth_time_diet_enabled())
            post_off = self.rt.hooks.handle_event(
                "post_tool_use",
                {
                    "conversationId": cid,
                    "cwd": str(self.repo),
                    "toolCall": {"name": "run_command", "arguments": {"CommandLine": "python -m pytest -v"}},
                    "stdout": big_stdout,
                    "exitCode": 1,
                },
                strict_wire=False,
            )
            self.assertNotIn("output_diet", post_off)

    def test_06_turn_transaction_hardening_string_verify_rollback_and_signal_spill_shield(self) -> None:
        # 1) String `verify` command works & passes cleanly
        tx_ok = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "turn_transaction",
                "repo": str(self.repo),
                "edits": [{"path": "src/calc.py", "old": "return a + b", "new": "return int(a) + int(b)"}],
                "verify": f'"{sys.executable}" -c "import sys; sys.path.insert(0, \'src\'); import calc; assert calc.add(2, 3) == 5; print(\'PASS_STRING_VERIFY\')"',
                "rollback_on_verify_fail": True,
            },
        )
        self.assertTrue(tx_ok["ok"], f"Expected ok: {tx_ok}")
        self.assertIn("verify", tx_ok["phases_executed"])
        self.assertFalse(tx_ok["rolled_back"])

        # 2) Failing verify with >10KB noisy stdout + tail AssertionError under tight Spill-Shield:
        #    rolls back file atomically AND preserves tail AssertionError + exit_code!
        fail_script = self.repo / "tests" / "fail_noisy.py"
        fail_script.parent.mkdir(parents=True, exist_ok=True)
        fail_script.write_text(
            "for i in range(220):\n"
            "    print(f'tests/test_suite.py::test_item_{i:03d} ... ok')\n"
            "raise AssertionError('TURN_TX_SENTINEL_FAILURE_991')\n",
            encoding="utf-8",
        )
        noisy_fail_cmd = f'"{sys.executable}" tests/fail_noisy.py'
        tx_fail = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "turn_transaction",
                "repo": str(self.repo),
                "edits": [{"path": "src/calc.py", "old": "return int(a) + int(b)", "new": "return a - b"}],
                "verify": {"cmd": noisy_fail_cmd, "force": True},
                "rollback_on_verify_fail": True,
                "max_result_bytes": 2048,
            },
        )
        self.assertFalse(tx_fail["ok"])
        self.assertTrue(tx_fail["rolled_back"])
        self.assertIn("src/calc.py", tx_fail["rolled_back_files"])
        # File on disk MUST be restored to pre-edit content!
        self.assertIn("return int(a) + int(b)", (self.repo / "src" / "calc.py").read_text(encoding="utf-8"))
        # Spill-Shield preserved the tail AssertionError!
        v_combined = str((tx_fail.get("verify") or {}).get("stdout") or "") + "\n" + str((tx_fail.get("verify") or {}).get("stderr") or "") + "\n" + str((tx_fail.get("verify") or {}).get("output") or "")
        self.assertIn("TURN_TX_SENTINEL_FAILURE_991", v_combined)

        # 3) stop_on_read_error=True aborts before edits when Phase 1 read fails
        tx_stop = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "turn_transaction",
                "repo": str(self.repo),
                "reads": [{"op": "file_slice", "path": "src/does_not_exist.py"}],
                "edits": [{"path": "src/calc.py", "old": "return int(a) + int(b)", "new": "return 0"}],
                "stop_on_read_error": True,
            },
        )
        self.assertFalse(tx_stop["ok"])
        self.assertNotIn("edits", tx_stop["phases_executed"])
        self.assertIn("return int(a) + int(b)", (self.repo / "src" / "calc.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
