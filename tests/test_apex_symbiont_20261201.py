"""Comprehensive unit + live E2E tests for CHIMERA APEX-SYMBIONT (6-Pillar Autonomous Evolution Engine)."""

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

from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS
from chimera_tp.platform.apex_symbiont import ApexSymbiontEngine


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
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


class _MockGenesis:
    def status(self):
        return {
            "ok": True,
            "nodes": [
                {
                    "name": "win-desktop",
                    "local": True,
                    "online": True,
                    "rtt_ms": 0.0,
                    "tensor": {"os": "windows", "tools": ["python", "node", "autocad"], "cpu_pct": 72.0, "ram_free_gb": 9.5},
                },
                {
                    "name": "svhome",
                    "local": False,
                    "online": True,
                    "rtt_ms": 18.0,
                    "tensor": {"os": "linux", "tools": ["python", "node", "docker"], "cpu_pct": 6.0, "ram_free_gb": 7.6},
                },
                {
                    "name": "DaoChienThang",
                    "local": False,
                    "online": True,
                    "rtt_ms": 24.0,
                    "tensor": {"os": "windows", "tools": ["python", "node", "autocad"], "cpu_pct": 12.0, "ram_free_gb": 11.2},
                },
            ],
        }


class TestApexSymbiont20261201(unittest.TestCase):
    def test_01_pillar1_kernel_immune_autopsy_watch_vaccine_and_ttl(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_apex_p1_") as td:
            root = Path(td)
            eng = ApexSymbiontEngine(root / "state")

            # 1a. Self-autopsy must succeed & NOT leak handles on repeated invocations
            a0 = eng.immune.autopsy_pid(os.getpid())
            self.assertTrue(a0["ok"], a0)
            self.assertIn(a0["diagnosis"], ("HEALTHY", "ELEVATED_HANDLE_COUNT", "ELEVATED_FD_COUNT"))
            h0 = int(a0["total_handles"])
            for _ in range(5):
                ax = eng.immune.autopsy_pid(os.getpid())
                self.assertTrue(ax["ok"])
            a1 = eng.immune.autopsy_pid(os.getpid())
            self.assertLessEqual(abs(int(a1["total_handles"]) - h0), 20)

            # 1b. Watch-Storm Pre-Vaccine detects repo with >= threshold media files and patches cleanly
            repo = root / "dev" / "atlas_web"
            pub = repo / "public" / "frames"
            pub.mkdir(parents=True)
            (repo / "vite.config.ts").write_text(
                "import { defineConfig } from 'vite';\nexport default defineConfig({\n  server: { port: 4271 },\n});\n",
                encoding="utf-8",
            )
            for i in range(15):
                (pub / f"f{i:03d}.webp").write_bytes(b"RIFFxxxxWEBP")

            dry = eng.immune.scan_watch_storm_repos(roots=[str(root / "dev")], file_threshold=10, apply=False)
            self.assertTrue(dry["ok"])
            self.assertEqual(len(dry["findings"]), 1)
            self.assertFalse(dry["findings"][0]["already_vaccinated"])

            app = eng.immune.scan_watch_storm_repos(roots=[str(root / "dev")], file_threshold=10, apply=True)
            self.assertTrue(app["findings"][0]["applied"])
            patched_txt = (repo / "vite.config.ts").read_text(encoding="utf-8")
            self.assertIn("public/frames", patched_txt)
            self.assertTrue((repo / "vite.config.ts.chimera.vaccine.bak").is_file())

            # Re-scan is idempotent and sees already_vaccinated=True
            again = eng.immune.scan_watch_storm_repos(roots=[str(root / "dev")], file_threshold=10, apply=True)
            self.assertTrue(again["findings"][0]["already_vaccinated"])
            self.assertFalse(again["findings"][0]["applied"])

            # 1c. TTL Predictor records bounded history and computes valid verdict
            ttl = eng.immune.record_and_predict_ttl()
            self.assertTrue(ttl["ok"])
            self.assertIn(ttl["verdict"], ("HEALTHY", "MONITOR", "SCHEDULE_PHOENIX_REBOOT"))
            self.assertGreaterEqual(ttl["samples_recorded"], 1)

    def test_02_pillar2_shadow_twin_ram_cache_and_multiverse_3way_race(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_apex_p2_") as td:
            eng = ApexSymbiontEngine(Path(td) / "state")
            py = f'"{sys.executable}"'

            # Delta sync + verify + instant RAM cache hit
            files = {
                "mathlib.py": "def add(a, b):\n    return a + b\n",
                "test_math.py": "import mathlib\nassert mathlib.add(2, 3) == 5\nprint('SHADOW_OK')\n",
            }
            r1 = eng.shadow.sync_and_verify("demo", files, f"{py} test_math.py", prefer_remote=False)
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["exit_code"], 0)
            self.assertIn("SHADOW_OK", r1["stdout"])
            self.assertFalse(r1["cache_hit"])

            # Identical delta -> 0 files rewritten & instant RAM cache hit
            r2 = eng.shadow.sync_and_verify("demo", files, f"{py} test_math.py", prefer_remote=False)
            self.assertTrue(r2["ok"], r2)
            self.assertTrue(r2["cache_hit"])
            self.assertEqual(r2["sync"]["written"], [])

            # Safety gate blocks destructive commands
            bad = eng.shadow.verify_shadow("demo", "rm -rf /")
            self.assertFalse(bad["ok"])
            self.assertIn("blocked_pattern", bad["error"])

            # 3-way parallel multiverse patch race: 2 broken candidates vs 1 green winner
            base_files = {
                "calc.py": "def mul(a, b):\n    return a + b  # BUG\n",
                "check.py": "import calc\nassert calc.mul(6, 7) == 42\nprint('RACE_WIN')\n",
            }
            cands = [
                {"id": "wrong_sub", "edits": [{"path": "calc.py", "old": "return a + b  # BUG", "new": "return a - b"}]},
                {"id": "right_mul", "edits": [{"path": "calc.py", "old": "return a + b  # BUG", "new": "return a * b"}]},
                {"id": "wrong_zero", "edits": [{"path": "calc.py", "old": "return a + b  # BUG", "new": "return 0"}]},
            ]
            race = eng.shadow.multiverse_race("demo_race", base_files, cands, f"{py} check.py", max_workers=3)
            self.assertTrue(race["ok"], race)
            self.assertEqual(race["winner"]["id"], "right_mul")
            self.assertEqual(race["candidates_raced"], 3)

    def test_03_pillar3_phoenix_cryo_capsule_signature_and_resurrect(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_apex_p3_") as td:
            eng = ApexSymbiontEngine(Path(td) / "state")
            cap = eng.phoenix.capture_cryo_capsule("test_snap")
            self.assertTrue(cap["ok"], cap)
            self.assertTrue(cap["under_200kb"])
            self.assertTrue(len(cap["signature"]) == 32)

            # Dry-run resurrection succeeds with verified signature
            res = eng.phoenix.resurrect_capsule("test_snap", dry_run=True)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["signature_verified"])

            # Boot hook script is created without rebooting
            hk = eng.phoenix.generate_boot_hook("test_snap")
            self.assertTrue(hk["ok"])
            self.assertTrue(Path(hk["hook_script"]).is_file())

            # Tampering with capsule file is detected and rejected!
            cp = Path(cap["path"])
            tampered = json.loads(cp.read_text(encoding="utf-8"))
            tampered["host"] = "EVIL-NODE"
            cp.write_text(json.dumps(tampered), encoding="utf-8")
            bad = eng.phoenix.resurrect_capsule("test_snap", dry_run=True)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["error"], "capsule_signature_mismatch")

    def test_04_pillar4_trajectory_organ_crystallizer_and_execution(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_apex_p4_") as td:
            eng = ApexSymbiontEngine(Path(td) / "state")
            # Record 2 recurring successful workflows with varying parameter values
            eng.organs.record_trajectory(
                "s1",
                [
                    {"op": "echo_check", "args": {"target": "alpha", "mode": "fast"}, "exit_code": 0},
                    {"op": "broker_route", "args": {"task_kind": "pytest_linux"}, "exit_code": 0},
                ],
                label="Fast Verify Pipeline",
            )
            eng.organs.record_trajectory(
                "s2",
                [
                    {"op": "echo_check", "args": {"target": "beta", "mode": "fast"}, "exit_code": 0},
                    {"op": "broker_route", "args": {"task_kind": "autocad_dxf"}, "exit_code": 0},
                ],
                label="Fast Verify Pipeline",
            )
            cryst = eng.organs.crystallize(min_occurrences=2)
            self.assertTrue(cryst["ok"])
            self.assertEqual(cryst["organs_total"], 1)
            organ = cryst["organs"][0]
            # Varying args became parameter slots; constant arg stayed literal
            self.assertIn("s0_target", organ["params_schema"])
            self.assertIn("s1_task_kind", organ["params_schema"])
            self.assertNotIn("s0_mode", organ["params_schema"])

            # Execute compiled Native Organ with overridden parameter
            run = eng.organs.execute_organ(
                organ["organ_id"],
                params={"s0_target": "gamma", "s1_task_kind": "generic"},
                dry_run=True,
            )
            self.assertTrue(run["ok"], run)
            self.assertEqual(run["steps_executed"], 2)
            self.assertEqual(run["results"][0]["args"]["target"], "gamma")

    def test_05_pillar5_zero_copy_hardlink_dedup_and_heat_map(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_apex_p5_") as td:
            root = Path(td)
            src = root / "public"
            dst = root / "dist"
            (src / "lightfield").mkdir(parents=True)
            (dst / "lightfield").mkdir(parents=True)

            payload = b"WEBP_LIGHTFIELD_FRAME_" * 500  # ~11 KB
            sf = src / "lightfield" / "a00_f000.webp"
            df = dst / "lightfield" / "a00_f000.webp"
            sf.write_bytes(payload)
            df.write_bytes(payload)  # Separate copy on disk
            self.assertNotEqual(sf.stat().st_ino, df.stat().st_ino)

            eng = ApexSymbiontEngine(root / "state")
            dry = eng.thermal.hardlink_dedup(src, dst, min_bytes=1024, dry_run=True)
            self.assertTrue(dry["ok"], dry)
            self.assertEqual(dry["duplicate_files"], 1)
            self.assertEqual(dry["hardlinked_now"], 0)

            applied = eng.thermal.hardlink_dedup(src, dst, min_bytes=1024, dry_run=False)
            self.assertTrue(applied["ok"], applied)
            self.assertEqual(applied["hardlinked_now"], 1)
            # Same inode proves 0-byte NTFS/POSIX hardlink!
            self.assertEqual(sf.stat().st_ino, df.stat().st_ino)
            self.assertEqual(df.read_bytes(), payload)

            # Second pass recognizes already_hardlinked=1
            second = eng.thermal.hardlink_dedup(src, dst, min_bytes=1024, dry_run=False)
            self.assertEqual(second["already_hardlinked"], 1)
            self.assertEqual(second["duplicate_files"], 0)

            # Heat map finds recently touched cache folder
            pc = root / "dev" / "proj" / ".pytest_cache"
            pc.mkdir(parents=True)
            hm = eng.thermal.scan_io_heat_map(roots=[str(root / "dev")])
            self.assertTrue(hm["ok"])
            self.assertTrue(any(d["name"] == ".pytest_cache" for d in hm["hot_directories"]))

    def test_06_pillar6_stigmergic_conflict_radar_pain_antibodies_and_3node_broker(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_apex_p6_") as td:
            eng = ApexSymbiontEngine(Path(td) / "state", genesis_ref=_MockGenesis())

            # Agent A claims isolated test port 18899 + file
            c1 = eng.broker.claim_zone("codex-a", repo="E:/DEV/webSK", paths=["E:/DEV/webSK/web/src/main.ts"], ports=[18899])
            self.assertTrue(c1["ok"])
            self.assertTrue(c1["collision_free"])

            # Agent B checking same port/file detects collision!
            chk = eng.broker.check_conflict("antigravity-b", paths=["E:/DEV/webSK/web/src/main.ts"], ports=[18899])
            self.assertTrue(chk["ok"])
            self.assertFalse(chk["safe"])
            self.assertTrue(any(c["owner"] == "codex-a" for c in chk["conflicts"]))

            # Releasing A clears collision
            eng.broker.release_zone("codex-a")
            chk2 = eng.broker.check_conflict("antigravity-b", paths=["E:/DEV/webSK/web/src/main.ts"])
            self.assertTrue(chk2["safe"])

            # Pain antibody publish + recall
            ab = eng.broker.publish_pain_antibody(
                "CldApi.dll CfGetSyncRootInfoByPath leaks 39 handles/min",
                "Win11 CldApi internal OpenProcess(0x1410)",
                "Use SyncRootManager registry + GetFileAttributesW",
                scope="win-desktop",
                agent_id="antigravity",
            )
            self.assertTrue(ab["ok"])
            rec = eng.broker.recall_pain_antibodies(query="CldApi handles")
            self.assertGreaterEqual(rec["count"], 1)

            # 3-Node Hardware Auction Broker:
            # Linux pytest -> picks svhome (6% CPU, Linux)
            r_lin = eng.broker.route_hardware_job("pytest_linux")
            self.assertTrue(r_lin["ok"])
            self.assertEqual(r_lin["selected_node"], "svhome")

            # AutoCAD DXF -> win-desktop is 72% CPU while DaoChienThang is 12% CPU + has autocad!
            r_cad = eng.broker.route_hardware_job("autocad_dxf")
            self.assertTrue(r_cad["ok"])
            self.assertEqual(r_cad["selected_node"], "DaoChienThang")

    def test_07_live_daemon_apex_routes_cli_and_law6_exact_6_mcp_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory(prefix="chimera_apex_e2e_", ignore_cleanup_errors=True) as td:
            cfg = OpsConfig(
                node_name="apex-test",
                dashboard_bind="127.0.0.1:0",
                beam_port=0,
                query_port=0,
                rpc_v4_port=0,
                rpc_v6_port=0,
                warp_port=0,
                immortal_v4_port=0,
                immortal_v6_port=0,
                nat_punch_port=0,
                edge_proxy_port=-1,
                phantom_enabled=False,
            )
            daemon = ChimeraDaemon(config=cfg, ops_dir=Path(td), auto_seed_on_empty=False)
            daemon.start()
            try:
                base = f"http://127.0.0.1:{daemon.http_addr[1]}"

                c, st = _http_json(f"{base}/v1/apex/status")
                self.assertEqual(c, 200, st)
                self.assertTrue(st["ok"])
                self.assertEqual(st["engine"], "CHIMERA_APEX_SYMBIONT_V1")

                c, br = _http_json(f"{base}/v1/apex/broker/route", method="POST", payload={"task_kind": "generic"})
                self.assertEqual(c, 200, br)
                self.assertTrue(br["ok"])

                c, ph = _http_json(f"{base}/v1/apex/phoenix/capture", method="POST", payload={"name": "e2e"})
                self.assertEqual(c, 200, ph)
                self.assertTrue(ph["under_200kb"])

                # Law 6: /mcp exposes EXACTLY 6 tools + apex_status works inside chimera_hive_cortex
                mcp_hdrs = {"Accept": "application/json, text/event-stream"}
                c, tl = _http_json(
                    f"{base}/mcp",
                    method="POST",
                    payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers=mcp_hdrs,
                )
                self.assertEqual(c, 200, tl)
                self.assertEqual(len(tl["result"]["tools"]), 6)

                c, mc = _http_json(
                    f"{base}/mcp",
                    method="POST",
                    payload={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "chimera_hive_cortex", "arguments": {"action": "apex_status"}},
                    },
                    headers=mcp_hdrs,
                )
                self.assertEqual(c, 200, mc)
                self.assertNotIn("error", mc, mc)
                self.assertEqual(json.loads(mc["result"]["content"][0]["text"])["engine"], "CHIMERA_APEX_SYMBIONT_V1")

                # CLI check: aether apex status
                env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
                pc = subprocess.run(
                    [sys.executable, "-m", "chimera_tp", "aether", "--state", td, "apex", "status"],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=20,
                )
                self.assertEqual(pc.returncode, 0, pc.stderr)
                self.assertEqual(json.loads(pc.stdout)["engine"], "CHIMERA_APEX_SYMBIONT_V1")
            finally:
                daemon.close()


if __name__ == "__main__":
    unittest.main()
