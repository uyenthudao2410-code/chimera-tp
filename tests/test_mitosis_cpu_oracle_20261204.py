"""Tests for CHIMERA-MITOSIS v4.2 upgrades: CPU-Oracle, Runtime Shape Capsule, SVG Gate, and 64K Guard."""

from __future__ import annotations

from pathlib import Path

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.cpu_oracle import (
    build_micro_slice_diagnostic,
    compact_runtime_shape,
    inspect_svg_geometry_contract,
    parse_failure_locations,
)
from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine


def test_cpu_oracle_micro_slice_and_stack_parsing(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    app = src / "app.mjs"
    app.write_text("\n".join(f"const line_{i} = {i};" for i in range(1, 51)) + "\n", encoding="utf-8")

    err = f"TypeError: boom\n    at extractBridgeTopology (file:///{app.as_posix()}:25:12)\n"
    locs = parse_failure_locations(err, tmp_path)
    assert locs == [("src/app.mjs", 25)]

    diag = build_micro_slice_diagnostic(tmp_path, stderr=err, radius=4)
    assert diag["ok"] is True
    assert diag["slice_count"] == 1
    sl = diag["slices"][0]
    assert sl["rel_path"] == "src/app.mjs"
    assert sl["start_line"] == 21
    assert sl["end_line"] == 29
    assert "25: const line_25 = 25;" in sl["snippet"]


def test_svg_geometry_contract_catches_collapsed_lines_and_passes_valid(tmp_path: Path) -> None:
    bad = tmp_path / "collapsed.html"
    bad.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><line x1="10" y1="20" x2="10" y2="20"/></svg>',
        encoding="utf-8",
    )
    res_bad = inspect_svg_geometry_contract(bad, min_line_length_px=10.0, min_visible_lines=1)
    assert res_bad["ok"] is False
    assert res_bad["has_collapsed_lines"] is True

    good = tmp_path / "valid.html"
    good.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><line x1="0" y1="0" x2="120" y2="30"/></svg>',
        encoding="utf-8",
    )
    res_good = inspect_svg_geometry_contract(good, min_line_length_px=10.0, min_visible_lines=1)
    assert res_good["ok"] is True
    assert res_good["visible_lines"] == 1


def test_akashic_capsule_runtime_shape_stays_bounded(tmp_path: Path) -> None:
    db = tmp_path / "akashic.db"
    cortex = AkashicCortex(db_path=db)
    try:
        shape = compact_runtime_shape({"id": 0, "a": 0, "b": 1, "group": "deck"})
        assert '"a":0' in shape and '"b":1' in shape
        rec = cortex.put_symbol_capsule(
            str(tmp_path),
            "src/problem-data.mjs",
            "abc123",
            "PROBLEM_CARD",
            "Frozen 16m tied-arch bridge card",
            ["35 members", "16 nodes"],
            line_range="1-80",
            author="test",
            runtime_shape=shape,
        )
        assert rec["ok"] is True
        assert rec["byte_size"] < 1024
        assert any(inv.startswith("runtime_shape:") for inv in rec["invariants"])
    finally:
        cortex.close()


def test_quota_shield_records_64k_continuation_and_exposes_economics() -> None:
    qs = QuotaShieldEngine()
    clean = qs.record_stream_continuation(output_tokens=64476, stream_calls=1, turns=1)
    assert clean["cliff_crossed"] is False
    assert clean["hidden_continuations"] == 0

    cliff = qs.record_stream_continuation(output_tokens=65881, stream_calls=2, turns=1)
    assert cliff["cliff_crossed"] is True
    assert cliff["hidden_continuations"] == 1
    assert cliff["estimated_reingest_tokens"] == 65536

    st = qs.status()
    econ = st["pure_gemini_economics"]
    assert econ["uncached"] == 1.0
    assert econ["output"] == 1.0
    assert econ["cached"] == 0.1
    assert econ["ultra_short_to_weekly_ratio"] == 4.0
    assert econ["stream_64k_continuations"] == 1
    assert econ["default_ultra_model"] == "gemini-4-neon-xhigh"


def test_mcp_hive_cortex_stream_continuation_action_updates_quota_shield(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    mcp = StreamableMcpServer()
    res = mcp._tool_hive_cortex(
        {
            "repo": str(tmp_path),
            "action": "stream_continuation",
            "output_tokens": 66100,
            "stream_calls": 2,
            "turns": 1,
        }
    )
    assert res["ok"] is True
    assert res["cliff_crossed"] is True
    assert res["hidden_continuations"] == 1
    assert res["pure_gemini_economics"]["stream_64k_continuations"] >= 1
    assert res["pure_gemini_economics"]["stream_64k_reingest_tokens_est"] >= 65536


def test_mcp_schemas_expose_mitosis_parameters_and_keep_6_tools() -> None:
    from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS

    assert len(EAGER_SUPER_TOOLS) == 6
    hive = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_hive_cortex")
    hive_props = hive["inputSchema"]["properties"]
    assert "stream_continuation" in hive_props["action"]["enum"]
    for key in ("runtime_shape", "output_tokens", "stream_calls", "turns"):
        assert key in hive_props

    verify = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_commit_verify")
    assert "strict_svg_gate" in verify["inputSchema"]["properties"]


def test_svg_geometry_contract_partial_collapse_https_xmlns_and_commit_verify_gate(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    https_good = tmp_path / "valid_https.svg"
    https_good.write_text(
        '<svg xmlns="https://www.w3.org/2000/svg">'
        '<line x1="0" y1="0" x2="100" y2="0"/>'
        '<line x1="10" y1="10" x2="10" y2="10"/>'
        '<line x1="0" y1="20" x2="100" y2="20"/>'
        '<line x1="0" y1="40" x2="100" y2="40"/>'
        '<line x1="0" y1="60" x2="100" y2="60"/>'
        "</svg>",
        encoding="utf-8",
    )
    res_https = inspect_svg_geometry_contract(https_good)
    assert res_https["ok"] is True
    assert res_https["external_urls"] == []
    assert res_https["has_collapsed_lines"] is False

    partial_bad = tmp_path / "partial_collapsed.svg"
    partial_bad.write_text(
        '<svg xmlns="https://www.w3.org/2000/svg">'
        '<line x1="0" y1="0" x2="100" y2="0"/>'
        '<line x1="10" y1="10" x2="10" y2="10"/>'
        '<line x1="20" y1="20" x2="20" y2="20"/>'
        '<line x1="30" y1="30" x2="30" y2="30"/>'
        "</svg>",
        encoding="utf-8",
    )
    res_partial = inspect_svg_geometry_contract(partial_bad)
    assert res_partial["ok"] is False
    assert res_partial["has_collapsed_lines"] is True

    dyn_html = tmp_path / "dynamic.html"
    dyn_html.write_text('<svg id="s"></svg><script>document.getElementById("s")</script>', encoding="utf-8")
    res_dyn = inspect_svg_geometry_contract(dyn_html)
    assert res_dyn["ok"] is True
    assert res_dyn["dynamic_svg_suspected"] is True

    mcp = StreamableMcpServer()
    gate_fail = mcp._tool_commit_verify(
        {"repo": str(tmp_path), "changed_files": ["partial_collapsed.svg"], "force": True}
    )
    assert gate_fail["ok"] is False
    assert gate_fail.get("svg_geometry_gate_failed") is True
    assert "partial_collapsed.svg" in str(gate_fail.get("stderr") or "")


def test_turn_transaction_forwards_runtime_shape_to_akashic_capsule(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    target = tmp_path / "demo.py"
    target.write_text("X = 1\n", encoding="utf-8")
    cortex = AkashicCortex(db_path=tmp_path / "akashic.db")
    try:
        mcp = StreamableMcpServer(cortex=cortex)
        res = mcp._tool_hive_cortex(
            {
                "repo": str(tmp_path),
                "action": "turn_transaction",
                "edits": [{"path": "demo.py", "old": "X = 1", "new": "X = 2"}],
                "capsule": {
                    "rel_path": "demo.py",
                    "symbol": "X",
                    "summary": "Updated X",
                    "invariants": ["integer constant"],
                    "runtime_shape": {"X": 2, "kind": "int"},
                },
            }
        )
        assert res["ok"] is True
        invs = (res.get("capsule") or {}).get("invariants") or []
        assert any(inv.startswith("runtime_shape:") and '"X":2' in inv for inv in invs)
    finally:
        cortex.close()
