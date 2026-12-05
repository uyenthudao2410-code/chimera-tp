"""CHIMERA Omega-Spine: Zero-Copy ctypes Bridge to Rust Native X-Ray Core.

Accelerates CHIMERA's hottest pure-Python codebase operations using `chimera_tp/_chimera_core.so`:
  1. `regex_search_dir` — Parallel Rust sorted walk + literal/word/anchor matcher + complex-regex
     prefilter + Wild Idea 1024-bit Mtime-Validated Trigram Bloom Index (<1 MiB RAM).
  2. `newline_offsets_fast`, `mask_js_ts_fast`, `mask_csharp_fast` — Native code-outline primitives.
  3. `blake2s_bytes`, `blake2s_file`, `blake2s_batch`, `sha256_file_fast`, `sha256_batch` —
     Zero-GIL native RFC 7693 BLAKE2s and RFC 6234 SHA-256 hashing.

Instant dynamic kill-switch:
  Setting `CHIMERA_NATIVE_XRAY_DISABLE=1` in the environment immediately routes every call
  to the byte-for-byte identical pure-Python implementation with zero restart required.
"""

from __future__ import annotations

import ctypes
import fnmatch
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Sequence

try:
    import re._parser as _sre_parse  # Python 3.11+
except ImportError:  # pragma: no cover
    import sre_parse as _sre_parse  # type: ignore[no-redef]

_SKIP_DIRS = frozenset({
    ".git",
    "bin",
    "obj",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "target",
    "dist",
    "build",
    "artifacts",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".chimera_cold_backing",
})

_TEXT_EXTS = frozenset({
    ".cs", ".csproj", ".sln", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".rs", ".c", ".h", ".cpp", ".hpp", ".go", ".java", ".json", ".toml", ".yaml",
    ".yml", ".xml", ".md", ".txt", ".ini", ".cfg", ".sh", ".ps1", ".sql", ".html",
    ".css", ".razor", ".xaml",
})

MODE_EXACT_LITERAL = 0
MODE_WORD_LITERAL = 1
MODE_ANCHORED_START = 2
MODE_PREFILTER_CANDIDATES = 3
MODE_WALK_ONLY = 4
FLAG_IGNORE_CASE = 0x10
FLAG_USE_BLOOM = 0x20

_LIB_LOCK = threading.Lock()
_BOUND_LIB: ctypes.CDLL | None = None
_BIND_ATTEMPTED = False


def is_native_xray_disabled() -> bool:
    """Dynamic kill-switch checked at call time (`CHIMERA_NATIVE_XRAY_DISABLE=1`)."""
    val = str(os.environ.get("CHIMERA_NATIVE_XRAY_DISABLE") or "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _get_xray_lib() -> ctypes.CDLL | None:
    global _BOUND_LIB, _BIND_ATTEMPTED
    if is_native_xray_disabled():
        return None
    if _BIND_ATTEMPTED:
        return _BOUND_LIB
    with _LIB_LOCK:
        if _BIND_ATTEMPTED:
            return _BOUND_LIB
        _BIND_ATTEMPTED = True
        lib: ctypes.CDLL | None = None
        try:
            from .. import native as _native_mod
            lib = getattr(_native_mod, "_DLL", None)
        except Exception:
            lib = None
        if lib is None:
            lib_dir = Path(__file__).resolve().parents[1]
            cand = lib_dir / ("_chimera_core.dll" if os.name == "nt" else "_chimera_core.so")
            if cand.is_file():
                try:
                    lib = ctypes.CDLL(str(cand))
                except OSError:
                    lib = None
        if lib is not None and hasattr(lib, "chimera_blake2s_bytes") and hasattr(lib, "chimera_xray_search_dir"):
            _bind_xray_signatures(lib)
            _BOUND_LIB = lib
        return _BOUND_LIB


def _bind_xray_signatures(lib: ctypes.CDLL) -> None:
    c_void_p = ctypes.c_void_p
    c_size_t = ctypes.c_size_t
    c_ssize_t = ctypes.c_ssize_t
    c_i32 = ctypes.c_int32
    c_u32 = ctypes.c_uint32
    c_u64_p = ctypes.POINTER(ctypes.c_uint64)
    c_i64_p = ctypes.POINTER(ctypes.c_int64)
    c_u8_p = ctypes.POINTER(ctypes.c_uint8)

    lib.chimera_blake2s_bytes.argtypes = [c_void_p, c_size_t, c_size_t, c_void_p]
    lib.chimera_blake2s_bytes.restype = c_i32

    lib.chimera_blake2s_file.argtypes = [c_void_p, c_size_t, c_size_t, c_void_p]
    lib.chimera_blake2s_file.restype = c_i32

    lib.chimera_blake2s_batch.argtypes = [c_void_p, c_size_t, c_size_t, c_void_p, c_i64_p, c_size_t]
    lib.chimera_blake2s_batch.restype = c_ssize_t

    lib.chimera_sha256_file.argtypes = [c_void_p, c_size_t, c_void_p]
    lib.chimera_sha256_file.restype = c_i32

    lib.chimera_sha256_batch.argtypes = [c_void_p, c_size_t, c_void_p, c_i64_p, c_size_t]
    lib.chimera_sha256_batch.restype = c_ssize_t

    lib.chimera_newline_offsets.argtypes = [c_void_p, c_size_t, c_u64_p, c_size_t]
    lib.chimera_newline_offsets.restype = c_ssize_t

    lib.chimera_mask_js_ts.argtypes = [c_void_p, c_size_t, c_void_p, c_size_t]
    lib.chimera_mask_js_ts.restype = c_ssize_t

    lib.chimera_mask_csharp.argtypes = [c_void_p, c_size_t, c_void_p, c_size_t]
    lib.chimera_mask_csharp.restype = c_ssize_t

    lib.chimera_xray_search_dir.argtypes = [
        c_void_p, c_size_t,
        c_void_p, c_size_t,
        c_void_p, c_size_t,
        c_void_p, c_size_t,
        c_u32, c_size_t,
        ctypes.POINTER(c_u8_p),
        ctypes.POINTER(c_size_t),
    ]
    lib.chimera_xray_search_dir.restype = c_i32

    lib.chimera_xray_free.argtypes = [c_u8_p, c_size_t]
    lib.chimera_xray_free.restype = None

    lib.chimera_xray_bloom_invalidate.argtypes = [c_void_p, c_size_t]
    lib.chimera_xray_bloom_invalidate.restype = c_i32

    lib.chimera_xray_bloom_stats.argtypes = [c_u64_p, c_u64_p, c_u64_p, c_u64_p]
    lib.chimera_xray_bloom_stats.restype = c_i32


def _ro_ptr(raw: bytes | bytearray) -> tuple[ctypes.c_void_p, Any]:
    if not raw:
        return ctypes.c_void_p(0), raw
    if isinstance(raw, bytes):
        cp = ctypes.c_char_p(raw)
        return ctypes.cast(cp, ctypes.c_void_p), (raw, cp)
    anchor = ctypes.c_ubyte.from_buffer(raw)
    return ctypes.c_void_p(ctypes.addressof(anchor)), (raw, anchor)


def _rw_ptr(buf: bytearray) -> tuple[ctypes.c_void_p, Any]:
    if not buf:
        return ctypes.c_void_p(0), buf
    anchor = ctypes.c_ubyte.from_buffer(buf)
    return ctypes.c_void_p(ctypes.addressof(anchor)), (buf, anchor)


# ---------------------------------------------------------------------------
# 1. BLAKE2s & SHA-256 Hashing (Native Rust + Byte-Exact Python Fallback)
# ---------------------------------------------------------------------------


def blake2s_bytes_python(data: bytes | bytearray | memoryview, digest_size: int = 32) -> bytes:
    return hashlib.blake2s(bytes(data), digest_size=digest_size).digest()


def blake2s_bytes(data: bytes | bytearray | memoryview, digest_size: int = 32) -> bytes:
    """RFC 7693 BLAKE2s over raw bytes (native Rust when enabled, Python fallback on kill-switch)."""
    if not (1 <= digest_size <= 32):
        raise ValueError("digest_size must be in 1..=32")
    lib = _get_xray_lib()
    if lib is None:
        return blake2s_bytes_python(data, digest_size=digest_size)
    raw = data if isinstance(data, (bytes, bytearray)) else bytes(data)
    out = bytearray(digest_size)
    dp, kd = _ro_ptr(raw)
    op, ko = _rw_ptr(out)
    rc = int(lib.chimera_blake2s_bytes(dp, len(raw), digest_size, op))
    _ = (kd, ko)
    if rc != 0:
        return blake2s_bytes_python(raw, digest_size=digest_size)
    return bytes(out)


def blake2s_file_python(path: str | Path, digest_size: int = 16) -> str:
    try:
        h = hashlib.blake2s(digest_size=digest_size)
        with Path(path).open("rb") as fh:
            while chunk := fh.read(65536):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def blake2s_file(path: str | Path, digest_size: int = 16) -> str:
    """Stream-hash a file with BLAKE2s (native Rust zero-GIL when enabled)."""
    if not (1 <= digest_size <= 32):
        raise ValueError("digest_size must be in 1..=32")
    lib = _get_xray_lib()
    if lib is None:
        return blake2s_file_python(path, digest_size=digest_size)
    pb = os.fsencode(str(path))
    out = bytearray(digest_size)
    pp, kp = _ro_ptr(pb)
    op, ko = _rw_ptr(out)
    rc = int(lib.chimera_blake2s_file(pp, len(pb), digest_size, op))
    _ = (kp, ko)
    if rc == 0:
        return out.hex()
    if rc == -2:
        return ""
    return blake2s_file_python(path, digest_size=digest_size)


def blake2s_batch_python(paths: Sequence[str | Path], digest_size: int = 16) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for raw_p in paths:
        p = Path(raw_p)
        try:
            h = hashlib.blake2s(digest_size=digest_size)
            sz = 0
            with p.open("rb") as fh:
                while chunk := fh.read(65536):
                    h.update(chunk)
                    sz += len(chunk)
            out.append((h.hexdigest(), sz))
        except OSError:
            out.append(("", -1))
    return out


def blake2s_batch(paths: Sequence[str | Path], digest_size: int = 16) -> list[tuple[str, int]]:
    """Parallel native BLAKE2s over a list of file paths; returns `[(hex_digest, size_or_-1), ...]`."""
    plist = [str(p) for p in paths]
    if not plist:
        return []
    lib = _get_xray_lib()
    if lib is None:
        return blake2s_batch_python(plist, digest_size=digest_size)
    # Guard against embedded NUL in path
    if any("\x00" in s for s in plist):
        return blake2s_batch_python(plist, digest_size=digest_size)
    packed = b"\x00".join(s.encode("utf-8") for s in plist)
    n = len(plist)
    out_dig = bytearray(n * digest_size)
    out_sz = (ctypes.c_int64 * n)()
    pp, kp = _ro_ptr(packed)
    dp, kd = _rw_ptr(out_dig)
    got = int(lib.chimera_blake2s_batch(pp, len(packed), digest_size, dp, out_sz, n))
    _ = (kp, kd)
    if got != n:
        return blake2s_batch_python(plist, digest_size=digest_size)
    res: list[tuple[str, int]] = []
    mv = memoryview(out_dig)
    for i in range(n):
        sz = int(out_sz[i])
        if sz < 0:
            res.append(("", -1))
        else:
            res.append((bytes(mv[i * digest_size : (i + 1) * digest_size]).hex(), sz))
    return res


def sha256_file_python(path: str | Path) -> str:
    try:
        with Path(path).open("rb") as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    except OSError:
        return ""


def sha256_file_fast(path: str | Path) -> str:
    lib = _get_xray_lib()
    if lib is None:
        return sha256_file_python(path)
    pb = os.fsencode(str(path))
    out = bytearray(32)
    pp, kp = _ro_ptr(pb)
    op, ko = _rw_ptr(out)
    rc = int(lib.chimera_sha256_file(pp, len(pb), op))
    _ = (kp, ko)
    if rc == 0:
        return out.hex()
    if rc == -2:
        return ""
    return sha256_file_python(path)


def sha256_batch(paths: Sequence[str | Path]) -> list[tuple[str, int]]:
    plist = [str(p) for p in paths]
    if not plist:
        return []
    lib = _get_xray_lib()
    if lib is None or any("\x00" in s for s in plist):
        res: list[tuple[str, int]] = []
        for s in plist:
            p = Path(s)
            try:
                st = p.stat()
                res.append((sha256_file_python(p), int(st.st_size)))
            except OSError:
                res.append(("", -1))
        return res
    packed = b"\x00".join(s.encode("utf-8") for s in plist)
    n = len(plist)
    out_dig = bytearray(n * 32)
    out_sz = (ctypes.c_int64 * n)()
    pp, kp = _ro_ptr(packed)
    dp, kd = _rw_ptr(out_dig)
    got = int(lib.chimera_sha256_batch(pp, len(packed), dp, out_sz, n))
    _ = (kp, kd)
    if got != n:
        return [(sha256_file_python(s), Path(s).stat().st_size if Path(s).is_file() else -1) for s in plist]
    out_list: list[tuple[str, int]] = []
    mv = memoryview(out_dig)
    for i in range(n):
        sz = int(out_sz[i])
        out_list.append(("", -1) if sz < 0 else (bytes(mv[i * 32 : (i + 1) * 32]).hex(), sz))
    return out_list


# ---------------------------------------------------------------------------
# 2. Fast Native Code Outline Primitives (Char-Exact Parity with csharp_xray)
# ---------------------------------------------------------------------------


def newline_offsets_python(text: str) -> list[int]:
    return [m.start() for m in re.finditer("\n", text)]


def newline_offsets_fast(text: str) -> list[int]:
    if not text:
        return []
    lib = _get_xray_lib()
    if lib is None:
        return newline_offsets_python(text)
    raw = text.encode("utf-8")
    n_nl = raw.count(b"\n")
    if n_nl == 0:
        return []
    arr = (ctypes.c_uint64 * n_nl)()
    dp, kd = _ro_ptr(raw)
    got = int(lib.chimera_newline_offsets(dp, len(raw), arr, n_nl))
    _ = kd
    if got != n_nl:
        return newline_offsets_python(text)
    return list(arr)


def mask_js_ts_fast(content: str, fallback_fn: Any) -> str:
    if not content:
        return ""
    lib = _get_xray_lib()
    if lib is None:
        return fallback_fn(content)
    raw = content.encode("utf-8")
    out = bytearray(len(raw))
    dp, kd = _ro_ptr(raw)
    op, ko = _rw_ptr(out)
    rc = int(lib.chimera_mask_js_ts(dp, len(raw), op, len(out)))
    _ = (kd, ko)
    if rc < 0:
        return fallback_fn(content)
    return bytes(out[:rc]).decode("utf-8")


def mask_csharp_fast(content: str, fallback_fn: Any) -> str:
    if not content:
        return ""
    lib = _get_xray_lib()
    if lib is None:
        return fallback_fn(content)
    raw = content.encode("utf-8")
    out = bytearray(len(raw))
    dp, kd = _ro_ptr(raw)
    op, ko = _rw_ptr(out)
    rc = int(lib.chimera_mask_csharp(dp, len(raw), op, len(out)))
    _ = (kd, ko)
    if rc < 0:
        return fallback_fn(content)
    return bytes(out[:rc]).decode("utf-8")


# ---------------------------------------------------------------------------
# 3. Sound Regex Analyzer & Native Parallel Codebase `regex_search`
# ---------------------------------------------------------------------------


def _extract_plain_literal(parsed: Any) -> str | None:
    """Return literal string if parsed regex subpattern is purely LITERAL ops (no newlines/empty)."""
    chars: list[str] = []
    for op, av in parsed:
        if op == _sre_parse.LITERAL:
            ch = chr(av)
            if ch in ("\n", "\r"):
                return None
            chars.append(ch)
        else:
            return None
    if not chars:
        return None
    return "".join(chars)


def _longest_required_literals(parsed: Any) -> list[str]:
    """Extract mathematically guaranteed literal substrings from a parsed regex (0% false negatives)."""
    lits: list[str] = []
    cur: list[str] = []

    def flush() -> None:
        if len(cur) >= 2:
            lits.append("".join(cur))
        cur.clear()

    for op, av in parsed:
        if op == _sre_parse.LITERAL:
            ch = chr(av)
            if ch in ("\n", "\r", "\x00"):
                flush()
            else:
                cur.append(ch)
        elif op == _sre_parse.SUBPATTERN:
            flush()
            lits.extend(_longest_required_literals(av[3]))
        else:
            flush()
    flush()
    lits.sort(key=len, reverse=True)
    return lits


def classify_regex_for_native(pattern: str, ignore_case: bool) -> tuple[int, list[str]]:
    """Classify Python regex into (native_mode, needles) with ZERO false positives or negatives."""
    if not pattern or "\x00" in pattern or "\n" in pattern or "\r" in pattern:
        return (MODE_WALK_ONLY, [])
    flags = re.IGNORECASE if ignore_case else 0
    try:
        parsed = _sre_parse.parse(pattern, flags)
    except Exception:
        return (MODE_WALK_ONLY, [])
    # Respect inline flags inside pattern (e.g. `(?i)` / `(?m)` / `(?s)`) conservatively
    inline_flags = parsed.state.flags & ~(re.UNICODE | (re.IGNORECASE if ignore_case else 0))
    if inline_flags != 0:
        return (MODE_WALK_ONLY, [])

    # Unwrap top-level non-branching capturing/non-capturing group `(foo)`
    nodes = list(parsed)
    while len(nodes) == 1 and nodes[0][0] == _sre_parse.SUBPATTERN:
        nodes = list(nodes[0][1][3])

    if not nodes:
        return (MODE_WALK_ONLY, [])

    # 1. Plain literal
    plain = _extract_plain_literal(nodes)
    if plain is not None:
        if not ignore_case or plain.isascii():
            return (MODE_EXACT_LITERAL, [plain])
        return (MODE_WALK_ONLY, [])

    # 2. Pure alternation of plain literals: `foo|bar|baz`
    if len(nodes) == 1 and nodes[0][0] == _sre_parse.BRANCH:
        branches = nodes[0][1][1]
        alts: list[str] = []
        ok = True
        for br in branches:
            lit = _extract_plain_literal(br)
            if lit is None or (ignore_case and not lit.isascii()):
                ok = False
                break
            alts.append(lit)
        if ok and alts:
            return (MODE_EXACT_LITERAL, alts)

    # 3. Word-boundary ASCII literal: `\bidentifier\b`
    if (
        len(nodes) >= 3
        and nodes[0] == (_sre_parse.AT, _sre_parse.AT_BOUNDARY)
        and nodes[-1] == (_sre_parse.AT, _sre_parse.AT_BOUNDARY)
    ):
        mid = _extract_plain_literal(nodes[1:-1])
        if mid is not None and mid.isascii() and all(c.isalnum() or c == "_" for c in mid):
            return (MODE_WORD_LITERAL, [mid])

    # 4. Anchored line-start literal: `^prefix`
    if len(nodes) >= 2 and nodes[0] in (
        (_sre_parse.AT, _sre_parse.AT_BEGINNING),
        (_sre_parse.AT, _sre_parse.AT_BEGINNING_STRING),
    ):
        rest = _extract_plain_literal(nodes[1:])
        if rest is not None and (not ignore_case or rest.isascii()):
            return (MODE_ANCHORED_START, [rest])

    # 5. Complex regex with mathematically required literal anchor -> Native Prefilter!
    req = _longest_required_literals(nodes)
    if req:
        best = req[0]
        if not ignore_case or best.isascii():
            return (MODE_PREFILTER_CANDIDATES, [best])

    # 6. Branch where EVERY branch has a required literal -> multi-needle OR prefilter!
    if len(nodes) == 1 and nodes[0][0] == _sre_parse.BRANCH:
        branches = nodes[0][1][1]
        br_needles: list[str] = []
        all_have = True
        for br in branches:
            rl = _longest_required_literals(br)
            if not rl or (ignore_case and not rl[0].isascii()):
                all_have = False
                break
            br_needles.append(rl[0])
        if all_have and br_needles:
            return (MODE_PREFILTER_CANDIDATES, br_needles)

    return (MODE_WALK_ONLY, [])


def _scan_file_python_rx(fp: Path, rel: str, rx: re.Pattern[str], remaining: int) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    try:
        with fp.open("r", encoding="utf-8", errors="replace", newline=None) as fh:
            for lno, line in enumerate(fh, start=1):
                if rx.search(line):
                    hits.append({"file": rel, "line": lno, "text": line.strip()[:220]})
                    if len(hits) >= remaining:
                        break
    except OSError:
        pass
    return hits


def regex_search_dir_python(
    repo: Path,
    base: Path,
    pattern: str,
    *,
    ignore_case: bool = False,
    glob_pat: str = "*",
    max_hits: int = 50,
) -> dict[str, Any]:
    """Deterministic pure-Python reference implementation of CHIMERA `regex_search`."""
    flags = re.IGNORECASE if ignore_case else 0
    rx = re.compile(pattern, flags)
    max_h = max(1, min(200, int(max_hits)))
    hits: list[dict[str, Any]] = []
    files_scanned = 0

    if base.is_file():
        scan_files = [base]
    else:
        scan_files = []
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for fn in sorted(files):
                fp = Path(root) / fn
                if fp.suffix.lower() not in _TEXT_EXTS and glob_pat == "*":
                    continue
                rel = fp.relative_to(repo).as_posix()
                if glob_pat == "*" or fnmatch.fnmatch(fn, glob_pat) or fnmatch.fnmatch(rel, glob_pat):
                    scan_files.append(fp)

    for fp in scan_files:
        files_scanned += 1
        rel = fp.relative_to(repo).as_posix()
        file_hits = _scan_file_python_rx(fp, rel, rx, max_h - len(hits))
        hits.extend(file_hits)
        if len(hits) >= max_h:
            break

    return {
        "ok": True,
        "pattern": pattern,
        "files_scanned": files_scanned,
        "hit_count": len(hits),
        "hits": hits,
    }


def regex_search_dir(
    repo: Path,
    base: Path,
    pattern: str,
    *,
    ignore_case: bool = False,
    glob_pat: str = "*",
    max_hits: int = 50,
    use_bloom: bool = True,
) -> dict[str, Any]:
    """Accelerated native Rust codebase search with 100% byte-for-byte Python parity."""
    flags = re.IGNORECASE if ignore_case else 0
    rx = re.compile(pattern, flags)  # Always validate regex syntax identically to Python!
    max_h = max(1, min(200, int(max_hits)))

    lib = _get_xray_lib()
    if lib is None:
        return regex_search_dir_python(
            repo, base, pattern, ignore_case=ignore_case, glob_pat=glob_pat, max_hits=max_h
        )

    mode, needles = classify_regex_for_native(pattern, ignore_case)
    mode_flags = mode | (FLAG_IGNORE_CASE if ignore_case else 0) | (FLAG_USE_BLOOM if use_bloom else 0)

    repo_b = str(repo).encode("utf-8")
    base_b = str(base).encode("utf-8")
    glob_b = str(glob_pat or "*").encode("utf-8")
    needles_b = b"\x00".join(nd.encode("utf-8") for nd in needles) if needles else b""

    rp, kr = _ro_ptr(repo_b)
    bp, kb = _ro_ptr(base_b)
    gp, kg = _ro_ptr(glob_b)
    np_, kn = _ro_ptr(needles_b)

    out_ptr = ctypes.POINTER(ctypes.c_uint8)()
    out_len = ctypes.c_size_t(0)
    rc = int(
        lib.chimera_xray_search_dir(
            rp, len(repo_b),
            bp, len(base_b),
            gp, len(glob_b),
            np_, len(needles_b),
            mode_flags,
            max_h,
            ctypes.byref(out_ptr),
            ctypes.byref(out_len),
        )
    )
    _ = (kr, kb, kg, kn)
    if rc != 0 or not out_ptr:
        return regex_search_dir_python(
            repo, base, pattern, ignore_case=ignore_case, glob_pat=glob_pat, max_hits=max_h
        )

    try:
        raw_json = ctypes.string_at(out_ptr, int(out_len.value))
    finally:
        lib.chimera_xray_free(out_ptr, int(out_len.value))

    payload = json.loads(raw_json.decode("utf-8"))
    rmode = payload.get("mode")
    total_files = int(payload.get("total_files") or 0)

    if rmode == "exact":
        fallbacks = payload.get("fallback_files") or []
        if not fallbacks:
            hits = payload.get("hits") or []
            return {
                "ok": True,
                "pattern": pattern,
                "files_scanned": int(payload.get("files_scanned") or 0),
                "hit_count": len(hits),
                "hits": hits,
            }
        # Rare Unicode edge case (e.g. U+212A Kelvin / adjacent non-ASCII word boundary):
        # run Python cleanly to guarantee 100.00% bit-exact parity!
        return regex_search_dir_python(
            repo, base, pattern, ignore_case=ignore_case, glob_pat=glob_pat, max_hits=max_h
        )

    if rmode == "prefilter":
        hits: list[dict[str, Any]] = []
        files_scanned = total_files
        for fidx, rel in payload.get("candidates") or []:
            fp = repo / rel
            file_hits = _scan_file_python_rx(fp, rel, rx, max_h - len(hits))
            hits.extend(file_hits)
            if len(hits) >= max_h:
                files_scanned = int(fidx)
                break
        return {
            "ok": True,
            "pattern": pattern,
            "files_scanned": files_scanned,
            "hit_count": len(hits),
            "hits": hits,
        }

    # rmode == "walk"
    hits = []
    files_scanned = 0
    for rel in payload.get("files") or []:
        files_scanned += 1
        fp = repo / rel
        file_hits = _scan_file_python_rx(fp, rel, rx, max_h - len(hits))
        hits.extend(file_hits)
        if len(hits) >= max_h:
            break
    return {
        "ok": True,
        "pattern": pattern,
        "files_scanned": files_scanned,
        "hit_count": len(hits),
        "hits": hits,
    }


# ---------------------------------------------------------------------------
# 4. Trigram Bloom Controls & Status Telemetry
# ---------------------------------------------------------------------------


def bloom_invalidate(path: str | Path | None = None) -> None:
    lib = _get_xray_lib()
    if lib is None:
        return
    if path is None:
        lib.chimera_xray_bloom_invalidate(ctypes.c_void_p(0), 0)
        return
    pb = os.fsencode(str(path))
    pp, kp = _ro_ptr(pb)
    lib.chimera_xray_bloom_invalidate(pp, len(pb))
    _ = kp


def bloom_stats() -> dict[str, int]:
    lib = _get_xray_lib()
    if lib is None:
        return {"entries": 0, "skips": 0, "hits": 0, "approx_bytes": 0}
    e, s, h, b = ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0), ctypes.c_uint64(0)
    lib.chimera_xray_bloom_stats(ctypes.byref(e), ctypes.byref(s), ctypes.byref(h), ctypes.byref(b))
    return {
        "entries": int(e.value),
        "skips": int(s.value),
        "hits": int(h.value),
        "approx_bytes": int(b.value),
    }


def native_xray_status() -> dict[str, Any]:
    disabled = is_native_xray_disabled()
    lib = _get_xray_lib()
    return {
        "enabled": (not disabled) and (lib is not None),
        "disabled_by_env": disabled,
        "native_loaded": lib is not None,
        "bloom": bloom_stats(),
    }


__all__ = [
    "blake2s_batch",
    "blake2s_batch_python",
    "blake2s_bytes",
    "blake2s_bytes_python",
    "blake2s_file",
    "blake2s_file_python",
    "bloom_invalidate",
    "bloom_stats",
    "classify_regex_for_native",
    "is_native_xray_disabled",
    "mask_csharp_fast",
    "mask_js_ts_fast",
    "native_xray_status",
    "newline_offsets_fast",
    "newline_offsets_python",
    "regex_search_dir",
    "regex_search_dir_python",
    "sha256_batch",
    "sha256_file_fast",
    "sha256_file_python",
]
