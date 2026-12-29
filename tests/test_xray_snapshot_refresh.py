"""Fresh symbol queries after editor writes, including MCP responses and shared snapshots."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from chimera_tp.omega_spine import csharp_xray as xray
from chimera_tp.omega_spine.source_blocks import BLOCK_BYTES


class SnapshotRefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        self.src = self.root / "lib"
        self.src.mkdir(parents=True)
        self.target = self.src / "leaf.py"
        self.edit(1)
        self.enterContext(patch.object(xray, "_REPO_CACHE_MIN_FILES", 1))
        self.addCleanup(xray.trim_xray_caches, force=True)

    def edit(self, number):
        self.target.write_text(f"def my_leaf():\n    return {number}\n", encoding="utf-8")

    def bundle(self):
        return xray.surgical_bundle(self.root, "my_leaf")

    def test_slow_capture_gets_a_full_idle_window_and_refresh_still_proves_bytes(self):
        # A large snapshot can take longer to read than the cache idle TTL.
        # Simulate that delay without relying on host load or sleeping.
        now = [10.0]
        ttl = xray._REPO_CACHE_TTL_S
        capture = xray._read_repo_snapshot

        def slow_capture(*args):
            result = capture(*args)
            now[0] += ttl + 1
            return result

        with patch.object(xray.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(xray, "_read_repo_snapshot", side_effect=slow_capture):
            first = xray._get_repo_snapshot(self.root)
            stamp = first["ts"]
            now[0] += ttl / 2
            second = xray._get_repo_snapshot(self.root)
            self.assertIs(second["revision"], first["revision"])
            self.assertIs(second["raw"], first["raw"])
            self.assertEqual(first["ts"], stamp, "existing readers must keep their snapshot")
            now[0] += ttl / 2
            third = xray._get_repo_snapshot(self.root)
            self.assertIs(third["revision"], first["revision"])
            self.edit(2)
            updated = xray._get_repo_snapshot(self.root)
            self.assertIsNot(updated["revision"], third["revision"])
            self.assertIn(b"return 2", updated["raw"][self.target])
            self.assertIn(b"return 1", first["raw"][self.target])
            now[0] += ttl + 1
            xray.trim_xray_caches()
            self.assertNotIn(str(self.root), xray._REPO_CACHE)
            self.assertIn(b"return 2", updated["raw"][self.target])

    def test_failed_revalidation_does_not_refresh_the_idle_window(self):
        now = [0.0]
        with patch.object(xray.time, "monotonic", side_effect=lambda: now[0]):
            first = xray._get_repo_snapshot(self.root)
            now[0] += xray._REPO_CACHE_TTL_S * 0.8
            with patch.object(xray, "_code_versions", side_effect=OSError("probe failed")):
                with self.assertRaisesRegex(OSError, "probe failed"):
                    xray._get_repo_snapshot(self.root)
            now[0] += xray._REPO_CACHE_TTL_S * 0.3
            current = xray._get_repo_snapshot(self.root)
            self.assertIsNot(first["revision"], current["revision"])

    def test_old_snapshot_cannot_publish_outline_under_new_file_version(self):
        old = xray._get_repo_snapshot(self.root)
        self.edit(2222)
        historical = xray._outline_entry(self.target, snapshot=old["raw"])
        self.assertIn("return 1", historical.source_text())
        self.assertIn("return 2222", xray._outline_entry(self.target).source_text())
        self.assertIs(xray._outline_entry(self.target, snapshot=old["raw"]), historical)

    def test_captured_source_survives_deletion_and_explicit_bytes_do_not_mask_disk(self):
        old = xray._get_repo_snapshot(self.root)
        xray._outline_entry(self.target, raw_bytes=b"def fake(): pass\n")
        self.assertIn("my_leaf", xray._outline_entry(self.target).source_text())
        self.target.unlink()
        self.assertIn("my_leaf", xray._outline_entry(self.target, snapshot=old["raw"]).source_text())
        self.assertFalse(xray._outline_entry(self.target).result["ok"])

    def test_refresh_reuses_unchanged_spilled_data_and_retires_deleted_paths(self):
        large = self.src / "large.js"
        data = b"//" + b"a" * (3 * BLOCK_BYTES)
        large.write_bytes(data)
        before = xray._get_repo_snapshot(self.root)
        self.assertIn("return 1", self.bundle()["definitions"][0]["body"])
        self.edit(333)
        caller = self.src / "consumer.py"
        caller.write_text("def consume():\n    return my_leaf()\n", encoding="utf-8")
        opened = []
        original = Path.open

        def record_open(path, *args, **kwargs):
            opened.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", record_open):
            result = self.bundle()
            after = xray._get_repo_snapshot(self.root)
        self.assertIn("return 333", result["definitions"][0]["body"])
        self.assertIn("consume", [row["symbol"] for row in result["callers"]])
        self.assertNotIn(large, opened)
        self.assertEqual(after["raw"][large], data)
        self.assertIn(b"return 1", before["raw"][self.target])
        self.assertNotIn(caller, before["raw"])
        caller.rename(caller.with_name("moved.py"))
        self.assertEqual(self.bundle()["callers"][0]["file"], "lib/moved.py")
        self.target.unlink()
        self.assertFalse(self.bundle()["definitions"])
        self.assertEqual(after["raw"][large], data)

    def test_repeated_edits_compact_spill_generations_and_keep_previous_readers_alive(self):
        self.enterContext(patch.object(xray._SnapshotSources, "_INLINE_FILE", 12))
        snapshots = []
        for n in range(1, 15):
            path = self.src / f"changed_{n}.py"
            path.write_bytes(b"#" * (BLOCK_BYTES + n))
            snap = xray._get_repo_snapshot(self.root)
            self.assertIn(path, snap["raw"])
            snapshots.append((snap, path))
        for idx, (snap, path) in enumerate(snapshots, 1):
            self.assertEqual(snap["raw"][path], b"#" * (BLOCK_BYTES + idx))
            self.assertEqual(len(snap["files"]), idx + 1)
        pools = {entry.owner for entry in snapshots[-1][0]["raw"]._entries.values()}
        self.assertLessEqual(len(pools), 8)

    def test_parallel_outline_loads_parse_once_and_failures_are_retriable(self):
        entered, release = threading.Event(), threading.Event()
        parser = xray._outline_python_content

        def parse(content):
            entered.set()
            self.assertTrue(release.wait(5))
            return parser(content)

        with patch.object(xray, "_outline_python_content", side_effect=ValueError("broken")):
            with self.assertRaisesRegex(ValueError, "broken"):
                xray._outline_entry(self.target)
        joined = threading.Barrier(6)

        class ObservedFuture(Future):
            def result(self, timeout=None):
                joined.wait(timeout=5)
                return super().result(timeout)

        with ThreadPoolExecutor(max_workers=6) as pool, \
                patch.object(xray, "Future", ObservedFuture), \
                patch.object(xray, "_outline_python_content", side_effect=parse) as invoke:
            futures = [pool.submit(xray._outline_entry, self.target) for _ in range(6)]
            try:
                self.assertTrue(entered.wait(3))
                # All five waiters have joined the original version.
                joined.wait(timeout=5)
                self.edit(222)
            finally:
                release.set()
            for future in futures:
                self.assertIn("return 1", future.result(5).source_text())
            self.assertEqual(invoke.call_count, 1)
        self.assertIn("222", xray._outline_entry(self.target).source_text())

    def test_mcp_speculation_and_singleflight_follow_nested_edits_and_depth(self):
        from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

        rt = OmegaSpineRuntime(ops_dir=self.root.parent / "ops", ephemeral=True, enable_dotnet_build=False)
        self.addCleanup(rt.close)
        args = {"repo": str(self.root), "symbol": "my_leaf"}
        batch = {"repo": str(self.root), "ops": [{"op": "surgical_bundle", "symbol": "my_leaf"}]}
        call = rt.mcp.call_tool
        rt.ingest_speculation(str(self.root), symbols=["my_leaf"], paths=[], sync=True)
        first = call("chimera_surgical_bundle", args)
        self.assertTrue(first["speculative_hit"])
        shallow = call("chimera_surgical_bundle", dict(args, hops=1))
        self.assertEqual(shallow.get("hops"), 1)
        self.assertIn("return 1", call("chimera_xray_batch", batch)["results"][0]["definitions"][0]["body"])
        for number in (99, 456, 78901):
            self.edit(number)
            current = call("chimera_surgical_bundle", args)
            self.assertFalse(current["speculative_hit"])
            self.assertIn(f"return {number}", current["definitions"][0]["body"])
            result = call("chimera_xray_batch", batch)["results"][0]
            self.assertIn(f"return {number}", result["definitions"][0]["body"])
            self.assertTrue(call("chimera_surgical_bundle", args)["singleflight_hit"])
