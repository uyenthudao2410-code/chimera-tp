"""CHIMERA-HYPERION 6-Organ 3-Node Evolutionary Fabric Tests.

Spins up a real 3-node HTTP mesh (`win-desktop` <-> `svhome` Hub <-> `DaoChienThang` Forge)
plus a local HTTP fetch fixture to verify ALL 6 evolutionary organs end-to-end:
  1. BifrostShadowForge  — PHANTOM-TRIANGLE off-host AST + unittest execution + BLAKE2s dedup + hook precog
  2. ContinuumTeleport   — Follow-the-Sun WIP diff capture + secret scrubbing + non-destructive receive
  3. DarwinArena         — 0-token replay tournament offloaded to Forge + Law 6 (auto_activated=False)
  4. MirageCAS           — 3-tier BLAKE2s put/dedup/Cold-Vault replication + L3 rehydration on miss
  5. HydraMultiISP       — Multi-node probe + offloaded fetch + strict anti-SSRF guard
  6. ImmuneSwarm         — Zero-Knowledge sanitization (no paths/IPs/secrets) + 1-way Spore-Only pull vs Island block
"""

from __future__ import annotations

import base64
import http.server
import json
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from typing import Any

from chimera_tp.platform.hyperion_mesh import HyperionEvolutionEngine, scrub_secrets, zk_sanitize
from chimera_tp.platform.mycelium_mesh import MyceliumMeshEngine


def _start_hyperion_node_server(mesh: MyceliumMeshEngine, hyp: HyperionEvolutionEngine) -> tuple[http.server.ThreadingHTTPServer, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _tok(self) -> str | None:
            return self.headers.get("X-Chimera-Peer-Auth") or self.headers.get("Authorization")

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/.well-known/chimera.json":
                return self._send(200, {"ok": True, "node": mesh.node_name, "mode": mesh.mode})
            if parsed.path == "/v1/hyperion/immune/pack":
                if mesh.mode == "island":
                    return self._send(403, {"ok": False, "error": "sovereign_island_blocks_immune_export"})
                res = hyp.immune_export_pack()
                return self._send(200 if res.get("ok") else 403, res)
            if not mesh.verify_peer_auth(self._tok(), is_loopback=False):
                return self._send(403, {"ok": False, "error": "peer_auth_denied"})
            if parsed.path == "/v1/hyperion/cas/get":
                dg = (qs.get("digest") or [""])[0]
                res = hyp.cas_get(digest=dg, include_data=True)
                return self._send(200 if res.get("ok") else int(res.get("status") or 404), res)
            if parsed.path == "/v1/hyperion/hydra/probe":
                tu = (qs.get("test_url") or [""])[0]
                al = (qs.get("allow_loopback") or ["0"])[0] in ("1", "true")
                res = hyp.hydra_probe_local(test_url=tu, allow_loopback=al)
                return self._send(200 if res.get("ok") else 400, res)
            return self._send(404, {"ok": False, "error": parsed.path})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            if not mesh.verify_peer_auth(self._tok(), is_loopback=False):
                return self._send(403, {"ok": False, "error": "peer_auth_denied"})
            if parsed.path == "/v1/topology/relay":
                hop = int(self.headers.get("X-Chimera-Relay-Hop") or body.get("hop_count") or 0)
                res = mesh.relay_to_peer(
                    target_peer=str(body.get("target_peer") or ""),
                    method=str(body.get("method") or "GET"),
                    path=str(body.get("path") or "/.well-known/chimera.json"),
                    payload=body.get("payload") if isinstance(body.get("payload"), dict) else None,
                    timeout_s=float(body.get("timeout_s") or 6.0),
                    hop_count=hop,
                )
                return self._send(200 if res.get("ok") else int(res.get("status") or 403), res)
            route_map = {
                "/v1/hyperion/bifrost/exec": "bifrost_exec",
                "/v1/hyperion/continuum/receive": "continuum_receive",
                "/v1/hyperion/darwin/exec": "darwin_exec",
                "/v1/hyperion/cas/put": "cas_put",
                "/v1/hyperion/hydra/fetch": "hydra_fetch",
            }
            if parsed.path in route_map:
                res = hyp.dispatch(route_map[parsed.path], **body)
                return self._send(200 if res.get("ok") else int(res.get("status") or 400), res)
            return self._send(404, {"ok": False, "error": parsed.path})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _start_dummy_web_server() -> tuple[http.server.ThreadingHTTPServer, str]:
    class WebHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            html = b"<html><head><title>Hydra Residential Fixture</title></head><body><h1>Hello 3-Node Mesh</h1><script>ignore()</script></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), WebHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/page"


class TestHyperionEvolution(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.secret = "hyperion-shared-mesh-secret-999"
        self.dirs = {}
        self.meshes: dict[str, MyceliumMeshEngine] = {}
        self.hyps: dict[str, HyperionEvolutionEngine] = {}
        for name in ("win-desktop", "svhome", "DaoChienThang", "spore-guest", "island-solo"):
            d = self.root / name
            d.mkdir(parents=True, exist_ok=True)
            if name != "island-solo":
                (d / "peer.secret").write_text(self.secret + "\n", encoding="utf-8")
            self.dirs[name] = d
            m = MyceliumMeshEngine(chimera_dir=d, node_name=name)
            self.meshes[name] = m
            self.hyps[name] = HyperionEvolutionEngine(mesh=m, chimera_dir=d)

        self.vault_dir = self.root / "ColdVault340GB"
        self.vault_dir.mkdir()
        self.meshes["win-desktop"].set_mode("federated", role="workstation")
        self.meshes["svhome"].set_mode("federated", role="hub")
        self.meshes["DaoChienThang"].set_mode("federated", role="home_forge", cold_vault_dir=str(self.vault_dir))
        self.meshes["spore-guest"].set_mode("spore_only", role="workstation")
        self.meshes["island-solo"].set_mode("island", role="workstation")

        self.servers: list[http.server.ThreadingHTTPServer] = []
        self.urls: dict[str, str] = {}
        for name in ("win-desktop", "svhome", "DaoChienThang"):
            srv, url = _start_hyperion_node_server(self.meshes[name], self.hyps[name])
            self.servers.append(srv)
            self.urls[name] = url

        web_srv, self.web_url = _start_dummy_web_server()
        self.servers.append(web_srv)

        # Wire PHANTOM-TRIANGLE: win-desktop reaches DaoChienThang via svhome Hub
        self.meshes["svhome"].register_peer(name="DaoChienThang", endpoints=[self.urls["DaoChienThang"]], role="home_forge", cpu_threads=12, ram_gb=16.0, cold_vault_dir=str(self.vault_dir))
        self.meshes["svhome"].register_peer(name="win-desktop", endpoints=[self.urls["win-desktop"]], role="workstation", cpu_threads=12, ram_gb=32.0)
        self.meshes["win-desktop"].register_peer(name="svhome", endpoints=[self.urls["svhome"]], role="hub", cpu_threads=4, ram_gb=10.0)
        self.meshes["win-desktop"].register_peer(name="DaoChienThang", endpoints=[], relay_via="svhome", role="home_forge", cpu_threads=12, ram_gb=16.0, cold_vault_dir=str(self.vault_dir))
        self.meshes["DaoChienThang"].register_peer(name="svhome", endpoints=[self.urls["svhome"]], role="hub", cpu_threads=4, ram_gb=10.0)
        self.meshes["DaoChienThang"].register_peer(name="win-desktop", endpoints=[], relay_via="svhome", role="workstation", cpu_threads=12, ram_gb=32.0)

    def tearDown(self) -> None:
        for s in self.servers:
            s.shutdown()
            s.server_close()
        self.td.cleanup()

    def test_01_bifrost_offhost_triangle_exec_dedup_and_precog_verdict(self) -> None:
        win = self.hyps["win-desktop"]
        ok_res = win.bifrost_verify(
            rel_path="calc.py",
            content="def mul(a, b): return a * b\n",
            test_code="import unittest\nfrom calc import mul\nclass T(unittest.TestCase):\n    def test_m(self): self.assertEqual(mul(3, 4), 12)\n",
        )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["executed_on"], "DaoChienThang")
        self.assertEqual(ok_res["route"], "phantom_triangle_via:svhome")
        self.assertTrue(ok_res["tests_ok"])
        self.assertEqual(ok_res["local_cpu_burned_pct"], 0.0)

        # Second identical call hits BLAKE2s dedup cache on DaoChienThang
        dedup_res = win.bifrost_verify(
            rel_path="calc.py",
            content="def mul(a, b): return a * b\n",
            test_code="import unittest\nfrom calc import mul\nclass T(unittest.TestCase):\n    def test_m(self): self.assertEqual(mul(3, 4), 12)\n",
        )
        self.assertTrue(dedup_res["dedup_hit"])

        # Broken syntax records unseen FAIL verdict for Coding Agent hook injection
        bad_res = win.bifrost_verify(rel_path="broken.py", content="def nope(:\n    pass\n")
        self.assertFalse(bad_res["ok"])
        self.assertFalse(bad_res["syntax_ok"])
        verdicts = json.loads(win.bifrost_verdicts_path.read_text(encoding="utf-8"))["verdicts"]
        self.assertFalse(verdicts[0]["ok"])
        self.assertFalse(verdicts[0]["seen_by_hook"])

    def test_02_continuum_follow_the_sun_git_diff_scrub_and_non_destructive_receive(self) -> None:
        repo = self.root / "sample_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@local"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)
        # Dirty uncommitted edit including an accidental secret that MUST be scrubbed
        (repo / "app.py").write_text("x = 2\nAPI_KEY = 'sk-1234567890abcdefghijklmnop'\n", encoding="utf-8")

        pushed = self.hyps["win-desktop"].continuum_push(
            repo_dir=str(repo),
            active_files=["app.py:2"],
            pinned_coords=["app.py:1-2"],
            note="Going home to continue work",
        )
        self.assertTrue(pushed["ok"])
        self.assertEqual(pushed["route"], "phantom_triangle_via:svhome")
        self.assertFalse(pushed["remote"]["dirty_working_tree_touched"])

        patch_txt = Path(pushed["remote"]["patch_file"]).read_text(encoding="utf-8")
        self.assertIn("x = 2", patch_txt)
        self.assertNotIn("sk-1234567890abcdefghijklmnop", patch_txt)
        self.assertIn("[REDACTED_SECRET]", patch_txt)

    def test_03_darwin_0token_offload_and_law6_no_auto_activate(self) -> None:
        res = self.hyps["win-desktop"].darwin_run(max_events=64)
        self.assertTrue(res["ok"])
        self.assertEqual(res["executed_on"], "DaoChienThang")
        self.assertEqual(res["route"], "phantom_triangle_via:svhome")
        self.assertEqual(res["llm_tokens_burned"], 0)
        self.assertFalse(res["auto_activated"])
        self.assertGreater(res["token_reduction_pct"], 15.0)
        self.assertTrue(res["promotion_ready"])

    def test_04_mirage_cas_cold_vault_replication_and_l3_rehydration(self) -> None:
        win = self.hyps["win-desktop"]
        home = self.hyps["DaoChienThang"]
        payload = b"chimera-dependency-wheel-bytes-" * 300
        b64 = base64.b64encode(payload).decode("ascii")

        p1 = win.cas_put(data_b64=b64, logical_name="demo.whl", tag="python_wheel")
        self.assertTrue(p1["ok"])
        self.assertFalse(p1["dedup_hit"])
        self.assertEqual(p1["replicated"]["peer"], "DaoChienThang")
        self.assertEqual(p1["replicated"]["route"], "phantom_triangle_via:svhome")
        dg = p1["digest"]

        # Repeat put hits local dedup
        p2 = win.cas_put(data_b64=b64, logical_name="demo.whl", tag="python_wheel", replicate_to_vault=False)
        self.assertTrue(p2["dedup_hit"])

        # Delete local L1 copy on win-desktop -> must transparently rehydrate from DaoChienThang Cold Vault!
        local_obj = win._cas_root() / dg[:2] / f"{dg}.z"
        local_obj.unlink()
        self.assertFalse(local_obj.is_file())
        self.assertTrue((self.vault_dir / "cas" / dg[:2] / f"{dg}.z").is_file())

        got = win.cas_get(digest=dg)
        self.assertTrue(got["ok"])
        self.assertEqual(got["source"], "L3_vault:DaoChienThang")
        self.assertTrue(got["l1_warmed"])
        self.assertEqual(base64.b64decode(got["data_b64"]), payload)
        self.assertTrue(local_obj.is_file())

    def test_05_hydra_multi_isp_grid_offload_and_ssrf_guard(self) -> None:
        win = self.hyps["win-desktop"]
        # SSRF guard MUST block cloud metadata / private IPs by default
        blocked = win.hydra_offload_fetch(url="http://169.254.169.254/latest/meta-data/")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], 403)

        # Grid probe discovers all 3 nodes & recommends home_forge for browser offload
        grid = win.hydra_probe_grid(test_url=self.web_url, allow_loopback=True)
        self.assertTrue(grid["ok"])
        self.assertEqual(grid["nodes_probed"], 3)
        self.assertEqual(grid["healthy_paths"], 3)
        self.assertEqual(grid["recommended_browser_node"], "DaoChienThang")

        # Offloaded fetch executes on DaoChienThang via PHANTOM-TRIANGLE
        fetched = win.hydra_offload_fetch(url=self.web_url, allow_loopback=True)
        self.assertTrue(fetched["ok"])
        self.assertEqual(fetched["executed_on"], "DaoChienThang")
        self.assertEqual(fetched["route"], "phantom_triangle_via:svhome")
        self.assertEqual(fetched["title"], "Hydra Residential Fixture")
        self.assertIn("Hello 3-Node Mesh", fetched["excerpt"])

    def test_06_immune_swarm_zero_knowledge_and_sovereignty_boundaries(self) -> None:
        # Distill antibody on svhome Hub containing path, IP, email, and secret -> MUST all be stripped!
        hub = self.hyps["svhome"]
        d = hub.immune_distill(
            error_sig="Failed at C:\\Users\\Admin\\secret.py connecting 100.87.148.30 with token=gho_abcdef123456789012",
            fix_hint="Contact ops@example.com or switch to /home/svhome/safe.py using semicolon",
            domain="mesh",
        )
        self.assertTrue(d["ok"])
        ab = d["antibody"]
        for leak in ("C:\\Users\\Admin", "100.87.148.30", "gho_abcdef123456789012", "ops@example.com", "/home/svhome"):
            self.assertNotIn(leak, ab["error_sig"])
            self.assertNotIn(leak, ab["fix_hint"])

        # Spore-Only guest CAN pull 1-way with 0 private bytes uploaded!
        guest = self.hyps["spore-guest"]
        pulled = guest.immune_pull_pack(source_url=self.urls["svhome"])
        self.assertTrue(pulled["ok"])
        self.assertEqual(pulled["private_bytes_uploaded"], 0)
        self.assertEqual(pulled["new_merged"], 1)

        # Spore-Only guest CANNOT push Continuum or offload 2-way mesh RPC!
        self.assertFalse(guest.continuum_push(repo_dir=str(self.root))["ok"])

        # Island node blocks BOTH pull AND export strictly!
        island = self.hyps["island-solo"]
        blocked_pull = island.immune_pull_pack(source_url=self.urls["svhome"])
        self.assertFalse(blocked_pull["ok"])
        self.assertEqual(blocked_pull["status"], 403)
        self.assertFalse(island.immune_export_pack()["ok"])

        # Dashboard UI includes Hyperion 6-organ controls
        from chimera_tp.universe_ui import UNIVERSE_DASHBOARD_HTML
        for k in ("bifrost/verify", "continuum/push", "darwin/run", "cas/stats", "hydra/grid", "immune/pull"):
            self.assertIn(k, UNIVERSE_DASHBOARD_HTML)


if __name__ == "__main__":
    unittest.main()
