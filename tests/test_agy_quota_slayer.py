"""Verification tests for CHIMERA S8: Antigravity Quota-Slayer Engine."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s8_transcript_quota_sentinel_tiers_and_auto_phoenix(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.agy_quota_slayer import TranscriptQuotaSentinel

    brain = tmp_path / "brain"
    s = TranscriptQuotaSentinel(brain_root=brain, amber_kb=10.0, red_kb=20.0)

    # GREEN (<10 KB)
    c1 = brain / "cid_green" / ".system_generated" / "logs"
    c1.mkdir(parents=True)
    (c1 / "transcript.jsonl").write_bytes(b"x" * 2048)
    r1 = s.check_session("cid_green", repo=str(tmp_path), auto_crystallize=False)
    assert r1["posture"] == "GREEN" and r1["recommended_max_chars"] == 2400

    # AMBER (10-20 KB)
    c2 = brain / "cid_amber" / ".system_generated" / "logs"
    c2.mkdir(parents=True)
    (c2 / "transcript.jsonl").write_bytes(b"x" * 14000)
    r2 = s.check_session("cid_amber", repo=str(tmp_path), auto_crystallize=False)
    assert r2["posture"] == "AMBER" and r2["recommended_max_chars"] == 1200

    # RED (>=20 KB) -> clamps to 700B + triggers Auto-Phoenix ONCE
    c3 = brain / "cid_red" / ".system_generated" / "logs"
    c3.mkdir(parents=True)
    (c3 / "transcript.jsonl").write_bytes(b"x" * 25000)
    r3 = s.check_session("cid_red", repo=str(tmp_path), auto_crystallize=True)
    assert r3["posture"] == "RED" and r3["recommended_max_chars"] == 700
    assert r3["phoenix_triggered"] is True
    r3_again = s.check_session("cid_red", repo=str(tmp_path), auto_crystallize=True)
    assert r3_again["phoenix_triggered"] is False  # fires at most once per cid!


def test_s8_static_tax_audit_and_mcp_6tool_invariant(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.agy_quota_slayer import audit_antigravity_static_tax
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    # Verify static tax detector flags compressionThreshold=0.17 and passes >=0.5
    fake_home = tmp_path / "home"
    (fake_home / ".gemini").mkdir(parents=True)
    (fake_home / ".gemini" / "settings.json").write_text(json.dumps({"model": {"compressionThreshold": 0.17}}), encoding="utf-8")
    bad = audit_antigravity_static_tax(fake_home)
    assert bad["kv_cache_safe"] is False

    (fake_home / ".gemini" / "settings.json").write_text(json.dumps({"model": {"compressionThreshold": 0.65}}), encoding="utf-8")
    good = audit_antigravity_static_tax(fake_home)
    assert good["kv_cache_safe"] is True

    # Verify MCP stays strictly at 6 Super-Tools and supports quota_slayer_status
    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        mcp = StreamableMcpServer(cortex=aka)
        code, tools_res, _ = mcp.handle_post(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode())
        assert code == 200 and len(tools_res["result"]["tools"]) == 6
        st = mcp.call_tool("chimera_hive_cortex", {"action": "quota_slayer_status"})
        assert st["ok"] is True and "static_tax_audit" in st
    finally:
        aka.close()


def test_s8_http_routes_and_zero_vision_distiller(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.omega_spine.agy_quota_slayer import distill_url_zero_vision

    cfg = OpsConfig(
        role="server", node_name="s8-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[str(tmp_path)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        st = json.loads(op.open(f"{base}/v1/agy/quota-slayer", timeout=5).read())
        assert st["ok"] is True and "active_sessions" in st

        # Distill local daemon endpoint cleanly (0 vision tokens)
        dist = distill_url_zero_vision(f"{base}/.well-known/chimera.json", max_chars=500)
        assert dist["ok"] is True and dist["vision_tokens_used"] == 0 and dist["distilled_chars"] > 10
    finally:
        d.close()
