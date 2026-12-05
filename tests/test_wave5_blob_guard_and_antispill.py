"""Wave 5 tests: PreToolUse Data-Blob Guard, xray_batch <=12KB Anti-Spill, and pure_gemini_economics."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from chimera_tp.omega_spine.hook_router import (
    ANTIGRAVITY_PROTOJSON_FIELDS,
    OmegaSpineRuntime,
    is_data_blob_guard_enabled,
    project_antigravity_wire,
)
from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine, load_pure_gemini_weights
from chimera_tp.omega_spine.streamable_mcp import (
    _ANTI_SPILL_DEFAULT_BYTES,
    get_xray_overflow_raw,
    is_xray_antispill_enabled,
)


def _make_wave5_repo(root: Path) -> Path:
    repo = root / "signalforge_wave5"
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "py_engine").mkdir(parents=True, exist_ok=True)
    (repo / "js_gateway").mkdir(parents=True, exist_ok=True)

    # Synthetic corpus_200.json matching real Wave 4 SignalForge geometry:
    # ~591 KB, 411 lines, short 7-line metadata header + 404 dense ~1.46 KB JSON record lines!
    header = [
        "{",
        '  "version": "1.0",',
        '  "seed": 42,',
        '  "count": 200,',
        '  "kind": "signalforge_corpus",',
        '  "schema": "v2",',
        '  "records": [',
    ]
    payload_chunk = "x" * 1380
    records = [
        f'    {{"id": {i}, "label": "rec_{i:04d}", "signal": "{payload_chunk}"}}' + ("," if i < 402 else "")
        for i in range(403)
    ]
    footer = ["  ]", "}"]
    corpus_text = "\n".join(header + records + footer) + "\n"
    (repo / "tests" / "corpus_200.json").write_text(corpus_text, encoding="utf-8")

    # Small problem-card.json (~2.3 KB -> must be allowed!)
    card = {"title": "SignalForge", "summary": "s" * 2100}
    (repo / "tests" / "problem-card.json").write_text(json.dumps(card, indent=2), encoding="utf-8")

    # Single-line minified JS (> 64 KB, 1 line -> must be denied even on L1..5!)
    (repo / "js_gateway" / "vendor.min.js").write_text("var a='" + ("z" * 95_000) + "';", encoding="utf-8")

    # Large CSV/log blobs (> 64 KB -> must be denied!)
    csv_rows = ["id,name,payload"] + [f"{i},row_{i},{'v' * 220}" for i in range(450)]
    (repo / "tests" / "metrics.csv").write_text("\n".join(csv_rows) + "\n", encoding="utf-8")
    (repo / "tests" / "server.log").write_text(
        "\n".join(f"2026-12-05T10:00:{i % 60:02d}Z INFO request_id={i} payload={'d' * 240}" for i in range(400)) + "\n",
        encoding="utf-8",
    )

    # Large code files (> 64 KB .py and .mjs -> MUST ALWAYS BE ALLOWED!)
    py_lines = [
        "def solve_flux(alpha: float, beta: float) -> float:",
        "    return alpha * 2.5 + beta",
        "",
    ] + [
        f"def flux_helper_{i}(val: float) -> float:\n    # {'comment ' * 16}\n    return val + {i}.0\n"
        for i in range(520)
    ]
    (repo / "py_engine" / "flux_solver.py").write_text("\n".join(py_lines) + "\n", encoding="utf-8")

    mjs_lines = [
        "export function routeSignal(pkt) { return pkt.weight * 2; }",
        "",
    ] + [
        f"export function gatewayHelper{i}(x) {{ /* {'pad ' * 24} */ return x + {i}; }}"
        for i in range(600)
    ]
    (repo / "js_gateway" / "gateway.mjs").write_text("\n".join(mjs_lines) + "\n", encoding="utf-8")

    # Many small extra files so list_files is intentionally verbose for anti-spill testing
    extra_dir = repo / "py_engine" / "modules"
    extra_dir.mkdir(parents=True, exist_ok=True)
    for i in range(70):
        (extra_dir / f"mod_component_{i:03d}_verbose_module_name.py").write_text(
            f"def mod_fn_{i}(x):\n    return x + {i}\n",
            encoding="utf-8",
        )

    return repo


class TestWave5BlobGuardAndAntiSpill(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure strict Separation of Concerns: Tquota is offline/unreachable!
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "TQUOTA_ADMIN_URL": "http://127.0.0.1:1",
                "CHIMERA_DATA_BLOB_GUARD": "1",
                "CHIMERA_XRAY_ANTISPILL": "1",
                "CHIMERA_ANTI_SPILL": "1",
                "CHIMERA_GEMINI_WEIGHTS": "",
            },
            clear=False,
        )
        self._env_patch.start()
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.repo = _make_wave5_repo(self.root)
        self.rt = OmegaSpineRuntime(ops_dir=self.root / "ops", ephemeral=True)

    def tearDown(self) -> None:
        self.rt.close()
        self._td.cleanup()
        self._env_patch.stop()

    def test_a_data_blob_guard_denies_corpus_and_minified_with_legal_wire(self) -> None:
        corpus = self.repo / "tests" / "corpus_200.json"
        self.assertGreater(corpus.stat().st_size, 500_000)

        # 1) Exact Wave 4 Step 28 call: StartLine=1, EndLine=60 -> DENY in < 20 ms
        t0 = time.perf_counter()
        raw_res = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "w5-c1",
                "workspace": str(self.repo),
                "toolCall": {
                    "name": "read_file",
                    "arguments": {"Path": str(corpus), "StartLine": 1, "EndLine": 60},
                },
            },
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(raw_res["decision"], "deny")
        self.assertTrue(raw_res.get("data_blob_blocked"))
        self.assertGreater(raw_res.get("est_billed_tokens_saved", 0), 1000)
        self.assertIn("corpus_200.json", raw_res["reason"])
        self.assertIn("python3", raw_res["reason"])
        self.assertLess(elapsed_ms, 50.0)

        # Strict Antigravity protojson wire projection must contain ONLY legal keys
        wire_res, _ = project_antigravity_wire("pre_tool_use", raw_res)
        self.assertEqual(set(wire_res.keys()), {"decision", "reason"})
        self.assertTrue(set(wire_res.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]))
        self.assertEqual(wire_res["decision"], "deny")

        # 2) Exact Wave 4 Step 30 call: deep slice StartLine=208, EndLine=225 -> DENY!
        deep_res = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "w5-c1",
                "workspace": str(self.repo),
                "toolCall": {
                    "name": "read_file",
                    "arguments": {"Path": str(corpus), "StartLine": 208, "EndLine": 225},
                },
            },
            strict_wire=True,
        )
        self.assertEqual(deep_res["decision"], "deny")
        self.assertEqual(set(deep_res.keys()), {"decision", "reason"})

        # 3) Unbounded read_file(corpus_200.json) -> DENY!
        unbounded = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "w5-c1",
                "workspace": str(self.repo),
                "toolCall": {"name": "view_file", "arguments": {"Path": str(corpus)}},
            },
        )
        self.assertEqual(unbounded["decision"], "deny")

        # 4) Single-line minified JS even on StartLine=1..5 -> DENY!
        minjs = self.repo / "js_gateway" / "vendor.min.js"
        min_res = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "w5-c1",
                "workspace": str(self.repo),
                "toolCall": {
                    "name": "read_file",
                    "arguments": {"Path": str(minjs), "StartLine": 1, "EndLine": 5},
                },
            },
        )
        self.assertEqual(min_res["decision"], "deny")

        # 5) Large CSV & log blobs -> DENY!
        for rel in ("tests/metrics.csv", "tests/server.log"):
            res = self.rt.hooks.handle_event(
                "pre_tool_use",
                {
                    "conversationId": "w5-c1",
                    "workspace": str(self.repo),
                    "toolCall": {
                        "name": "read_file",
                        "arguments": {"Path": str(self.repo / rel), "StartLine": 1, "EndLine": 200},
                    },
                },
            )
            self.assertEqual(res["decision"], "deny", f"Expected deny for {rel}")

        # 6) Telemetry counters recorded accurately
        st = self.rt.hooks.status()
        self.assertTrue(st["data_blob_guard_enabled"])
        self.assertEqual(st["data_blob_blocks"], 6)
        self.assertGreater(st["data_blob_est_billed_tokens_saved"], 6000)

    def test_b_allows_small_json_tiny_header_byte_offset_and_large_code(self) -> None:
        corpus = self.repo / "tests" / "corpus_200.json"
        card = self.repo / "tests" / "problem-card.json"
        py_big = self.repo / "py_engine" / "flux_solver.py"
        mjs_big = self.repo / "js_gateway" / "gateway.mjs"
        self.assertGreater(py_big.stat().st_size, 65_536)
        self.assertGreater(mjs_big.stat().st_size, 65_536)

        cases = [
            ("small json", {"Path": str(card)}),
            ("tiny header probe L1..10", {"Path": str(corpus), "StartLine": 1, "EndLine": 10}),
            ("explicit small ByteOffset", {"Path": str(corpus), "ByteOffset": 1024}),
            ("large python code L1..200", {"Path": str(py_big), "StartLine": 1, "EndLine": 200}),
            ("large mjs code L1..200", {"Path": str(mjs_big), "StartLine": 1, "EndLine": 200}),
        ]
        for label, tool_args in cases:
            res = self.rt.hooks.handle_event(
                "pre_tool_use",
                {
                    "conversationId": "w5-allow",
                    "workspace": str(self.repo),
                    "toolCall": {"name": "read_file", "arguments": tool_args},
                },
                strict_wire=True,
            )
            self.assertEqual(res, {"decision": "allow"}, f"Should allow {label}, got {res}")

        st = self.rt.hooks.status()
        self.assertEqual(st["data_blob_blocks"], 0)

    def test_c_kill_switch_disables_data_blob_guard(self) -> None:
        corpus = self.repo / "tests" / "corpus_200.json"
        with mock.patch.dict(os.environ, {"CHIMERA_DATA_BLOB_GUARD": "0"}):
            self.assertFalse(is_data_blob_guard_enabled())
            res = self.rt.hooks.handle_event(
                "pre_tool_use",
                {
                    "conversationId": "w5-ks",
                    "workspace": str(self.repo),
                    "toolCall": {
                        "name": "read_file",
                        "arguments": {"Path": str(corpus), "StartLine": 1, "EndLine": 60},
                    },
                },
                strict_wire=True,
            )
            self.assertEqual(res, {"decision": "allow"})
            self.assertFalse(self.rt.hooks.status()["data_blob_guard_enabled"])

    def test_d_xray_batch_antispill_12kb_ceiling_priority_lossless_overflow_and_surgical_bundle(self) -> None:
        self.assertEqual(_ANTI_SPILL_DEFAULT_BYTES, 7_600)

        # Multi-op batch that easily exceeds 30 KB unshaped:
        # verbose list_files + huge outline + core regex_search + core file_slice
        batch_ops = [
            {"op": "list_files", "max_files": 200},
            {"op": "outline", "path": "py_engine/flux_solver.py"},
            {"op": "regex_search", "pattern": "solve_flux|routeSignal", "max_hits": 20},
            {"op": "file_slice", "path": "py_engine/flux_solver.py", "start_line": 1, "end_line": 300},
        ]
        res = self.rt.mcp.call_tool("chimera_xray_batch", {"repo": str(self.repo), "ops": batch_ops})
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("wire_shaped"))
        self.assertEqual(res.get("wire_cap_bytes"), 7_600)
        self.assertGreater(res["wire_bytes_before"], 7_600)

        serialized = json.dumps(res, ensure_ascii=False).encode("utf-8")
        self.assertLessEqual(len(serialized), 7_600)
        self.assertLessEqual(res["wire_bytes_after"], 7_600)

        # Core hits (regex_search + file_slice) preserved intact while low-priority list_files/outline compacted!
        by_op = {r["op"]: r for r in res["results"] if isinstance(r, dict)}
        self.assertIn("regex_search", by_op)
        self.assertGreaterEqual(len(by_op["regex_search"].get("hits") or []), 2)
        self.assertIn("file_slice", by_op)
        self.assertIn("def solve_flux", by_op["file_slice"].get("content") or "")
        self.assertIn("symbols_compact", by_op["outline"])
        self.assertTrue(by_op["list_files"].get("truncated"))

        # Lossless overflow stored with actionable handle & retrievable!
        ref_id = str(res.get("overflow_raw_ref") or "")
        self.assertTrue(ref_id)
        self.assertIn(ref_id, str(res.get("overflow_hint") or ""))
        mn = self.rt.hooks._get_mnemosyne()
        recalled_text = ""
        if mn is not None:
            sl = mn.raw.get_raw_slice(ref_id, start_line=1, max_lines=40)
            if isinstance(sl, dict) and sl.get("ok"):
                recalled_text = str(sl.get("text") or sl.get("content") or sl.get("slice") or "")
        if not recalled_text:
            recalled_text = get_xray_overflow_raw(ref_id) or ""
        if not recalled_text:
            eph = self.rt.hooks._ephemeral_raw_outputs.get(ref_id) or {}
            recalled_text = str(eph.get("output_text") or "")
        self.assertTrue(recalled_text, f"Expected lossless overflow retrievable for ref={ref_id}")
        self.assertIn("flux_helper_500", recalled_text)

        # Explicit max_bytes override allows larger cap (24 KB)
        res_override = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": batch_ops, "max_bytes": 24_000, "bypass_cache": True},
        )
        ser_ov = json.dumps(res_override, ensure_ascii=False).encode("utf-8")
        self.assertLessEqual(len(ser_ov), 24_000)
        self.assertGreater(len(ser_ov), 7_600)

        # Kill-switch CHIMERA_XRAY_ANTISPILL=0 returns unshaped raw payload (> 7,600 B)
        with mock.patch.dict(os.environ, {"CHIMERA_XRAY_ANTISPILL": "0"}):
            self.assertFalse(is_xray_antispill_enabled())
            res_raw = self.rt.mcp.call_tool(
                "chimera_xray_batch",
                {"repo": str(self.repo), "ops": batch_ops, "bypass_cache": True},
            )
            self.assertNotIn("wire_shaped", res_raw)
            ser_raw = json.dumps(res_raw, ensure_ascii=False).encode("utf-8")
            self.assertGreater(len(ser_raw), 7_600)

        # Confirm chimera_surgical_bundle remains strictly <= 7,600 B default
        bundle = self.rt.mcp.call_tool(
            "chimera_surgical_bundle",
            {"repo": str(self.repo), "symbol": "solve_flux"},
        )
        self.assertTrue(bundle["ok"])
        ser_bundle = json.dumps(bundle, ensure_ascii=False).encode("utf-8")
        self.assertLessEqual(len(ser_bundle), 7_600)

    def test_e_pure_gemini_weights_calibration_override_and_speculative_outline_warm(self) -> None:
        # Default pure_gemini_economics == (1.0, 0.1, 1.0)
        qs = QuotaShieldEngine(ephemeral_bios=True)
        econ = qs.status()["pure_gemini_economics"]
        self.assertEqual(econ["uncached"], 1.0)
        self.assertEqual(econ["cached"], 0.1)
        self.assertEqual(econ["output"], 1.0)

        # Env override CHIMERA_GEMINI_WEIGHTS scales both quota_shield and Data-Blob Guard estimator!
        corpus = self.repo / "tests" / "corpus_200.json"
        r1 = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": "w5-w1",
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(corpus), "StartLine": 1, "EndLine": 60}},
            },
        )
        with mock.patch.dict(os.environ, {"CHIMERA_GEMINI_WEIGHTS": "2.0,0.2,3.0"}):
            w_ov = load_pure_gemini_weights()
            self.assertEqual((w_ov["uncached"], w_ov["cached"], w_ov["output"]), (2.0, 0.2, 3.0))
            econ_ov = self.rt.hooks.quota_shield.status()["pure_gemini_economics"]
            self.assertEqual((econ_ov["uncached"], econ_ov["cached"], econ_ov["output"]), (2.0, 0.2, 3.0))
            r2 = self.rt.hooks.handle_event(
                "pre_tool_use",
                {
                    "conversationId": "w5-w2",
                    "workspace": str(self.repo),
                    "toolCall": {"name": "read_file", "arguments": {"Path": str(corpus), "StartLine": 1, "EndLine": 60}},
                },
            )
            self.assertEqual(r2["est_billed_tokens_saved"], r1["est_billed_tokens_saved"] * 2)

        # Speculative cache warm on xray_batch(outline) -> subsequent outline / PostToolUse(read_file) hits!
        self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": [{"op": "outline", "path": "py_engine/flux_solver.py"}]},
        )
        hits_before = self.rt.speculative_cache.status()["hits"]
        self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": "w5-spec",
                "workspace": str(self.repo),
                "toolCall": {
                    "name": "read_file",
                    "arguments": {"Path": str(self.repo / "py_engine" / "flux_solver.py")},
                },
            },
        )
        hits_after = self.rt.speculative_cache.status()["hits"]
        self.assertGreater(hits_after, hits_before)


if __name__ == "__main__":
    unittest.main()
