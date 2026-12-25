from __future__ import annotations

import json
from pathlib import Path
import shutil

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.codex_overdrive import (
    CodexOverdriveEngine,
    parse_codex_v8_exec_payload,
    simulate_http2_wire_stalls,
)
from chimera_tp.omega_spine.hook_router import HookRouter
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


def test_custom_batch_hint_requires_five_confirmed_reads_of_one_session(tmp_path, monkeypatch):
    engine = CodexOverdriveEngine(codex_sessions_dir=tmp_path, pareto_turn_limit=200)
    monkeypatch.setenv("CHIMERA_NANO_OUTPUT", "1")

    def read(sid="example", response=None, cmd="git status", tool="exec"):
        result = engine.evaluate_post_tool({
            "session_id": sid, "tool_name": tool, "cwd": str(tmp_path),
            "tool_input": {"code": 'await tools.exec_command({ cmd: "' + cmd + '" })'},
            "tool_response": {"exit_code": 0} if response is None else response,
        })
        return "chimera_xray_batch" in result["additionalContext"]

    assert not any(read() for _ in range(4))
    assert not read("other")
    assert read(response="Process exited with code 0\nOutput:\nok")
    assert not read()
    for params in [{"cmd": "git status; git diff"}, {"cmd": "pytest"}, {"response": {"exit_code": 1}},
                   {"response": {"session_id": 2, "exit_code": 0}}, {"tool": "shell"},
                   {"response": "still pending"}]:
        assert not read(**params)
        assert not any(read() for _ in range(4))
    assert not any(read("codex") for _ in range(7))
    monkeypatch.setenv("CHIMERA_NANO_OUTPUT", "0")
    assert not read()


def test_ripgrep_live_in_path_and_v8_exec_parser() -> None:
    assert shutil.which("rg") is not None, "rg.exe must resolve directly in live PATH"

    v8_script = """
const root="E:/DEV/webSK";
const vals = await Promise.allSettled([
  tools.exec_command({cmd:`Get-Content -Encoding utf8 -LiteralPath web/public/sw.js | Select-Object -Skip 66 -First 55`, max_output_tokens: 130}),
  tools.apply_patch(`*** Begin Patch
*** Update File: E:/DEV/webSK/web/src/main.ts
@@
-oldLine();
+newLine();
*** End Patch`)
]);
"""
    parsed = parse_codex_v8_exec_payload("exec", v8_script)
    assert parsed["is_v8_exec"] is True
    assert len(parsed["commands"]) == 1
    assert parsed["slice_reads"] == [{"path": "web/public/sw.js", "skip": 66, "first": 55}]
    assert parsed["low_token_caps"] == [130]
    assert parsed["patched_files"] == ["E:/DEV/webSK/web/src/main.ts"]
    assert parsed["patch_changed_lines"] == 2


def test_v8_exec_oauth_airgap_duplicate_slice_and_pareto_guillotine(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CHIMERA_HOME", str(tmp_path))
    ws = tmp_path / "repo"
    ws.mkdir()
    sample_file = ws / "viewer.ts"
    sample_file.write_text("\n".join(f"line_{i}" for i in range(100)), encoding="utf-8")

    # Simulate bloated >100 MB Codex rollout check using a lower threshold (0.001 MB)
    sess_dir = tmp_path / "codex_sessions"
    sess_dir.mkdir()
    fake_rollout = sess_dir / "rollout-sid-corpse-test.jsonl"
    fake_rollout.write_text("x" * 4096, encoding="utf-8")

    eng = CodexOverdriveEngine(
        pareto_cycle_limit=2,
        pareto_turn_limit=8,
        corpse_rollout_mb=0.001,
        codex_sessions_dir=sess_dir,
    )

    # 1. OAuth Air-Gap Diode blocks `agy -p` hidden inside V8 `exec`!
    oauth_res = eng.evaluate_pre_tool(
        {
            "session_id": "sid-corpse-test",
            "cwd": str(ws),
            "tool_name": "exec",
            "tool_input": 'await tools.exec_command({cmd: "agy -p \\"summarize repo\\""})',
        }
    )
    assert oauth_res["decision"] == "deny"
    assert "OAUTH AIR-GAP" in oauth_res["reason"]

    # 2. First single-slice read allowed -> cached -> second identical read short-circuited in <1ms!
    slice_cmd = 'await tools.exec_command({cmd: `Get-Content -Encoding utf8 -LiteralPath viewer.ts | Select-Object -Skip 10 -First 20`})'
    pre1 = eng.evaluate_pre_tool(
        {"session_id": "sid-corpse-test", "cwd": str(ws), "tool_name": "exec", "tool_input": slice_cmd}
    )
    assert pre1["decision"] == "allow"
    post1 = eng.evaluate_post_tool(
        {
            "session_id": "sid-corpse-test",
            "cwd": str(ws),
            "tool_name": "exec",
            "tool_input": slice_cmd,
            "tool_response": "line_11\nline_12\nline_13",
        }
    )
    # First check also detected corpse rollout -> staged Auto-Phoenix SoulCrystal!
    assert "CHIMERA AUTO-PHOENIX" in post1["additionalContext"]

    pre2 = eng.evaluate_pre_tool(
        {"session_id": "sid-corpse-test", "cwd": str(ws), "tool_name": "exec", "tool_input": slice_cmd}
    )
    assert pre2["decision"] == "deny"
    assert pre2["short_circuited"] is True
    assert "ZERO-REREAD RAM CACHE" in pre2["reason"]

    # 3. Pareto Convergence Guillotine fires after repeated micro-patches + build/audit cycles!
    saw_pareto = False
    for i in range(4):
        eng.evaluate_post_tool(
            {
                "session_id": "sid-corpse-test",
                "cwd": str(ws),
                "tool_name": "exec",
                "tool_input": f'tools.apply_patch(`*** Update File: viewer.ts\n-a{i}\n+b{i}`)',
                "tool_response": "ok",
            }
        )
    for _ in range(2):
        res_b = eng.evaluate_post_tool(
            {
                "session_id": "sid-corpse-test",
                "cwd": str(ws),
                "tool_name": "exec",
                "tool_input": 'tools.exec_command({cmd: `npm.cmd run build && python audit_gesture_link.py`})',
                "tool_response": "done",
            }
        )
        if "PARETO CONVERGENCE GATE" in res_b["additionalContext"]:
            saw_pareto = True
    assert saw_pareto is True


def test_wire_twin_and_hook_router_codex_exec_integration(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CHIMERA_HOME", str(tmp_path))
    # Compare 16 single-frame 28KB fetches vs 4 bundled 4-pose 52KB gesture sheets on 1.6 Mb/s 30fps scrub!
    unbundled = simulate_http2_wire_stalls(
        [{"id": f"frame_{i}", "bytes": 28_000, "poses_covered": 1} for i in range(16)],
        bandwidth_mbps=1.6,
        rtt_ms=150.0,
        cpu_slowdown=4.0,
        frame_interval_ms=33.3,
        max_concurrent_streams=4,
    )
    bundled = simulate_http2_wire_stalls(
        [{"id": f"sheet_{i}", "bytes": 52_000, "poses_covered": 4} for i in range(4)],
        bandwidth_mbps=1.6,
        rtt_ms=150.0,
        cpu_slowdown=4.0,
        frame_interval_ms=33.3,
        max_concurrent_streams=4,
    )
    assert unbundled["ok"] is True and bundled["ok"] is True
    assert unbundled["elapsed_ms"] < 15.0 and bundled["elapsed_ms"] < 15.0
    assert unbundled["max_pose_stall_ms"] > 500.0
    assert bundled["max_pose_stall_ms"] < unbundled["max_pose_stall_ms"]

    # Verify HookRouter routes `codex_pre_tool_use` & `codex_post_tool_use` for tool_name="exec"
    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        router = HookRouter(cortex=aka)
        deny_hook = router.handle_event(
            "codex_pre_tool_use",
            {
                "session_id": "codex-router-1",
                "cwd": str(tmp_path),
                "tool_name": "exec",
                "tool_input": 'await tools.exec_command({cmd: "agy acp"})',
            },
        )
        assert deny_hook["hookSpecificOutput"]["permissionDecision"] == "deny"

        post_hook = router.handle_event(
            "codex_post_tool_use",
            {
                "session_id": "codex-router-1",
                "cwd": str(tmp_path),
                "tool_name": "exec",
                "tool_input": 'await tools.exec_command({cmd: "Get-Content a.ts", max_output_tokens: 120})',
                "tool_response": "Warning: truncated output (original token count: 3176)",
            },
        )
        assert "hookSpecificOutput" in post_hook
        assert "ripgrep 16" in post_hook["hookSpecificOutput"]["additionalContext"]

        # Verify exact 6 MCP Super-Tools invariant + wire_twin action
        mcp = StreamableMcpServer(cortex=aka)
        st_code, tools_res, _ = mcp.handle_post(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
        )
        assert st_code == 200
        assert len(tools_res["result"]["tools"]) == 6
    finally:
        aka.close()
