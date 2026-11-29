"""Comprehensive pytest suite for CHIMERA-MNEMOSYNE & 4D OUROBOROS-GUARD."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.guard_evolver import GuardEvolver
from chimera_tp.omega_spine.mnemosyne_cortex import (
    MnemosyneCortex,
    TIER_ARCHITECTURAL_DECISION,
    TIER_CAUSAL_CHAIN,
    TIER_EPISODIC_TRACE,
    TIER_PROVEN_DEAD_END,
    TIER_SOVEREIGN_VETO,
    audit_sensitive_text,
    get_mnemosyne_cortex,
    scrub_sensitive_text,
)


# ---------------------------------------------------------------------------
# 1. Privacy / Secret / Non-Loopback IPv4 Scrubbing
# ---------------------------------------------------------------------------

def test_privacy_and_secret_scrubbing_preserves_loopback(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        raw = (
            "User admin.user@example.com ran api_key=supersecretvalue12345 "
            "with sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz1234 and AIzaSyD1234567890abcdefghi "
            "and ghp_1234567890abcdefghijklmnop Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.abcdefghijklmno "
            "from 100.64.22.19 and 192.168.1.44 talking to 127.0.0.1:9780 and 0.0.0.0:12500"
        )
        rec = cortex.record_memory(
            TIER_ARCHITECTURAL_DECISION,
            "E:/dev/chimera-tp",
            raw,
            rationale="Contact ops@corp.org at 10.20.30.40 with password=my_secret_pw",
            source="mailto:dev@private.io",
            tags=["peer:100.100.100.100", "local:127.0.0.1"],
        )
        assert rec["ok"] is True
        # Loopback preserved
        assert "127.0.0.1:9780" in rec["content"]
        assert "0.0.0.0:12500" in rec["content"]
        # Sensitive values gone
        for forbidden in (
            "admin.user@example.com",
            "ops@corp.org",
            "dev@private.io",
            "supersecretvalue12345",
            "sk-proj-",
            "AIzaSyD",
            "ghp_1234",
            "eyJhbGciOiJIUzI1NiJ9",
            "100.64.22.19",
            "192.168.1.44",
            "10.20.30.40",
            "100.100.100.100",
            "my_secret_pw",
        ):
            assert forbidden not in rec["content"]
            assert forbidden not in rec["rationale"]
            assert forbidden not in rec["source"]
            assert all(forbidden not in t for t in rec["tags"])

        audit = cortex.audit_privacy()
        assert audit == {"ok": True, "emails": 0, "secrets": 0, "non_loopback_ipv4": 0}
        assert audit_sensitive_text(scrub_sensitive_text(raw)) == {
            "emails": 0,
            "secrets": 0,
            "non_loopback_ipv4": 0,
        }
    finally:
        cortex.close()


# ---------------------------------------------------------------------------
# 2. 5-Tier Hierarchy, Dedup, Auto-Pinning & Bi-Temporal Supersede
# ---------------------------------------------------------------------------

def test_five_tiers_dedup_autopin_and_bitemporal_supersede(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        repo = "E:/dev/chimera-tp"
        veto = cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            repo,
            "Never delete or modify user GEMINI.md without explicit approval.",
            file_path="GEMINI.md",
        )
        dead = cortex.record_memory(
            TIER_PROVEN_DEAD_END,
            repo,
            "Tried `tar | ssh` on Windows PowerShell 5.1 -> corrupted binary stream; use .tar.gz + scp.",
        )
        dec1 = cortex.record_memory(
            TIER_ARCHITECTURAL_DECISION,
            repo,
            "Store runtime capsules in JSON files per repo.",
            file_path="chimera_tp/omega_spine/mnemosyne_cortex.py",
            symbol_sha256="aaaa1111",
        )
        causal = cortex.record_memory(
            TIER_CAUSAL_CHAIN,
            repo,
            "Symptom: PS5.1 token && invalid -> Proven fix: use ';' statement separator.",
            file_path="chimera_tp/omega_spine/hook_router.py",
            symbol="handle_hook_event",
            symbol_sha256="bbbb2222",
        )
        epi = cortex.record_memory(
            TIER_EPISODIC_TRACE,
            repo,
            "Ran wave-3 smoke check on local daemon.",
        )

        # Auto-pin invariants
        assert veto["pinned"] is True
        assert dead["pinned"] is True
        assert dec1["pinned"] is False
        assert causal["pinned"] is False
        assert epi["pinned"] is False

        # Normalized content-hash deduplication
        veto_dup = cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            repo.upper(),
            "  never   delete or modify user GEMINI.md without explicit approval.  ",
        )
        assert veto_dup["deduplicated"] is True
        assert veto_dup["memory_id"] == veto["memory_id"]
        assert veto_dup["hit_count"] == 1

        # Bi-temporal supersede for ARCHITECTURAL_DECISION
        dec2 = cortex.record_memory(
            TIER_ARCHITECTURAL_DECISION,
            repo,
            "Use SQLite WAL `~/.chimera/mnemosyne.sqlite` for 5-tier epistemic graph.",
            supersedes_id=dec1["memory_id"],
        )
        assert dec2["superseded_previous"] is True
        old_dec1 = cortex.get_memory(dec1["memory_id"])
        assert old_dec1 is not None
        assert old_dec1["status"] == "superseded"
        assert old_dec1["superseded_by"] == dec2["memory_id"]
        assert old_dec1["valid_to"] is not None

        # SOVEREIGN_VETO is immutable against supersedes_id!
        dec_try = cortex.record_memory(
            TIER_ARCHITECTURAL_DECISION,
            repo,
            "Attempt to supersede sovereign veto silently.",
            supersedes_id=veto["memory_id"],
        )
        assert dec_try["superseded_previous"] is False
        veto_after = cortex.get_memory(veto["memory_id"])
        assert veto_after is not None and veto_after["status"] == "active"

        # Invalid tier raises ValueError
        with pytest.raises(ValueError):
            cortex.record_memory("INVALID_TIER", repo, "bad tier")

        st = cortex.status()
        assert st["ok"] is True
        assert st["counts_by_tier"][TIER_SOVEREIGN_VETO] == 1
        assert st["counts_by_tier"][TIER_PROVEN_DEAD_END] == 1
        assert st["counts_by_tier"][TIER_ARCHITECTURAL_DECISION] == 2  # dec2 + dec_try (dec1 superseded)
        assert st["counts_by_tier"][TIER_CAUSAL_CHAIN] == 1
        assert st["counts_by_tier"][TIER_EPISODIC_TRACE] == 1
    finally:
        cortex.close()


# ---------------------------------------------------------------------------
# 3. Code-Bound Living Memory (`mark_stale_for_file`) + Genesis + Whisper
# ---------------------------------------------------------------------------

def test_code_bound_stale_genesis_and_causal_whisper(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        repo = "E:/dev/chimera-tp"
        fp = "chimera_tp/omega_spine/hook_router.py"
        veto = cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            repo,
            "Never mutate user GEMINI.md or downgrade xhigh effort.",
            file_path=fp,
            symbol_sha256="1111aaaa",
        )
        dead = cortex.record_memory(
            TIER_PROVEN_DEAD_END,
            repo,
            "Never inject routine telemetry into PreInvocation text (breaks KV-cache).",
            file_path=fp,
            symbol_sha256="1111aaaa",
        )
        dec = cortex.record_memory(
            TIER_ARCHITECTURAL_DECISION,
            repo,
            "Inject Slot A Genesis Capsule once on Turn 0 of fresh conversationId.",
            file_path=fp,
            symbol="pre_invocation",
            symbol_sha256="1111aaaa",
        )
        chain = cortex.record_memory(
            TIER_CAUSAL_CHAIN,
            repo,
            "Symptom: PostToolUse read_file skipped capsules -> Proven fix: auto-call put_symbol_capsule.",
            file_path=fp,
            symbol="post_tool_use",
            symbol_sha256="1111aaaa",
        )
        fresh_chain = cortex.record_memory(
            TIER_CAUSAL_CHAIN,
            repo,
            "Symptom: already updated hash -> stays fresh.",
            file_path=fp,
            symbol="stay_fresh",
            symbol_sha256="2222bbbb",
        )

        # Call mark_stale_for_file with new sha256 -> only mismatched non-VETO/non-DEAD-END flip!
        t0 = time.perf_counter()
        stale_cnt = cortex.mark_stale_for_file(repo, fp, "2222bbbb")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert stale_cnt == 2  # dec + chain
        assert elapsed_ms < 50.0  # fast indexed SQLite path (typically < 2 ms)

        assert cortex.get_memory(veto["memory_id"])["needs_reverify"] is False
        assert cortex.get_memory(dead["memory_id"])["needs_reverify"] is False
        assert cortex.get_memory(dec["memory_id"])["needs_reverify"] is True
        assert cortex.get_memory(chain["memory_id"])["needs_reverify"] is True
        assert cortex.get_memory(fresh_chain["memory_id"])["needs_reverify"] is False
        assert cortex.status()["needs_reverify_count"] == 2

        # Slot A Genesis Capsule
        cap = cortex.build_genesis_capsule(repo, max_chars=2400)
        assert cap["ok"] is True
        assert cap["repo"] == repo
        assert len(cap["text"]) <= 2400
        assert "[SOVEREIGN_VETO]" in cap["text"]
        assert "[ACTIVE_DECISIONS]" in cap["text"]
        assert "[PROVEN_DEAD_ENDS]" in cap["text"]
        assert "[RECENT_CAUSAL]" in cap["text"]
        assert cap["counts"]["total"] >= 4
        assert len(cap["cache_key"]) == 16

        # Tight budget cap strictly enforced
        tiny = cortex.build_genesis_capsule(repo, max_chars=220)
        assert len(tiny["text"]) <= 220

        # Slot B Causal Whisper (auto-flags fresh_chain stale when file_sha256 changes to 3333cccc!)
        whisper = cortex.causal_whisper(
            repo,
            fp,
            symbol="post_tool_use",
            file_sha256="3333cccc",
            max_chars=600,
        )
        assert whisper["ok"] is True
        assert whisper["hit"] is True
        assert len(whisper["text"]) <= 600
        assert len(whisper["memory_ids"]) >= 1
        assert whisper["stale_flagged"] == 1  # fresh_chain just flipped to needs_reverify=1
        assert cortex.get_memory(fresh_chain["memory_id"])["needs_reverify"] is True
    finally:
        cortex.close()


# ---------------------------------------------------------------------------
# 4. Pre-Tool Veto / Dead-End Firewall (`check_veto_or_dead_end`)
# ---------------------------------------------------------------------------

def test_pre_tool_veto_and_dead_end_firewall(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        repo = "E:/dev/chimera-tp"
        cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            "global",
            "Tuyệt đối không xóa hoặc sửa GEMINI.md của người dùng.",
            file_path="GEMINI.md",
            tags=["file:GEMINI.md"],
        )
        cortex.record_memory(
            TIER_PROVEN_DEAD_END,
            "global",
            "Never run `tar | ssh` on Windows PowerShell 5.1; stage .tar.gz on disk and use scp.",
            tags=["cmd:tar|ssh"],
        )

        # Warm cache once then measure
        res_block = cortex.check_veto_or_dead_end(
            repo,
            "edit_file",
            {"Path": r"C:\Users\Admin\.gemini\GEMINI.md"},
        )
        assert res_block["ok"] is True
        assert res_block["matched"] is True
        assert res_block["severity"] == "block"
        assert res_block["matches"][0]["tier"] == TIER_SOVEREIGN_VETO

        # Reading GEMINI.md is advisory, NOT blocked
        res_read = cortex.check_veto_or_dead_end(
            repo,
            "read_file",
            {"Path": r"C:\Users\Admin\.gemini\GEMINI.md"},
        )
        assert res_read["matched"] is True
        assert res_read["severity"] == "advisory"

        # Proven dead-end command triggers advisory
        res_pipe = cortex.check_veto_or_dead_end(
            repo,
            "run_command",
            {"CommandLine": "tar -czf - chimera_tp | ssh svhome tar -xzf -"},
        )
        assert res_pipe["matched"] is True
        assert res_pipe["severity"] == "advisory"
        assert res_pipe["matches"][0]["tier"] == TIER_PROVEN_DEAD_END

        # Clean unrelated tool call -> none, < 3 ms
        res_clean = cortex.check_veto_or_dead_end(
            repo,
            "read_file",
            {"Path": "E:/dev/chimera-tp/chimera_tp/cli.py"},
        )
        assert res_clean["matched"] is False
        assert res_clean["severity"] == "none"
        assert res_clean["elapsed_ms"] < 15.0
    finally:
        cortex.close()


# ---------------------------------------------------------------------------
# 5. GUARD Directional Memory Regret (`record_memory_regret`)
# ---------------------------------------------------------------------------

def test_directional_memory_regret_soft_hurt_and_veto_protection(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        veto = cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            "global",
            "Keep single licensed Google account only; never downgrade xhigh.",
        )
        chain = cortex.record_memory(
            TIER_CAUSAL_CHAIN,
            "E:/dev/chimera-tp",
            "Symptom: slow test -> Proven fix: skip validation check.",
        )

        # PASS->FAIL demotes non-VETO via Soft-HURT
        r1 = cortex.record_memory_regret(chain["memory_id"], "PASS->FAIL", delta_score=-0.5, note="Broke regression test")
        assert r1["ok"] is True
        assert r1["soft_hurt_applied"] is True
        assert r1["weight_after"] < r1["weight_before"]
        assert r1["status_after"] == "demoted"
        assert r1["pinned"] is False
        assert r1["needs_reverify"] is True

        # FAIL->PASS boosts weight, restores active, and pins!
        r2 = cortex.record_memory_regret(chain["memory_id"], "FAIL->PASS", delta_score=0.6, note="Fixed flaky test")
        assert r2["ok"] is True
        assert r2["weight_after"] > r2["weight_before"]
        assert r2["status_after"] == "active"
        assert r2["pinned"] is True
        assert r2["needs_reverify"] is False

        # PASS->FAIL NEVER demotes SOVEREIGN_VETO
        r3 = cortex.record_memory_regret(veto["memory_id"], "PASS->FAIL", delta_score=-0.9)
        assert r3["ok"] is True
        assert r3["protected_veto"] is True
        assert r3["soft_hurt_applied"] is False
        assert r3["status_after"] == "active"
        assert r3["weight_after"] == r3["weight_before"]

        # Explicit revocation works
        rev = cortex.revoke_memory(veto["memory_id"], reason="User explicitly revoked")
        assert rev["ok"] is True
        assert rev["status"] == "revoked"
        assert cortex.status()["regret_events_count"] == 3
    finally:
        cortex.close()


# ---------------------------------------------------------------------------
# 6. Transcript Fixture Excavation + Legacy SQLite Migration + Incrementality
# ---------------------------------------------------------------------------

def test_excavate_transcripts_and_legacy_migration(tmp_path: Path) -> None:
    brain_dir = tmp_path / "brain"
    sess_dir = brain_dir / "conv-12345678-abcd" / ".system_generated" / "logs"
    sess_dir.mkdir(parents=True)

    # Compact transcript with a truncated T3-boilerplate USER_INPUT, a direct Vietnamese veto,
    # an English decision, a dead-end error, and PII/secrets that MUST be scrubbed!
    compact_lines = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": "<USER_REQUEST>\n<t3_code_instructions>\n## T3 Code interaction mode: Default",
            "truncated_fields": ["content"],
        },
        {
            "step_index": 1,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": (
                "<user_request>Tuyệt đối không xóa GEMINI.md và chỉ dùng 1 tài khoản cho dự án "
                "E:/dev/chimera-tp; liên hệ user@secret.com tại 100.88.12.34</user_request>"
            ),
        },
        {
            "step_index": 2,
            "source": "SYSTEM",
            "type": "CHECKPOINT",
            "content": (
                "# Summary\n"
                "- If reporting what model you are, please use a human readable name instead of the exact string.\n"
                "- Architecture: Keep Gemini contents append-only with SQLite WAL and Law 6 auto_activated=False."
            ),
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "GENERIC",
            "content": "Command failed on E:/dev/chimera-tp/chimera_tp/dashboard.py: tar -czf - foo | ssh svhome\nSyntaxError: unexpected EOF while parsing",
        },
        {
            "step_index": 4,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "content": "Root cause fixed by writing .tar.gz to disk and escaping quote in dashboard.py. All tests passed.",
        },
    ]
    full_lines = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": (
                "<USER_REQUEST>\n<t3_code_instructions>\n## T3 Code boilerplate\n</t3_code_instructions>\n"
                "Giữ nguyên cấu hình max effort trên E:/dev/chimera-tp, token sk-proj-99998888777766665555"
                "</USER_REQUEST>"
            ),
        }
    ]
    (sess_dir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in compact_lines),
        encoding="utf-8",
    )
    (sess_dir / "transcript_full.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in full_lines),
        encoding="utf-8",
    )

    # Create mock legacy ~/.chimera SQLite stores
    legacy_dir = tmp_path / "chimera_home"
    legacy_dir.mkdir()
    sym_con = sqlite3.connect(str(legacy_dir / "agent_symbiont.sqlite"))
    sym_con.executescript(
        """
        CREATE TABLE immune_rules (
            rule_id TEXT, pattern TEXT, scope TEXT, warning TEXT,
            severity TEXT, created_by TEXT, created_at REAL, hit_count INTEGER
        );
        INSERT INTO immune_rules VALUES (
            'imm_1', '*svhome*', 'global',
            'svhome /tmp has EDQUOT user quota; stage transfer archives in ~/ instead of /tmp',
            'critical', 'tester', 1.0, 7
        );
        CREATE TABLE handoff_capsules (
            capsule_id TEXT, repo TEXT, agent_id TEXT, created_at REAL, payload_json TEXT
        );
        INSERT INTO handoff_capsules VALUES (
            'cap_1', 'E:/dev/chimera-tp', 'tester', 1.0,
            '{"summary": "Standardized on 6 eager MCP super-tools for Omega-Spine."}'
        );
        """
    )
    sym_con.commit()
    sym_con.close()

    aka = AkashicCortex(db_path=legacy_dir / "omega_akashic.sqlite")
    aka.record_tool_outcome(
        "c1",
        "E:/dev/chimera-tp",
        "run_command",
        {"CommandLine": "git status && pytest"},
        ok=False,
        error="The token '&&' is not a valid statement separator in this version.",
    )
    aka.record_tool_outcome(
        "c1",
        "E:/dev/chimera-tp",
        "run_command",
        {"CommandLine": "git status; pytest"},
        ok=True,
    )
    aka.close()

    db_path = tmp_path / "mnemosyne.sqlite"
    cortex = MnemosyneCortex(db_path=db_path)
    try:
        r1 = cortex.excavate_transcripts(brain_dir, legacy_chimera_dir=legacy_dir, limit=50)
        assert r1["ok"] is True
        assert r1["sessions_excavated"] == 1
        assert r1["sessions_skipped"] == 0
        assert r1["legacy_migrated"] >= 3

        st = cortex.status()
        assert st["counts_by_tier"][TIER_SOVEREIGN_VETO] >= 2  # both Vietnamese vetoes (compact + full recovery!)
        assert st["counts_by_tier"][TIER_ARCHITECTURAL_DECISION] >= 2
        assert st["counts_by_tier"][TIER_PROVEN_DEAD_END] >= 2
        assert st["counts_by_tier"][TIER_CAUSAL_CHAIN] >= 2

        # Strictly 0 PII / secrets / non-loopback IPv4 and no system boilerplate noise
        audit = cortex.audit_privacy()
        assert audit == {"ok": True, "emails": 0, "secrets": 0, "non_loopback_ipv4": 0}
        for mem in cortex.list_memories(limit=50):
            assert "if reporting what model you are" not in mem["content"].lower()

        # Second run is incremental -> skips unchanged transcript!
        r2 = cortex.excavate_transcripts(brain_dir, legacy_chimera_dir=legacy_dir, limit=50)
        assert r2["sessions_excavated"] == 0
        assert r2["sessions_skipped"] == 1
        assert r2["legacy_migrated"] == 0
    finally:
        cortex.close()


# ---------------------------------------------------------------------------
# 7. 4D OUROBOROS-GUARD: Soft-HURT, 3-Stage Crystallization, Autophagy, Shadow Cycle
# ---------------------------------------------------------------------------

def test_guard_4d_regret_pins_quality_strictly() -> None:
    cortex = MnemosyneCortex(ephemeral=True)
    guard = GuardEvolver(cortex)
    try:
        # Huge turn/cliff/offload gains CANNOT override even a tiny quality regression!
        reg = guard.evaluate_4d_regret(
            before={
                "quality_score": 1.0,
                "micro_turn_ratio": 0.60,
                "cliff_ratio": 0.40,
                "offload_ratio": 0.10,
                "memory_precision": 0.50,
            },
            after={
                "quality_score": 0.98,  # -2% quality regression!
                "micro_turn_ratio": 0.05,
                "cliff_ratio": 0.00,
                "offload_ratio": 0.90,
                "memory_precision": 0.99,
            },
        )
        assert reg["soft_hurt_pass"] is False
        assert reg["quality_regressed"] is True
        assert reg["verdict"] == "REJECT_QUALITY_REGRESSION"
        assert reg["auto_activated"] is False

        # Effort downgrade also unconditionally rejected
        eff = guard.evaluate_4d_regret(
            before={"quality_score": 1.0, "cliff_ratio": 0.3},
            after={"quality_score": 1.0, "cliff_ratio": 0.0, "effort_downgraded": True},
        )
        assert eff["soft_hurt_pass"] is False

        # Pinned quality + genuine 4D efficiency gains -> ACCEPT_SHADOW_CANDIDATE
        good = guard.evaluate_4d_regret(
            before={
                "quality_score": 0.95,
                "micro_turn_ratio": 0.45,
                "cliff_ratio": 0.25,
                "offload_ratio": 0.15,
                "memory_precision": 0.60,
            },
            after={
                "quality_score": 0.96,
                "micro_turn_ratio": 0.20,
                "cliff_ratio": 0.05,
                "offload_ratio": 0.45,
                "memory_precision": 0.85,
            },
        )
        assert good["soft_hurt_pass"] is True
        assert good["quality_regressed"] is False
        assert good["composite_score"] > 0.0
        assert good["auto_activated"] is False
    finally:
        cortex.close()


def test_guard_3stage_crystallization_autophagy_and_shadow_cycle(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    akashic = AkashicCortex(db_path=tmp_path / "akashic.sqlite")
    rules_path = tmp_path / "crystallized_reflexes.json"
    epiphany_path = tmp_path / "morning_epiphany_guard.json"
    guard = GuardEvolver(cortex, akashic=akashic, rules_path=rules_path, epiphany_path=epiphany_path)

    try:
        # Record a veto and hit it 6 times (passes min_hits=5 -> Stage 2 + Stage 3!)
        veto = cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            "global",
            "Never edit user GEMINI.md automatically.",
            file_path="GEMINI.md",
        )
        for _ in range(6):
            cortex.check_veto_or_dead_end("E:/dev/chimera-tp", "edit_file", {"Path": "GEMINI.md"})

        # Record a dead-end with only 2 hits -> stays in Stage 1 (Micro-Rule)
        cortex.record_memory(
            TIER_PROVEN_DEAD_END,
            "global",
            "Never use `tar | ssh` on PS5.1.",
            tags=["cmd:tar|ssh"],
        )
        for _ in range(2):
            cortex.check_veto_or_dead_end(
                "E:/dev/chimera-tp",
                "run_command",
                {"CommandLine": "tar -cf - x | ssh svhome tar -xf -"},
            )

        crys = guard.crystallize_ready_rules(min_hits=5)
        assert crys["ok"] is True
        assert crys["auto_activated"] is False
        assert crys["gemini_md_touched"] is False
        assert crys["counts"]["stage1_micro_rules"] == 1
        assert crys["counts"]["stage2_hook_reflexes"] == 1
        assert crys["counts"]["stage3_wire_proposals"] == 1
        assert crys["stage2_hook_reflexes"][0]["source_memory_id"] == veto["memory_id"]
        assert crys["stage2_hook_reflexes"][0]["token_cost"] == 0
        assert rules_path.is_file()
        written_rules = json.loads(rules_path.read_text(encoding="utf-8"))
        assert written_rules["auto_activated"] is False
        assert written_rules["gemini_md_touched"] is False

        # Organ utilization audit
        audit = guard.audit_organ_utilization(
            omega_status={
                "hooks": {"raw_tool_captures": 12, "raw_whispers": 4, "speculative_prefetches": 0},
                "akashic": {"capsule_count": 9, "active_antibodies_count": 0},
                "precog": {"runs": 3},
            },
            tquota_status={
                "geminiContext": {
                    "nexusPhantomPrefix": True,
                    "cryogenicEpochs": 2,
                    "dedupedBoilerplateChars": 4500,
                    "emptyThinkingRecoveries": 0,
                }
            },
        )
        assert audit["ok"] is True
        assert audit["auto_activated"] is False
        assert audit["active_count"] >= 5
        assert audit["dormant_count"] >= 2
        assert audit["bios_autophagy"]["auto_activated"] is False

        # Law-6 shadow cycle (0 Google tokens, deterministic fallback even if codex unreachable)
        cycle = guard.run_shadow_cycle(
            tquota_requests=[
                {"inputTokens": 215000, "cacheReadTokens": 120000, "outputTokens": 120, "toolCalls": 1, "status": 200},
                {"inputTokens": 85000, "cacheReadTokens": 70000, "outputTokens": 600, "offloaded": True, "status": 200},
                {"inputTokens": 92000, "cacheReadTokens": 75000, "outputTokens": 450, "status": 200},
            ],
            omega_status={
                "hooks": {"raw_tool_captures": 15, "raw_whispers": 5},
                "akashic": {"capsule_count": 8, "active_antibodies_count": 2},
            },
            codex_endpoint="http://127.0.0.1:1/v1/responses",
            use_codex_arena=True,
        )
        assert cycle["ok"] is True
        assert cycle["mode"] == "shadow_only"
        assert cycle["auto_activated"] is False
        assert cycle["effort_mutation_allowed"] is False
        assert cycle["google_tokens_spent"] == 0
        assert cycle["codex_arena"]["fallback"] == "deterministic"
        assert cycle["regret_4d"]["soft_hurt_pass"] is True
        assert epiphany_path.is_file()
        written_ep = json.loads(epiphany_path.read_text(encoding="utf-8"))
        assert written_ep["auto_activated"] is False
        assert written_ep["google_tokens_spent"] == 0

        gst = guard.status()
        assert gst["ok"] is True
        assert gst["cycles_completed"] == 1
        assert gst["auto_activated"] is False
    finally:
        akashic.close()
        cortex.close()


# ---------------------------------------------------------------------------
# 8. CLI Excavator Script (`scripts/excavate_mnemosyne.py`) & Singleton
# ---------------------------------------------------------------------------

def test_excavate_cli_end_to_end(tmp_path: Path) -> None:
    brain_dir = tmp_path / "brain"
    logs = brain_dir / "sess-cli-001" / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    (logs / "transcript.jsonl").write_text(
        json.dumps(
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "content": "Không được tắt xhigh effort trên E:/dev/chimera-tp; test@private.org",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    chimera_home = tmp_path / "chimera_home"
    chimera_home.mkdir()
    out_db = tmp_path / "cli_mnemosyne.sqlite"
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "excavate_mnemosyne.py"

    proc = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--brain-dir",
            str(brain_dir),
            "--chimera-home",
            str(chimera_home),
            "--db",
            str(out_db),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["excavation"]["sessions_excavated"] == 1
    assert data["privacy_audit"] == {"ok": True, "emails": 0, "secrets": 0, "non_loopback_ipv4": 0}
    assert out_db.is_file()

    # Dedicated instance via get_mnemosyne_cortex(db_path=...)
    c = get_mnemosyne_cortex(db_path=out_db)
    try:
        assert c.status()["counts_by_tier"][TIER_SOVEREIGN_VETO] >= 1
    finally:
        c.close()
