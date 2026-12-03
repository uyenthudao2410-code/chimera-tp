"""Comprehensive tests for CHIMERA Work-Efficiently Defense Suite (6 Integrated Breakthroughs).

Verifies:
  1. Serial-Drift Nociceptive Reflex + Redundant Re-Read detection (0 tokens when batching cleanly;
     fires surgical CHIMERA-native BATCH-REFLEX without PS 5.1 `&&` chaining on serial regression).
  2. Quadratic Turn-Tax formula + Endocrine Cortisol coupling + dynamic Spill-Shield & Phoenix
     viscosity threshold scaling (100K -> 55K under high cortisol).
  3. Harness-Regression Seismograph (client@version A/B tracking via MCP `initialize`,
     CHIMERA-FRISTON Active Inference surprise, Law-6 `auto_activated=False`).
  4. Dataflow Pipe-Batch inside `chimera_xray_batch` (`$op` refs, `slice_hits`, `related_tests`,
     `outline_from`) preserving EXACT 6 Eager MCP Super-Tools.
  5. Auto-Traceback Slicer inside `chimera_commit_verify` & `chimera_atomic_patch(auto_verify=True)`
     confining stack frames strictly inside `repo` and bundling `+-15L` snippets in the same turn.
  6. Stigmergic Psychic Trailer (co-edit companion outline piggyback + Law-6 hit/miss evaporation)
     & Transcript Serial-Tax Coroner (`serial_coroner.py` + HTTP endpoints + CLI `omega audit-batching`).
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine.hook_router import HookRouter, OmegaSpineRuntime
from chimera_tp.omega_spine.phoenix_reincarnation import PhoenixReincarnationEngine
from chimera_tp.omega_spine.quota_shield import (
    AMBER_SPILL_CAP_BYTES,
    BASE_SPILL_CAP_BYTES,
    RED_SPILL_CAP_BYTES,
    QuotaShieldEngine,
    compute_quadratic_turn_tax,
)
from chimera_tp.omega_spine.serial_coroner import (
    audit_brain_dir,
    audit_transcript_file,
    format_batch_audit_markdown,
)
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS, _extract_traceback_slices


def _make_repo(root: Path) -> Path:
    repo = root / "demo_repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)

    (repo / "src" / "calc.py").write_text(
        "def add_values(a: int, b: int) -> int:\n"
        "    return a + b\n\n"
        "def divide_values(a: int, b: int) -> float:\n"
        "    if b == 0:\n"
        "        raise ValueError('zero_divisor')\n"
        "    return a / b\n",
        encoding="utf-8",
    )
    (repo / "src" / "formatter.py").write_text(
        "def format_total(val: float) -> str:\n"
        "    return f'TOTAL={val:.2f}'\n\n"
        "def format_banner(title: str) -> str:\n"
        "    return f'=== {title} ==='\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        "from src.calc import add_values, divide_values\n\n"
        "def test_add_ok():\n"
        "    assert add_values(2, 3) == 5\n\n"
        "def test_div_fail():\n"
        "    assert divide_values(10, 2) == 999\n",
        encoding="utf-8",
    )
    return repo


class TestWorkEfficientlyDefense(unittest.TestCase):
    def test_01_serial_drift_reflex_zero_tokens_when_batching_and_fires_on_serial_streak(self) -> None:
        now = [2000.0]
        qs = QuotaShieldEngine(
            cliff_budget=100.0,
            serial_streak_trigger=2,
            serial_nudge_cooldown_s=60.0,
            enable_bios_coupling=True,
            ephemeral_bios=True,
            clock=lambda: now[0],
            mono_clock=lambda: now[0],
        )

        # Healthy batched session (fanout=3 in turn 1, macro-batch in turn 2) -> 0 tokens injected!
        for p in ("src/a.py", "src/b.py", "src/c.py"):
            qs.record_pre_tool_use(cid="batch_ok", repo="/repo", tool_name="read_file", args={"Path": p}, touched_files=[p])
        post1 = qs.record_post_invocation(cid="batch_ok", repo="/repo", trajectory_chars=24_000)
        self.assertEqual(post1["fanout"], 3)
        self.assertFalse(post1["is_serial_drift"])
        self.assertEqual(post1["serial_streak"], 0)

        qs.record_pre_tool_use(
            cid="batch_ok",
            repo="/repo",
            tool_name="call_mcp_tool",
            args={"ToolName": "chimera_xray_batch"},
        )
        post2 = qs.record_post_invocation(cid="batch_ok", repo="/repo", trajectory_chars=28_000)
        self.assertFalse(post2["is_serial_drift"])
        d_ok = qs.consume_pre_invocation_directives("batch_ok", repo="/repo")
        self.assertEqual(d_ok["sections"], [])

        # Degraded serial session (2 consecutive 1-tool read turns at 32K context) -> fires BATCH-REFLEX!
        qs.record_pre_tool_use(cid="serial_s", repo="/repo", tool_name="read_file", args={"Path": "src/a.py"}, touched_files=["src/a.py"])
        p_s1 = qs.record_post_invocation(cid="serial_s", repo="/repo", trajectory_chars=30_000)
        self.assertTrue(p_s1["is_serial_drift"])
        self.assertEqual(p_s1["serial_streak"], 1)
        self.assertEqual(qs.consume_pre_invocation_directives("serial_s", repo="/repo")["sections"], [])

        qs.record_pre_tool_use(cid="serial_s", repo="/repo", tool_name="read_file", args={"Path": "src/b.py"}, touched_files=["src/b.py"])
        p_s2 = qs.record_post_invocation(cid="serial_s", repo="/repo", trajectory_chars=36_000)
        self.assertTrue(p_s2["is_serial_drift"])
        self.assertEqual(p_s2["serial_streak"], 2)
        self.assertTrue(p_s2["serial_nudge_armed"])

        d_ser = qs.consume_pre_invocation_directives("serial_s", repo="/repo")
        self.assertTrue(any("CHIMERA BATCH-REFLEX" in s for s in d_ser["sections"]))
        self.assertTrue(any("Never chain && in PS 5.1" in s for s in d_ser["sections"]))
        # Cooldown prevents spam on the immediate next turn
        self.assertEqual(qs.consume_pre_invocation_directives("serial_s", repo="/repo")["sections"], [])

    def test_02_redundant_reread_detection_and_invalidation_on_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td))
            qs = QuotaShieldEngine(enable_bios_coupling=False, serial_nudge_cooldown_s=0.0)
            r1 = qs.record_pre_tool_use(
                cid="rr",
                repo=str(repo),
                tool_name="read_file",
                args={"Path": "src/calc.py", "StartLine": 1, "EndLine": 10},
                touched_files=["src/calc.py"],
            )
            self.assertFalse(r1["redundant_read"])
            r2 = qs.record_pre_tool_use(
                cid="rr",
                repo=str(repo),
                tool_name="read_file",
                args={"Path": "src/calc.py", "StartLine": 1, "EndLine": 10},
                touched_files=["src/calc.py"],
            )
            self.assertTrue(r2["redundant_read"])
            # Editing src/calc.py invalidates the fingerprint so next read is NOT redundant
            qs.record_pre_tool_use(
                cid="rr",
                repo=str(repo),
                tool_name="edit_file",
                args={"Path": "src/calc.py"},
                touched_files=["src/calc.py"],
            )
            r3 = qs.record_pre_tool_use(
                cid="rr",
                repo=str(repo),
                tool_name="read_file",
                args={"Path": "src/calc.py", "StartLine": 1, "EndLine": 10},
                touched_files=["src/calc.py"],
            )
            self.assertFalse(r3["redundant_read"])

    def test_03_quadratic_turn_tax_endocrine_cortisol_and_phoenix_viscosity_scaling(self) -> None:
        low_tax = compute_quadratic_turn_tax(8_000, fanout=4, is_serial_drift=False)
        high_serial = compute_quadratic_turn_tax(120_000, fanout=1, is_serial_drift=True)
        self.assertGreater(high_serial["turn_tax"], low_tax["turn_tax"] * 4.0)
        self.assertGreater(high_serial["serial_waste"], 0.0)
        self.assertEqual(low_tax["serial_waste"], 0.0)

        now = [5000.0]
        qs = QuotaShieldEngine(
            cliff_budget=25.0,
            enable_bios_coupling=True,
            ephemeral_bios=True,
            clock=lambda: now[0],
            mono_clock=lambda: now[0],
        )
        # Push session into deep serial drift + AMBER/RED posture -> Endocrine cortisol spikes & Spill-Shield tightens
        self.assertEqual(qs.recommended_spill_cap_bytes("hot"), BASE_SPILL_CAP_BYTES)
        for i in range(6):
            now[0] += 5.0
            qs.record_pre_tool_use(cid="hot", repo="/repo", tool_name="edit_file", args={"Path": f"f{i}.py"}, touched_files=[f"f{i}.py"])
            qs.record_post_invocation(cid="hot", repo="/repo", trajectory_chars=95_000 + i * 5000)
        st = qs.status(cid="hot")
        self.assertGreaterEqual(st["cortisol_level"], 0.45)
        self.assertIn(st["recommended_spill_cap_bytes"], (AMBER_SPILL_CAP_BYTES, RED_SPILL_CAP_BYTES))
        self.assertGreaterEqual(st["stats"]["endocrine_cortisol_pulses"], 1)

        # Verify PhoenixReincarnationEngine lowers ready ceiling under cortisol (100K -> 55K/72K)
        with tempfile.TemporaryDirectory() as td:
            phx = PhoenixReincarnationEngine(db_path=Path(td) / "phx.sqlite")
            try:
                v_calm = phx.compute_viscosity(cid="hot", est_traj_chars=65_000, tool_calls=12, cortisol=0.10)
                v_stress = phx.compute_viscosity(cid="hot", est_traj_chars=65_000, tool_calls=12, cortisol=0.75)
                self.assertFalse(v_calm["recommend_reincarnate"])
                self.assertTrue(v_stress["recommend_reincarnate"])
                self.assertEqual(v_stress["effective_ready_chars"], 60_000)
                self.assertFalse(v_stress["effortMutationAllowed"])
                self.assertTrue(v_stress["appendOnlySafe"])
            finally:
                phx.close()

    def test_04_harness_regression_seismograph_detects_237_fanout_drop(self) -> None:
        now = [10_000.0]
        qs = QuotaShieldEngine(
            enable_bios_coupling=True,
            ephemeral_bios=True,
            clock=lambda: now[0],
            mono_clock=lambda: now[0],
        )
        # Baseline client antigravity@2.36.4 averages fanout=3.0 across 4 turns
        qs.register_client_harness("antigravity@2.36.4", cid="old_s")
        for t in range(4):
            for k in range(3):
                qs.record_pre_tool_use(cid="old_s", repo="/repo", tool_name="read_file", args={"Path": f"a{t}_{k}.py"}, client_tag="antigravity@2.36.4")
            qs.record_post_invocation(cid="old_s", repo="/repo", trajectory_chars=20_000, client_tag="antigravity@2.36.4")

        # Regressed client antigravity@2.37.0 drops to fanout=1.0 across 4 turns
        qs.register_client_harness("antigravity@2.37.0", cid="new_s")
        for t in range(4):
            qs.record_pre_tool_use(cid="new_s", repo="/repo", tool_name="read_file", args={"Path": f"b{t}.py"}, client_tag="antigravity@2.37.0")
            qs.record_post_invocation(cid="new_s", repo="/repo", trajectory_chars=25_000 + t * 5000, client_tag="antigravity@2.37.0")

        seismo = qs.harness_seismograph()
        self.assertTrue(seismo["ok"])
        self.assertTrue(seismo["regression_detected"])
        reg = seismo["active_regression"]
        self.assertIsNotNone(reg)
        self.assertEqual(reg["client_tag"], "antigravity@2.37.0")
        self.assertEqual(reg["baseline_tag"], "antigravity@2.36.4")
        self.assertGreaterEqual(reg["fanout_drop_pct"], 60.0)
        self.assertFalse(reg["auto_activated"])
        self.assertTrue(reg["requires_human_approval"])
        self.assertTrue(seismo["friston_loaded"])

    def test_05_dataflow_pipe_batch_auto_traceback_slicer_and_exact_6_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True)
            try:
                # 1) MCP initialize tags client@version on QuotaShield
                init_bytes = json.dumps({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"clientInfo": {"name": "antigravity", "version": "2.37.0"}},
                }).encode("utf-8")
                code, init_resp, _ = rt.mcp.handle_post(init_bytes)
                self.assertEqual(code, 200)
                self.assertEqual(rt.quota_shield.harness_seismograph()["active_client_tag"], "antigravity@2.37.0")

                # 2) Dataflow Pipe-Batch: regex_search -> slice_hits -> related_tests -> outline_from + $ref in ONE call!
                batch = rt.mcp.call_tool("chimera_xray_batch", {
                    "repo": str(repo),
                    "ops": [
                        {"id": "hits", "op": "regex_search", "pattern": "divide_values", "path": "src"},
                        {"op": "slice_hits", "from": "hits", "context_lines": 5, "max_hits": 4},
                        {"op": "related_tests", "from": "hits", "include_outline": True},
                        {"op": "outline_from", "from": "hits", "max_files": 2},
                        {"op": "outline", "path": "$hits.hits[0].file"},
                    ],
                })
                self.assertTrue(batch["ok"])
                res = batch["results"]
                self.assertEqual(len(res), 5)
                self.assertGreaterEqual(res[0]["hit_count"], 1)
                self.assertEqual(res[1]["op"], "slice_hits")
                self.assertGreaterEqual(res[1]["slice_count"], 1)
                self.assertIn(">>>", res[1]["slices"][0]["content"])
                self.assertEqual(res[2]["op"], "related_tests")
                self.assertTrue(any("test_calc.py" in t["path"] for t in res[2]["tests"]))
                self.assertEqual(res[3]["op"], "outline_from")
                self.assertEqual(res[3]["count"], 1)
                self.assertEqual(res[4]["op"], "outline")
                self.assertEqual(res[4]["rel_path"], "src/calc.py")

                # 3) Auto-Traceback Slicer on failing chimera_commit_verify
                verify_fail = rt.mcp.call_tool("chimera_commit_verify", {
                    "repo": str(repo),
                    "changed_files": ["src/calc.py"],
                    "cmd": f'"{sys.executable}" -m pytest -q tests/test_calc.py',
                    "force": True,
                })
                self.assertFalse(verify_fail["ok"])
                self.assertIn("traceback_slices", verify_fail)
                tb = verify_fail["traceback_slices"]
                self.assertTrue(any(s["path"] == "tests/test_calc.py" and ">>>" in s["snippet"] for s in tb))
                # Ensure helper strictly confines outside paths
                outside_slices = _extract_traceback_slices(repo, 'File "C:/Windows/System32/fake.py", line 10')
                self.assertEqual(outside_slices, [])
            finally:
                rt.close()

    def test_06_stigmergic_psychic_trailer_and_law6_hit_miss_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True)
            try:
                # Reinforce co-edit pheromone between src/calc.py and src/formatter.py
                rt.hooks.record_stigmergic_coedit(str(repo), ["src/calc.py", "src/formatter.py"], weight=2.0)

                # Single-file xray_batch automatically piggybacks Psychic Trailer with src/formatter.py!
                probe = rt.mcp.call_tool("chimera_xray_batch", {
                    "repo": str(repo),
                    "conversation_id": "pt-cid",
                    "ops": [{"op": "outline", "path": "src/calc.py"}],
                })
                self.assertIn("psychic_trailer", probe)
                pt = probe["psychic_trailer"]
                self.assertTrue(pt["hit"])
                self.assertTrue(any(c["path"] == "src/formatter.py" for c in pt["companions"]))
                self.assertLessEqual(pt["chars"], 1200)

                # Editing src/formatter.py credits a Psychic Trailer hit!
                rt.hooks.record_stigmergic_coedit(str(repo), ["src/formatter.py"], cid="pt-cid")
                stats = rt.hooks.psychic_trailer_stats()
                self.assertGreaterEqual(stats["emitted"], 1)
                self.assertGreaterEqual(stats["hits"], 1)

                # Unused trailer evaporates after 3 post_invocation turns
                rt.hooks.build_psychic_trailer(str(repo), "src/calc.py", cid="pt-miss")
                for _ in range(3):
                    rt.hooks.handle_event("post_invocation", {"conversationId": "pt-miss", "workspace": str(repo)})
                stats2 = rt.hooks.psychic_trailer_stats()
                self.assertGreaterEqual(stats2["misses"], 1)
            finally:
                rt.close()

    def test_07_transcript_serial_coroner_and_live_http_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            brain = root / "brain"
            tpath = brain / "conv-serial-01" / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True, exist_ok=True)
            events = [
                {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-02T09:00:00Z", "content": "Inspect app"},
                {
                    "step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-02T09:00:01Z",
                    "model": "gemini-4-neon-xhigh", "input_tokens": 10000, "cache_read_tokens": 0, "output_tokens": 300,
                    "tool_calls": [{"name": "read_file", "args": {"Path": '"a.py"', "StartLine": "1", "EndLine": "50"}}],
                },
                {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "def foo(): pass"},
                # Fake-serial independent read #2
                {
                    "step_index": 3, "type": "PLANNER_RESPONSE", "created_at": "2026-12-02T09:00:05Z",
                    "model": "gemini-4-neon-xhigh", "input_tokens": 2000, "cache_read_tokens": 11000, "output_tokens": 280,
                    "tool_calls": [{"name": "read_file", "args": {"Path": '"b.py"', "StartLine": "1", "EndLine": "50"}}],
                },
                {"step_index": 4, "type": "GENERIC", "status": "DONE", "content": "def bar(): pass"},
                # Search -> discovered path read (pipe-collapsible!)
                {
                    "step_index": 5, "type": "PLANNER_RESPONSE", "created_at": "2026-12-02T09:00:10Z",
                    "model": "gemini-4-neon-xhigh", "input_tokens": 1500, "cache_read_tokens": 14000, "output_tokens": 200,
                    "tool_calls": [{"name": "grep_search", "args": {"Query": '"baz"'}}],
                },
                {"step_index": 6, "type": "GENERIC", "status": "DONE", "content": "Match in src/baz_found.py:42"},
                {
                    "step_index": 7, "type": "PLANNER_RESPONSE", "created_at": "2026-12-02T09:00:15Z",
                    "model": "gemini-4-neon-xhigh", "input_tokens": 1200, "cache_read_tokens": 16000, "output_tokens": 250,
                    "tool_calls": [{"name": "read_file", "args": {"Path": '"src/baz_found.py"', "StartLine": "1", "EndLine": "60"}}],
                },
                {"step_index": 8, "type": "GENERIC", "status": "DONE", "content": "def baz(): pass"},
                # Redundant re-read of a.py:1:50
                {
                    "step_index": 9, "type": "PLANNER_RESPONSE", "created_at": "2026-12-02T09:00:20Z",
                    "model": "gemini-4-neon-xhigh", "input_tokens": 1000, "cache_read_tokens": 18000, "output_tokens": 220,
                    "tool_calls": [{"name": "read_file", "args": {"Path": '"a.py"', "StartLine": "1", "EndLine": "50"}}],
                },
            ]
            tpath.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            single = audit_transcript_file(tpath)
            self.assertTrue(single["ok"])
            self.assertEqual(single["tool_using_turns"], 5)
            self.assertEqual(single["single_tool_turns"], 5)
            self.assertGreaterEqual(single["fake_serial_turns"], 2)
            self.assertEqual(single["pipe_collapsible_turns"], 1)
            self.assertEqual(single["redundant_rereads"], 1)
            self.assertGreater(single["tokens"]["collapsible_replay_tokens"], 30_000)

            agg = audit_brain_dir(brain_dir=brain, limit=10)
            self.assertTrue(agg["ok"])
            self.assertEqual(agg["conversations_audited"], 1)
            self.assertIn("2026-12-02", agg["by_date"])
            self.assertIn("gemini-4-neon-xhigh", agg["by_model"])
            md = format_batch_audit_markdown(agg)
            self.assertIn("CHIMERA Transcript Serial-Tax Coroner Report", md)

            # Verify live HTTP routes on ChimeraDaemon (bypass any sandbox HTTP_PROXY for loopback!)
            cfg = OpsConfig(
                role="server",
                node_name="work-eff-test",
                dashboard_bind="127.0.0.1:0",
                beam_port=0,
                rpc_v4_port=0,
                rpc_v6_port=-1,
                query_port=0,
                warp_port=-1,
                edge_proxy_port=-1,
                allowed_query_roots=[str(root)],
                search_roots=[str(root)],
                edge_targets={},
                phantom_enabled=False,
            )
            daemon = ChimeraDaemon(config=cfg, ops_dir=root / "daemon_ops", auto_seed_on_empty=False).start()
            daemon.omega_spine.precog.enable_dotnet_build = False
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                base = f"http://127.0.0.1:{daemon.http_addr[1]}"
                with opener.open(f"{base}/v1/omega/quota/seismograph", timeout=5.0) as r:
                    s_js = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(s_js["ok"])
                with opener.open(
                    f"{base}/v1/omega/quota/audit-batching?brain_dir={urllib.parse.quote(str(brain))}&limit=5",
                    timeout=5.0,
                ) as r:
                    a_js = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(a_js["ok"])
                    self.assertEqual(a_js["conversations_audited"], 1)
                with opener.open(f"{base}/v1/omega/quota/psychic-trailer", timeout=5.0) as r:
                    p_js = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(p_js["ok"])
            finally:
                daemon.close()


if __name__ == "__main__":
    unittest.main()
