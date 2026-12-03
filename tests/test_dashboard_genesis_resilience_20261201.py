"""Regression tests for Dashboard UI resilience, Genesis Peer Fossils, Operator-Host Gate, and 0ms SSR Hydration."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.platform.genesis.capability import Membership, _safe_tensor
from chimera_tp.platform.substrate import _is_trusted_operator_host
from chimera_tp.universe_ui import UNIVERSE_DASHBOARD_HTML


class TestDashboardGenesisResilience20261201(unittest.TestCase):
    def test_01_membership_peer_fossil_persistence_and_safe_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fossil_path = Path(td) / "peer_fossils.json"
            pin1 = {
                "key": "d1bafbd789f0" + "a" * 52,
                "url": "http://192.168.1.7:9780",
                "ring": 1,
                "project": "",
            }
            pin2 = {
                "key": "b2c3d4e5f607" + "b" * 52,
                "url": "http://100.99.99.99:9780",
                "ring": 2,
                "project": "guest-proj",
            }
            pin_unseen = {
                "key": "f0e1d2c3b4a5" + "c" * 52,
                "url": "http://192.168.1.99:9780",
                "ring": 1,
                "project": "",
            }

            clock_now = [100.0]
            m1 = Membership("0" * 64, clock=lambda: clock_now[0], fossil_path=fossil_path)
            m1.heard(
                pin1,
                "DaoChienThang",
                {
                    "os": "windows",
                    "arch": "amd64",
                    "cpu_threads": 12,
                    "gpu_tier": "cuda_old",
                    "vram_gb": 3.0,
                    "tools": ["docker", "node", "python"],
                    "sandbox": True,
                    "free_ram_gb": 13.8,
                    "ram_pct": 13.0,
                },
                rtt_ms=1.2,
            )
            self.assertTrue(fossil_path.exists())

            # Simulate full daemon restart while DaoChienThang is asleep (m2.seen is empty!)
            m2 = Membership("0" * 64, clock=lambda: 500.0, fossil_path=fossil_path)
            rows = m2.rows("svhome", {"os": "linux"}, [pin1, pin2, pin_unseen], "federated")
            by_id = {r["id"]: r for r in rows}

            # 1) Persisted fossil hydrates DaoChienThang name & hardware even while sleeping
            dct = by_id[pin1["key"]]
            self.assertFalse(dct["online"])
            self.assertEqual(dct["name"], "DaoChienThang")
            self.assertEqual(dct["tensor"]["tools"], ["docker", "node", "python"])
            self.assertEqual(dct["tensor"]["cpu_threads"], 12)
            self.assertEqual(dct["tensor"]["os"], "windows")

            # 2) Unseen Ring 1 peer STILL guarantees safe tensor schema (tools=[], os='', arch='')
            unseen = by_id[pin_unseen["key"]]
            self.assertFalse(unseen["online"])
            self.assertEqual(unseen["name"], pin_unseen["key"][:12])
            self.assertIsInstance(unseen["tensor"]["tools"], list)
            self.assertEqual(unseen["tensor"]["tools"], [])
            self.assertIsInstance(unseen["tensor"]["os"], str)

            # 3) Cold-start deterministic fallback resolves unseen peer via URL/mesh mapping (Ring 1 only)
            fallbacks = {
                pin_unseen["key"]: {"name": "ColdVault", "tensor": {"os": "windows", "cpu_threads": 12, "tools": []}},
                pin2["key"]: {"name": "LeakedGuest", "tensor": {"os": "linux"}},
            }
            rows_fb = m2.rows("svhome", {"os": "linux"}, [pin2, pin_unseen], "federated", fallbacks=fallbacks)
            fb_by_id = {r["id"]: r for r in rows_fb}
            self.assertEqual(fb_by_id[pin_unseen["key"]]["name"], "ColdVault")
            self.assertEqual(fb_by_id[pin_unseen["key"]]["tensor"]["cpu_threads"], 12)
            # Ring 2 guest privacy: never leaks fallback name
            self.assertEqual(fb_by_id[pin2["key"]]["name"], pin2["key"][:12])
            self.assertEqual(_safe_tensor(None), {"tools": [], "os": "", "arch": ""})

    def test_02_operator_host_gate_allows_tailscale_serve_and_blocks_spoofing(self) -> None:
        with patch.dict(os.environ, {"CHIMERA_OPERATOR_HOSTS": "svhome.tail0e4032.ts.net,other.ts.net"}):
            self.assertTrue(_is_trusted_operator_host("127.0.0.1:9780", client_ip="127.0.0.1"))
            self.assertTrue(_is_trusted_operator_host("svhome.tail0e4032.ts.net:9781", client_ip="127.0.0.1"))
            self.assertTrue(_is_trusted_operator_host("SVHOME.TAIL0E4032.TS.NET.", client_ip="::1"))
            # Spoofed remote TCP client MUST be rejected even with trusted Host header
            self.assertFalse(_is_trusted_operator_host("svhome.tail0e4032.ts.net:9781", client_ip="100.72.186.41"))
            self.assertFalse(_is_trusted_operator_host("127.0.0.1:9780", client_ip="100.72.186.41"))
            # Untrusted host on loopback MUST be rejected
            self.assertFalse(_is_trusted_operator_host("evil.example.com:9781", client_ip="127.0.0.1"))

    def test_03_live_daemon_operator_host_routes_and_0ms_ssr_hydration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            cfg = OpsConfig(
                role="server",
                node_name="svhome_unit",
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
                daemon = ChimeraDaemon(config=cfg, ops_dir=root / "ops", auto_seed_on_empty=False).start()
                base = f"http://127.0.0.1:{daemon.http_addr[1]}"
                try:
                    # 1) Trusted Tailscale Serve operator host gets 200 OK on topology, hyperion, organ GET
                    for path in ("/v1/topology/status", "/v1/hyperion/status", "/v1/organ/status"):
                        req = urllib.request.Request(
                            f"{base}{path}",
                            headers={"Host": "svhome.tail0e4032.ts.net:9781"},
                        )
                        with urllib.request.urlopen(req, timeout=5.0) as r:
                            self.assertEqual(r.status, 200, path)
                            data = json.loads(r.read().decode("utf-8"))
                            self.assertTrue(data.get("ok"), f"{path}: {data}")

                    # 2) Untrusted host header still gets 403 on topology/hyperion
                    for path in ("/v1/topology/status", "/v1/hyperion/status"):
                        req = urllib.request.Request(
                            f"{base}{path}",
                            headers={"Host": "untrusted.example.invalid:9781"},
                        )
                        with self.assertRaises(urllib.error.HTTPError) as ctx:
                            urllib.request.urlopen(req, timeout=5.0)
                        self.assertEqual(ctx.exception.code, 403, path)

                    # 3) 0ms SSR hydration embeds platform + flows in GET / without prematurely loading genesis
                    with urllib.request.urlopen(f"{base}/", timeout=5.0) as r_html:
                        html = r_html.read().decode("utf-8")
                    m = re.search(r"window\.__INIT_STATE__=(.*?);let _et=", html, re.S)
                    self.assertIsNotNone(m, "missing __INIT_STATE__")
                    init_state = json.loads(m.group(1).replace("<\\/", "</"))
                    self.assertIn("platform", init_state)
                    self.assertIn("mycelium", init_state["platform"])
                    self.assertIn("flows", init_state)
                    self.assertIsNone(daemon.platform._genesis)
                finally:
                    daemon.close()

    def test_04_ui_handles_empty_genesis_tensor_renders_wol_and_isolates_pulse(self) -> None:
        self.assertIn("Promise.allSettled([api('/api/pulse'),gRef()])", UNIVERSE_DASHBOARD_HTML)
        self.assertIn("Đánh thức", UNIVERSE_DASHBOARD_HTML)
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        scripts = re.findall(r"<script>(.*?)</script>", UNIVERSE_DASHBOARD_HTML, re.S)
        self.assertEqual(len(scripts), 1)
        harness = r"""
const fs = require('fs');
const htmlScript = fs.readFileSync(process.argv[2], 'utf8');
const els = new Map();
function mkEl(id) {
  return {
    id, textContent: '', innerHTML: '', className: '', dataset: {}, style: {},
    classList: { toggle(){}, add(){}, remove(){}, contains(){ return false; } },
    getBoundingClientRect(){ return { width: 200, height: 80 }; },
    getContext(){ return { setTransform(){}, clearRect(){}, save(){}, restore(){}, beginPath(){}, moveTo(){}, lineTo(){}, closePath(){}, stroke(){}, fill(){}, fillText(){}, fillRect(){}, setLineDash(){} }; },
    focus(){},
  };
}
global.window = global;
global.devicePixelRatio = 1;
global.document = {
  hidden: false,
  body: { classList: { toggle(){} } },
  activeElement: { tagName: 'BODY' },
  getElementById(id){ if (!els.has(id)) els.set(id, mkEl(id)); return els.get(id); },
  querySelectorAll(){ return []; },
};
global.setTimeout = () => 1;
let wakeCalled = null;
global.fetch = async (url, opts) => {
  if (url === '/v1/genesis/status') {
    return {
      ok: true, status: 200, headers: { get: () => '' },
      async json() {
        return {
          ok: true, mode: 'federated', topology: { shape: 'p2p' },
          nodes: [
            { id: 'local1', name: 'svhome', local: true, online: true, ring: 1, tensor: { os: 'linux', tools: ['docker'] }, rtt_ms: 0 },
            { id: 'd1bafbd789f0', name: 'd1bafbd789f0', local: false, online: false, ring: 1, tensor: {} },
          ],
          evolution: { signals: { repetition: 0, latency: 0, resource: 0, quota: 0, recurring_error: 0 }, proposals: [] },
        };
      },
      async text() { return '{}'; },
    };
  }
  if (url === '/api/pulse') {
    return {
      ok: true, status: 200, headers: { get: () => '' },
      async text() {
        return JSON.stringify({
          ok: true,
          zero_weight: { daemon_ram_mb: 48.2, host_free_ram_gb: 7.1 },
          platform: {
            mycelium: { mode: 'federated', node: 'svhome', role: 'hub', os: 'linux', cpu_t: 4, ram_gb: 11, peers: [
              { n: 'DaoChienThang', r: 'home_forge', ip: '100.87.148.30', lan: '192.168.1.7', cpu_t: 12, ram_gb: 16, vault: true, caps: ['quadro_k4000'] },
            ]},
            colab_cu: 368,
            apps_online: ['tquota', 'radar'],
            apps_linked: ['tquota'],
            prism: { cb_on: true, saved_tok: 0 },
          },
          flows: [{ id: 1, ts: '09:40:00', op: 'APP_ATTACH', src: 'tquota', dst: 'svhome', ms: 0.1, detail: 'ok', ok: true }],
        });
      },
    };
  }
  if (url === '/v1/topology/wake') {
    wakeCalled = JSON.parse(opts.body);
    return { ok: true, status: 200, headers: { get: () => '' }, async text(){ return JSON.stringify({ ok: true, name: wakeCalled.name }); } };
  }
  return { ok: true, status: 200, headers: { get: () => '' }, async text(){ return '{}'; }, async json(){ return {}; } };
};
const errs = [];
console.error = (...a) => errs.push(a.join(' '));
eval(htmlScript);
(async () => {
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const hb = els.get('hb-l').textContent;
  const svg = els.get('mesh-svg').innerHTML;
  if (errs.length) { console.log('ERRS:', errs); process.exit(2); }
  if (!hb.includes('ONLINE #1')) { console.log('BAD HB:', hb); process.exit(3); }
  if (!svg.includes('svhome') || !svg.includes('d1bafbd789f0') || !svg.includes('DaoChienThang')) {
    console.log('BAD SVG:', svg.slice(0, 300)); process.exit(4);
  }
  window.sN('DaoChienThang');
  const det = els.get('node-detail').innerHTML;
  if (!det.includes('Đánh thức')) { console.log('NO WOL BTN:', det); process.exit(5); }
  await window.wake('DaoChienThang');
  if (!wakeCalled || wakeCalled.name !== 'DaoChienThang') { console.log('BAD WAKE:', wakeCalled); process.exit(6); }
  console.log('NODE_HARNESS_OK', hb);
  process.exit(0);
})();
"""
        with tempfile.TemporaryDirectory() as td:
            js_file = Path(td) / "ui.js"
            harness_file = Path(td) / "harness.js"
            js_file.write_text(scripts[0], encoding="utf-8")
            harness_file.write_text(harness, encoding="utf-8")
            clean_env = {k: v for k, v in os.environ.items() if k.upper() != "NODE_OPTIONS"}
            proc = subprocess.run(
                [node, str(harness_file), str(js_file)],
                capture_output=True,
                text=True,
                timeout=15,
                env=clean_env,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0),
            )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("NODE_HARNESS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
