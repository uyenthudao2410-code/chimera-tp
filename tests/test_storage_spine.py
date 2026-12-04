"""Comprehensive test suite for CHIMERA Storage Spine (Organ 1+2+3+4).

Covers:
  1. ``usn_journal_index.py`` — Win32 ``USN_RECORD_V2`` binary parser, malformed-frame
     rejection, ``FILE_NOTIFY_INFORMATION`` parser, FRN path reconstruction, bounded
     <= 4 MiB RAM ceiling, < 5 ms query performance, and zero-privilege fallback.
  2. ``shm_spine.py`` — Cross-handle 64 KiB ``SharedMemoryHyperBus`` read/write,
     monotonic generation counter, ring events, CRC32 & seqlock corruption rejection,
     and ``SqliteWalOptimizer`` pragma verification + dry-run Dev Drive consolidation.
  3. ``ram_sponge.py`` — ``DevDriveTeleportPlan`` sync_dam refusal, ``RamSpongeController``
     hard <= 4 GiB cap + Shadow-only + source/git/SQLite/OneDrive rejection gates +
     NVMe write-amp savings, and ``SvhomeCloudAirlockSpec`` Law 3 ``peer_guard`` bounds.
  4. Law 7 ``0 B`` boot RSS check confirming zero eager imports on ``import chimera_tp``.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import time
import uuid

import pytest

from chimera_tp.platform import cloud_sync
from chimera_tp.platform.ram_sponge import (
    LAW3_MAX_IO_WRITE_BPS,
    LAW3_MAX_LOAD1,
    LAW3_MAX_TEMP_C,
    LAW3_MIN_FREE_DISK_GIB,
    LAW3_MIN_FREE_RAM_GIB,
    RAM_SPONGE_HARD_CAP_GIB,
    DevDriveTeleportPlan,
    RamSpongeController,
    SvhomeCloudAirlockSpec,
)
from chimera_tp.platform.shm_spine import (
    BUS_HEADER_SIZE,
    BUS_SIZE_BYTES,
    BUS_SLOT_COUNT,
    BUS_SLOT_SIZE,
    MAX_SLOT_PAYLOAD_BYTES,
    SLOT_HEADER_SIZE,
    CorruptBusError,
    CorruptSlotError,
    SharedMemoryHyperBus,
    SqliteWalOptimizer,
)
from chimera_tp.platform.usn_journal_index import (
    FILE_ACTION_ADDED,
    FILE_ACTION_MODIFIED,
    FILE_ACTION_REMOVED,
    FILE_ATTRIBUTE_DIRECTORY,
    FSCTL_ENUM_USN_DATA,
    FSCTL_QUERY_USN_JOURNAL,
    FSCTL_READ_USN_JOURNAL,
    USN_REASON_CLOSE,
    USN_REASON_FILE_CREATE,
    USN_REASON_FILE_DELETE,
    USN_REASON_RENAME_NEW_NAME,
    UsnElevationRequiredError,
    UsnJournalData,
    UsnJournalIndex,
    Win32UsnClient,
    build_search_indexer_retirement_manifest,
    pack_file_notify_buffer,
    pack_mft_enum_data_v0,
    pack_read_usn_journal_data_v0,
    pack_usn_buffer,
    pack_usn_record_v2,
    parse_file_notify_buffer,
    parse_usn_buffer,
    parse_usn_record_v2,
    unix_to_filetime,
)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


# ===========================================================================
# 1. NTFS USN Journal Binary Parser & Bounded Fallback Indexer Tests
# ===========================================================================


class TestUsnJournalBinaryAndIndex:
    def test_win32_ioctl_constants_and_input_structs(self):
        assert FSCTL_ENUM_USN_DATA == 0x000900B3
        assert FSCTL_READ_USN_JOURNAL == 0x000900BB
        assert FSCTL_QUERY_USN_JOURNAL == 0x000900F4

        enum_in = pack_mft_enum_data_v0(start_frn=100, low_usn=0, high_usn=999999)
        assert len(enum_in) == 24
        assert struct.unpack("<Qqq", enum_in) == (100, 0, 999999)

        read_in = pack_read_usn_journal_data_v0(start_usn=4096, usn_journal_id=0x1122334455667788)
        assert len(read_in) == 40
        start_usn, _mask, _close, _to, _wait, jid = struct.unpack("<qIIQQQ", read_in)
        assert start_usn == 4096
        assert jid == 0x1122334455667788

        jdata = UsnJournalData(
            usn_journal_id=0xCAFEBABE00000001,
            first_usn=1024,
            next_usn=65536,
            lowest_valid_usn=1024,
            max_usn=1 << 50,
            maximum_size=32 * 1024 * 1024,
            allocation_delta=4 * 1024 * 1024,
        )
        raw = jdata.to_bytes()
        assert len(raw) == 56
        assert UsnJournalData.from_bytes(raw) == jdata
        with pytest.raises(ValueError, match="truncated_usn_journal_data"):
            UsnJournalData.from_bytes(raw[:20])

    def test_usn_record_v2_roundtrip_unicode_and_buffer_parsing(self):
        ts = 1764840000.5
        ft = unix_to_filetime(ts)
        rec_dir = pack_usn_record_v2(
            file_reference_number=1001,
            parent_file_reference_number=5,
            file_name="Tài liệu",
            usn=8192,
            timestamp_filetime=ft,
            reason=USN_REASON_FILE_CREATE | USN_REASON_CLOSE,
            file_attributes=FILE_ATTRIBUTE_DIRECTORY,
        )
        rec_file = pack_usn_record_v2(
            file_reference_number=1002,
            parent_file_reference_number=1001,
            file_name="bản_vẽ_CAD_2026.dwg",
            usn=8256,
            timestamp_filetime=ft,
            reason=USN_REASON_FILE_CREATE | USN_REASON_CLOSE,
            file_attributes=0x20,
        )
        assert len(rec_dir) % 8 == 0
        assert len(rec_file) % 8 == 0

        parsed_one, nxt = parse_usn_record_v2(rec_dir, 0)
        assert nxt == len(rec_dir)
        assert parsed_one.file_name == "Tài liệu"
        assert parsed_one.is_dir is True
        assert parsed_one.major_version == 2
        assert abs(parsed_one.timestamp_unix - ts) < 1e-4

        enum_buf = pack_usn_buffer(2048, [rec_dir, rec_file], signed_cursor=False)
        cursor, records = parse_usn_buffer(enum_buf, signed_cursor=False)
        assert cursor == 2048
        assert len(records) == 2
        assert [r.file_name for r in records] == ["Tài liệu", "bản_vẽ_CAD_2026.dwg"]

        read_buf = pack_usn_buffer(16384, [rec_file], signed_cursor=True)
        next_usn, delta_recs = parse_usn_buffer(read_buf, signed_cursor=True)
        assert next_usn == 16384
        assert len(delta_recs) == 1
        assert delta_recs[0].file_reference_number == 1002

    def test_usn_record_v2_rejects_malformed_frames(self):
        good = bytearray(
            pack_usn_record_v2(
                file_reference_number=10,
                parent_file_reference_number=5,
                file_name="ok.py",
                usn=100,
            )
        )
        # Truncated header
        with pytest.raises(ValueError, match="truncated_usn_record_header"):
            parse_usn_record_v2(good[:40])

        # RecordLength exceeding buffer
        bad_len = bytearray(good)
        struct.pack_into("<I", bad_len, 0, len(good) + 32)
        with pytest.raises(ValueError, match="invalid_usn_record_length"):
            parse_usn_record_v2(bad_len)

        # Unsupported MajorVersion (e.g. V3 = 3)
        bad_ver = bytearray(good)
        struct.pack_into("<H", bad_ver, 4, 3)
        with pytest.raises(ValueError, match="unsupported_usn_major_version"):
            parse_usn_record_v2(bad_ver)

        # FileNameOffset < 60
        bad_off = bytearray(good)
        struct.pack_into("<H", bad_off, 58, 32)
        with pytest.raises(ValueError, match="invalid_usn_filename_offset"):
            parse_usn_record_v2(bad_off)

        # Odd UTF-16LE filename length
        bad_odd = bytearray(good)
        struct.pack_into("<H", bad_odd, 56, 5)
        with pytest.raises(ValueError, match="odd_utf16le_filename_length"):
            parse_usn_record_v2(bad_odd)

    def test_file_notify_information_parser_roundtrip(self):
        buf = pack_file_notify_buffer([
            (FILE_ACTION_ADDED, r"DEV\webSK\index.js"),
            (FILE_ACTION_MODIFIED, r"DEV\HR STA\server.py"),
            (FILE_ACTION_REMOVED, r"DRIVE\old.tmp"),
        ])
        events = parse_file_notify_buffer(buf)
        assert len(events) == 3
        assert events[0].action_name == "added"
        assert events[0].file_name == r"DEV\webSK\index.js"
        assert events[2].action_name == "removed"

    def test_usn_index_delta_path_reconstruction_and_cycle_guard(self):
        idx = UsnJournalIndex()
        idx.root = r"E:\\"
        raw_buf = pack_usn_buffer(
            999,
            [
                pack_usn_record_v2(
                    file_reference_number=100,
                    parent_file_reference_number=5,
                    file_name="DEV",
                    usn=10,
                    file_attributes=FILE_ATTRIBUTE_DIRECTORY,
                ),
                pack_usn_record_v2(
                    file_reference_number=200,
                    parent_file_reference_number=100,
                    file_name="webSK",
                    usn=20,
                    file_attributes=FILE_ATTRIBUTE_DIRECTORY,
                ),
                pack_usn_record_v2(
                    file_reference_number=300,
                    parent_file_reference_number=200,
                    file_name="server.js",
                    usn=30,
                ),
            ],
        )
        _, recs = parse_usn_buffer(raw_buf)
        summary = idx.ingest_usn_records(recs)
        assert summary["inserted"] == 3
        assert idx.resolve_path(300).endswith(os.path.join("DEV", "webSK", "server.js"))

        # Rename & delete delta
        delta_buf = pack_usn_buffer(
            40,
            [
                pack_usn_record_v2(
                    file_reference_number=300,
                    parent_file_reference_number=200,
                    file_name="server_v2.js",
                    usn=35,
                    reason=USN_REASON_RENAME_NEW_NAME | USN_REASON_CLOSE,
                ),
                pack_usn_record_v2(
                    file_reference_number=200,
                    parent_file_reference_number=100,
                    file_name="webSK",
                    usn=40,
                    reason=USN_REASON_FILE_DELETE | USN_REASON_CLOSE,
                    file_attributes=FILE_ATTRIBUTE_DIRECTORY,
                ),
            ],
            signed_cursor=True,
        )
        _, d_recs = parse_usn_buffer(delta_buf, signed_cursor=True)
        d_res = idx.ingest_usn_records(d_recs, apply_deletes=True)
        assert d_res["deleted"] == 1
        assert idx.last_usn == 40
        hits = idx.query("server_v2", mode="prefix")
        assert len(hits) == 1
        assert hits[0]["name"] == "server_v2.js"

        # Cycle guard (corrupt MFT loop 700 <-> 701 must terminate cleanly)
        loop_buf = pack_usn_buffer(
            50,
            [
                pack_usn_record_v2(file_reference_number=700, parent_file_reference_number=701, file_name="a", usn=45),
                pack_usn_record_v2(file_reference_number=701, parent_file_reference_number=700, file_name="b", usn=46),
            ],
        )
        _, loop_recs = parse_usn_buffer(loop_buf)
        idx.ingest_usn_records(loop_recs)
        resolved = idx.resolve_path(700)
        assert "a" in resolved

    def test_zero_privilege_fallback_delta_and_sub_5ms_query_under_4mib(self, tmp_path: Path):
        # Create realistic mini tree
        (tmp_path / "alpha").mkdir()
        (tmp_path / "beta").mkdir()
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").write_text("ignored", encoding="utf-8")
        f1 = tmp_path / "alpha" / "chimera_storage_core.py"
        f2 = tmp_path / "beta" / "local_relay_server.js"
        f1.write_text("print('v1')", encoding="utf-8")
        f2.write_text("console.log(1)", encoding="utf-8")

        class _DeniedClient(Win32UsnClient):
            def __init__(self) -> None:
                self._k32 = None

            def open_volume(self, drive_or_root):
                raise UsnElevationRequiredError("mocked_no_se_manage_volume")

        idx = UsnJournalIndex(max_ram_bytes=4 * 1024 * 1024)
        res1 = idx.scan_directory_fallback(tmp_path)
        assert res1["ok"] is True
        assert res1["mode"] == "scandir_fallback"
        assert res1["added"] == 4  # alpha, beta, f1, f2 (.git skipped)
        assert res1["memory_bytes"] < 4 * 1024 * 1024
        assert idx.stats()["subprocesses_spawned"] == 0

        # Modify f1, add f3, delete f2 -> verify delta accounting
        f1.write_text("print('v2_updated_longer')", encoding="utf-8")
        f2.unlink()
        f3 = tmp_path / "beta" / "new_blueprint.dwg"
        f3.write_bytes(b"AC1032")

        res2 = idx.scan_directory_fallback(tmp_path)
        assert res2["added"] == 1
        assert res2["modified"] == 1
        assert res2["removed"] == 1
        assert idx.query("local_relay") == []
        assert len(idx.query("new_blue", mode="prefix")) == 1
        assert len(idx.query("storage_core", mode="substring")) == 1

        # Verify elevation fallback path on drive root when mocked denied
        if os.name == "nt":
            idx_denied = UsnJournalIndex(max_ram_bytes=256 * 1024, max_entries=64)
            # Use max_depth=0 so scanning a drive root is instant and bounded
            fb_res = idx_denied.index_volume(f"{tmp_path.drive}\\", client=_DeniedClient(), max_depth=0)
            assert fb_res["ok"] is True
            assert fb_res["mode"] == "scandir_fallback"
            assert fb_res["elevation_required"] is True

        # Performance + hard 4 MiB ceiling test on 6,000 synthetic USN entries
        perf_idx = UsnJournalIndex(max_ram_bytes=4 * 1024 * 1024, max_entries=10_000)
        batch = [
            pack_usn_record_v2(
                file_reference_number=10_000 + i,
                parent_file_reference_number=5,
                file_name=f"module_{i:05d}_storage_widget.py",
                usn=i + 1,
            )
            for i in range(6000)
        ]
        _, recs = parse_usn_buffer(pack_usn_buffer(99999, batch))
        perf_idx.ingest_usn_records(recs)
        assert perf_idx.estimated_memory_bytes() <= 4 * 1024 * 1024

        # Warm sorted index, then time prefix + substring query (< 5 ms target)
        _ = perf_idx.query("module_0599", mode="prefix")
        t0 = time.perf_counter()
        p_hits = perf_idx.query("module_0599", mode="prefix", limit=20)
        prefix_ms = (time.perf_counter() - t0) * 1000.0
        assert len(p_hits) == 10
        assert prefix_ms < 5.0

        t1 = time.perf_counter()
        s_hits = perf_idx.query("05999_storage", mode="substring", limit=10)
        sub_ms = (time.perf_counter() - t1) * 1000.0
        assert len(s_hits) == 1
        assert sub_ms < 5.0

        # Tight memory budget enforces truncation cleanly
        tiny_idx = UsnJournalIndex(max_ram_bytes=64 * 1024, max_entries=10_000)
        tiny_idx.ingest_usn_records(recs)
        assert tiny_idx.estimated_memory_bytes() <= 64 * 1024
        assert tiny_idx.stats()["truncated"] is True

        manifest = build_search_indexer_retirement_manifest()
        assert manifest["auto_activated"] is False
        assert manifest["dry_run"] is True
        assert len(manifest["rollback_steps"]) == 2


# ===========================================================================
# 2. 64 KiB SharedMemoryHyperBus & SqliteWalOptimizer Tests
# ===========================================================================


class TestShmHyperBusAndSqliteWal:
    def test_cross_handle_64kib_shm_read_write_and_events(self, tmp_path: Path):
        assert BUS_SIZE_BYTES == 65536
        assert BUS_HEADER_SIZE + BUS_SLOT_COUNT * BUS_SLOT_SIZE == 65536
        bus_name = rf"Local\ChimeraHyperBusTest_{os.getpid()}_{uuid.uuid4().hex[:8]}"

        with (
            SharedMemoryHyperBus(bus_name, create_fresh=True, shm_dir=tmp_path) as writer,
            SharedMemoryHyperBus(bus_name, create_fresh=False, shm_dir=tmp_path) as reader,
        ):
            assert reader.generation() == 0
            pub1 = writer.publish("quota", {"pct_remaining": 84.5, "tier": "ok"})
            assert pub1["generation"] == 1
            assert reader.generation() == 1

            pub2 = writer.publish("health", {"rss_mib": 31.5, "nvme_active_pct": 12.0}, compress=True)
            assert pub2["generation"] == 2

            pub3 = writer.publish("heartbeat", {"pid": os.getpid(), "alive": True}, also_ring=True)
            assert pub3["generation"] == 3

            ev = writer.push_event("mcp_tick", {"tool": "chimera_bootstrap", "ms": 14.2})
            assert ev["generation"] == 4

            # Independent handle reads exact updated payloads from RAM
            q_slot = reader.read("quota")
            assert q_slot is not None
            assert q_slot["payload"] == {"pct_remaining": 84.5, "tier": "ok"}
            assert q_slot["generation"] == 1

            h_slot = reader.read("health")
            assert h_slot is not None
            assert h_slot["payload"]["rss_mib"] == 31.5

            all_ch = reader.read_all()
            assert set(all_ch.keys()) == {"quota", "health", "heartbeat"}

            events = reader.read_events(since_gen=2)
            assert [e["channel"] for e in events] == ["heartbeat", "mcp_tick"]
            assert [e["generation"] for e in events] == [3, 4]

            # Updating an existing channel reuses its slot rather than leaking slots
            pub_u = writer.publish("quota", {"pct_remaining": 81.0, "tier": "ok"})
            assert pub_u["slot_index"] == pub1["slot_index"]
            assert reader.read("quota")["payload"]["pct_remaining"] == 81.0

            # Integrity report clean
            report = reader.verify_integrity()
            assert report["ok"] is True
            assert report["header_ok"] is True
            assert report["valid_channels"] == 3
            assert report["valid_events"] == 2
            assert report["corrupt_slots"] == []

            # Oversized payload rejected cleanly
            with pytest.raises(ValueError, match="payload_too_large"):
                writer.publish("quota", b"X" * (MAX_SLOT_PAYLOAD_BYTES + 1))

    def test_shm_crc32_seqlock_and_header_corruption_rejection(self, tmp_path: Path):
        bus_name = rf"Local\ChimeraHyperBusCorrupt_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with (
            SharedMemoryHyperBus(bus_name, create_fresh=True, shm_dir=tmp_path) as writer,
            SharedMemoryHyperBus(bus_name, create_fresh=False, shm_dir=tmp_path) as reader,
        ):
            pub = writer.publish("quota", {"remaining": 90})
            slot_idx = pub["slot_index"]
            raw = writer.raw_buffer()

            # 1) Flip a byte inside slot payload -> CRC32 mismatch rejected!
            payload_byte_pos = BUS_HEADER_SIZE + slot_idx * BUS_SLOT_SIZE + SLOT_HEADER_SIZE + 2
            orig = raw[payload_byte_pos]
            raw[payload_byte_pos] = orig ^ 0xFF
            with pytest.raises(CorruptSlotError, match="slot_crc32_mismatch"):
                reader.read("quota", strict=True)
            audit = reader.verify_integrity()
            assert audit["ok"] is False
            assert audit["corrupt_slots"][0]["slot_index"] == slot_idx

            # Restore byte and confirm clean again
            raw[payload_byte_pos] = orig
            assert reader.verify_integrity()["ok"] is True

            # 2) Corrupt seqlock (odd seq_begin simulating torn write) -> rejected!
            slot_base = BUS_HEADER_SIZE + slot_idx * BUS_SLOT_SIZE
            (seq_orig,) = struct.unpack_from("<Q", raw, slot_base)
            raw[slot_base : slot_base + 8] = struct.pack("<Q", seq_orig | 1)
            with pytest.raises(CorruptSlotError, match="slot_torn_write"):
                reader.read("quota", strict=True)
            raw[slot_base : slot_base + 8] = struct.pack("<Q", seq_orig)

            # 3) Corrupt global header magic/CRC -> rejected!
            raw[0] = ord("X")
            with pytest.raises(CorruptBusError, match="invalid_bus_magic"):
                reader.read_header()
            hdr_audit = reader.verify_integrity()
            assert hdr_audit["ok"] is False
            assert hdr_audit["header_ok"] is False

    def test_sqlite_wal_optimizer_pragmas_audit_and_consolidation_plan(self, tmp_path: Path, monkeypatch):
        db1 = tmp_path / "chimera_dir" / "vault_state.sqlite"
        db2 = tmp_path / "ops_dir" / "flight_telemetry.sqlite"
        db3 = tmp_path / "ops_dir" / "mnemosyne_index.sqlite"
        db4 = tmp_path / "cloud_dir" / "synced_notes.db"
        for p in (db1, db2, db3, db4):
            p.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(p))
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT);")
            conn.execute("INSERT INTO items (val) VALUES ('alpha'), ('beta');")
            conn.commit()
            conn.close()

        opt = SqliteWalOptimizer(dev_drive_root=tmp_path / "V_devdrive")

        # Dry-run apply_pragmas does not mutate journal_mode
        dry = opt.apply_pragmas(db1, dry_run=True)
        assert dry["ok"] is True
        assert dry["dry_run"] is True
        assert dry["applied"] is False

        # Live apply_pragmas on temp SQLite DB verifies all 5 pragmas
        res = opt.apply_pragmas(db1, dry_run=False)
        assert res["ok"] is True
        assert res["verified"] is True
        assert res["after"]["journal_mode"] == "wal"
        assert res["after"]["synchronous"] == 1
        assert res["after"]["temp_store"] == 2
        assert res["after"]["mmap_size"] == 67108864
        assert res["after"]["wal_autocheckpoint"] == 1000

        # Confirm WAL mode persisted on disk via fresh connection
        audit1 = opt.audit_database(db1)
        assert audit1["ok"] is True
        assert audit1["wal_enabled"] is True
        assert audit1["tables_count"] == 1

        # Audit scattered daemon DBs & build dry-run Dev Drive consolidation plan
        full_audit = opt.audit_daemon_databases([tmp_path / "chimera_dir", tmp_path / "ops_dir", tmp_path / "cloud_dir"])
        assert full_audit["db_count"] == 4
        assert full_audit["scattered_roots_count"] == 3
        assert full_audit["needs_consolidation"] is True

        if os.name == "nt":
            monkeypatch.setattr(
                cloud_sync,
                "endpoint_scope",
                lambda p: "cloud" if "cloud_dir" in str(p) else "local",
            )
        plan = opt.plan_devdrive_consolidation(audit_report=full_audit)
        assert plan["ok"] is True
        assert plan["auto_activated"] is False
        assert plan["dry_run"] is True
        assert plan["executed"] is False
        assert plan["target_db_count"] <= 3
        assert len(plan["rollback_steps"]) >= 3
        if os.name == "nt":
            assert len(plan["skipped_cloud"]) == 1
            assert plan["skipped_cloud"][0]["reason"] == "sync_dam"


# ===========================================================================
# 3. ReFS Teleport + RAM-Sponge Safety Gates + svhome Airlock Tests
# ===========================================================================


class TestRamSpongeTeleportAndSvhomeAirlock:
    def test_devdrive_teleport_plan_refuses_sync_dam_and_defaults_dry_run(self, tmp_path: Path):
        hot_dir = tmp_path / "DEV" / "webSK"
        (hot_dir / "node_modules" / "pkg").mkdir(parents=True)
        (hot_dir / "index.js").write_text("console.log('ok');", encoding="utf-8")
        (hot_dir / "node_modules" / "pkg" / "a.js").write_text("module.exports={};", encoding="utf-8")

        cloud_dir = tmp_path / "OneDrive - Stargroup" / "Archive"
        cloud_dir.mkdir(parents=True)
        (cloud_dir / "doc.txt").write_text("synced", encoding="utf-8")

        unknown_dir = tmp_path / "DEV" / "uncertain_root"
        unknown_dir.mkdir(parents=True)

        def fake_scope(p: Path) -> str:
            s = str(p)
            if "OneDrive" in s:
                return "cloud"
            if "uncertain_root" in s:
                return "unknown"
            return "local"

        planner = DevDriveTeleportPlan(
            dev_drive_root=tmp_path / "V_tier",
            ops_dir=tmp_path / "ops",
            min_dev_drive_free_gb=0.0,
            allow_same_volume=True,
            scope_fn=fake_scope,
        )
        plan = planner.plan([hot_dir, cloud_dir, unknown_dir], discover_deps=True)
        assert plan["ok"] is True
        assert plan["auto_activated"] is False
        assert plan["dry_run"] is True
        assert plan["executed"] is False

        approved_srcs = [Path(a["src"]).resolve() for a in plan["approved"]]
        assert hot_dir.resolve() in approved_srcs
        assert (hot_dir / "node_modules").resolve() in approved_srcs
        assert len(plan["rollback_manifest"]) == len(plan["approved"])

        rejected_reasons = {Path(r["src"]).name: r["reason"] for r in plan["rejected"]}
        assert rejected_reasons["Archive"] == "sync_dam"
        assert rejected_reasons["uncertain_root"] == "sync_dam"

        # execute() without confirm_live=True MUST stay dry-run (0 live mutations)
        safe_exec = planner.execute([hot_dir], dry_run=False, confirm_live=False)
        assert safe_exec["executed"] is False
        assert not (tmp_path / "V_tier").exists()

    def test_ram_sponge_hard_cap_shadow_mode_and_safety_rejections(self, tmp_path: Path):
        # 1) Reject auto_activated=True and cap > 4.0 GiB or <= 0
        with pytest.raises(ValueError, match="law6_violation"):
            RamSpongeController(cap_gib=2.0, auto_activated=True)
        with pytest.raises(ValueError, match="exceeds_hard_cap_4gib"):
            RamSpongeController(cap_gib=4.01)
        with pytest.raises(ValueError, match="must_be_positive"):
            RamSpongeController(cap_gib=0.0)

        ctrl = RamSpongeController(
            cap_gib=RAM_SPONGE_HARD_CAP_GIB,
            host_free_ram_gib=15.1,
            scope_fn=lambda p: "cloud" if "CloudMounted" in str(p) else "local",
        )
        assert ctrl.auto_activated is False
        assert ctrl.mode == "shadow"

        # 2) Prepare forbidden targets
        git_repo = tmp_path / "my_repo"
        (git_repo / ".git").mkdir(parents=True)
        (git_repo / "Cache").mkdir()  # Even a Cache dir INSIDE a git repo must be rejected!

        src_dir = tmp_path / "project" / "src"
        src_dir.mkdir(parents=True)
        (src_dir / "main.py").write_text("print(1)", encoding="utf-8")

        disguised_src_cache = tmp_path / "sneaky" / "Cache"
        disguised_src_cache.mkdir(parents=True)
        (disguised_src_cache / "module.ts").write_text("export const x = 1;", encoding="utf-8")

        sqlite_truth = tmp_path / "Tquota" / "runtime-data"
        sqlite_truth.mkdir(parents=True)
        (sqlite_truth / "usage.sqlite").write_bytes(b"SQLite format 3\x00")

        disguised_sqlite_cache = tmp_path / "sneaky2" / "Cache"
        disguised_sqlite_cache.mkdir(parents=True)
        (disguised_sqlite_cache / "state.sqlite").write_bytes(b"SQLite format 3\x00")

        onedrive_cache = tmp_path / "OneDrive - Stargroup" / "Cache"
        onedrive_cache.mkdir(parents=True)

        cloud_mounted_cache = tmp_path / "CloudMounted" / "Cache"
        cloud_mounted_cache.mkdir(parents=True)

        arbitrary_dir = tmp_path / "my_important_notes"
        arbitrary_dir.mkdir(parents=True)

        assert ctrl.register_target(git_repo)["reason"] == "git_repo_forbidden"
        assert ctrl.register_target(git_repo / ".git")["reason"] == "git_repo_forbidden"
        assert ctrl.register_target(git_repo / "Cache")["reason"] == "git_repo_forbidden"
        assert ctrl.register_target(src_dir)["reason"] == "source_code_forbidden"
        assert ctrl.register_target(disguised_src_cache)["reason"] == "source_code_forbidden"
        assert ctrl.register_target(sqlite_truth)["reason"] == "sqlite_truth_forbidden"
        assert ctrl.register_target(disguised_sqlite_cache)["reason"] == "sqlite_truth_forbidden"
        assert ctrl.register_target(onedrive_cache)["reason"] == "onedrive_or_cloud_root_forbidden"
        assert ctrl.register_target(cloud_mounted_cache)["reason"] == "cloud_sync_root_forbidden"
        assert ctrl.register_target(arbitrary_dir)["reason"] == "not_in_volatile_cache_allowlist"
        assert ctrl.allocated_mib == 0.0

        # 3) Pure volatile cache targets are accepted up to <= 4.0 GiB cap
        chrome_cache = tmp_path / "Chrome" / "Default" / "Cache"
        code_cache = tmp_path / "Edge" / "Default" / "Code Cache"
        gpu_cache = tmp_path / "App" / "GPUCache"
        build_tmp = tmp_path / "forge" / "TEMP"
        scratch_dir = tmp_path / "forge" / "build-scratch"
        for d in (chrome_cache, code_cache, gpu_cache, build_tmp, scratch_dir):
            d.mkdir(parents=True)

        assert ctrl.register_target(chrome_cache, estimated_mb=1024.0)["allowed"] is True
        assert ctrl.register_target(code_cache, estimated_mb=1024.0)["allowed"] is True
        assert ctrl.register_target(gpu_cache, estimated_mb=512.0)["allowed"] is True
        assert ctrl.register_target(build_tmp, estimated_mb=1024.0)["allowed"] is True
        # 3584 MiB allocated; requesting another 1024 MiB would hit 4608 MiB > 4096 MiB -> rejected!
        over = ctrl.register_target(scratch_dir, estimated_mb=1024.0)
        assert over["allowed"] is False
        assert over["reason"] == "exceeds_ram_sponge_cap_gib"
        # Fits within remaining 512 MiB -> accepted!
        assert ctrl.register_target(scratch_dir, estimated_mb=512.0)["allowed"] is True
        assert ctrl.allocated_mib == 4096.0

        # 4) Low host RAM headroom gate
        tight_host = RamSpongeController(cap_gib=4.0, host_free_ram_gib=8.5, scope_fn=lambda _: "local")
        tight_verdict = tight_host.register_target(chrome_cache, estimated_mb=1024.0)
        assert tight_verdict["allowed"] is False
        assert tight_verdict["reason"] == "insufficient_host_ram_headroom"

        # 5) NVMe write-amplification savings & Shadow manifest
        manifest = ctrl.build_shadow_manifest(observed_nvme_write_gb=15.0, window_minutes=25.0)
        assert manifest["auto_activated"] is False
        assert manifest["mode"] == "shadow"
        savings = manifest["nvme_write_amp_savings"]
        assert savings["baseline_logical_gb_per_hour"] == 36.0
        assert savings["logical_gb_saved_per_hour"] > 15.0
        assert savings["nand_physical_gb_saved_per_hour"] == round(savings["logical_gb_saved_per_hour"] * 3.0, 2)
        assert savings["annual_tbw_saved"] > 10.0
        assert len(manifest["rollback_steps"]) >= 3

    def test_svhome_cloud_airlock_enforces_law3_peer_guard_bounds(self):
        # Law 3 hard fuse violations MUST raise ValueError
        with pytest.raises(ValueError, match="law3_violation:min_free_ram_gib"):
            SvhomeCloudAirlockSpec(min_free_ram_gib=LAW3_MIN_FREE_RAM_GIB - 0.1)
        with pytest.raises(ValueError, match="law3_violation:max_load1"):
            SvhomeCloudAirlockSpec(max_load1=LAW3_MAX_LOAD1 + 0.1)
        with pytest.raises(ValueError, match="law3_violation:max_temp_c"):
            SvhomeCloudAirlockSpec(max_temp_c=LAW3_MAX_TEMP_C + 0.5)
        with pytest.raises(ValueError, match="law3_violation:min_free_disk_gib"):
            SvhomeCloudAirlockSpec(min_free_disk_gib=LAW3_MIN_FREE_DISK_GIB - 1.0)
        with pytest.raises(ValueError, match="law3_violation:cgroup_memory_max_mib"):
            SvhomeCloudAirlockSpec(cgroup_memory_max_mib=2048)
        with pytest.raises(ValueError, match="law3_violation:io_write_bps"):
            SvhomeCloudAirlockSpec(io_write_bps=LAW3_MAX_IO_WRITE_BPS + 1)
        with pytest.raises(ValueError, match="law6_violation"):
            SvhomeCloudAirlockSpec(auto_deploy=True)

        spec = SvhomeCloudAirlockSpec(
            min_free_ram_gib=2.5,
            max_load1=1.8,
            max_temp_c=70.0,
            min_free_disk_gib=15.0,
        )
        # Rejects non-archive multi-editor folder & unsafe sources
        with pytest.raises(ValueError, match="conflict_guard"):
            spec.add_archive_folder(r"E:\DRIVE\LiveShared", "LiveShared", archive_only=False)
        with pytest.raises(ValueError, match="unsafe_archive_source"):
            spec.add_archive_folder(r"C:\Windows\System32", "Sys", archive_only=True)

        spec.add_archive_folder(r"E:\DRIVE\ColdArchive\2024_Projects", "ColdArchive/2024_Projects")
        manifest = spec.build_manifest(dry_run=True)

        assert manifest["auto_activated"] is False
        assert manifest["require_operator_approval"] is True
        assert manifest["deployed"] is False
        assert manifest["dry_run"] is True

        # peer_guard policy matches Law 3 bounds
        pg = manifest["peer_guard_policy"]
        assert pg["ram_reserve_mib"] >= 2560
        assert pg["max_load1"] <= 1.8
        assert pg["max_temp_c"] <= 70.0
        assert pg["require_io_cap"] is True

        # systemd cgroup v2 unit enforces all limits + peer_guard ExecCondition
        unit = manifest["systemd_service"]
        assert "MemoryHigh=" in unit
        assert "MemoryMax=384M" in unit
        assert "MemorySwapMax=0" in unit
        assert "CPUQuota=40%" in unit
        assert "IOWriteBandwidthMax=" in unit
        assert "KillMode=control-group" in unit
        assert "peer_guard" in unit and "assess" in unit

        # rclone command defaults to --dry-run and excludes CAD/Office lock files
        rcmd = manifest["rclone_commands"][0]
        assert "--dry-run" in rcmd
        assert "*.dwl" in rcmd
        assert "*.tmp" in rcmd
        assert "~$*" in rcmd

        # merkle_sync plan & rollback commands present
        assert manifest["merkle_sync_plans"][0]["transport"] == "chimera_tp.merkle_sync.merkle_beam_sync"
        assert any("disable --now" in cmd for cmd in manifest["rollback_commands"])


# ===========================================================================
# 4. Law 7 Zero-Boot-RSS Lazy-Import & Zero-Subprocess Constitutional Audit
# ===========================================================================


class TestLaw7ZeroBootRssAndHygiene:
    def test_zero_boot_rss_no_eager_import_on_chimera_tp(self):
        code = (
            "import json, sys, chimera_tp, chimera_tp.platform; "
            "loaded = [m for m in ("
            "'chimera_tp.platform.usn_journal_index', "
            "'chimera_tp.platform.shm_spine', "
            "'chimera_tp.platform.ram_sponge'"
            ") if m in sys.modules]; "
            "print(json.dumps({'loaded': loaded}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=15.0,
            creationflags=_NO_WINDOW,
        )
        assert proc.returncode == 0, proc.stderr
        assert '"loaded": []' in proc.stdout

    def test_storage_spine_modules_spawn_zero_subprocesses_and_respect_law2(self):
        repo_root = Path(__file__).resolve().parents[1]
        modules = [
            repo_root / "chimera_tp" / "platform" / "usn_journal_index.py",
            repo_root / "chimera_tp" / "platform" / "shm_spine.py",
            repo_root / "chimera_tp" / "platform" / "ram_sponge.py",
        ]
        forbidden_tokens = ("PROCTHROTTLEMAX", "NtSuspendProcess", "EmptyWorkingSet", "0xF00")
        for mod_path in modules:
            src = mod_path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(mod_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all(a.name != "subprocess" for a in node.names), f"subprocess import in {mod_path.name}"
                elif isinstance(node, ast.ImportFrom):
                    assert node.module != "subprocess", f"subprocess import in {mod_path.name}"
            for tok in forbidden_tokens:
                assert tok not in src, f"Law 2 forbidden token {tok} found in {mod_path.name}"
