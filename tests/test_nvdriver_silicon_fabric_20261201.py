"""Tests for CHIMERA Silicon Necromancy & nvdriver-inspired BAR0/BAR1/PTX Fabric."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS, StreamableMcpServer
from chimera_tp.platform.nvdriver_fabric import (
    SiliconNecromancyFabric,
    SympatheticThermalGovernor,
)
from chimera_tp.platform.nvcuda_ptx import (
    _PTX_GF256_XOR,
    _PTX_VEC_MUL,
    NvCudaPtxEngine,
    compile_adaptive_ptx,
)


class TestNvdriverSiliconFabric20261201(unittest.TestCase):
    def test_01_multi_arch_adaptive_ptx_targets_kepler_sm30_through_hopper(self) -> None:
        kepler_vec = compile_adaptive_ptx(_PTX_VEC_MUL, "3.0")
        self.assertIn(b".version 4.2", kepler_vec)
        self.assertIn(b".target sm_30", kepler_vec)
        self.assertIn(b".entry vec_dot_elem", kepler_vec)

        turing_gf = compile_adaptive_ptx(_PTX_GF256_XOR, "7.5", unroll=2)
        self.assertIn(b".version 7.0", turing_gf)
        self.assertIn(b".target sm_75", turing_gf)
        self.assertIn(b".entry gf256_xor_shards", turing_gf)

        ada_gf = compile_adaptive_ptx(_PTX_GF256_XOR, "8.9")
        self.assertIn(b".version 8.0", ada_gf)
        self.assertIn(b".target sm_89", ada_gf)

    def test_02_autopoietic_kernel_oracle_0_diff_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fab = SiliconNecromancyFabric(Path(td) / "sf")
            evo = fab.dispatch("evolve", target_sms=("3.0", "7.5"))
            self.assertTrue(evo["ok"], evo)
            self.assertGreaterEqual(evo["total_0_diff_kernels"], 4)
            for item in evo["promoted"]:
                self.assertEqual(item["diffs"], 0)
            dna_file = Path(td) / "sf" / "kernel_dna.json"
            self.assertTrue(dna_file.is_file())
            loaded = json.loads(dna_file.read_text(encoding="utf-8"))
            self.assertEqual(loaded["evolutions"], 1)
            self.assertIn("gf256_xor_shards", loaded["kernels"])
            self.assertIn("vsa_hamming_batch", loaded["kernels"])

    def test_03_bar1_exocortex_stash_restore_and_zero_vram_evacuation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fab = SiliconNecromancyFabric(Path(td) / "sf")
            payload = b"CHIMERA-VSA-SLAB-" * 200
            st = fab.dispatch("stash", slab_id="vsa_hot_0", data_b64=base64.b64encode(payload).decode("ascii"), verify_on_gpu=True)
            self.assertTrue(st["ok"], st)
            self.assertEqual(st["vram_retained_mb"], 0.0)
            self.assertLess(st["compressed_bytes"], len(payload))

            rs = fab.dispatch("restore", slab_id="vsa_hot_0")
            self.assertTrue(rs["ok"], rs)
            self.assertEqual(base64.b64decode(rs["data_b64"]), payload)

            evac = fab.dispatch("evacuate", reason="acad_focus")
            self.assertTrue(evac["ok"])
            self.assertEqual(evac["vram_retained_mb"], 0.0)

    def test_04_sympathetic_reflex_and_bar0_honeypot_repeller_minting(self) -> None:
        minted = []

        def sink(gid: str, desc: str, meta: dict) -> dict:
            minted.append((gid, desc, meta))
            return {"ok": True, "genome_id": gid}

        with tempfile.TemporaryDirectory() as td:
            fab = SiliconNecromancyFabric(Path(td) / "sf", repeller_sink=sink)
            trap = fab.dispatch(
                "honeypot",
                cmd="UVM_ENABLE_PEER_ACCESS",
                caller="ring2_guest_probe",
                payload="bar0_scan_0x10de",
                mint_repeller=True,
            )
            self.assertTrue(trap["ok"])
            self.assertTrue(trap["trapped"])
            self.assertEqual(trap["real_vram_touched_mb"], 0.0)
            self.assertEqual(trap["real_disk_touched_bytes"], 0)
            self.assertTrue(trap["repeller_minted"])
            self.assertEqual(len(minted), 1)
            self.assertIn("UVM_ENABLE_PEER_ACCESS", minted[0][1])

            # Sympathetic Thermal & Ring-2 guard checks
            veto = SympatheticThermalGovernor.evaluate(nvdriver_loaded=True, temp_c=78.5, solar_shift=True, ring=1)
            self.assertEqual(veto["state"], "THERMAL_THROTTLE_VETO")
            self.assertFalse(veto["allow_ptx_dispatch"])

            overdrive = SympatheticThermalGovernor.evaluate(nvdriver_loaded=True, temp_c=58.0, solar_shift=True, ring=1)
            if not NvCudaPtxEngine.is_vip_gpu_focused()[0]:
                self.assertEqual(overdrive["state"], "SOLAR_OVERDRIVE")
                self.assertTrue(overdrive["unpriv_profiling_allowed"])

            ring2 = SympatheticThermalGovernor.evaluate(nvdriver_loaded=True, temp_c=58.0, solar_shift=True, ring=2)
            self.assertFalse(ring2["unpriv_profiling_allowed"])

    def test_05_live_daemon_silicon_routes_honeypot_repeller_and_law6_6_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            cfg = OpsConfig(
                role="server",
                node_name="silicon_unit",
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
                    # Boot RSS optimization: _silicon_fabric stays None until first call!
                    self.assertIsNone(daemon.platform._silicon_fabric)

                    req_st = urllib.request.Request(
                        f"{base}/v1/silicon/status",
                        headers={"Host": "svhome.tail0e4032.ts.net:9781"},
                    )
                    st = json.loads(urllib.request.urlopen(req_st, timeout=5.0).read().decode("utf-8"))
                    self.assertTrue(st["ok"])
                    self.assertIn("ecosystem", st)
                    self.assertIn("sympathetic_reflex", st)

                    # Trigger evolve via POST
                    req_ev = urllib.request.Request(
                        f"{base}/v1/silicon/evolve",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    ev = json.loads(urllib.request.urlopen(req_ev, timeout=15.0).read().decode("utf-8"))
                    self.assertTrue(ev["ok"], ev)
                    self.assertGreaterEqual(ev["total_0_diff_kernels"], 4)

                    # Trigger BAR0 honeypot -> auto-mints repeller into kioxia_organ
                    req_hp = urllib.request.Request(
                        f"{base}/v1/silicon/honeypot",
                        data=json.dumps({"cmd": "NV_ESC_RM_ALLOC", "caller": "unit_test", "mint_repeller": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    hp = json.loads(urllib.request.urlopen(req_hp, timeout=5.0).read().decode("utf-8"))
                    self.assertTrue(hp["trapped"])
                    self.assertTrue(hp["repeller_minted"])

                    # MCP cortex exposes silicon_status & silicon_evolve while maintaining Law 6 (exact 6 tools)
                    mcp = StreamableMcpServer()
                    self.assertEqual(mcp.status()["tools_count"], 6)
                    req_mcp = urllib.request.Request(
                        f"{base}/mcp",
                        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8"),
                        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                        method="POST",
                    )
                    listed = json.loads(urllib.request.urlopen(req_mcp, timeout=5.0).read().decode("utf-8"))
                    self.assertEqual(len(listed["result"]["tools"]), 6)
                    hive = next(t for t in listed["result"]["tools"] if t["name"] == "chimera_hive_cortex")
                    self.assertIn("silicon_status", hive["inputSchema"]["properties"]["action"]["enum"])
                    self.assertIn("silicon_evolve", hive["inputSchema"]["properties"]["action"]["enum"])
                finally:
                    daemon.close()


if __name__ == "__main__":
    unittest.main()
