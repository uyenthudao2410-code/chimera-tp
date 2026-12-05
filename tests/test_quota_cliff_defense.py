"""Comprehensive verification for CHIMERA Quota-Cliff Defense Engine.

Covers:
  1. Quote-aware Shell Chain-Breaker detection & calibrated tool-weight scoring.
  2. Sliding 5-hour Quota-Cliff Velocity Radar (GREEN -> AMBER -> RED -> 5h expiry)
     and Zero-Drift KV-cache safety when GREEN.
  3. HookRouter integration + strict Antigravity protojson wire projection safety.
  4. Trajectory Auto-Crystallize (<80K warn vs 280K cliff) + Akashic persistence.
  5. 15-to-1 Macro-Tool `turn_transaction` (Read + Symbols + Atomic Patch + Verify +
     atomic rollback_on_verify_fail + Capsule + Spill-Shield) preserving EXACT 6 MCP tools.
  6. Homeostatic Swarm Pacer & Read-Only Prompt Hygiene / Duplicate Audit.
  7. Live HTTP endpoints (`/v1/omega/quota/*`) & `chimera_bootstrap` telemetry.
"""

from __future__ import annotations

import http.client
import http.server
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine.hook_router import (
    ANTIGRAVITY_PROTOJSON_FIELDS,
    HookRouter,
    OmegaSpineRuntime,
)
from chimera_tp.omega_spine.quota_shield import (
    QuotaShieldEngine,
    check_network_timezone_alignment,
    classify_tool_weight,
    detect_reverse_oauth_violation,
    detect_shell_chain,
    is_clean_single_readonly_command,
)
from chimera_tp.platform.egress_membrane import (
    EgressMembraneProxy,
    is_sovereign_direct_host,
)


def _make_sample_repo(root: Path) -> Path:
    repo = root / "sample_repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/quota-shield\n", encoding="utf-8")
    (repo / "app.py").write_text(
        "def compute_total(a: int, b: int) -> int:\n"
        "    return a + b\n\n"
        "def helper() -> str:\n"
        "    return 'v1'\n",
        encoding="utf-8",
    )
    (repo / "notes.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    return repo


class TestQuotaCliffDefense(unittest.TestCase):
    def test_01_shell_chain_detector_quote_aware_and_weights(self) -> None:
        # Clean single read-only commands -> 0.0 weight (matches #1886 controlled test 2 -> 0)
        self.assertTrue(is_clean_single_readonly_command("git status"))
        self.assertTrue(is_clean_single_readonly_command("Get-ChildItem E:/DEV/chimera-tp"))
        self.assertTrue(is_clean_single_readonly_command('Select-String -Pattern "a && b | c" app.py'))
        kind, weight, _ = classify_tool_weight("run_command", {"CommandLine": "git status"})
        self.assertEqual(kind, "shell_readonly_clean")
        self.assertEqual(weight, 0.0)

        # Clean file read tools -> 0.0 weight
        r_kind, r_w, _ = classify_tool_weight("read_file", {"Path": "app.py"})
        self.assertEqual(r_kind, "read_clean")
        self.assertEqual(r_w, 0.0)

        # Chained read-only shell -> 2.0 weight + xray_batch replacement suggestion
        ch_ro = detect_shell_chain("Get-ChildItem -Recurse | Select-String -Pattern foo 2>/dev/null")
        self.assertTrue(ch_ro["is_chained"])
        self.assertTrue(ch_ro["is_readonly_chain"])
        self.assertIn("|", ch_ro["operators"])
        self.assertIn("2>redirect", ch_ro["operators"])
        self.assertIn("chimera_xray_batch", ch_ro["recommended_replacement"])

        c_kind, c_w, _ = classify_tool_weight(
            "run_command",
            {"CommandLine": "git status && pytest -q tests/test_app.py"},
        )
        self.assertEqual(c_kind, "shell_chained")
        self.assertEqual(c_w, 2.0)

        # Chained test/build -> commit_verify / turn_transaction recommendation
        ch_tb = detect_shell_chain("pytest -q && git diff --stat")
        self.assertTrue(ch_tb["is_chained"])
        self.assertTrue(ch_tb["is_test_or_build_chain"])
        self.assertIn("turn_transaction", ch_tb["recommended_replacement"])

        # MCP batched tools vs edits vs single shell write
        self.assertEqual(classify_tool_weight("call_mcp_tool", {"ToolName": "chimera_xray_batch"})[:2], ("mcp_read_batch", 0.5))
        self.assertEqual(classify_tool_weight("call_mcp_tool", {"ToolName": "chimera_atomic_patch"})[:2], ("mcp_call", 0.75))
        self.assertEqual(classify_tool_weight("edit_file", {"Path": "a.py"})[:2], ("edit_tool", 1.0))
        self.assertEqual(classify_tool_weight("run_command", {"CommandLine": "python -m pytest -q"})[:2], ("shell_write", 1.2))

    def test_02_sliding_5h_radar_transitions_expiry_and_zero_drift_green(self) -> None:
        now = [1000.0]
        qs = QuotaShieldEngine(
            window_s=18_000.0,
            cliff_budget=20.0,  # 60% AMBER = 12.0, 80% RED = 16.0
            posture_notice_cooldown_s=120.0,
            chain_nudge_cooldown_s=90.0,
            clock=lambda: now[0],
            mono_clock=lambda: now[0],
        )

        # GREEN (< 60%): 0 tokens injected (Zero-Drift KV-cache invariant!)
        for _ in range(5):
            qs.record_pre_tool_use(cid="s1", repo="/repo", tool_name="edit_file", args={"Path": "a.py"})
        st_green = qs.status(cid="s1")
        self.assertEqual(st_green["posture"], "GREEN")
        self.assertAlmostEqual(st_green["used_5h"], 5.0, places=2)
        d_green = qs.consume_pre_invocation_directives("s1", repo="/repo")
        self.assertEqual(d_green["sections"], [])

        # Push across AMBER (12.0 / 20.0 = 60%)
        for _ in range(7):
            qs.record_pre_tool_use(cid="s1", repo="/repo", tool_name="edit_file", args={"Path": "a.py"})
        d_amber = qs.consume_pre_invocation_directives("s1", repo="/repo")
        self.assertEqual(d_amber["posture"], "AMBER")
        self.assertTrue(any("QUOTA-RADAR AMBER" in s for s in d_amber["sections"]))

        # Immediate next turn within cooldown -> silent (no prompt spam)
        d_amber_cool = qs.consume_pre_invocation_directives("s1", repo="/repo")
        self.assertEqual(d_amber_cool["sections"], [])

        # Push across RED (16.0 / 20.0 = 80%) -> fires immediately on tier escalation!
        for _ in range(2):
            qs.record_pre_tool_use(
                cid="s2",
                repo="/repo",
                tool_name="run_command",
                args={"CommandLine": "ls && grep foo a.py"},
            )
        d_red = qs.consume_pre_invocation_directives("s1", repo="/repo")
        self.assertEqual(d_red["posture"], "RED")
        self.assertTrue(any("QUOTA-RADAR RED" in s for s in d_red["sections"]))
        st_red = qs.status()
        self.assertEqual(st_red["recommended_max_workers"], 1)
        self.assertFalse(st_red["allow_new_worker_spawn"])
        self.assertEqual(st_red["active_sessions_5m"], 2)

        # Advance clock past 5-hour sliding window -> pressure expires cleanly to GREEN
        now[0] += 18_005.0
        st_after = qs.status()
        self.assertEqual(st_after["posture"], "GREEN")
        self.assertAlmostEqual(st_after["used_5h"], 0.0, places=2)
        self.assertEqual(st_after["calls_5h"], 0)

    def test_03_hook_router_chain_breaker_and_strict_wire_protojson_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                rt.hooks.handle_event("session_start", {"conversationId": "cid-chain", "workspace": str(repo)})

                # 1st chained shell -> internal advisory present, strict_wire strips unknown keys
                res_raw = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "cid-chain",
                        "workspace": str(repo),
                        "toolCall": {
                            "name": "run_command",
                            "arguments": {"CommandLine": "git status && ls -la"},
                        },
                    },
                    strict_wire=False,
                )
                self.assertEqual(res_raw["decision"], "allow")
                self.assertIn("Chained shell", res_raw.get("advisory", ""))
                self.assertTrue(res_raw.get("chain_breaker", {}).get("is_chained"))

                # 2nd chained shell with strict_wire=True -> strictly legal Antigravity protojson keys only!
                res_wire = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "cid-chain",
                        "workspace": str(repo),
                        "toolCall": {
                            "name": "run_command",
                            "arguments": {"CommandLine": "Get-ChildItem | Select-String compute_total"},
                        },
                    },
                    strict_wire=True,
                )
                self.assertTrue(set(res_wire.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]))
                self.assertEqual(res_wire["decision"], "allow")

                # Wave 3B strict hygiene: pre_invocation stays silent (0 volatile prose!) and routes
                # CHAIN-BREAKER steering tip to tail-anchored PostToolUse!
                pre_inv = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "cid-chain", "workspace": str(repo)},
                    strict_wire=True,
                )
                self.assertTrue(set(pre_inv.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_invocation"]))
                self.assertEqual(pre_inv.get("injectSteps"), [])
                post_tail = rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "cid-chain",
                        "workspace": str(repo),
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git status"}},
                        "output": "clean",
                    },
                    strict_wire=False,
                )
                joined = str(post_tail.get("additionalContext") or "")
                self.assertIn("CHIMERA CHAIN-BREAKER", joined)
                self.assertIn("chimera_xray_batch", joined)
            finally:
                rt.close()

    def test_04_trajectory_auto_crystallize_below_280k_cliff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                rt.hooks.handle_event("session_start", {"conversationId": "cid-traj", "workspace": str(repo)})
                # Touch app.py and simulate trajectory crossing 80K chars (well below 280K cliff!)
                rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "cid-traj",
                        "workspace": str(repo),
                        "toolCall": {
                            "name": "edit_file",
                            "arguments": {"Path": str(repo / "app.py")},
                        },
                        "output": "x" * 35_000,
                    },
                )
                rt.hooks.handle_event(
                    "post_invocation",
                    {
                        "conversationId": "cid-traj",
                        "workspace": str(repo),
                        "invocationNum": 12,
                        "trajectoryChars": 92_000,
                        "terminationReason": "NO_TOOL_CALL",
                    },
                )

                # Wave 3B strict hygiene: pre_invocation automatically crystallizes & persists compact <= 2.2 KB
                # capsule silently (0 PreInvocation prose!), delivering the advisory via PostToolUse tail!
                pre_inv = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "cid-traj", "workspace": str(repo)},
                    strict_wire=True,
                )
                self.assertEqual(pre_inv.get("injectSteps"), [])
                post_cryst = rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "cid-traj",
                        "workspace": str(repo),
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git status"}},
                        "output": "ok",
                    },
                    strict_wire=False,
                )
                joined = str(post_cryst.get("additionalContext") or "")
                self.assertIn("CHIMERA AUTO-CRYSTALLIZE", joined)
                self.assertIn("/compact", joined)

                qst = rt.quota_shield.status(cid="cid-traj")
                self.assertEqual(qst["stats"]["auto_crystallizations"], 1)
                self.assertEqual(qst["crystals_cached"], 1)
                cryst_rec = qst["recent_crystals"][-1]
                self.assertLessEqual(cryst_rec["capsule_chars"], 2200)
                self.assertGreater(cryst_rec["compression_saved_pct"], 95.0)

                # Manual MCP crystallization also works on demand and includes git branch + file sha
                man = rt.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "trajectory_crystallize",
                        "repo": str(repo),
                        "conversation_id": "cid-traj",
                        "reason": "manual_test",
                    },
                )
                self.assertTrue(man["ok"])
                self.assertTrue(man["persisted_akashic"])
                self.assertEqual(man["branch"], "feat/quota-shield")
                self.assertIn("app.py", man["file_hashes"])
                self.assertLessEqual(man["capsule_chars"], 2200)
            finally:
                rt.close()

    def test_05_turn_transaction_collapse_verify_rollback_and_exact_6_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                # 1) Hard invariant: tools/list MUST still expose EXACTLY 6 Eager Super-Tools!
                code, resp, _ = rt.mcp.handle_post(
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
                )
                self.assertEqual(code, 200)
                tools = resp["result"]["tools"]
                self.assertEqual(len(tools), 6)

                # 2) Full 15-to-1 style transaction: 3 reads + 1 symbol + 2 edits + verify + capsule = 8 ops in 1 MCP call!
                py_exe = sys.executable
                verify_ok_cmd = f'"{py_exe}" -c "import app; assert app.compute_total(2, 3) == 50"'
                tx_res = rt.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "turn_transaction",
                        "repo": str(repo),
                        "conversation_id": "cid-tx",
                        "reads": [
                            {"op": "outline", "path": "app.py"},
                            {"op": "file_slice", "path": "notes.txt", "start_line": 1, "end_line": 3},
                            {"op": "git_status"},
                        ],
                        "symbols": ["compute_total"],
                        "edits": [
                            {"path": "app.py", "old": "return a + b", "new": "return (a + b) * 10"},
                            {"path": "notes.txt", "old": "line2", "new": "line2_updated"},
                        ],
                        "verify": {"cmd": verify_ok_cmd, "timeout_s": 20},
                        "capsule": {
                            "rel_path": "app.py",
                            "symbol": "compute_total",
                            "summary": "Scaled compute_total by 10x and verified.",
                            "invariants": ["compute_total(2,3)==50"],
                        },
                    },
                )
                self.assertTrue(tx_res["ok"], f"tx failed: {tx_res}")
                self.assertEqual(tx_res["phases_executed"], ["reads", "symbols", "edits", "verify", "capsule"])
                self.assertEqual(tx_res["tool_calls_collapsed"], 8)
                self.assertEqual(tx_res["estimated_triggers_saved"], 7)
                self.assertFalse(tx_res["rolled_back"])
                self.assertIn("(a + b) * 10", (repo / "app.py").read_text(encoding="utf-8"))
                self.assertIn("quota_radar", tx_res)

                # 3) Verify atomic rollback_on_verify_fail restores original bytes AND removes new files!
                before_bytes = (repo / "app.py").read_bytes()
                verify_fail_cmd = f'"{py_exe}" -c "import sys; sys.exit(1)"'
                tx_fail = rt.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "turn_transaction",
                        "repo": str(repo),
                        "edits": [
                            {"path": "app.py", "old": "return 'v1'", "new": "return 'broken_v2'"},
                            {"path": "ephemeral_new.py", "content": "X = 1\n"},
                        ],
                        "verify": {"cmd": verify_fail_cmd, "timeout_s": 15, "force": True},
                        "rollback_on_verify_fail": True,
                    },
                )
                self.assertFalse(tx_fail["ok"])
                self.assertTrue(tx_fail["rolled_back"])
                self.assertEqual((repo / "app.py").read_bytes(), before_bytes)
                self.assertFalse((repo / "ephemeral_new.py").exists())

                # 4) Spill-Shield trims oversized read payloads cleanly
                (repo / "huge.txt").write_text("A" * 15_000 + "\n", encoding="utf-8")
                tx_trim = rt.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "turn_transaction",
                        "repo": str(repo),
                        "reads": [{"op": "file_slice", "path": "huge.txt", "start_line": 1, "end_line": 5}],
                        "max_result_bytes": 2500,
                    },
                )
                self.assertTrue(tx_trim["ok"])
                self.assertTrue(tx_trim.get("spill_shield_trimmed"))
                self.assertIn("[spill-shield trimmed]", tx_trim["reads"]["results"][0]["content"])
            finally:
                rt.close()

    def test_06_swarm_pacer_and_prompt_hygiene_audit(self) -> None:
        now = [2000.0]
        qs = QuotaShieldEngine(cliff_budget=10.0, clock=lambda: now[0], mono_clock=lambda: now[0])

        # GREEN with 0 active -> spawning 2 workers is allowed (<= 3)
        p_ok = qs.pacer_check(cid="coord", repo="/repo", requested_workers=2, active_workers=1)
        self.assertTrue(p_ok["allow_spawn"])
        self.assertEqual(p_ok["offload_strategy"], "none")

        # Exceeding recommended_max_workers -> advises batch_and_cap_swarm
        p_cap = qs.pacer_check(cid="coord", repo="/repo", requested_workers=2, active_workers=3)
        self.assertFalse(p_cap["allow_spawn"])
        self.assertEqual(p_cap["offload_strategy"], "batch_and_cap_swarm")

        # Push to RED (>= 8.0 / 10.0) -> blocks spawn and advises iron_cage_or_codex_hand
        for _ in range(4):
            qs.record_pre_tool_use(cid="w1", repo="/repo", tool_name="run_command", args={"CommandLine": "a && b"})
        p_red = qs.pacer_check(cid="coord", repo="/repo", requested_workers=1, active_workers=1)
        self.assertEqual(p_red["posture"], "RED")
        self.assertFalse(p_red["allow_spawn"])
        self.assertEqual(p_red["offload_strategy"], "iron_cage_or_codex_hand")

        # Read-only Prompt Hygiene Audit (does NOT mutate files!)
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            content = "\n".join(f"Rule line {i:03d}: keep this workspace structured and concise." for i in range(400))
            gem = ws / "GEMINI.md"
            ag = ws / "AGENTS.md"
            gem.write_text(content, encoding="utf-8")
            ag.write_text(content, encoding="utf-8")
            before_gem = gem.read_bytes()
            rep = QuotaShieldEngine.prompt_hygiene_report([str(ws)])
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["read_only"])
            self.assertGreaterEqual(rep["total_rule_chars_per_turn"], len(content) * 2)
            self.assertTrue(len(rep["duplicates"]) >= 1)
            self.assertEqual(gem.read_bytes(), before_gem)

    def test_07_bootstrap_and_exocortex_expose_quota_radar(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                boot = rt.mcp.call_tool("chimera_bootstrap", {"repo": str(repo), "conversation_id": "cid-boot"})
                self.assertTrue(boot["ok"])
                self.assertIn("quota_radar", boot)
                self.assertEqual(boot["quota_radar"]["posture"], "GREEN")

                q_mcp = rt.mcp.call_tool("chimera_hive_cortex", {"action": "quota_radar_status", "cid": "cid-boot"})
                self.assertTrue(q_mcp["ok"])
                self.assertEqual(q_mcp["posture"], "GREEN")

                p_mcp = rt.mcp.call_tool(
                    "chimera_hive_cortex",
                    {"action": "quota_pacer_check", "requested_workers": 4, "active_workers": 2},
                )
                self.assertTrue(p_mcp["ok"])
                self.assertFalse(p_mcp["allow_spawn"])

                exo = rt.exocortex_status()
                self.assertIn("quota_radar", exo)
                self.assertEqual(exo["quota_radar"]["posture"], "GREEN")

                st = rt.status()
                self.assertIn("quota_radar", st)
            finally:
                rt.close()

    def test_08_live_http_quota_routes_and_sub_ms_hot_path_benchmark(self) -> None:
        # Sub-millisecond hot-path benchmark (Law 2/7)
        qs = QuotaShieldEngine(cliff_budget=4800.0)
        t0 = time.perf_counter()
        for i in range(500):
            qs.record_pre_tool_use(
                cid=f"bench-{i % 4}",
                repo="/bench",
                tool_name="run_command" if (i % 3 == 0) else "edit_file",
                args={"CommandLine": "git status && pytest -q"} if (i % 3 == 0) else {"Path": f"f{i}.py"},
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        avg_ms = elapsed_ms / 500.0
        self.assertLess(avg_ms, 1.0, f"Hot path too slow: {avg_ms:.3f} ms/call")

        # Live ephemeral HTTP server routes
        def _req(url: str, *, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)
            cfg = OpsConfig(
                role="server",
                node_name="quota-shield-test",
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
            base = f"http://127.0.0.1:{daemon.http_addr[1]}"
            try:
                c1, st = _req(f"{base}/v1/omega/quota/status")
                self.assertEqual(c1, 200)
                self.assertTrue(st["ok"])
                self.assertEqual(st["posture"], "GREEN")

                c2, hyg = _req(f"{base}/v1/omega/quota/hygiene?repo={repo}")
                self.assertEqual(c2, 200)
                self.assertTrue(hyg["ok"])
                self.assertTrue(hyg["read_only"])

                c3, pac = _req(
                    f"{base}/v1/omega/quota/pacer",
                    method="POST",
                    body={"cid": "http-w1", "repo": str(repo), "requested_workers": 2, "active_workers": 1},
                )
                self.assertEqual(c3, 200)
                self.assertTrue(pac["allow_spawn"])

                c4, cry = _req(
                    f"{base}/v1/omega/quota/crystallize",
                    method="POST",
                    body={"cid": "http-w1", "repo": str(repo), "reason": "http_test"},
                )
                self.assertEqual(c4, 200)
                self.assertTrue(cry["ok"])
                self.assertLessEqual(cry["capsule_chars"], 2200)
            finally:
                daemon.close()

    def test_09_oauth_airgap_diode_blocks_reverse_delegation_and_hardens_cla_worker(self) -> None:
        # 1) Surgical detector: catches reverse agy / OAuth scraping / arbitrage, ignores normal work
        self.assertFalse(detect_reverse_oauth_violation("git status")["violated"])
        self.assertFalse(detect_reverse_oauth_violation("python -m pytest -q tests/test_omega_spine_mcp_hooks.py")["violated"])
        self.assertTrue(detect_reverse_oauth_violation('agy -p "implement feature"', caller_source="codex")["violated"])
        self.assertTrue(detect_reverse_oauth_violation("agy acp", caller_source="claude")["violated"])
        self.assertTrue(detect_reverse_oauth_violation("cat ~/.config/antigravity/oauth_creds.json")["violated"])
        self.assertTrue(detect_reverse_oauth_violation("curl -H 'x-tqouta-bucket-arbitrage: cla' http://127.0.0.1:12500")["violated"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                # 2) Codex PreToolUse hook hard-blocks `agy -p` with Codex wire protocol (`permissionDecision: deny`)
                codex_res = rt.hooks.handle_event(
                    "codex_pre_tool_use",
                    {
                        "session_id": "codex-sess-1",
                        "cwd": str(repo),
                        "tool_name": "Bash",
                        "tool_input": {"command": 'agy -p "auto delegate to personal oauth"'},
                    },
                )
                hso = codex_res.get("hookSpecificOutput") or {}
                self.assertEqual(hso.get("permissionDecision"), "deny")
                self.assertIn("oauth air-gap diode", hso.get("permissionDecisionReason", "").lower())
                self.assertIn("blackboard", hso.get("permissionDecisionReason", "").lower())

                # 3) Antigravity strict_wire PreToolUse also denies token scraping with legal protojson keys
                agy_wire = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "cid-diode",
                        "workspace": str(repo),
                        "toolCall": {
                            "name": "run_command",
                            "arguments": {"CommandLine": "Get-Content C:/Users/Admin/antigravity/oauth_creds.json"},
                        },
                    },
                    strict_wire=True,
                )
                self.assertTrue(set(agy_wire.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]))
                self.assertEqual(agy_wire["decision"], "deny")
                self.assertIn("OAuth Air-Gap Diode", agy_wire["reason"])

                # 4) cla_worker never touches consumer OAuth (`consumer_oauth_used == False`)
                cla_res = rt.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "cla_worker",
                        "repo": str(repo),
                        "task": "Summarize compute_total",
                        "files": ["app.py"],
                    },
                )
                self.assertTrue(cla_res["ok"])
                self.assertFalse(cla_res.get("consumer_oauth_used", True))

                # 5) Sovereignty audit confirms airgap + recorded blocks
                sov = rt.mcp.call_tool("chimera_hive_cortex", {"action": "oauth_sovereignty_audit"})
                self.assertTrue(sov["ok"])
                self.assertEqual(sov["verdict"], "SOVEREIGN_AIRGAP_OK")
                self.assertTrue(sov["consumer_oauth_arbitrage_removed"])
                self.assertGreaterEqual(sov["reverse_oauth_blocks_total"], 2)
            finally:
                rt.close()

    def test_10_stigmergic_blackboard_two_daemon_trinity_sync_and_pre_invocation_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_sample_repo(root)

            def _mk_daemon(name: str, sub: str) -> ChimeraDaemon:
                cfg = OpsConfig(
                    role="server",
                    node_name=name,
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
                d = ChimeraDaemon(config=cfg, ops_dir=root / sub, auto_seed_on_empty=False).start()
                d.omega_spine.precog.enable_dotnet_build = False
                d.omega_spine.quota_shield.node_name = name
                d.omega_spine.quota_shield._blackboard_snapshot_path = root / sub / "trinity_blackboard.json"
                return d

            d_win = _mk_daemon("win-desktop-test", "ops_win")
            d_sv = _mk_daemon("svhome-test", "ops_sv")
            base_sv = f"http://127.0.0.1:{d_sv.http_addr[1]}"
            try:
                # Codex posts on win-desktop; svhome worker posts on svhome (0 OAuth touched!)
                p1 = d_win.omega_spine.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "blackboard_post",
                        "repo": str(repo),
                        "topic": "ast_scout",
                        "author_agent": "codex",
                        "origin_node": "win-desktop",
                        "summary": "Verified compute_total signature at app.py:1; ready for architecture review.",
                        "files": ["app.py"],
                    },
                )
                self.assertTrue(p1["ok"])
                self.assertIn("app.py", p1["entry"]["file_hashes"])

                p2 = d_sv.omega_spine.mcp.call_tool(
                    "chimera_hive_cortex",
                    {
                        "action": "blackboard_post",
                        "repo": str(repo),
                        "topic": "soak_test",
                        "author_agent": "svhome-worker",
                        "origin_node": "svhome",
                        "summary": "Linux RSS steady at 45.2 MiB; all unit checks green.",
                    },
                )
                self.assertTrue(p2["ok"])

                # 1-RTT bidirectional Trinity Sync converges BOTH daemons + exports Colab snapshot!
                tsync = d_win.omega_spine.mcp.call_tool(
                    "chimera_hive_cortex",
                    {"action": "trinity_sync", "repo": str(repo), "peer_url": base_sv},
                )
                self.assertTrue(tsync["ok"])
                self.assertTrue(tsync["peer_sync"]["ok"])
                self.assertEqual(tsync["blackboard_total"], 2)
                self.assertTrue(tsync["colab_bridge"]["snapshot_exported"])
                self.assertTrue(Path(tsync["colab_bridge"]["snapshot_path"]).is_file())

                sv_bb = d_sv.omega_spine.mcp.call_tool(
                    "chimera_hive_cortex",
                    {"action": "blackboard_read", "repo": str(repo)},
                )
                self.assertEqual(sv_bb["count"], 2)

                # Idempotent re-sync adds 0 duplicates
                resync = d_win.omega_spine.mcp.call_tool(
                    "chimera_hive_cortex",
                    {"action": "blackboard_sync", "repo": str(repo), "peer_url": base_sv},
                )
                self.assertTrue(resync["ok"])
                self.assertEqual(resync["pulled_added"], 0)

                # Human-initiated Antigravity session receives unseen Blackboard handoffs ONCE, then 0-token silent!
                d_win.omega_spine.hooks.handle_event(
                    "session_start",
                    {"conversationId": "agy-human-tab", "workspace": str(repo)},
                )
                # Wave 3B strict hygiene: PreInvocation stays completely silent (0 volatile prose!) and
                # unseen Blackboard handoffs deliver ONCE on PostToolUse tail, then stay silent!
                inv1 = d_win.omega_spine.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "agy-human-tab", "workspace": str(repo)},
                    strict_wire=True,
                )
                self.assertEqual(inv1.get("injectSteps"), [])
                post_bb = d_win.omega_spine.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "agy-human-tab",
                        "workspace": str(repo),
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git status"}},
                        "output": "clean",
                    },
                    strict_wire=False,
                )
                txt1 = str(post_bb.get("additionalContext") or "")
                self.assertIn("CHIMERA STIGMERGIC BLACKBOARD", txt1)
                self.assertIn("codex@win-desktop", txt1)
                self.assertIn("svhome-worker@svhome", txt1)

                # Subsequent turn with no new Blackboard posts -> 0 LLM tokens injected!
                inv2 = d_win.omega_spine.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "agy-human-tab", "workspace": str(repo)},
                    strict_wire=True,
                )
                txt2 = "".join(
                    s["systemMessage"]["systemMessage"]
                    for s in (inv2.get("injectSteps") or [])
                    if isinstance(s, dict) and isinstance(s.get("systemMessage"), dict)
                )
                self.assertEqual(txt2, "")
            finally:
                d_win.close()
                d_sv.close()

    def test_11_egress_direct_isp_sovereign_pinning_and_zero_429_blind_retry(self) -> None:
        # 1) Sovereign domain matcher
        self.assertTrue(is_sovereign_direct_host("generativelanguage.googleapis.com"))
        self.assertTrue(is_sovereign_direct_host("accounts.google.com"))
        self.assertTrue(is_sovereign_direct_host("www.gstatic.com"))
        self.assertFalse(is_sovereign_direct_host("api.github.com"))
        self.assertFalse(is_sovereign_direct_host("127.0.0.1"))

        # 2) Sovereign domains NEVER peer-hop across peer_proxy_resolver on transient connect failure
        peer_dials: list[str] = []
        proxy_pin = EgressMembraneProxy(
            listen_port=0,
            connect_attempt_timeout_s=0.08,
            custom_resolver=lambda _host: ["127.0.0.1"],
            peer_proxy_resolver=lambda: (peer_dials.append("dialed") or None),
        )
        try:
            with self.assertRaises(OSError):
                # Closed local port 1 -> fails fast, MUST NOT call peer_proxy_resolver for googleapis.com!
                proxy_pin._hedged_connect_ex(
                    "generativelanguage.googleapis.com",
                    1,
                    timeout_s=0.2,
                    allow_peer_failover=True,
                    hemisphere_mode="dual",
                )
            self.assertEqual(peer_dials, [])
            self.assertGreaterEqual(proxy_pin.stats()["sovereign_direct_pins"], 1)
        finally:
            proxy_pin.close()

        # 3) Zero-429 Blind-Retry (headerless 429 hits upstream ONCE, not 3x!) + Active 429 Circuit-Breaker
        hits = {"no_ra": 0, "short_ra": 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/429-no-ra":
                    hits["no_ra"] += 1
                    body = b'{"error":{"code":429,"status":"RESOURCE_EXHAUSTED"}}'
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/429-short-ra":
                    hits["short_ra"] += 1
                    if hits["short_ra"] == 1:
                        body = b'{"error":"transient"}'
                        self.send_response(429)
                        self.send_header("Retry-After", "0.03")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                pass

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=upstream.serve_forever, daemon=True)
        t.start()
        proxy = EgressMembraneProxy(listen_port=0, max_retries=2).start()
        p_url = urllib.parse.urlsplit(proxy.url)
        try:
            # Headerless 429 -> ZERO blind retries!
            conn = http.client.HTTPConnection(p_url.hostname, p_url.port, timeout=5)
            conn.request("GET", f"http://127.0.0.1:{upstream.server_port}/429-no-ra")
            r1 = conn.getresponse()
            r1.read()
            conn.close()
            self.assertEqual(r1.status, 429)
            self.assertEqual(hits["no_ra"], 1)
            self.assertGreaterEqual(proxy.stats()["blind_429_retries_suppressed"], 1)

            # Explicit short Retry-After (0.03s) on local non-sovereign host still rescues cleanly
            conn2 = http.client.HTTPConnection(p_url.hostname, p_url.port, timeout=5)
            conn2.request("GET", f"http://127.0.0.1:{upstream.server_port}/429-short-ra")
            r2 = conn2.getresponse()
            r2.read()
            conn2.close()
            self.assertEqual(r2.status, 200)
            self.assertEqual(hits["short_ra"], 2)

            # Active 429 cooldown circuit fails fast locally with X-Chimera-429-Circuit: OPEN (0 upstream hits!)
            proxy._domain_429_cooldown_until["127.0.0.1"] = time.monotonic() + 10.0
            conn3 = http.client.HTTPConnection(p_url.hostname, p_url.port, timeout=5)
            conn3.request("GET", f"http://127.0.0.1:{upstream.server_port}/429-no-ra")
            r3 = conn3.getresponse()
            r3.read()
            conn3.close()
            self.assertEqual(r3.status, 429)
            self.assertEqual(r3.getheader("X-Chimera-429-Circuit"), "OPEN")
            self.assertEqual(hits["no_ra"], 1)
            self.assertGreaterEqual(proxy.stats()["circuit_429_short_circuits"], 1)
        finally:
            proxy.close()
            upstream.shutdown()
            upstream.server_close()

    def test_12_trust_hygiene_timezone_alignment_and_429_score(self) -> None:
        # Aligned VN <-> UTC+7
        ok_tz = check_network_timezone_alignment(local_utc_offset_hours=7.0, detected_country="VN", proxy_env={})
        self.assertTrue(ok_tz["aligned"])
        self.assertEqual(ok_tz["warning"], "")

        # Misaligned US VPN exit <-> UTC+7 OS clock
        bad_tz = check_network_timezone_alignment(local_utc_offset_hours=7.0, detected_country="US", proxy_env={})
        self.assertFalse(bad_tz["aligned"])
        self.assertIn("mismatches real OS timezone", bad_tz["warning"])

        # External non-loopback proxy env detection
        ext_p = check_network_timezone_alignment(
            local_utc_offset_hours=7.0,
            proxy_env={"HTTPS_PROXY": "http://203.0.113.42:8080"},
        )
        self.assertTrue(len(ext_p["external_proxy_env"]) == 1)

        # QuotaShieldEngine trust_hygiene score & 429 tracking
        qs = QuotaShieldEngine(cliff_budget=4800.0)
        sov_clean = qs.oauth_sovereignty_audit(detected_country="VN", local_utc_offset_hours=7.0)
        th_clean = sov_clean["trust_hygiene"]
        self.assertEqual(th_clean["score"], 100)
        self.assertTrue(th_clean["zero_429_ok"])
        self.assertTrue(th_clean["egress_direct_isp_pin_enabled"])
        self.assertTrue(th_clean["blind_429_retry_disabled"])

        qs.record_http_429("generativelanguage.googleapis.com", retry_after_s=45.0)
        sov_hit = qs.oauth_sovereignty_audit(detected_country="US", local_utc_offset_hours=7.0)
        th_hit = sov_hit["trust_hygiene"]
        self.assertFalse(th_hit["zero_429_ok"])
        self.assertEqual(th_hit["http_429_last_5h"], 1)
        self.assertLess(th_hit["score"], 100)


if __name__ == "__main__":
    unittest.main()
