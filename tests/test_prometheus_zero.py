"""Automated tests for PROJECT PROMETHEUS-ZERO (Waves 1 + 2 + 3 — 100% Pure CHIMERA + Gemini, 0% Codex)."""

from __future__ import annotations

import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from chimera_tp.omega_spine.darwin_evolver import (
    IMMUTABLE_GENOME_LOCKS,
    ChimeraDarwinEvolver,
    compute_quota_efficiency,
)
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime


class _MockTQuotaDarwinServer:
    def __init__(self) -> None:
        self.received_policies: list[dict] = []
        outer = self

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/api/dashboard"):
                    payload = {
                        "accounts": [{"provider": "antigravity", "enabled": True, "quota": {"shortPercent": 6.5}}],
                        "usageLogs": [
                            {"provider": "antigravity", "status": 200, "usage": {"inputTokens": 40000, "cachedInputTokens": 34000, "outputTokens": 1200}},
                            {"provider": "antigravity", "status": 200, "usage": {"inputTokens": 42000, "cachedInputTokens": 38000, "outputTokens": 1000}},
                        ],
                    }
                else:
                    payload = {"geminiContext": {"reflexCortex": {"interceptions": 3}}}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                outer.received_policies.append(body)
                raw = json.dumps({"ok": True, "state": {"genome": body.get("genome")}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        self._th = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._th.start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


class TestPrometheusZero(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "math_core.py").write_text(
            "def compute_total(a: int, b: int) -> int:\n"
            "    return a - b  # intentional bug\n",
            encoding="utf-8",
        )
        (self.repo / "test_math_core.py").write_text(
            "import unittest\n"
            "from math_core import compute_total\n"
            "class T(unittest.TestCase):\n"
            "    def test_sum(self):\n"
            "        self.assertEqual(compute_total(2, 3), 5)\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n",
            encoding="utf-8",
        )
        self.rt = OmegaSpineRuntime(ops_dir=self.root / "ops", ephemeral=True, enable_dotnet_build=False)

    def tearDown(self) -> None:
        for obj in (getattr(self.rt, "_mnemosyne", None), getattr(self.rt, "_cortex", None)):
            if obj is not None and hasattr(obj, "close"):
                try:
                    obj.close()
                except Exception:
                    pass
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def test_1_wave1_local_distiller_precog_and_hologram_zero_llm(self) -> None:
        # 1. Local AST Failure Distiller compresses >6KB noise into <=1.4KB with exact source snippet (0 LLM)
        fp = str((self.repo / "math_core.py").resolve())
        noisy = (
            "collecting items...\n"
            + ("verbose test runner setup line 0123456789abcdef\n" * 160)
            + f'File "{fp}", line 2, in compute_total\n'
            + "FAILED test_math_core.py::T::test_sum - AssertionError: -1 != 5\n"
        )
        dist = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "distill_log", "repo": str(self.repo), "error_log": noisy, "max_chars": 1400},
        )
        self.assertTrue(dist["ok"])
        self.assertEqual(dist["google_tokens_used"], 0)
        self.assertEqual(dist["codex_tokens_used"], 0)
        self.assertGreater(dist["compression_ratio"], 5.0)
        self.assertIn("AssertionError", dist["distilled"])
        self.assertIn("return a - b", dist["distilled"])

        # 2. Wire Precog Bundler extracts AST symbols cleanly (0 LLM)
        pb = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "precog_bundle", "repo": str(self.repo), "paths": ["math_core.py"]},
        )
        self.assertTrue(pb["ok"])
        self.assertIn("compute_total@L1", pb["bundle"])
        self.assertIn("<chimera_precog_bundle>", pb["bundle"])

        # 3. Hologram Turn-0 Reverse-Attention Pack finds exact target file & function (0 LLM)
        holo = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "hologram_pack", "repo": str(self.repo), "prompt": "Fix bug in compute_total inside math_core.py"},
        )
        self.assertTrue(holo["ok"])
        self.assertEqual(holo["google_tokens_used"], 0)
        self.assertIn("<chimera_hologram_pack>", holo["pack"])
        self.assertIn("math_core.py", holo["pack"])
        self.assertIn("compute_total", holo["pack"])

    def test_2_wave2_superposition_tournament_picks_passing_universe_and_harvests_trajectory(self) -> None:
        # 3 parallel hypotheses in 1 shot:
        #   hyp_syntax_err -> rejected by in-RAM syntax gate
        #   hyp_wrong_fix  -> fails unit test
        #   hyp_winner     -> passes 100%, committed atomically & harvested to Cerebellum!
        candidates = [
            {
                "id": "hyp_syntax_err",
                "edits": [{"path": "math_core.py", "old": "return a - b  # intentional bug", "new": "return (a + b"}],
            },
            {
                "id": "hyp_wrong_fix",
                "edits": [{"path": "math_core.py", "old": "return a - b  # intentional bug", "new": "return a * b"}],
            },
            {
                "id": "hyp_winner",
                "edits": [{"path": "math_core.py", "old": "return a - b  # intentional bug", "new": "return a + b"}],
            },
        ]
        res = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "superposition_run",
                "repo": str(self.repo),
                "candidates": candidates,
                "verify_cmd": [sys.executable, "-m", "unittest", "test_math_core.py"],
                "auto_commit": True,
                "task_note": "Fix compute_total addition bug",
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["winner_id"], "hyp_winner")
        self.assertTrue(res["committed"])
        self.assertEqual(res["google_tokens_used"], 0)
        self.assertEqual(res["codex_tokens_used"], 0)
        self.assertIn("return a + b", (self.repo / "math_core.py").read_text(encoding="utf-8"))

        # Sovereign veto: GEMINI.md can NEVER be touched by Superposition!
        veto = self.rt.prometheus_zero.run_superposition_tournament(
            self.repo,
            [{"id": "bad", "edits": [{"path": "GEMINI.md", "old": "", "new": "x"}]}],
            [sys.executable, "-c", "pass"],
        )
        self.assertFalse(veto["ok"])
        self.assertIn("gemini_md_immutable", veto["error"])

        # Cerebellum harvested the verified passing episode with zero PII!
        cst = self.rt.mcp.call_tool("chimera_hive_cortex", {"action": "cerebellum_status"})
        self.assertTrue(cst["ok"])
        self.assertFalse(cst["codex_dependency"])
        self.assertGreaterEqual(cst["verified_trajectories"], 1)

    def test_3_wave3_darwin_pure_ucb1_promotion_rollback_and_exact_six_mcp_tools(self) -> None:
        # 1. Exact 6 Eager Super-Tools invariant preserved!
        sc, body, _ = self.rt.mcp.handle_post(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
        )
        self.assertEqual(sc, 200)
        tools = body["result"]["tools"]
        self.assertEqual(len(tools), 6)
        self.assertEqual(self.rt.mcp.status()["tools_count"], 6)

        # 2. CHIMERA-DARWIN closed-loop: baseline -> canary push -> promotion -> regression auto-rollback!
        srv = _MockTQuotaDarwinServer()
        try:
            dw = ChimeraDarwinEvolver(state_path=self.root / "darwin.json", tquota_admin_url=srv.url, mnemosyne=self.rt.mnemosyne)

            # Cycle 1: initialize baseline & push first UCB1 canary
            c1 = dw.evolve_cycle(
                observed_metrics={"completed_turns": 10, "error_turns": 0, "cache_hit_ratio": 0.70, "delta_short_pct": 1.0, "avg_output_tokens": 3000},
                push_policy=True,
            )
            self.assertTrue(c1["ok"])
            self.assertEqual(c1["verdict"], "baseline_initialized")
            self.assertIsNotNone(c1["active_canary"])
            self.assertTrue(c1["policy_sync"]["pushed"])
            self.assertEqual(c1["locks"], IMMUTABLE_GENOME_LOCKS)
            self.assertEqual(c1["google_tokens_spent"], 0)
            self.assertEqual(c1["codex_tokens_spent"], 0)

            # Cycle 2: improved QE + 100% quality -> PROMOTED_NEW_CHAMPION!
            c2 = dw.evolve_cycle(
                observed_metrics={"completed_turns": 15, "error_turns": 0, "cache_hit_ratio": 0.92, "delta_short_pct": 0.4, "avg_output_tokens": 1200, "reflex_interceptions": 4},
                push_policy=True,
            )
            self.assertEqual(c2["verdict"], "PROMOTED_NEW_CHAMPION")
            self.assertEqual(c2["generation"], 1)

            # Cycle 3: quality regression (error_turns=4 / 10 -> quality=0.60 < 0.95) -> INSTANT AUTO_ROLLED_BACK!
            c3 = dw.evolve_cycle(
                observed_metrics={"completed_turns": 6, "error_turns": 4, "cache_hit_ratio": 0.50, "delta_short_pct": 2.0, "avg_output_tokens": 5000},
                push_policy=True,
            )
            self.assertEqual(c3["verdict"], "AUTO_ROLLED_BACK")
            self.assertEqual(dw.status()["rollbacks"], 1)
            self.assertGreaterEqual(len(dw.status()["blacklisted_mutations"]), 1)
            self.assertEqual(srv.received_policies[-1]["action"], "rollback")
        finally:
            srv.close()

    def test_4_commit_verify_never_poisons_cache_with_timeout(self) -> None:
        slow_script = self.repo / "slow_verify.py"
        slow_script.write_text("import time; time.sleep(2.4); print('SLOW_OK')\n", encoding="utf-8")
        # 1. Short timeout (2.0s min clamp) -> times out (exit_code=124, timed_out=True), MUST NOT poison cache!
        r1 = self.rt.mcp.call_tool(
            "chimera_commit_verify",
            {
                "repo": str(self.repo),
                "cmd": [sys.executable, str(slow_script)],
                "timeout_s": 2.0,
            },
        )
        self.assertFalse(r1["ok"])
        self.assertTrue(r1.get("timed_out"))
        self.assertEqual(r1.get("exit_code"), 124)

        # 2. Retry with adequate timeout_s (force=False!) -> MUST NOT return cached timeout!
        r2 = self.rt.mcp.call_tool(
            "chimera_commit_verify",
            {
                "repo": str(self.repo),
                "cmd": [sys.executable, str(slow_script)],
                "timeout_s": 8.0,
            },
        )
        self.assertFalse(r2.get("cache_hit"))
        self.assertTrue(r2["ok"])
        self.assertEqual(r2.get("exit_code"), 0)
        self.assertIn("SLOW_OK", r2.get("stdout", ""))

        # 3. Third call (force=False) -> NOW hits valid passing cache!
        r3 = self.rt.mcp.call_tool(
            "chimera_commit_verify",
            {
                "repo": str(self.repo),
                "cmd": [sys.executable, str(slow_script)],
                "timeout_s": 8.0,
            },
        )
        self.assertTrue(r3.get("cache_hit"))
        self.assertTrue(r3["ok"])

    def test_5_true_ast_hologram_v2_deep_offset_recall_and_surgical_bundle(self) -> None:
        src_dir = self.repo / "src"
        src_dir.mkdir(exist_ok=True)
        # Put target function >24 KB into the file (past legacy 16 KB cutoff)
        filler = "// padding comment line for deep offset test 0123456789abcdef\n" * 420
        (src_dir / "envelope_builder.js").write_text(
            filler
            + "export function buildEnvelopeCore(req) {\n"
            + "  return { requestType: 'agent', payload: req };\n"
            + "}\n",
            encoding="utf-8",
        )
        (src_dir / "caller_entry.js").write_text(
            "import { buildEnvelopeCore } from './envelope_builder.js';\n"
            "export function dispatchReq(r) { return buildEnvelopeCore(r); }\n",
            encoding="utf-8",
        )
        res = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "hologram_pack",
                "repo": str(self.repo),
                "prompt": "Where is requestType set inside buildEnvelopeCore?",
                "max_chars": 4096,
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res.get("recall_mode"), "true_ast_hologram_v2")
        self.assertEqual(res["google_tokens_used"], 0)
        self.assertTrue(any(f["file"] == "src/envelope_builder.js" for f in res["files_included"]))
        self.assertIn("requestType", res["pack"])
        self.assertIn("[AST_SURGICAL_BUNDLE", res["pack"])
        self.assertGreaterEqual(len(res.get("ast_bundles_included") or []), 1)

    def test_6_bounded_streaming_mcp_file_slice_and_regex_search(self) -> None:
        big = self.repo / "stream_sample.js"
        lines = [f"const row_{i} = {i};\n" for i in range(5000)]
        lines[4995] = "export function streamNeedleAlpha() { return 77; }\n"
        big.write_text("".join(lines), encoding="utf-8")
        res = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(self.repo),
                "ops": [
                    {"op": "file_slice", "path": "stream_sample.js", "start_line": 4994, "end_line": 4998},
                    {"op": "regex_search", "pattern": "streamNeedleAlpha", "path": "stream_sample.js"},
                ],
            },
        )
        self.assertTrue(res["ok"])
        sl = res["results"][0]
        rx = res["results"][1]
        self.assertTrue(sl["ok"])
        self.assertEqual(sl["total_lines"], 5000)
        self.assertEqual(sl["end_line"], 4998)
        self.assertIn("streamNeedleAlpha", sl["content"])
        self.assertTrue(rx["ok"])
        self.assertEqual(rx["hit_count"], 1)
        self.assertEqual(rx["hits"][0]["line"], 4996)

    def test_7_t3_burn_radar_parser_separates_measured_and_estimated_and_scrubs_pii(self) -> None:
        import importlib.util

        radar_path = Path(__file__).resolve().parents[1] / "scripts" / "t3_burn_radar.py"
        spec = importlib.util.spec_from_file_location("t3_burn_radar", radar_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        log_dir = self.root / "acp_logs"
        log_dir.mkdir()
        sample_log = log_dir / "acp-server-20261128_120000-12345.log"
        sample_log.write_text(
            'I1128 12:00:01.000 100 llm_monitor.go:712] LLM Monitor sir_flash_lite: Calling LLM (model: gemini-3.8-flash-lite)\n'
            'I1128 12:00:02.000 100 runner.go:957] Monitor sir_flash_lite FINISHED: triggered=true, reason="Checked user@example.com on 192.168.1.99", duration=0.5s\n'
            'I1128 12:00:02.100 101 llm_monitor.go:636] LLM Monitor severe_internal_risks_agy: Trajectory formatted, length: 240000\n'
            'I1128 12:00:02.200 101 llm_monitor.go:712] LLM Monitor severe_internal_risks_agy: Calling LLM (model: gemini-4-hydrogen-sonar)\n'
            'I1128 12:00:05.000 102 llm_monitor.go:636] LLM Monitor severe_internal_risks_agy: Trajectory formatted, length: 260000\n'
            'I1128 12:00:05.100 102 llm_monitor.go:712] LLM Monitor severe_internal_risks_agy: Calling LLM (model: gemini-4-hydrogen-sonar)\n'
            'I1128 12:00:06.000 103 runner.go:505] Monitor severe_internal_risks_agy SKIPPED\n',
            encoding="utf-8",
        )
        rep = mod.scan_t3_burn_radar(log_dir=log_dir, date_filter="20261128", threshold_chars=120_000)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["google_tokens_used"], 0)
        self.assertEqual(rep["network_calls"], 0)
        self.assertEqual(rep["posture"], "RED")
        t = rep["totals"]
        self.assertEqual(t["severe_internal_risks_calling_llm"], 2)
        self.assertEqual(t["measured_trajectory_chars"], 500_000)
        self.assertEqual(t["est_tokens_div4"], 125_000)
        self.assertEqual(t["over_threshold_sonar_calls"], 2)
        serialized = json.dumps(rep)
        self.assertNotIn("user@example.com", serialized)
        self.assertNotIn("192.168.1.99", serialized)

    def test_8_phase2_3_auto_harvest_draft_gate_and_colab_exporter(self) -> None:
        # 1. Draft Proposer Gate rejects broken draft, rolls back atomically, returns <=1.4KB escalation packet
        bad_draft = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "draft_gate",
                "repo": str(self.repo),
                "draft_edits": [{"path": "math_core.py", "old": "return a - b  # intentional bug", "new": "return a * b"}],
                "verify_cmd": [sys.executable, "-m", "unittest", "test_math_core.py"],
                "prompt": "Fix compute_total",
            },
        )
        self.assertFalse(bad_draft["ok"])
        self.assertFalse(bad_draft["accepted"])
        self.assertTrue(bad_draft["rolled_back"])
        self.assertEqual(bad_draft["escalate_to"], "gemini-xhigh")
        self.assertEqual(bad_draft["google_tokens_used"], 0)
        self.assertIn("return a - b", (self.repo / "math_core.py").read_text(encoding="utf-8"))

        # 2. Draft Proposer Gate accepts 100%-passing draft (0 Google tokens) and commits atomically
        good_draft = self.rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "draft_gate",
                "repo": str(self.repo),
                "draft_edits": [{"path": "math_core.py", "old": "return a - b  # intentional bug", "new": "return a + b"}],
                "verify_cmd": [sys.executable, "-m", "unittest", "test_math_core.py"],
                "prompt": "Fix compute_total via draft proposer",
            },
        )
        self.assertTrue(good_draft["ok"])
        self.assertTrue(good_draft["accepted"])
        self.assertTrue(good_draft["committed"])
        self.assertIsNone(good_draft["escalate_to"])
        self.assertEqual(good_draft["google_tokens_used"], 0)

        # 3. chimera_commit_verify auto-harvests verified passing run into Cerebellum JSONL & reports execution_node
        cv = self.rt.mcp.call_tool(
            "chimera_commit_verify",
            {
                "repo": str(self.repo),
                "changed_files": ["math_core.py"],
                "cmd": [sys.executable, "-m", "unittest", "test_math_core.py"],
                "offload": "local",
                "force": True,
            },
        )
        self.assertTrue(cv["ok"])
        self.assertEqual(cv["execution_node"], "local")
        self.assertTrue(cv.get("cerebellum_harvested"))

        # 4. Colab QLoRA exporter converts verified trajectories to ChatML with 0 PII
        import importlib.util

        exp_path = Path(__file__).resolve().parents[1] / "scripts" / "colab_cerebellum_qlora.py"
        spec = importlib.util.spec_from_file_location("colab_cerebellum_qlora", exp_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        src_jsonl = Path(self.rt.prometheus_zero.cerebellum_status()["dataset_path"])
        out_chatml = self.root / "colab_chatml.jsonl"
        exp = mod.export_chatml_dataset(src_jsonl, out_chatml, min_episodes=25)
        self.assertTrue(exp["ok"])
        self.assertGreaterEqual(exp["episodes_total"], 1)
        self.assertTrue(out_chatml.is_file())


if __name__ == "__main__":
    unittest.main()
