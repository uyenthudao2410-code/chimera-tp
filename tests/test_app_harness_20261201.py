"""Unit and E2E tests for CHIMERA Universal App-Organ Harness Engine (CLI-Anything++)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS, StreamableMcpServer
from chimera_tp.platform.app_harness import (
    AutoCadOrgan,
    ExcelOpenXmlOrgan,
    UniversalAppHarnessEngine,
    WordOpenXmlOrgan,
)

_SAMPLE_DXF = """0
SECTION
2
TABLES
0
TABLE
2
LAYER
0
LAYER
2
Layer1
0
ENDTAB
0
ENDSEC
0
SECTION
2
ENTITIES
0
LINE
8
Layer1
10
0.0
20
0.0
11
3.0
21
4.0
0
LWPOLYLINE
8
Layer1
70
1
10
0.0
20
0.0
10
10.0
20
0.0
10
10.0
20
5.0
10
0.0
20
5.0
0
CIRCLE
8
PIPES
10
5.0
20
5.0
40
2.0
0
INSERT
8
PIPES
2
VALVE_DN50
0
TEXT
8
NOTES
1
CHIMERA BOQ
0
ENDSEC
0
EOF
"""


class TestAppHarness20261201(unittest.TestCase):
    def test_01_excel_organ_undo_redo_and_auto_rollback_with_repeller(self) -> None:
        minted = []

        def rep_sink(gid: str, desc: str, meta: dict) -> dict:
            minted.append((gid, desc, meta))
            return {"ok": True, "genome_id": gid}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            eng = UniversalAppHarnessEngine(root / "state", repeller_sink=rep_sink)
            xlsx = root / "boq.xlsx"

            c = eng.execute("excel", "create", {"path": str(xlsx), "rows": [["Item", "Qty"], ["Cable", "10"], ["Pipe", "20"]]}, session_id="s1")
            self.assertTrue(c["ok"], c)
            orig_bytes = xlsx.read_bytes()

            u = eng.execute("excel", "set_cells", {"path": str(xlsx), "updates": {"B2": 25, "B4": "=SUM(B2:B3)"}}, session_id="s1")
            self.assertTrue(u["ok"], u)
            good_bytes = xlsx.read_bytes()
            rd = ExcelOpenXmlOrgan.read_sheet(xlsx)
            self.assertEqual(rd["cells"]["B2"], 25)
            self.assertEqual(rd["cells"]["B4"], "=SUM(B2:B3)")

            # Injecting #REF! MUST fail invariant, auto-rollback byte-for-byte, and mint a Negative VSA Repeller!
            bad = eng.execute("excel", "set_cells", {"path": str(xlsx), "updates": {"B3": "#REF!"}}, session_id="s1")
            self.assertFalse(bad["ok"])
            self.assertTrue(bad["rolled_back"])
            self.assertTrue(bad["repeller_minted"])
            self.assertEqual(xlsx.read_bytes(), good_bytes)
            self.assertEqual(len(minted), 1)

            # Cryptographic Ctrl+Z / Ctrl+Y
            un = eng.undo("s1")
            self.assertTrue(un["ok"])
            self.assertEqual(xlsx.read_bytes(), orig_bytes)
            re_op = eng.redo("s1")
            self.assertTrue(re_op["ok"])
            self.assertEqual(xlsx.read_bytes(), good_bytes)

            # Export CSV cleanly
            out_csv = root / "boq.csv"
            ex = eng.execute("excel", "export_csv", {"path": str(xlsx), "output": str(out_csv)}, session_id="s1")
            self.assertTrue(ex["ok"])
            self.assertIn("Cable,25", out_csv.read_text(encoding="utf-8"))

    def test_02_word_organ_create_replace_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            eng = UniversalAppHarnessEngine(root / "state")
            docx = root / "spec.docx"
            self.assertTrue(eng.execute("word", "create", {"path": str(docx), "paragraphs": ["Du an OLD_NAME", "Hang muc A"]}, session_id="w1")["ok"])
            before = docx.read_bytes()
            rep = eng.execute("word", "replace_text", {"path": str(docx), "replacements": {"OLD_NAME": "CHIMERA_2026"}}, session_id="w1")
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["replacements_applied"], 1)
            self.assertIn("Du an CHIMERA_2026", WordOpenXmlOrgan.inspect(docx)["paragraphs"])
            self.assertTrue(eng.undo("w1")["ok"])
            self.assertEqual(docx.read_bytes(), before)

    def test_03_autocad_dxf_boq_normalize_xlsx_pipeline_and_script_veto(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            eng = UniversalAppHarnessEngine(root / "state")
            dxf = root / "plan.dxf"
            dxf.write_text(_SAMPLE_DXF, encoding="utf-8")

            info = eng.execute("autocad", "dxf_inspect", {"path": str(dxf)})
            self.assertTrue(info["ok"], info)
            self.assertEqual(info["entity_count"], 5)
            # Layer1: LINE (3-4-5 => 5.0) + closed 10x5 LWPOLYLINE (30.0) = 35.0
            self.assertAlmostEqual(info["boq_by_layer"]["Layer1"]["length"], 35.0, places=3)
            # PIPES: CIRCLE r=2 => circumference 4*pi, area 4*pi, 1 block
            self.assertAlmostEqual(info["boq_by_layer"]["PIPES"]["area"], 4.0 * math.pi, places=3)
            self.assertEqual(info["boq_by_layer"]["PIPES"]["blocks"], 1)

            # Cross-organ pipeline: DXF BOQ -> real Excel .xlsx!
            boq_xlsx = root / "dxf_boq.xlsx"
            pipe = eng.execute("autocad", "dxf_boq_to_xlsx", {"path": str(dxf), "output": str(boq_xlsx)}, session_id="cad")
            self.assertTrue(pipe["ok"], pipe)
            self.assertEqual(pipe["layers_exported"], 3)
            xl_rd = ExcelOpenXmlOrgan.read_sheet(boq_xlsx)
            self.assertTrue(xl_rd["ok"])
            self.assertEqual(xl_rd["cells"]["A1"], "Layer")

            # Layer normalization with entity preservation + undo
            orig_dxf = dxf.read_bytes()
            norm = eng.execute("autocad", "dxf_normalize_layers", {"path": str(dxf), "layer_map": {"Layer1": "A-WALL"}}, session_id="cad")
            self.assertTrue(norm["ok"], norm)
            self.assertTrue(norm["entity_count_preserved"])
            self.assertIn("A-WALL", AutoCadOrgan.dxf_inspect(dxf)["layers"])
            self.assertTrue(eng.undo("cad")["ok"])
            self.assertEqual(dxf.read_bytes(), orig_dxf)

            # Security guard: refuse .ac$ temp files and unsafe SHELL commands in accore_script
            tmp_ac = root / "bad.ac$"
            tmp_ac.write_bytes(b"AC1032")
            with patch.object(AutoCadOrgan, "find_accoreconsole", return_value="C:/fake/accoreconsole.exe"):
                r_tmp = AutoCadOrgan.accore_script(tmp_ac, ["QSAVE"])
                self.assertFalse(r_tmp["ok"])
                self.assertEqual(r_tmp["error"], "refused_temp_autocad_file")
                r_veto = AutoCadOrgan.accore_script(dxf, ["SHELL whoami"])
                self.assertFalse(r_veto["ok"])
                self.assertEqual(r_veto["error"], "unsafe_autocad_script_command_vetoed")

    def test_04_multiverse_dry_run_race_and_passive_workflow_assimilation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            eng = UniversalAppHarnessEngine(root / "state")
            wb = root / "estimate.xlsx"
            eng.execute("excel", "create", {"path": str(wb), "rows": [["Code", "Price"], ["M1", "100"]]})

            # Multiverse Race: Branch A injects #REF! (must lose); Branch B cleanly updates B2=250 (must win & commit)
            race = eng.dry_run_race(
                "excel",
                wb,
                [
                    {"label": "broken_ref", "steps": [{"action": "set_cells", "params": {"updates": {"B2": "#REF!"}}}]},
                    {"label": "clean_update", "steps": [{"action": "set_cells", "params": {"updates": {"B2": 250, "C2": "OK"}}}]},
                ],
                commit_winner=True,
                session_id="race1",
            )
            self.assertTrue(race["ok"], race)
            self.assertEqual(race["winner"], "clean_update")
            self.assertTrue(race["committed"])
            self.assertEqual(ExcelOpenXmlOrgan.read_sheet(wb)["cells"]["B2"], 250)

            # Passive Workflow Assimilation: diff before/after DXF -> Macro Spore -> batch replay on 2 new drawings
            d_before = root / "d_before.dxf"
            d_after = root / "d_after.dxf"
            d_before.write_text(_SAMPLE_DXF, encoding="utf-8")
            d_after.write_text(_SAMPLE_DXF, encoding="utf-8")
            AutoCadOrgan.dxf_normalize_layers(d_after, {"Layer1": "A-STD-WALL"})

            ass = eng.assimilate_diff("cad_std_wall", d_before, d_after)
            self.assertTrue(ass["ok"], ass)
            self.assertEqual(ass["macro"]["params"]["layer_map"], {"Layer1": "A-STD-WALL"})

            t1, t2 = root / "t1.dxf", root / "t2.dxf"
            t1.write_text(_SAMPLE_DXF, encoding="utf-8")
            t2.write_text(_SAMPLE_DXF, encoding="utf-8")
            rep = eng.replay_macro("cad_std_wall", [str(t1), str(t2)], session_id="batch1")
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["processed"], 2)
            self.assertIn("A-STD-WALL", AutoCadOrgan.dxf_inspect(t1)["layers"])
            self.assertIn("A-STD-WALL", AutoCadOrgan.dxf_inspect(t2)["layers"])

    def test_05_live_daemon_harness_routes_remote_exec_cli_and_law6_6_mcp_tools(self) -> None:
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            cfg = OpsConfig(
                role="server",
                node_name="harness_unit",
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
                    # Lazy boot RSS guarantee: _app_harness stays None until invoked
                    self.assertIsNone(daemon.platform._app_harness)

                    req_disc = urllib.request.Request(
                        f"{base}/v1/harness/discover",
                        headers={"Host": "svhome.tail0e4032.ts.net:9781"},
                    )
                    disc = json.loads(urllib.request.urlopen(req_disc, timeout=5.0).read().decode("utf-8"))
                    self.assertTrue(disc["ok"])
                    self.assertIn("excel", disc["organs"])
                    self.assertIn("word", disc["organs"])
                    self.assertIn("autocad", disc["organs"])

                    # Cross-node remote-exec simulation (base64 DXF -> normalize -> verified output_blake2s)
                    raw_dxf = _SAMPLE_DXF.encode("utf-8")
                    req_rem = urllib.request.Request(
                        f"{base}/v1/harness/remote-exec",
                        data=json.dumps({
                            "organ": "autocad",
                            "action": "dxf_normalize_layers",
                            "params": {
                                "input_name": "remote.dxf",
                                "input_b64": base64.b64encode(raw_dxf).decode("ascii"),
                                "input_blake2s": hashlib.blake2s(raw_dxf, digest_size=32).hexdigest(),
                                "layer_map": {"Layer1": "MESH-WALL"},
                            },
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    rem = json.loads(urllib.request.urlopen(req_rem, timeout=10.0).read().decode("utf-8"))
                    self.assertTrue(rem["ok"], rem)
                    out_bytes = base64.b64decode(rem["output_b64"])
                    self.assertEqual(hashlib.blake2s(out_bytes, digest_size=32).hexdigest(), rem["output_blake2s"])
                    self.assertIn(b"MESH-WALL", out_bytes)

                    # Law 6: MCP still exact 6 tools, exposing harness_* inside chimera_hive_cortex
                    mcp = StreamableMcpServer()
                    self.assertEqual(mcp.status()["tools_count"], 6)
                    hive = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_hive_cortex")
                    actions = hive["inputSchema"]["properties"]["action"]["enum"]
                    for a_name in ("harness_status", "harness_discover", "harness_exec", "harness_undo", "harness_assimilate"):
                        self.assertIn(a_name, actions)
                finally:
                    daemon.close()

            # CLI test (`aether_cli` harness discover -> JSON output)
            repo_root = str(Path(__file__).resolve().parents[1])
            proc = subprocess.run(
                [sys.executable, "-c", "import argparse, sys; from chimera_tp.platform import aether_cli; p=argparse.ArgumentParser(); aether_cli.configure(p); sys.exit(aether_cli.execute(p.parse_args(sys.argv[1:])))", "--state", str(root / "cli_state"), "harness", "discover"],
                cwd=repo_root,
                env=dict(os.environ, PYTHONPATH=repo_root),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cli_out = json.loads(proc.stdout)
            self.assertTrue(cli_out["ok"])
            self.assertIn("autocad", cli_out["organs"])


if __name__ == "__main__":
    unittest.main()
