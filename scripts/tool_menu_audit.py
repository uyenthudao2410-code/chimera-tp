"""Vercel d0 Tool-Menu & Context Bloat Audit (Read-Only, Zero Secret Leakage).

Inspects local MCP configs, 4+ skill roots, global instruction files, and live CHIMERA
autophagy_immune_report.json to quantify per-turn schema/skill/rule token overhead and
synthesize 3 curated Vercel d0-style profiles (`coding-minimal`, `research-council`, `media-colab`).
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tomllib
from typing import Any
import urllib.error
import urllib.request

DEFAULT_OUT_PATH = Path(
    r"C:\Users\Admin\.gemini\antigravity\brain\620935b3-d5a3-475e-8878-5fe70a074043\scratch\tool_menu_audit.json"
)
DEFAULT_AUTOPHAGY_REPORT = Path.home() / ".chimera" / "autophagy_immune_report.json"
DEFAULT_OMEGA_STATUS_URL = "http://127.0.0.1:9780/v1/omega/status"

# Transparent per-tool schema token estimate (name + description + JSON Schema parameters)
AVG_TOKENS_PER_MCP_TOOL = 190
AVG_TOKENS_PER_SKILL_ENTRY = 48

# Known remote/external MCP server tool catalog estimates when server source is remote/binary
# (always tagged with `tool_count_basis = "estimated_remote_catalog"` for honesty).
REMOTE_MCP_TOOL_ESTIMATES: dict[str, int] = {
    "notebooklm": 14,
    "stitch": 12,
    "cloudflare": 22,
    "node_repl": 4,
    "chrome-devtools-plugin": 26,
    "gdrive": 10,
    "gmail": 12,
}

# Patterns that must NEVER appear in emitted audit reports (defense-in-depth secret scrubber)
_SECRET_VALUE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[0-9A-Za-z]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})",
    re.IGNORECASE,
)


def _est_tokens(text_bytes: int) -> int:
    return int(math.ceil(max(0, text_bytes) / 4.0))


def _safe_text_preview_no_secrets(raw: str, max_chars: int = 120) -> str:
    cleaned = _SECRET_VALUE_RE.sub("<REDACTED>", str(raw or ""))
    return " ".join(cleaned.split())[:max_chars]


def _extract_local_mcp_tool_names(plugin_dir: Path) -> list[str]:
    """Parse tool names from local plugin MCP server files (read-only, zero execution)."""
    names: set[str] = set()
    for path in sorted(plugin_dir.rglob("*.mjs")) + sorted(plugin_dir.rglob("*.js")) + sorted(plugin_dir.rglob("*.py")):
        if "node_modules" in path.parts or "__pycache__" in path.parts or "test" in path.parts:
            continue
        if not any(k in path.name.lower() for k in ("mcp", "server")):
            continue
        try:
            txt = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Match MCP JS tool declarations `{ name: 'tool_name', description: ... }` or Python `@mcp.tool() def ...`
        for m in re.finditer(r'name\s*:\s*["\']([a-zA-Z0-9_.-]{3,64})["\']', txt):
            cand = m.group(1)
            if not cand.startswith(("http", "node", "tquota-cockpit", "colab-studio")):
                names.add(cand)
        for m in re.finditer(r"@\w+\.tool\([^)]*\)\s*(?:async\s+)?def\s+([a-zA-Z0-9_]{2,64})", txt):
            names.add(m.group(1))
    return sorted(names)


def _fetch_live_chimera_mcp_tools(omega_url: str = DEFAULT_OMEGA_STATUS_URL, timeout: float = 2.0) -> list[str] | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(omega_url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read(128 * 1024).decode("utf-8", errors="replace"))
        tools = data.get("omega_spine", {}).get("mcp", {}).get("tool_names")
        if isinstance(tools, list) and all(isinstance(t, str) for t in tools):
            return sorted(tools)
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return None


def audit_mcp_configs(
    *,
    home_dir: Path | None = None,
    live_chimera_tools: list[str] | None = None,
) -> dict[str, Any]:
    """Read-only inventory of MCP servers across Gemini, Antigravity, Plugins, and Codex configs.
    NEVER reads or emits env vars, auth headers, tokens, or secret CLI arguments.
    """
    home = home_dir or Path.home()
    config_sources: list[dict[str, Any]] = []
    discovered_servers: dict[str, dict[str, Any]] = {}

    def register_server(
        server_name: str,
        *,
        source_file: Path,
        transport: str,
        plugin_dir: Path | None = None,
        category: str = "other",
    ) -> None:
        key = server_name.strip().lower()
        if not key:
            return
        entry = discovered_servers.get(key)
        if entry is None:
            tool_names: list[str] = []
            basis = "estimated_remote_catalog"
            tool_count = REMOTE_MCP_TOOL_ESTIMATES.get(key, 6)

            if key == "chimera":
                if live_chimera_tools:
                    tool_names = list(live_chimera_tools)
                    tool_count = len(tool_names)
                    basis = "live_measured"
                else:
                    tool_names = [
                        "chimera_bootstrap", "chimera_xray_batch", "chimera_surgical_bundle",
                        "chimera_atomic_patch", "chimera_commit_verify", "chimera_hive_cortex",
                    ]
                    tool_count = len(tool_names)
                    basis = "known_local_contract"
            elif plugin_dir is not None:
                local_tools = _extract_local_mcp_tool_names(plugin_dir)
                if local_tools:
                    tool_names = local_tools
                    tool_count = len(local_tools)
                    basis = "local_source_parsed"

            entry = {
                "server_id": key,
                "display_name": server_name,
                "transport": transport,
                "category": category,
                "sources": [],
                "tool_count": tool_count,
                "tool_count_basis": basis,
                "tool_names_sample": tool_names[:24],
                "est_schema_tokens": tool_count * AVG_TOKENS_PER_MCP_TOOL,
            }
            discovered_servers[key] = entry
        src_str = str(source_file)
        if src_str not in entry["sources"]:
            entry["sources"].append(src_str)

    # 1. Global JSON MCP configs
    for json_path in (
        home / ".gemini" / "config" / "mcp_config.json",
        home / ".gemini" / "antigravity" / "mcp_config.json",
    ):
        rec: dict[str, Any] = {"path": str(json_path), "exists": json_path.is_file(), "servers": [], "error": None}
        if json_path.is_file():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
                srvs = data.get("mcpServers") or data.get("mcp_servers") or {}
                if isinstance(srvs, dict):
                    for sname, sconf in sorted(srvs.items()):
                        if not isinstance(sconf, dict):
                            continue
                        transport = "http" if (sconf.get("url") or sconf.get("serverUrl")) else "stdio"
                        cat = "coding" if sname.lower() == "chimera" else ("research" if sname.lower() == "notebooklm" else "design_media")
                        register_server(sname, source_file=json_path, transport=transport, category=cat)
                        rec["servers"].append(sname)
            except (OSError, ValueError) as exc:
                rec["error"] = f"{type(exc).__name__}: {exc}"
        config_sources.append(rec)

    # 2. Plugin MCP configs
    plugins_dir = home / ".gemini" / "config" / "plugins"
    if plugins_dir.is_dir():
        for pcfg in sorted(plugins_dir.glob("*/mcp_config.json")):
            pdir = pcfg.parent
            rec = {"path": str(pcfg), "exists": True, "plugin": pdir.name, "servers": [], "error": None}
            try:
                data = json.loads(pcfg.read_text(encoding="utf-8", errors="replace"))
                srvs = data.get("mcpServers") or {}
                if isinstance(srvs, dict):
                    for sname, sconf in sorted(srvs.items()):
                        if not isinstance(sconf, dict):
                            continue
                        transport = "http" if (sconf.get("url") or sconf.get("serverUrl")) else "stdio"
                        canonical_name = f"{pdir.name}:{sname}" if sname.lower() in ("monitor", "cockpit") else sname
                        cat = (
                            "media_colab" if "colab" in pdir.name.lower()
                            else ("coding" if pdir.name.lower() in ("chimera-cortex", "tquota-cockpit") else "cloud_infra")
                        )
                        register_server(canonical_name, source_file=pcfg, transport=transport, plugin_dir=pdir, category=cat)
                        rec["servers"].append(canonical_name)
            except (OSError, ValueError) as exc:
                rec["error"] = f"{type(exc).__name__}: {exc}"
            config_sources.append(rec)

    # 3. Codex config.toml [mcp_servers.*] (keys only, NEVER reads env/headers!)
    codex_toml = home / ".codex" / "config.toml"
    codex_rec: dict[str, Any] = {"path": str(codex_toml), "exists": codex_toml.is_file(), "servers": [], "error": None}
    if codex_toml.is_file():
        try:
            parsed = tomllib.loads(codex_toml.read_text(encoding="utf-8", errors="replace"))
            srvs = parsed.get("mcp_servers") or {}
            if isinstance(srvs, dict):
                for sname, sconf in sorted(srvs.items()):
                    if not isinstance(sconf, dict):
                        continue
                    transport = "http" if sconf.get("url") else "stdio"
                    cat = "coding" if sname.lower() in ("chimera", "node_repl") else "other"
                    register_server(sname, source_file=codex_toml, transport=transport, category=cat)
                    codex_rec["servers"].append(sname)
        except (OSError, tomllib.TOMLDecodeError, ValueError) as exc:
            codex_rec["error"] = f"{type(exc).__name__}: {exc}"
    config_sources.append(codex_rec)

    servers_list = sorted(discovered_servers.values(), key=lambda x: (-x["tool_count"], x["server_id"]))
    duplicate_config_bindings = [s["server_id"] for s in servers_list if len(s["sources"]) > 1]

    return {
        "config_sources": config_sources,
        "unique_mcp_servers": len(servers_list),
        "duplicate_config_bindings": duplicate_config_bindings,
        "total_exposed_tools": sum(s["tool_count"] for s in servers_list),
        "total_est_mcp_schema_tokens": sum(s["est_schema_tokens"] for s in servers_list),
        "servers": servers_list,
    }


def _extract_skill_frontmatter_bytes(skill_md: Path) -> tuple[int, int]:
    """Return (frontmatter_bytes, total_file_bytes) for a SKILL.md without leaking body secrets."""
    try:
        raw = skill_md.read_bytes()
    except OSError:
        return 0, 0
    txt = raw.decode("utf-8", errors="replace")
    fm_bytes = 0
    if txt.startswith("---"):
        end_idx = txt.find("\n---", 3)
        if end_idx != -1:
            fm_bytes = len(txt[: end_idx + 4].encode("utf-8"))
    if fm_bytes == 0:
        fm_bytes = min(len(raw), 320)
    return fm_bytes, len(raw)


def audit_skill_roots(
    *,
    home_dir: Path | None = None,
    custom_roots: dict[str, Path] | None = None,
) -> dict[str, Any]:
    """Audit the 4 primary user/agent skill roots (plus supplementary plugin/claude roots) for duplicates."""
    home = home_dir or Path.home()
    roots = custom_roots or {
        "antigravity_user": home / ".gemini" / "antigravity" / "skills",
        "gemini_user": home / ".gemini" / "skills",
        "agents_shared": home / ".agents" / "skills",
        "codex_user": home / ".codex" / "skills",
    }
    supplementary_roots = (
        {}
        if custom_roots is not None
        else {
            "claude_user": home / ".claude" / "skills",
            "gemini_plugins": home / ".gemini" / "config" / "plugins",
        }
    )

    root_summaries: list[dict[str, Any]] = []
    skill_occurrences_primary: dict[str, list[dict[str, Any]]] = {}
    skill_occurrences_all: dict[str, list[str]] = {}

    def scan_root(root_id: str, root_path: Path, is_primary: bool) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "root_id": root_id,
            "path": str(root_path),
            "tier": "primary_4" if is_primary else "supplementary",
            "exists": root_path.is_dir(),
            "skill_count": 0,
            "frontmatter_bytes": 0,
            "est_index_tokens": 0,
            "skills": [],
        }
        if not root_path.is_dir():
            return entry
        seen_in_root: set[str] = set()
        for skill_md in sorted(root_path.rglob("SKILL.md")):
            if any(part in ("_archive_bak", "node_modules", ".git") for part in skill_md.parts):
                continue
            name = skill_md.parent.name.strip().lower()
            if not name or name in seen_in_root:
                continue
            seen_in_root.add(name)
            fm_b, tot_b = _extract_skill_frontmatter_bytes(skill_md)
            entry["skill_count"] += 1
            entry["frontmatter_bytes"] += fm_b
            entry["skills"].append(name)
            skill_occurrences_all.setdefault(name, []).append(root_id)
            if is_primary:
                skill_occurrences_primary.setdefault(name, []).append({
                    "root_id": root_id,
                    "frontmatter_bytes": fm_b,
                    "total_bytes": tot_b,
                })
        entry["est_index_tokens"] = _est_tokens(entry["frontmatter_bytes"])
        return entry

    for rid, rpath in roots.items():
        root_summaries.append(scan_root(rid, rpath, True))
    for rid, rpath in supplementary_roots.items():
        root_summaries.append(scan_root(rid, rpath, False))

    primary_dups = {
        name: [o["root_id"] for o in occ]
        for name, occ in sorted(skill_occurrences_primary.items())
        if len(occ) > 1
    }
    all_dups = {
        name: sorted(set(rids))
        for name, rids in sorted(skill_occurrences_all.items())
        if len(set(rids)) > 1
    }

    primary_total_entries = sum(r["skill_count"] for r in root_summaries if r["tier"] == "primary_4")
    primary_unique = len(skill_occurrences_primary)
    primary_dup_extra_copies = primary_total_entries - primary_unique
    primary_fm_bytes = sum(r["frontmatter_bytes"] for r in root_summaries if r["tier"] == "primary_4")

    return {
        "primary_root_count": len(roots),
        "primary_total_skill_entries": primary_total_entries,
        "primary_unique_skills": primary_unique,
        "primary_duplicate_skill_names": len(primary_dups),
        "primary_redundant_copies": primary_dup_extra_copies,
        "primary_est_index_tokens": _est_tokens(primary_fm_bytes),
        "primary_duplicates": primary_dups,
        "all_roots_duplicate_skill_names": len(all_dups),
        "all_roots_duplicates_sample": dict(list(all_dups.items())[:25]),
        "roots": root_summaries,
    }


def audit_cartridges_and_rules(
    *,
    autophagy_report_path: Path = DEFAULT_AUTOPHAGY_REPORT,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Read-only summary of CHIMERA 20 cartridges and global instruction overhead."""
    home = home_dir or Path.home()
    cart_summary: dict[str, Any] = {"available": False, "path": str(autophagy_report_path)}
    if autophagy_report_path.is_file():
        try:
            rep = json.loads(autophagy_report_path.read_text(encoding="utf-8", errors="replace"))
            c = rep.get("cartridges") or {}
            cart_summary = {
                "available": True,
                "path": str(autophagy_report_path),
                "schema_version": rep.get("schema_version"),
                "generated_at_utc": rep.get("generated_at_utc"),
                "summary": c.get("summary") or {},
                "unobserved_count": (c.get("summary") or {}).get("UNOBSERVED", 0),
                "total_cartridges": (c.get("summary") or {}).get("total", 0),
                "unobserved_cartridges": c.get("unobserved_cartridges") or [],
            }
        except (OSError, ValueError) as exc:
            cart_summary["error"] = f"{type(exc).__name__}: {exc}"

    rule_files: list[dict[str, Any]] = []
    total_rule_bytes = 0
    for rpath in (
        home / ".gemini" / "GEMINI.md",
        home / ".gemini" / "AGENTS.md",
        home / ".gemini" / "config" / "plugins" / "chimera-cortex" / "rules" / "AGENTS.md",
        home / ".codex" / "AGENTS.md",
    ):
        if rpath.is_file():
            sz = rpath.stat().st_size
            total_rule_bytes += sz
            rule_files.append({"path": str(rpath), "bytes": sz, "est_tokens": _est_tokens(sz)})
        else:
            rule_files.append({"path": str(rpath), "bytes": 0, "est_tokens": 0, "missing": True})

    return {
        "cartridges": cart_summary,
        "instruction_files": rule_files,
        "total_instruction_bytes": total_rule_bytes,
        "total_est_instruction_tokens": _est_tokens(total_rule_bytes),
    }


def synthesize_d0_profiles(
    mcp_audit: dict[str, Any],
    skill_audit: dict[str, Any],
    cartridge_rule_audit: dict[str, Any],
) -> dict[str, Any]:
    """Synthesize 3 curated Vercel d0-style tool-menu profiles with exact projected reductions."""
    servers_by_id = {s["server_id"]: s for s in mcp_audit["servers"]}
    baseline_tools = max(1, int(mcp_audit["total_exposed_tools"]))
    baseline_mcp_tokens = int(mcp_audit["total_est_mcp_schema_tokens"])
    baseline_skill_tokens = int(skill_audit["primary_est_index_tokens"])
    baseline_rule_tokens = int(cartridge_rule_audit["total_est_instruction_tokens"])
    baseline_total_tokens = max(1, baseline_mcp_tokens + baseline_skill_tokens + baseline_rule_tokens)

    # Profile definitions (explicit server & tool subsets following Vercel d0 pruning:
    # keep only essential high-ROI tools per task archetype!)
    profile_specs = {
        "coding-minimal": {
            "goal": "Daily local engineering & bug fixing (CHIMERA 6-tool Omega-Spine + flight-deck skill only; zero remote cloud/media/notebook schemas).",
            "keep_servers": ["chimera"],
            "keep_tool_override": {"chimera": 6},
            "keep_skills": ["flight-deck", "codex-prove"],
            "keep_cartridges": ["connect", "egress_membrane", "pulse", "agent_hyper_bus", "hyper_desk", "prometheus"],
            "rule_token_multiplier": 0.45,  # Project-scoped <100L AGENTS.md + RULES.md, no global bloat
        },
        "research-council": {
            "goal": "Adversarial planning, literature/NotebookLM synthesis & Codex multi-brain audit.",
            "keep_servers": ["chimera", "notebooklm", "tquota-cockpit:cockpit"],
            "keep_tool_override": {"chimera": 4, "notebooklm": 6, "tquota-cockpit:cockpit": 3},
            "keep_skills": ["flight-deck", "codex-prove"],
            "keep_cartridges": ["connect", "egress_membrane", "pulse", "agent_hyper_bus"],
            "rule_token_multiplier": 0.60,
        },
        "media-colab": {
            "goal": "Colab Pro+ Studio v4 / ComfyUI monitoring, UI Stitch generation & artifact QA.",
            "keep_servers": ["colab-studio-monitor:monitor", "stitch"],
            "keep_tool_override": {"colab-studio-monitor:monitor": 3, "stitch": 6},
            "keep_skills": ["flight-deck", "generative_ui"],
            "keep_cartridges": ["connect", "egress_membrane", "pulse", "vgpu_pareto"],
            "rule_token_multiplier": 0.55,
        },
    }

    profiles_out: dict[str, Any] = {}
    for pname, spec in profile_specs.items():
        active_tools = 0
        kept_servers_present: list[str] = []
        for sid in spec["keep_servers"]:
            if sid in servers_by_id:
                kept_servers_present.append(sid)
                override = spec["keep_tool_override"].get(sid)
                actual = servers_by_id[sid]["tool_count"]
                active_tools += min(actual, override) if override is not None else actual
            elif sid in spec["keep_tool_override"]:
                kept_servers_present.append(sid)
                active_tools += spec["keep_tool_override"][sid]

        active_tools = min(active_tools, baseline_tools)
        proj_mcp_tokens = active_tools * AVG_TOKENS_PER_MCP_TOOL
        proj_skill_tokens = len(spec["keep_skills"]) * AVG_TOKENS_PER_SKILL_ENTRY
        proj_rule_tokens = int(round(baseline_rule_tokens * spec["rule_token_multiplier"]))
        proj_total_tokens = proj_mcp_tokens + proj_skill_tokens + proj_rule_tokens

        tool_reduction_pct = round(100.0 * (baseline_tools - active_tools) / baseline_tools, 2)
        token_savings_pct = round(100.0 * (baseline_total_tokens - proj_total_tokens) / baseline_total_tokens, 2)

        profiles_out[pname] = {
            "goal": spec["goal"],
            "active_servers": kept_servers_present,
            "active_tool_count": active_tools,
            "pruned_tool_count": baseline_tools - active_tools,
            "tool_reduction_pct": tool_reduction_pct,
            "active_skills": spec["keep_skills"],
            "active_cartridges": spec["keep_cartridges"],
            "projected_mcp_tokens": proj_mcp_tokens,
            "projected_skill_tokens": proj_skill_tokens,
            "projected_rule_tokens": proj_rule_tokens,
            "projected_total_per_turn_tokens": proj_total_tokens,
            "tokens_saved_per_turn": baseline_total_tokens - proj_total_tokens,
            "token_savings_pct": token_savings_pct,
        }

    return {
        "baseline": {
            "total_exposed_tools": baseline_tools,
            "est_mcp_schema_tokens": baseline_mcp_tokens,
            "est_primary_skill_index_tokens": baseline_skill_tokens,
            "est_instruction_rule_tokens": baseline_rule_tokens,
            "est_total_per_turn_overhead_tokens": baseline_total_tokens,
        },
        "profiles": profiles_out,
    }


def run_tool_menu_audit(
    *,
    home_dir: Path | None = None,
    autophagy_report_path: Path = DEFAULT_AUTOPHAGY_REPORT,
    live_chimera: bool = True,
) -> dict[str, Any]:
    live_tools = _fetch_live_chimera_mcp_tools() if live_chimera else None
    mcp = audit_mcp_configs(home_dir=home_dir, live_chimera_tools=live_tools)
    skills = audit_skill_roots(home_dir=home_dir)
    cart_rules = audit_cartridges_and_rules(autophagy_report_path=autophagy_report_path, home_dir=home_dir)
    d0 = synthesize_d0_profiles(mcp, skills, cart_rules)

    return {
        "schema_version": "1.0.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "secret_scrubbed": True,
        "mcp_audit": mcp,
        "skill_audit": skills,
        "cartridge_and_rule_audit": cart_rules,
        "vercel_d0_profiles": d0,
    }


def _atomic_write_json(dest: Path, data: dict[str, Any]) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
    # Final zero-secret assertion before write
    if _SECRET_VALUE_RE.search(text):
        raise ValueError("secret_pattern_detected_in_audit_output")
    raw = text.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, dest)
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", type=Path, default=DEFAULT_OUT_PATH, help="Output JSON report path")
    parser.add_argument("--autophagy-report", type=Path, default=DEFAULT_AUTOPHAGY_REPORT)
    parser.add_argument("--offline", action="store_true", help="Skip live HTTP probe to CHIMERA :9780")
    args = parser.parse_args(argv)

    report = run_tool_menu_audit(
        autophagy_report_path=args.autophagy_report,
        live_chimera=not args.offline,
    )
    digest = _atomic_write_json(args.json_out, report)
    print(
        json.dumps(
            {
                "ok": True,
                "json_out": str(args.json_out),
                "json_out_sha256": digest,
                "unique_mcp_servers": report["mcp_audit"]["unique_mcp_servers"],
                "total_exposed_tools": report["mcp_audit"]["total_exposed_tools"],
                "primary_duplicate_skill_names": report["skill_audit"]["primary_duplicate_skill_names"],
                "primary_redundant_copies": report["skill_audit"]["primary_redundant_copies"],
                "unobserved_cartridges": report["cartridge_and_rule_audit"]["cartridges"].get("unobserved_count"),
                "baseline_per_turn_tokens": report["vercel_d0_profiles"]["baseline"]["est_total_per_turn_overhead_tokens"],
                "d0_profiles_summary": {
                    k: {
                        "active_tools": v["active_tool_count"],
                        "tool_reduction_pct": v["tool_reduction_pct"],
                        "projected_tokens": v["projected_total_per_turn_tokens"],
                        "token_savings_pct": v["token_savings_pct"],
                    }
                    for k, v in report["vercel_d0_profiles"]["profiles"].items()
                },
            },
            indent=2,
            ensure_ascii=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
