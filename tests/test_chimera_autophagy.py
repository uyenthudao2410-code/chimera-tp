"""Comprehensive tests for scripts/chimera_autophagy.py (G5 & G6 acceptance gates)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

import pytest

from scripts import chimera_autophagy as ca


def _make_runtime(
    *,
    node_name: str = "win-desktop",
    cartridges: dict | None = None,
) -> dict:
    return {
        "ok": True,
        "version": "18.0.0",
        "node_name": node_name,
        "boot_token": "SECRET_BOOT_TOKEN_MUST_NEVER_EXPORT",
        "cartridges": cartridges
        if cartridges is not None
        else {
            "connect": {
                "enabled": True,
                "status": "active",
                "evidence": {"verification_status": "verified", "sample_count": 292, "stale": False},
            },
            "blackbox": {
                "enabled": True,
                "status": "active",
                "evidence": {"verification_status": "unverified", "sample_count": 3, "stale": True},
            },
            "hybrid_search": {
                "enabled": True,
                "status": "active",
                "evidence": {"verification_status": "unverified", "sample_count": 0, "stale": False},
            },
            "diskless_secrets": {
                "enabled": True,
                "status": "active",
                "evidence": {"verification_status": "unverified", "sample_count": 0, "stale": False},
            },
            "legacy_off": {
                "enabled": False,
                "status": "disabled",
                "evidence": {"verification_status": "unverified", "sample_count": 0, "stale": False},
            },
        },
    }


def _create_omega_akashic_db(path: Path, rows: list[tuple], *, wal_uncheckpointed_row: tuple | None = None) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute(
            """
            CREATE TABLE immune_antibodies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                error_sig TEXT NOT NULL,
                fix_hint TEXT NOT NULL,
                file_pattern TEXT NOT NULL,
                tool_family TEXT NOT NULL DEFAULT '',
                repo TEXT NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 0.75,
                hit_count INTEGER NOT NULL DEFAULT 0,
                ttl REAL NOT NULL DEFAULT 604800.0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                UNIQUE(error_sig, file_pattern)
            )
            """
        )
        con.executemany(
            """
            INSERT INTO immune_antibodies
                (error_sig, fix_hint, file_pattern, tool_family, repo, confidence, hit_count, ttl, created_at, updated_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        con.commit()
        if wal_uncheckpointed_row is not None:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            con.execute("PRAGMA wal_autocheckpoint=0;")
            con.execute(
                """
                INSERT INTO immune_antibodies
                    (error_sig, fix_hint, file_pattern, tool_family, repo, confidence, hit_count, ttl, created_at, updated_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                wal_uncheckpointed_row,
            )
            con.commit()
    finally:
        con.close()


def _create_agent_symbiont_db(path: Path, rows: list[tuple]) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute(
            """
            CREATE TABLE immune_rules (
                rule_id TEXT PRIMARY KEY,
                pattern TEXT NOT NULL,
                scope TEXT NOT NULL,
                warning TEXT NOT NULL,
                severity TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at REAL NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        con.executemany("INSERT INTO immune_rules VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        con.commit()
    finally:
        con.close()


def _create_sentinel_mesh_db(path: Path, rows: list[tuple]) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute(
            """
            CREATE TABLE sentinel_antibodies (
                id TEXT PRIMARY KEY,
                target_block_id TEXT NOT NULL,
                surface TEXT NOT NULL,
                recall_score REAL NOT NULL DEFAULT 1.0,
                applied_rules_json TEXT NOT NULL DEFAULT '[]',
                pattern_source TEXT NOT NULL DEFAULT '',
                replacement TEXT NOT NULL DEFAULT '',
                evidence TEXT NOT NULL DEFAULT '',
                model_build_tag TEXT NOT NULL DEFAULT '',
                source_node TEXT NOT NULL DEFAULT 'local-relay',
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                expired INTEGER NOT NULL DEFAULT 0,
                expired_reason TEXT NOT NULL DEFAULT ''
            )
            """
        )
        con.executemany("INSERT INTO sentinel_antibodies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        con.commit()
    finally:
        con.close()


def _write_antibodies_md(path: Path) -> None:
    path.write_text(
        "# Antibodies\n\n"
        "| ID | Date | Source | Rule |\n"
        "| :--- | :--- | :--- | :--- |\n"
        "| `AB-001` | 2026-12-17 | Constitution | Enforce WIP <= 2 active projects. |\n"
        "| `AB-002` | 2026-12-17 | Constitution | Never report done without exit_code == 0 evidence. |\n",
        encoding="utf-8",
    )


def test_unobserved_vs_coldvault_candidate_coverage_window():
    now_dt = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    now_ts = now_dt.timestamp()
    rt = _make_runtime()

    # 1. Single snapshot: zero-sample cartridges MUST be UNOBSERVED, NOT AUTOPHAGY_COLDVAULT_CANDIDATE
    single = ca.scan_cartridges(rt, now_ts=now_ts, min_coverage_days=30.0)
    assert single["zero_samples_prove_unused"] is False
    assert single["summary"]["ACTIVE_VERIFIED"] == 1
    assert single["summary"]["LOW_TRAFFIC"] == 1
    assert single["summary"]["UNOBSERVED"] == 2
    assert single["summary"]["AUTOPHAGY_COLDVAULT_CANDIDATE"] == 0
    assert single["summary"]["DISABLED"] == 1
    assert "SECRET_BOOT_TOKEN_MUST_NEVER_EXPORT" not in json.dumps(single)

    # 2. Prior snapshot only 15 days old (< 30d): STILL UNOBSERVED
    prev_15d = {
        "schema_version": ca.SCHEMA_VERSION,
        "generated_at_utc": (now_dt - timedelta(days=15)).isoformat(),
        "cartridges": {
            "node_name": "win-desktop",
            "items": [
                {"name": "connect", "sample_count": 100},
                {"name": "hybrid_search", "sample_count": 0},
                {"name": "diskless_secrets", "sample_count": 0},
            ],
        },
    }
    short_win = ca.scan_cartridges(rt, previous_snapshot=prev_15d, now_ts=now_ts, min_coverage_days=30.0)
    assert short_win["coverage_window_days"] == 15.0
    assert short_win["summary"]["UNOBSERVED"] == 2
    assert short_win["summary"]["AUTOPHAGY_COLDVAULT_CANDIDATE"] == 0

    # 3. Prior snapshot 31 days old on a DIFFERENT node: STILL UNOBSERVED
    prev_wrong_node = {
        "schema_version": ca.SCHEMA_VERSION,
        "generated_at_utc": (now_dt - timedelta(days=31)).isoformat(),
        "cartridges": {
            "node_name": "svhome",
            "items": [{"name": "hybrid_search", "sample_count": 0}],
        },
    }
    wrong_node = ca.scan_cartridges(rt, previous_snapshot=prev_wrong_node, now_ts=now_ts, min_coverage_days=30.0)
    assert wrong_node["comparable_previous_snapshot"] is False
    assert wrong_node["summary"]["AUTOPHAGY_COLDVAULT_CANDIDATE"] == 0

    # 4. Prior snapshot 31 days old on SAME node with active host invocations -> AUTOPHAGY_COLDVAULT_CANDIDATE
    prev_31d = {
        "schema_version": ca.SCHEMA_VERSION,
        "generated_at_utc": (now_dt - timedelta(days=31)).isoformat(),
        "cartridges": {
            "node_name": "win-desktop",
            "items": [
                {"name": "connect", "sample_count": 100},
                {"name": "blackbox", "sample_count": 1},
                {"name": "hybrid_search", "sample_count": 0},
                {"name": "diskless_secrets", "sample_count": 0},
            ],
        },
    }
    eligible = ca.scan_cartridges(rt, previous_snapshot=prev_31d, now_ts=now_ts, min_coverage_days=30.0)
    assert eligible["comparable_previous_snapshot"] is True
    assert eligible["coverage_window_days"] == 31.0
    assert eligible["eligible_host_invocations"] > 0
    assert eligible["summary"]["AUTOPHAGY_COLDVAULT_CANDIDATE"] == 2
    assert sorted(eligible["coldvault_candidate_cartridges"]) == ["diskless_secrets", "hybrid_search"]


def test_coldvault_manifest_seal_collision_and_reversibility(tmp_path: Path):
    repo = tmp_path / "repo"
    plat = repo / "chimera_tp" / "platform"
    plat.mkdir(parents=True)
    mod = plat / "hybrid_search.py"
    mod.write_text(
        "import chimera_tp.platform.evidence\nfrom .discovery import beacon\n\ndef search():\n    return []\n",
        encoding="utf-8",
    )

    now_dt = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    prev_31d = {
        "schema_version": ca.SCHEMA_VERSION,
        "generated_at_utc": (now_dt - timedelta(days=35)).isoformat(),
        "cartridges": {
            "node_name": "win-desktop",
            "items": [
                {"name": "connect", "sample_count": 50},
                {"name": "hybrid_search", "sample_count": 0},
                {"name": "diskless_secrets", "sample_count": 0},
            ],
        },
    }
    scan = ca.scan_cartridges(_make_runtime(), previous_snapshot=prev_31d, now_ts=now_dt.timestamp())
    coldvault_root = tmp_path / "ChimeraColdVault"
    manifest = ca.build_coldvault_manifest(
        scan,
        repo_root=repo,
        coldvault_root=coldvault_root.as_posix(),
        now_ts=now_dt.timestamp(),
    )

    # Dry-run & seal verification
    assert manifest["dry_run"] is True
    assert manifest["live_moves_executed"] == 0
    assert manifest["live_deletions_executed"] == 0
    assert manifest["collision_free"] is True
    assert manifest["eligible_entry_count"] == 1
    assert "diskless_secrets" in manifest["inline_substrate_flag_only_cartridges"]
    entry = manifest["entries"][0]
    assert entry["cartridge"] == "hybrid_search"
    assert entry["executable_for_archive"] is True
    assert entry["sha256"] == sha256(mod.read_bytes()).hexdigest()
    assert entry["byte_length"] == mod.stat().st_size
    assert "chimera_tp.platform.evidence" in entry["dependencies"]
    assert ".discovery" in entry["dependencies"]
    assert "mode_octal" in entry["acl"]

    ok, errs = ca.verify_coldvault_manifest_seal(manifest)
    assert ok and errs == []

    # Reversibility plan
    restore = ca.plan_coldvault_restore(manifest)
    assert restore["dry_run"] is True
    assert restore["step_count"] == 1
    assert restore["steps"][0]["expected_sha256"] == entry["sha256"]
    assert restore["steps"][0]["to_restoration_path"] == str(mod.resolve())

    # Tamper detection
    tampered = json.loads(json.dumps(manifest))
    tampered["entries"][0]["byte_length"] += 1
    ok_t, errs_t = ca.verify_coldvault_manifest_seal(tampered)
    assert not ok_t and "manifest_sha256_mismatch" in errs_t

    # Execute safety gates: refused without confirmation, then succeeds copy-only with confirmation
    manifest_file = tmp_path / "manifest.json"
    ca.atomic_write_json(manifest_file, manifest)
    with pytest.raises(PermissionError, match="confirm-coldvault-archive"):
        ca.execute_coldvault_archive(manifest_file, confirm_coldvault_archive=False)

    coldvault_root.mkdir()
    exec_res = ca.execute_coldvault_archive(manifest_file, confirm_coldvault_archive=True)
    assert exec_res["ok"] is True
    assert exec_res["copied_count"] == 1
    assert exec_res["deleted_count"] == 0
    # Source file still intact, copied file SHA-256 identical
    assert mod.is_file()
    copied = Path(exec_res["copied_targets"][0])
    assert copied.is_file()
    assert sha256(copied.read_bytes()).hexdigest() == entry["sha256"]

    # Refuses overwrite if executed a second time
    with pytest.raises(FileExistsError, match="refusing_overwrite"):
        ca.execute_coldvault_archive(manifest_file, confirm_coldvault_archive=True)


def test_sqlite_ro_sees_committed_wal_without_mutating_source(tmp_path: Path):
    """G5 BLOCKING: committed uncheckpointed WAL frames MUST be visible (no immutable=1!)
    and source directory / DB / WAL / SHM MUST suffer ZERO writes or sidecar creations.
    """
    db_dir = tmp_path / "live_wal"
    db_dir.mkdir()
    db_path = db_dir / "omega_akashic.sqlite"
    now_ts = time.time()
    future = now_ts + 86400

    # Keep a writer connection open so -wal & -shm stay active with an uncheckpointed committed row!
    writer = sqlite3.connect(db_path)
    try:
        writer.execute("PRAGMA journal_mode=WAL;")
        writer.execute("PRAGMA wal_autocheckpoint=0;")
        writer.execute(
            """
            CREATE TABLE immune_antibodies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                error_sig TEXT NOT NULL,
                fix_hint TEXT NOT NULL,
                file_pattern TEXT NOT NULL,
                tool_family TEXT NOT NULL DEFAULT '',
                repo TEXT NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 0.75,
                hit_count INTEGER NOT NULL DEFAULT 0,
                ttl REAL NOT NULL DEFAULT 604800.0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                UNIQUE(error_sig, file_pattern)
            )
            """
        )
        writer.execute(
            "INSERT INTO immune_antibodies (error_sig, fix_hint, file_pattern, tool_family, repo, confidence, hit_count, ttl, created_at, updated_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("Checkpoint base error signature alpha", "Fixed via edit_file on a.py", "a.py", "edit_file", "e:/dev/repo", 0.9, 5, 604800.0, now_ts, now_ts, future),
        )
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        # Now commit a SECOND row that resides ONLY in -wal (not in main .sqlite file!)
        writer.execute(
            "INSERT INTO immune_antibodies (error_sig, fix_hint, file_pattern, tool_family, repo, confidence, hit_count, ttl, created_at, updated_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("Committed WAL-only error signature beta", "Fixed via edit_file on wal.py", "wal.py", "edit_file", "e:/dev/repo", 0.9, 2, 604800.0, now_ts, now_ts, future),
        )
        writer.commit()

        wal_file = db_path.with_name(db_path.name + "-wal")
        assert wal_file.is_file() and wal_file.stat().st_size > 0
        # Confirm row 2 is NOT inside main .sqlite raw bytes (only in -wal!)
        assert b"Committed WAL-only error signature beta" not in db_path.read_bytes()
        assert b"Committed WAL-only error signature beta" in wal_file.read_bytes()

        before_files = sorted(p.name for p in db_dir.iterdir())
        before_hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in db_dir.iterdir()}

        res = ca.aggregate_immune_stores(
            omega_akashic_db=db_path,
            agent_symbiont_db=tmp_path / "missing_sym.sqlite",
            sentinel_mesh_db=tmp_path / "missing_sent.sqlite",
            t_one_antibodies_md=tmp_path / "missing_ab.md",
            now_ts=now_ts,
        )

        after_files = sorted(p.name for p in db_dir.iterdir())
        after_hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in db_dir.iterdir()}

        # 1. Committed WAL row MUST be visible!
        assert res["immune_sources"][0]["status"] == "ok"
        assert res["immune_sources"][0]["count"] == 2
        sigs = [f["canonical_signature"] for f in res["findings"]]
        assert any("wal-only error signature beta" in s for s in sigs)

        # 2. ZERO writes to source directory, .sqlite, -wal, or -shm!
        assert after_files == before_files
        assert after_hashes == before_hashes
    finally:
        writer.close()

    # 3. Also test WAL DB with MISSING -shm (simulating cold/unmapped WAL) -> NEVER creates -shm in source dir!
    cold_dir = tmp_path / "cold_wal_no_shm"
    cold_dir.mkdir()
    cold_db = cold_dir / "omega_akashic.sqlite"
    _create_omega_akashic_db(
        cold_db,
        [("Base row one signature", "Fixed via edit_file on x.py", "x.py", "edit_file", "e:/dev/r", 0.8, 1, 604800.0, now_ts, now_ts, future)],
        wal_uncheckpointed_row=("Cold WAL row two signature", "Fixed via edit_file on y.py", "y.py", "edit_file", "e:/dev/r", 0.8, 1, 604800.0, now_ts, now_ts, future),
    )
    # Remove -shm if present while keeping -wal intact (if SQLite closed cleanly, recreate explicit -wal)
    shm = cold_db.with_name(cold_db.name + "-shm")
    if shm.exists():
        shm.unlink()
    before_cold_files = sorted(p.name for p in cold_dir.iterdir())
    with ca.open_sqlite_readonly(cold_db) as (con, meta):
        cnt = con.execute("SELECT COUNT(*) FROM immune_antibodies").fetchone()[0]
    after_cold_files = sorted(p.name for p in cold_dir.iterdir())
    assert cnt == 2
    assert meta["used_private_snapshot"] is True
    assert meta["immutable_used"] is False
    assert after_cold_files == before_cold_files
    assert not shm.exists()


def test_unified_immune_dedup_conflicts_and_fail_open(tmp_path: Path):
    now_ts = 1_800_000_000.0
    oa = tmp_path / "omega_akashic.sqlite"
    sym = tmp_path / "agent_symbiont.sqlite"
    sent = tmp_path / "sentinel_mesh.sqlite"
    ab_md = tmp_path / "antibodies.md"

    # Populate omega_akashic with:
    # - 2 edit-index variants of same error signature + disagreeing fix_hint (conflict!)
    # - 1 expired read-only low-signal entry
    _create_omega_akashic_db(
        oa,
        [
            ("- edit 1: target content not found in the file; exact match required", "Re-read file and apply canonical CRLF patch", "a.py", "edit_file", "e:/dev/r", 0.8, 10, 604800.0, now_ts - 100, now_ts, now_ts + 5000),
            ("- edit 2: target content not found in the file; exact match required", "Use chimera_atomic_patch with strict whitespace", "b.py", "edit_file", "e:/dev/r", 0.8, 25, 604800.0, now_ts - 100, now_ts, now_ts + 5000),
            ("short", "Fixed via read_file on c.py", "c.py", "edit_file", "e:/dev/r", 0.3, 0, 604800.0, now_ts - 9000, now_ts - 9000, now_ts - 10),
        ],
    )
    # Populate agent_symbiont with 2 coroner count variants that collapse to 1 canonical finding
    _create_agent_symbiont_db(
        sym,
        [
            ("imm_1", "*", "coroner", "Coroner saw 137 shell calls vs 18 Chimera MCP calls; batch read-only ops", "info", "post-mortem-coroner", now_ts, 0),
            ("imm_2", "*", "coroner", "Coroner saw 148 shell calls vs 40 Chimera MCP calls; batch read-only ops", "warn", "post-mortem-coroner", now_ts, 5),
        ],
    )
    # Populate sentinel_mesh with 1 expired antibody
    _create_sentinel_mesh_db(
        sent,
        [
            ("ab_sent_1", "skill:loki", "system_skill", 1.0, '["r1"]', "", "", "200_ok", "gem4", "local-relay", now_ts - 500, now_ts - 10, 0, ""),
        ],
    )
    _write_antibodies_md(ab_md)

    out = ca.aggregate_immune_stores(
        omega_akashic_db=oa,
        agent_symbiont_db=sym,
        sentinel_mesh_db=sent,
        t_one_antibodies_md=ab_md,
        now_ts=now_ts,
    )
    assert len(out["immune_sources"]) == 4
    assert all(s["status"] == "ok" for s in out["immune_sources"])
    assert out["immune_summary"]["raw_total"] == 8
    # 2 edit variants -> 1, 2 coroner variants -> 1 => 6 canonical findings!
    assert out["immune_summary"]["canonical_total"] == 6
    assert out["immune_summary"]["deduplicated_removed"] == 2
    # Both merged groups have conflicts (fix_hint conflict & severity conflict) — preserved, NEVER overwritten!
    assert out["immune_summary"]["conflict_count"] == 2
    coroner_finding = next(f for f in out["findings"] if "coroner saw <n> shell calls" in f["canonical_signature"])
    assert coroner_finding["member_count"] == 2
    assert coroner_finding["hit_count"] == 5
    assert coroner_finding["severity"] == "warn"
    assert len(coroner_finding["conflicts"]) == 2
    assert {c["severity"] for c in coroner_finding["conflicts"]} == {"info", "warn"}

    # Expired & low-signal flags verified
    short_finding = next(f for f in out["findings"] if f["canonical_signature"] == "short")
    assert short_finding["expired"] is True
    assert short_finding["low_signal"] is True
    assert set(short_finding["low_signal_reasons"]) >= {"expired", "read_only_hint", "short_signature", "low_confidence"}

    # Fail-open with missing & corrupt stores: 4 sources still emitted with exact statuses
    bad_db = tmp_path / "corrupt.sqlite"
    bad_db.write_bytes(b"NOT_A_VALID_SQLITE_FILE")
    degraded = ca.aggregate_immune_stores(
        omega_akashic_db=bad_db,
        agent_symbiont_db=tmp_path / "does_not_exist.sqlite",
        sentinel_mesh_db=sent,
        t_one_antibodies_md=ab_md,
        now_ts=now_ts,
    )
    by_id = {s["id"]: s for s in degraded["immune_sources"]}
    assert by_id["omega_akashic"]["status"] == "error" and by_id["omega_akashic"]["count"] is None
    assert by_id["agent_symbiont"]["status"] == "missing" and by_id["agent_symbiont"]["count"] is None
    assert by_id["sentinel_mesh"]["status"] == "ok" and by_id["sentinel_mesh"]["count"] == 1
    assert by_id["t_one_antibodies"]["status"] == "ok" and by_id["t_one_antibodies"]["count"] == 2


def test_rem_audit_diagnostic_and_resolver_classes(tmp_path: Path):
    repo_a = tmp_path / "dev_a" / "chimera-tp"
    repo_dup1 = tmp_path / "group1" / "shared-app"
    repo_dup2 = tmp_path / "group2" / "shared-app"
    for p in (repo_a, repo_dup1, repo_dup2):
        p.mkdir(parents=True)
    (repo_a / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (repo_dup1 / "only_in_dup1.py").write_text("y = 2\n", encoding="utf-8")

    known = [repo_a, repo_dup1, repo_dup2]

    # 1. exact
    r_exact = ca.resolve_trajectory_repo({"repo": str(repo_a).upper(), "repo_name": "chimera-tp"}, known)
    assert r_exact["match_class"] == "exact"

    # 2. legacy_verified
    r_legacy = ca.resolve_trajectory_repo(
        {"repo_name": "chimera-tp", "action": {"type": "commit_verify_pass", "changed_files": ["mod.py"]}},
        known,
        verify_files_on_disk=True,
    )
    assert r_legacy["match_class"] == "legacy_verified"
    assert r_legacy["verified_files"] == 1

    # 3. ambiguous (colliding basename without disambiguating file)
    r_ambig = ca.resolve_trajectory_repo({"repo_name": "shared-app", "action": {"type": "commit_verify_pass"}}, known)
    assert r_ambig["match_class"] == "ambiguous"
    assert len(r_ambig["candidates"]) == 2

    # 3b. disambiguated by disk file proof
    r_disambig = ca.resolve_trajectory_repo(
        {"repo_name": "shared-app", "action": {"type": "commit_verify_pass", "changed_files": ["only_in_dup1.py"]}},
        known,
        verify_files_on_disk=True,
    )
    assert r_disambig["match_class"] == "legacy_verified"
    assert r_disambig["resolved_repo"] == ca.norm_repo_key(str(repo_dup1))

    # 4. missing
    r_missing = ca.resolve_trajectory_repo({"repo_name": "pz_live_sb_ephemeral"}, known)
    assert r_missing["match_class"] == "missing"

    # 5. Full 500-row diagnostic reproducing 500/500 rem_audit drop
    traj = tmp_path / "verified_trajectories.jsonl"
    lines = []
    for i in range(505):
        at = "superposition_patch" if i == 0 else "commit_verify_pass"
        rn = "chimera-tp" if i % 2 == 0 else ("shared-app" if i % 5 == 0 else "pz_live_sb_ephemeral")
        lines.append(
            json.dumps({
                "schema": "chimera.cerebellum.trajectory.v1",
                "ts": 1795868022.0 + i,
                "repo_name": rn,
                "prompt": f"task {i}",
                "action": {"type": at},
                "verified": True,
                "id": f"id_{i:04d}",
            })
        )
    traj.write_text("\n".join(lines) + "\n", encoding="utf-8")

    diag = ca.diagnose_rem_audit(traj, known_repos=known, max_lines=500)
    assert diag["status"] == "ok"
    assert diag["total_file_lines"] == 505
    assert diag["evaluated_window_rows"] == 500
    wt = diag["window_trace"]
    assert wt["explicit_repo_present"] == 0
    assert wt["scoped_dropped_by_rem_dreamer"] == 500
    assert wt["rem_dreamer_mapped_actions"]["other"] == 499
    assert wt["rem_dreamer_mapped_actions"]["superposition_patch"] == 1
    assert sum(wt["resolver_match_classes"].values()) == 500
    assert len(diag["reproduced_causes"]) >= 2
    assert len(diag["hypotheses"]) >= 1


def test_full_report_shared_schema_and_atomic_write(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "chimera_tp" / "platform").mkdir(parents=True)
    (repo / "chimera_tp" / "platform" / "hybrid_search.py").write_text("x = 1\n", encoding="utf-8")

    rt_path = tmp_path / "runtime.json"
    rt_path.write_text(json.dumps(_make_runtime()), encoding="utf-8")
    ab_md = tmp_path / "antibodies.md"
    _write_antibodies_md(ab_md)
    traj = tmp_path / "verified_trajectories.jsonl"
    traj.write_text(
        json.dumps({"schema": "chimera.cerebellum.trajectory.v1", "repo_name": "chimera-tp", "action": {"type": "commit_verify_pass"}, "id": "abc1"}) + "\n",
        encoding="utf-8",
    )
    out_json = tmp_path / "autophagy_immune_report.json"

    rc = ca.main([
        "--runtime-json", str(rt_path),
        "--repo-root", str(repo),
        "--antibodies-md", str(ab_md),
        "--trajectory-jsonl", str(traj),
        "--json-out", str(out_json),
    ])
    assert rc == 0
    assert out_json.is_file()
    report = json.loads(out_json.read_text(encoding="utf-8"))

    # Validate exact shared producer/consumer schema (Astra Council Round 1)
    assert report["schema_version"] == "1.0.0"
    assert isinstance(report["generated_at_utc"], str) and report["generated_at_utc"].endswith("+00:00")
    assert report["dry_run"] is True
    assert "cartridges" in report and "summary" in report["cartridges"]
    assert "coldvault_manifest" in report and report["coldvault_manifest"]["dry_run"] is True
    assert len(report["immune_sources"]) == 4
    for src in report["immune_sources"]:
        assert {"id", "path", "as_of_utc", "status", "count", "error"} <= set(src.keys())
    assert len(report["findings"]) >= 2
    for f in report["findings"]:
        assert {"finding_id", "source_id", "signature_hash", "severity", "evidence_hash", "conflicts"} <= set(f.keys())

    # Atomic writer MUST refuse database or sidecar targets
    with pytest.raises(ValueError, match="protected_database"):
        ca.atomic_write_json(tmp_path / "omega_akashic.sqlite", {"ok": True})
    with pytest.raises(ValueError, match="protected_database"):
        ca.atomic_write_json(tmp_path / "omega_akashic.sqlite-wal", {"ok": True})


def test_sqlite_readonly_rejects_writes_and_handles_readonly_files(tmp_path: Path):
    import os

    db_path = tmp_path / "ro_test.sqlite"
    now_ts = time.time()
    _create_omega_akashic_db(
        db_path,
        [("Read-only enforcement error sig", "Fixed via edit_file on ro.py", "ro.py", "edit_file", "e:/dev/r", 0.9, 1, 604800.0, now_ts, now_ts, now_ts + 3600)],
    )
    os.chmod(db_path, 0o444)
    try:
        with ca.open_sqlite_readonly(db_path) as (con, meta):
            assert meta["immutable_used"] is False
            assert con.execute("SELECT COUNT(*) FROM immune_antibodies").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                con.execute("DELETE FROM immune_antibodies")
    finally:
        os.chmod(db_path, 0o666)


def test_coldvault_collision_rejection(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "chimera_tp" / "platform").mkdir(parents=True)
    f1 = repo / "chimera_tp" / "platform" / "hybrid_search.py"
    f1.write_text("x = 1\n", encoding="utf-8")

    # Simulate two distinct entries mapped to the same file path in one cartridge -> triggers collision
    scan = {
        "items": [
            {
                "name": "hybrid_search",
                "classification": "AUTOPHAGY_COLDVAULT_CANDIDATE",
                "packaging_mode": "module",
                "mapped_paths": ["chimera_tp/platform/hybrid_search.py", "chimera_tp/platform/hybrid_search.py"],
            }
        ]
    }
    manifest = ca.build_coldvault_manifest(scan, repo_root=repo, coldvault_root=(tmp_path / "cv").as_posix())
    assert manifest["collision_free"] is False
    assert len(manifest["collisions"]) == 1
    ok, errs = ca.verify_coldvault_manifest_seal(manifest)
    assert not ok and "manifest_has_target_collisions" in errs

