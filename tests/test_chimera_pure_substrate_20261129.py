"""Tests & quantitative evaluation for Pure-CHIMERA Substrate Steps 1 & 2 (2026-11-29):
  - EAGLE smart basename resolution & placeholder repo fallback (closing 0-hit bug)
  - Piggyback Speculative Execution on functionResponse (`grep_materialize`, `post_edit_verify`, `error_autopsy`)
  - 10,000-bit Kanerva VSA Episodic Memory (`vsa_record_episode`, `vsa_recall_episode`, PII scrub, 0 neural weights)
  - Program-as-Patch (`regex_sub`, `line_ops`, sandboxed AST-checked `py_transform` + security sandbox)
  - Dynamic `$steps` variable chaining in `run_pipeline` + transactional rollback
  - Orthogonal `cla_worker` fail-open guard + Exact 6 MCP tools Law 6 invariant
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from chimera_tp.omega_spine.hyper_synapse import HyperSynapseEngine
from chimera_tp.omega_spine.prometheus_zero import PrometheusZeroEngine, _resolve_repo_file_smart
from chimera_tp.omega_spine.singularity_zero import SingularityZeroEngine
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


class PureChimeraSubstrateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "demo_repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "tests").mkdir(parents=True)
        (self.repo / ".git").mkdir()
        (self.repo / "src" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "tests" / "__init__.py").write_text("", encoding="utf-8")

        (self.repo / "src" / "billing_calc.py").write_text(
            "\n".join([
                "def compute_quota_weight(tokens: int, cached: int) -> float:",
                "    uncached = max(0, tokens - cached)",
                "    return uncached * 1.0 + cached * 0.1",
                "",
                "def format_report(val: float) -> str:",
                "    return f'score={val:.2f}'",
                "",
            ]),
            encoding="utf-8",
        )
        (self.repo / "src" / "caller.py").write_text(
            "from src.billing_calc import compute_quota_weight\n\ndef run_audit():\n    return compute_quota_weight(1000, 900)\n",
            encoding="utf-8",
        )
        (self.repo / "tests" / "test_billing_calc.py").write_text(
            "import unittest\nfrom src.billing_calc import compute_quota_weight\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_w(self):\n"
            "        self.assertAlmostEqual(compute_quota_weight(1000, 900), 190.0)\n",
            encoding="utf-8",
        )

        self.mcp = StreamableMcpServer()
        self.vsa_db = Path(self._tmp.name) / "vsa_test.sqlite"
        self.sz = SingularityZeroEngine(mcp_server=self.mcp, vsa_db_path=self.vsa_db)
        self.hs = HyperSynapseEngine(mcp_server=self.mcp)

    def tearDown(self) -> None:
        # Speculative checks may still own demo_repo as their working
        # directory. Windows cannot remove it until those children exit.
        chrono = getattr(self.mcp, "_chrono_local", None)
        if chrono is not None:
            deadline = time.monotonic() + 15
            while chrono.status()["inflight"]:
                if time.monotonic() >= deadline:
                    self.fail("speculative verification did not release demo_repo")
                time.sleep(0.02)
        if self.sz._vsa and hasattr(self.sz._vsa, "close"):
            try:
                self.sz._vsa.close()
            except Exception:
                pass
        self._tmp.cleanup()

    def test_law6_exact_six_mcp_tools(self) -> None:
        st = self.mcp.status()
        self.assertEqual(st["tools_count"], 6)
        names = st["tool_names"]
        self.assertEqual(
            names,
            [
                "chimera_bootstrap",
                "chimera_xray_batch",
                "chimera_surgical_bundle",
                "chimera_atomic_patch",
                "chimera_commit_verify",
                "chimera_hive_cortex",
            ],
        )

    def test_eagle_smart_basename_and_placeholder_repo_closure(self) -> None:
        # Bare basename resolves inside src/
        resolved = _resolve_repo_file_smart(self.repo, "billing_calc.py")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved[1], "src/billing_calc.py")

        # Placeholder repo ("antigravity-workspace") recovers real repo from absolute path
        abs_file = str(self.repo / "src" / "billing_calc.py")
        res = self.sz.materialize_eagle_stash(
            "antigravity-workspace",
            "sess-1",
            [abs_file],
            line_hints={"billing_calc.py": 2},
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["staged"])
        self.assertIn("compute_quota_weight", res["bundle"])
        self.assertIn("uncached = max(0, tokens - cached)", res["bundle"])
        self.assertEqual(res["google_tokens_used"], 0)

    def test_piggyback_grep_post_edit_and_error_vsa_autopsy(self) -> None:
        # 1. grep_materialize collapses grep -> read_file
        grep_out = "src/billing_calc.py:2:    uncached = max(0, tokens - cached)\n"
        pb_grep = self.sz.piggyback_tool_response(
            self.repo,
            tool_name="grep_search",
            tool_args={"Query": "compute_quota_weight"},
            tool_output=grep_out,
        )
        self.assertTrue(pb_grep["injected"])
        self.assertEqual(pb_grep["kind"], "grep_materialize")
        self.assertIn("SLICE src/billing_calc.py:L2", pb_grep["bundle"])
        self.assertIn("def compute_quota_weight", pb_grep["bundle"])

        # 2. post_edit_verify attaches syntax OK + impacted test hint
        pb_edit = self.sz.piggyback_tool_response(
            self.repo,
            tool_name="edit_file",
            tool_args={"Path": str(self.repo / "src" / "billing_calc.py")},
            tool_output="Made 1 replacement",
        )
        self.assertTrue(pb_edit["injected"])
        self.assertEqual(pb_edit["kind"], "post_edit_verify")
        self.assertIn("SYNTAX OK: src/billing_calc.py", pb_edit["bundle"])
        self.assertIn("tests/test_billing_calc.py", pb_edit["bundle"])

        # 3. Record 10k-bit VSA episode (with PII scrubbing) -> recall in error_autopsy
        rec = self.sz.vsa_record_episode(
            self.repo,
            "ZeroDivisionError in compute_quota_weight when cached exceeds tokens user@example.com",
            files=["src/billing_calc.py"],
            symbols=["compute_quota_weight"],
            resolution="Clamp uncached with max(0, tokens - cached) and verify with unittest",
            verify_cmd="python -m unittest tests/test_billing_calc.py",
        )
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["vsa_bits"], 10000)

        err_out = (
            f'Traceback (most recent call last):\n'
            f'  File "{self.repo / "src" / "billing_calc.py"}", line 2, in compute_quota_weight\n'
            f'ZeroDivisionError: division by zero in compute_quota_weight'
        )
        pb_err = self.sz.piggyback_tool_response(
            self.repo,
            tool_name="run_command",
            tool_output=err_out,
            is_error=True,
        )
        self.assertTrue(pb_err["injected"])
        self.assertEqual(pb_err["kind"], "error_autopsy")
        self.assertIn("TRACE src/billing_calc.py:L2", pb_err["bundle"])
        self.assertIn("<chimera_vsa_recall>", pb_err["bundle"])
        self.assertNotIn("user@example.com", pb_err["bundle"])

    def test_program_as_patch_regex_line_ops_py_transform_and_sandbox(self) -> None:
        # 1. regex_sub
        r1 = self.mcp._tool_atomic_patch({
            "repo": str(self.repo),
            "edits": [{
                "path": "src/billing_calc.py",
                "regex_sub": {"pattern": r"\buncached\b", "repl": "fresh_tokens"},
            }],
        })
        self.assertTrue(r1["ok"], r1)
        self.assertIn("fresh_tokens = max(0", (self.repo / "src" / "billing_calc.py").read_text(encoding="utf-8"))

        # 2. line_ops (multi-hunk bottom-to-top safe)
        r2 = self.mcp._tool_atomic_patch({
            "repo": str(self.repo),
            "edits": [{
                "path": "src/billing_calc.py",
                "line_ops": [
                    {"op": "insert_before", "start_line": 1, "text": "# Auto-patched via CHIMERA"},
                    {"op": "replace", "start_line": 6, "end_line": 6, "text": "    return f'weighted={val:.2f}'"},
                ],
            }],
        })
        self.assertTrue(r2["ok"], r2)
        txt2 = (self.repo / "src" / "billing_calc.py").read_text(encoding="utf-8")
        self.assertTrue(txt2.startswith("# Auto-patched via CHIMERA"))
        self.assertIn("weighted={val:.2f}", txt2)

        # 3. py_transform: tiny ~220-char generator producing >10,000-char structured module (>40x compression!)
        gen_code = (
            "def transform(src):\n"
            "    rows = [f'    \"case_{i:03d}\": ({i}, {i*2}, {i*3}),' for i in range(250)]\n"
            "    return 'CASES = {\\n' + '\\n'.join(rows) + '\\n}\\n'\n"
        )
        r3 = self.mcp._tool_atomic_patch({
            "repo": str(self.repo),
            "edits": [{"path": "src/generated_table.py", "py_transform": gen_code}],
        })
        self.assertTrue(r3["ok"], r3)
        metrics = r3["program_patch_metrics"]
        self.assertGreater(metrics["expansion_ratio"], 25.0)
        self.assertGreater(metrics["google_tokens_saved_est"], 1500)
        self.assertIn('"case_249": (249, 498, 747)', (self.repo / "src" / "generated_table.py").read_text(encoding="utf-8"))

        # 4. Sandbox blocks dangerous AST (import, __class__, open, eval)
        for bad in (
            "import os\ndef transform(src): return src",
            "def transform(src): return open('/etc/passwd').read()",
            "def transform(src): return str(().__class__.__bases__)",
            "def transform(src): return eval('1+1')",
        ):
            r_bad = self.mcp._tool_atomic_patch({
                "repo": str(self.repo),
                "edits": [{"path": "src/billing_calc.py", "py_transform": bad}],
            })
            self.assertFalse(r_bad["ok"])
            self.assertEqual(r_bad["stage"], "program_patch")

        # 5. Syntax gate rejects broken generated Python before touching disk
        r_syn = self.mcp._tool_atomic_patch({
            "repo": str(self.repo),
            "edits": [{"path": "src/broken.py", "py_transform": "out = 'def broken(:\\n    pass\\n'"}],
        })
        self.assertFalse(r_syn["ok"])
        self.assertEqual(r_syn["stage"], "syntax_gate")
        self.assertFalse((self.repo / "src" / "broken.py").exists())

    def test_dynamic_steps_pipeline_chaining_and_rollback(self) -> None:
        verify_cmd = f'"{sys.executable}" -B -m unittest tests.test_billing_calc'
        # Collapse regex_search -> file_slice($steps[0]) -> atomic_patch($steps[0], regex_sub) -> verify in 1 call!
        res = self.hs.run_pipeline(
            self.repo,
            [
                {"op": "regex_search", "path": "src", "pattern": r"format_report"},
                {
                    "op": "file_slice",
                    "path": "$steps[0].hits[0].file",
                    "start_line": "$steps[0].hits[0].line - 1",
                    "end_line": "$steps[0].hits[0].line + 2",
                },
                {
                    "op": "atomic_patch",
                    "edits": [{
                        "path": "$steps[0].hits[0].file",
                        "regex_sub": {"pattern": "score=", "repl": "quota="},
                    }],
                },
                {"op": "verify", "cmd": verify_cmd},
            ],
            on_fail="rollback",
        )
        self.assertTrue(res["ok"], json.dumps(res, indent=2))
        self.assertEqual(res["steps_executed"], 4)
        self.assertEqual(res["turns_saved_est"], 3)
        self.assertIn("quota=", (self.repo / "src" / "billing_calc.py").read_text(encoding="utf-8"))

        # Now prove transactional rollback restores exact bytes when downstream verify fails
        before = (self.repo / "src" / "billing_calc.py").read_text(encoding="utf-8")
        bad_res = self.hs.run_pipeline(
            self.repo,
            [
                {
                    "op": "atomic_patch",
                    "edits": [{
                        "path": "src/billing_calc.py",
                        "regex_sub": {"pattern": r"cached \* 0\.1", "repl": "cached * 9.9"},
                    }],
                },
                {"op": "verify", "cmd": verify_cmd},
            ],
            on_fail="rollback",
        )
        self.assertFalse(bad_res["ok"])
        self.assertTrue(bad_res["rolled_back"])
        self.assertEqual((self.repo / "src" / "billing_calc.py").read_text(encoding="utf-8"), before)

    def test_cla_worker_non_loopback_fail_open_and_zero_codex(self) -> None:
        res = self.hs.cla_worker(
            self.repo,
            "Audit billing_calc.py",
            files=["src/billing_calc.py"],
            relay_url="https://example.invalid",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "local_factsheet_fallback")
        self.assertEqual(res["codex_tokens_used"], 0)
        self.assertEqual(res["gem_tokens_used"], 0)
        self.assertIn("compute_quota_weight", res["factsheet"])

    def test_ui_map_monolith_surgeon(self) -> None:
        (self.repo / "src" / "monolith-ui.js").write_text(
            "\n".join([
                "// === MONITOR PANEL ===",
                ".monitor-card { border-radius: 12px; }",
                "function renderMonitorPanel(state) {",
                '  return `<section id="monitor-summary" data-tab="overview">ok</section>`;',
                "}",
                "// === QUOTA CHART ===",
                "const renderQuotaChart = (rows) => `<div id=\"quota-chart\"></div>`;",
                "",
            ]),
            encoding="utf-8",
        )
        res = self.mcp._tool_xray_batch({
            "repo": str(self.repo),
            "ops": [{"op": "ui_map", "path": "src/monolith-ui.js", "query": "monitor|quota"}],
        })
        self.assertTrue(res["ok"])
        item = res["results"][0]
        self.assertEqual(item["op"], "ui_map")
        self.assertTrue(any(f["name"] == "renderMonitorPanel" for f in item["functions"]))
        self.assertTrue(any("monitor-summary" in d["attr"] for d in item["dom_landmarks"]))
        self.assertTrue(any(".monitor-card" in c["selector"] for c in item["css_blocks"]))


if __name__ == "__main__":
    unittest.main()
