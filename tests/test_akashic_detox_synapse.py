from contextlib import closing
from pathlib import Path
import sqlite3
import struct
import time

import pytest

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex, migrate_canonical_repos_and_detox
from chimera_tp.platform.bios.endocrine import pack_endocrine_block, unpack_endocrine_block
from chimera_tp.platform.synapse_unifier import (
    SynapseL0Header,
    audit_sqlite_sprawl,
    crc16_ccitt_false,
    safe_wal_checkpoint,
)


@pytest.fixture
def cortex(tmp_path: Path):
    store = AkashicCortex(tmp_path / "ak.sqlite")
    try:
        yield store
    finally:
        store.close()


def _capsule(db, repo, summary, *, stale=0, updated=1, sha="sha1"):
    db.execute(
        "INSERT INTO symbol_capsules (repo, rel_path, symbol, file_sha256, summary, "
        "invariants_json, stale, updated_at) VALUES (?, 'a.py', 'func', ?, ?, '[]', ?, ?)",
        (repo, sha, summary, stale, updated),
    )


def _antibody(db, sig, repo, pattern="a.py", *, expiry=None, confidence=0.75):
    db.execute(
        "INSERT INTO immune_antibodies (error_sig, fix_hint, file_pattern, repo, confidence, created_at, "
        "updated_at, expires_at) VALUES (?, 'fixture hint', ?, ?, ?, 1, 1, ?)",
        (sig, pattern, repo, confidence, time.time() + 1000 if expiry is None else expiry),
    )


def test_mcp_browse_verifies_bytes_and_ignores_foreign_or_expired_rows(cortex, tmp_path):
    import hashlib
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    repo = tmp_path / "Scope"
    repo.mkdir()
    src = repo / "a.py"
    src.write_bytes(b"v=1")
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    other = tmp_path / "other"
    with closing(sqlite3.connect(cortex.db_path)) as db, db:
        _capsule(db, str(repo), "fresh", sha=sha)
        _capsule(db, str(other), "unrelated", sha=sha)
        _antibody(db, "CS0029: bad conversion", str(repo))
        _antibody(db, "CS1001: identifier expected", str(other))
        _antibody(db, "CS1002: missing semicolon", str(repo), expiry=1)
        _antibody(db, "CS1003: missing comma", str(repo))
        db.execute("UPDATE immune_antibodies SET fix_hint='Fixed via read_file on a.py' WHERE error_sig LIKE 'CS1003%'")
    cortex.put_symbol_capsule(str(repo), "../outside.py", sha, "symbol", "outside", [])
    (tmp_path / "outside.py").write_bytes(b"v=1")
    mcp = StreamableMcpServer(cortex=cortex)

    def query(action, **kw):
        return mcp.call_tool("chimera_hive_cortex", dict(action=action, repo=str(repo), **kw))

    assert [row["summary"] for row in query("recall_capsules")["capsules"]] == ["fresh"]
    assert query("recall_capsules", files=[])["count"] == 0
    src.write_bytes(b"v=2")
    assert query("recall_capsules")["count"] == 0
    before = cortex.status()["total_antibody_hits"]
    assert [r["error_sig"] for r in query("antibodies")["antibodies"]] == ["CS0029: bad conversion"]
    assert cortex.status()["total_antibody_hits"] == before


def test_read_is_not_a_fix_and_does_not_consume_the_failure(cortex):
    args = dict(path="a.py")
    cortex.record_tool_outcome("cid", "E:/Repo", "edit_file", args, False, "CS1002: missing semicolon")
    assert cortex.record_tool_outcome("cid", "e:/repo", "read_file", args, True,
                                      diff_hint="Fixed via read_file on a.py") is None
    assert not cortex.repo_antibodies("e:/repo")
    assert cortex.record_tool_outcome("cid", "e:/repo", "edit_file", args, True, diff_hint="insert ;")
    assert cortex.repo_antibodies("E:/Repo")[0]["fix_hint"] == "insert ;"


def test_canonical_windows_legacy_and_posix_case(cortex):
    with closing(sqlite3.connect(cortex.db_path)) as db, db:
        _capsule(db, "E:\\DEV\\Repo\\", "legacy newest", updated=3)
        _capsule(db, "e:/dev/repo", "older", updated=1)
        _capsule(db, r"\\Server\Share\Work", "UNC")
        _capsule(db, "/home/dev/Repo", "POSIX capital")
        _capsule(db, "/home/dev/repo", "POSIX lowercase")
    assert cortex.recall_for_files("E:/DEV/Repo/", {"a.py": "sha1"})[0]["summary"] == "legacy newest"
    assert len(cortex.recall_for_files("e:/dev/repo", {"a.py": "sha1"})) == 1
    assert cortex.recall_for_files("//SERVER/share/work/", {"a.py": "sha1"})[0]["repo"] == "//server/share/work"
    assert cortex.recall_for_files("/home/dev/Repo", {"a.py": "sha1"})[0]["summary"] == "POSIX capital"
    assert cortex.recall_for_files("e:/dev/repo-worktree", {"a.py": "sha1"}) == []
    assert cortex.recall_for_files("e:/dev/repo/../repo", {"a.py": "sha1"}) == []
    assert cortex.put_symbol_capsule("E:/", "root.py", "sha", "a", "test", ["bounded"])["repo"] == "e:/"
    assert cortex.put_symbol_capsule("/", "root.py", "sha", "a", "test", ["bounded"])["repo"] == "/"


@pytest.mark.parametrize("noise", ["", "unknown_error", "^^^^^^", "...F..... [ 62%]", "[100%]", '"""Return an invalid value."""', "failed"])
def test_low_signal_never_learned_or_matched(cortex, noise):
    args = {"path": "a.py"}
    assert cortex.record_tool_outcome("c", "E:/dev/Repo", "edit_file", args, False, noise) is None
    assert cortex.record_tool_outcome("c", "e:/dev/repo", "edit_file", args, True) is None
    with closing(sqlite3.connect(cortex.db_path)) as db, db:
        _antibody(db, noise, "E:/DEV/repo")
    assert cortex.match_antibodies("a.py", 5, repo="e:/dev/repo") == []
    assert cortex.status()["total_antibody_hits"] == 0


def test_codes_repo_boost_after_match_and_legacy_signature(cortex):
    args = {"path": "a.py"}
    cortex.record_tool_outcome("c", "E:/Dev/Repo", "edit_file", args, False, "... [ 10%]\nValueError: invalid value")
    learned = cortex.record_tool_outcome("c", "e:/dev/repo", "edit_file", args, True)
    assert learned["error_sig"] == "ValueError: invalid value"
    assert learned["repo"] == "e:/dev/repo"
    with closing(sqlite3.connect(cortex.db_path)) as db, db:
        _antibody(db, "CS0103", "e:/Other", "*.cs", confidence=0.99)
        _antibody(db, "CS0103: fixture", r"E:\DEV\Repo", "b.cs")
        _antibody(db, "PS51:invalid-statement-separator-&&", "E:/dev/Repo", "cmd:pytest")
    assert cortex.match_antibodies("CS0103", 1)[0]["repo"] == "e:/Other"
    assert cortex.match_antibodies("CS0103", 1, repo="e:/dev/repo")[0]["repo"] == r"E:\DEV\Repo"
    assert cortex.match_antibodies("&&", 1)[0]["error_sig"].startswith("PS51:")
    for unmatched in ("dev repo", "value", "CS01031", "pytesting", "irrelevant"):
        assert cortex.match_antibodies(unmatched, repo="e:/dev/repo") == []


def _rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return (db.execute("SELECT * FROM symbol_capsules ORDER BY id").fetchall(),
                db.execute("SELECT * FROM immune_antibodies ORDER BY id").fetchall())


def test_migration_backup_apply_and_restore(cortex, tmp_path):
    backup = tmp_path / "verified.backup.sqlite"
    with closing(sqlite3.connect(cortex.db_path)) as db, db:
        _capsule(db, "e:/dev/repo", "stale but newest timestamp", stale=1, updated=9)
        _capsule(db, "E:/DEV/Repo", "fresh oldest", updated=1)
        _capsule(db, "E:\\DEV\\REPO\\", "fresh winner", updated=2)
        _capsule(db, "/dev/repo", "POSIX")
        _antibody(db, "^^^^^", "E:/DEV/Repo")
        _antibody(db, "unknown_error", "e:/dev/repo", expiry=1)
        _antibody(db, "TypeError", "e:/dev/repo")
        _antibody(db, "...... [ 99%]", "/dev/repo")
    before = _rows(cortex.db_path)
    wal = cortex.db_path.with_name(cortex.db_path.name + "-wal")
    wal_before = wal.read_bytes()
    receipt = migrate_canonical_repos_and_detox(cortex.db_path)
    assert (receipt["capsules_total"], receipt["capsules_merged"], receipt["capsules_normalized"]) == (4, 2, 1)
    assert (receipt["antibodies_total"], receipt["antibodies_low_signal"], receipt["antibodies_quarantined"]) == (4, 3, 2)
    assert receipt["dry_run"] is True and receipt["integrity"] == "ok"
    assert _rows(cortex.db_path) == before and wal.read_bytes() == wal_before
    scoped = migrate_canonical_repos_and_detox(cortex.db_path, repo="E:/DEV/repo")
    assert (scoped["scope"], scoped["capsules_total"], scoped["antibodies_quarantined"]) == ("repo", 3, 1)
    assert "fresh winner" not in str(receipt) and "unknown_error" not in str(receipt)
    with closing(sqlite3.connect(cortex.db_path.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(backup)) as copy:
            source.backup(copy)
            assert copy.execute("PRAGMA quick_check").fetchone() == ("ok",)
    assert _rows(backup) == before

    applied = cortex.migrate_canonical_repos_and_detox(dry_run=False)
    assert applied == {**receipt, "dry_run": False}
    with closing(sqlite3.connect(cortex.db_path)) as db:
        assert db.execute("SELECT repo, summary FROM symbol_capsules ORDER BY repo").fetchall() == [
            ("/dev/repo", "POSIX"), ("e:/dev/repo", "fresh winner"),
        ]
        assert db.execute("SELECT expires_at FROM immune_antibodies WHERE error_sig = '^^^^^'").fetchone() == (0.0,)
        assert db.execute("SELECT expires_at FROM immune_antibodies WHERE error_sig = 'unknown_error'").fetchone() == (1.0,)
    assert migrate_canonical_repos_and_detox(cortex.db_path)["antibodies_quarantined"] == 0

    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as copy:
        with closing(sqlite3.connect(cortex.db_path)) as restored:
            copy.backup(restored)
            assert restored.execute("PRAGMA quick_check").fetchone() == ("ok",)
    assert _rows(cortex.db_path) == before


def test_failed_detox_is_transactional(cortex, tmp_path):
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        migrate_canonical_repos_and_detox(missing)
    assert not missing.exists()
    with closing(sqlite3.connect(cortex.db_path)) as db, db:
        _capsule(db, "e:/dev/repo", "stale", stale=1)
        _capsule(db, "E:/dev/Repo", "fresh")
        _antibody(db, "... [ 20%]", "E:/dev/Repo")
        db.execute("CREATE TRIGGER deny_expire BEFORE UPDATE ON immune_antibodies "
                   "BEGIN SELECT RAISE(ABORT, 'fixture fault'); END")
    before = _rows(cortex.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="fixture fault"):
        migrate_canonical_repos_and_detox(cortex.db_path, dry_run=False)
    assert _rows(cortex.db_path) == before


def test_sprawl_and_checkpoint_are_bounded_and_read_only_by_default(tmp_path):
    db_path = tmp_path / "real.sqlite"
    staging = tmp_path / "offline-stage"
    staging.mkdir()
    (staging / "asset").write_bytes(b"unchanged")
    (tmp_path / "fake.db").write_bytes(b"not a database")
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("PRAGMA journal_mode=wal").fetchone() == ("wal",)
        db.execute("CREATE TABLE fixture (blob BLOB)")
        db.commit()
        wal = tmp_path / "real.sqlite-wal"
        before = wal.read_bytes()
        receipt = audit_sqlite_sprawl([tmp_path, db_path], staging_roots=[staging], fat_wal_bytes=1)
        assert receipt["db_count"] == 1 and receipt["journal_families"] == {"wal": 1}
        assert receipt["wal_bytes"] == len(before) and receipt["fat_wals"] == 1
        assert receipt["staging_bytes"] == len(b"unchanged")
        assert "path" not in receipt["top_dbs"][0]
        assert audit_sqlite_sprawl([tmp_path], max_entries=1)["db_scan"]["truncated"]
        assert safe_wal_checkpoint([db_path])[0]["status"] == "would_checkpoint"
        assert wal.read_bytes() == before
        db.execute("BEGIN IMMEDIATE")
        busy = safe_wal_checkpoint([db_path], dry_run=False, timeout_s=0.01)[0]
        db.rollback()
        assert busy["status"] == "busy" and not busy["ok"]
        applied = safe_wal_checkpoint([db_path], dry_run=False)[0]
        assert applied["ok"] and applied["integrity"] == "ok" and wal.stat().st_size == 0
    assert (staging / "asset").read_bytes() == b"unchanged"
    assert safe_wal_checkpoint([tmp_path / "missing.sqlite"], dry_run=False)[0]["status"] == "unavailable"


def test_synapse_l0_abi_against_existing_writer():
    assert crc16_ccitt_false(b"123456789") == 0x29B1
    nxlr = struct.pack("<4sIIIQQ", b"NXLR", 1, 256, 1024, 123, 456)
    orig = nxlr + bytes(32) + b"unchanged payload"
    header = SynapseL0Header(65535, (0.0, 0.125, 0.25, 0.5, 0.75, 1.0))
    encoded = header.with_endo(orig)
    assert encoded[:32] == nxlr and encoded[64:] == orig[64:]
    assert encoded[32:64] == pack_endocrine_block(header.hormones, header.seq)
    assert unpack_endocrine_block(encoded[32:64])["valid"]
    assert SynapseL0Header.from_ring_bytes(encoded) == header
    with pytest.raises(ValueError, match="CRC"):
        SynapseL0Header.from_ring_bytes(encoded[:42] + bytes([encoded[42] ^ 1]) + encoded[43:])
    with pytest.raises(ValueError, match="NXLR"):
        SynapseL0Header.from_ring_bytes(encoded[:63])
