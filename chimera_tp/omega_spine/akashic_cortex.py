"""CHIMERA Omega-Spine: Akashic Symbol Cortex & Self-Evolving Immune Antibody Engine.

Backed by lightweight SQLite WAL (`~/.chimera/omega_akashic.sqlite` default or custom `db_path`):
- Symbol Capsules (< 1024 B each) with SHA-256 incremental stale invalidation on file edits.
- Self-Evolving Immune Antibodies automatically distilled when a failed tool invocation is
  resolved by a subsequent successful call within 5 steps on the same file or command family.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
from contextlib import closing
import fnmatch
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any


_MAX_CAPSULE_BYTES = 1023
_DEFAULT_ANTIBODY_TTL_S = 7.0 * 86400.0
_MAX_DISTILL_WINDOW_STEPS = 5
_MAX_PENDING_CONVERSATIONS = 128

_CS_ERROR_RE = re.compile(r"\b(CS\d{4}|MSB\d{4}|NU\d{4})\b")
_PY_ERROR_RE = re.compile(
    r"\b(SyntaxError|IndentationError|ImportError|ModuleNotFoundError|TypeError|ValueError|"
    r"AttributeError|KeyError|NameError|FileNotFoundError|PermissionError|RuntimeError|"
    r"AssertionError|OSError|ZeroDivisionError|IndexError|TimeoutError|ConnectionError|"
    r"UnicodeDecodeError|IsADirectoryError|NotADirectoryError)\b"
)
_WORD_RE = re.compile(r"[A-Za-z0-9_.-]{3,}")
_WIN_REPO_RE = re.compile(r"^(?:[A-Za-z]:(?:/|$)|//[^/]+/[^/]+(?:/|$))")
_PYTEST_PROGRESS_RE = re.compile(r"^(?:[.FEsxX]+\s*)?(?:\[\s*\d{1,3}%\s*\])?$")
_DIAGNOSTIC_RE = re.compile(
    r"\b(?:error|exception|failure|failed|denied|missing|invalid|timeout|timed out|"
    r"unavailable|not found|cannot|could not|refused|mismatch|no such)\b", re.I
)
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "not",
        "are",
        "was",
        "were",
        "has",
        "have",
        "had",
        "error",
        "failed",
        "failure",
        "line",
        "file",
        "path",
        "command",
        "exit",
        "code",
        "returned",
        "running",
        "into",
        "when",
        "after",
        "before",
        "fixed",
        "via",
    }
)


def _norm_repo(repo: str) -> str:
    raw = str(repo or "").strip()
    slashed = raw.replace("\\", "/")
    if _WIN_REPO_RE.match(slashed):
        # Bare drive keys were emitted for absolute drive roots by the old normalizer.
        key = slashed.rstrip("/").lower()
        return key + "/" if len(key) == 2 else key
    # Keys, not filesystem aliases: don't resolve links, worktrees or dot segments.
    return raw.rstrip("/") or raw[:1]


def _default_db_path() -> Path:
    env_path = os.environ.get("CHIMERA_AKASHIC_DB", "").strip()
    return Path(env_path) if env_path else Path.home() / ".chimera" / "omega_akashic.sqlite"


def _read_only_hint(hint: str) -> bool:
    """Reading a file after a failed edit is not proof of a repair."""
    return bool(re.search(r"\bvia (?:read_file|view_file|chimera_xray_batch|list_dir)\b", hint, re.I))


def _actionable_repair(signature: str, hint: str) -> bool:
    """A successful edit retry alone does not explain how to fix a stale patch."""
    if not _has_signal(signature) or _read_only_hint(hint):
        return False
    if "target content not found in the file" not in signature.casefold():
        return True
    detail = hint.strip()
    return bool(detail) and not re.fullmatch(
        r"(?:fixed via (?:edit_file|apply_patch|chimera_atomic_patch)(?: on .+)?"
        r"|resolved '.+'(?: in .+)? via (?:edit_file|apply_patch|chimera_atomic_patch))",
        detail, re.I,
    )


def _has_signal(signature: str) -> bool:
    sig = signature.strip()
    if not sig or _PYTEST_PROGRESS_RE.fullmatch(sig):
        return False
    if sig.startswith("PS51:") or _CS_ERROR_RE.search(sig) or _PY_ERROR_RE.search(sig):
        return True
    if sig[0] in "\"'`^=_" or len(sig) < 12 or not _DIAGNOSTIC_RE.search(sig):
        return False
    tokens = {t for t in _WORD_RE.findall(sig.lower()) if t not in _STOPWORDS and any(c.isalpha() for c in t)}
    return len(tokens) >= 2


def _norm_rel_path(rel_path: str) -> str:
    s = str(rel_path or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _extract_file_target(args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return ""
    for k in ("path", "Path", "file", "file_path", "rel_path", "TargetFile", "target_file"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return _norm_rel_path(v)
    edits = args.get("edits")
    if isinstance(edits, list) and edits:
        first = edits[0]
        if isinstance(first, dict):
            for k in ("path", "file", "rel_path"):
                v = first.get(k)
                if isinstance(v, str) and v.strip():
                    return _norm_rel_path(v)
    return ""


def _extract_command_str(args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return ""
    for k in ("cmd", "command", "CommandLine", "command_line", "script"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, list) and v:
            return " ".join(str(x) for x in v).strip()
    return ""


def _pending_label(value: str, limit: int = 256) -> str:
    """Bound identifiers without conflating commands that share a long prefix."""
    if len(value) <= limit:
        return value
    return "sha256-" + _command_digest(value).hex()


def _command_family(cmd: str) -> str:
    # Only the first two tokens can influence the family. Never split entire
    # multiline scripts into a list or keep a long executable as a label.
    tokens = []
    for match in re.finditer(r"[^\s;&|]+", cmd):
        word = match.group().strip("\"'")
        if word:
            tokens.append(word)
            if len(tokens) == 2:
                break
    if not tokens:
        return ""
    exe = _pending_label(Path(tokens[0]).stem.lower())
    if exe in ("dotnet", "git", "npm", "pnpm", "yarn", "cargo", "go", "pip", "uv") and len(tokens) >= 2:
        sub = tokens[1].lower()
        if not sub.startswith("-"):
            return f"{exe}:{_pending_label(sub)}"
    return exe


def _normalize_error_signature(error: str, cmd: str = "") -> str:
    err = str(error or "").strip()
    if not err:
        return ""

    low = err.lower()
    # PowerShell 5.1 '&&' separator trap
    if "&&" in err and ("not a valid statement separator" in low or "token '&&'" in low or "unexpected token" in low):
        return "PS51:invalid-statement-separator-&&"

    # .NET / Roslyn compiler error code
    cs_m = _CS_ERROR_RE.search(err)
    if cs_m:
        code = cs_m.group(1)
        # Extract concise message after the code
        tail = err[cs_m.end() :].lstrip(": ")
        first_line = tail.splitlines()[0].strip() if tail else ""
        first_line = re.sub(r"\s+", " ", first_line)[:96]
        return f"{code}: {first_line}" if first_line else code

    # Python exception signature
    py_m = _PY_ERROR_RE.search(err)
    if py_m:
        exc = py_m.group(1)
        tail = err[py_m.end() :].lstrip(": ")
        first_line = tail.splitlines()[0].strip() if tail else ""
        first_line = re.sub(r"\s+", " ", first_line)[:96]
        return f"{exc}: {first_line}" if first_line else exc

    # Skip pytest progress, caret lines and other log noise before retaining a diagnostic.
    lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
    if lines and "traceback" in lines[0].lower():
        lines.reverse()
    for line in lines:
        cleaned = re.sub(r"\s+", " ", re.sub(r"0x[0-9a-fA-F]+", "0xADDR", line))[:140]
        if _has_signal(cleaned):
            return cleaned
    return ""


def _command_digest(command: str) -> bytes:
    return hashlib.sha256(command.encode("utf-8", "surrogatepass")).digest() if command else b""


def _synthesize_fix_hint(
    fail_rec: dict[str, Any],
    ok_tool: str,
    ok_args: dict[str, Any],
    ok_cmd: str,
    ok_file: str,
    diff_hint: str,
) -> str:
    hint = str(diff_hint or "").strip()
    if hint:
        return hint[:320]

    fail_cmd = fail_rec["cmd_digest"]
    error_sig = fail_rec.get("error_sig", "")

    if fail_cmd and ok_cmd:
        if fail_rec["uses_chain"] and "&&" not in ok_cmd and ";" in ok_cmd:
            return f"Use ';' instead of '&&' in PowerShell 5.1; working command: {ok_cmd[:160]}"
        if fail_cmd != _command_digest(ok_cmd):
            return f"Resolved '{error_sig[:60]}' by running: {ok_cmd[:180]}"

    if ok_file:
        return f"Resolved '{error_sig[:80]}' in {ok_file} via {ok_tool}"

    return f"Resolved '{error_sig[:80]}' via {ok_tool}"


def _derive_file_pattern(file_target: str, cmd_family: str, tool_name: str) -> str:
    if file_target:
        return file_target
    if cmd_family:
        return f"cmd:{cmd_family}"
    return f"tool:{tool_name}" if tool_name else "*"


def _families_match(fail_rec: dict[str, Any], ok_tool: str, ok_file: str, ok_cmd_family: str) -> bool:
    f_file = fail_rec.get("file_target", "")
    f_cmd = fail_rec.get("cmd_family", "")
    f_tool = fail_rec.get("tool_name", "")

    if f_file and ok_file:
        if f_file.lower() == ok_file.lower():
            return True
        if Path(f_file).name.lower() == Path(ok_file).name.lower():
            return True
    if f_cmd and ok_cmd_family:
        if f_cmd == ok_cmd_family:
            return True
        # Same root executable (e.g. `dotnet:build` -> `dotnet:test`, or `powershell` commands)
        if f_cmd.split(":")[0] == ok_cmd_family.split(":")[0]:
            return True
    if not f_file and not ok_file and not f_cmd and not ok_cmd_family and f_tool and f_tool == ok_tool:
        return True
    # Command failed, then same-repo edit succeeded? Wait: keep strict same file/command family!
    # Also allow PS51 command family where failing cmd had `&&` and succeeding cmd runs via same shell tool
    if f_tool == ok_tool and f_tool in ("run_command", "shell", "powershell", "bash") and f_cmd and ok_cmd_family:
        if "PS51:" in fail_rec.get("error_sig", ""):
            return True
    return False


class AkashicCortex:
    """SQLite WAL-backed symbol capsule store with SHA-256 invalidation and Self-Evolving Immune Antibodies."""

    def __init__(self, db_path: Path | str | None = None, *, defer_open: bool = False) -> None:
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self._lock = threading.RLock()
        self._database: sqlite3.Connection | None = None
        self._closed = False
        if not defer_open:
            self._open_store()

        # Store only pending matches, never successful-only sessions or raw logs.
        self._recent_failures: OrderedDict[
            tuple[str, str], tuple[int, list[dict[str, Any]]]
        ] = OrderedDict()

    @property
    def _conn(self) -> sqlite3.Connection:
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            if self._database is None:
                self._open_store()
            assert self._database is not None
            return self._database

    def prepare_store(self) -> None:
        """Warm the database only when a pending read will write a capsule."""
        _ = self._conn

    def _open_store(self) -> None:
        # The runtime tracks isolated failures entirely in memory. SQLite is
        # first needed for a learned repair, capsule access or an explicit query.
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.create_function("akashic_repo_key", 1, _norm_repo, deterministic=True)
            self._init_schema(conn)
        except BaseException:
            conn.close()
            raise
        self._database = conn

    @staticmethod
    def _init_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA busy_timeout=3000;
            BEGIN;

            CREATE TABLE IF NOT EXISTS symbol_capsules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                symbol TEXT NOT NULL,
                file_sha256 TEXT NOT NULL,
                summary TEXT NOT NULL,
                invariants_json TEXT NOT NULL,
                line_range TEXT NOT NULL DEFAULT '',
                author TEXT NOT NULL DEFAULT '',
                stale INTEGER NOT NULL DEFAULT 0,
                byte_size INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL,
                UNIQUE(repo, rel_path, symbol)
            );
            CREATE INDEX IF NOT EXISTS idx_capsules_repo_path ON symbol_capsules(repo, rel_path);
            CREATE INDEX IF NOT EXISTS idx_capsules_stale ON symbol_capsules(stale);

            CREATE TABLE IF NOT EXISTS immune_antibodies (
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
            );
            CREATE INDEX IF NOT EXISTS idx_antibodies_expires ON immune_antibodies(expires_at);
            COMMIT;
            """
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._database is not None:
                self._database.close()
                self._database = None

    @staticmethod
    def _bound_capsule_fields(
        repo: str,
        rel_path: str,
        file_sha256: str,
        symbol: str,
        summary: str,
        invariants: list[str],
        line_range: str,
        author: str,
    ) -> tuple[str, list[str], int]:
        """Ensure serialized capsule JSON stays strictly < 1024 bytes."""
        clean_inv = [str(x).strip() for x in (invariants or []) if str(x).strip()]
        clean_sum = str(summary or "").strip()

        def serialize_len(s: str, inv: list[str]) -> int:
            obj = {
                "repo": repo,
                "rel_path": rel_path,
                "file_sha256": file_sha256,
                "symbol": symbol,
                "summary": s,
                "invariants": inv,
                "line_range": line_range,
                "author": author,
                "stale": False,
                "byte_size": 999,
            }
            return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        # First cap invariants count & individual length if oversize
        if serialize_len(clean_sum, clean_inv) >= 1024:
            clean_inv = [item[:120] for item in clean_inv[:6]]
        while len(clean_inv) > 1 and serialize_len(clean_sum, clean_inv) >= 1024:
            clean_inv.pop()
        if clean_inv and serialize_len(clean_sum, clean_inv) >= 1024:
            clean_inv[0] = clean_inv[0][:80]
        if serialize_len(clean_sum, clean_inv) >= 1024 and len(clean_sum) > 40:
            # Binary search safe UTF-8 char length for summary
            lo, hi = 0, len(clean_sum)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                cand = clean_sum[:mid].rstrip() + ("..." if mid < len(clean_sum) else "")
                if serialize_len(cand, clean_inv) <= _MAX_CAPSULE_BYTES:
                    lo = mid
                else:
                    hi = mid - 1
            clean_sum = clean_sum[:lo].rstrip() + ("..." if lo < len(clean_sum) else "")
        while clean_inv and serialize_len(clean_sum, clean_inv) >= 1024:
            clean_inv.pop()
        while clean_sum and serialize_len(clean_sum, clean_inv) >= 1024:
            clean_sum = clean_sum[:-8]

        final_size = serialize_len(clean_sum, clean_inv)
        return clean_sum, clean_inv, final_size

    def put_symbol_capsule(
        self,
        repo: str,
        rel_path: str,
        file_sha256: str,
        symbol: str,
        summary: str,
        invariants: list[str],
        line_range: str = "",
        author: str = "",
        runtime_shape: str = "",
    ) -> dict[str, Any]:
        """Store/upsert a bounded (< 1024 B) symbol capsule keyed by (repo, rel_path, symbol)."""
        n_repo = _norm_repo(repo)
        n_path = _norm_rel_path(rel_path)
        n_sym = str(symbol or "").strip()
        n_sha = str(file_sha256 or "").strip()
        n_lr = str(line_range or "").strip()[:48]
        n_auth = str(author or "").strip()[:64]
        eff_invariants = list(invariants or [])
        clean_shape = " ".join(str(runtime_shape or "").split())[:220]
        if clean_shape:
            shape_entry = f"runtime_shape:{clean_shape}"
            if shape_entry not in eff_invariants:
                eff_invariants.insert(0, shape_entry)

        bounded_sum, bounded_inv, byte_size = self._bound_capsule_fields(
            n_repo, n_path, n_sha, n_sym, summary, eff_invariants, n_lr, n_auth
        )
        inv_json = json.dumps(bounded_inv, ensure_ascii=False)
        now = time.time()

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO symbol_capsules
                    (repo, rel_path, symbol, file_sha256, summary, invariants_json, line_range, author, stale, byte_size, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(repo, rel_path, symbol) DO UPDATE SET
                    file_sha256 = excluded.file_sha256,
                    summary = excluded.summary,
                    invariants_json = excluded.invariants_json,
                    line_range = excluded.line_range,
                    author = excluded.author,
                    stale = 0,
                    byte_size = excluded.byte_size,
                    updated_at = excluded.updated_at
                """,
                (n_repo, n_path, n_sym, n_sha, bounded_sum, inv_json, n_lr, n_auth, byte_size, now),
            )
            self._conn.commit()

        return {
            "ok": True,
            "repo": n_repo,
            "rel_path": n_path,
            "file_sha256": n_sha,
            "symbol": n_sym,
            "summary": bounded_sum,
            "invariants": bounded_inv,
            "line_range": n_lr,
            "author": n_auth,
            "stale": False,
            "byte_size": byte_size,
            "updated_at": now,
        }

    def _capsule_scope(self, key: str) -> tuple[str, list[str]]:
        """Resolve legacy Windows/UNC spellings under the existing lock."""
        if not _WIN_REPO_RE.match(key):
            return "repo = ?", [key]
        # Normalize distinct spellings once per query, not every capsule.
        aliases = [raw for (raw,) in self._conn.execute("SELECT DISTINCT repo FROM symbol_capsules")
                   if _norm_repo(raw) == key]
        if len(aliases) > 128:
            return "akashic_repo_key(repo) = ?", [key]
        if not aliases:
            return "repo = ?", [key]
        return "repo IN (" + ",".join("?" for _ in aliases) + ")", aliases

    def recent_capsule_paths(self, repo: str, limit: int = 24) -> list[str]:
        """Return candidates only. The caller must confine paths and prove current bytes."""
        key = _norm_repo(repo)
        if not key:
            return []
        with self._lock:
            scope, aliases = self._capsule_scope(key)
            # Fresh-looking candidates first. The caller still verifies bytes,
            # including restored files previously marked stale.
            rows = self._conn.execute(
                f"""SELECT rel_path FROM symbol_capsules WHERE {scope}
                    GROUP BY rel_path ORDER BY min(stale), max(updated_at) DESC, rel_path LIMIT ?""",
                (*aliases, min(64, max(1, limit))),
            )
            return [row[0] for row in rows]

    def repo_antibodies(self, repo: str, limit: int = 5) -> list[dict[str, Any]]:
        """Browse active repairs without recording a keyword hit or crossing repo boundaries."""
        key = _norm_repo(repo)
        if not key:
            return []
        result = []
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, error_sig, fix_hint, file_pattern, tool_family, confidence,
                          hit_count, updated_at, expires_at
                   FROM immune_antibodies WHERE expires_at > ? AND akashic_repo_key(repo) = ?
                   ORDER BY confidence DESC, updated_at DESC, id DESC LIMIT 128""",
                (time.time(), key),
            )
            for row in rows:
                if _actionable_repair(row["error_sig"], row["fix_hint"]):
                    result.append(dict(row, repo=key))
                    if len(result) >= min(12, max(1, limit)):
                        break
        return result

    def recall_for_files(
        self,
        repo: str,
        file_hashes: dict[str, str],
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """Return ONLY capsules whose file_sha256 matches current hash; auto-mark mismatched ones stale=1."""
        n_repo = _norm_repo(repo)
        if not file_hashes:
            return []
        norm_hashes = {_norm_rel_path(k): str(v or "").strip() for k, v in file_hashes.items()}
        paths = list(norm_hashes.keys())
        placeholders = ",".join("?" for _ in paths)

        fresh: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        stale_ids: list[int] = []
        refresh_ids: list[int] = []
        with self._lock:
            scope, aliases = self._capsule_scope(n_repo)
            rows = self._conn.execute(
                f"""
                SELECT id, repo, rel_path, symbol, file_sha256, summary, invariants_json,
                       line_range, author, stale, byte_size, updated_at
                FROM symbol_capsules
                WHERE rel_path IN ({placeholders}) AND {scope}
                ORDER BY updated_at DESC, id DESC
                """,
                [*paths, *aliases],
            ).fetchall()

            for row in rows:
                expected_sha = norm_hashes.get(row["rel_path"], "")
                if expected_sha and row["file_sha256"] == expected_sha:
                    if int(row["stale"]) != 0:
                        refresh_ids.append(int(row["id"]))
                    symbol_key = (row["rel_path"], row["symbol"])
                    if symbol_key not in seen and len(fresh) < max(1, int(limit)):
                        seen.add(symbol_key)
                        try:
                            invs = json.loads(row["invariants_json"])
                        except Exception:
                            invs = []
                        fresh.append(
                            {
                                "repo": n_repo,
                                "rel_path": row["rel_path"],
                                "symbol": row["symbol"],
                                "file_sha256": row["file_sha256"],
                                "summary": row["summary"],
                                "invariants": invs,
                                "line_range": row["line_range"],
                                "author": row["author"],
                                "stale": False,
                                "byte_size": int(row["byte_size"]),
                                "updated_at": float(row["updated_at"]),
                            }
                        )
                else:
                    if int(row["stale"]) == 0:
                        stale_ids.append(int(row["id"]))

            if stale_ids:
                ph = ",".join("?" for _ in stale_ids)
                self._conn.execute(f"UPDATE symbol_capsules SET stale = 1 WHERE id IN ({ph})", stale_ids)
            if refresh_ids:
                ph = ",".join("?" for _ in refresh_ids)
                self._conn.execute(f"UPDATE symbol_capsules SET stale = 0 WHERE id IN ({ph})", refresh_ids)
            if stale_ids or refresh_ids:
                self._conn.commit()

        return fresh

    def record_tool_outcome(
        self,
        conversation_id: str,
        repo: str,
        tool_name: str,
        args: dict[str, Any],
        ok: bool,
        error: str = "",
        diff_hint: str = "",
    ) -> dict[str, Any] | None:
        """Track recent failures per (conversation_id, repo); auto-distill an Immune Antibody
        when a subsequent call succeeds within 5 steps on the same file or command family.
        """
        conv = str(conversation_id or "default").strip()
        n_repo = _norm_repo(repo)
        key = (_pending_label(conv), _pending_label(n_repo, 1024))
        if ok:
            with self._lock:
                if key not in self._recent_failures:
                    return None
        t_name = _pending_label(str(tool_name or "").strip())
        safe_args = args if isinstance(args, dict) else {}
        file_target = _pending_label(_extract_file_target(safe_args), 4096)
        cmd_str = _extract_command_str(safe_args)
        cmd_fam = _command_family(cmd_str)
        now = time.time()

        with self._lock:
            if ok and key not in self._recent_failures:
                return None
            # Advance even on uninformative errors. A success exactly five
            # steps later can still match, then that record expires.
            step, pending = self._recent_failures.pop(key, (0, []))
            step += 1
            fail_rec = None
            if ok:
                for index in range(len(pending) - 1, -1, -1):
                    if (_families_match(pending[index], t_name, file_target, cmd_fam)
                            and not _read_only_hint(diff_hint or f"via {t_name}")):
                        fail_rec = pending.pop(index)
                        break
            pending = [r for r in pending if step - r["step"] < _MAX_DISTILL_WINDOW_STEPS]
            if not ok:
                err_sig = _normalize_error_signature(error, cmd_str)
                if _has_signal(err_sig):
                    pending.append({
                        "step": step,
                        "tool_name": t_name,
                        "file_target": file_target,
                        "cmd_digest": _command_digest(cmd_str),
                        "uses_chain": "&&" in cmd_str,
                        "cmd_family": cmd_fam,
                        "error_sig": err_sig,
                    })
            if pending:
                self._recent_failures[key] = (step, pending)
                if len(self._recent_failures) > _MAX_PENDING_CONVERSATIONS:
                    self._recent_failures.popitem(last=False)
            if fail_rec is None:
                return None

            error_sig = fail_rec["error_sig"]
            file_pattern = _derive_file_pattern(
                file_target or fail_rec["file_target"],
                cmd_fam or fail_rec["cmd_family"],
                t_name or fail_rec["tool_name"],
            )
            fix_hint = _synthesize_fix_hint(fail_rec, t_name, safe_args, cmd_str, file_target, diff_hint)
            if not _actionable_repair(error_sig, fix_hint):
                return None
            tool_family = cmd_fam or fail_rec["cmd_family"] or t_name
            ttl = _DEFAULT_ANTIBODY_TTL_S
            expires_at = now + ttl

            existing = self._conn.execute(
                "SELECT id, confidence, hit_count, created_at FROM immune_antibodies WHERE error_sig = ? AND file_pattern = ?",
                (error_sig, file_pattern),
            ).fetchone()

            if existing is not None:
                new_conf = round(min(0.99, float(existing["confidence"]) + 0.10), 4)
                hit_count = int(existing["hit_count"])
                created_at = float(existing["created_at"])
                row_id = int(existing["id"])
                self._conn.execute(
                    """
                    UPDATE immune_antibodies
                    SET fix_hint = ?, tool_family = ?, repo = ?, confidence = ?,
                        ttl = ?, updated_at = ?, expires_at = ?
                    WHERE id = ?
                    """,
                    (fix_hint, tool_family, n_repo, new_conf, ttl, now, expires_at, row_id),
                )
            else:
                new_conf = 0.75
                hit_count = 0
                created_at = now
                cur = self._conn.execute(
                    """
                    INSERT INTO immune_antibodies
                        (error_sig, fix_hint, file_pattern, tool_family, repo, confidence, hit_count, ttl, created_at, updated_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                    """,
                    (error_sig, fix_hint, file_pattern, tool_family, n_repo, new_conf, ttl, now, now, expires_at),
                )
                row_id = int(cur.lastrowid)

            self._conn.commit()

        return {
            "id": row_id,
            "error_sig": error_sig,
            "fix_hint": fix_hint,
            "file_pattern": file_pattern,
            "tool_family": tool_family,
            "repo": n_repo,
            "confidence": new_conf,
            "hit_count": hit_count,
            "ttl": ttl,
            "created_at": created_at,
            "updated_at": now,
            "expires_at": expires_at,
        }

    def match_antibodies(self, text_or_path: str, limit: int = 5, *, repo: str | None = None) -> list[dict[str, Any]]:
        """Match informative active antibodies; prefer the supplied repo after a real match."""
        query = str(text_or_path or "").strip()
        if not query:
            return []

        q_norm = " ".join(query.replace("\\", "/").lower().split())
        n_repo = _norm_repo(repo) if repo is not None else ""
        q_basename = Path(q_norm).name if "/" in q_norm or "." in q_norm else q_norm
        q_tokens = {tok for tok in _WORD_RE.findall(q_norm) if tok not in _STOPWORDS}
        q_codes = {m.group(1).lower() for m in _CS_ERROR_RE.finditer(query)}
        q_py_codes = {m.group(1).lower() for m in _PY_ERROR_RE.finditer(query)}
        now = time.time()

        scored: list[tuple[float, dict[str, Any]]] = []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, error_sig, fix_hint, file_pattern, tool_family, repo,
                       confidence, hit_count, ttl, created_at, updated_at, expires_at
                FROM immune_antibodies
                WHERE expires_at > ?
                ORDER BY confidence DESC, hit_count DESC, updated_at DESC
                """,
                (now,),
            ).fetchall()

            for row in rows:
                score = 0.0
                fp = str(row["file_pattern"] or "").replace("\\", "/").lower()
                sig = str(row["error_sig"] or "")
                if not _actionable_repair(sig, row["fix_hint"]):
                    continue
                esig = " ".join(sig.replace("\\", "/").lower().split())
                fhint = str(row["fix_hint"] or "").lower()
                tfam = str(row["tool_family"] or "").lower()

                # 1. File pattern / command family match
                if fp and fp != "*":
                    if fp.startswith("cmd:"):
                        cmd_tok = fp[4:]
                        root_cmd = cmd_tok.split(":")[0]
                        cmd_phrase = cmd_tok.replace(":", " ")
                        if cmd_phrase and re.search(rf"(?<![\w.-]){re.escape(cmd_phrase)}(?![\w.-])", q_norm):
                            score += 2.6
                        elif root_cmd and re.search(rf"\b{re.escape(root_cmd)}\b", q_norm):
                            score += 1.8
                    elif fp.startswith("tool:"):
                        tool_tok = fp[5:]
                        if tool_tok and re.search(rf"(?<![\w.-]){re.escape(tool_tok)}(?![\w.-])", q_norm):
                            score += 1.6
                    else:
                        fp_base = Path(fp).name
                        if q_norm == fp or q_norm.endswith("/" + fp) or fp.endswith("/" + q_norm):
                            score += 3.2
                        elif q_basename and fp_base and q_basename == fp_base:
                            score += 2.6
                        elif fnmatch.fnmatch(q_norm, fp) or fnmatch.fnmatch(q_basename, fp):
                            score += 2.4

                # 2. Error code / signature match
                if q_codes.intersection(m.group(1).lower() for m in _CS_ERROR_RE.finditer(sig)):
                    score += 3.5
                if q_py_codes.intersection(m.group(1).lower() for m in _PY_ERROR_RE.finditer(sig)):
                    score += 3.0
                if "&&" in query and esig.startswith("ps51:") and "&&" in esig:
                    score += 3.2
                if len(esig) >= 12 and re.search(rf"(?<![\w.-]){re.escape(esig)}(?![\w.-])", q_norm):
                    score += 3.0

                # 3. Keyword overlap against error_sig + fix_hint + tool_family
                ab_tokens = {
                    tok
                    for tok in _WORD_RE.findall(f"{esig} {fhint} {tfam}")
                    if tok not in _STOPWORDS and len(tok) >= 4
                }
                overlap = q_tokens & ab_tokens
                if len(overlap) >= 2:
                    score += min(2.4, 0.85 * len(overlap))

                if score >= 1.5:
                    if n_repo and _norm_repo(row["repo"]) == n_repo:
                        score += 0.45
                    scored.append((score, dict(row)))

            scored.sort(
                key=lambda item: (item[0], float(item[1]["confidence"]), int(item[1]["hit_count"])),
                reverse=True,
            )
            chosen = [item[1] for item in scored[: max(1, int(limit))]]

            if chosen:
                ids = [int(r["id"]) for r in chosen]
                ph = ",".join("?" for _ in ids)
                self._conn.execute(
                    f"UPDATE immune_antibodies SET hit_count = hit_count + 1, updated_at = ? WHERE id IN ({ph})",
                    [now, *ids],
                )
                self._conn.commit()
                for r in chosen:
                    r["hit_count"] = int(r["hit_count"]) + 1
                    r["updated_at"] = now

        return chosen

    def migrate_canonical_repos_and_detox(self, *, dry_run: bool = True) -> dict[str, Any]:
        """Audit this store, or apply a migration on an explicitly backed-up offline store."""
        with self._lock:
            return migrate_canonical_repos_and_detox(self.db_path, dry_run=dry_run)

    def status(self) -> dict[str, Any]:
        """Return live telemetry: capsule count, stale count, active antibodies count, total hits."""
        now = time.time()
        with self._lock:
            cap_row = self._conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN stale != 0 THEN 1 ELSE 0 END), 0) AS stale_cnt FROM symbol_capsules"
            ).fetchone()
            ab_row = self._conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN expires_at > ? THEN 1 ELSE 0 END), 0) AS active_cnt,
                    COALESCE(SUM(hit_count), 0) AS total_hits
                FROM immune_antibodies
                """,
                (now,),
            ).fetchone()

        total_caps = int(cap_row["total"]) if cap_row else 0
        stale_cnt = int(cap_row["stale_cnt"]) if cap_row else 0
        active_ab = int(ab_row["active_cnt"]) if ab_row else 0
        total_hits = int(ab_row["total_hits"]) if ab_row else 0

        return {
            "ok": True,
            "db_path": str(self.db_path),
            "capsule_count": total_caps,
            "fresh_capsule_count": max(0, total_caps - stale_cnt),
            "stale_count": stale_cnt,
            "active_antibodies_count": active_ab,
            "total_antibody_hits": total_hits,
        }


def _require_unique_key(conn: sqlite3.Connection, table: str, columns: tuple[str, ...]) -> None:
    indexes = conn.execute('SELECT name FROM pragma_index_list(?) WHERE "unique" = 1 AND partial = 0', (table,))
    for (name,) in indexes:
        actual = tuple(row[0] for row in conn.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (name,)))
        if actual == columns:
            return
    raise sqlite3.DatabaseError(f"unexpected Akashic schema: missing {table} uniqueness")


def migrate_canonical_repos_and_detox(
    db_path: Path | str | None = None, *, dry_run: bool = True, repo: str | None = None
) -> dict[str, Any]:
    """Count a detox on an existing read-only snapshot, or transactionally apply offline.

    The writer must be stopped/upgraded and a verified backup must exist before apply.
    No path, raw signature, prompt or capsule content is included in the receipt.
    """
    path = _default_db_path() if db_path is None else Path(db_path)
    scope = _norm_repo(repo) if repo is not None else None
    if scope == "" or (scope is not None and not dry_run):
        raise ValueError("repository scope is reserved for nonempty read-only audits")
    mode = "ro" if dry_run else "rw"
    uri = f"{path.resolve().as_uri()}?mode={mode}"
    counts = dict.fromkeys(("capsules_total", "capsules_normalized", "capsules_merged", "antibodies_total",
                           "antibodies_normalized", "antibodies_low_signal", "antibodies_quarantined"), 0)
    with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as conn, conn:
        if dry_run:
            conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        _require_unique_key(conn, "symbol_capsules", ("repo", "rel_path", "symbol"))
        _require_unique_key(conn, "immune_antibodies", ("error_sig", "file_pattern"))
        if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("Akashic quick_check failed before detox")

        winners: set[tuple[str, str, str]] = set()
        deletes: list[tuple[int]] = []
        updates: list[tuple[str, int]] = []
        for row_id, raw, path_key, symbol in conn.execute(
            "SELECT id, repo, rel_path, symbol FROM symbol_capsules "
            "ORDER BY (stale != 0), updated_at DESC, id DESC"
        ):
            canonical = _norm_repo(raw)
            if scope is not None and canonical != scope:
                continue
            counts["capsules_total"] += 1
            key = (canonical, path_key, symbol)
            if key in winners:
                deletes.append((row_id,))
            else:
                winners.add(key)
                if raw != canonical:
                    updates.append((canonical, row_id))
        counts["capsules_merged"] = len(deletes)
        counts["capsules_normalized"] = len(updates)

        ab_updates: list[tuple[str, float, int]] = []
        now = time.time()
        for row_id, raw, sig, expiry, hint in conn.execute(
            "SELECT id, repo, error_sig, expires_at, fix_hint FROM immune_antibodies"
        ):
            canonical = _norm_repo(raw)
            if scope is not None and canonical != scope:
                continue
            counts["antibodies_total"] += 1
            noise = not _has_signal(sig) or _read_only_hint(hint)
            quarantine = noise and expiry > now
            counts["antibodies_normalized"] += int(raw != canonical)
            counts["antibodies_low_signal"] += int(noise)
            counts["antibodies_quarantined"] += int(quarantine)
            if quarantine or raw != canonical:
                ab_updates.append((canonical, 0.0 if quarantine else expiry, row_id))

        if not dry_run:
            # Remove losing keys before renaming winners, so UNIQUE holds at each statement.
            conn.executemany("DELETE FROM symbol_capsules WHERE id = ?", deletes)
            conn.executemany("UPDATE symbol_capsules SET repo = ? WHERE id = ?", updates)
            conn.executemany("UPDATE immune_antibodies SET repo = ?, expires_at = ? WHERE id = ?", ab_updates)
            if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise sqlite3.DatabaseError("Akashic quick_check failed after detox")
    return {"ok": True, "dry_run": dry_run, "scope": "repo" if scope is not None else "store",
            "integrity": "ok", **counts}


_CORTEX_LOCK = threading.Lock()
_CORTEX_SINGLETON: AkashicCortex | None = None


def get_akashic_cortex(db_path: Path | str | None = None) -> AkashicCortex:
    """Return process-wide AkashicCortex singleton (or a dedicated instance when db_path is explicitly provided)."""
    global _CORTEX_SINGLETON
    if db_path is not None:
        return AkashicCortex(db_path=db_path)
    with _CORTEX_LOCK:
        if _CORTEX_SINGLETON is None:
            _CORTEX_SINGLETON = AkashicCortex(defer_open=True)
        return _CORTEX_SINGLETON
