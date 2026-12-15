"""Wave 7A tests: Bidirectional Read-Dedup, JSON Digest Guard, auto_verify <=7,600 B cap, and low-RAM Python outline."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chimera_tp.omega_spine import csharp_xray as cx
from chimera_tp.omega_spine.hook_router import (
    ANTIGRAVITY_PROTOJSON_FIELDS,
    JSON_DIGEST_OUTPUT_MAX_BYTES,
    OmegaSpineRuntime,
    is_json_digest_guard_enabled,
)
from chimera_tp.omega_spine.streamable_mcp import (
    READ_DEDUP_MAX_FILES,
    READ_DEDUP_MAX_SESSIONS,
    SessionReadDedupCache,
    get_xray_overflow_raw,
    is_read_dedup_guard_enabled,
)


def _make_wave7a_repo(root: Path) -> Path:
    repo = root / "wave7a_ws"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "artifacts").mkdir(parents=True, exist_ok=True)
    (repo / "config").mkdir(parents=True, exist_ok=True)

    # Medium code file (~5 KB, 120 lines -> well above 1,500 B dedup threshold & well below 40 KB inline cap)
    mod_lines = [
        f"def func_{i:03d}(x: int) -> int:\n    # detailed computation comment {i:03d}\n    return (x + {i}) * 2\n"
        for i in range(40)
    ]
    (repo / "src" / "engine.py").write_text("".join(mod_lines), encoding="utf-8")

    # Small file (< 1,500 B -> must NEVER be dedup-blocked!)
    (repo / "src" / "tiny.py").write_text("def tiny():\n    return 1\n", encoding="utf-8")

    # Small JSON (<= 6,144 B -> allowed!)
    (repo / "artifacts" / "small.json").write_text(json.dumps({"ok": True, "pad": "a" * 2000}, indent=2), encoding="utf-8")

    # Medium JSON (6,144 < size <= 65,536 B -> JSON Digest Guard fires!)
    bench_obj = {
        "schema": "signalforge_v1",
        "allPassed": True,
        "summary": {
            "h1_speedup": 81.4,
            "h2_speedup": 124.2,
            "holdout_errors": 0,
            "nested": {"deep_metric": 42, "status": "green"},
        },
        "samples": [{"id": i, "latency_us": 100 + i, "note": "sample_" + ("x" * 24)} for i in range(180)],
    }
    (repo / "artifacts" / "benchmark-result.json").write_text(json.dumps(bench_obj, indent=2), encoding="utf-8")

    # Huge JSON (> 65,536 B -> Wave 5 Data-Blob Guard fires, NOT JSON Digest!)
    huge_recs = [f'  {{"id": {i}, "v": "' + ("h" * 1200) + '"}' + ("," if i < 79 else "") for i in range(80)]
    (repo / "artifacts" / "huge.json").write_text("[\n" + "\n".join(huge_recs) + "\n]\n", encoding="utf-8")

    # Invalid JSON (10 KB -> fail open!)
    (repo / "artifacts" / "broken.json").write_text('{"broken": [' + ("1, " * 3500), encoding="utf-8")

    # Secret-bearing JSON (10 KB, secret key nested inside a long array -> MUST fail open with ZERO exposure!)
    secret_obj = {
        "service": "demo",
        "entries": [{"id": i, "pad": "p" * 40} for i in range(150)]
        + [{"id": 999, "api_key": "SUPER_SECRET_DO_NOT_LEAK_999"}],
    }
    (repo / "artifacts" / "has_secret.json").write_text(json.dumps(secret_obj, indent=2), encoding="utf-8")

    # Sensitive path JSON (10 KB -> MUST fail open!)
    (repo / "config" / "credentials.json").write_text(json.dumps({"items": ["x" * 40] * 250}, indent=2), encoding="utf-8")

    # Large Python file (> 40 KB) with docstrings containing fake `def` lines to test zero-AST low-RAM outline
    big_py = [
        "class OuterService:",
        '    """Docstring with fake code:',
        "    def fake_in_docstring(self):",
        "        pass",
        '    """',
        "    def __init__(self, x: int) -> None:",
        "        self.x = x",
        "",
        "    @property",
        "    def value(self) -> int:",
        "        return self.x",
        "",
        "    async def run_async(self) -> int:",
        "        return self.x",
        "",
    ] + [
        f"    def method_{i:03d}(self, v: int) -> int:\n        # {'padding ' * 16}\n        return v + {i}\n"
        for i in range(280)
    ]
    (repo / "src" / "big_service.py").write_text("\n".join(big_py) + "\n", encoding="utf-8")

    return repo


class TestWave7AReadDedupJsonDigestAndRam(unittest.TestCase):
    def setUp(self) -> None:
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "TQUOTA_ADMIN_URL": "http://127.0.0.1:1",
                "CHIMERA_READ_DEDUP_GUARD": "1",
                "CHIMERA_DATA_BLOB_GUARD": "1",
                "CHIMERA_JSON_DIGEST_GUARD": "1",
                "CHIMERA_XRAY_ANTISPILL": "1",
                "CHIMERA_ANTI_SPILL": "1",
            },
            clear=False,
        )
        self._env_patch.start()
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.repo = _make_wave7a_repo(self.root)
        self.rt = OmegaSpineRuntime(ops_dir=self.root / "ops", ephemeral=True)

    def tearDown(self) -> None:
        self.rt.close()
        self._td.cleanup()
        self._env_patch.stop()

    def _mcp_wire(self, tool_name: str, arguments: dict) -> tuple[dict, str, int]:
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

    def test_01_bidirectional_read_dedup_both_directions_retry_escape_force_and_invalidation(self) -> None:
        eng = self.repo / "src" / "engine.py"
        tiny = self.repo / "src" / "tiny.py"
        cid = "w7a-sess-1"

        # Register single unambiguous session for repo
        self.rt.hooks.handle_event("session_start", {"conversationId": cid, "workspace": str(self.repo)})

        # Direction A: xray file_slice (no explicit conversation_id -> unambiguous binding!) -> native PreToolUse(read_file)
        r_slice = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(self.repo),
                "ops": [{"op": "file_slice", "path": "src/engine.py", "start_line": 1, "end_line": 90}],
            },
        )
        self.assertTrue(r_slice["ok"])
        self.assertFalse(r_slice["results"][0].get("dedup_cached_in_context"))

        # Native PreToolUse(read_file L1..80) is fully subsumed & >= 1,500 B -> DENY on legal wire!
        pre1 = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 80}},
            },
            strict_wire=True,
        )
        self.assertEqual(pre1["decision"], "deny")
        self.assertEqual(set(pre1.keys()), {"decision", "reason"})
        self.assertTrue(set(pre1.keys()).issubset(ANTIGRAVITY_PROTOJSON_FIELDS["pre_tool_use"]))
        self.assertIn("Read-Dedup", pre1["reason"])

        # Exact retry within 30s -> ALLOW (retry escape)!
        pre_retry = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 80}},
            },
            strict_wire=True,
        )
        self.assertEqual(pre_retry, {"decision": "allow"})

        # Direction B: PostToolUse(read_file L1..120) -> xray file_slice returns compact dedup stub!
        self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 120}},
                "output": "".join(eng.read_text(encoding="utf-8").splitlines(keepends=True)[:120]),
                "exitCode": 0,
            },
        )
        r_stub = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(self.repo),
                "ops": [{"op": "file_slice", "path": "src/engine.py", "start_line": 10, "end_line": 100}],
            },
        )
        row_stub = r_stub["results"][0]
        self.assertTrue(row_stub.get("dedup_cached_in_context"))
        self.assertNotIn("content", row_stub)

        # force=true bypasses dedup cost optimization (returns real content)
        r_force = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(self.repo),
                "ops": [{"op": "file_slice", "path": "src/engine.py", "start_line": 10, "end_line": 100, "force": True}],
            },
        )
        self.assertFalse(r_force["results"][0].get("dedup_cached_in_context"))
        self.assertIn("def func_", r_force["results"][0]["content"])

        # force=true NEVER bypasses path confinement authorization!
        r_escape = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(self.repo),
                "ops": [{"op": "file_slice", "path": "../outside.py", "start_line": 1, "end_line": 10, "force": True}],
            },
        )
        self.assertFalse(r_escape["results"][0]["ok"])

        # Rewrite via chimera_atomic_patch immediately invalidates Read-Dedup!
        p_ok = self.rt.mcp.call_tool(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": cid,
                "edits": [{"path": "src/engine.py", "start_line": 3, "new": "    return (x + 0) * 3"}],
            },
        )
        self.assertTrue(p_ok["ok"])
        pre_after_edit = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 80}},
            },
            strict_wire=True,
        )
        self.assertEqual(pre_after_edit, {"decision": "allow"})

        # Small file (< 1,500 B) is NEVER suppressed even if already read!
        self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(tiny)}},
                "output": "2 lines, 26 bytes",
            },
        )
        pre_tiny = self.rt.hooks.handle_event(
            "pre_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(tiny)}},
            },
            strict_wire=True,
        )
        self.assertEqual(pre_tiny, {"decision": "allow"})

        # Kill-switch CHIMERA_READ_DEDUP_GUARD=0 disables dedup completely
        self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 120}},
                "output": "".join(eng.read_text(encoding="utf-8").splitlines(keepends=True)[:120]),
            },
        )
        with mock.patch.dict(os.environ, {"CHIMERA_READ_DEDUP_GUARD": "0"}):
            self.assertFalse(is_read_dedup_guard_enabled())
            pre_ks = self.rt.hooks.handle_event(
                "pre_tool_use",
                {
                    "conversationId": cid,
                    "workspace": str(self.repo),
                    "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 80}},
                },
                strict_wire=True,
            )
            self.assertEqual(pre_ks, {"decision": "allow"})

    def test_02_read_dedup_rejects_partial_misleading_outline_surgical_and_cross_session(self) -> None:
        eng = self.repo / "src" / "engine.py"
        cid_a = "w7a-iso-A"
        cid_b = "w7a-iso-B"
        self.rt.hooks.handle_event("session_start", {"conversationId": cid_a, "workspace": str(self.repo)})

        # 1) outline & surgical_bundle MUST NOT record into Read-Dedup
        self.rt.mcp.call_tool("chimera_xray_batch", {"repo": str(self.repo), "conversation_id": cid_a, "ops": [{"op": "outline", "path": "src/engine.py"}]})
        self.rt.mcp.call_tool("chimera_surgical_bundle", {"repo": str(self.repo), "conversation_id": cid_a, "symbol": "func_000"})
        pre_ol = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid_a, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 90}}},
            strict_wire=True,
        )
        self.assertEqual(pre_ol, {"decision": "allow"})

        # 2) Truncated xray file_slice MUST NOT record into Read-Dedup!
        r_trunc = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {
                "repo": str(self.repo),
                "conversation_id": cid_a,
                "max_bytes": 1200,
                "ops": [{"op": "file_slice", "path": "src/engine.py", "start_line": 1, "end_line": 120}],
            },
        )
        self.assertTrue(r_trunc.get("wire_shaped"))
        pre_tr = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid_a, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 90}}},
            strict_wire=True,
        )
        self.assertEqual(pre_tr, {"decision": "allow"})

        # 3) Misleading / partial / error / spill / ByteOffset PostToolUse MUST NOT record!
        bad_posts = [
            {"output": "The tool's output was truncated -> .system_generated/steps/9/output.txt"},
            {"output": "90 lines, 2800 bytes"},  # no verifiable payload
            {"output": "20 lines, 500 bytes"},  # reported fewer lines than requested 90!
            {"output": "ok", "truncated": True},
            {"output": "ok", "error": "read error"},
            {"output": "ok", "exitCode": 1},
            {"output": "90 lines, 2800 bytes", "_boff": 512},
        ]
        for bp in bad_posts:
            args_d = {"Path": str(eng), "StartLine": 1, "EndLine": 90}
            if "_boff" in bp:
                args_d["ByteOffset"] = bp["_boff"]
            ev = {
                "conversationId": cid_a,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": args_d},
                **{k: v for k, v in bp.items() if k != "_boff"},
            }
            self.rt.hooks.handle_event("post_tool_use", ev)
        pre_bad = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid_a, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 90}}},
            strict_wire=True,
        )
        self.assertEqual(pre_bad, {"decision": "allow"})

        # 4) Valid PostToolUse in Session A MUST NOT suppress Session B!
        self.rt.hooks.handle_event(
            "post_tool_use",
            {
                "conversationId": cid_a,
                "workspace": str(self.repo),
                "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 120}},
                "output": "".join(eng.read_text(encoding="utf-8").splitlines(keepends=True)[:120]),
            },
        )
        pre_b = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid_b, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 90}}},
            strict_wire=True,
        )
        self.assertEqual(pre_b, {"decision": "allow"})

        # 5) Concurrent sessions on SAME repo -> xray_batch WITHOUT conversation_id MUST NOT suppress (ambiguous identity!)
        self.rt.hooks.handle_event("session_start", {"conversationId": cid_b, "workspace": str(self.repo)})
        r_ambig = self.rt.mcp.call_tool(
            "chimera_xray_batch",
            {"repo": str(self.repo), "ops": [{"op": "file_slice", "path": "src/engine.py", "start_line": 1, "end_line": 90}]},
        )
        self.assertFalse(r_ambig["results"][0].get("dedup_cached_in_context"))

        # 6) Missing/default conversationId in PreToolUse -> NO suppression!
        pre_no_cid = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(eng), "StartLine": 1, "EndLine": 90}}},
            strict_wire=True,
        )
        self.assertEqual(pre_no_cid, {"decision": "allow"})

        # 7) Bounded LRU enforcement: <= 32 sessions AND <= 128 tracked files total
        cache = SessionReadDedupCache()
        for s_i in range(40):
            for f_i in range(5):
                cache.record_range(f"sess-{s_i}", f"/repo/f{s_i}_{f_i}.py", 1, 2000, 1, 50)
        st = cache.status()
        self.assertLessEqual(st["active_sessions"], READ_DEDUP_MAX_SESSIONS)
        self.assertLessEqual(st["tracked_files"], READ_DEDUP_MAX_FILES)

    def test_03_json_digest_guard_bounds_probes_retry_security_secrets_and_kill_switches(self) -> None:
        cid = "w7a-json-1"
        small_j = self.repo / "artifacts" / "small.json"
        med_j = self.repo / "artifacts" / "benchmark-result.json"
        huge_j = self.repo / "artifacts" / "huge.json"
        broken_j = self.repo / "artifacts" / "broken.json"
        secret_j = self.repo / "artifacts" / "has_secret.json"
        cred_j = self.repo / "config" / "credentials.json"

        self.assertLessEqual(small_j.stat().st_size, 6_144)
        self.assertGreater(med_j.stat().st_size, 6_144)
        self.assertLessEqual(med_j.stat().st_size, 65_536)
        self.assertGreater(huge_j.stat().st_size, 65_536)

        # 1) <= 6,144 B JSON -> ALLOW
        r_sm = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(small_j)}}},
            strict_wire=True,
        )
        self.assertEqual(r_sm, {"decision": "allow"})

        # 2) > 65,536 B JSON -> Wave 5 Data-Blob Guard fires (NOT JSON Digest!)
        r_huge = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(huge_j)}}},
        )
        self.assertEqual(r_huge["decision"], "deny")
        self.assertTrue(r_huge.get("data_blob_blocked"))
        self.assertFalse(r_huge.get("json_digest_blocked"))

        # 3) Explicit small probe (<= 30 lines AND <= 4,096 B) on medium JSON -> ALLOW!
        r_probe = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(med_j), "StartLine": 1, "EndLine": 20}}},
            strict_wire=True,
        )
        self.assertEqual(r_probe, {"decision": "allow"})

        # 4) Full read of medium JSON -> DENY with deterministic <= 1,200 UTF-8 B digest!
        r_dig = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(med_j)}}},
        )
        self.assertEqual(r_dig["decision"], "deny")
        self.assertTrue(r_dig.get("json_digest_blocked"))
        self.assertLessEqual(r_dig["digest_bytes"], JSON_DIGEST_OUTPUT_MAX_BYTES)
        self.assertIn("81.4", r_dig["reason"])
        self.assertIn("124.2", r_dig["reason"])
        self.assertIn("[array len=180", r_dig["reason"])
        self.assertGreaterEqual(r_dig.get("parse_ms", 0.0), 0.0)

        # Exact retry within 30s -> ALLOW!
        r_dig_retry = self.rt.hooks.handle_event(
            "pre_tool_use",
            {"conversationId": cid, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(med_j)}}},
            strict_wire=True,
        )
        self.assertEqual(r_dig_retry, {"decision": "allow"})

        # 5) Fail open on broken JSON, secret keys inside JSON, sensitive path, and outside-workspace JSON!
        outside_j = self.root / "outside_metrics.json"
        outside_j.write_text(med_j.read_text(encoding="utf-8"), encoding="utf-8")
        for label, target_p in (
            ("invalid JSON", broken_j),
            ("nested secret key", secret_j),
            ("sensitive path", cred_j),
            ("outside workspace", outside_j),
        ):
            res_fo = self.rt.hooks.handle_event(
                "pre_tool_use",
                {"conversationId": cid, "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(target_p)}}},
                strict_wire=True,
            )
            self.assertEqual(res_fo, {"decision": "allow"}, f"Must fail open for {label}: {res_fo}")
            self.assertNotIn("SUPER_SECRET", json.dumps(res_fo))

        # 6) Kill-switches: CHIMERA_JSON_DIGEST_GUARD=0 AND parent CHIMERA_DATA_BLOB_GUARD=0
        for env_k in ("CHIMERA_JSON_DIGEST_GUARD", "CHIMERA_DATA_BLOB_GUARD"):
            with mock.patch.dict(os.environ, {env_k: "0"}):
                self.assertFalse(is_json_digest_guard_enabled())
                r_ks = self.rt.hooks.handle_event(
                    "pre_tool_use",
                    {"conversationId": f"ks-{env_k}", "workspace": str(self.repo), "toolCall": {"name": "read_file", "arguments": {"Path": str(med_j)}}},
                    strict_wire=True,
                )
                self.assertEqual(r_ks, {"decision": "allow"})

    def test_04_auto_verify_7600b_cap_lossless_overflow_skill_line_and_status_counters(self) -> None:
        # 1) chimera_atomic_patch(auto_verify=True) with >20 KB stdout stays strictly <= 7,600 B + overflow_raw_ref!
        (self.repo / "noisy_verify.py").write_text(
            "print('VERBOSE_VERIFY_LINE_MARKER ' + 'x' * 120)\n"
            "for i in range(260):\n"
            "    print(f'step_{i:03d} ' + 'y' * 90)\n",
            encoding="utf-8",
        )
        noisy_cmd = f'"{sys.executable}" noisy_verify.py'
        res_av, _, wire_len = self._mcp_wire(
            "chimera_atomic_patch",
            {
                "repo": str(self.repo),
                "conversation_id": "w7a-av",
                "edits": [{"path": "src/tiny.py", "start_line": 2, "new": "    return 2"}],
                "auto_verify": True,
                "verify_cmd": noisy_cmd,
            },
        )
        self.assertTrue(res_av["ok"])
        self.assertTrue(res_av["auto_verified"])
        self.assertTrue(res_av["verify_ok"])
        self.assertLessEqual(wire_len, 7_600)
        self.assertTrue(res_av.get("wire_shaped"))
        ref_id = str(res_av.get("overflow_raw_ref") or "")
        self.assertTrue(ref_id)
        mn = self.rt.hooks._get_mnemosyne()
        recalled = ""
        if mn is not None:
            sl = mn.raw.get_raw_slice(ref_id, start_line=1, max_lines=40)
            if isinstance(sl, dict) and sl.get("ok"):
                recalled = str(sl.get("text") or sl.get("content") or sl.get("slice") or "")
        if not recalled:
            recalled = get_xray_overflow_raw(ref_id) or ""
        self.assertIn("VERBOSE_VERIFY_LINE_MARKER", recalled)

        # 2) All 5 Wave 7A counters surfaced in OmegaSpineRuntime.status() (/v1/omega/status)
        st = self.rt.status()
        w7 = st["wave7a_guards"]
        for key in (
            "read_dedup_blocks",
            "read_dedup_xray_stubs",
            "read_dedup_est_billed_saved",
            "json_digest_blocks",
            "json_digest_est_billed_saved",
        ):
            self.assertIn(key, w7)
            self.assertIn(key, st)
        self.assertTrue(w7["counters_are_estimates"])

        # 3) Concise <= 140 B SKILL.md line check
        skill_p = Path(__file__).resolve().parents[1] / "plugins" / "chimera-cortex" / "skills" / "chimera-omega-spine" / "SKILL.md"
        if skill_p.is_file():
            skill_lines = skill_p.read_text(encoding="utf-8").splitlines()
            batch_lines = [ln for ln in skill_lines if "auto_verify=true" in ln]
            self.assertEqual(len(batch_lines), 1)
            self.assertLessEqual(len(batch_lines[0].encode("utf-8")), 140)

    def test_05_large_python_low_ram_outline_parity_and_bounded_caches(self) -> None:
        big_p = self.repo / "src" / "big_service.py"
        self.assertGreater(big_p.stat().st_size, 32_768)
        ol = cx.outline_file(big_p)
        self.assertTrue(ol["ok"])
        by_name = {s["name"]: s for s in ol["symbols"]}
        self.assertEqual(by_name["OuterService"]["kind"], "class")
        self.assertEqual(by_name["__init__"]["kind"], "constructor")
        self.assertEqual(by_name["__init__"]["container"], "OuterService")
        self.assertEqual(by_name["value"]["kind"], "property")
        self.assertEqual(by_name["run_async"]["kind"], "method")
        self.assertIn("method_279", by_name)
        self.assertNotIn("fake_in_docstring", by_name)

        # Confirm bounded retention caps
        self.assertEqual(cx._REPO_CACHE_MAX, 1)
        self.assertLessEqual(cx._OUTLINE_CACHE_MAX, 96)
        self.assertLessEqual(cx._OUTLINE_TEXT_BUDGET, 2 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
