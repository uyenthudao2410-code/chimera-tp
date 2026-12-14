"""Comprehensive tests for CHIMERA Omega-Spine Combo A + B + C Breakthroughs.

Covers:
  - Combo A1: Anti-Spill Wire-Shaper (`chimera_xray_batch` stays under inline limit, 0 output.txt spill).
  - Combo A2: Cerebellar Efference Copy (suppresses self-echo HotSave, strips `Xs ago` clock drift,
              deduplicates big-file symbol maps, and filters cross-repo antibodies in SessionStart).
  - Combo B : Cross-File Static Contract Gate (`MISSING_SUBMODULE_IMPORT`, `INVALID_KWARG`,
              `MISSING_METHOD`, `SUSPECT_DICT_KEY`) in RAM inside `chimera_atomic_patch`.
  - Combo C1: Zero-Downtime Cryo Hot-Graft Reload (`POST /v1/omega/hot-reload` preserving 5h quota + leases)
              & WinError 1224 (user-mapped section) Shield on native `edit_file`.
  - Combo C2: Autophagy Hook-ATP Auditor (`audit_hook_atp` flagging parasitic duplicate hooks, Law-6)
              & Priority Foreground Quota Auctioneer (`auction_quota` protecting interactive sessions).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest import mock
import urllib.parse
import urllib.request
from pathlib import Path

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine.contract_gate import check_python_contracts
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine
from chimera_tp.omega_spine.serial_coroner import audit_hook_atp, format_hook_atp_markdown
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS


def _make_contract_repo(root: Path) -> Path:
    repo = root / "contract_repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / "pkg").mkdir(parents=True, exist_ok=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "models.py").write_text(
        "from dataclasses import dataclass\n\n"
        "@dataclass\n"
        "class OpsCfg:\n"
        "    dashboard_bind: str = '127.0.0.1:0'\n"
        "    beam_port: int = 0\n\n"
        "class DemoDaemon:\n"
        "    def __init__(self, cfg: OpsCfg) -> None:\n"
        "        self.cfg = cfg\n"
        "    def start(self) -> 'DemoDaemon':\n"
        "        return self\n"
        "    def close(self) -> None:\n"
        "        pass\n\n"
        "def fetch_trails() -> list[dict]:\n"
        "    scored = []\n"
        "    scored.append({'path': 'a.py', 'strength': 0.9, 'coedit_count': 3})\n"
        "    return scored\n",
        encoding="utf-8",
    )
    # Create a large synthetic module (>90 functions) for Anti-Spill Wire-Shaper & Big-File Map testing
    big_lines = [f"def sym_func_{i}(arg_{i}: int) -> int:\n    return arg_{i} + {i}\n" for i in range(120)]
    (repo / "pkg" / "huge_mod.py").write_text("\n".join(big_lines) + "\n", encoding="utf-8")
    return repo


class TestOmegaComboABC(unittest.TestCase):
    def test_01_anti_spill_wire_shaper_compacts_huge_xray_batch_and_keeps_small_untouched(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_contract_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True)
            try:
                # Small batch -> untouched (no wire_shaped flag)
                small = rt.mcp.call_tool("chimera_xray_batch", {
                    "repo": str(repo),
                    "ops": [{"op": "outline", "path": "pkg/models.py"}],
                })
                self.assertTrue(small["ok"])
                self.assertNotIn("wire_shaped", small)
                self.assertIn("symbols", small["results"][0])

                # Huge multi-outline batch forced under tight 4096B inline cap -> automatically shaped!
                big = rt.mcp.call_tool("chimera_xray_batch", {
                    "repo": str(repo),
                    "max_response_bytes": 4096,
                    "ops": [
                        {"op": "outline", "path": "pkg/huge_mod.py"},
                        {"op": "outline", "path": "pkg/huge_mod.py"},
                    ],
                })
                self.assertTrue(big["ok"])
                self.assertTrue(big.get("wire_shaped"))
                self.assertLess(big["wire_bytes_after"], big["wire_bytes_before"])
                self.assertLessEqual(big["wire_bytes_after"], 4096)
                self.assertIn("symbols_compact", big["results"][0])
            finally:
                rt.close()

    # This case exercises the legacy inline hint. The default deferred path
    # is covered by test_hook_zero_scan_accel and the Wave 3B hygiene suite.
    @mock.patch.dict("os.environ", {"CHIMERA_STRICT_PREINVOCATION_HYGIENE": "0"})
    def test_02_cerebellar_efference_copy_and_repo_scoped_session_start(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_contract_repo(root)
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True)
            try:
                # Seed a cross-repo antibody (foreign repo) + same-repo WinError 1224 antibody
                rt.cortex.record_tool_outcome(
                    "c-foreign",
                    "C:/Users/Admin/.t3/scratch/other-repo",
                    "edit_file",
                    {"Path": "C:/Users/Admin/.t3/scratch/other-repo/dashboard.py"},
                    False,
                    error="foreign error signature xyz",
                )
                rt.cortex.record_tool_outcome(
                    "c-foreign",
                    "C:/Users/Admin/.t3/scratch/other-repo",
                    "edit_file",
                    {"Path": "C:/Users/Admin/.t3/scratch/other-repo/dashboard.py"},
                    True,
                    diff_hint="Fixed foreign",
                )
                ss = rt.hooks.handle_event("session_start", {"conversationId": "c1", "workspace": str(repo)})
                ss_msg = ss["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertNotIn("foreign error signature xyz", ss_msg)

                # Agent writes pkg/models.py via atomic_patch -> Efference Copy suppresses HotSave self-echo!
                rt.mcp.call_tool("chimera_atomic_patch", {
                    "repo": str(repo),
                    "conversation_id": "c1",
                    "edits": [{"path": "pkg/models.py", "old": "beam_port: int = 0", "new": "beam_port: int = 1"}],
                })
                # External human writes pkg/human_note.py
                (repo / "pkg" / "human_note.py").write_text("def human_fn():\n    return 42\n", encoding="utf-8")

                # First pre_invocation on short prompt sees human_note.py (NOT self-written models.py!) and NO `Xs ago`
                pi1 = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "c1", "workspace": str(repo), "lastUserInput": "check this"},
                )
                msg1 = pi1["injectSteps"][0]["systemMessage"]["systemMessage"] if pi1["injectSteps"] else ""
                self.assertIn("HotSave=pkg/human_note.py", msg1)
                self.assertNotIn("HotSave=pkg/models.py", msg1)
                self.assertNotIn("s ago)", msg1)

                # Repeated pre_invocation on SAME user turn does NOT spam HotSave again!
                pi2 = rt.hooks.handle_event(
                    "pre_invocation",
                    {"conversationId": "c1", "workspace": str(repo), "lastUserInput": "check this"},
                )
                msg2 = pi2["injectSteps"][0]["systemMessage"]["systemMessage"] if pi2["injectSteps"] else ""
                self.assertNotIn("STIGMERGIC TELEPATHY FOCUS", msg2)

                # Big-file symbol map emitted AT MOST ONCE per file per session
                q1 = rt.hooks._queue_bigfile_map("c1", "pkg/huge_mod.py", "sha1", "map-text")
                q2 = rt.hooks._queue_bigfile_map("c1", "pkg/huge_mod.py", "sha2", "map-text-v2")
                self.assertTrue(q1)
                self.assertFalse(q2)
                self.assertGreaterEqual(rt.hooks.status()["stats"]["efference_copy_suppressions"], 1)
            finally:
                rt.close()

    def test_03_cross_file_static_contract_gate_catches_all_4_real_bug_classes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_contract_repo(root)
            buggy_src = (
                "import urllib.request\n"
                "from pkg.models import OpsCfg, DemoDaemon, fetch_trails\n\n"
                "def broken() -> None:\n"
                "    q = urllib.parse.quote('hello')\n"
                "    cfg = OpsCfg(http_port=0)\n"
                "    d = DemoDaemon(cfg).start()\n"
                "    d.stop()\n"
                "    trails = fetch_trails()\n"
                "    for item in trails:\n"
                "        _ = item.get('rel_path')\n"
            )
            res = check_python_contracts(repo, {"pkg/caller.py": buggy_src})
            self.assertFalse(res["ok"])
            codes = {d["code"] for d in res["diagnostics"]}
            self.assertIn("MISSING_SUBMODULE_IMPORT", codes)
            self.assertIn("INVALID_KWARG", codes)
            self.assertIn("MISSING_METHOD", codes)
            self.assertIn("SUSPECT_DICT_KEY", codes)
            # Check helpful synonym suggestion stop -> close
            meth_diag = next(d for d in res["diagnostics"] if d["code"] == "MISSING_METHOD")
            self.assertIn("close", meth_diag["fix_hint"])

            # Verify strict mode inside chimera_atomic_patch blocks disk write BEFORE touching disk!
            rt = OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True)
            try:
                rejected = rt.mcp.call_tool("chimera_atomic_patch", {
                    "repo": str(repo),
                    "contract_gate": "strict",
                    "edits": [{"path": "pkg/caller.py", "content": buggy_src}],
                })
                self.assertFalse(rejected["ok"])
                self.assertEqual(rejected["stage"], "contract_gate")
                self.assertEqual(rejected["written"], [])
                self.assertFalse((repo / "pkg" / "caller.py").exists())

                # Clean version passes strict gate and writes cleanly!
                clean_src = (
                    "import urllib.parse\n"
                    "import urllib.request\n"
                    "from pkg.models import OpsCfg, DemoDaemon, fetch_trails\n\n"
                    "def working() -> None:\n"
                    "    _ = urllib.parse.quote('hello')\n"
                    "    cfg = OpsCfg(dashboard_bind='127.0.0.1:0')\n"
                    "    d = DemoDaemon(cfg).start()\n"
                    "    d.close()\n"
                    "    trails = fetch_trails()\n"
                    "    for item in trails:\n"
                    "        _ = item.get('path')\n"
                )
                accepted = rt.mcp.call_tool("chimera_atomic_patch", {
                    "repo": str(repo),
                    "contract_gate": "strict",
                    "edits": [{"path": "pkg/caller.py", "content": clean_src}],
                })
                self.assertTrue(accepted["ok"])
                self.assertIn("pkg/caller.py", accepted["written"])
            finally:
                rt.close()

    def test_04_cryo_hot_graft_reload_win1224_shield_and_quota_auctioneer(self) -> None:
        now = [20_000.0]
        qs1 = QuotaShieldEngine(
            cliff_budget=20.0,
            enable_bios_coupling=False,
            clock=lambda: now[0],
            mono_clock=lambda: now[0],
        )
        qs1.register_client_harness("antigravity@2.37.0", cid="fg-1")
        qs1.mark_foreground_interaction("fg-1", repo="/repo")
        for i in range(13):  # Push past 60% AMBER (13/20 = 65%)
            qs1.record_pre_tool_use(cid="fg-1", repo="/repo", tool_name="edit_file", args={"Path": f"f{i}.py"})
        qs1.record_post_invocation(cid="fg-1", repo="/repo", trajectory_chars=40_000)

        # Auctioneer: Foreground session gets Priority-1 allow=True; background multi-worker gets paused!
        fg_auc = qs1.auction_quota(cid="fg-1", win_commit_pct=78.5)
        bg_auc = qs1.auction_quota(cid="bg-worker-7", requested_workers=2, win_commit_pct=78.5)
        self.assertTrue(fg_auc["allow"])
        self.assertEqual(fg_auc["priority"], 1)
        self.assertEqual(fg_auc["throttle_ms"], 0)
        self.assertFalse(bg_auc["allow"])
        self.assertGreaterEqual(bg_auc["throttle_ms"], 2500)

        # Cryo export -> import preserves 5h weight & harness buckets bit-exact
        cryo = qs1.export_cryo_state()
        qs2 = QuotaShieldEngine(
            cliff_budget=20.0,
            enable_bios_coupling=False,
            clock=lambda: now[0] + 2.0,
            mono_clock=lambda: now[0] + 2.0,
        )
        thaw = qs2.import_cryo_state(cryo)
        self.assertTrue(thaw["ok"])
        self.assertAlmostEqual(qs2.status()["used_5h"], 13.0, places=1)
        self.assertEqual(qs2.harness_seismograph()["active_client_tag"], "antigravity@2.37.0")

        # WinError 1224 shield on native edit_file + live HTTP Cryo Hot-Graft Reload & Auctioneer
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_contract_repo(root)
            cfg = OpsConfig(
                role="server",
                node_name="combo-abc-test",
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
                # Seed WinError 1224 antibody and verify pre_tool_use advisory
                daemon.omega_spine.cortex.record_tool_outcome(
                    "c-win",
                    str(repo),
                    "edit_file",
                    {"Path": str(repo / "pkg" / "models.py")},
                    False,
                    error="open pkg/models.py: The requested operation cannot be performed on a file with a user-mapped section open.",
                )
                daemon.omega_spine.cortex.record_tool_outcome(
                    "c-win",
                    str(repo),
                    "edit_file",
                    {"Path": str(repo / "pkg" / "models.py")},
                    True,
                    diff_hint="Fixed via chimera_atomic_patch",
                )
                pre = daemon.omega_spine.hooks.handle_event(
                    "pre_tool_use",
                    {"conversationId": "c-win", "workspace": str(repo), "toolName": "edit_file", "tool_input": {"Path": "pkg/models.py"}},
                )
                self.assertIn("win1224_advisory", pre)
                self.assertIn("chimera_atomic_patch", pre["win1224_advisory"])

                # Seed quota event + Hive lease, then test live POST /v1/omega/hot-reload (dry_run & real swap!)
                daemon.omega_spine.quota_shield.record_pre_tool_use(cid="live-fg", repo=str(repo), tool_name="edit_file", args={"Path": "pkg/models.py"})
                daemon.omega_spine.hive.acquire_lease(agent_id="live-fg", repo=str(repo), files=["pkg/models.py"])
                base = f"http://127.0.0.1:{daemon.http_addr[1]}"

                req_dry = urllib.request.Request(
                    f"{base}/v1/omega/hot-reload",
                    data=json.dumps({"dry_run": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req_dry, timeout=10.0) as r:
                    dry_js = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(dry_js["ok"])
                    self.assertTrue(dry_js["dry_run"])

                req_swap = urllib.request.Request(
                    f"{base}/v1/omega/hot-reload",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req_swap, timeout=15.0) as r:
                    swap_js = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(swap_js["ok"])
                    self.assertTrue(swap_js["swapped"])
                    self.assertGreaterEqual(swap_js["leases_restored"], 1)
                    self.assertGreaterEqual(swap_js["quota_thaw"]["restored_events"], 1)

                # Test POST /v1/omega/quota/auction on the hot-reloaded runtime
                req_auc = urllib.request.Request(
                    f"{base}/v1/omega/quota/auction",
                    data=json.dumps({"cid": "bg-w", "role": "background", "win_commit_pct": 80.0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req_auc, timeout=10.0) as r:
                    auc_js = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(auc_js["ok"])
                    self.assertFalse(auc_js["allow"])
            finally:
                daemon.close()

    def test_05_autophagy_hook_atp_auditor_flags_parasitic_duplicate_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            brain = root / "brain"
            tpath = brain / "conv-atp-01" / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True, exist_ok=True)
            events = [
                {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "[CHIMERA Omega-Spine] Workspace: e:/demo | hook SessionStart"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": '"app.py"'}}]},
                {"step_index": 2, "type": "SYSTEM_MESSAGE", "content": "[STIGMERGIC TELEPATHY FOCUS]: HotSave=foo.py (0s ago) | Symbols: fn@L1"},
                {"step_index": 3, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": '"other.py"'}}]},
                {"step_index": 4, "type": "SYSTEM_MESSAGE", "content": "[STIGMERGIC TELEPATHY FOCUS]: HotSave=foo.py (25s ago) | Symbols: fn@L1"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": '"third.py"'}}]},
                {"step_index": 6, "type": "SYSTEM_MESSAGE", "content": "[STIGMERGIC TELEPATHY FOCUS]: HotSave=foo.py (49s ago) | Symbols: fn@L1"},
                {"step_index": 7, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": '"fourth.py"'}}]},
            ]
            tpath.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

            rep = audit_hook_atp(brain_dir=brain, limit=5)
            self.assertTrue(rep["ok"])
            self.assertIn("telepathy_focus", rep["hooks"])
            tf = rep["hooks"]["telepathy_focus"]
            self.assertEqual(tf["injections"], 3)
            self.assertEqual(tf["duplicate_injections"], 2)
            self.assertTrue(tf["parasitic"])
            self.assertTrue(any(p["hook_tag"] == "telepathy_focus" and p["auto_activated"] is False for p in rep["apoptosis_proposals"]))
            md = format_hook_atp_markdown(rep)
            self.assertIn("PARASITIC", md)


if __name__ == "__main__":
    unittest.main()
