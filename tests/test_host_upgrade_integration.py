"""Integration & Invariant Tests for CHIMERA-TP Lazy `/v1/host_upgrade/*` Endpoints.

Verifies:
  1. Live in-process ``ChimeraDaemon`` HTTP ``GET /v1/host_upgrade/status`` and
     ``POST /v1/host_upgrade/action`` (plus dedicated sub-routes) round-trip
     with Law-6 ``dry_run=True`` / ``auto_activated=False`` defaults.
  2. Fresh-subprocess cold-import invariant: ``import chimera_tp`` (and
     ``chimera_tp.dashboard`` / ``chimera_tp.platform.substrate``) eagerly
     imports ZERO of the 5 host-upgrade modules (or ``host_upgrade_api``) and
     stays strictly below the Law-7 ``80 MiB`` daemon RSS ceiling.
  3. Exact 6 MCP Eager Super-Tools constitutional invariant intact both in
     module registry and over live ``POST /mcp`` ``tools/list``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from typing import Any

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS

EXPECTED_6_MCP_TOOLS = (
    "chimera_bootstrap",
    "chimera_xray_batch",
    "chimera_surgical_bundle",
    "chimera_atomic_patch",
    "chimera_commit_verify",
    "chimera_hive_cortex",
)

LAZY_HOST_UPGRADE_MODULES = (
    "chimera_tp.platform.boot_conductor",
    "chimera_tp.platform.cdp_cryo",
    "chimera_tp.platform.usn_journal_index",
    "chimera_tp.platform.shm_spine",
    "chimera_tp.platform.ram_sponge",
    "chimera_tp.platform.host_upgrade_api",
)


def _loopback_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any, dict[str, str]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hdrs: dict[str, str] = dict(headers or {})
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), json.loads(raw.decode("utf-8")) if raw.strip() else None, resp_hdrs
    except urllib.error.HTTPError as err:
        raw = err.read()
        resp_hdrs = {k.lower(): v for k, v in err.headers.items()}
        return int(err.code), json.loads(raw.decode("utf-8")) if raw.strip() else None, resp_hdrs


class TestHostUpgradeIntegration(unittest.TestCase):
    def test_01_cold_import_zero_eager_modules_and_rss_under_80mib(self) -> None:
        """Fresh subprocess: importing chimera_tp must import 0 new modules and RSS < 80 MiB."""
        repo_root = str(Path(__file__).resolve().parents[1])
        probe = r"""
import ctypes, json, os, sys
if os.name == "nt":
    class _PMC(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("PageFaultCount", ctypes.c_uint32),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]
    def _rss_mib():
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        h = k32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 2)
        return -1.0
else:
    import resource
    def _rss_mib():
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)

import chimera_tp
import chimera_tp.dashboard
import chimera_tp.platform.substrate

watched = json.loads(sys.argv[1])
loaded = [m for m in watched if m in sys.modules]
print(json.dumps({"loaded": loaded, "rss_mib": _rss_mib()}))
"""
        env = dict(os.environ)
        env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [sys.executable, "-c", probe, json.dumps(list(LAZY_HOST_UPGRADE_MODULES))],
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        self.assertEqual(proc.returncode, 0, f"cold-import probe failed: {proc.stderr}")
        res = json.loads(proc.stdout.strip())
        self.assertEqual(res["loaded"], [], f"Eagerly imported lazy modules: {res['loaded']}")
        self.assertGreater(res["rss_mib"], 0.0)
        self.assertLess(res["rss_mib"], 80.0, f"Cold RSS exceeded Law-7 ceiling: {res['rss_mib']} MiB")

    def test_02_exact_6_mcp_eager_super_tools_registry(self) -> None:
        names = tuple(t["name"] for t in EAGER_SUPER_TOOLS)
        self.assertEqual(len(names), 6)
        self.assertEqual(names, EXPECTED_6_MCP_TOOLS)

    def test_03_live_http_host_upgrade_status_actions_and_mcp_6_tools(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            ops_dir = root / "ops"
            ops_dir.mkdir()
            sample_dir = root / "usn_sample"
            sample_dir.mkdir()
            (sample_dir / "chimera_alpha.txt").write_text("hello", encoding="utf-8")
            (sample_dir / "chimera_beta.py").write_text("x = 1\n", encoding="utf-8")
            shm_dir = root / "shm_test"
            shm_dir.mkdir()
            cache_dir = root / "Browser" / "Cache"
            cache_dir.mkdir(parents=True)
            git_dir = root / "repo" / ".git"
            git_dir.mkdir(parents=True)

            cfg = OpsConfig(
                node_name="win-desktop-test",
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
            daemon = ChimeraDaemon(config=cfg, ops_dir=ops_dir, auto_seed_on_empty=False).start()
            # Confirm 0 lazy host-upgrade router attached before first HTTP hit
            self.assertIsNone(getattr(daemon.platform, "_host_upgrade_router", None))

            try:
                base = f"http://127.0.0.1:{daemon.http_addr[1]}"

                # A) Exact 6 MCP Eager Super-Tools over live POST /mcp
                sc_init, _, init_hdrs = _loopback_json(
                    f"{base}/mcp",
                    method="POST",
                    body={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "pytest"}},
                    },
                )
                self.assertEqual(sc_init, 200)
                mcp_sid = init_hdrs.get("mcp-session-id", "")
                self.assertTrue(mcp_sid)

                sc_mcp, mcp_res, _ = _loopback_json(
                    f"{base}/mcp",
                    method="POST",
                    headers={"Mcp-Session-Id": mcp_sid},
                    body={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
                self.assertEqual(sc_mcp, 200)
                tool_names = tuple(t["name"] for t in (mcp_res.get("result") or {}).get("tools") or [])
                self.assertEqual(len(tool_names), 6)
                self.assertEqual(tool_names, EXPECTED_6_MCP_TOOLS)

                # B) GET /v1/host_upgrade/status
                sc_st, st, _ = _loopback_json(f"{base}/v1/host_upgrade/status?probe_cdp=0")
                self.assertEqual(sc_st, 200, f"Unexpected status payload: {st}")
                self.assertTrue(st["ok"])
                self.assertEqual(st["schema"], "chimera.host_upgrade.status.v1")
                self.assertTrue(st["dry_run_default"])
                self.assertFalse(st["auto_activated"])
                for key in (
                    "homogeneous_pcore",
                    "boot_conductor",
                    "kernel_exorcist",
                    "iron_cage",
                    "cdp_cryo",
                    "usn_journal_index",
                    "shm_spine",
                    "ram_sponge",
                ):
                    self.assertIn(key, st, f"Missing section {key}")
                self.assertFalse(st["homogeneous_pcore"]["hard_affinity_pinning_enabled"])
                self.assertFalse(st["homogeneous_pcore"]["eco_qos_enabled"])
                self.assertEqual(st["ram_sponge"]["mode"], "shadow")
                self.assertFalse(st["ram_sponge"]["auto_activated"])
                self.assertEqual(st["ram_sponge"]["hard_cap_gib"], 4.0)
                self.assertEqual(st["shm_spine"]["size_bytes"], 65536)

                # B2) Hyphenated alias GET /v1/host-upgrade/status & POST /v1/host-upgrade/action
                sc_st_h, st_h, _ = _loopback_json(f"{base}/v1/host-upgrade/status?probe_cdp=0")
                self.assertEqual(sc_st_h, 200)
                self.assertTrue(st_h["ok"])
                self.assertEqual(st_h["schema"], "chimera.host_upgrade.status.v1")

                sc_act_h, act_h, _ = _loopback_json(
                    f"{base}/v1/host-upgrade/action",
                    method="POST",
                    body={"action": "boot_wave", "wave": 1},
                )
                self.assertEqual(sc_act_h, 200)
                self.assertEqual(act_h["action"], "boot_wave")
                self.assertTrue(act_h["dry_run"])
                self.assertFalse(act_h["auto_activated"])

                sc_sub_h, sub_h, _ = _loopback_json(
                    f"{base}/v1/host-upgrade/boot-wave",
                    method="POST",
                    body={"wave": 1},
                )
                self.assertEqual(sc_sub_h, 200)
                self.assertEqual(sub_h["action"], "boot_wave")
                self.assertTrue(sub_h["dry_run"])

                # C) POST /v1/host_upgrade/action — law2_reflex (default dry_run=True)
                sc_l2, l2, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "law2_reflex",
                        "user_interactive": True,
                        "procs": [
                            {"pid": 999991, "exe": "SearchIndexer.exe", "iops_per_s": 900.0, "cpu_pct": 12.0},
                        ],
                    },
                )
                self.assertEqual(sc_l2, 200)
                self.assertEqual(l2["action"], "law2_reflex")
                self.assertTrue(l2["dry_run"])
                self.assertFalse(l2["auto_activated"])
                self.assertEqual(l2["applied"], [])

                sc_live_l2, live_l2, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "law2_reflex",
                        "dry_run": False,
                        "auto_activated": True,
                        "procs": [{"pid": 999991, "exe": "SearchIndexer.exe", "ppid": 0}],
                    },
                )
                self.assertEqual(sc_live_l2, 400)
                self.assertEqual(live_l2["error"], "process_snapshot_is_preview_only")

                # D) POST /v1/host_upgrade/action — cdp_cryo (default dry_run=True)
                sc_cdp, cdp, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "cdp_cryo",
                        "targets": [
                            {"id": "tab-1", "type": "page", "url": "https://example.com/news", "title": "News"},
                            {"id": "tab-2", "type": "page", "url": "https://chatgpt.com/c/abc", "title": "ChatGPT"},
                        ],
                    },
                )
                self.assertEqual(sc_cdp, 200)
                self.assertEqual(cdp["action"], "cdp_cryo")
                self.assertTrue(cdp["dry_run"])
                self.assertFalse(cdp["auto_activated"])

                # E) POST /v1/host_upgrade/boot_wave (dedicated sub-route, default dry_run=True)
                sc_bw, bw, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/boot_wave",
                    method="POST",
                    body={"wave": 1},
                )
                self.assertEqual(sc_bw, 200)
                self.assertEqual(bw["action"], "boot_wave")
                self.assertTrue(bw["dry_run"])
                self.assertFalse(bw["auto_activated"])

                # F) POST /v1/host_upgrade/action — usn_query (bounded dir scan + fast query)
                sc_usn, usn, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "usn_query",
                        "index_root": str(sample_dir),
                        "query": "chimera_",
                    },
                )
                self.assertEqual(sc_usn, 200)
                self.assertTrue(usn["ok"])
                self.assertGreaterEqual(usn["count"], 2)
                self.assertLess(usn["latency_ms"], 100.0)

                # G) POST /v1/host_upgrade/action — shm_publish (dry_run default vs explicit live write)
                test_bus_name = f"Local\\ChimeraTestHostUpgrade_{os.getpid()}"
                sc_shm_dry, shm_dry, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "shm_publish",
                        "bus_name": test_bus_name,
                        "shm_dir": str(shm_dir),
                        "channel": "host_health",
                        "payload": {"rss_mib": 44.2},
                    },
                )
                self.assertEqual(sc_shm_dry, 200)
                self.assertTrue(shm_dry["dry_run"])
                self.assertFalse(shm_dry["published"])

                sc_shm_live, shm_live, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "shm_publish",
                        "dry_run": False,
                        "bus_name": test_bus_name,
                        "shm_dir": str(shm_dir),
                        "channel": "host_health",
                        "payload": {"rss_mib": 44.2, "status": "green"},
                    },
                )
                self.assertEqual(sc_shm_live, 200)
                self.assertTrue(shm_live["ok"])
                self.assertTrue(shm_live["published"])
                self.assertTrue(shm_live["readback_crc_ok"])

                # H) POST /v1/host_upgrade/action — ram_sponge (Shadow-only + <= 4 GiB enforced)
                sc_rs, rs, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={
                        "action": "ram_sponge",
                        "cap_gib": 3.0,
                        "targets": [
                            {"path": str(cache_dir), "estimated_mb": 256},
                            {"path": str(git_dir), "estimated_mb": 128},
                        ],
                    },
                )
                self.assertEqual(sc_rs, 200)
                self.assertEqual(rs["mode"], "shadow")
                self.assertFalse(rs["auto_activated"])
                self.assertEqual(len(rs["evaluations"]), 2)
                self.assertTrue(rs["evaluations"][0]["allowed"])
                self.assertFalse(rs["evaluations"][1]["allowed"])

                # Reject auto_activated=True & cap_gib > 4.0 per Law 6
                sc_rs_bad1, _, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={"action": "ram_sponge", "auto_activated": True},
                )
                self.assertEqual(sc_rs_bad1, 400)
                sc_rs_bad2, _, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={"action": "ram_sponge", "cap_gib": 5.0},
                )
                self.assertEqual(sc_rs_bad2, 400)

                # I) Unknown action -> 400; unknown route -> 404
                sc_unk, _, _ = _loopback_json(
                    f"{base}/v1/host_upgrade/action",
                    method="POST",
                    body={"action": "nonexistent_action"},
                )
                self.assertEqual(sc_unk, 400)
                sc_404, _, _ = _loopback_json(f"{base}/v1/host_upgrade/does_not_exist")
                self.assertEqual(sc_404, 404)
            finally:
                daemon.close()


if __name__ == "__main__":
    unittest.main()
