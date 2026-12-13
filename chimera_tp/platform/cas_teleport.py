"""CHIMERA <-> Tquota Zero-Byte Shared CAS Teleport (Breakthrough #3).

Resolves and queries offloaded artifacts WITHOUT reloading full multi-MB blobs into LLM context:
  1. Chimera `raw_...` overflow refs (Mnemosyne Raw Store / ephemeral raw cache)
  2. Chimera `exec_*.log` files under Dev Drive / tempdir exec_logs
  3. Tquota SHA-256 verified CAS blobs under strictly allowlisted CAS roots

Security Invariants:
  - Strictly allowlisted roots only; rejects `..`, NUL bytes, and symlink escapes outside root.
  - Verifies SHA-256 integrity on every 64-hex CAS file (or caller-provided `expected_sha256`).
  - Caps blob read size at 4 MiB to protect Chimera daemon RSS (< 80 MiB).
  - Backs repeated BM25 queries with `query_bm25_cached` (8 MiB content-addressed inverted index).
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .smart_digest import (
    extract_find_with_breadcrumbs,
    query_bm25_cached,
    smart_digest,
    truncate_utf8_fence_safe,
)

_MAX_BLOB_BYTES = 4 * 1024 * 1024
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_SHA256_STEM_RE = re.compile(r"^([a-fA-F0-9]{64})(?:\.[A-Za-z0-9_-]{1,8})?$")
_RAW_REF_RE = re.compile(r"^raw_[A-Za-z0-9_-]{6,64}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

_LOCK = threading.Lock()
_STATS = {
    "queries": 0,
    "ok": 0,
    "errors": 0,
    "tamper_rejections": 0,
    "path_rejections": 0,
    "bm25_index_hits": 0,
    "bytes_total_source": 0,
    "bytes_total_returned": 0,
}


def get_cas_teleport_stats() -> dict[str, Any]:
    with _LOCK:
        st = dict(_STATS)
    st["bytes_saved"] = max(0, st["bytes_total_source"] - st["bytes_total_returned"])
    return st


def discover_allowlisted_roots(
    *,
    repo: Path | None = None,
    extra_roots: list[str | Path] | None = None,
) -> list[Path]:
    """Return existing allowlisted CAS & exec_log roots (read-only)."""
    candidates: list[Path] = []

    env_cas = os.environ.get("TQUOTA_CAS_DIR", "").strip()
    if env_cas:
        candidates.append(Path(env_cas))
    env_data = os.environ.get("TQUOTA_DATA_DIR", "").strip()
    if env_data:
        candidates.append(Path(env_data) / "cas")
        candidates.append(Path(env_data) / "artifact-cas")

    # Windows Tquota runtime-data CAS roots
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "Tquota" / "runtime-data" / "cas")
        candidates.append(Path(local_app) / "Tquota" / "runtime-data" / "artifact-cas")
        candidates.append(Path(local_app) / "chimera" / "exec_logs")

    # Linux / POSIX Tquota & Chimera roots
    home = Path.home()
    candidates.extend([
        home / ".local" / "share" / "tquota" / "cas",
        home / ".local" / "share" / "tquota" / "artifact-cas",
        home / "DEV" / "Tqouta" / "local-relay" / "data" / "cas",
        home / "DEV" / "Tqouta" / "local-relay" / "data" / "artifact-cas",
        home / ".chimera" / "exec_logs",
        home / ".chimera" / "raw_refs",
        Path(tempfile.gettempdir()) / "chimera_exec_logs",
    ])

    # Dev Drive roots (Windows Z: / Linux /mnt/chimera-dev)
    dd_env = os.environ.get("CHIMERA_DEV_DRIVE", "").strip()
    if dd_env:
        dd = Path(dd_env)
        candidates.append(dd / "shadows" / "exec_logs")
        candidates.append(dd / "tmp" / "exec_logs")
    if os.name == "nt":
        for drv in ("Z:/shadows/exec_logs", "Z:/tmp/exec_logs"):
            candidates.append(Path(drv))
    else:
        candidates.append(Path("/mnt/chimera-dev/tmp/exec_logs"))

    if repo is not None:
        r = repo.resolve()
        candidates.extend([
            r / "local-relay" / "data" / "cas",
            r / "local-relay" / "data" / "artifact-cas",
            r / "data" / "cas",
            r / "data" / "artifact-cas",
        ])

    if extra_roots:
        for er in extra_roots:
            candidates.append(Path(er))

    seen: set[str] = set()
    resolved: list[Path] = []
    for c in candidates:
        try:
            if not c.is_dir():
                continue
            rp = c.resolve()
            key = os.path.normcase(str(rp))
            if key not in seen:
                seen.add(key)
                resolved.append(rp)
        except OSError:
            continue
    return resolved


def _is_under_allowlisted_root(target: Path, roots: list[Path]) -> Path | None:
    try:
        res = target.resolve(strict=True)
    except OSError:
        return None
    for root in roots:
        try:
            res.relative_to(root)
            return root
        except ValueError:
            continue
    return None


def _resolve_raw_ref_text(raw_ref: str, *, runtime_ref: Any = None) -> tuple[str | None, str]:
    """Look up a Chimera `raw_...` overflow reference from Mnemosyne or ephemeral hooks cache."""
    # 1. Hooks ephemeral raw store (in-memory)
    hooks = getattr(runtime_ref, "hooks", None) if runtime_ref is not None else None
    if hooks is not None:
        for attr in ("_ephemeral_raw_outputs", "_ephemeral_raw", "_raw_cache"):
            store = getattr(hooks, attr, None)
            if isinstance(store, dict) and raw_ref in store:
                entry = store[raw_ref]
                if isinstance(entry, dict):
                    txt = entry.get("output_text") or entry.get("text") or entry.get("content")
                    if isinstance(txt, str):
                        return txt, "chimera_ephemeral_raw"
                elif isinstance(entry, str):
                    return entry, "chimera_ephemeral_raw"

    # 2. Mnemosyne Raw Store (SQLite / disk)
    try:
        from .mnemosyne import get_mnemosyne_core

        mn = get_mnemosyne_core()
        raw_mgr = getattr(mn, "raw", None)
        if raw_mgr is not None:
            for meth in ("get_raw_output", "get_by_ref", "fetch_raw", "read_raw"):
                fn = getattr(raw_mgr, meth, None)
                if callable(fn):
                    res = fn(raw_ref)
                    if isinstance(res, dict):
                        txt = res.get("output_text") or res.get("text") or res.get("content")
                        if isinstance(txt, str):
                            return txt, "chimera_mnemosyne_raw"
                    elif isinstance(res, str):
                        return res, "chimera_mnemosyne_raw"
            # Direct SQLite lookup fallback if raw_mgr has db_path
            db_p = getattr(raw_mgr, "db_path", None) or getattr(mn, "db_path", None)
            if db_p and Path(db_p).is_file():
                import sqlite3

                con = sqlite3.connect(f"file:{db_p}?mode=ro", uri=True, timeout=1.0)
                try:
                    for tbl in ("raw_outputs", "raw_tool_outputs", "raw_captures"):
                        try:
                            row = con.execute(
                                f"SELECT output_text FROM {tbl} WHERE raw_ref_id = ? LIMIT 1",
                                (raw_ref,),
                            ).fetchone()
                            if row and isinstance(row[0], str):
                                return row[0], f"chimera_sqlite:{tbl}"
                        except sqlite3.Error:
                            continue
                finally:
                    con.close()
    except Exception:
        pass
    return None, "not_found"


def query_cas_artifact(
    *,
    ref: str | None = None,
    path: str | None = None,
    sha256: str | None = None,
    query: str | None = None,
    find: str | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    max_bytes: int = 2400,
    top_k: int = 5,
    repo: Path | None = None,
    runtime_ref: Any = None,
    extra_roots: list[str | Path] | None = None,
) -> dict[str, Any]:
    """Resolve and distill/query a Chimera raw ref, exec log, or Tquota verified CAS blob."""
    t0 = time.perf_counter()
    with _LOCK:
        _STATS["queries"] += 1

    cap = max(400, min(8800, int(max_bytes or 2400)))
    raw_ref = str(ref or "").strip()
    raw_path = str(path or "").strip()
    expected_sha = str(sha256 or "").strip().lower()

    if expected_sha and not _SHA256_RE.match(expected_sha):
        with _LOCK:
            _STATS["errors"] += 1
        return {"ok": False, "error": "invalid_sha256_hex"}

    # Basic traversal / NUL guard
    for val in (raw_ref, raw_path):
        if "\x00" in val or ".." in Path(val).parts:
            with _LOCK:
                _STATS["errors"] += 1
                _STATS["path_rejections"] += 1
            return {"ok": False, "error": "path_traversal_rejected"}

    text: str | None = None
    source_kind = ""
    source_id = ""
    verified_sha256 = ""

    # Route 1: Chimera `raw_...` overflow reference
    if raw_ref and _RAW_REF_RE.match(raw_ref):
        txt, src = _resolve_raw_ref_text(raw_ref, runtime_ref=runtime_ref)
        if txt is None:
            with _LOCK:
                _STATS["errors"] += 1
            return {"ok": False, "error": "raw_ref_not_found", "ref": raw_ref}
        text = txt
        source_kind = src
        source_id = raw_ref
        verified_sha256 = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        if expected_sha and verified_sha256 != expected_sha:
            with _LOCK:
                _STATS["errors"] += 1
                _STATS["tamper_rejections"] += 1
            return {"ok": False, "error": "cas_sha256_mismatch", "expected": expected_sha, "actual": verified_sha256}
    else:
        roots = discover_allowlisted_roots(repo=repo, extra_roots=extra_roots)
        target_file: Path | None = None

        # Route 2: Direct hash lookup (`sha256` or 64-hex `ref`)
        lookup_hash = expected_sha or (raw_ref.lower() if _SHA256_RE.match(raw_ref) else "")
        if not raw_path and lookup_hash:
            for root in roots:
                for suffix in (".txt", ".cas", ".json", ".log", ""):
                    cand = root / f"{lookup_hash}{suffix}"
                    if cand.is_file() and _is_under_allowlisted_root(cand, roots) is not None:
                        target_file = cand.resolve()
                        break
                    # Also check 2-char sharded CAS subdir `<root>/<ab>/<hash>...`
                    sharded = root / lookup_hash[:2] / f"{lookup_hash}{suffix}"
                    if sharded.is_file() and _is_under_allowlisted_root(sharded, roots) is not None:
                        target_file = sharded.resolve()
                        break
                if target_file is not None:
                    break
        elif raw_path or raw_ref:
            cand_raw = raw_path or raw_ref
            cand_p = Path(cand_raw)
            if cand_p.is_absolute():
                if _is_under_allowlisted_root(cand_p, roots) is not None and cand_p.is_file():
                    target_file = cand_p.resolve()
                else:
                    with _LOCK:
                        _STATS["errors"] += 1
                        _STATS["path_rejections"] += 1
                    return {"ok": False, "error": "path_outside_allowlisted_cas_roots"}
            else:
                if not _SAFE_NAME_RE.match(cand_raw):
                    with _LOCK:
                        _STATS["errors"] += 1
                        _STATS["path_rejections"] += 1
                    return {"ok": False, "error": "invalid_relative_cas_name"}
                for root in roots:
                    c = root / cand_raw
                    if c.is_file() and _is_under_allowlisted_root(c, roots) is not None:
                        target_file = c.resolve()
                        break

        if target_file is None:
            with _LOCK:
                _STATS["errors"] += 1
            return {"ok": False, "error": "cas_artifact_not_found"}

        try:
            st = target_file.stat()
        except OSError as exc:
            with _LOCK:
                _STATS["errors"] += 1
            return {"ok": False, "error": f"stat_failed:{exc}"}

        if st.st_size > _MAX_BLOB_BYTES:
            with _LOCK:
                _STATS["errors"] += 1
            return {"ok": False, "error": f"cas_blob_exceeds_4mib_cap:{st.st_size}"}

        raw_bytes = target_file.read_bytes()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()

        # Mandatory SHA-256 verification for 64-hex CAS filenames OR caller-provided sha256
        stem_m = _SHA256_STEM_RE.match(target_file.name)
        inferred_sha = stem_m.group(1).lower() if stem_m else ""
        check_sha = expected_sha or inferred_sha
        if check_sha and actual_sha != check_sha:
            with _LOCK:
                _STATS["errors"] += 1
                _STATS["tamper_rejections"] += 1
            return {
                "ok": False,
                "error": "cas_sha256_mismatch",
                "expected": check_sha,
                "actual": actual_sha,
            }

        text = raw_bytes.decode("utf-8", errors="replace")
        verified_sha256 = actual_sha
        source_kind = "tquota_cas_verified" if inferred_sha else "chimera_exec_log"
        source_id = target_file.name

    assert text is not None
    source_bytes = len(text.encode("utf-8", errors="replace"))
    total_lines = len(text.splitlines())

    mode = "smart_digest"
    digest_kind = "flat"
    index_cache_hit = False
    matches_count = 0
    out_text = ""

    if isinstance(query, str) and query.strip():
        mode = "bm25"
        qres = query_bm25_cached(verified_sha256, text, query.strip(), budget_bytes=cap, top_k=top_k)
        out_text = str(qres.get("text") or "")
        index_cache_hit = bool(qres.get("index_cache_hit", False))
        matches_count = len(qres.get("matches") or [])
        digest_kind = "bm25"
        if not out_text:
            out_text = f"[no BM25 matches for {query.strip()!r} in {source_id} ({total_lines} lines)]"
    elif isinstance(find, str) and find.strip():
        mode = "find"
        fres = extract_find_with_breadcrumbs(text, find.strip(), budget_bytes=cap)
        if not fres.get("ok"):
            with _LOCK:
                _STATS["errors"] += 1
            return {"ok": False, "error": fres.get("error") or "find_failed"}
        out_text = str(fres.get("text") or "")
        matches_count = len(fres.get("windows") or [])
        digest_kind = "find"
    elif start_line is not None or end_line is not None:
        mode = "line_slice"
        lines = text.splitlines()
        s = max(1, int(start_line or 1))
        e = min(len(lines), int(end_line or (s + 120)))
        if e < s:
            e = s
        numbered = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))
        out_text = truncate_utf8_fence_safe(numbered, cap)
        digest_kind = "line_slice"
    else:
        sd = smart_digest(text, budget_bytes=cap)
        digest_kind = str(sd.get("kind") or "flat")
        out_text = str(sd.get("text") or "")

    out_bytes = len(out_text.encode("utf-8", errors="replace"))
    with _LOCK:
        _STATS["ok"] += 1
        if index_cache_hit:
            _STATS["bm25_index_hits"] += 1
        _STATS["bytes_total_source"] += source_bytes
        _STATS["bytes_total_returned"] += out_bytes

    return {
        "ok": True,
        "source_kind": source_kind,
        "source_id": source_id,
        "sha256": verified_sha256,
        "mode": mode,
        "digest_kind": digest_kind,
        "index_cache_hit": index_cache_hit,
        "matches_count": matches_count,
        "total_lines": total_lines,
        "bytes_before": source_bytes,
        "bytes_after": out_bytes,
        "bytes_saved": max(0, source_bytes - out_bytes),
        "content": out_text,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
