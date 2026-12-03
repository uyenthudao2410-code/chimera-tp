"""Comprehensive unit + E2E tests for CHIMERA Chrono-Mnemosyne (Mem0++ Zero-LLM Bi-Temporal Graph)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from unittest.mock import patch

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine.chrono_memory import ChronoMemoryGraph
from chimera_tp.omega_spine.mnemosyne_cortex import (
    TIER_ARCHITECTURAL_DECISION,
    TIER_SOVEREIGN_VETO,
    MnemosyneCortex,
)
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


class TestChronoMemory20261201(unittest.TestCase):
    def test_01_zero_llm_cross_lingual_auto_supersede_and_bitemporal_as_of(self) -> None:
        cortex = MnemosyneCortex(ephemeral=True)
        try:
            cg = cortex.chrono
            t1 = 1_700_000_000.0
            t2 = 1_700_003_600.0

            # Vietnamese directive at t1 -> canonical (dashboard, theme, dark)
            r1 = cg.remember(
                "Dashboard đang dùng giao diện màu tối",
                repo="E:/dev/chimera-tp",
                scope_user="owner",
                scope_agent="antigravity",
                valid_from=t1,
                index_kioxia=False,
            )
            self.assertTrue(r1["ok"])
            self.assertTrue(any(e["src_entity"] == "dashboard" and e["rel"] == "theme" and e["dst_entity"] == "dark" for e in r1["edges"]))

            # English directive at t2 -> canonical (dashboard, theme, light) auto-supersedes t1!
            r2 = cg.remember(
                "Switch dashboard theme to light mode for clean contrast",
                repo="E:/dev/chimera-tp",
                scope_user="owner",
                scope_agent="codex",
                valid_from=t2,
                index_kioxia=False,
            )
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["rule_shifts"], "Expected automatic rule shift from dark -> light")
            self.assertEqual(r2["rule_shifts"][0]["old_dst"], "dark")
            self.assertEqual(r2["rule_shifts"][0]["new_dst"], "light")
            self.assertIn(r1["memory_id"], r2["superseded_memories"])

            # Current recall surfaces ONLY the active light rule + recent rule shift
            now_rec = cg.recall("dashboard theme", repo="E:/dev/chimera-tp", scope_user="owner")
            self.assertTrue(now_rec["ok"])
            self.assertTrue(now_rec["hits"])
            self.assertEqual(now_rec["hits"][0]["memory_id"], r2["memory_id"])
            self.assertTrue(all(h["status"] == "active" for h in now_rec["hits"]))
            self.assertTrue(now_rec["rule_shifts"])

            # Bi-temporal as_of query at t1 + 60s returns historical truth (dark)!
            past_rec = cg.recall("dashboard theme", repo="E:/dev/chimera-tp", scope_user="owner", as_of=t1 + 60.0)
            self.assertTrue(past_rec["ok"])
            self.assertTrue(past_rec["hits"])
            self.assertEqual(past_rec["hits"][0]["memory_id"], r1["memory_id"])

            # Timeline shows complete append-only evolution (nothing deleted!)
            tl = cg.timeline("dashboard", repo="E:/dev/chimera-tp")
            self.assertTrue(tl["ok"])
            self.assertEqual(len(tl["superseded_edges"]), 1)
            self.assertEqual(tl["superseded_edges"][0]["dst_entity"], "dark")
            self.assertEqual(len(tl["active_edges"]), 1)
            self.assertEqual(tl["active_edges"][0]["dst_entity"], "light")
            self.assertEqual(len(tl["rule_shifts"]), 1)
        finally:
            cortex.close()

    def test_02_sovereign_veto_immortality_and_rule_shift_sentinel_in_causal_whisper(self) -> None:
        cortex = MnemosyneCortex(ephemeral=True)
        try:
            cg = cortex.chrono
            veto = cg.remember(
                "NEVER deploy local LLM on svhome",
                repo="global",
                tier=TIER_SOVEREIGN_VETO,
                subject="svhome",
                predicate="local_llm",
                obj="forbidden",
                pinned=True,
                index_kioxia=False,
            )
            self.assertTrue(veto["ok"])

            # Conflicting non-veto write MUST NOT supersede SOVEREIGN_VETO
            attempt = cg.remember(
                "svhome.local_llm = enabled",
                repo="global",
                tier=TIER_ARCHITECTURAL_DECISION,
                subject="svhome",
                predicate="local_llm",
                obj="enabled",
                index_kioxia=False,
            )
            self.assertTrue(attempt["ok"])
            self.assertNotIn(veto["memory_id"], attempt["superseded_memories"])
            self.assertEqual(cortex.get_memory(veto["memory_id"])["status"], "active")

            # Explicit supersede on SOVEREIGN_VETO must be rejected
            denied = cg.supersede(veto["memory_id"], "allow local llm")
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["error"], "cannot_supersede_sovereign_veto")

            # Rule-Shift Sentinel automatically injects [RULE_SHIFT] into causal_whisper!
            t_now = time.time()
            cg.remember(
                "dashboard.theme = dark",
                repo="E:/dev/chimera-tp",
                file_path="chimera_tp/dashboard.py",
                symbol="dashboard",
                valid_from=t_now - 120,
                index_kioxia=False,
            )
            cg.remember(
                "dashboard.theme = light",
                repo="E:/dev/chimera-tp",
                file_path="chimera_tp/dashboard.py",
                symbol="dashboard",
                valid_from=t_now - 10,
                index_kioxia=False,
            )
            whisper = cortex.causal_whisper(
                "E:/dev/chimera-tp",
                file_path="chimera_tp/dashboard.py",
                symbol="dashboard",
                max_chars=600,
            )
            self.assertTrue(whisper["ok"])
            self.assertTrue(whisper["hit"])
            self.assertIn("[RULE_SHIFT", whisper["text"])
            self.assertIn("dark -> light", whisper["text"])
            self.assertLessEqual(len(whisper["text"]), 600)
        finally:
            cortex.close()

    def test_03_4_signal_hybrid_recall_2hop_graph_scopes_and_ebbinghaus_decay(self) -> None:
        cortex = MnemosyneCortex(ephemeral=True)
        try:
            cg = cortex.chrono
            now = time.time()

            # 2-hop chain: svhome -> runs_release -> trust_shield_v42 -> exposes_organ -> chrono_memory
            cg.remember(
                "svhome active_release = trust_shield_v42",
                repo="global",
                scope_user="owner",
                scope_agent="antigravity",
                subject="svhome",
                predicate="runs_release",
                obj="trust_shield_v42",
                valid_from=now - 60,
                index_kioxia=False,
            )
            r_hop2 = cg.remember(
                "trust_shield_v42 exposes_organ = chrono_memory_v2",
                repo="global",
                scope_user="owner",
                scope_agent="antigravity",
                subject="trust_shield_v42",
                predicate="exposes_organ",
                obj="chrono_memory_v2",
                valid_from=now - 30,
                index_kioxia=False,
            )
            # Separate agent scope isolation check
            cg.remember(
                "Isolated preference for guest agent",
                repo="global",
                scope_user="guest",
                scope_agent="other_bot",
                valid_from=now - 10,
                index_kioxia=False,
            )

            rec = cg.recall("svhome", repo="global", scope_user="owner", top_k=5)
            self.assertTrue(rec["ok"])
            hit_ids = [h["memory_id"] for h in rec["hits"]]
            self.assertIn(r_hop2["memory_id"], hit_ids, "2-hop graph neighbor should be recalled")
            hop2_hit = next(h for h in rec["hits"] if h["memory_id"] == r_hop2["memory_id"])
            self.assertGreater(hop2_hit["signals"]["graph_2hop"], 0.0)
            self.assertTrue(all(h["scope_user"] == "owner" for h in rec["hits"]))

            # Ebbinghaus decay: fresh memory outscores 180-day-old memory, while pinned keeps decay=1.0
            old_m = cg.remember(
                "Quantum flux capacitor tuning note alpha",
                repo="global",
                scope_user="owner",
                valid_from=now - 180 * 86400.0,
                pinned=False,
                index_kioxia=False,
            )
            new_m = cg.remember(
                "Quantum flux capacitor tuning note beta",
                repo="global",
                scope_user="owner",
                valid_from=now - 60.0,
                pinned=False,
                index_kioxia=False,
            )
            pin_m = cg.remember(
                "Quantum flux capacitor tuning note pinned",
                repo="global",
                scope_user="owner",
                valid_from=now - 365 * 86400.0,
                pinned=True,
                index_kioxia=False,
            )
            d_rec = cg.recall("Quantum flux capacitor tuning", repo="global", scope_user="owner", top_k=5)
            by_id = {h["memory_id"]: h for h in d_rec["hits"]}
            self.assertGreater(by_id[new_m["memory_id"]]["signals"]["ebbinghaus_decay"], by_id[old_m["memory_id"]]["signals"]["ebbinghaus_decay"])
            self.assertEqual(by_id[pin_m["memory_id"]]["signals"]["ebbinghaus_decay"], 1.0)
        finally:
            cortex.close()

    def test_04_blake2s_memory_spore_cross_node_sync_and_tamper_rejection(self) -> None:
        c_svhome = MnemosyneCortex(ephemeral=True)
        c_win = MnemosyneCortex(ephemeral=True)
        try:
            g_svhome = ChronoMemoryGraph(c_svhome, node_name="svhome")
            g_win = ChronoMemoryGraph(c_win, node_name="win-desktop")

            t1 = 1_750_000_000.0
            t2 = 1_750_001_000.0

            g_svhome.remember("service.port = 9780", repo="global", valid_from=t1, index_kioxia=False)
            g_win.remember("service.port = 9781", repo="global", valid_from=t2, index_kioxia=False)

            spore = g_win.export_spore(since_ts=0.0)
            self.assertTrue(spore["ok"])
            self.assertTrue(spore["blake2s"])

            # Tamper detection rejects mutated spore
            bad_spore = dict(spore)
            bad_spore["origin_node"] = "evil-node"
            bad_res = g_svhome.ingest_spore(bad_spore)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["error"], "spore_blake2s_mismatch")

            # Genuine spore merges and causally supersedes svhome's older port=9780 edge
            good_res = g_svhome.ingest_spore(spore)
            self.assertTrue(good_res["ok"])
            self.assertTrue(good_res["blake2s_verified"])
            self.assertGreaterEqual(good_res["memories_merged"], 1)
            self.assertGreaterEqual(good_res["auto_superseded"], 1)

            tl = g_svhome.timeline("service")
            self.assertEqual(len(tl["active_edges"]), 1)
            self.assertEqual(tl["active_edges"][0]["dst_entity"], "9781")
            self.assertEqual(len(tl["superseded_edges"]), 1)
            self.assertEqual(tl["superseded_edges"][0]["dst_entity"], "9780")
        finally:
            c_svhome.close()
            c_win.close()

    def test_05_live_daemon_memory_routes_peer_sync_cli_and_law6_6_mcp_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory(prefix="chimera_chrono_e2e_", ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            work = td_path / "work"
            work.mkdir()
            cfg = OpsConfig(
                role="server",
                node_name="chrono_unit",
                dashboard_bind="127.0.0.1:0",
                beam_port=0,
                rpc_v4_port=0,
                rpc_v6_port=-1,
                query_port=0,
                warp_port=-1,
                edge_proxy_port=-1,
                allowed_query_roots=[str(work)],
                search_roots=[str(work)],
                edge_targets={},
                phantom_enabled=False,
            )
            test_db = td_path / "daemon_mnemosyne.sqlite"
            with patch.dict(
                os.environ,
                {
                    "CHIMERA_OPERATOR_HOSTS": "svhome.tail0e4032.ts.net",
                    "CHIMERA_MNEMOSYNE_DB": str(test_db),
                },
            ):
                import chimera_tp.omega_spine.mnemosyne_cortex as mc_mod

                prev_singleton = mc_mod._MNEMOSYNE_SINGLETON
                mc_mod._MNEMOSYNE_SINGLETON = MnemosyneCortex(db_path=test_db, ephemeral=True)
                daemon = ChimeraDaemon(config=cfg, ops_dir=td_path / "ops", auto_seed_on_empty=False).start()
                try:
                    base = f"http://127.0.0.1:{daemon.http_addr[1]}"
                    # Lazy boot RSS guarantee: _chrono_memory stays None until invoked
                    self.assertIsNone(getattr(daemon.platform, "_chrono_memory", None))

                    # Operator-host GET /v1/memory/status (Tailscale Serve host)
                    c, st = _http_json(
                        f"{base}/v1/memory/status",
                        headers={"Host": "svhome.tail0e4032.ts.net:9781"},
                    )
                    self.assertEqual(c, 200, st)
                    self.assertTrue(st["ok"])
                    self.assertTrue(st["zero_llm"])

                    # Remember dark then light over HTTP -> triggers auto-supersede & rule shift
                    c, r1 = _http_json(
                        f"{base}/v1/memory/remember",
                        method="POST",
                        payload={"content": "Dashboard giao diện màu tối", "repo": "global", "valid_from": time.time() - 60, "index_kioxia": False},
                    )
                    self.assertEqual(c, 200, r1)
                    c, r2 = _http_json(
                        f"{base}/v1/memory/remember",
                        method="POST",
                        payload={"content": "Chuyển giao diện dashboard sang màu sáng", "repo": "global", "index_kioxia": False},
                    )
                    self.assertEqual(c, 200, r2)
                    self.assertTrue(r2["rule_shifts"])

                    c, rec = _http_json(f"{base}/v1/memory/recall?q=dashboard+theme")
                    self.assertEqual(c, 200, rec)
                    self.assertEqual(rec["hits"][0]["memory_id"], r2["memory_id"])

                    c, tl = _http_json(f"{base}/v1/memory/timeline?entity=dashboard")
                    self.assertEqual(c, 200, tl)
                    self.assertEqual(tl["active_edges"][0]["dst_entity"], "light")

                    c, sh = _http_json(f"{base}/v1/memory/shifts")
                    self.assertEqual(c, 200, sh)
                    self.assertGreaterEqual(sh["count"], 1)

                    # Bidirectional /v1/memory/sync-spore endpoint returns reciprocal spore
                    c_peer = MnemosyneCortex(ephemeral=True)
                    try:
                        g_peer = ChronoMemoryGraph(c_peer, node_name="peer-test")
                        g_peer.remember("peer_host.role = relay", repo="global", index_kioxia=False)
                        sp = g_peer.export_spore()
                        c, syn = _http_json(
                            f"{base}/v1/memory/sync-spore",
                            method="POST",
                            payload={"spore": sp, "since_ts": 0.0},
                        )
                        self.assertEqual(c, 200, syn)
                        self.assertTrue(syn["ok"])
                        self.assertGreaterEqual(syn["ingested"]["memories_merged"], 1)
                        self.assertIn("reciprocal_spore", syn)
                        self.assertTrue(syn["reciprocal_spore"]["blake2s"])
                    finally:
                        c_peer.close()

                    # Law 6: Live HTTP /mcp MUST still expose EXACTLY 6 tools AND execute memory_* inside chimera_hive_cortex
                    mcp_hdrs = {"Accept": "application/json, text/event-stream"}
                    c, tools_resp = _http_json(
                        f"{base}/mcp",
                        method="POST",
                        payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers=mcp_hdrs,
                    )
                    self.assertEqual(c, 200, tools_resp)
                    tools = [t["name"] for t in tools_resp["result"]["tools"]]
                    self.assertEqual(len(tools), 6, f"Law 6 violated! Got {len(tools)} tools: {tools}")

                    for act, extra in (
                        ("memory_remember", {"content": "autocad.version = 2027", "repo": "global"}),
                        ("memory_recall", {"query": "autocad 2027", "repo": "global"}),
                        ("memory_timeline", {"entity": "autocad"}),
                        ("memory_graph_status", {}),
                    ):
                        c, call_resp = _http_json(
                            f"{base}/mcp",
                            method="POST",
                            payload={
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {"name": "chimera_hive_cortex", "arguments": {"action": act, **extra}},
                            },
                            headers=mcp_hdrs,
                        )
                        self.assertEqual(c, 200, call_resp)
                        self.assertNotIn("error", call_resp, call_resp)
                        payload = json.loads(call_resp["result"]["content"][0]["text"])
                        self.assertTrue(payload.get("ok"), payload)

                    # CLI aether memory status/remember/recall roundtrip against temp DB
                    cli_db = td_path / "cli_mem.sqlite"
                    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
                    p1 = subprocess.run(
                        [sys.executable, "-m", "chimera_tp", "aether", "memory", "--db", str(cli_db), "remember", "cli.theme = light"],
                        capture_output=True, text=True, env=env, timeout=20,
                    )
                    self.assertEqual(p1.returncode, 0, p1.stderr)
                    self.assertTrue(json.loads(p1.stdout)["ok"])
                    p2 = subprocess.run(
                        [sys.executable, "-m", "chimera_tp", "aether", "memory", "--db", str(cli_db), "recall", "cli theme"],
                        capture_output=True, text=True, env=env, timeout=20,
                    )
                    self.assertEqual(p2.returncode, 0, p2.stderr)
                    self.assertTrue(json.loads(p2.stdout)["hits"])
                finally:
                    daemon.close()
                    try:
                        mc_mod._MNEMOSYNE_SINGLETON.close()
                    except Exception:
                        pass
                    mc_mod._MNEMOSYNE_SINGLETON = prev_singleton


if __name__ == "__main__":
    unittest.main()
