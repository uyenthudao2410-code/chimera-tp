"""Real 7#hh Hashline Anchor Edit vs Standard Search-Replace Patch A/B Benchmark (pass^3).

Exercises the live production `StreamableMcpServer` anchored edit engine
(`chimera_tp.omega_spine.streamable_mcp`: `chimera_xray_batch(anchors=True)` +
`chimera_atomic_patch(anchor_start, anchor_end, base_sha256, new)`) directly against
20 realistic Python/JS/JSON/C# editing scenarios across 3 independent iterations (`pass^3`).

Strictly additive & isolated: executes all edits inside ephemeral TemporaryDirectory workspaces.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

if __package__ in (None, ""):
    _ROOT = Path(__file__).resolve().parents[1]
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))

from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer, _line_anchor

DEFAULT_OUT_PATH = Path(
    r"C:\Users\Admin\.gemini\antigravity\brain\620935b3-d5a3-475e-8878-5fe70a074043\scratch\hashline_ab_benchmark.json"
)


@dataclass(frozen=True)
class EditScenario:
    scenario_id: str
    category: str
    language: str
    rel_path: str
    initial_bytes: bytes
    start_line: int
    end_line: int
    llm_old_text: str
    new_text: str
    expected_final_bytes: bytes | None  # None when safe rejection is expected
    expect_apply: bool
    external_mutation_bytes: bytes | None = None
    corrupt_anchor_hash: bool = False
    out_of_bounds_anchor: bool = False
    description: str = ""


def _build_large_py_block() -> tuple[str, str, str]:
    header = "def compute_metrics(items: list[dict]) -> dict:\n"
    old_body = "".join(
        f"    val_{i} = sum(int(x.get('m{i}', 0)) for x in items)\n"
        for i in range(1, 19)
    ) + "    return {'total': val_1 + val_18}\n"
    new_body = (
        "    totals = {f'm{i}': sum(int(x.get(f'm{i}', 0)) for x in items) for i in range(1, 19)}\n"
        "    return {'total': totals['m1'] + totals['m18']}\n"
    )
    return header + old_body, old_body.rstrip("\n"), new_body.rstrip("\n")


def _build_large_js_block() -> tuple[str, str, str]:
    header = "export function buildRouteTable(cfg) {\n  const routes = [];\n"
    old_mid = "".join(
        f"  routes.push({{ path: '/api/v1/endpoint_{i}', handler: cfg.h{i}, timeoutMs: {1000 + i * 50} }});\n"
        for i in range(1, 17)
    )
    footer = "  return routes;\n}\n"
    new_mid = (
        "  for (let i = 1; i <= 16; i++) {\n"
        "    routes.push({ path: `/api/v1/endpoint_${i}`, handler: cfg[`h${i}`], timeoutMs: 1000 + i * 50 });\n"
        "  }"
    )
    return header + old_mid + footer, old_mid.rstrip("\n"), new_mid


def _build_large_json_block() -> tuple[str, str, str]:
    header = '{\n  "version": 1,\n  "services": {\n'
    old_mid = ",\n".join(
        f'    "svc_{i:02d}": {{"enabled": true, "port": {9000 + i}, "retries": 2}}'
        for i in range(1, 15)
    )
    footer = "\n  }\n}\n"
    new_mid = ",\n".join(
        f'    "svc_{i:02d}": {{"enabled": true, "port": {9000 + i}, "retries": 3}}'
        for i in range(1, 15)
    )
    return header + old_mid + footer, old_mid, new_mid


def _build_large_cs_block() -> tuple[str, str, str]:
    header = "namespace Demo;\npublic sealed class PricingRules {\n  public decimal Evaluate(int tier) {\n"
    old_mid = "".join(
        f"    if (tier == {i}) return {i * 10}.0m;\n"
        for i in range(1, 16)
    )
    footer = "    return 0.0m;\n  }\n}\n"
    new_mid = "    if (tier >= 1 && tier <= 15) return tier * 10.0m;"
    return header + old_mid + footer, old_mid.rstrip("\n"), new_mid


def build_scenarios() -> list[EditScenario]:
    """Build 20 realistic editing scenarios across Python, JS, JSON, and C#."""
    scenarios: list[EditScenario] = []

    # --- Category 1: Duplicate lines (4 scenarios: Py, JS, JSON, C#) ---
    py_dup = "def a(x):\n    if x < 0:\n        return None\n    return x\n\ndef b(y):\n    if y < 0:\n        return None\n    return y * 2\n"
    py_dup_exp = "def a(x):\n    if x < 0:\n        return None\n    return x\n\ndef b(y):\n    if y < 0:\n        return 0\n    return y * 2\n"
    scenarios.append(EditScenario(
        scenario_id="dup_01_py_duplicate_return",
        category="duplicate_lines",
        language="python",
        rel_path="src/math_dup.py",
        initial_bytes=py_dup.encode("utf-8"),
        start_line=8,
        end_line=8,
        llm_old_text="        return None",
        new_text="        return 0",
        expected_final_bytes=py_dup_exp.encode("utf-8"),
        expect_apply=True,
        description="Target second duplicate `return None` inside b(y).",
    ))

    js_dup = "export function route(k) {\n  switch (k) {\n    case 1:\n      runA();\n      break;\n    case 2:\n      runB();\n      break;\n  }\n}\n"
    js_dup_exp = "export function route(k) {\n  switch (k) {\n    case 1:\n      runA();\n      break;\n    case 2:\n      runB();\n      return 'done';\n  }\n}\n"
    scenarios.append(EditScenario(
        scenario_id="dup_02_js_duplicate_break",
        category="duplicate_lines",
        language="javascript",
        rel_path="src/router.js",
        initial_bytes=js_dup.encode("utf-8"),
        start_line=8,
        end_line=8,
        llm_old_text="      break;",
        new_text="      return 'done';",
        expected_final_bytes=js_dup_exp.encode("utf-8"),
        expect_apply=True,
        description="Target second duplicate `break;` in switch statement.",
    ))

    json_dup = '{\n  "alpha": {\n    "enabled": false\n  },\n  "beta": {\n    "enabled": false\n  }\n}\n'
    json_dup_exp = '{\n  "alpha": {\n    "enabled": false\n  },\n  "beta": {\n    "enabled": true\n  }\n}\n'
    scenarios.append(EditScenario(
        scenario_id="dup_03_json_duplicate_flag",
        category="duplicate_lines",
        language="json",
        rel_path="config/flags.json",
        initial_bytes=json_dup.encode("utf-8"),
        start_line=6,
        end_line=6,
        llm_old_text='    "enabled": false',
        new_text='    "enabled": true',
        expected_final_bytes=json_dup_exp.encode("utf-8"),
        expect_apply=True,
        description="Toggle second duplicate `enabled: false` key in JSON.",
    ))

    cs_dup = "public class Worker {\n  public Task RunA() {\n    return Task.CompletedTask;\n  }\n  public Task RunB() {\n    return Task.CompletedTask;\n  }\n}\n"
    cs_dup_exp = "public class Worker {\n  public Task RunA() {\n    return Task.CompletedTask;\n  }\n  public Task RunB() {\n    return Task.Delay(10);\n  }\n}\n"
    scenarios.append(EditScenario(
        scenario_id="dup_04_cs_duplicate_task",
        category="duplicate_lines",
        language="csharp",
        rel_path="src/Worker.cs",
        initial_bytes=cs_dup.encode("utf-8"),
        start_line=6,
        end_line=6,
        llm_old_text="    return Task.CompletedTask;",
        new_text="    return Task.Delay(10);",
        expected_final_bytes=cs_dup_exp.encode("utf-8"),
        expect_apply=True,
        description="Replace second duplicate `return Task.CompletedTask;` in C#.",
    ))

    # --- Category 2: Whitespace / CRLF drift (4 scenarios: Py, JS, JSON, C#) ---
    py_crlf = "def greet(name):   \r\n    msg = f'hi {name}'  \r\n    return msg\r\n"
    py_crlf_exp = "def greet(name):   \r\n    msg = f'hello {name}'\r\n    return msg\r\n"
    scenarios.append(EditScenario(
        scenario_id="ws_05_py_crlf_trailing_ws",
        category="whitespace_crlf_drift",
        language="python",
        rel_path="src/greet.py",
        initial_bytes=py_crlf.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="    msg = f'hi {name}'\n    return msg",
        new_text="    msg = f'hello {name}'",
        expected_final_bytes=py_crlf_exp.encode("utf-8"),
        expect_apply=True,
        description="CRLF + trailing spaces in Python file while LLM emits LF without trailing spaces.",
    ))

    js_crlf = "export const cfg = {\r\n  timeout: 3000,   \r\n  retries: 2,\r\n};\r\n"
    js_crlf_exp = "export const cfg = {\r\n  timeout: 5000,\r\n  retries: 2,\r\n};\r\n"
    scenarios.append(EditScenario(
        scenario_id="ws_06_js_crlf_drift",
        category="whitespace_crlf_drift",
        language="javascript",
        rel_path="src/cfg.js",
        initial_bytes=js_crlf.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="  timeout: 3000,\n  retries: 2,",
        new_text="  timeout: 5000,",
        expected_final_bytes=js_crlf_exp.encode("utf-8"),
        expect_apply=True,
        description="CRLF + trailing spaces in JS module while LLM emits LF.",
    ))

    json_crlf = '{\r\n  "mode": "safe",  \r\n  "limit": 10\r\n}\r\n'
    json_crlf_exp = '{\r\n  "mode": "strict",\r\n  "limit": 10\r\n}\r\n'
    scenarios.append(EditScenario(
        scenario_id="ws_07_json_crlf_drift",
        category="whitespace_crlf_drift",
        language="json",
        rel_path="config/mode.json",
        initial_bytes=json_crlf.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text='  "mode": "safe",\n  "limit": 10',
        new_text='  "mode": "strict",',
        expected_final_bytes=json_crlf_exp.encode("utf-8"),
        expect_apply=True,
        description="CRLF + trailing spaces in JSON config while LLM emits LF.",
    ))

    cs_crlf = "public record Config(int Port, bool Tls) {  \r\n  public int TimeoutMs => 1500;  \r\n}\r\n"
    cs_crlf_exp = "public record Config(int Port, bool Tls) {  \r\n  public int TimeoutMs => 2500;\r\n}\r\n"
    scenarios.append(EditScenario(
        scenario_id="ws_08_cs_crlf_drift",
        category="whitespace_crlf_drift",
        language="csharp",
        rel_path="src/Config.cs",
        initial_bytes=cs_crlf.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="  public int TimeoutMs => 1500;\n}",
        new_text="  public int TimeoutMs => 2500;",
        expected_final_bytes=cs_crlf_exp.encode("utf-8"),
        expect_apply=True,
        description="CRLF + trailing spaces in C# record while LLM emits LF.",
    ))

    # --- Category 3: Indentation / Tab-Space Drift (3 scenarios: Py, JS, C#) ---
    py_tab = "def parse(raw):\n\titems = raw.split(',')\n\treturn len(items)\n"
    py_tab_exp = "def parse(raw):\n\titems = [x.strip() for x in raw.split(',')]\n\treturn len(items)\n"
    scenarios.append(EditScenario(
        scenario_id="ind_09_py_tab_vs_spaces",
        category="indentation_drift",
        language="python",
        rel_path="src/parser.py",
        initial_bytes=py_tab.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="    items = raw.split(',')",
        new_text="\titems = [x.strip() for x in raw.split(',')]",
        expected_final_bytes=py_tab_exp.encode("utf-8"),
        expect_apply=True,
        description="Tab-indented Python file where LLM guessed 4 spaces in `old`.",
    ))

    js_ind = "function calc(n) {\n    const factor = 2;\n    return n * factor;\n}\n"
    js_ind_exp = "function calc(n) {\n    const factor = 3;\n    return n * factor;\n}\n"
    scenarios.append(EditScenario(
        scenario_id="ind_10_js_2sp_vs_4sp",
        category="indentation_drift",
        language="javascript",
        rel_path="src/calc.js",
        initial_bytes=js_ind.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="  const factor = 2;",
        new_text="    const factor = 3;",
        expected_final_bytes=js_ind_exp.encode("utf-8"),
        expect_apply=True,
        description="4-space indented JS file where LLM emitted 2-space `old`.",
    ))

    cs_ind = "class Gate {\n\t\tpublic bool Ready() => false;\n}\n"
    cs_ind_exp = "class Gate {\n\t\tpublic bool Ready() => true;\n}\n"
    scenarios.append(EditScenario(
        scenario_id="ind_11_cs_double_tab",
        category="indentation_drift",
        language="csharp",
        rel_path="src/Gate.cs",
        initial_bytes=cs_ind.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="        public bool Ready() => false;",
        new_text="\t\tpublic bool Ready() => true;",
        expected_final_bytes=cs_ind_exp.encode("utf-8"),
        expect_apply=True,
        description="Double-tab C# file where LLM emitted 8 spaces in `old`.",
    ))

    # --- Category 4: Multi-Line Large Block Edits (4 scenarios: Py, JS, JSON, C#) ---
    py_big, py_old, py_new = _build_large_py_block()
    scenarios.append(EditScenario(
        scenario_id="blk_12_py_multiline_block",
        category="multiline_block",
        language="python",
        rel_path="src/metrics.py",
        initial_bytes=py_big.encode("utf-8"),
        start_line=2,
        end_line=20,
        llm_old_text=py_old,
        new_text=py_new,
        expected_final_bytes=py_big.replace(py_old, py_new).encode("utf-8"),
        expect_apply=True,
        description="19-line Python refactor comparing old-echo bytes vs 7#hh anchor range.",
    ))

    js_big, js_old, js_new = _build_large_js_block()
    scenarios.append(EditScenario(
        scenario_id="blk_13_js_multiline_block",
        category="multiline_block",
        language="javascript",
        rel_path="src/routes.js",
        initial_bytes=js_big.encode("utf-8"),
        start_line=3,
        end_line=18,
        llm_old_text=js_old,
        new_text=js_new,
        expected_final_bytes=js_big.replace(js_old, js_new).encode("utf-8"),
        expect_apply=True,
        description="16-line JS route table refactor measuring payload byte reduction.",
    ))

    json_big, json_old, json_new = _build_large_json_block()
    scenarios.append(EditScenario(
        scenario_id="blk_14_json_multiline_block",
        category="multiline_block",
        language="json",
        rel_path="config/services.json",
        initial_bytes=json_big.encode("utf-8"),
        start_line=4,
        end_line=17,
        llm_old_text=json_old,
        new_text=json_new,
        expected_final_bytes=json_big.replace(json_old, json_new).encode("utf-8"),
        expect_apply=True,
        description="14-line JSON services retry update measuring payload byte reduction.",
    ))

    cs_big, cs_old, cs_new = _build_large_cs_block()
    scenarios.append(EditScenario(
        scenario_id="blk_15_cs_multiline_block",
        category="multiline_block",
        language="csharp",
        rel_path="src/PricingRules.cs",
        initial_bytes=cs_big.encode("utf-8"),
        start_line=4,
        end_line=18,
        llm_old_text=cs_old,
        new_text=cs_new,
        expected_final_bytes=cs_big.replace(cs_old, cs_new).encode("utf-8"),
        expect_apply=True,
        description="15-line C# switch/if collapse measuring payload byte reduction.",
    ))

    # --- Category 5: Stale Concurrent External Modification (3 scenarios: Py, JS, C#) ---
    # Expected: MUST REJECT (expect_apply=False) and preserve external_mutation_bytes!
    py_stale_init = "VERSION = 1\ndef compute(x):\n    return x + 1\n"
    py_stale_ext = "VERSION = 2  # concurrent external edit\ndef compute(x):\n    return x + 1\n"
    scenarios.append(EditScenario(
        scenario_id="stale_16_py_concurrent_out_of_range",
        category="stale_concurrent_mod",
        language="python",
        rel_path="src/compute.py",
        initial_bytes=py_stale_init.encode("utf-8"),
        start_line=3,
        end_line=3,
        llm_old_text="    return x + 1",
        new_text="    return x + 2",
        expected_final_bytes=None,
        expect_apply=False,
        external_mutation_bytes=py_stale_ext.encode("utf-8"),
        description="Concurrent external writer updates line 1 while agent edits line 3; must reject stale state.",
    ))

    js_stale_init = "export const SCHEMA = 'v1';\nexport function run() {\n  return 10;\n}\n"
    js_stale_ext = "export const SCHEMA = 'v2';\nexport function run() {\n  return 10;\n}\n"
    scenarios.append(EditScenario(
        scenario_id="stale_17_js_concurrent_out_of_range",
        category="stale_concurrent_mod",
        language="javascript",
        rel_path="src/runner.js",
        initial_bytes=js_stale_init.encode("utf-8"),
        start_line=3,
        end_line=3,
        llm_old_text="  return 10;",
        new_text="  return 20;",
        expected_final_bytes=None,
        expect_apply=False,
        external_mutation_bytes=js_stale_ext.encode("utf-8"),
        description="Concurrent external writer changes SCHEMA before patch lands; must reject stale state.",
    ))

    cs_stale_init = "public class Ledger {\n  public int Step() => 1;\n}\n"
    cs_stale_ext = "public class Ledger {\n  public int Step() => 99;\n}\n"
    scenarios.append(EditScenario(
        scenario_id="stale_18_cs_concurrent_in_range",
        category="stale_concurrent_mod",
        language="csharp",
        rel_path="src/Ledger.cs",
        initial_bytes=cs_stale_init.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="  public int Step() => 1;",
        new_text="  public int Step() => 2;",
        expected_final_bytes=None,
        expect_apply=False,
        external_mutation_bytes=cs_stale_ext.encode("utf-8"),
        description="Concurrent external writer mutates exact target line; both arms must safely reject.",
    ))

    # --- Category 6: Missing/Corrupt Line Anchors & Clean Baseline (2 scenarios: Py, JSON) ---
    py_bad_anc = "def alpha():\n    return 1\n"
    scenarios.append(EditScenario(
        scenario_id="anc_19_py_corrupt_or_missing_anchor",
        category="missing_or_corrupt_anchor",
        language="python",
        rel_path="src/alpha.py",
        initial_bytes=py_bad_anc.encode("utf-8"),
        start_line=2,
        end_line=2,
        llm_old_text="    return 999  # hallucinated old text",
        new_text="    return 2",
        expected_final_bytes=None,
        expect_apply=False,
        corrupt_anchor_hash=True,
        description="Corrupt/missing anchor hash and missing old target: both arms must fail-closed with 0 corruption.",
    ))

    json_clean = '{\n  "name": "chimera",\n  "port": 9780\n}\n'
    json_clean_exp = '{\n  "name": "chimera",\n  "port": 9785\n}\n'
    scenarios.append(EditScenario(
        scenario_id="clean_20_json_unique_exact",
        category="clean_unique_edit",
        language="json",
        rel_path="config/anchor.json",
        initial_bytes=json_clean.encode("utf-8"),
        start_line=3,
        end_line=3,
        llm_old_text='  "port": 9780',
        new_text='  "port": 9785',
        expected_final_bytes=json_clean_exp.encode("utf-8"),
        expect_apply=True,
        description="Clean unique edit where both Standard Patch and 7#hh Hashline succeed.",
    ))

    return scenarios


def _apply_standard_exact_patch(target_file: Path, old_text: str, new_text: str) -> dict[str, Any]:
    """Standard exact-string search-replace patch (models classic edit_file without base_sha256)."""
    raw = target_file.read_bytes()
    txt = raw.decode("utf-8")
    count = txt.count(old_text)
    if count == 0:
        return {"ok": False, "error": "target_not_found"}
    if count > 1:
        return {"ok": False, "error": f"ambiguous_target_count_{count}"}
    updated = txt.replace(old_text, new_text, 1)
    target_file.write_bytes(updated.encode("utf-8"))
    return {"ok": True}


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil((pct / 100.0) * len(s)) - 1))
    return round(s[idx], 3)


def _run_arm_standard(sc: EditScenario, tmp_root: Path) -> dict[str, Any]:
    target = tmp_root / sc.rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(sc.initial_bytes)

    if sc.external_mutation_bytes is not None:
        target.write_bytes(sc.external_mutation_bytes)
    pre_bytes = target.read_bytes()

    payload = {"path": sc.rel_path, "old": sc.llm_old_text, "new": sc.new_text}
    payload_bytes = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    t0 = time.perf_counter()
    res = _apply_standard_exact_patch(target, sc.llm_old_text, sc.new_text)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    after_bytes = target.read_bytes()

    if sc.expect_apply:
        passed = bool(res["ok"]) and after_bytes == sc.expected_final_bytes
        silent_corruption = bool(res["ok"]) and after_bytes != sc.expected_final_bytes
    else:
        # Must reject AND leave pre_bytes untouched!
        passed = (not res["ok"]) and after_bytes == pre_bytes
        # If it returned ok=True on a stale concurrent modification, that is a SILENT STALE CORRUPTION!
        silent_corruption = bool(res["ok"]) or after_bytes != pre_bytes

    return {
        "ok": bool(res["ok"]),
        "passed": passed,
        "silent_corruption": silent_corruption,
        "payload_bytes": payload_bytes,
        "elapsed_ms": round(elapsed_ms, 4),
        "error": res.get("error"),
    }


def _run_arm_hashline(sc: EditScenario, tmp_root: Path, server: StreamableMcpServer, iter_idx: int) -> dict[str, Any]:
    target = tmp_root / sc.rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(sc.initial_bytes)

    # Step 1: Read real 7#hh anchors + base_sha256 from StreamableMcpServer.chimera_xray_batch
    conv_id = f"bench_hl_{iter_idx}_{sc.scenario_id}"
    total_lines = len(sc.initial_bytes.splitlines())
    slice_resp = server.call_tool(
        "chimera_xray_batch",
        {
            "repo": str(tmp_root),
            "conversation_id": conv_id,
            "ops": [
                {
                    "op": "file_slice",
                    "path": sc.rel_path,
                    "anchors": True,
                    "start_line": 1,
                    "end_line": max(total_lines, sc.end_line) + 2,
                }
            ],
        },
    )
    row = slice_resp["results"][0]
    base_sha256 = row["base_sha256"]
    anchor_map: dict[int, str] = {}
    for ln in row["content"].splitlines():
        if "|" in ln:
            tok = ln.split("|", 1)[0]
            if "#" in tok:
                anchor_map[int(tok.split("#", 1)[0])] = tok

    a_start = anchor_map[sc.start_line]
    a_end = anchor_map[sc.end_line]
    if sc.corrupt_anchor_hash:
        ln_no, hh = a_start.split("#", 1)
        a_start = f"{ln_no}#{'00' if hh != '00' else 'ff'}"
    if sc.out_of_bounds_anchor:
        a_start = f"{total_lines + 50}#aa"
        a_end = a_start

    # Simulate external concurrent modification AFTER read, BEFORE write
    if sc.external_mutation_bytes is not None:
        st_before = target.stat()
        target.write_bytes(sc.external_mutation_bytes)
        # Preserve mtime intentionally to test content-hash proof (not fragile mtime!)
        os.utime(target, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    pre_bytes = target.read_bytes()

    edit_obj = {
        "path": sc.rel_path,
        "anchor_start": a_start,
        "anchor_end": a_end,
        "base_sha256": base_sha256,
        "new": sc.new_text,
    }
    payload_bytes = len(json.dumps(edit_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    t0 = time.perf_counter()
    res = server.call_tool(
        "chimera_atomic_patch",
        {
            "repo": str(tmp_root),
            "conversation_id": conv_id,
            "edits": [edit_obj],
            "auto_verify": False,
        },
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    after_bytes = target.read_bytes()

    if sc.expect_apply:
        passed = bool(res.get("ok")) and after_bytes == sc.expected_final_bytes
        silent_corruption = bool(res.get("ok")) and after_bytes != sc.expected_final_bytes
    else:
        passed = (not res.get("ok")) and after_bytes == pre_bytes
        silent_corruption = bool(res.get("ok")) or after_bytes != pre_bytes

    return {
        "ok": bool(res.get("ok")),
        "passed": passed,
        "silent_corruption": silent_corruption,
        "payload_bytes": payload_bytes,
        "elapsed_ms": round(elapsed_ms, 4),
        "stage": res.get("stage"),
        "error": res.get("error"),
    }


def run_benchmark(*, runs: int = 3) -> dict[str, Any]:
    """Run all 20 scenarios across `runs` independent iterations (pass^k) on real StreamableMcpServer."""
    scenarios = build_scenarios()
    runs = max(1, int(runs))

    per_scenario: dict[str, dict[str, Any]] = {}
    std_latencies: list[float] = []
    hl_latencies: list[float] = []
    std_total_payload = 0
    hl_total_payload = 0
    std_multiline_payload = 0
    hl_multiline_payload = 0
    std_corruptions = 0
    hl_corruptions = 0

    for sc in scenarios:
        per_scenario[sc.scenario_id] = {
            "category": sc.category,
            "language": sc.language,
            "expect_apply": sc.expect_apply,
            "description": sc.description,
            "standard_runs": [],
            "hashline_runs": [],
        }

    for run_idx in range(runs):
        server = StreamableMcpServer()
        with tempfile.TemporaryDirectory(prefix=f"bench_hl_r{run_idx}_") as td:
            root = Path(td)
            for sc in scenarios:
                std_dir = root / f"std_{sc.scenario_id}"
                hl_dir = root / f"hl_{sc.scenario_id}"
                std_res = _run_arm_standard(sc, std_dir)
                hl_res = _run_arm_hashline(sc, hl_dir, server, run_idx)

                per_scenario[sc.scenario_id]["standard_runs"].append(std_res)
                per_scenario[sc.scenario_id]["hashline_runs"].append(hl_res)

                std_latencies.append(std_res["elapsed_ms"])
                hl_latencies.append(hl_res["elapsed_ms"])
                if run_idx == 0:
                    std_total_payload += std_res["payload_bytes"]
                    hl_total_payload += hl_res["payload_bytes"]
                    if sc.category == "multiline_block":
                        std_multiline_payload += std_res["payload_bytes"]
                        hl_multiline_payload += hl_res["payload_bytes"]
                std_corruptions += int(std_res["silent_corruption"])
                hl_corruptions += int(hl_res["silent_corruption"])

    n_sc = len(scenarios)
    std_pass_at_1 = sum(1 for v in per_scenario.values() if v["standard_runs"][0]["passed"])
    hl_pass_at_1 = sum(1 for v in per_scenario.values() if v["hashline_runs"][0]["passed"])
    std_pass_k = sum(1 for v in per_scenario.values() if all(r["passed"] for r in v["standard_runs"]))
    hl_pass_k = sum(1 for v in per_scenario.values() if all(r["passed"] for r in v["hashline_runs"]))

    # Note: for single-line edits, 64-char base_sha256 adds ~90 bytes fixed overhead, whereas on
    # multi-line edits 7#hh eliminates the entire `old` echo! Report BOTH overall AND multi-line savings honestly.
    overall_bytes_delta = std_total_payload - hl_total_payload
    overall_saved_pct = round((overall_bytes_delta / std_total_payload) * 100.0, 2) if std_total_payload else 0.0
    ml_bytes_delta = std_multiline_payload - hl_multiline_payload
    ml_saved_pct = round((ml_bytes_delta / std_multiline_payload) * 100.0, 2) if std_multiline_payload else 0.0

    # Category breakdown
    by_category: dict[str, dict[str, Any]] = {}
    for sc in scenarios:
        cat = sc.category
        entry = by_category.setdefault(cat, {"scenarios": 0, "standard_pass_k": 0, "hashline_pass_k": 0, "standard_corruptions": 0, "hashline_corruptions": 0})
        entry["scenarios"] += 1
        rec = per_scenario[sc.scenario_id]
        entry["standard_pass_k"] += int(all(r["passed"] for r in rec["standard_runs"]))
        entry["hashline_pass_k"] += int(all(r["passed"] for r in rec["hashline_runs"]))
        entry["standard_corruptions"] += sum(int(r["silent_corruption"]) for r in rec["standard_runs"])
        entry["hashline_corruptions"] += sum(int(r["silent_corruption"]) for r in rec["hashline_runs"])

    return {
        "schema_version": "1.0.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "engine_under_test": "chimera_tp.omega_spine.streamable_mcp.StreamableMcpServer (real 7#hh anchor_start/anchor_end + base_sha256)",
        "anchor_format_example": _line_anchor(7, "return ok"),
        "scenario_count": n_sc,
        "runs_per_scenario": runs,
        "summary": {
            "standard_exact_patch": {
                "pass_at_1": std_pass_at_1,
                "pass_at_1_rate_pct": round(100.0 * std_pass_at_1 / n_sc, 2),
                "pass_pow_k": std_pass_k,
                "pass_pow_k_rate_pct": round(100.0 * std_pass_k / n_sc, 2),
                "silent_corruption_count": std_corruptions,
                "total_payload_bytes": std_total_payload,
                "multiline_payload_bytes": std_multiline_payload,
                "p50_ms": _percentile(std_latencies, 50),
                "p95_ms": _percentile(std_latencies, 95),
            },
            "hashline_7hh_anchor": {
                "pass_at_1": hl_pass_at_1,
                "pass_at_1_rate_pct": round(100.0 * hl_pass_at_1 / n_sc, 2),
                "pass_pow_k": hl_pass_k,
                "pass_pow_k_rate_pct": round(100.0 * hl_pass_k / n_sc, 2),
                "silent_corruption_count": hl_corruptions,
                "total_payload_bytes": hl_total_payload,
                "multiline_payload_bytes": hl_multiline_payload,
                "p50_ms": _percentile(hl_latencies, 50),
                "p95_ms": _percentile(hl_latencies, 95),
            },
            "comparison": {
                "pass_pow_k_gain": hl_pass_k - std_pass_k,
                "pass_pow_k_gain_pct_pts": round(100.0 * (hl_pass_k - std_pass_k) / n_sc, 2),
                "overall_payload_bytes_saved": overall_bytes_delta,
                "overall_payload_bytes_saved_pct": overall_saved_pct,
                "overall_est_output_tokens_saved": int(round(overall_bytes_delta / 4.0)),
                "multiline_payload_bytes_saved": ml_bytes_delta,
                "multiline_payload_bytes_saved_pct": ml_saved_pct,
                "multiline_est_output_tokens_saved": int(round(ml_bytes_delta / 4.0)),
                "silent_corruptions_prevented": std_corruptions - hl_corruptions,
            },
        },
        "by_category": by_category,
        "scenarios": per_scenario,
    }


def _atomic_write_json(dest: Path, data: dict[str, Any]) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, dest)
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, help="Independent iterations per scenario (pass^k)")
    parser.add_argument("--json-out", type=Path, default=DEFAULT_OUT_PATH, help="Output JSON path")
    args = parser.parse_args(argv)

    result = run_benchmark(runs=args.runs)
    digest = _atomic_write_json(args.json_out, result)
    print(
        json.dumps(
            {
                "ok": True,
                "json_out": str(args.json_out),
                "json_out_sha256": digest,
                "scenario_count": result["scenario_count"],
                "runs_per_scenario": result["runs_per_scenario"],
                "summary": result["summary"],
                "by_category": result["by_category"],
            },
            indent=2,
            ensure_ascii=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
