"""Wave 6 tests: chimera_atomic_patch (normalized unique match, line-range shorthand, LRU draft/resume) + 7,600 B Anti-Spill."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections import ChainMap
from pathlib import Path
from unittest import mock

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.streamable_mcp import (
    _ANTI_SPILL_DEFAULT_BYTES,
    _ATOMIC_PATCH_DRAFT_MAX_COUNT,
    _ATOMIC_PATCH_DRAFT_TTL_S,
    _ATOMIC_PATCH_FAILURE_MAX_BYTES,
    EAGER_SUPER_TOOLS,
    _fallback_surgical_bundle,
    _mcp_wire_utf8_len,
    default_xray_max_bytes,
    get_xray_overflow_raw,
    is_atomic_patch_draft_enabled,
    is_xray_antispill_enabled,
)


def _make_wave6_repo(root: Path) -> Path:
    repo = root / "wave6_fixture"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)

    # 7 clean Python modules for multi-edit staging & resume testing
    for i in range(1, 8):
        lines = [
            f'"""Module {i}."""',
            "",
            f"def compute_{i}(x: int) -> int:",
            f"    base = x + {i}",
            "    return base * 2",
            "",
            f"def helper_{i}(y: int) -> int:",
            f"    # anchor line for module {i}",
            f"    val = y + {i * 10}",
            "    return val",
        ]
        (repo / "src" / f"mod_{i}.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # File with CRLF + trailing spaces/tabs + 4-space indentation for whitespace fallback tests
    ws_content = (
        "def alpha_fn(v: int) -> int:\r\n"
        "    # untouched header line\r\n"
        "    step_one = v + 1   \t\r\n"
        "    step_two = step_one * 3  \r\n"
        "    return step_two\r\n"
        "\r\n"
        "def untouched_tail() -> str:\r\n"
        '    return "keep_crlf_exact"\r\n'
    )
    (repo / "src" / "ws_crlf.py").write_bytes(ws_content.encode("utf-8"))

    # File with duplicate normalized blocks for ambiguous match rejection
    dup_content = (
        "def first_copy(x: int) -> int:\n"
        "    acc = x + 1  \n"
        "    return acc * 2\n"
        "\n"
        "def middle_noop() -> int:\n"
        "    return 0\n"
        "\n"
        "def second_copy(x: int) -> int:\n"
        "        acc = x + 1\n"
        "        return acc * 2\n"
    )
    (repo / "src" / "ambiguous.py").write_text(dup_content, encoding="utf-8")

    # Large Python module + many files for 7,600 B Anti-Spill & surgical_bundle cap testing
    big_py = [
        "def target_kernel(alpha: float, beta: float) -> float:",
        "    '''Primary target kernel with detailed docstring and callers.'''",
        "    res = alpha * 3.14159 + beta",
        "    return res",
        "",
    ] + [
        f"def caller_fn_{i}(v: float) -> float:\n    # {'verbose_comment_' * 8}\n    return target_kernel(v, {i}.0)\n"
        for i in range(180)
    ]
    (repo / "src" / "big_kernel.py").write_text("\n".join(big_py) + "\n", encoding="utf-8")

    extra_dir = repo / "src" / "extra"
    extra_dir.mkdir(parents=True, exist_ok=True)
    for i in range(60):
        (extra_dir / f"extra_component_{i:03d}_long_name.py").write_text(
            f"def extra_fn_{i}(z):\n    return z + {i}\n",
            encoding="utf-8",
        )

    # Simple unittest file for auto_verify test
    (repo / "tests" / "test_mod_7.py").write_text(
        "import unittest\n"
        "from src.mod_7 import compute_7\n\n"
        "class TestMod7(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        self.assertEqual(compute_7(3), (3 + 7) * 10)\n",
        encoding="utf-8",
    )
    return repo


class TestWave6AtomicPatchAnd8kbAntiSpill(unittest.TestCase):
    def setUp(self) -> None:
        # Keep the switch overrides local. Restoring the entire environment
        # removes empty GIT_CONFIG_VALUE_* entries from Windows child processes.
        switches = {
            "TQUOTA_ADMIN_URL": "http://127.0.0.1:1",
            "CHIMERA_ATOMIC_PATCH_DRAFT": "1",
            "CHIMERA_XRAY_ANTISPILL": "1",
            "CHIMERA_ANTI_SPILL": "1",
            "CHIMERA_XRAY_MAX_BYTES": "",
        }
        self.enterContext(mock.patch.object(os, "environ", ChainMap(switches, os.environ)))
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.repo = _make_wave6_repo(self.root)
        self.rt = OmegaSpineRuntime(ops_dir=self.root / "ops", ephemeral=True)

    def tearDown(self) -> None:
        self.rt.close()
        self._td.cleanup()

    def _mcp_tools_call_wire(self, tool_name: str, arguments: dict) -> tuple[dict, str, int]:
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }).encode("utf-8")
        status, resp, _ = self.rt.mcp.handle_post(body, headers={"Accept": "application/json"})
        self.assertEqual(status, 200)
        text = resp["result"]["content"][0]["text"]
        return json.loads(text), text, len(text.encode("utf-8"))

    def test_01_seven_edits_miss_one_stages_six_and_single_override_resume_commits_all_seven(self) -> None:
        orig_bytes = {
            f"src/mod_{i}.py": (self.repo / "src" / f"mod_{i}.py").read_bytes()
            for i in range(1, 8)
        }
        edits = [
            {"path": f"src/mod_{i}.py", "old": "return base * 2", "new": "return base * 10"}
            for i in range(1, 7)
        ] + [
            {"path": "src/mod_7.py", "old": "    return base * 999_WRONG", "new": "    return base * 10"}
        ]

        # 1) Initial 7-edit call fails ONLY on mod_7.py -> ZERO disk writes, 6 staged in draft, <= 4000 B response
        fail_res, fail_text, fail_len = self._mcp_tools_call_wire(
            "chimera_atomic_patch",
            {"repo": str(self.repo), "conversation_id": "w6-sess", "edits": edits},
        )
        self.assertFalse(fail_res["ok"])
        self.assertEqual(fail_res["written"], [])
        self.assertLessEqual(fail_len, _ATOMIC_PATCH_FAILURE_MAX_BYTES)
        self.assertEqual(len(fail_res["staged_valid_files"]), 6)
        self.assertEqual(fail_res["staged_valid_files"], [f"src/mod_{i}.py" for i in range(1, 7)])

        draft_id = str(fail_res.get("draft_id") or "")
        self.assertTrue(draft_id.startswith("draft_"))
        self.assertIn(draft_id, str(fail_res.get("resume_hint") or ""))
        self.assertEqual(len(fail_res["failed_edits"]), 1)
        fe = fail_res["failed_edits"][0]
        self.assertEqual(fe["index"], 6)
        self.assertEqual(fe["path"], "src/mod_7.py")
        ctx = fe.get("context_lines") or []
        self.assertTrue(any("return base * 2" in line for line in ctx))
        self.assertGreaterEqual(len(ctx), 5)

        # Verify ZERO files were mutated on disk
        for rel, b in orig_bytes.items():
            self.assertEqual((self.repo / rel).read_bytes(), b)

        # 2) dry_run resume validates all 7 without writing OR consuming draft
        dry_res = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "w6-sess",
                "resume_draft_id": draft_id,
                "dry_run": True,
                "override_edits": [
                    {"path": "src/mod_7.py", "old": "return base * 2", "new": "return base * 10"},
                ],
            },
        )
        self.assertTrue(dry_res["ok"])
        self.assertTrue(dry_res["dry_run"])
        self.assertEqual(dry_res["resumed_from_draft"], draft_id)
        self.assertEqual(len(dry_res["files"]), 7)
        self.assertEqual((self.repo / "src" / "mod_1.py").read_bytes(), orig_bytes["src/mod_1.py"])
        self.assertEqual(self.rt.mcp.status()["atomic_patch_health"]["active_drafts"], 1)

        # 3) Real 1-override resume commits ALL 7 files atomically + consumes draft + auto_verify runs!
        ok_res = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "w6-sess",
                "resume_draft_id": draft_id,
                "override_edits": [
                    {"path": "src/mod_7.py", "old": "return base * 2", "new": "return base * 10"},
                ],
                "auto_verify": True,
                "verify_cmd": f'"{sys.executable}" -m unittest tests/test_mod_7.py',
            },
        )
        self.assertTrue(ok_res["ok"], f"Resume failed: {ok_res}")
        self.assertEqual(ok_res["resumed_from_draft"], draft_id)
        self.assertEqual(len(ok_res["written"]), 7)
        self.assertTrue(ok_res.get("auto_verified"))
        self.assertTrue(ok_res.get("verify_ok"))
        for i in range(1, 8):
            self.assertIn("return base * 10", (self.repo / "src" / f"mod_{i}.py").read_text(encoding="utf-8"))

        # Draft consumed & counters recorded
        health = self.rt.mcp.status()["atomic_patch_health"]
        self.assertEqual(health["active_drafts"], 0)
        self.assertGreaterEqual(health["drafts_created"], 1)
        self.assertGreaterEqual(health["resumes"], 1)

        # Consumed draft cannot be replayed
        replay = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "w6-sess",
                "resume_draft_id": draft_id,
                "override_edits": [],
            },
        )
        self.assertFalse(replay["ok"])
        self.assertEqual(replay["stage"], "draft_resume")

    def test_02_draft_stale_expired_scope_cap_and_kill_switch_rejection(self) -> None:
        edits = [
            {"path": "src/mod_1.py", "old": "return base * 2", "new": "return base * 3"},
            {"path": "src/mod_2.py", "old": "NON_EXISTENT", "new": "return base * 3"},
        ]

        # 1) Stale disk rejection: untouched staged mod_1.py modified on disk after draft creation
        f1 = self.rt.mcp.call_tool("chimera_atomic_patch", {"repo": str(self.repo), "conversation_id": "c-stale", "edits": edits})
        d_stale = f1["draft_id"]
        (self.repo / "src" / "mod_1.py").write_text("# external edit\n", encoding="utf-8")
        res_stale = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "c-stale",
                "resume_draft_id": d_stale,
                "override_edits": [{"path": "src/mod_2.py", "old": "return base * 2", "new": "return base * 3"}],
            },
        )
        self.assertFalse(res_stale["ok"])
        self.assertEqual(res_stale["stage"], "draft_stale")
        self.assertIn("src/mod_1.py", res_stale["stale_files"])

        # Restore mod_1.py for subsequent checks
        (self.repo / "src" / "mod_1.py").write_text(
            '"""Module 1."""\n\ndef compute_1(x: int) -> int:\n    base = x + 1\n    return base * 2\n',
            encoding="utf-8",
        )

        # 2) Expired TTL rejection
        f2 = self.rt.mcp.call_tool("chimera_atomic_patch", {"repo": str(self.repo), "conversation_id": "c-exp", "edits": edits})
        d_exp = f2["draft_id"]
        with self.rt.mcp._lock:
            self.rt.mcp._patch_drafts[d_exp]["created_mono"] -= (_ATOMIC_PATCH_DRAFT_TTL_S + 5.0)
        res_exp = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "c-exp",
                "resume_draft_id": d_exp,
                "override_edits": [{"path": "src/mod_2.py", "old": "return base * 2", "new": "return base * 3"}],
            },
        )
        self.assertFalse(res_exp["ok"])
        self.assertEqual(res_exp["stage"], "draft_resume")

        # 3) Repo scope & session scope rejection
        f3 = self.rt.mcp.call_tool("chimera_atomic_patch", {"repo": str(self.repo), "conversation_id": "c-owner", "edits": edits})
        d_scope = f3["draft_id"]
        other_repo = self.root / "other_repo"
        other_repo.mkdir(exist_ok=True)
        res_repo = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(other_repo),
                "conversation_id": "c-owner",
                "resume_draft_id": d_scope,
                "override_edits": [],
            },
        )
        self.assertFalse(res_repo["ok"])
        self.assertIn("repo scope", res_repo["error"].lower())

        res_sess = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "c-intruder",
                "resume_draft_id": d_scope,
                "override_edits": [],
            },
        )
        self.assertFalse(res_sess["ok"])
        self.assertIn("session scope", res_sess["error"].lower())

        # 4) LRU count cap (<= 16 drafts) & 2 MiB single-draft cap
        created_ids = []
        for _ in range(_ATOMIC_PATCH_DRAFT_MAX_COUNT + 4):
            fx = self.rt.mcp.call_tool("chimera_atomic_patch", {"repo": str(self.repo), "edits": edits})
            created_ids.append(fx["draft_id"])
        self.assertLessEqual(self.rt.mcp.status()["atomic_patch_health"]["active_drafts"], _ATOMIC_PATCH_DRAFT_MAX_COUNT)
        # Earliest draft evicted by LRU
        res_evicted = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {"repo": str(self.repo), "resume_draft_id": created_ids[0], "override_edits": []},
        )
        self.assertFalse(res_evicted["ok"])
        self.assertEqual(res_evicted["stage"], "draft_resume")

        # Single draft > 2 MiB rejected from cache cleanly while failure response stays <= 4,000 B
        huge_edits = [
            {"path": "src/big_new.py", "content": "x = '" + ("a" * (2 * 1024 * 1024 + 4096)) + "'\n"},
            {"path": "src/mod_2.py", "old": "NON_EXISTENT", "new": "pass"},
        ]
        res_huge, _, huge_len = self._mcp_tools_call_wire(
            "chimera_atomic_patch",
            {"repo": str(self.repo), "edits": huge_edits},
        )
        self.assertFalse(res_huge["ok"])
        self.assertNotIn("draft_id", res_huge)
        self.assertEqual(res_huge.get("draft_skipped"), "exceeds_2mib_cap")
        self.assertLessEqual(huge_len, _ATOMIC_PATCH_FAILURE_MAX_BYTES)

        # 5) Kill-switch CHIMERA_ATOMIC_PATCH_DRAFT=0 disables staging & resume
        with mock.patch.dict(os.environ, {"CHIMERA_ATOMIC_PATCH_DRAFT": "0"}):
            self.assertFalse(is_atomic_patch_draft_enabled())
            res_ks = self.rt.mcp.call_tool("chimera_atomic_patch", {"repo": str(self.repo), "edits": edits})
            self.assertFalse(res_ks["ok"])
            self.assertNotIn("draft_id", res_ks)
            self.assertEqual(res_ks.get("draft_skipped"), "disabled_by_env")
            res_ks_r = self.rt.mcp.call_tool(
                "chimera_atomic_patch",
                {"repo": str(self.repo), "resume_draft_id": created_ids[-1], "override_edits": []},
            )
            self.assertFalse(res_ks_r["ok"])
            self.assertEqual(res_ks_r["stage"], "draft_resume")

    def test_03_whitespace_tolerant_unique_and_ambiguous_matching_and_crlf_preservation(self) -> None:
        ws_file = self.repo / "src" / "ws_crlf.py"
        # 1) Trailing spaces/tabs normalized unique match on CRLF file (caller sends clean LF)
        r_trail = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [{
                    "path": "src/ws_crlf.py",
                    "old": "    step_one = v + 1\n    step_two = step_one * 3",
                    "new": "    step_one = v + 10\n    step_two = step_one * 4",
                }],
            },
        )
        self.assertTrue(r_trail["ok"], f"Trailing ws match failed: {r_trail}")
        self.assertEqual(r_trail.get("match_mode"), "normalized_unique")
        raw_after = ws_file.read_bytes()
        self.assertIn(b"    step_one = v + 10\r\n    step_two = step_one * 4\r\n", raw_after)
        self.assertIn(b'def untouched_tail() -> str:\r\n    return "keep_crlf_exact"\r\n', raw_after)

        # 2) Leading + trailing indent-mismatched unique match -> preserves 4-space file indent & CRLF!
        r_indent = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [{
                    "path": "src/ws_crlf.py",
                    "old": "  step_one = v + 10\n  step_two = step_one * 4",
                    "new": "  step_one = v + 20\n  step_two = step_one * 5",
                }],
            },
        )
        self.assertTrue(r_indent["ok"], f"Leading+trailing ws match failed: {r_indent}")
        self.assertEqual(r_indent.get("match_mode"), "normalized_unique")
        raw_after2 = ws_file.read_bytes()
        self.assertIn(b"    step_one = v + 20\r\n    step_two = step_one * 5\r\n", raw_after2)
        self.assertGreaterEqual(self.rt.mcp.status()["atomic_patch_health"]["normalized_matches"], 2)

        # 3) Ambiguous normalized match -> MUST REJECT with exact candidate line numbers [2, 9]!
        amb_file = self.repo / "src" / "ambiguous.py"
        amb_before = amb_file.read_bytes()
        r_amb = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [{
                    "path": "src/ambiguous.py",
                    "old": "acc = x + 1\nreturn acc * 2",
                    "new": "acc = x + 9\nreturn acc * 9",
                }],
            },
        )
        self.assertFalse(r_amb["ok"])
        self.assertEqual(amb_file.read_bytes(), amb_before)
        fe = r_amb["failed_edits"][0]
        self.assertEqual(fe.get("candidate_lines"), [2, 9])
        self.assertIn("2", fe["error"])
        self.assertIn("9", fe["error"])

    def test_04_line_range_shorthand_multi_hunk_anchor_bounds_overlap_syntax_rollback_and_bloom(self) -> None:
        m3 = self.repo / "src" / "mod_3.py"
        # 1) Multi-hunk same-file non-overlapping line ranges (applied bottom-up!) + anchor_first_line
        # Line 4 is `    base = x + 3`, Line 9 is `    val = y + 30`
        r_multi = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [
                    {
                        "path": "src/mod_3.py",
                        "start_line": 4,
                        "end_line": 5,
                        "anchor_first_line": "base = x + 3",
                        "new": "    base = x + 33\n    extra = base + 1\n    return extra * 2",
                    },
                    {
                        "path": "src/mod_3.py",
                        "start_line": 9,
                        "anchor_first_line": "val = y + 30",
                        "new": "    val = y + 300",
                    },
                ],
            },
        )
        self.assertTrue(r_multi["ok"], f"Multi-hunk line range failed: {r_multi}")
        self.assertEqual(r_multi.get("line_range_edits"), 2)
        m3_txt = m3.read_text(encoding="utf-8")
        self.assertIn("base = x + 33", m3_txt)
        self.assertIn("extra = base + 1", m3_txt)
        self.assertIn("val = y + 300", m3_txt)
        self.assertGreaterEqual(self.rt.mcp.status()["atomic_patch_health"]["line_range_edits"], 2)

        # 2) Anchor mismatch -> rejected, untouched on disk
        before_m3 = m3.read_bytes()
        r_anch = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [{"path": "src/mod_3.py", "start_line": 4, "anchor_first_line": "WRONG_ANCHOR", "new": "    pass"}],
            },
        )
        self.assertFalse(r_anch["ok"])
        self.assertEqual(m3.read_bytes(), before_m3)

        # 3) Out-of-bounds & inverted ranges -> rejected, untouched
        for bad_ed in (
            {"path": "src/mod_3.py", "start_line": 0, "new": "x"},
            {"path": "src/mod_3.py", "start_line": 5, "end_line": 3, "new": "x"},
            {"path": "src/mod_3.py", "start_line": 1, "end_line": 999, "new": "x"},
        ):
            rb = self.rt.mcp.call_tool("chimera_atomic_patch", {"repo": str(self.repo), "edits": [bad_ed]})
            self.assertFalse(rb["ok"])
            self.assertEqual(m3.read_bytes(), before_m3)

        # 4) Overlapping ranges on same file -> rejected, untouched
        r_ov = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [
                    {"path": "src/mod_3.py", "start_line": 3, "end_line": 5, "new": "    pass"},
                    {"path": "src/mod_3.py", "start_line": 5, "end_line": 7, "new": "    pass"},
                ],
            },
        )
        self.assertFalse(r_ov["ok"])
        self.assertIn("overlapping", r_ov["error"].lower())
        self.assertEqual(m3.read_bytes(), before_m3)

        # 5) Pre-write syntax gate rejection + zero disk writes + draft staging
        m4_before = (self.repo / "src" / "mod_4.py").read_bytes()
        m5_before = (self.repo / "src" / "mod_5.py").read_bytes()
        r_syn = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [
                    {"path": "src/mod_4.py", "start_line": 4, "new": "    base = x + 44"},
                    {"path": "src/mod_5.py", "start_line": 4, "new": "    def broken(:"},
                ],
            },
        )
        self.assertFalse(r_syn["ok"])
        self.assertEqual(r_syn["stage"], "syntax_gate")
        self.assertEqual((self.repo / "src" / "mod_4.py").read_bytes(), m4_before)
        self.assertEqual((self.repo / "src" / "mod_5.py").read_bytes(), m5_before)
        self.assertEqual(r_syn["staged_valid_files"], ["src/mod_4.py"])
        self.assertTrue(r_syn.get("draft_id"))

        # 6) Rust Bloom invalidation: prime Bloom cache via xray_batch(regex_search), patch new unique token via line-range, search MUST find it!
        unique_tok = "WAVE6_BLOOM_INVALIDATED_TOKEN_7741"
        r_pre = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": [{"op": "regex_search", "pattern": unique_tok}], "bypass_cache": True},
        )
        self.assertEqual(r_pre["results"][0].get("hits"), [])
        r_bloom = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [{"path": "src/mod_6.py", "start_line": 8, "new": f"    # {unique_tok}"}],
            },
        )
        self.assertTrue(r_bloom["ok"])
        r_post = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": [{"op": "regex_search", "pattern": unique_tok}], "bypass_cache": True},
        )
        hits_after = r_post["results"][0].get("hits") or []
        self.assertEqual(len(hits_after), 1)
        self.assertIn(unique_tok, hits_after[0]["text"])

        # 6b) Transactional Phase-2 write failure rolls back already-written files byte-identically!
        m4_pre_rb = (self.repo / "src" / "mod_4.py").read_bytes()
        m5_pre_rb = (self.repo / "src" / "mod_5.py").read_bytes()
        from chimera_tp.omega_spine import streamable_mcp as _smcp
        real_awb = _smcp._atomic_write_bytes
        write_calls = {"n": 0}

        def _flaky_write(p: Path, data: bytes) -> None:
            write_calls["n"] += 1
            if write_calls["n"] == 2:
                raise OSError("simulated disk write failure on second file")
            real_awb(p, data)

        with mock.patch.object(_smcp, "_atomic_write_bytes", side_effect=_flaky_write):
            r_rb = self.rt.mcp.call_tool(
                "chimera_atomic_patch",
                {
                    "repo": str(self.repo),
                    "edits": [
                        {"path": "src/mod_4.py", "start_line": 4, "new": "    base = x + 404"},
                        {"path": "src/mod_5.py", "start_line": 4, "new": "    base = x + 505"},
                    ],
                },
            )
        self.assertFalse(r_rb["ok"])
        self.assertEqual(r_rb["stage"], "write")
        self.assertTrue(r_rb["rolled_back"])
        self.assertEqual((self.repo / "src" / "mod_4.py").read_bytes(), m4_pre_rb)
        self.assertEqual((self.repo / "src" / "mod_5.py").read_bytes(), m5_pre_rb)

        # 7) Existing Program-as-Patch (`line_ops`, `regex_sub`, `py_transform`) & `content`/`delete` compatibility
        r_compat = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "edits": [
                    {"path": "src/tmp_created.py", "content": "VAL = 1\n"},
                    {"path": "src/mod_6.py", "regex_sub": {"pattern": "return val", "repl": "return val + 1"}},
                ],
            },
        )
        self.assertTrue(r_compat["ok"])
        self.assertTrue((self.repo / "src" / "tmp_created.py").is_file())
        r_del = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {"repo": str(self.repo), "edits": [{"path": "src/tmp_created.py", "delete": True}]},
        )
        self.assertTrue(r_del["ok"])
        self.assertFalse((self.repo / "src" / "tmp_created.py").exists())

    def test_05_7600b_antispill_caps_both_tools_serialized_wire_and_lossless_overflow(self) -> None:
        # 1) Schema & constant defaults (<= 350 B schema delta, 6 tools, 7,600 B default)
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        schema_bytes = len(json.dumps(EAGER_SUPER_TOOLS, ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(schema_bytes, 10_446 + 350)
        self.assertEqual(_ANTI_SPILL_DEFAULT_BYTES, 7_600)
        self.assertEqual(default_xray_max_bytes(), 7_600)
        sb_schema = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_surgical_bundle")
        self.assertEqual(sb_schema["inputSchema"]["properties"]["max_bytes"]["default"], 7600)

        # 2) chimera_xray_batch ACTUAL MCP serialized output <= 7,600 B + lossless overflow_raw_ref
        batch_ops = [
            {"op": "list_files", "max_files": 200},
            {"op": "outline", "path": "src/big_kernel.py"},
            {"op": "regex_search", "pattern": "target_kernel", "max_hits": 40},
            {"op": "file_slice", "path": "src/big_kernel.py", "start_line": 1, "end_line": 220},
        ]
        xb_res, xb_text, xb_len = self._mcp_tools_call_wire(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": batch_ops},
        )
        self.assertTrue(xb_res["ok"])
        self.assertTrue(xb_res.get("wire_shaped"))
        self.assertEqual(xb_res.get("wire_cap_bytes"), 7_600)
        self.assertLessEqual(xb_len, 7_600)
        self.assertTrue(xb_res.get("overflow_raw_ref"))
        ref_id = str(xb_res["overflow_raw_ref"])
        mn = self.rt.hooks._get_mnemosyne()
        recalled = ""
        if mn is not None:
            sl = mn.raw.get_raw_slice(ref_id, start_line=1, max_lines=40)
            if isinstance(sl, dict) and sl.get("ok"):
                recalled = str(sl.get("text") or sl.get("content") or sl.get("slice") or "")
        if not recalled:
            recalled = get_xray_overflow_raw(ref_id) or ""
        self.assertIn("caller_fn_150", recalled)

        # Smaller explicit cap honored (max_bytes=2800)
        xb_small, _, xb_small_len = self._mcp_tools_call_wire(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": batch_ops, "max_bytes": 2_800, "bypass_cache": True},
        )
        self.assertTrue(xb_small["ok"])
        self.assertLessEqual(xb_small_len, 2_800)

        # Env override CHIMERA_XRAY_MAX_BYTES=5500 honored
        with mock.patch.dict(os.environ, {"CHIMERA_XRAY_MAX_BYTES": "5500"}):
            self.assertEqual(default_xray_max_bytes(), 5_500)
            xb_env, _, xb_env_len = self._mcp_tools_call_wire(
                "chimera_xray_batch",
                {"repo": str(self.repo), "ops": batch_ops, "bypass_cache": True},
            )
            self.assertLessEqual(xb_env_len, 5_500)

        # Kill-switch CHIMERA_XRAY_ANTISPILL=0 bypasses shaping
        with mock.patch.dict(os.environ, {"CHIMERA_XRAY_ANTISPILL": "0"}):
            self.assertFalse(is_xray_antispill_enabled())
            xb_raw, _, xb_raw_len = self._mcp_tools_call_wire(
                "chimera_xray_batch",
                {"repo": str(self.repo), "ops": batch_ops, "bypass_cache": True},
            )
            self.assertNotIn("wire_shaped", xb_raw)
            self.assertGreater(xb_raw_len, 7_600)

        # 3) chimera_surgical_bundle ACTUAL MCP serialized output <= 7,600 B default + smaller cap + bundled op + fallback
        sb_res, _, sb_len = self._mcp_tools_call_wire(
            "chimera_surgical_bundle",
            {"repo": str(self.repo), "symbol": "target_kernel"},
        )
        self.assertTrue(sb_res["ok"])
        self.assertLessEqual(sb_len, 7_600)

        sb_tight, _, sb_tight_len = self._mcp_tools_call_wire(
            "chimera_surgical_bundle",
            {"repo": str(self.repo), "symbol": "target_kernel", "max_bytes": 1_800},
        )
        self.assertTrue(sb_tight["ok"])
        self.assertLessEqual(sb_tight_len, 1_800)

        # Bundled surgical_bundle op inside xray_batch also respects <= 7,600 B
        xb_sb, _, xb_sb_len = self._mcp_tools_call_wire(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": [{"op": "surgical_bundle", "symbol": "target_kernel"}]},
        )
        self.assertTrue(xb_sb["ok"])
        self.assertLessEqual(xb_sb_len, 7_600)

        # Fallback surgical bundle default also respects 7,600 B
        fb = _fallback_surgical_bundle(self.repo, "target_kernel")
        self.assertLessEqual(_mcp_wire_utf8_len(fb), 7_600)


if __name__ == "__main__":
    unittest.main()
