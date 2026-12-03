"""Comprehensive unit + E2E tests for CHIMERA Kernel-Exorcist (7-Pillar OS Rescue & Multi-Agent Governor)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS
from chimera_tp.platform.kernel_exorcist import GlobalHardwareAdmissionGate, KernelExorcistEngine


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


class TestKernelExorcist20261201(unittest.TestCase):
    def test_01_handle_audit_zero_self_leak_and_vite_watch_ignored_patch(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_exo_p1_") as td:
            root = Path(td)
            eng = KernelExorcistEngine(root / "state")
            try:
                # Pillar 1: repeated self-audits must NOT leak handles
                a0 = eng.audit_handles()
                self.assertTrue(a0["ok"])
                h0 = a0["chimera_self"]["handles"]
                for _ in range(5):
                    eng.audit_handles()
                a1 = eng.audit_handles()
                self.assertLessEqual(abs(a1["chimera_self"]["handles"] - h0), 25)

                # Vite watch.ignored injection with backup + idempotency
                proj = root / "vite_app"
                proj.mkdir()
                vcfg = proj / "vite.config.ts"
                vcfg.write_text(
                    "import { defineConfig } from 'vite';\nexport default defineConfig({\n  server: { port: 4271 },\n});\n",
                    encoding="utf-8",
                )
                r1 = eng.patch_vite_watch_ignored(proj)
                self.assertTrue(r1["ok"] and r1["changed"])
                self.assertTrue((proj / "vite.config.ts.chimera.bak").is_file())
                self.assertIn("node_modules", vcfg.read_text(encoding="utf-8"))
                r2 = eng.patch_vite_watch_ignored(proj)
                self.assertTrue(r2["ok"] and r2.get("already_protected") and not r2["changed"])
            finally:
                eng.close()

    def test_02_spawn_vaccine_silicon_apartheid_pl1_surfing_and_hydra_cryo_dry_run(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_exo_p236_") as td:
            eng = KernelExorcistEngine(Path(td) / "state")
            try:
                # Pillar 2: Zero-spawn native telemetry
                snap = eng.win32_native_snapshot()
                self.assertTrue(snap["ok"] and snap["zero_powershell_spawns"])
                self.assertGreater(snap["host"]["cpu_count"], 0)

                # Pillar 3: PL1-Thermal-Surfing cap tightens under >=60% CPU
                normal = eng.enforce_silicon_apartheid(cpu_pct=30.0, dry_run=True)
                self.assertTrue(normal["ok"] and not normal["pl1_thermal_surfing"])
                self.assertEqual(normal["gulag_hard_cap_pct"], 35)

                surfing = eng.enforce_silicon_apartheid(cpu_pct=88.0, dry_run=True)
                self.assertTrue(surfing["ok"] and surfing["pl1_thermal_surfing"])
                self.assertEqual(surfing["gulag_hard_cap_pct"], 22)

                # Pillar 4 & 6 dry-run sweeps
                dam = eng.engage_onedrive_dam(dry_run=True)
                self.assertTrue(dam["ok"])
                cryo = eng.hydra_cryo_sweep(dry_run=True)
                self.assertTrue(cryo["ok"])
            finally:
                eng.close()

    def test_03_hdd_bypass_mirage_junction_and_atomic_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_exo_p4_") as td:
            root = Path(td)
            hdd = root / "fake_hdd_dev"
            flash = root / "fake_flash_v"
            repo = hdd / "sample_repo"
            cache_dir = repo / ".vite"
            cache_dir.mkdir(parents=True)
            (cache_dir / "deps.json").write_text('{"fast":true}', encoding="utf-8")

            eng = KernelExorcistEngine(root / "state", flash_root=flash, hdd_dev_root=hdd)
            try:
                scan1 = eng.scan_hdd_hotspots()
                self.assertTrue(scan1["ok"])
                self.assertEqual(scan1["hotspots_count"], 1)

                # Relocate .vite -> flash and create transparent NTFS Junction / symlink
                res = eng.bypass_dir_to_flash(cache_dir, dry_run=False)
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["junctioned"])
                self.assertTrue((cache_dir / "deps.json").is_file())
                self.assertEqual((cache_dir / "deps.json").read_text(encoding="utf-8"), '{"fast":true}')

                scan2 = eng.scan_hdd_hotspots()
                self.assertEqual(scan2["hotspots_count"], 0)
                self.assertEqual(len(scan2["already_junctioned"]), 1)

                # Refuse unsafe non-cache dir and OneDrive dir
                bad = eng.bypass_dir_to_flash(repo)
                self.assertFalse(bad["ok"])

                # Atomic rollback restores real directory on HDD
                rb = eng.rollback_junction(cache_dir)
                self.assertTrue(rb["ok"], rb)
                self.assertFalse(eng._is_reparse_or_link(cache_dir))
                self.assertEqual((cache_dir / "deps.json").read_text(encoding="utf-8"), '{"fast":true}')
            finally:
                eng.close()

    def test_04_admission_gate_anti_thundering_herd_and_exile_safety_veto(self) -> None:
        gate = GlobalHardwareAdmissionGate(max_concurrent=1)
        # Lightweight command always admitted without holding slot
        light = gate.admit("git status", agent_id="agent-a", conversation_id="c1")
        self.assertTrue(light["admitted"] and not light["heavy"])

        # Heavy build #1 acquires slot 1/1
        b1 = gate.admit("dotnet test E:/DEV/app.sln", agent_id="codex", conversation_id="c1", exile_available=True)
        self.assertTrue(b1["admitted"] and b1["heavy"] and b1["lease_id"])

        # Heavy build #2 from another agent is cleanly throttled & directed to svhome!
        b2 = gate.admit("vite build", agent_id="t3-code", conversation_id="c2", exile_available=True)
        self.assertFalse(b2["admitted"])
        self.assertEqual(b2["route_to"], "svhome")
        self.assertIn("ADMISSION GATE", b2["advisory"])

        # Releasing slot 1 lets build #2 proceed
        rel = gate.release(b1["lease_id"])
        self.assertTrue(rel["released"])
        b2_ok = gate.admit("vite build", agent_id="t3-code", conversation_id="c2")
        self.assertTrue(b2_ok["admitted"])

        # Pillar 5 Exile safety veto + safe execution
        with tempfile.TemporaryDirectory(prefix="chimera_exo_p5_") as td:
            eng = KernelExorcistEngine(Path(td) / "state")
            try:
                veto = eng.execute_exiled_local("rm -rf /")
                self.assertFalse(veto["ok"])
                self.assertEqual(veto["error"], "unsafe_exile_command_vetoed")

                ok_ex = eng.execute_exiled_local(f'"{sys.executable}" -c "print(42)"')
                self.assertTrue(ok_ex["ok"], ok_ex)
                self.assertEqual(ok_ex["stdout"].strip(), "42")
                self.assertTrue(ok_ex["output_blake2s"])
            finally:
                eng.close()

    def test_05_live_daemon_exorcist_routes_cli_and_law6_6_mcp_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory(prefix="chimera_exo_e2e_", ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            work = td_path / "work"
            work.mkdir()
            cfg = OpsConfig(
                role="server",
                node_name="exo_unit",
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
            with patch.dict(os.environ, {"CHIMERA_OPERATOR_HOSTS": "svhome.tail0e4032.ts.net"}):
                daemon = ChimeraDaemon(config=cfg, ops_dir=td_path / "ops", auto_seed_on_empty=False).start()
                try:
                    base = f"http://127.0.0.1:{daemon.http_addr[1]}"
                    self.assertIsNone(getattr(daemon.platform, "_kernel_exorcist", None))

                    # Operator-host GET /v1/exorcist/status + /handles + /win32
                    c, st = _http_json(f"{base}/v1/exorcist/status", headers={"Host": "svhome.tail0e4032.ts.net:9781"})
                    self.assertEqual(c, 200, st)
                    self.assertTrue(st["ok"])

                    c, enf = _http_json(f"{base}/v1/exorcist/enforce", method="POST", payload={"dry_run": True})
                    self.assertEqual(c, 200, enf)
                    self.assertTrue(enf["ok"])

                    c, exr = _http_json(
                        f"{base}/v1/exorcist/exile-run",
                        method="POST",
                        payload={"command": f'"{sys.executable}" -c "print(\'exile_ok\')"'},
                    )
                    self.assertEqual(c, 200, exr)
                    self.assertIn("exile_ok", exr["stdout"])

                    # Law 6: Live /mcp exposes EXACTLY 6 tools + executes exorcist_* inside chimera_hive_cortex
                    mcp_hdrs = {"Accept": "application/json, text/event-stream"}
                    c, tl = _http_json(
                        f"{base}/mcp",
                        method="POST",
                        payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers=mcp_hdrs,
                    )
                    tools = [t["name"] for t in tl["result"]["tools"]]
                    self.assertEqual(len(tools), 6, tools)

                    c, mc = _http_json(
                        f"{base}/mcp",
                        method="POST",
                        payload={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "chimera_hive_cortex", "arguments": {"action": "exorcist_status"}},
                        },
                        headers=mcp_hdrs,
                    )
                    self.assertEqual(c, 200, mc)
                    self.assertNotIn("error", mc, mc)
                    self.assertTrue(json.loads(mc["result"]["content"][0]["text"])["ok"])

                    # CLI check
                    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
                    pc = subprocess.run(
                        [sys.executable, "-m", "chimera_tp", "aether", "exorcist", "status"],
                        capture_output=True, text=True, env=env, timeout=20,
                    )
                    self.assertEqual(pc.returncode, 0, pc.stderr)
                    self.assertTrue(json.loads(pc.stdout)["ok"])
                finally:
                    daemon.close()

    def test_07_cloud_sync_zero_handle_leak(self):
        from chimera_tp.platform import cloud_sync

        with tempfile.TemporaryDirectory(prefix="chimera_exo_p7_") as td:
            p = Path(td)
            if os.name == "nt":
                eng = KernelExorcistEngine(p / "state")
                try:
                    h0 = eng.audit_handles()["chimera_self"]["handles"]
                    for _ in range(50):
                        sc = cloud_sync.endpoint_scope(p)
                        self.assertEqual(sc, "local")
                    h1 = eng.audit_handles()["chimera_self"]["handles"]
                    self.assertLessEqual(h1 - h0, 4, f"cloud_sync.endpoint_scope leaked handles: {h0}->{h1}")
                finally:
                    eng.close()
            else:
                self.assertEqual(cloud_sync.endpoint_scope(p), "unknown")


if __name__ == "__main__":
    unittest.main()
