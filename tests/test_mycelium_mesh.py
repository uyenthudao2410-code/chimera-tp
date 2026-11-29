"""Tests for CHIMERA-MYCELIUM 3-node Sovereign Mesh (federated / island / spore_only)."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from chimera_tp.platform.mycelium_mesh import MyceliumMeshEngine  # noqa: E402
from chimera_tp.platform.spore import SporeEngine  # noqa: E402


def _start_mesh_http_node(engine: MyceliumMeshEngine) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/.well-known/chimera.json":
                self._send(
                    200,
                    {
                        "ok": True,
                        "node_name": engine.node_name,
                        "zero_weight": {
                            "daemon_ram_mb": 31.0,
                            "host_free_ram_gb": 8.0,
                            "host_total_ram_gb": 16.0,
                            "cpu_threads": 12 if engine.node_name == "DaoChienThang" else 4,
                        },
                    },
                )
                return
            if self.path == "/v1/topology/spore/download":
                res = engine.export_spore_b64()
                self._send(200 if res.get("ok") else int(res.get("status") or 404), res)
                return
            self._send(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln > 0 else {}
            tok = self.headers.get("X-Chimera-Peer-Auth")
            if not engine.verify_peer_auth(tok, is_loopback=False):
                self._send(403, {"ok": False, "error": "peer_auth_denied"})
                return
            if self.path == "/v1/topology/relay":
                hop = int(self.headers.get("X-Chimera-Relay-Hop") or "0")
                res = engine.relay_to_peer(
                    target_peer=str(body.get("target_peer") or ""),
                    method=str(body.get("method") or "GET"),
                    path=str(body.get("path") or ""),
                    payload=body.get("payload"),
                    timeout_s=float(body.get("timeout_s") or 3.0),
                    hop_count=hop,
                )
                self._send(200 if res.get("ok") else int(res.get("status") or 403), res)
                return
            if self.path == "/v1/topology/teleport/receive":
                res = engine.apply_teleport_capsule(body.get("capsule") or {})
                self._send(200 if res.get("ok") else int(res.get("status") or 403), res)
                return
            self._send(404, {"ok": False, "error": "not_found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


class TestMyceliumMesh(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.servers: list[ThreadingHTTPServer] = []

        self.dir_win = self.root / "win"
        self.dir_hub = self.root / "svhome"
        self.dir_home = self.root / "daochienthang"
        self.vault_dir = self.root / "F_ChimeraColdVault"

        secret = "test-shared-mycelium-secret-2026"
        for d in (self.dir_win, self.dir_hub, self.dir_home):
            d.mkdir(parents=True)
            (d / "peer.secret").write_text(secret, encoding="utf-8")

        self.win = MyceliumMeshEngine(chimera_dir=self.dir_win, node_name="win-desktop")
        self.hub = MyceliumMeshEngine(chimera_dir=self.dir_hub, node_name="svhome")
        self.home = MyceliumMeshEngine(chimera_dir=self.dir_home, node_name="DaoChienThang")

    def tearDown(self) -> None:
        for s in self.servers:
            try:
                s.shutdown()
                s.server_close()
            except Exception:
                pass
        self._tmp.cleanup()

    def test_01_default_island_mode_blocks_all_outbound_and_inbound_mesh(self) -> None:
        # Fresh node MUST default to `island` (Zero-Trust safe default!)
        self.assertEqual(self.home.mode, "island")
        self.assertFalse(self.home.verify_peer_auth("test-shared-mycelium-secret-2026", is_loopback=False))

        # Outbound probe, relay, solar offload, and spore pull all strictly blocked in `island`
        pr = self.home.probe_mesh()
        self.assertTrue(pr["isolation_enforced"])
        self.assertEqual(pr["probed"], 0)

        rel = self.home.relay_to_peer(target_peer="svhome", path="/.well-known/chimera.json")
        self.assertFalse(rel["ok"])
        self.assertEqual(rel["status"], 403)

        sp = self.home.pull_spore_oneway(source_url="http://127.0.0.1:9999")
        self.assertFalse(sp["ok"])
        self.assertEqual(sp["status"], 403)

        plan = self.home.plan_solar_shift(workload="heavy_test", local_user_active=True)
        self.assertEqual(plan["selected_node"], "DaoChienThang")
        self.assertIn("sovereign_island", plan["reason"])

    def test_02_spore_only_allows_oneway_spore_pull_but_blocks_relay_and_push(self) -> None:
        # Pack a real valid chimera.spore on `win` and serve it
        spore_eng = SporeEngine(chimera_dir=self.dir_win)
        spore_file = self.dir_win / "chimera.spore"
        packed = spore_eng.pack(str(spore_file))
        self.assertTrue(packed.get("ok"))

        srv_w, url_w = _start_mesh_http_node(self.win)
        self.servers.append(srv_w)

        # Put `home` into `spore_only`: still blocks relay/teleport/inbound, allows 1-way spore pull!
        sw = self.home.set_mode("spore_only", spore_source_url=url_w)
        self.assertTrue(sw["ok"])
        self.assertEqual(self.home.mode, "spore_only")
        self.assertFalse(self.home.verify_peer_auth("test-shared-mycelium-secret-2026", is_loopback=False))

        rel = self.home.relay_to_peer(target_peer="win-desktop", path="/.well-known/chimera.json")
        self.assertFalse(rel["ok"])
        self.assertEqual(rel["status"], 403)

        pull = self.home.pull_spore_oneway(hatch=True)
        self.assertTrue(pull["ok"])
        self.assertTrue(pull["one_way_zero_upload"])
        self.assertTrue((self.dir_home / "chimera.spore").is_file())
        self.assertGreater(pull["bytes"], 500)

    def test_03_federated_3node_phantom_triangle_relay_solar_shift_teleport_and_cold_vault(self) -> None:
        # Activate `federated` mode on all 3 nodes
        self.win.set_mode("federated", role="workstation")
        self.hub.set_mode("federated", role="hub")
        self.home.set_mode("federated", role="home_forge", cold_vault_dir=str(self.vault_dir))

        srv_hub, url_hub = _start_mesh_http_node(self.hub)
        srv_home, url_home = _start_mesh_http_node(self.home)
        self.servers.extend([srv_hub, srv_home])

        # Hub knows DaoChienThang directly (LAN); Win reaches DaoChienThang via Hub (PHANTOM-TRIANGLE!)
        self.hub.register_peer(name="DaoChienThang", endpoints=[url_home], role="home_forge", cpu_threads=12, ram_gb=16.0)
        self.win.register_peer(name="svhome", endpoints=[url_hub], role="hub", cpu_threads=4, ram_gb=10.0)
        self.win.register_peer(
            name="DaoChienThang",
            endpoints=[],  # Forces PHANTOM-TRIANGLE relay through svhome!
            relay_via="svhome",
            role="home_forge",
            cpu_threads=12,
            ram_gb=16.0,
            cold_vault_dir=str(self.vault_dir),
        )

        # 1) Probe mesh from win -> reaches both svhome (direct) and DaoChienThang (via svhome hub!)
        pr = self.win.probe_mesh(timeout_s=2.5)
        self.assertTrue(pr["ok"])
        self.assertEqual(pr["reachable_count"], 2)
        by_name = {p["name"]: p for p in pr["peers"]}
        self.assertEqual(by_name["svhome"]["route"], "direct")
        self.assertEqual(by_name["DaoChienThang"]["route"], "phantom_triangle_via:svhome")

        # 2) Solar-Shift selects home_forge (12T Ryzen) when workstation user is active
        plan = self.win.plan_solar_shift(workload="heavy_test", local_user_active=True)
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["selected_node"], "DaoChienThang")

        # 3) Akashic-Teleport pushes capsule from win -> svhome -> DaoChienThang
        (self.dir_win / "antibodies.json").write_text(
            json.dumps([{"error_sig": "PS51 &&", "fix_hint": "use semicolon", "api_key": "SHOULD_BE_SCRUBBED"}]),
            encoding="utf-8",
        )
        tp = self.win.teleport_sync(target_peer="DaoChienThang")
        self.assertTrue(tp["ok"])
        self.assertEqual(tp["route"], "phantom_triangle_via:svhome")
        inbox = json.loads((self.dir_home / "teleport_inbox.json").read_text(encoding="utf-8"))
        self.assertIn("win-desktop", inbox["by_source"])
        # Verify secret scrubbing worked!
        ab_recv = inbox["by_source"]["win-desktop"]["antibodies"][0]
        self.assertNotIn("api_key", ab_recv)

        # 4) Anti-SSRF & bad auth rejected cleanly
        self.assertFalse(self.hub.verify_peer_auth("wrong-secret", is_loopback=False))
        ssrf = self.hub.relay_to_peer(target_peer="DaoChienThang", path="/v1/secrets/get")
        self.assertFalse(ssrf["ok"])
        self.assertEqual(ssrf["status"], 403)

        # 5) Cold-Vault snapshot on DaoChienThang packs knowledge files & NEVER packs peer.secret
        snap = self.home.snapshot_cold_vault(label="unit_test")
        self.assertTrue(snap["ok"])
        self.assertTrue(Path(snap["snapshot_file"]).is_file())
        self.assertNotIn("peer.secret", snap["packed_files"])
        self.assertIn("teleport_inbox.json", snap["packed_files"])

        # 6) 1-Click UI default target_peer auto-picks primary peer
        tp_auto = self.win.teleport_sync()
        self.assertTrue(tp_auto["ok"])
        self.assertEqual(tp_auto["route"], "phantom_triangle_via:svhome")

    def test_04_dashboard_ui_markers_and_live_mode_switch_flow(self) -> None:
        import urllib.request

        from chimera_tp.autopilot import OpsConfig
        from chimera_tp.dashboard import ChimeraDaemon
        from chimera_tp.universe_ui import UNIVERSE_DASHBOARD_HTML

        for marker in ("h-mode", "m-bar", "pane-mesh", "m-modes", "m-peers", "setMode", "mprobe", "msolar", "mtp", "mvault", "mspore"):
            self.assertIn(marker, UNIVERSE_DASHBOARD_HTML)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            cfg = OpsConfig(
                role="server",
                node_name="mycelium_ui_unit",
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
            daemon = ChimeraDaemon(config=cfg, ops_dir=root / "ops", auto_seed_on_empty=False).start()
            base = f"http://127.0.0.1:{daemon.http_addr[1]}"
            try:
                # Toggle mode via loopback dashboard endpoint (uses ephemeral mycelium in ops_dir!)
                req = urllib.request.Request(
                    f"{base}/v1/topology/mode",
                    data=json.dumps({"mode": "spore_only", "reason": "ui_test"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                res = json.loads(urllib.request.urlopen(req, timeout=5.0).read().decode("utf-8"))
                self.assertTrue(res["ok"])
                self.assertEqual(res["mode"], "spore_only")

                pulse = json.loads(urllib.request.urlopen(f"{base}/api/pulse", timeout=5.0).read().decode("utf-8"))
                myc = (pulse.get("platform") or {}).get("mycelium") or {}
                self.assertEqual(myc.get("mode"), "spore_only")
                ops = {f["op"] for f in pulse.get("flows", [])}
                self.assertIn("MYCELIUM_SET_MODE", ops)
            finally:
                daemon.close()


if __name__ == "__main__":
    unittest.main()
