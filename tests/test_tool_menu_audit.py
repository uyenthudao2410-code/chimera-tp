"""Unit tests for scripts/tool_menu_audit.py (Wave 2 Vercel d0 Tool-Menu Audit)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import tool_menu_audit as tma


def test_tool_menu_audit_discovers_mcps_duplicates_and_never_leaks_secrets(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)

    # Plant realistic MCP configs WITH synthetic secrets in env/headers — MUST NEVER appear in output!
    (home / ".gemini" / "config" / "mcp_config.json").write_text(
        json.dumps({
            "mcpServers": {
                "chimera": {"url": "http://127.0.0.1:9780/mcp", "headers": {"Authorization": "Bearer SECRET_BEARER_TOKEN_1234567890"}},
                "notebooklm": {"command": "npx", "env": {"API_KEY": "sk-SUPERSECRETKEY1234567890abcdef"}},
                "stitch": {"url": "https://example.invalid/mcp"},
            }
        }),
        encoding="utf-8",
    )
    (home / ".gemini" / "antigravity" / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"chimera": {"url": "http://127.0.0.1:9780/mcp"}}}),
        encoding="utf-8",
    )
    (home / ".codex" / "config.toml").write_text(
        '[mcp_servers.chimera]\nurl = "http://127.0.0.1:9780/mcp"\n'
        '[mcp_servers.node_repl]\ncommand = "node"\n[mcp_servers.node_repl.env]\nTOKEN = "ghp_secretTokenValue1234567890abcd"\n',
        encoding="utf-8",
    )

    # Create 4 skill roots with overlapping skills
    for root_rel, skills in (
        (".gemini/antigravity/skills", ["lam", "bys", "cloudflare"]),
        (".gemini/skills", ["cloudflare", "design"]),
        (".agents/skills", ["lam", "bys", "flight-deck"]),
        (".codex/skills", ["lam", "review-agent"]),
    ):
        for s in skills:
            sdir = home / root_rel / s
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "SKILL.md").write_text(f"---\nname: {s}\ndescription: Test skill {s}\n---\nBody\n", encoding="utf-8")

    # Create fake autophagy report
    auto_rep = tmp_path / "autophagy_immune_report.json"
    auto_rep.write_text(
        json.dumps({
            "schema_version": "1.0.0",
            "generated_at_utc": "2026-12-18T12:00:00+00:00",
            "cartridges": {
                "summary": {"total": 20, "ACTIVE_VERIFIED": 3, "LOW_TRAFFIC": 5, "UNOBSERVED": 12},
                "unobserved_cartridges": [f"c{i}" for i in range(12)],
            },
        }),
        encoding="utf-8",
    )

    # Create global rules
    (home / ".gemini" / "GEMINI.md").write_text("# Global Rules\n" + "rule line\n" * 60, encoding="utf-8")

    report = tma.run_tool_menu_audit(home_dir=home, autophagy_report_path=auto_rep, live_chimera=False)
    serialized = json.dumps(report)

    # Zero secret leaks!
    assert "SECRET_BEARER_TOKEN_1234567890" not in serialized
    assert "sk-SUPERSECRETKEY" not in serialized
    assert "ghp_secretTokenValue" not in serialized

    # MCP discovery & duplicate binding detection
    assert report["mcp_audit"]["unique_mcp_servers"] == 4
    assert "chimera" in report["mcp_audit"]["duplicate_config_bindings"]
    assert report["mcp_audit"]["total_exposed_tools"] > 20

    # Skill deduplication across 4 roots (`lam` x3, `bys` x2, `cloudflare` x2 -> 3 dup names, 4 redundant copies)
    sa = report["skill_audit"]
    assert sa["primary_root_count"] == 4
    assert sa["primary_duplicate_skill_names"] == 3
    assert sa["primary_redundant_copies"] == 4
    assert set(sa["primary_duplicates"].keys()) == {"lam", "bys", "cloudflare"}

    # 3 curated Vercel d0 profiles must achieve measurable tool & token reduction
    profiles = report["vercel_d0_profiles"]["profiles"]
    assert set(profiles.keys()) == {"coding-minimal", "research-council", "media-colab"}
    for pname, pdata in profiles.items():
        assert pdata["tool_reduction_pct"] > 0, f"{pname} should prune tools"
        assert pdata["token_savings_pct"] > 0, f"{pname} should reduce per-turn tokens"
    assert profiles["coding-minimal"]["active_tool_count"] == 6
    assert profiles["coding-minimal"]["tool_reduction_pct"] >= 70.0
