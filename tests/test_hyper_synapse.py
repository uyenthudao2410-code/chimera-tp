"""Comprehensive test suite for CHIMERA PROJECT HYPER-SYNAPSE."""

from __future__ import annotations

import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.hyper_synapse import HyperSynapseEngine, compute_thermal_posture
from chimera_tp.omega_spine.mnemosyne_cortex import TIER_PROVEN_DEAD_END, TIER_SOVEREIGN_VETO
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS


class _MockServer:
    def __init__(self, handler_cls: type[http.server.BaseHTTPRequestHandler]) -> None:
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=2.0)


class TestHyperSynapse(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        (self.repo / "calc.py").write_text(
            "def add_numbers(a: int, b: int) -> int:\n    return a + b\n",
            encoding="utf-8",
        )
        (self.repo / "test_calc.py").write_text(
            "import unittest\nfrom calc import add_numbers\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add_numbers(2, 3), 5)\n\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n",
            encoding="utf-8",
        )
        self.ops_dir = Path(self.tmp.name) / "ops"
        self.ops_dir.mkdir()
        self.rt = OmegaSpineRuntime(ops_dir=self.ops_dir, ephemeral=True, enable_dotnet_build=False)

    def tearDown(self) -> None:
        self.rt.close()
        self.tmp.cleanup()

    def test_mcp_keeps_exact_six_eager_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        hive = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_hive_cortex")
        actions = set(hive["inputSchema"]["properties"]["action"]["enum"])
        for act in ("run_pipeline", "codex_scout", "codex_fix", "synapse_status"):
            self.assertIn(act, actions)

    def test_code_mode_pipeline_collapses_turns_and_verifies(self) -> None:
        res = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "run_pipeline",
                "repo": str(self.repo),
                "steps": [
                    {"op": "outline", "path": "calc.py"},
                    {"op": "surgical_bundle", "symbol": "add_numbers"},
                    {
                        "op": "atomic_patch",
                        "edits": [
                            {
                                "path": "calc.py",
                                "old": "return a + b",
                                "new": "return int(a) + int(b)",
                            }
                        ],
                    },
                    {
                        "op": "verify",
                        "cmd": f'"{sys.executable}" -m unittest test_calc.py',
                    },
                ],
                "on_fail": "rollback",
            },
        )
        self.assertTrue(res["ok"], msg=str(res))
        self.assertEqual(res["steps_executed"], 4)
        self.assertEqual(res["turns_saved_est"], 3)
        self.assertFalse(res["rolled_back"])
        self.assertIn("int(a) + int(b)", (self.repo / "calc.py").read_text(encoding="utf-8"))

    def test_code_mode_pipeline_auto_rollbacks_on_failed_verify(self) -> None:
        orig_text = (self.repo / "calc.py").read_text(encoding="utf-8")
        res = self.rt.hyper_synapse.run_pipeline(
            self.repo,
            [
                {
                    "op": "atomic_patch",
                    "edits": [
                        {
                            "path": "calc.py",
                            "old": "return a + b",
                            "new": "return a - b",
                        }
                    ],
                },
                {
                    "op": "verify",
                    "cmd": f'"{sys.executable}" -m unittest test_calc.py',
                },
            ],
            on_fail="rollback",
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res["rolled_back"])
        self.assertEqual(res["failed_step"], 1)
        # Pre-patch bytes must be restored identically!
        self.assertEqual((self.repo / "calc.py").read_text(encoding="utf-8"), orig_text)
        self.assertEqual(self.rt.hyper_synapse.status()["stats"]["auto_rollbacks"], 1)

    def test_codex_hand_injects_mnemosyne_vetoes_and_uses_zero_google_tokens(self) -> None:
        mn = self.rt.mnemosyne
        self.assertIsNotNone(mn)
        mn.record_memory(
            TIER_SOVEREIGN_VETO,
            str(self.repo),
            "NEVER edit GEMINI.md or lower xhigh effort.",
            rationale="Operator invariant",
        )
        mn.record_memory(
            TIER_PROVEN_DEAD_END,
            str(self.repo),
            "Do not use subtraction inside add_numbers.",
            rationale="Breaks unit test",
        )

        captured: list[dict] = []

        class _CodexHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured.append(body)
                out = {
                    "output_text": "Scout finding: calc.py:L1 defines add_numbers(a, b); GEMINI.md untouched.",
                    "usage": {"input_tokens": 120, "output_tokens": 24},
                }
                raw = json.dumps(out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _MockServer(_CodexHandler)
        try:
            res = self.rt.mcp.call_tool(
                "chimera_hive_cortex",
                {
                    "action": "codex_scout",
                    "repo": str(self.repo),
                    "task": "Summarize add_numbers signature and safety rules.",
                    "files": ["calc.py"],
                    "symbols": ["add_numbers"],
                    "relay_url": srv.url,
                    "target_model": "gpt-6-luna",
                },
            )
        finally:
            srv.close()

        self.assertTrue(res["ok"])
        self.assertTrue(res["remote_codex_ok"])
        self.assertFalse(res["fallback_local"])
        self.assertEqual(res["google_tokens_used"], 0)
        self.assertGreaterEqual(res["vetoes_enforced"], 1)
        self.assertIn("calc.py:L1", res["answer"])
        self.assertEqual(len(captured), 1)
        sent_input = captured[0]["input"]
        self.assertIn("SOVEREIGN_VETO", sent_input)
        self.assertIn("NEVER edit GEMINI.md", sent_input)
        self.assertIn("add_numbers", sent_input)

    def test_codex_hand_fails_open_locally_when_relay_offline(self) -> None:
        res = self.rt.hyper_synapse.codex_hand(
            self.repo,
            "Inspect add_numbers",
            mode="scout",
            files=["calc.py"],
            symbols=["add_numbers"],
            relay_url="http://127.0.0.1:1",
            timeout_s=1.0,
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["remote_codex_ok"])
        self.assertTrue(res["fallback_local"])
        self.assertEqual(res["google_tokens_used"], 0)
        self.assertIn("LOCAL_FACTSHEET_FALLBACK", res["answer"])
        self.assertIn("add_numbers", res["answer"])

    def test_quota_thermal_governor_thresholds_and_live_mock_admin(self) -> None:
        self.assertEqual(compute_thermal_posture(12.0)["posture"], "GREEN")
        self.assertEqual(compute_thermal_posture(12.0)["recommended_cryogenic_ceiling"], 165_000)
        self.assertEqual(compute_thermal_posture(52.0)["posture"], "AMBER")
        self.assertEqual(compute_thermal_posture(52.0)["recommended_cryogenic_ceiling"], 110_000)
        self.assertEqual(compute_thermal_posture(84.0)["posture"], "RED")
        self.assertEqual(compute_thermal_posture(84.0)["recommended_cryogenic_ceiling"], 85_000)

        class _AdminHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                payload = {
                    "accounts": [
                        {"provider": "antigravity", "enabled": True, "quota": {"shortPercent": 46, "weeklyPercent": 12}},
                        {"provider": "chatgpt", "enabled": True, "quota": {"shortPercent": 5, "weeklyPercent": 9}},
                        {"provider": "chatgpt", "enabled": True, "quota": {"shortPercent": 0, "weeklyPercent": 2}},
                        {"provider": "chatgpt", "enabled": False, "quota": {"shortPercent": 0, "weeklyPercent": 0}},
                    ],
                    "geminiContext": {
                        "warmPrefixHits": 11,
                        "cryogenicEpochs": 2,
                        "cryogenicSavedTokens": 120000,
                        "dedupedBoilerplateChars": 4800,
                        "freshToolSieveOffloads": 3,
                        "singleFamilyDriftCount": 0,
                        "eagleSpeculate": {"speculateBatchesSent": 4},
                    },
                }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _MockServer(_AdminHandler)
        try:
            st = self.rt.mcp.call_tool(
                "chimera_hive_cortex",
                {"action": "synapse_status", "tquota_admin_url": srv.url},
            )
        finally:
            srv.close()

        self.assertTrue(st["ok"])
        self.assertTrue(st["tquota_reachable"])
        self.assertEqual(st["posture"], "AMBER")
        self.assertEqual(st["recommended_cryogenic_ceiling"], 110_000)
        self.assertEqual(st["google_active_accounts"], 1)
        self.assertEqual(st["idle_codex_accounts"], 2)
        self.assertTrue(st["offload_codex_hands"])
        self.assertEqual(st["gemini_context"]["eagleSpeculateBatches"], 4)

    def test_singularity_speculative_cache_fast_path_and_patch_invalidation(self) -> None:
        # 1. Pre-warm calc.py and add_numbers into speculative_cache via EAGLE ingest_speculation
        warm = self.rt.ingest_speculation(str(self.repo), paths=["calc.py"], symbols=["add_numbers"], sync=True)
        self.assertTrue(warm["ok"])
        self.assertEqual(warm["warmed_files"], 1)
        self.assertEqual(warm["warmed_symbols"], 1)

        # 2. xray_batch(outline) hits speculative_cache sub-1ms!
        xb = self.rt.mcp.call_tool("chimera_xray_batch", {"repo": str(self.repo), "ops": [{"op": "outline", "path": "calc.py"}]})
        self.assertTrue(xb["ok"])
        self.assertTrue(xb["results"][0]["speculative_hit"])

        # 3. surgical_bundle hits speculative_cache sub-1ms!
        sb = self.rt.mcp.call_tool("chimera_surgical_bundle", {"repo": str(self.repo), "symbol": "add_numbers"})
        self.assertTrue(sb["ok"])
        self.assertTrue(sb["speculative_hit"])
        self.assertGreaterEqual(self.rt.speculative_cache.status()["hits"], 2)
        self.assertGreaterEqual(self.rt.exocortex_status()["speculative_hits"], 2)

        # 4. atomic_patch invalidates calc.py from speculative_cache so stale AST is never served
        ap = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {"repo": str(self.repo), "edits": [{"path": "calc.py", "old": "return a + b", "new": "return a + b + 0"}]},
        )
        self.assertTrue(ap["ok"])
        xb2 = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": [{"op": "outline", "path": "calc.py"}], "bypass_cache": True},
        )
        self.assertFalse(xb2["results"][0]["speculative_hit"])

    def test_singularity_dual_sensor_burn_proxy_and_twin_brain_split(self) -> None:
        # Mock TQuota returning quota=null (Chưa XM) on Antigravity + heavy rolling 5h burn + 1x 429 + 2 idle Codex slots
        import time as _time

        now_ms = int(_time.time() * 1000)

        class _DualSensorMock(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/dashboard"):
                    payload = {
                        "accounts": [
                            {"provider": "antigravity", "enabled": True, "quota": None},
                            {"provider": "chatgpt", "enabled": True, "quota": {"shortPercent": 0, "weeklyPercent": 5}},
                            {"provider": "chatgpt", "enabled": True, "quota": {"shortPercent": 0, "weeklyPercent": 8}},
                        ]
                    }
                else:
                    payload = {
                        "requests": [
                            {"provider": "antigravity", "ts": now_ms - 60000, "status": 200, "usage": {"inputTokens": 200000, "cachedInputTokens": 100000, "outputTokens": 50000}},
                            {"provider": "antigravity", "ts": now_ms - 30000, "status": 429, "usage": {"inputTokens": 0, "cachedInputTokens": 0, "outputTokens": 0}},
                        ]
                    }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                raw = json.dumps(
                    {"output_text": "Root cause: calc.py:L2 mismatch. Fix: restore return a + b.", "usage": {"input_tokens": 90, "output_tokens": 18}}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _MockServer(_DualSensorMock)
        try:
            # 1. Dual-Sensor Burn Proxy detects 429 -> escalates RED (85K) even when quota=null!
            st = self.rt.hyper_synapse.thermal_status(tquota_admin_url=srv.url)
            self.assertEqual(st["sensor_mode"], "burn_proxy")
            self.assertEqual(st["posture"], "RED")
            self.assertEqual(st["recommended_cryogenic_ceiling"], 85_000)
            self.assertGreaterEqual(st["google_short_pct"], 75.0)
            self.assertEqual(st["burn_proxy_429_count"], 1)

            # 2. Twin-Brain auto_scout offloads to idle Codex at 0 Google tokens
            sc = self.rt.mcp.call_tool(
                "chimera_hive_cortex",
                {
                    "action": "auto_scout",
                    "repo": str(self.repo),
                    "files": ["calc.py", "test_calc.py"],
                    "task": "Map calc module",
                    "relay_url": srv.url,
                    "tquota_admin_url": srv.url,
                },
            )
            self.assertTrue(sc["ok"])
            self.assertTrue(sc["auto_offloaded"])
            self.assertEqual(sc["google_tokens_used"], 0)

            # 3. Twin-Brain verify_shadow compresses 6KB failure log into <= 1.5KB root-cause brief at 0 Google tokens
            big_err = ("FAILED test_calc.py::T::test_add - AssertionError: -1 != 5\n" + "noise trace line\n" * 20) * 18
            vs = self.rt.mcp.call_tool(
                "chimera_hive_cortex",
                {
                    "action": "verify_shadow",
                    "repo": str(self.repo),
                    "error_log": big_err,
                    "changed_files": ["calc.py"],
                    "relay_url": srv.url,
                    "tquota_admin_url": srv.url,
                },
            )
            self.assertTrue(vs["ok"])
            self.assertTrue(vs["offloaded_to_codex"])
            self.assertEqual(vs["google_tokens_used"], 0)
            self.assertGreater(vs["compression_ratio"], 3.0)
            self.assertIn("calc.py:L2", vs["diagnosis"])
        finally:
            srv.close()

    def test_singularity_guard_phase3_crystallizes_pinned_vetoes_with_law6_invariants(self) -> None:
        mn = self.rt.mnemosyne
        self.assertIsNotNone(mn)
        mn.record_memory(
            TIER_SOVEREIGN_VETO,
            str(self.repo),
            "NEVER edit GEMINI.md on disk; fuse duplicates on wire only.",
            rationale="Sovereign invariant",
            pinned=True,
        )
        gd = self.rt.guard
        self.assertIsNotNone(gd)
        rep = gd.run_shadow_cycle([], self.rt.exocortex_status(), use_codex_arena=False)
        self.assertTrue(rep["ok"])
        self.assertFalse(rep["auto_activated"])
        self.assertFalse(rep["effort_mutation_allowed"])
        self.assertFalse(rep["gemini_md_touched"])
        self.assertEqual(rep["google_tokens_spent"], 0)
        self.assertGreaterEqual(rep["crystallization"]["counts"]["stage2_hook_reflexes"], 1)
        self.assertGreaterEqual(gd.status()["cycles_completed"], 1)
        self.assertGreaterEqual(gd.status()["crystallized_reflex_count"], 1)

    def test_overdrive_a_pythonw_resolution_auto_shadow_eagle_repo_infer_and_guard_auth(self) -> None:
        import os
        import sys
        from chimera_tp.omega_spine.iron_cage import resolve_console_python
        from chimera_tp.omega_spine.guard_evolver import GuardEvolver

        # 1. resolve_console_python maps pythonw.exe -> sibling python.exe on Windows (no-op on POSIX)
        if os.name == "nt":
            py_dir = Path(sys.executable).parent
            pyw = py_dir / "pythonw.exe"
            pye = py_dir / "python.exe"
            if pye.is_file():
                resolved = resolve_console_python(str(pyw))
                self.assertEqual(Path(resolved).name.lower(), "python.exe")
                self.assertEqual(Path(resolved).parent, py_dir)
        else:
            self.assertEqual(resolve_console_python(sys.executable), sys.executable)

        # 2. EAGLE HookRouter.ingest_speculation infers repo root when `repo=""` from absolute file paths
        calc_abs = str((self.repo / "calc.py").resolve())
        (self.repo / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
        spec_res = self.rt.hooks.ingest_speculation("", paths=[calc_abs], symbols=["add"], sync=True)
        self.assertTrue(spec_res["ok"])
        self.assertGreaterEqual(spec_res.get("warmed_files", 0), 1)
        self.assertGreaterEqual(self.rt.exocortex_status()["speculative_prefetches"], 1)

        # 3. GuardEvolver._query_local_codex_arena sends Bearer Authorization + X-Tquota-Cold-Bridge headers
        seen_headers: dict[str, str] = {}

        class _AuthArenaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                seen_headers["authorization"] = str(self.headers.get("Authorization") or "")
                seen_headers["bridge"] = str(self.headers.get("X-Tquota-Cold-Bridge") or "")
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                if not seen_headers["authorization"].startswith("Bearer "):
                    self.send_response(401)
                    self.end_headers()
                    return
                raw = json.dumps({
                    "output_text": "Root cause: test_fail.py assertion. Keep auto_activated=false.",
                    "usage": {"input_tokens": 50, "output_tokens": 12},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _MockServer(_AuthArenaHandler)
        try:
            arena = GuardEvolver._query_local_codex_arena(f"{srv.url}/v1/responses", {"error_rate": 0.02})
            self.assertTrue(arena["used"])
            self.assertEqual(arena["google_tokens_spent"], 0)
            self.assertTrue(seen_headers["authorization"].startswith("Bearer "))
            self.assertEqual(seen_headers["bridge"], "chimera-guard")

            # 4. Auto-Verify-Shadow fires automatically inside chimera_commit_verify when failure output > 4 KB
            fail_script = self.repo / "emit_big_fail.py"
            fail_script.write_text(
                "import sys\n"
                "for i in range(180):\n"
                "    print(f'FAILED test_case_{i} AssertionError: expected 42 got {i} ' + 'x'*30)\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            cv = self.rt.mcp.call_tool(
                "chimera_commit_verify",
                {
                    "repo": str(self.repo),
                    "cmd": [sys.executable, str(fail_script)],
                    "force": True,
                    "auto_shadow": True,
                    "shadow_relay_url": srv.url,
                    "shadow_tquota_admin_url": srv.url,
                },
            )
            self.assertFalse(cv["ok"])
            self.assertIn("codex_root_cause", cv)
            self.assertTrue(cv.get("shadow_offloaded"))
            self.assertEqual(cv.get("shadow_google_tokens_used"), 0)
            self.assertGreater(cv.get("shadow_compression_ratio", 0), 2.0)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
