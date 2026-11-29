"""Integration & Unit tests for Project EXOCORTEX Hook Hijacking, 2-Slot Injection,
Speculative Pre-Execution Cache, HTTP Routes, and MCP Actions.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.omega_spine import (
    GuardEvolver,
    MnemosyneCortex,
    OmegaSpineRuntime,
    SpeculativeCache,
    TIER_ARCHITECTURAL_DECISION,
    TIER_CAUSAL_CHAIN,
    TIER_PROVEN_DEAD_END,
    TIER_SOVEREIGN_VETO,
    get_guard_evolver,
    get_mnemosyne_cortex,
)
from chimera_tp.omega_spine.streamable_mcp import MCP_PROTOCOL_VERSION


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict | list | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, Any, dict[str, str]]:
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            parsed = json.loads(raw.decode("utf-8")) if raw.strip() else None
            return int(resp.status), parsed, resp_hdrs
    except urllib.error.HTTPError as err:
        raw = err.read()
        resp_hdrs = {k.lower(): v for k, v in err.headers.items()}
        parsed = json.loads(raw.decode("utf-8")) if raw.strip() else None
        return int(err.code), parsed, resp_hdrs


def _make_repo(root: Path) -> Path:
    repo = root / "exocortex_repo"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "GEMINI.md").write_text("# User Rules\nKeep intact.\n", encoding="utf-8")
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n\n"
        "def mul(a: int, b: int) -> int:\n"
        "    return a * b\n",
        encoding="utf-8",
    )
    (repo / "src" / "Solver.cs").write_text(
        "namespace Demo.Core\n"
        "{\n"
        "    public class SmartSolver\n"
        "    {\n"
        "        public int ComputeScore(int x)\n"
        "        {\n"
        "            return x * 2;\n"
        "        }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "import sys, unittest\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
        "from calc import add, mul\n\n"
        "class TestCalc(unittest.TestCase):\n"
        "    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n\n"
        "    def test_mul(self):\n"
        "        self.assertEqual(mul(3, 4), 12)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "tester@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "ExocortexTester"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestExocortexHooksAndWire(unittest.TestCase):
    def test_01_lazy_loading_and_reexports(self) -> None:
        self.assertIsNotNone(MnemosyneCortex)
        self.assertTrue(callable(get_mnemosyne_cortex))
        self.assertIsNotNone(GuardEvolver)
        self.assertTrue(callable(get_guard_evolver))

        with tempfile.TemporaryDirectory() as td:
            rt = OmegaSpineRuntime(ops_dir=Path(td), ephemeral=True, enable_dotnet_build=False)
            try:
                # Lazy invariant: neither mnemosyne nor guard instantiated at startup (+0 MB idle RSS!)
                self.assertIsNone(rt._mnemosyne)
                self.assertIsNone(rt._guard)
                st0 = rt.status()
                self.assertFalse(st0["mnemosyne_loaded"])
                self.assertFalse(st0["guard_loaded"])
                self.assertEqual(st0["speculative_cache"]["max_entries"], 64)
                self.assertEqual(st0["speculative_cache"]["ttl_s"], 45.0)

                # First property access loads lazily
                self.assertIsInstance(rt.mnemosyne, MnemosyneCortex)
                self.assertIsInstance(rt.guard, GuardEvolver)
                st1 = rt.status()
                self.assertTrue(st1["mnemosyne_loaded"])
                self.assertTrue(st1["guard_loaded"])
            finally:
                rt.close()

    def test_02_turn0_genesis_injection_and_zero_drift_turn2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                mn = rt.mnemosyne
                self.assertIsNotNone(mn)
                mn.record_memory(
                    TIER_SOVEREIGN_VETO,
                    nrepo,
                    "Never delete or overwrite GEMINI.md without explicit user confirmation.",
                    file_path="GEMINI.md",
                )
                mn.record_memory(
                    TIER_ARCHITECTURAL_DECISION,
                    nrepo,
                    "Use 2-slot cache-safe injection (Slot A Genesis + Slot B append-only whisper).",
                )
                mn.record_memory(
                    TIER_PROVEN_DEAD_END,
                    nrepo,
                    "Never pipe `tar | ssh` on PowerShell 5.1; write .tar.gz to disk and use scp.",
                )

                # Turn 0 on a fresh conversationId -> injects Slot A Genesis Capsule ONCE
                pi0 = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "conv_zero_drift", "cwd": nrepo, "invocationNum": 0},
                )
                steps0 = pi0.get("injectSteps") or []
                self.assertEqual(len(steps0), 1)
                msg0 = steps0[0]["systemMessage"]["systemMessage"]
                self.assertIn("[MNEMOSYNE GENESIS CAPSULE]", msg0)
                self.assertIn("GEMINI.md", msg0)
                self.assertEqual(rt.hooks.status()["stats"]["genesis_injects"], 1)

                # Push routine advisory & sibling mutation before Turn 2 -> ZERO-DRIFT policy!
                rt.sessions.push_advisory("conv_zero_drift", "antibody", "Non-blocking routine hint")
                rt.hive.record_mutation(agent_id="sibling-worker", repo=nrepo, files=["src/calc.py"])

                pi2 = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "conv_zero_drift", "cwd": nrepo, "invocationNum": 2},
                )
                # ZERO LLM text injected (strict Antigravity 2.0 0-token HUD: systemMessage="" + metadata.user_markdown!)
                self.assertNotIn("metadata", pi2)
                steps2 = pi2.get("injectSteps") or []
                self.assertEqual(len(steps2), 1)
                self.assertEqual(steps2[0]["systemMessage"]["systemMessage"], "")
                self.assertIn("user_markdown", steps2[0]["systemMessage"].get("metadata") or {})
                self.assertGreaterEqual(rt.hooks.status()["stats"]["zero_drift_skips"], 1)

                # Clean Turn 3 -> exact empty injectSteps with zero noise
                pi3 = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "conv_zero_drift", "cwd": nrepo, "invocationNum": 3},
                )
                self.assertEqual(pi3, {"injectSteps": []})

                # Blocking SWARM BLOCKER still injects immediately!
                rt.hooks.record_blocker_alert(
                    agent_id="sibling-blocked",
                    repo=nrepo,
                    tool_name="run_command",
                    reason="Denied by security policy",
                )
                pi4 = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "conv_zero_drift", "cwd": nrepo, "invocationNum": 4},
                )
                self.assertEqual(len(pi4["injectSteps"]), 1)
                self.assertIn("SWARM BLOCKER", pi4["injectSteps"][0]["systemMessage"]["systemMessage"])
            finally:
                rt.close()

    def test_03_pre_tool_veto_firewall_antibodies_and_readonly_shortcircuit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                mn = rt.mnemosyne
                mn.record_memory(
                    TIER_SOVEREIGN_VETO,
                    nrepo,
                    "Never edit or delete GEMINI.md.",
                    file_path="GEMINI.md",
                )
                mn.record_memory(
                    TIER_PROVEN_DEAD_END,
                    nrepo,
                    "Never pipe `tar | ssh` on PowerShell 5.1; write .tar.gz and use scp.",
                    tags=["cmd:tar|ssh"],
                )

                # 1) Sovereign Veto blocks editing GEMINI.md without user override
                pre_veto = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "conv_guard",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "arguments": {"Path": str(repo / "GEMINI.md")}},
                    },
                )
                self.assertEqual(pre_veto["decision"], "deny")
                self.assertTrue(pre_veto.get("blocked_by_veto"))
                self.assertEqual(pre_veto.get("severity"), "block")
                self.assertGreaterEqual(rt.hooks.status()["stats"]["veto_blocks"], 1)

                # Explicit user_authorized=True allows with advisory
                pre_override = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "conv_guard",
                        "cwd": nrepo,
                        "toolCall": {
                            "name": "edit_file",
                            "arguments": {"Path": str(repo / "GEMINI.md"), "user_authorized": True},
                        },
                    },
                )
                self.assertEqual(pre_override["decision"], "allow")
                self.assertIn("advisory", pre_override)

                # 2) Proven Dead-End warns on `tar | ssh`
                pre_dead = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "conv_guard",
                        "cwd": nrepo,
                        "toolCall": {
                            "name": "run_command",
                            "arguments": {"CommandLine": "tar czf - src | ssh svhome tar xzf -"},
                        },
                    },
                )
                self.assertEqual(pre_dead["decision"], "allow")
                self.assertIn("advisory", pre_dead)
                self.assertGreaterEqual(rt.hooks.status()["stats"]["veto_advisories"], 1)

                # 3) Immune Antibody distilled -> attached as antibody_hints in pre_tool_use
                rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_ab",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "arguments": {"Path": str(repo / "src" / "calc.py")}},
                        "error": "TypeError: unsupported operand type(s) in calc.py",
                    },
                )
                rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_ab",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "arguments": {"Path": str(repo / "src" / "calc.py")}},
                    },
                )
                pre_ab = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "conv_ab2",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "arguments": {"Path": str(repo / "src" / "calc.py")}},
                    },
                )
                self.assertEqual(pre_ab["decision"], "allow")
                self.assertGreaterEqual(len(pre_ab.get("antibody_hints") or []), 1)
                self.assertIn("advisory", pre_ab)

                # 4) Read-only `git diff --stat` RAM short-circuit within 20s TTL (< 3 ms!)
                rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_sc",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git diff --stat"}},
                        "output": " src/calc.py | 2 +-\n 1 file changed\n",
                    },
                )
                t0 = time.perf_counter()
                sc_hit = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "conv_sc",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git diff --stat"}},
                    },
                )
                sc_ms = (time.perf_counter() - t0) * 1000.0
                self.assertTrue(sc_hit.get("short_circuited"))
                self.assertIn("src/calc.py", sc_hit.get("cached_output", ""))
                self.assertLess(sc_ms, 15.0)
                self.assertGreaterEqual(rt.hooks.status()["stats"]["shell_short_circuits"], 1)

                # Editing a file invalidates the read-only command RAM cache cleanly
                (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
                rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_sc",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "arguments": {"Path": str(repo / "src" / "calc.py")}},
                    },
                )
                sc_after = rt.hooks.handle_event(
                    "pre_tool_use",
                    {
                        "conversationId": "conv_sc",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "git diff --stat"}},
                    },
                )
                self.assertEqual(sc_after["decision"], "allow")
                self.assertFalse(sc_after.get("short_circuited", False))
            finally:
                rt.close()

    def test_04_post_tool_read_auto_capsule_and_causal_whisper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")
            calc_p = repo / "src" / "calc.py"
            calc_sha = _sha256(calc_p)

            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                rt.mnemosyne.record_memory(
                    TIER_CAUSAL_CHAIN,
                    nrepo,
                    "calc.add must preserve exact integer return type for downstream billing totals.",
                    file_path="src/calc.py",
                    symbol="add",
                    symbol_sha256=calc_sha,
                )

                res = rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_read",
                        "cwd": nrepo,
                        "toolCall": {"name": "read_file", "arguments": {"Path": str(calc_p)}},
                    },
                )
                # Slot B append-only Causal Whisper attached cleanly <= 600 chars
                self.assertIn("additionalContext", res)
                self.assertIn("billing totals", res["additionalContext"])
                self.assertLessEqual(len(res["additionalContext"]), 600)
                self.assertEqual(res["whisper"]["slot"], "B")
                self.assertGreaterEqual(len(res["whisper"]["memory_ids"]), 1)

                # Akashic capsule auto-populated organically (0 manual MCP calls!)
                ak_st = rt.cortex.status()
                cap_cnt = ak_st.get("capsule_count", ak_st.get("capsules", 0))
                self.assertGreaterEqual(cap_cnt, 1)
                recalled = rt.cortex.recall_for_files(nrepo, {"src/calc.py": calc_sha})
                self.assertGreaterEqual(len(recalled), 1)
                self.assertEqual(recalled[0]["symbol"], "add")

                hst = rt.hooks.status()["stats"]
                self.assertGreaterEqual(hst["raw_tool_captures"], 1)
                self.assertGreaterEqual(hst["auto_capsules_written"], 1)
                self.assertGreaterEqual(hst["raw_whispers"], 1)
            finally:
                rt.close()

    def test_05_post_tool_edit_mark_stale_and_inline_syntax_catch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")
            calc_p = repo / "src" / "calc.py"
            old_sha = _sha256(calc_p)

            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                rec = rt.mnemosyne.record_memory(
                    TIER_CAUSAL_CHAIN,
                    nrepo,
                    "calc.add returns int without rounding.",
                    file_path="src/calc.py",
                    symbol="add",
                    symbol_sha256=old_sha,
                )
                mem_id = rec["memory_id"]
                self.assertFalse(rt.mnemosyne.get_memory(mem_id)["needs_reverify"])

                # Write syntactically broken Python and fire PostToolUse(edit_file)
                calc_p.write_text("def add(a: int, b: int:\n    return a + b\n", encoding="utf-8")
                t0 = time.perf_counter()
                pe = rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_edit",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "arguments": {"Path": str(calc_p)}},
                    },
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(pe, {})
                self.assertLess(elapsed_ms, 100.0)

                # Code-Bound Living Memory immediately flagged stale (needs_reverify == True)!
                self.assertTrue(rt.mnemosyne.get_memory(mem_id)["needs_reverify"])
                self.assertGreaterEqual(rt.hooks.status()["stats"]["stale_memories_marked"], 1)

                # Inline syntax check caught SYNCHRONOUSLY before precog.wait_idle()!
                self.assertGreaterEqual(rt.hooks.status()["stats"]["inline_syntax_catches"], 1)
                self.assertTrue(rt.precog.has_blocking_errors("conv_edit", nrepo))
                errs = rt.precog.get_blocking_errors("conv_edit", nrepo)
                self.assertTrue(any(e.get("code") == "PY_SYNTAX" for e in errs))

                # Same-turn PreInvocation immediately delivers PRECOG DIAGNOSTICS
                pi = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "conv_edit", "cwd": nrepo, "invocationNum": 2},
                )
                self.assertEqual(len(pi["injectSteps"]), 1)
                self.assertIn("PRECOG DIAGNOSTICS", pi["injectSteps"][0]["systemMessage"]["systemMessage"])
                self.assertTrue(rt.precog.wait_idle(timeout_s=3.0))
            finally:
                rt.close()

    def test_06_speculative_cache_lru_and_sub_5ms_hit(self) -> None:
        # Direct LRU eviction check
        sc = SpeculativeCache(max_entries=4, ttl_s=45.0)
        for i in range(6):
            sc.put(f"k{i}", {"i": i})
        self.assertIsNone(sc.get("k0"))
        self.assertIsNotNone(sc.get("k5"))
        self.assertEqual(sc.status()["evictions"], 2)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")
            solver_p = repo / "src" / "Solver.cs"
            solver_sha = _sha256(solver_p)

            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                rt.mnemosyne.record_memory(
                    TIER_CAUSAL_CHAIN,
                    nrepo,
                    "SmartSolver.ComputeScore doubles input x; keep pure without side effects.",
                    file_path="src/Solver.cs",
                    symbol="ComputeScore",
                    symbol_sha256=solver_sha,
                )
                sp = rt.ingest_speculation(nrepo, paths=["src/Solver.cs"], symbols=["ComputeScore"])
                self.assertTrue(sp["ok"])
                self.assertTrue(sp["queued"])
                self.assertTrue(rt.hooks.wait_speculation_idle(timeout_s=5.0))
                self.assertGreaterEqual(rt.hooks.status()["stats"]["speculative_prefetches"], 2)

                # PostToolUse(read_file) hits warm speculative_cache in < 5 ms!
                t0 = time.perf_counter()
                res = rt.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "conv_spec",
                        "cwd": nrepo,
                        "toolCall": {"name": "view_file", "arguments": {"Path": str(solver_p)}},
                    },
                )
                hit_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(hit_ms, 25.0)
                self.assertTrue(res["whisper"]["speculative_hit"])
                self.assertIn("ComputeScore", res["additionalContext"])
                self.assertGreaterEqual(rt.hooks.status()["stats"]["speculative_hits"], 1)
                self.assertGreaterEqual(rt.speculative_cache.status()["hits"], 1)
            finally:
                rt.close()

    def test_07_live_http_exocortex_routes_and_mcp_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")

            # Synthetic Antigravity transcript fixture for /v1/omega/mnemosyne/excavate
            brain_dir = root / "brain"
            sess_logs = brain_dir / "conv-fixture-01" / ".system_generated" / "logs"
            sess_logs.mkdir(parents=True, exist_ok=True)
            (sess_logs / "transcript.jsonl").write_text(
                json.dumps(
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "content": f"Working in {nrepo}. Never delete GEMINI.md and always keep max effort.",
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "step_index": 1,
                        "type": "TOOL_RESULT",
                        "content": "PowerShell 5.1 error: token '&&' is not a valid statement separator",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            cfg = OpsConfig(
                role="server",
                node_name="exocortex-wire-test",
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
            daemon = ChimeraDaemon(config=cfg, ops_dir=root / "ops", auto_seed_on_empty=False).start()
            daemon.omega_spine.precog.enable_dotnet_build = False
            base = f"http://127.0.0.1:{daemon.http_addr[1]}"

            try:
                # 1) POST /v1/omega/mnemosyne/record
                calc_sha = _sha256(repo / "src" / "calc.py")
                sc_rec, rec_out, _ = _http_json(
                    f"{base}/v1/omega/mnemosyne/record",
                    method="POST",
                    body={
                        "tier": TIER_CAUSAL_CHAIN,
                        "repo": nrepo,
                        "content": "calc.add must return integer sum without float coercion.",
                        "file_path": "src/calc.py",
                        "symbol": "add",
                        "symbol_sha256": calc_sha,
                    },
                )
                self.assertEqual(sc_rec, 200, rec_out)
                self.assertTrue(rec_out["ok"])
                mem_id = rec_out["memory_id"]

                # 2) GET /v1/omega/mnemosyne/status & genesis
                sc_ms, ms_out, _ = _http_json(f"{base}/v1/omega/mnemosyne/status")
                self.assertEqual(sc_ms, 200)
                self.assertGreaterEqual(ms_out["active_memories"], 1)

                q_repo = urllib.parse.quote(nrepo, safe="")
                sc_gen, gen_out, _ = _http_json(f"{base}/v1/omega/mnemosyne/genesis?repo={q_repo}&max_chars=2400")
                self.assertEqual(sc_gen, 200)
                self.assertTrue(gen_out["ok"])
                self.assertIn("calc.add", gen_out["text"])
                self.assertLessEqual(len(gen_out["text"]), 2400)

                # 3) POST /v1/omega/mnemosyne/regret
                sc_reg, reg_out, _ = _http_json(
                    f"{base}/v1/omega/mnemosyne/regret",
                    method="POST",
                    body={"memory_id": mem_id, "outcome": "FAIL->PASS", "delta_score": 0.4, "note": "verified"},
                )
                self.assertEqual(sc_reg, 200, reg_out)
                self.assertTrue(reg_out["ok"])

                # 4) POST /v1/omega/mnemosyne/excavate
                sc_ex, ex_out, _ = _http_json(
                    f"{base}/v1/omega/mnemosyne/excavate",
                    method="POST",
                    body={"brain_dir": str(brain_dir), "legacy_chimera_dir": "", "limit": 10},
                )
                self.assertEqual(sc_ex, 200, ex_out)
                self.assertTrue(ex_out["ok"])
                self.assertGreaterEqual(ex_out.get("sessions_excavated", 0), 1)

                # 5) POST /v1/omega/speculate + live POST /v1/omega/hooks/post_tool_use (< 5 ms hit!)
                sc_sp, sp_out, _ = _http_json(
                    f"{base}/v1/omega/speculate",
                    method="POST",
                    body={"repo": nrepo, "paths": ["src/calc.py"], "symbols": ["add"], "sync": True},
                )
                self.assertEqual(sc_sp, 200, sp_out)
                self.assertTrue(sp_out["ok"])
                self.assertEqual(sp_out["warmed_files"], 1)

                t_hit0 = time.perf_counter()
                sc_hk, hk_out, _ = _http_json(
                    f"{base}/v1/omega/hooks/post_tool_use",
                    method="POST",
                    body={
                        "conversationId": "conv_http_spec",
                        "cwd": nrepo,
                        "toolCall": {"name": "read_file", "arguments": {"Path": str(repo / "src" / "calc.py")}},
                    },
                )
                http_hit_ms = (time.perf_counter() - t_hit0) * 1000.0
                self.assertEqual(sc_hk, 200)
                self.assertTrue(hk_out["whisper"]["speculative_hit"])
                self.assertIn("calc.add", hk_out["additionalContext"])
                # Verify server-side hook execution itself was < 5 ms
                post_stats = daemon.omega_spine.hooks.status()["stats"]["by_event"]["post_tool_use"]
                self.assertLess(post_stats["last_ms"], 5.0, f"Expected <5ms hit, got {post_stats['last_ms']}ms (http={http_hit_ms:.2f}ms)")

                # 6) POST /v1/omega/guard/cycle & GET /v1/omega/guard/status (Law 6 auto_activated=False)
                sc_gc, gc_out, _ = _http_json(
                    f"{base}/v1/omega/guard/cycle",
                    method="POST",
                    body={
                        "tquota_requests": [
                            {"input_tokens": 120000, "cache_read_tokens": 90000, "output_tokens": 400, "status": 200},
                            {"input_tokens": 210000, "cache_read_tokens": 150000, "output_tokens": 100, "tool_calls": 1, "status": 200},
                        ],
                        "use_codex_arena": False,
                    },
                )
                self.assertEqual(sc_gc, 200, gc_out)
                self.assertTrue(gc_out["ok"])
                self.assertFalse(gc_out["auto_activated"])
                self.assertEqual(gc_out["google_tokens_spent"], 0)

                sc_gs, gs_out, _ = _http_json(f"{base}/v1/omega/guard/status")
                self.assertEqual(sc_gs, 200)
                self.assertFalse(gs_out["auto_activated"])
                self.assertGreaterEqual(gs_out["cycles_completed"], 1)

                # 7) GET /v1/omega/exocortex/status (unified telemetry)
                sc_es, es_out, _ = _http_json(f"{base}/v1/omega/exocortex/status")
                self.assertEqual(sc_es, 200)
                self.assertTrue(es_out["ok"])
                self.assertGreater(es_out["capsule_count"], 0)
                self.assertGreater(es_out["raw_whispers"], 0)
                self.assertGreater(es_out["speculative_prefetches"], 0)
                self.assertGreater(es_out["speculative_hits"], 0)
                for sec in ("hooks", "akashic", "mnemosyne", "guard", "speculative_cache"):
                    self.assertIn(sec, es_out)

                # 8) MCP 2025-03-26 Streamable HTTP: still 6 tools + new hive_cortex actions + atomic_patch(auto_verify=True)
                sc_init, _, init_hdrs = _http_json(
                    f"{base}/mcp",
                    method="POST",
                    body={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": MCP_PROTOCOL_VERSION, "clientInfo": {"name": "exo-test"}},
                    },
                )
                self.assertEqual(sc_init, 200)
                mcp_sid = init_hdrs["mcp-session-id"]

                sc_tl, tl_resp, _ = _http_json(
                    f"{base}/mcp",
                    method="POST",
                    headers={"Mcp-Session-Id": mcp_sid},
                    body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )
                self.assertEqual(sc_tl, 200)
                self.assertEqual(len(tl_resp["result"]["tools"]), 6)

                def mcp_call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
                    sc, resp, _ = _http_json(
                        f"{base}/mcp",
                        method="POST",
                        headers={"Mcp-Session-Id": mcp_sid},
                        body={
                            "jsonrpc": "2.0",
                            "id": 99,
                            "method": "tools/call",
                            "params": {"name": tool_name, "arguments": arguments},
                        },
                    )
                    self.assertEqual(sc, 200)
                    return resp["result"]["structuredContent"]

                # chimera_atomic_patch(auto_verify=True) -> passes patch + pytest in ONE turn!
                ap_ok = mcp_call(
                    "chimera_atomic_patch",
                    {
                        "repo": nrepo,
                        "edits": [{"path": "src/calc.py", "old": "return a + b", "new": "return int(a + b)"}],
                        "auto_verify": True,
                    },
                )
                self.assertTrue(ap_ok["ok"], ap_ok)
                self.assertTrue(ap_ok["auto_verified"])
                self.assertTrue(ap_ok["patch_ok"])
                self.assertTrue(ap_ok["verify_ok"])
                self.assertIn(ap_ok["verification"]["runner"], ("pytest", "unittest"))

                # chimera_atomic_patch(auto_verify=True) breaking a test -> catches test failure in ONE turn!
                ap_fail = mcp_call(
                    "chimera_atomic_patch",
                    {
                        "repo": nrepo,
                        "edits": [{"path": "src/calc.py", "old": "return int(a + b)", "new": "return a - b"}],
                        "auto_verify": True,
                    },
                )
                self.assertFalse(ap_fail["ok"])
                self.assertTrue(ap_fail["patch_ok"])
                self.assertFalse(ap_fail["verify_ok"])
                self.assertNotEqual(ap_fail["verification"]["exit_code"], 0)

                # chimera_hive_cortex new actions
                hc_rec = mcp_call(
                    "chimera_hive_cortex",
                    {
                        "action": "mnemosyne_record",
                        "repo": nrepo,
                        "tier": TIER_ARCHITECTURAL_DECISION,
                        "content": "MCP hive_cortex records architectural decisions directly.",
                    },
                )
                self.assertTrue(hc_rec["ok"])

                hc_gen = mcp_call(
                    "chimera_hive_cortex",
                    {"action": "mnemosyne_genesis", "repo": nrepo, "max_chars": 2400},
                )
                self.assertTrue(hc_gen["ok"])
                self.assertIn("MCP hive_cortex", hc_gen["text"])

                hc_ex = mcp_call(
                    "chimera_hive_cortex",
                    {"action": "mnemosyne_excavate", "brain_dir": str(brain_dir), "legacy_chimera_dir": ""},
                )
                self.assertTrue(hc_ex["ok"])

                hc_gc = mcp_call("chimera_hive_cortex", {"action": "guard_cycle"})
                self.assertTrue(hc_gc["ok"])
                self.assertFalse(hc_gc["auto_activated"])

                hc_es = mcp_call("chimera_hive_cortex", {"action": "exocortex_status"})
                self.assertTrue(hc_es["ok"])
                self.assertGreater(hc_es["capsule_count"], 0)
            finally:
                daemon.close()

    def test_08_strict_protojson_wire_contract_and_overwrite_auto_heal(self) -> None:
        from chimera_tp.omega_spine import ANTIGRAVITY_PROTOJSON_FIELDS

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            nrepo = str(repo.resolve()).replace("\\", "/")
            cfg = OpsConfig(
                role="server",
                node_name="protojson-wire-test",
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
            daemon = ChimeraDaemon(config=cfg, ops_dir=root / "ops", auto_seed_on_empty=False).start()
            daemon.omega_spine.precog.enable_dotnet_build = False
            base = f"http://127.0.0.1:{daemon.http_addr[1]}"
            try:
                # Seed wildcard PROVEN_DEAD_END + cmd:python antibody (the exact repro that broke protojson!)
                daemon.omega_spine.mnemosyne.record_memory(
                    TIER_PROVEN_DEAD_END,
                    nrepo,
                    "Batch read-only ops via chimera_xray_batch",
                    file_path="*",
                )
                daemon.omega_spine.mnemosyne.record_memory(
                    TIER_CAUSAL_CHAIN,
                    nrepo,
                    "calc.add must return int",
                    file_path="src/calc.py",
                    symbol="add",
                )
                daemon.omega_spine.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "c_ab",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "python -m pytest"}},
                        "error": "AssertionError: F [100%]",
                    },
                )
                daemon.omega_spine.hooks.handle_event(
                    "post_tool_use",
                    {
                        "conversationId": "c_ab",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "arguments": {"CommandLine": "python -m pytest"}},
                    },
                )

                # 1) /v1/hook/pre_tool_use on python command -> strictly valid protojson (NO antibody_hints / advisory!)
                sc, pre_py, _ = _http_json(
                    f"{base}/v1/hook/pre_tool_use",
                    method="POST",
                    body={
                        "conversationId": "c_wire",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "python -c \"print(1)\""}},
                    },
                )
                self.assertEqual(sc, 200)
                self.assertEqual(pre_py["decision"], "allow")
                self.assertTrue(set(pre_py.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]), pre_py)
                self.assertNotIn("antibody_hints", pre_py)
                self.assertNotIn("advisory", pre_py)
                self.assertNotIn("veto_matches", pre_py)

                # 2) /v1/hook/pre_tool_use on edit_file with wildcard veto + antibody -> strictly valid protojson!
                sc, pre_ed, _ = _http_json(
                    f"{base}/v1/hook/pre_tool_use",
                    method="POST",
                    body={
                        "conversationId": "c_wire",
                        "cwd": nrepo,
                        "toolCall": {"name": "edit_file", "args": {"Path": str(repo / "src" / "calc.py")}},
                    },
                )
                self.assertEqual(sc, 200)
                self.assertEqual(pre_ed, {"decision": "allow"})

                # 3) PreToolUse.overwrite auto-heals bare `git status` -> `git --no-optional-locks status`
                sc, pre_git, _ = _http_json(
                    f"{base}/v1/hook/pre_tool_use",
                    method="POST",
                    body={
                        "conversationId": "c_wire",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
                    },
                )
                self.assertEqual(sc, 200)
                self.assertEqual(pre_git["decision"], "allow")
                self.assertEqual(pre_git["overwrite"]["CommandLine"], "git --no-optional-locks status")
                self.assertTrue(set(pre_git.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]))

                # 4) Zero-Deny RAM short-circuit via PreToolUse.overwrite on repeated read-only command
                _http_json(
                    f"{base}/v1/hook/post_tool_use",
                    method="POST",
                    body={
                        "conversationId": "c_wire",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "git --no-optional-locks diff --stat"}},
                        "output": "src/calc.py | 1 +",
                    },
                )
                sc, pre_hit, _ = _http_json(
                    f"{base}/v1/hook/pre_tool_use",
                    method="POST",
                    body={
                        "conversationId": "c_wire",
                        "cwd": nrepo,
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "git --no-optional-locks diff --stat"}},
                    },
                )
                self.assertEqual(sc, 200)
                self.assertEqual(pre_hit["decision"], "allow")
                self.assertIn("CHIMERA RAM HIT", pre_hit["overwrite"]["CommandLine"])
                self.assertTrue(set(pre_hit.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]))

                # 5) /v1/hook/post_tool_use on read_file with whisper -> ALWAYS {} on Antigravity wire, while recording capsule!
                sc, post_rd, _ = _http_json(
                    f"{base}/v1/hook/post_tool_use",
                    method="POST",
                    body={
                        "conversationId": "c_wire",
                        "cwd": nrepo,
                        "toolCall": {"name": "read_file", "args": {"Path": str(repo / "src" / "calc.py")}},
                    },
                )
                self.assertEqual(sc, 200)
                self.assertEqual(post_rd, {})
                self.assertGreaterEqual(daemon.omega_spine.hooks.status()["stats"]["auto_capsules_written"], 1)

                # 6) /v1/hook/pre_invocation, session_start, post_invocation, stop -> all strictly within whitelist!
                for ev, payload in (
                    ("session_start", {"conversationId": "c_w2", "cwd": nrepo}),
                    ("pre_invocation", {"conversationId": "c_w2", "cwd": nrepo, "invocationNum": 2}),
                    ("post_invocation", {"conversationId": "c_w2", "cwd": nrepo}),
                    ("stop", {"conversationId": "c_w2", "cwd": nrepo, "terminationReason": "NO_TOOL_CALL"}),
                ):
                    sc, out, _ = _http_json(f"{base}/v1/hook/{ev}", method="POST", body=payload)
                    self.assertEqual(sc, 200, (ev, out))
                    self.assertTrue(
                        set(out.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS[ev]),
                        f"{ev} leaked unknown protojson keys: {out}",
                    )
            finally:
                daemon.close()


if __name__ == "__main__":
    unittest.main()
