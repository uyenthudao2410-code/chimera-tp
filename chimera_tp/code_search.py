"""CHIMERA v4.0 Breakthrough #4: 0-Download SQLite FTS5 + Merkle Instant Code & Log Search."""

from __future__ import annotations

from collections import Counter
import hashlib
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .merkle_sync import DEFAULT_IGNORE_DIRS

SEARCH_IGNORE_DIRS: frozenset[str] = DEFAULT_IGNORE_DIRS | frozenset(
    {
        "archive",
        "cas",
        "workspaces",
        "makefun_work",
        "backups",
        "cache",
        "tmp",
        "vendor",
        "out",
        "coverage",
        "storybook-static",
        "public",
        "assets",
    }
)
_IGNORE_SUFFIXES = (".min.js", ".min.css", ".lock", "-lock.json", ".map")

TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".html",
        ".css",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".md",
        ".txt",
        ".sh",
        ".ps1",
        ".sql",
        ".log",
        ".cfg",
        ".ini",
    }
)

_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


def sanitize_fts_query(raw_query: str) -> str:
    """Convert arbitrary user query text into safe FTS5 quoted AND tokens."""
    tokens = _TOKEN_RE.findall(str(raw_query or "").strip())
    if not tokens:
        return ""
    return " AND ".join(f'"{tok}"' for tok in tokens[:12])


def _read_indexable_text(path: Path, max_file_bytes: int) -> str | None:
    try:
        sz = int(path.stat().st_size)
        if sz == 0:
            return ""
        if path.suffix.lower() == ".log" and sz > max_file_bytes:
            tail_cap = min(max_file_bytes, 48 * 1024)
            with path.open("rb") as f:
                f.seek(max(0, sz - tail_cap))
                raw = f.read(tail_cap)
        elif sz > max_file_bytes:
            return None
        else:
            raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace")


def _old_document_ids(cur: sqlite3.Cursor, paths: dict[str, list[int]]) -> None:
    """Look up sparse edits by indexed path; never assume files.rowid == code_fts.rowid."""
    if not paths:
        return
    sql = "SELECT rowid, rel_path FROM code_fts"
    # rel_path is indexed by unicode61. Every eligible filename has an ASCII
    # extension, so its quoted phrase has at least one token. Verify the exact
    # path as well: FTS folds case, punctuation and diacritics. Keep ALL old
    # rowids, including duplicates produced by older writers.
    if len(paths) <= 64 and all(
        len(key) <= 1024 and "\x00" not in key and re.search(r"[a-zA-Z0-9]", key)
        for key in paths
    ):
        # Reuse one prepared statement rather than holding many posting
        # lists open at once on the resident daemon. Different exact paths
        # can tokenize identically, so compare against this specific key.
        try:
            for path, ids in paths.items():
                phrase = '"' + path.replace('"', '""') + '"'
                for rowid, key in cur.execute(sql + " WHERE rel_path MATCH ?", (phrase,)):
                    if key == path:
                        ids.append(rowid)
            return
        except sqlite3.OperationalError:
            # A legacy tokenizer may reject the expression. Discard partial
            # results before falling back to one scan for the entire batch.
            for ids in paths.values():
                ids.clear()
    for rowid, key in cur.execute(sql):
        if key in paths:
            paths[key].append(rowid)


class CodeSearchIndex:
    """Incremental SQLite FTS5 + stat-cache BM25 code and log search index."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._stats_cache = None
        # Only this connection is affected. Other SQLite users in the daemon
        # keep their own page budgets and the database header is unchanged.
        if os.environ.get("CHIMERA_COMPACT_INDEX_CACHE") == "1":
            self._conn.execute("PRAGMA cache_size=-384")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                CREATE TABLE IF NOT EXISTS files (
                    rel_path TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    indexed_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS code_fts USING fts5(
                    rel_path,
                    repo,
                    content,
                    tokenize='unicode61'
                );
                CREATE TABLE IF NOT EXISTS meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def _incomplete_scan(self, started: float, reason: str) -> dict[str, Any]:
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        return {
            "ok": False,
            "error": "incomplete_scan",
            "reason": reason,
            "total_files": count,
            "updated": 0,
            "removed": 0,
            "skipped_unchanged": 0,
            "skipped_binary_or_large": 0,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
        }

    def incremental_index(
        self,
        roots: list[Path],
        max_files: int = 8000,
        max_file_bytes: int = 48 * 1024,
        max_files_per_repo: int = 250,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        now_local = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        disk_entries: dict[str, tuple[Path, str, str, int, int]] = {}
        seen_count = 0
        try:
            roots = list(dict.fromkeys(Path(r).resolve() for r in roots))
        except OSError as exc:
            return self._incomplete_scan(t0, str(exc))
        if not roots or any(not root.is_dir() for root in roots):
            return self._incomplete_scan(t0, "search root unavailable")

        # A failed directory enumeration is not evidence of a deletion. Keep
        # the last committed snapshot intact until we have a complete walk.
        errors: list[OSError] = []
        names = Counter(os.path.normcase(root.name) for root in roots)
        for root in roots:
            repo_counts: dict[str, int] = {}
            label = root.name
            if names[os.path.normcase(label)] > 1:
                root_id = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
                label = f"{label}@{root_id[:16]}"
            for dirpath, dirnames, filenames in os.walk(root, onerror=errors.append):
                if errors:
                    return self._incomplete_scan(t0, str(errors[0]))
                directory = Path(dirpath)
                relative_dir = directory.relative_to(root)
                repo = relative_dir.parts[0] if relative_dir.parts else root.name
                prefix = relative_dir.as_posix() + "/" if relative_dir.parts else ""
                dirnames[:] = sorted(
                    d for d in dirnames if d not in SEARCH_IGNORE_DIRS and not d.startswith(".")
                )
                for fn in sorted(filenames):
                    if repo_counts.get(repo, 0) >= max_files_per_repo:
                        # Descendants share the top-level repo. The root's children do not.
                        if relative_dir.parts:
                            dirnames.clear()
                        break
                    fp = directory / fn
                    if fn.endswith(_IGNORE_SUFFIXES) or fp.suffix.lower() not in TEXT_EXTENSIONS:
                        continue
                    try:
                        st = fp.stat()
                    except OSError as exc:
                        return self._incomplete_scan(t0, str(exc))
                    rel = prefix + fn
                    disk_key = f"{label}/{rel}" if len(roots) > 1 else rel
                    if disk_key in disk_entries:
                        return self._incomplete_scan(t0, "ambiguous search path")
                    disk_entries[disk_key] = (root, rel, repo, st.st_size, st.st_mtime_ns)
                    repo_counts[repo] = repo_counts.get(repo, 0) + 1
                    seen_count += 1
                    if seen_count >= max_files:
                        break
                if seen_count >= max_files:
                    break
            if seen_count >= max_files:
                break

        if errors:
            return self._incomplete_scan(t0, str(errors[0]))

        updated = 0
        skipped_unchanged = 0
        skipped_binary_or_large = 0
        removed = 0

        with self._lock:
            cur = self._conn.cursor()
            with self._conn:
                # Keep FTS rowids stable even when another connection writes this index.
                cur.execute("BEGIN IMMEDIATE")
                old_rows: dict[str, list[int]] = {}
                changed_roots: set[str] = set()
                for key, previous_root, size, mtime_ns in cur.execute(
                    "SELECT rel_path, root_path, size, mtime_ns FROM files"
                ):
                    entry = disk_entries.get(key)
                    if entry is not None:
                        if str(entry[0]) != previous_root:
                            changed_roots.add(key)
                        elif entry[3] == size and entry[4] == mtime_ns:
                            del disk_entries[key]
                            skipped_unchanged += 1
                            continue
                    old_rows[key] = []

                _old_document_ids(cur, old_rows)
                delete_document = "DELETE FROM code_fts WHERE rowid = ?"
                for key, rowids in old_rows.items():
                    if key not in disk_entries:
                        cur.executemany(delete_document, ((rowid,) for rowid in rowids))
                        cur.execute("DELETE FROM files WHERE rel_path = ?", (key,))
                        removed += 1

                for key, (root, rel, repo, size, mtime_ns) in disk_entries.items():
                    text = _read_indexable_text(root / rel, max_file_bytes=max_file_bytes)
                    if text is None:
                        skipped_binary_or_large += 1
                        # Keep last good text for an unreadable file only if it
                        # belongs to the same source tree.
                        if key in changed_roots:
                            cur.executemany(delete_document, ((rowid,) for rowid in old_rows[key]))
                            cur.execute("DELETE FROM files WHERE rel_path = ?", (key,))
                            removed += 1
                        continue
                    cur.executemany(delete_document, ((rowid,) for rowid in old_rows.get(key, ())))
                    cur.execute(
                        """
                        INSERT INTO files (rel_path, root_path, repo, size, mtime_ns, indexed_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(rel_path) DO UPDATE SET
                            root_path = excluded.root_path,
                            repo = excluded.repo,
                            size = excluded.size,
                            mtime_ns = excluded.mtime_ns,
                            indexed_at = excluded.indexed_at
                        """,
                        (key, str(root), repo, size, mtime_ns, now_local),
                    )
                    cur.execute(
                        "INSERT INTO code_fts (rel_path, repo, content) VALUES (?, ?, ?)",
                        (key, repo, text),
                    )
                    updated += 1

                cur.execute(
                    "INSERT INTO meta (k, v) VALUES ('last_indexed_at', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (now_local,),
                )
            if removed >= 100:
                self._conn.execute("VACUUM")
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            total_indexed = int(cur.execute("SELECT COUNT(*) FROM files").fetchone()[0])

        db_size_kb = round(self.db_path.stat().st_size / 1024.0, 2) if self.db_path.exists() else 0.0
        return {
            "ok": True,
            "total_files": total_indexed,
            "updated": updated,
            "skipped_unchanged": skipped_unchanged,
            "skipped_binary_or_large": skipped_binary_or_large,
            "removed": removed,
            "db_size_kb": db_size_kb,
            "last_indexed_at": now_local,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def search(self, query: str, limit: int = 10, repo: str = "") -> dict[str, Any]:
        t0 = time.perf_counter()
        limit = max(1, min(50, int(limit)))
        fts_q = sanitize_fts_query(query)
        repo_clean = str(repo or "").strip()

        with self._lock:
            indexed_files = int(self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            if not fts_q:
                return {
                    "query": query,
                    "fts_query": "",
                    "repo_filter": repo_clean,
                    "hits": [],
                    "total_hits": 0,
                    "indexed_files": indexed_files,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

            sql = """
                SELECT rel_path, repo,
                       bm25(code_fts, 4.0, 2.0, 1.0) AS score,
                       snippet(code_fts, 2, '[[', ']]', ' ... ', 20) AS snippet
                FROM code_fts
                WHERE code_fts MATCH ?
            """
            params: list[Any] = [fts_q]
            if repo_clean:
                sql += " AND repo = ?"
                params.append(repo_clean)
            sql += " ORDER BY score ASC LIMIT ?"
            params.append(limit)
            rows = self._conn.execute(sql, tuple(params)).fetchall()

        hits = [
            {
                "repo": str(r["repo"]),
                "rel_path": str(r["rel_path"]),
                "score": round(-float(r["score"]), 3),
                "snippet": str(r["snippet"]).replace("\r", "").replace("\n", " "),
            }
            for r in rows
        ]
        return {
            "query": query,
            "fts_query": fts_q,
            "repo_filter": repo_clean,
            "hits": hits,
            "total_hits": len(hits),
            "indexed_files": indexed_files,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def has_files(self) -> bool:
        """Route a search without computing counts or sorting all repositories."""
        with self._lock:
            return self._conn.execute("SELECT 1 FROM files LIMIT 1").fetchone() is not None

    def stats(self) -> dict[str, Any]:
        # A worker commits on a different connection, while local refreshes
        # affect total_changes only. Check both on the same locked connection.
        with self._lock:
            revision = (self._conn.total_changes, self._conn.execute("PRAGMA data_version").fetchone()[0])
            if self._stats_cache is None or self._stats_cache[0] != revision:
                rows = self._conn.execute(
                    "SELECT repo, COUNT(*) AS cnt, COUNT(*) OVER () AS nrepos, "
                    "SUM(COUNT(*)) OVER () AS nfiles FROM files "
                    "GROUP BY repo ORDER BY cnt DESC, repo ASC LIMIT 30"
                ).fetchall()
                last_row = self._conn.execute("SELECT v FROM meta WHERE k = 'last_indexed_at'").fetchone()
                self._stats_cache = (
                    revision,
                    int(rows[0]["nfiles"]) if rows else 0,
                    int(rows[0]["nrepos"]) if rows else 0,
                    tuple((str(row["repo"]), int(row["cnt"])) for row in rows),
                    str(last_row["v"]) if last_row is not None else "",
                )
            _, total, repos_count, repos, last_indexed_at = self._stats_cache
        db_size_kb = round(self.db_path.stat().st_size / 1024.0, 2) if self.db_path.exists() else 0.0
        return {
            "indexed_files": total,
            "repos_count": repos_count,
            "repos": [{"repo": name, "files": count} for name, count in repos],
            "db_size_kb": db_size_kb,
            "last_indexed_at": last_indexed_at,
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def index_in_worker(
        self,
        roots: list[Path],
        *,
        timeout_s: float = 180,
        min_interval_s: float = 0.0,
    ) -> dict[str, Any]:
        """Keep directory inventories and FTS pages in a short-lived writer process."""
        import json
        import subprocess
        import sys

        if min_interval_s > 0.0:
            try:
                st = self.db_path.stat()
                if st.st_size > 4096 and (time.time() - st.st_mtime) < min_interval_s:
                    requested = {str(root.resolve()) for root in roots if root.is_dir()}
                    with self._lock:
                        indexed = {row[0] for row in self._conn.execute("SELECT DISTINCT root_path FROM files")}
                    if requested and len(requested) == len(roots) and requested == indexed:
                        return {"ok": True, "skipped": "fresh_index", "age_s": round(time.time() - st.st_mtime, 1)}
            except OSError:
                pass

        command = [sys.executable, "-B", "-m", "chimera_tp.code_search", str(self.db_path.resolve()),
                   *(str(path.resolve()) for path in roots)]
        result = subprocess.run(
            command, cwd=Path(__file__).resolve().parents[1], capture_output=True,
            timeout=timeout_s, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return json.loads(result.stdout)


if __name__ == "__main__":
    import json
    import sys

    db, *directories = sys.argv[1:]
    worker = CodeSearchIndex(Path(db))
    try:
        print(json.dumps(worker.incremental_index([Path(directory) for directory in directories])))
    finally:
        worker.close()

