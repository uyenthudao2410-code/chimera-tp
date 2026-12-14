"""Scoped Mirage write-back and recovery while Windows Cloud Files owns an endpoint."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase, main, skipUnless
from unittest.mock import Mock, patch

from chimera_tp.platform import cloud_sync
from chimera_tp.platform.hyper_desk import HyperDeskEngine
from chimera_tp.platform.phantom_silicon import NvmeMirageEngine, _create_junction, _remove_junction_only


class CloudSyncDamTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "dev" / "project"
        self.src.mkdir(parents=True)
        self.file = self.src / "drawing.txt"
        self.file.write_text("original", encoding="utf-8")
        self.busy = False
        self.kwargs = {"ops_dir": self.root / "ops", "tier_root": self.root / "tier",
                       "min_nvme_free_gb": 0, "allow_same_volume": True,
                       "cloud_io_busy": lambda: self.busy}
        self.mirage = NvmeMirageEngine(**self.kwargs)

    def promote(self):
        result = self.mirage.promote(self.src)
        self.assertTrue(result.get("promoted"), result)
        return Path(result["cold_target"])

    def test_cloud_and_unknown_block_before_scan_or_move(self):
        self.busy = True
        for scope in ("cloud", "unknown"):
            with self.subTest(scope=scope), patch.object(cloud_sync, "endpoint_scope", return_value=scope), patch(
                "chimera_tp.platform.phantom_silicon._dir_stats", side_effect=AssertionError
            ):
                result = self.mirage.promote(self.src)
                self.assertFalse(result["ok"])
                self.assertEqual(result["scope"], scope)
                self.assertTrue(result["deferred"])
                self.assertFalse(self.mirage.tier_root.exists())

    def test_local_endpoints_continue_while_working(self):
        self.busy = True
        with patch.object(cloud_sync, "endpoint_scope", return_value="local"):
            cold = self.promote()
            self.file.write_text("new drawing", encoding="utf-8")
            result = self.mirage.sync_back(self.src)
            self.assertEqual((result["synced_count"], result["deferred_count"]), (1, 0))
            self.assertEqual((cold / self.file.name).read_text(), "new drawing")
            self.assertTrue(self.mirage.demote(self.src)["ok"])

    def test_restart_and_idle_retry_preserve_pending_edits_before_demote(self):
        cold = self.promote()
        self.file.write_text("authoritative edit", encoding="utf-8")
        self.busy = True
        scopes = lambda path: "cloud" if path == cold else "local"
        with patch.object(cloud_sync, "endpoint_scope", side_effect=scopes):
            first = self.mirage.sync_back(self.src)
            self.assertFalse(first["ok"])
            self.assertTrue(first["results"][0]["retry_persisted"])
            self.assertEqual((first["synced_count"], first["deferred_count"]), (0, 1))
            self.assertEqual((cold / self.file.name).read_text(), "original")
            restored = NvmeMirageEngine(**self.kwargs)
            self.assertEqual(restored.cloud_sync_status()["pending_count"], 1)
            self.assertTrue(restored.demote(self.src)["deferred"])
            self.busy = False
            with patch("chimera_tp.platform.phantom_silicon._sync_diff_tree", side_effect=OSError("busy")):
                self.assertFalse(restored.sync_back(pending_only=True)["ok"])
            self.assertEqual(restored.cloud_sync_status()["pending_count"], 1)
            self.assertTrue(restored.sync_back(pending_only=True)["ok"])
            self.assertEqual((cold / self.file.name).read_text(), "authoritative edit")
            self.assertEqual(restored.sync_back(pending_only=True)["synced_count"], 0)
            self.assertTrue(restored.demote(self.src)["ok"])
            self.assertEqual(self.file.read_text(), "authoritative edit")

    def test_retry_does_not_replace_an_existing_unregistered_hot_copy(self):
        planned = self.mirage.promote(self.src, dry_run=True)
        target = Path(planned["nvme_target"])
        target.mkdir(parents=True)
        marker = target / "recovered.txt"
        marker.write_text("recover me", encoding="utf-8")
        refused = self.mirage.promote(self.src)
        self.assertEqual(refused.get("error"), "nvme_target_exists")
        self.assertEqual(marker.read_text(), "recover me")
        self.assertEqual(self.file.read_text(), "original")

    def test_simultaneous_promotion_installs_only_one_junction(self):
        ready = Barrier(2)
        def start():
            ready.wait(timeout=5)
            return self.mirage.promote(self.src)
        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = [executor.submit(start) for _ in range(2)]
            results = [attempt.result(timeout=10) for attempt in attempts]
        self.assertEqual(sum(bool(row.get("promoted")) for row in results), 1, results)
        self.assertEqual(sum(bool(row.get("already_promoted")) for row in results), 1, results)
        self.assertEqual(self.mirage.status()["promoted_count"], 1)
        self.assertTrue(self.mirage.demote(self.src)["ok"])
        self.assertEqual(self.file.read_text(), "original")

    @skipUnless(os.name == "posix", "Python differential copy uses POSIX timestamps")
    def test_final_copy_detects_subsecond_changes_and_keeps_junction_on_error(self):
        stamp = 1700000000000000000
        os.utime(self.file, ns=(stamp, stamp))
        cold = self.promote()
        self.file.write_text("replaced", encoding="utf-8")
        os.utime(self.file, ns=(stamp + 250000000, stamp + 250000000))
        with patch("chimera_tp.platform.phantom_silicon.shutil.copy2",
                   side_effect=OSError("target unavailable")):
            self.assertFalse(self.mirage.demote(self.src)["ok"])
        self.assertTrue(self.src.is_symlink())
        self.assertEqual((cold / self.file.name).read_text(), "original")
        self.assertTrue(self.mirage.demote(self.src)["ok"])
        self.assertEqual(self.file.read_text(), "replaced")

    def test_lexical_and_resolved_paths_and_failed_probe(self):
        cloud = self.root / "user-drive"
        cloud.mkdir()
        alias = self.root / "alias"
        self.assertTrue(_create_junction(alias, cloud))
        self.addCleanup(_remove_junction_only, alias)
        outside = cloud / "linked-work"
        self.assertTrue(_create_junction(outside, self.src))
        self.addCleanup(_remove_junction_only, outside)
        for path in (alias / "future", outside / "new"):
            with patch.object(cloud_sync, "_root_hresult",
                              side_effect=lambda p: 0 if p == cloud else 0x80070186):
                self.assertEqual(cloud_sync.endpoint_scope(path), "cloud")
        with patch.object(cloud_sync, "_root_hresult", side_effect=OSError("unavailable")):
            self.assertEqual(cloud_sync.endpoint_scope(self.root), "unknown")
        with patch.object(cloud_sync, "_root_hresult",
                          side_effect=lambda p: 0x80070003 if not p.exists() else 0x80070186):
            self.assertEqual(cloud_sync.endpoint_scope(self.root / "planned" / "dir"), "local")

    @skipUnless(os.name == "nt", "Windows Aether governor")
    def test_aether_never_manages_sync_processes_even_on_release(self):
        governor = Mock()
        engine = HyperDeskEngine(ops_dir=self.root / "aether", host_governor=governor)
        self.addCleanup(engine.close)
        self.assertTrue(engine.aether_active)
        # No pending copies. An active sync client alone must never engage the dam.
        with patch("chimera_tp.platform.hyper_desk._snapshot_processes",
                   side_effect=AssertionError("Aether must only inspect Mirage")):
            for idle, held in ((None, True), (0.0, True), (119.9, True), (120.0, False), (500.0, False)):
                with self.subTest(idle=idle):
                    governor.get_idle_seconds.return_value = idle
                    status = engine.apply_sync_dam(suspend=True)
                    self.assertEqual(status["interactive_hold"], held)
                    self.assertEqual((status["throttled"], status["suspended"]), (0, 0))
                    self.assertFalse(engine.get_autonomic_status()["dam_engaged"])
                    self.assertIsNone(engine._cloud_retry)
            governor.get_idle_seconds.return_value = 0.0
            with patch.object(engine.mirage, "cloud_sync_status", return_value={"pending_count": 1}):
                engine.apply_sync_dam()
                self.assertTrue(engine.get_autonomic_status()["dam_engaged"])
                engine.apply_sync_dam(release=True, dry_run=True)
                self.assertTrue(engine.get_autonomic_status()["dam_engaged"])
                self.assertFalse(engine.apply_sync_dam(release=True)["interactive_hold"])
                self.assertFalse(engine.get_autonomic_status()["dam_engaged"])
                self.assertIsNone(engine._cloud_retry)

    @skipUnless(os.name == "nt", "Windows Aether governor")
    def test_autonomic_tick_releases_only_requested_copies_after_idle(self):
        governor = Mock()
        governor.get_idle_seconds.return_value = 0.0
        engine = HyperDeskEngine(ops_dir=self.root / "aether", host_governor=governor)
        self.addCleanup(engine.close)
        self.kwargs["cloud_io_busy"] = engine._hold_cloud_io
        engine.mirage = self.mirage = NvmeMirageEngine(**self.kwargs)
        with patch.object(cloud_sync, "endpoint_scope", return_value="local"):
            cold = self.promote()
        self.file.write_text("pending edit from worker", encoding="utf-8")
        new = self.src.parent / "other"
        new.mkdir()
        with patch.object(cloud_sync, "endpoint_scope", return_value="local"):
            second = self.mirage.promote(new)
            self.assertTrue(second["promoted"])
        with patch.object(cloud_sync, "endpoint_scope", return_value="cloud"):
            self.assertEqual(self.mirage.sync_back(self.src)["deferred_count"], 1)
            status = engine.apply_sync_dam()
            self.assertTrue(status["interactive_hold"])
            self.assertTrue(engine.get_autonomic_status()["dam_engaged"])
            governor.get_idle_seconds.return_value = 121.0
            with patch.object(engine, "apply_soft_batch_shield", return_value={}), patch.object(
                engine, "gentle_idle_ws_trim", return_value={}
            ), patch.object(engine, "reap_orphan_conhosts", return_value={}), patch.object(
                engine, "_self_preserve_daemon_ram", return_value=None
            ):
                dry = engine.autonomic_tick_once(force_orphan=True, dry_run=True)
                self.assertEqual(dry["sync_dam"]["pending_count"], 1)
                self.assertIsNone(engine._cloud_retry)
                actual = engine.autonomic_tick_once(force_orphan=True)
            self.assertFalse(actual["sync_dam"]["interactive_hold"])
            engine._cloud_retry.join(timeout=10)
            self.assertFalse(engine._cloud_retry.is_alive())
            entries = json.loads(self.mirage.state_path.read_text())["entries"]
            self.assertEqual(entries[str(new).lower()]["sync_count"], 0)
            self.assertEqual((cold / self.file.name).read_text(), "pending edit from worker")
            self.assertEqual(engine.apply_sync_dam()["pending_count"], 0)


if __name__ == "__main__":
    main()
