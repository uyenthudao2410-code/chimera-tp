"""Correctness and work bounds of incremental SQLite FTS5 maintenance."""

from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from chimera_tp.code_search import CodeSearchIndex


class CodeSearchRefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.a, self.b = (self.base / part / "src" for part in ("first", "second"))
        for root, text in ((self.a, "oldtoken"), (self.b, "newtoken")):
            root.mkdir(parents=True)
            file = root / "index.py"
            file.write_text(text, encoding="utf-8")
            os.utime(file, (1770000000, 1770000000))
        self.idx = CodeSearchIndex(self.base / "search.db")
        self.addCleanup(self.idx.close)

    def count(self, text):
        return self.idx.search(text)["total_hits"]

    def test_switching_root_with_identical_stats_does_not_reuse_wrong_document(self):
        self.idx.incremental_index([self.a])
        report = self.idx.incremental_index([self.b])
        self.assertEqual(report["updated"], 1)
        self.assertEqual(self.count("oldtoken"), 0)
        self.assertEqual(self.count("newtoken"), 1)
        self.assertEqual(self.idx.incremental_index([self.b])["updated"], 0)
        self.idx._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        worker = self.idx.index_in_worker([self.a], min_interval_s=3600)
        self.assertEqual(worker["updated"], 1)
        self.assertEqual(self.count("oldtoken"), 1)

    def test_unindexable_replacement_in_new_root_cannot_expose_old_text(self):
        self.idx.incremental_index([self.a])
        (self.b / "index.py").write_bytes(b"\x00binary")
        report = self.idx.incremental_index([self.b])
        self.assertEqual(report["total_files"], 0)
        self.assertEqual(report["removed"], 1)
        self.assertEqual(self.count("oldtoken"), 0)

    def test_equal_root_basenames_have_independent_keys_and_repo_quotas(self):
        report = self.idx.incremental_index([self.a, self.b], max_files_per_repo=1)
        self.assertEqual(report["total_files"], 2)
        self.assertEqual(self.count("newtoken"), 1)
        self.assertEqual(self.count("oldtoken"), 1)
        reordered = self.idx.incremental_index([self.b, self.a], max_files_per_repo=1)
        self.assertEqual(reordered["skipped_unchanged"], 2)
        self.assertEqual(reordered["updated"], 0)

    def test_missing_root_or_interrupted_walk_preserves_last_good_index(self):
        self.idx.incremental_index([self.a])
        (self.a / "index.py").write_text("unsavedchange", encoding="utf-8")
        report = self.idx.incremental_index([self.a, self.base / "offline"])
        self.assertFalse(report["ok"])
        self.assertEqual(report["total_files"], 1)
        self.assertEqual(self.count("oldtoken"), 1)

        def partial(root, *, onerror=None):
            if onerror:
                onerror(PermissionError("directory temporarily unavailable"))
            return iter(())

        with patch("chimera_tp.code_search.os.walk", side_effect=partial):
            report = self.idx.incremental_index([self.a])
        self.assertFalse(report["ok"])
        self.assertEqual(self.count("oldtoken"), 1)
        self.assertEqual(self.idx.incremental_index([self.a])["updated"], 1)
        (self.a / "index.py").unlink()
        self.assertEqual(self.idx.incremental_index([self.a])["removed"], 1)

    def test_small_delta_uses_path_postings_and_still_removes_legacy_duplicates(self):
        for i in range(160):
            (self.a / f"keep_{i}.txt").write_text("otherword", encoding="utf-8")
        nested = self.a / "dữ liệu (A) + OR"
        nested.mkdir()
        removed = nested / "token-1_2.txt"
        removed.write_text("deletethis", encoding="utf-8")
        key = removed.relative_to(self.a).as_posix()
        self.idx.incremental_index([self.a])
        db = self.idx._conn
        with db:
            db.execute("UPDATE code_fts SET rowid = rowid + 1000")
            db.execute("INSERT INTO code_fts VALUES (?, 'legacy', 'obsolete')", (key,))
            db.execute("INSERT INTO code_fts VALUES ('index.py', 'legacy', 'obsolete')")
        removed.unlink()
        (self.a / "index.py").write_text("replacement", encoding="utf-8")
        queries = []
        db.set_trace_callback(queries.append)
        report = self.idx.incremental_index([self.a])
        db.set_trace_callback(None)
        self.assertEqual((report["updated"], report["removed"]), (1, 1))
        self.assertEqual(self.count("obsolete"), 0)
        self.assertEqual(self.count("deletethis"), 0)
        self.assertEqual(self.count("replacement"), 1)
        self.assertEqual(db.execute("SELECT count(*) FROM code_fts").fetchone()[0], 161)
        lookups = [s.upper() for s in queries if "SELECT rowid, rel_path FROM code_fts" in s]
        self.assertTrue(lookups)
        self.assertTrue(all("MATCH" in s for s in lookups), lookups)

    def test_token_equivalent_paths_stay_distinct_and_bulk_fallback_is_lossless(self):
        for name in ("x-y.py", "x_y.py", "x.y.py"):
            (self.a / name).write_text("keeporiginal", encoding="utf-8")
        for n in range(70):
            (self.a / f"doc{n}.md").write_text("bulkold", encoding="utf-8")
        self.idx.incremental_index([self.a])
        (self.a / "x-y.py").write_text("one", encoding="utf-8")
        (self.a / "x_y.py").write_text("two", encoding="utf-8")
        self.idx.incremental_index([self.a])
        self.assertEqual(self.idx.search("keeporiginal")["hits"][0]["rel_path"], "x.y.py")
        self.assertEqual(self.count("keeporiginal"), 1)
        for n in range(70):
            (self.a / f"doc{n}.md").write_text("newdocument", encoding="utf-8")
        report = self.idx.incremental_index([self.a])
        self.assertEqual(report["updated"], 70)
        self.assertEqual(self.count("bulkold"), 0)
        self.assertEqual(self.count("two"), 1)
        self.assertEqual(self.idx._conn.execute("SELECT count(*) FROM code_fts").fetchone()[0], 74)

    def test_missing_directory_after_stat_error_is_not_treated_as_a_removal(self):
        self.idx.incremental_index([self.a])
        original = Path.stat

        def stat(path, *args, **kwargs):
            if path.name == "index.py":
                raise PermissionError("temporarily unavailable")
            return original(path, *args, **kwargs)

        with patch.object(Path, "stat", stat):
            report = self.idx.incremental_index([self.a])
        self.assertFalse(report["ok"])
        self.assertEqual(self.count("oldtoken"), 1)
        self.assertFalse(self.idx._conn.in_transaction)
