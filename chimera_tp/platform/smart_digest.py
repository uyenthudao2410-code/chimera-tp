"""CHIMERA Birth-Time 7-Kind Smart Digest, Query-Only BM25 & Breadcrumb Find.

Pure Python stdlib (zero heavy imports, <0.5 MiB RSS) ported from the fastsh/Tquota
structural distillation architecture so Chimera distills noisy stdout/logs/JSON/HTML/
tables/diffs/markdown/code AT BIRTH before output ever enters Codex or Antigravity context.
"""

from __future__ import annotations

import json
import math
import re
import threading
from typing import Any

SIGNAL_NOISE = 0
SIGNAL_SUMMARY = 1
SIGNAL_WARN = 2
SIGNAL_ERROR = 3

_LOCK = threading.Lock()
_STATS: dict[str, Any] = {
    "calls": 0,
    "by_kind": {
        "json": 0,
        "html": 0,
        "table": 0,
        "build_log": 0,
        "diff": 0,
        "markdown": 0,
        "code": 0,
        "flat": 0,
    },
    "raw_bytes_in": 0,
    "digest_bytes_out": 0,
    "bytes_saved": 0,
    "bm25_queries": 0,
    "bm25_index_builds": 0,
    "bm25_index_hits": 0,
    "find_queries": 0,
}

_BM25_INDEX_CACHE_MAX_ENTRIES = 32
_BM25_INDEX_CACHE_MAX_BYTES = 8 * 1024 * 1024
_BM25_INDEX_CACHE: dict[str, dict[str, Any]] = {}
_BM25_INDEX_ORDER: list[str] = []
_BM25_INDEX_BYTES = 0

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "can", "will", "all",
    "into", "about", "then", "than", "when", "where", "what", "which", "how",
})

_ZERO_COUNT_RE = re.compile(
    r"(?:\b0\s+(?:errors?|failures?|failed|warnings?|fatals?|panics?|exceptions?)\b"
    r"|\b(?:errors?|failures?|failed|warnings?|fail)\s*[:=]\s*0\b)",
    re.IGNORECASE,
)
_ERROR_RE = re.compile(
    r"(?:\b(?:error|fatal|panic|traceback|failed|failure|segfault|oom|assertionerror)\b"
    r"|\b[a-z][a-z0-9_]*(?:error|exception)\b"
    r"|\berror\[e\d+\]"
    r"|\bcs\d{4}\b"
    r"|\bts\d{4}\b"
    r"|^\s*(?:e\s+|✗|×|✖))",
    re.IGNORECASE,
)
_WARN_RE = re.compile(r"\b(?:warn(?:ing)?|deprecated|caution|retry(?:ing)?)\b", re.IGNORECASE)
_SUMMARY_RE = re.compile(
    r"(?:\b(?:passed|pass|tests?\s+\d+|exit\s+code|elapsed|duration|finished|built|compiled|summary|total)\b"
    r"|^\s*(?:ok|✔|✓|ℹ)\b)",
    re.IGNORECASE,
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_CODE_DECL_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?|pub(?:\([^)]*\))?\s+|public\s+|private\s+|protected\s+|internal\s+|static\s+|async\s+)*"
    r"(?:def|class|fn|struct|enum|trait|impl|mod|function|interface|type|record|namespace|func|const\s+\w+\s*=\s*(?:async\s*)?\()\s*([A-Za-z0-9_.$<>]+)?",
)
_HTML_STRIP_RE = re.compile(r"<(script|style|noscript|svg|nav|footer|aside)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_HTML_HEADING_RE = re.compile(r"<(h[1-4])\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_BOILERPLATE_HEADING_RE = re.compile(
    r"^(?:table of contents|contents|license|contributing|code of conduct|changelog|acknowledgements?|badges?)$",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")


def get_smart_digest_stats() -> dict[str, Any]:
    with _LOCK:
        saved = int(_STATS["bytes_saved"])
        return {
            "calls": int(_STATS["calls"]),
            "by_kind": dict(_STATS["by_kind"]),
            "raw_bytes_in": int(_STATS["raw_bytes_in"]),
            "digest_bytes_out": int(_STATS["digest_bytes_out"]),
            "bytes_saved": saved,
            "est_tokens_saved": round(saved / 4),
            "bm25_queries": int(_STATS["bm25_queries"]),
            "find_queries": int(_STATS["find_queries"]),
        }


def reset_smart_digest_stats() -> None:
    with _LOCK:
        _STATS["calls"] = 0
        for k in _STATS["by_kind"]:
            _STATS["by_kind"][k] = 0
        _STATS["raw_bytes_in"] = 0
        _STATS["digest_bytes_out"] = 0
        _STATS["bytes_saved"] = 0
        _STATS["bm25_queries"] = 0
        _STATS["find_queries"] = 0


class FenceTracker:
    """Tracks CommonMark fenced code blocks (``` / ~~~) so truncation never leaves an unclosed fence."""

    def __init__(self) -> None:
        self.in_fence: bool = False
        self.marker_char: str = ""
        self.marker_len: int = 0

    def feed_line(self, line: str) -> bool:
        s = line.lstrip(" ")
        if len(line) - len(s) > 3:
            return self.in_fence
        if not s:
            return self.in_fence
        ch = s[0]
        if ch in ("`", "~"):
            n = 0
            while n < len(s) and s[n] == ch:
                n += 1
            if n >= 3:
                rest = s[n:].strip()
                if not self.in_fence:
                    if ch == "`" and "`" in rest:
                        return self.in_fence
                    self.in_fence = True
                    self.marker_char = ch
                    self.marker_len = n
                elif ch == self.marker_char and n >= self.marker_len and not rest:
                    self.in_fence = False
                    self.marker_char = ""
                    self.marker_len = 0
        return self.in_fence

    def closing_fence(self) -> str:
        if not self.in_fence or not self.marker_char:
            return ""
        return self.marker_char * max(3, self.marker_len)


def truncate_utf8_fence_safe(text: str, max_bytes: int, suffix: str = "\n... [truncated]") -> str:
    """Truncate text strictly within `max_bytes` UTF-8 bytes without breaking code fences or multi-byte chars."""
    if not text:
        return ""
    cap = max(64, int(max_bytes))
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= cap:
        return text

    reserve = len(suffix.encode("utf-8")) + 12
    cut_limit = max(32, cap - reserve)
    sliced = raw[:cut_limit].decode("utf-8", errors="ignore")
    last_nl = sliced.rfind("\n")
    if last_nl > len(sliced) // 2:
        sliced = sliced[:last_nl]

    ft = FenceTracker()
    for ln in sliced.split("\n"):
        ft.feed_line(ln)
    closing = ft.closing_fence()
    out = f"{sliced}\n{closing}{suffix}" if closing else f"{sliced}{suffix}"
    out_bytes = out.encode("utf-8", errors="replace")
    if len(out_bytes) > cap:
        out = out_bytes[:cap].decode("utf-8", errors="ignore")
    return out


def strip_ansi(text: str) -> str:
    if "\x1b" not in text:
        return text
    return _ANSI_RE.sub("", text)


_DGM_ALERT_NEEDLES = ("FAIL:", "ERROR:", "Traceback", "AssertionError", "EDQUOT", "Conflict")
_FAST_SIGNAL_PREFILTER_RE = re.compile(
    r"(?:err|fail|fatal|panic|trace|segfault|oom|except|warn|deprecat|caution|retry"
    r"|pass|test|exit|elaps|durat|finish|built|compil|summar|total"
    r"|cs\d{4}|ts\d{4}|^\s*(?:e\s+|ok\b|[✗×✖✔✓ℹ]))",
    re.IGNORECASE,
)


def fast_filter_alert_lines(lines: list[str]) -> list[int]:
    """Promoted DGM winner (`mutant_fast_reject_precompile`, +97.55% p95 speedup, 4/4 oracles).

    Single-pass precompiled substring fast-reject filter for build/test alert extraction.
    """
    hits: list[int] = []
    append = hits.append
    needles = _DGM_ALERT_NEEDLES
    for idx, ln in enumerate(lines):
        if " ... ok" in ln and "ERROR" not in ln and "FAIL" not in ln:
            continue
        for nd in needles:
            if nd in ln:
                append(idx)
                break
    return hits


def classify_signal_line(line: str) -> int:
    s = line.strip()
    if not s:
        return SIGNAL_NOISE
    # Promoted DGM fast-reject: skip 4 regex passes on clean passing/noise lines
    if " ... ok" in s and "ERR" not in s and "err" not in s and "FAIL" not in s and "fail" not in s and "warn" not in s and "WARN" not in s:
        if not s.startswith(("ok", "OK", "Ok", "✔", "✓", "ℹ", "e ", "E ", "✗", "×", "✖")):
            return SIGNAL_NOISE
    if _FAST_SIGNAL_PREFILTER_RE.search(s) is None:
        return SIGNAL_NOISE
    cleaned = _ZERO_COUNT_RE.sub("", s)
    if _ERROR_RE.search(cleaned):
        return SIGNAL_ERROR
    if _WARN_RE.search(cleaned):
        return SIGNAL_WARN
    if _SUMMARY_RE.search(s):
        return SIGNAL_SUMMARY
    return SIGNAL_NOISE


def fold_compact(text: str, *, max_lines: int = 80) -> str:
    lines = text.split("\n")
    if len(lines) <= max_lines:
        return text
    out: list[str] = []
    noise_run = 0
    for idx, ln in enumerate(lines):
        sig = classify_signal_line(ln)
        keep = idx < 4 or idx >= len(lines) - 8 or sig >= SIGNAL_SUMMARY
        if keep:
            if noise_run > 0:
                out.append(f"... [{noise_run} lines folded] ...")
                noise_run = 0
            out.append(ln)
        else:
            noise_run += 1
    if noise_run > 0:
        out.append(f"... [{noise_run} lines folded] ...")
    return "\n".join(out)


def _detect_kind(text: str) -> str:
    trimmed = text.strip()
    if not trimmed:
        return "flat"
    lines = trimmed.split("\n")
    first = lines[0].strip()

    # 1. Unified diff
    diff_markers = sum(
        1 for ln in lines[:40]
        if ln.startswith(("diff --git ", "@@ ", "+++ ", "--- "))
    )
    if diff_markers >= 2 and any(ln.startswith("@@ ") for ln in lines[:60]):
        return "diff"

    # 2. JSON / NDJSON
    if (first.startswith("{") and trimmed.endswith("}")) or (first.startswith("[") and trimmed.endswith("]")):
        try:
            json.loads(trimmed)
            return "json"
        except Exception:
            pass
    if len(lines) >= 2 and first.startswith("{") and first.endswith("}"):
        ok_nd = 0
        for ln in lines[:6]:
            s = ln.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    json.loads(s)
                    ok_nd += 1
                except Exception:
                    break
        if ok_nd >= 2:
            return "json"

    # 3. HTML
    low_head = trimmed[:600].lower()
    if "<!doctype html" in low_head or "<html" in low_head or ("<body" in low_head and "</" in trimmed):
        return "html"

    # 4. Build / test log
    sig_err = 0
    sig_sum = 0
    for ln in lines[:200]:
        lv = classify_signal_line(ln)
        if lv >= SIGNAL_WARN:
            sig_err += 1
        elif lv == SIGNAL_SUMMARY:
            sig_sum += 1
    if sig_err >= 2 or (sig_err >= 1 and sig_sum >= 2):
        return "build_log"

    # 5. Table (markdown pipe table or consistent CSV/TSV)
    pipe_lines = sum(1 for ln in lines[:20] if ln.count("|") >= 2)
    if pipe_lines >= 3:
        return "table"
    if len(lines) >= 4:
        for delim in ("\t", ","):
            c0 = lines[0].count(delim)
            if c0 >= 2 and sum(1 for ln in lines[1:8] if ln.count(delim) == c0) >= 3:
                return "table"

    # 6. Markdown
    md_headings = sum(1 for ln in lines[:80] if _MD_HEADING_RE.match(ln.strip()))
    if md_headings >= 2:
        return "markdown"

    # 7. Code
    code_decls = sum(1 for ln in lines[:120] if _CODE_DECL_RE.match(ln))
    if code_decls >= 2:
        return "code"

    return "flat"


def _summarize_json_value(val: Any, depth: int = 0) -> Any:
    if depth >= 3:
        if isinstance(val, dict):
            return f"{{object:{len(val)} keys}}"
        if isinstance(val, list):
            return f"[array:{len(val)} items]"
    if isinstance(val, dict):
        items = list(val.items())
        out: dict[str, Any] = {}
        for k, v in items[:12]:
            out[str(k)] = _summarize_json_value(v, depth + 1)
        if len(items) > 12:
            out["..."] = f"+{len(items) - 12} keys"
        return out
    if isinstance(val, list):
        if not val:
            return []
        sample = [_summarize_json_value(v, depth + 1) for v in val[:3]]
        if len(val) > 3:
            sample.append(f"... (+{len(val) - 3} more)")
        return sample
    if isinstance(val, str) and len(val) > 140:
        return val[:120] + f"... ({len(val)} chars)"
    return val


def _digest_json(text: str, budget_bytes: int) -> str:
    trimmed = text.strip()
    try:
        parsed = json.loads(trimmed)
        if isinstance(parsed, list):
            hdr = f"[json array: {len(parsed)} items]"
        elif isinstance(parsed, dict):
            keys = ", ".join(list(parsed.keys())[:10])
            hdr = f"[json object: {len(parsed)} keys ({keys})]"
        else:
            hdr = f"[json {type(parsed).__name__}]"
        body = json.dumps(_summarize_json_value(parsed), ensure_ascii=False, indent=2)
        return truncate_utf8_fence_safe(f"{hdr}\n{body}", budget_bytes)
    except Exception:
        lines = [ln.strip() for ln in trimmed.split("\n") if ln.strip()]
        samples: list[str] = [f"[ndjson: {len(lines)} records]"]
        for idx, ln in enumerate(lines[:3]):
            try:
                obj = json.loads(ln)
                samples.append(f"#{idx + 1}: {json.dumps(_summarize_json_value(obj), ensure_ascii=False)}")
            except Exception:
                samples.append(f"#{idx + 1}: {ln[:160]}")
        if len(lines) > 3:
            samples.append(f"... (+{len(lines) - 3} more records)")
        return truncate_utf8_fence_safe("\n".join(samples), budget_bytes)


def _digest_html(text: str, budget_bytes: int) -> str:
    title_m = _HTML_TITLE_RE.search(text)
    title = re.sub(r"\s+", " ", _HTML_TAG_RE.sub("", title_m.group(1))).strip() if title_m else ""
    stripped = _HTML_STRIP_RE.sub(" ", text)
    headings: list[str] = []
    for hm in _HTML_HEADING_RE.finditer(stripped):
        ht = re.sub(r"\s+", " ", _HTML_TAG_RE.sub("", hm.group(2))).strip()
        if ht and not _BOILERPLATE_HEADING_RE.match(ht):
            headings.append(f"{hm.group(1).upper()}: {ht[:100]}")
        if len(headings) >= 12:
            break
    plain = re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", stripped)).strip()
    parts = [f"[html: {title or 'untitled'} · {len(text)} chars]"]
    if headings:
        parts.append("Headings:\n" + "\n".join(f"  - {h}" for h in headings))
    if plain:
        parts.append("Excerpt:\n" + plain[: max(300, budget_bytes // 2)])
    return truncate_utf8_fence_safe("\n".join(parts), budget_bytes)


def _digest_table(text: str, budget_bytes: int) -> str:
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(lines) <= 12:
        return truncate_utf8_fence_safe("\n".join(lines), budget_bytes)
    head = lines[:6]
    tail = lines[-4:]
    omitted = len(lines) - len(head) - len(tail)
    body = f"[table: {len(lines)} rows]\n" + "\n".join(head) + f"\n... [{omitted} rows omitted] ...\n" + "\n".join(tail)
    return truncate_utf8_fence_safe(body, budget_bytes)


def _digest_build_log(text: str, budget_bytes: int) -> str:
    lines = text.split("\n")
    err_indices: list[int] = []
    warn_indices: list[int] = []
    summary_lines: list[str] = []
    for idx, ln in enumerate(lines):
        lv = classify_signal_line(ln)
        if lv == SIGNAL_ERROR:
            err_indices.append(idx)
        elif lv == SIGNAL_WARN:
            warn_indices.append(idx)
        elif lv == SIGNAL_SUMMARY:
            summary_lines.append(f"L{idx + 1}: {ln.strip()[:200]}")

    parts: list[str] = [
        f"[build_log: {len(lines)} lines · errors={len(err_indices)} · warnings={len(warn_indices)}]"
    ]

    # Merge diagnostic blocks around error lines (keep up to 2 secondary error lines inside merged ranges)
    blocks: list[tuple[int, int]] = []
    for ei in err_indices[:12]:
        lo = max(0, ei - 2)
        hi = min(len(lines) - 1, ei + 2)
        if blocks and lo <= blocks[-1][1] + 1:
            blocks[-1] = (blocks[-1][0], max(blocks[-1][1], hi))
        else:
            blocks.append((lo, hi))

    for lo, hi in blocks[:6]:
        snippet = [f"L{i + 1}: {lines[i]}" for i in range(lo, hi + 1)]
        parts.append("--- diagnostic ---\n" + "\n".join(snippet))

    if not blocks and warn_indices:
        parts.append("Warnings:\n" + "\n".join(f"L{i + 1}: {lines[i].strip()[:180]}" for i in warn_indices[:8]))

    if summary_lines:
        parts.append("Summary:\n" + "\n".join(summary_lines[-8:]))

    if len(parts) == 1:
        parts.append(fold_compact(text, max_lines=30))

    return truncate_utf8_fence_safe("\n".join(parts), budget_bytes)


def _digest_diff(text: str, budget_bytes: int) -> str:
    lines = text.split("\n")
    files: list[str] = []
    added = 0
    removed = 0
    hunks: list[str] = []
    for ln in lines:
        if ln.startswith("diff --git "):
            files.append(ln[11:].strip())
        elif ln.startswith("@@ "):
            if len(hunks) < 12:
                hunks.append(ln[:140])
        elif ln.startswith("+") and not ln.startswith("+++ "):
            added += 1
        elif ln.startswith("-") and not ln.startswith("--- "):
            removed += 1
    hdr = f"[diff: {len(files) or 1} files · +{added}/-{removed} lines]"
    parts = [hdr]
    if files:
        parts.append("Files: " + ", ".join(files[:10]))
    if hunks:
        parts.append("Hunks:\n" + "\n".join(hunks))
    if len(parts) <= 2 or budget_bytes > 1000:
        parts.append(text[: max(400, budget_bytes - 400)])
    return truncate_utf8_fence_safe("\n".join(parts), budget_bytes)


def _digest_markdown(text: str, budget_bytes: int) -> str:
    lines = text.split("\n")
    ft = FenceTracker()
    kept: list[str] = []
    skip_section = False
    for idx, ln in enumerate(lines):
        in_fence = ft.feed_line(ln)
        hm = _MD_HEADING_RE.match(ln.strip()) if not in_fence else None
        if hm:
            title = hm.group(2).strip()
            skip_section = bool(_BOILERPLATE_HEADING_RE.match(title))
            if not skip_section:
                kept.append(f"L{idx + 1}: {ln.strip()}")
            continue
        if not skip_section and ln.strip() and len(kept) < 60:
            if not in_fence:
                kept.append(ln[:200])
    hdr = f"[markdown: {len(lines)} lines]"
    return truncate_utf8_fence_safe(f"{hdr}\n" + "\n".join(kept), budget_bytes)


def _digest_code(text: str, budget_bytes: int) -> str:
    lines = text.split("\n")
    kept: list[str] = []
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if idx < 6 or _CODE_DECL_RE.match(ln) or classify_signal_line(ln) >= SIGNAL_WARN:
            kept.append(f"L{idx + 1}: {ln[:180]}")
    if len(kept) < 10:
        kept = [f"L{i + 1}: {ln[:180]}" for i, ln in enumerate(lines[:30])]
    hdr = f"[code: {len(lines)} lines · {len(kept)} structural markers]"
    return truncate_utf8_fence_safe(f"{hdr}\n" + "\n".join(kept), budget_bytes)


def smart_digest(
    text: str,
    *,
    budget_bytes: int = 2400,
    hint_kind: str | None = None,
) -> dict[str, Any]:
    """Distill text by detected structure (7 kinds) strictly within `budget_bytes`."""
    clean = strip_ansi(str(text or "")).replace("\r\n", "\n")
    bytes_before = len(clean.encode("utf-8", errors="replace"))
    cap = max(256, min(32768, int(budget_bytes or 2400)))
    kind = hint_kind if hint_kind in _STATS["by_kind"] else _detect_kind(clean)

    if bytes_before <= cap:
        distilled = clean
        compressed = False
    else:
        if kind == "json":
            distilled = _digest_json(clean, cap)
        elif kind == "html":
            distilled = _digest_html(clean, cap)
        elif kind == "table":
            distilled = _digest_table(clean, cap)
        elif kind == "build_log":
            distilled = _digest_build_log(clean, cap)
        elif kind == "diff":
            distilled = _digest_diff(clean, cap)
        elif kind == "markdown":
            distilled = _digest_markdown(clean, cap)
        elif kind == "code":
            distilled = _digest_code(clean, cap)
        else:
            distilled = truncate_utf8_fence_safe(fold_compact(clean, max_lines=60), cap)
        compressed = True

    bytes_after = len(distilled.encode("utf-8", errors="replace"))
    saved = max(0, bytes_before - bytes_after)
    with _LOCK:
        _STATS["calls"] += 1
        _STATS["by_kind"][kind] = _STATS["by_kind"].get(kind, 0) + 1
        _STATS["raw_bytes_in"] += bytes_before
        _STATS["digest_bytes_out"] += bytes_after
        _STATS["bytes_saved"] += saved

    return {
        "kind": kind,
        "text": distilled,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "bytes_saved": saved,
        "compressed": compressed,
    }


def tokenize_bm25(text: str) -> list[str]:
    """Single-pass ASCII camelCase/snake_case + CJK bigram tokenizer."""
    if not text:
        return []
    tokens: list[str] = []
    n = len(text)
    start = -1
    prev_lower_or_digit = False
    has_cjk = False

    for i, ch in enumerate(text):
        o = ord(ch)
        if o >= 0x3040:
            has_cjk = True
            if start != -1:
                if i - start >= 2:
                    tok = text[start:i].lower()
                    if tok not in _STOPWORDS:
                        tokens.append(tok)
                start = -1
            prev_lower_or_digit = False
            continue
        is_upper = 65 <= o <= 90
        is_lower_or_digit = (97 <= o <= 122) or (48 <= o <= 57)
        if is_upper or is_lower_or_digit:
            if start == -1:
                start = i
            elif is_upper and prev_lower_or_digit:
                if i - start >= 2:
                    tok = text[start:i].lower()
                    if tok not in _STOPWORDS:
                        tokens.append(tok)
                start = i
            prev_lower_or_digit = is_lower_or_digit
        else:
            if start != -1:
                if i - start >= 2:
                    tok = text[start:i].lower()
                    if tok not in _STOPWORDS:
                        tokens.append(tok)
                start = -1
            prev_lower_or_digit = False

    if start != -1 and n - start >= 2:
        tok = text[start:n].lower()
        if tok not in _STOPWORDS:
            tokens.append(tok)

    if has_cjk:
        for run in _CJK_RE.findall(text):
            if len(run) == 1:
                tokens.append(run)
            else:
                for j in range(len(run) - 1):
                    tokens.append(run[j : j + 2])
    return tokens


def split_structural_chunks(text: str, *, window_lines: int = 24, line_offset: int = 0) -> list[dict[str, Any]]:
    lines = text.replace("\r\n", "\n").split("\n")
    chunks: list[dict[str, Any]] = []
    ft = FenceTracker()
    heading_stack: list[tuple[int, str]] = []
    cur_start = 0
    cur_bc = "root"

    def flush(end_excl: int) -> None:
        if end_excl <= cur_start:
            return
        body = "\n".join(lines[cur_start:end_excl])
        if not body.strip():
            return
        chunks.append({
            "start_line": line_offset + cur_start + 1,
            "end_line": line_offset + end_excl,
            "breadcrumb": cur_bc,
            "text": body,
        })

    for i, ln in enumerate(lines):
        in_fence = ft.feed_line(ln)
        hm = _MD_HEADING_RE.match(ln.strip()) if not in_fence else None
        cm = _CODE_DECL_RE.match(ln) if (not in_fence and not hm) else None
        if hm:
            flush(i)
            lvl = len(hm.group(1))
            title = hm.group(2).strip()[:60]
            while heading_stack and heading_stack[-1][0] >= lvl:
                heading_stack.pop()
            heading_stack.append((lvl, title))
            cur_bc = " > ".join(h[1] for h in heading_stack)
            cur_start = i
        elif cm and (i - cur_start) >= 4:
            flush(i)
            cur_bc = (cm.group(1) or ln.strip())[:64]
            cur_start = i
        elif (i - cur_start) >= window_lines and not in_fence:
            flush(i)
            cur_start = i

    flush(len(lines))
    return chunks


def extract_query_chunks(
    text: str,
    query: str,
    *,
    budget_bytes: int = 2400,
    line_offset: int = 0,
    top_k: int = 5,
) -> dict[str, Any]:
    """Query-only BM25 structural retriever (k1=1.2, b=0.75)."""
    with _LOCK:
        _STATS["bm25_queries"] += 1
    q_terms = list(dict.fromkeys(tokenize_bm25(query)))
    if not q_terms or not text.strip():
        return {"matches": [], "text": ""}
    q_index = {t: i for i, t in enumerate(q_terms)}
    chunks = split_structural_chunks(text, line_offset=line_offset)
    if not chunks:
        return {"matches": [], "text": ""}

    n_docs = len(chunks)
    df = [0] * len(q_terms)
    doc_lens = [0] * n_docs
    doc_tfs: list[list[int]] = []
    total_len = 0

    for d, ch in enumerate(chunks):
        toks = tokenize_bm25(f"{ch['breadcrumb']} {ch['text']}")
        doc_lens[d] = len(toks)
        total_len += len(toks)
        tf = [0] * len(q_terms)
        for tok in toks:
            qi = q_index.get(tok)
            if qi is not None:
                tf[qi] += 1
        for qi, freq in enumerate(tf):
            if freq > 0:
                df[qi] += 1
        doc_tfs.append(tf)

    avgdl = max(1.0, total_len / n_docs)
    k1 = 1.2
    b = 0.75
    scored: list[dict[str, Any]] = []
    for d, tf in enumerate(doc_tfs):
        score = 0.0
        for qi, freq in enumerate(tf):
            if freq == 0:
                continue
            idf = math.log(1.0 + (n_docs - df[qi] + 0.5) / (df[qi] + 0.5))
            score += idf * ((freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * (doc_lens[d] / avgdl))))
        if score > 0.0:
            entry = dict(chunks[d])
            entry["score"] = round(score, 4)
            scored.append(entry)

    scored.sort(key=lambda c: (-c["score"], c["start_line"]))
    top = scored[: max(1, int(top_k))]
    formatted = "\n\n".join(
        f"[{c['breadcrumb']} · L{c['start_line']}-L{c['end_line']} · score={c['score']}]\n{c['text']}"
        for c in top
    )
    return {
        "matches": top,
        "text": truncate_utf8_fence_safe(formatted, budget_bytes),
    }


def extract_find_with_breadcrumbs(
    text: str,
    pattern: str,
    *,
    budget_bytes: int = 2400,
    line_offset: int = 0,
    context_lines: int = 2,
    ignore_case: bool = True,
) -> dict[str, Any]:
    """Regex/literal search returning context windows attributed to the matched line's hierarchical breadcrumb."""
    with _LOCK:
        _STATS["find_queries"] += 1
    if not text or not pattern:
        return {"ok": True, "windows": [], "text": f"[no matches for '{pattern}']"}
    try:
        rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        return {"ok": False, "error": f"invalid_regex: {exc}", "windows": [], "text": ""}

    chunks = split_structural_chunks(text, line_offset=line_offset)
    lines = text.replace("\r\n", "\n").split("\n")
    ctx = max(0, min(8, int(context_lines)))
    windows: list[dict[str, int]] = []
    for i, ln in enumerate(lines):
        if rx.search(ln):
            lo = max(0, i - ctx)
            hi = min(len(lines) - 1, i + ctx)
            if windows and lo <= windows[-1]["hi"] + 1:
                windows[-1]["hi"] = max(windows[-1]["hi"], hi)
            else:
                windows.append({"lo": lo, "hi": hi, "first_match_idx": i})

    if not windows:
        return {"ok": True, "windows": [], "text": f"[no matches for '{pattern}']"}

    def find_bc(line_1based: int) -> str | None:
        for c in chunks:
            if c["start_line"] <= line_1based <= c["end_line"]:
                return str(c["breadcrumb"])
        return None

    formatted_windows: list[dict[str, Any]] = []
    for w in windows:
        s_line = line_offset + w["lo"] + 1
        e_line = line_offset + w["hi"] + 1
        m_line = line_offset + w["first_match_idx"] + 1
        bc = find_bc(m_line) or find_bc(s_line)
        hdr = f"[in: {bc} (L{s_line}-L{e_line})]" if bc else f"[in: L{s_line}-L{e_line}]"
        body = "\n".join(lines[w["lo"] : w["hi"] + 1])
        formatted_windows.append({
            "start_line": s_line,
            "end_line": e_line,
            "match_line": m_line,
            "breadcrumb": bc,
            "text": f"{hdr}\n{body}",
        })

    combined = "\n---\n".join(w["text"] for w in formatted_windows)
    return {
        "ok": True,
        "windows": formatted_windows,
        "text": truncate_utf8_fence_safe(combined, budget_bytes),
    }


def build_bm25_index(text: str, *, line_offset: int = 0) -> dict[str, Any]:
    """Build a content-addressed inverted BM25 index over structural chunks."""
    chunks = split_structural_chunks(text, line_offset=line_offset)
    n_docs = len(chunks)
    if n_docs == 0:
        return {
            "chunks": [],
            "postings": {},
            "doc_lens": [],
            "avgdl": 1.0,
            "n_docs": 0,
            "approx_bytes": 128,
        }
    postings: dict[str, list[tuple[int, int]]] = {}
    doc_lens: list[int] = [0] * n_docs
    total_len = 0
    for d, ch in enumerate(chunks):
        toks = tokenize_bm25(f"{ch['breadcrumb']} {ch['text']}")
        doc_lens[d] = len(toks)
        total_len += len(toks)
        tf_map: dict[str, int] = {}
        for tok in toks:
            tf_map[tok] = tf_map.get(tok, 0) + 1
        for term, freq in tf_map.items():
            plist = postings.get(term)
            if plist is None:
                postings[term] = [(d, freq)]
            else:
                plist.append((d, freq))

    approx_bytes = len(text.encode("utf-8", errors="replace")) + len(postings) * 48 + n_docs * 64
    return {
        "chunks": chunks,
        "postings": postings,
        "doc_lens": doc_lens,
        "avgdl": max(1.0, total_len / n_docs),
        "n_docs": n_docs,
        "approx_bytes": approx_bytes,
    }


def query_bm25_index(
    index: dict[str, Any],
    query: str,
    *,
    budget_bytes: int = 2400,
    top_k: int = 5,
) -> dict[str, Any]:
    """Query a prebuilt inverted BM25 index in O(matched_docs) time."""
    with _LOCK:
        _STATS["bm25_queries"] += 1
    q_terms = list(dict.fromkeys(tokenize_bm25(query)))
    n_docs = int(index.get("n_docs") or 0)
    if not q_terms or n_docs <= 0:
        return {"matches": [], "text": ""}

    postings: dict[str, list[tuple[int, int]]] = index["postings"]
    doc_lens: list[int] = index["doc_lens"]
    avgdl = float(index["avgdl"] or 1.0)
    chunks: list[dict[str, Any]] = index["chunks"]

    k1 = 1.2
    b = 0.75
    scores: dict[int, float] = {}
    for term in q_terms:
        plist = postings.get(term)
        if not plist:
            continue
        df = len(plist)
        idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
        for doc_idx, freq in plist:
            dl = doc_lens[doc_idx]
            s = idf * ((freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * (dl / avgdl))))
            scores[doc_idx] = scores.get(doc_idx, 0.0) + s

    if not scores:
        return {"matches": [], "text": ""}

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], chunks[kv[0]]["start_line"]))[: max(1, int(top_k))]
    top: list[dict[str, Any]] = []
    for doc_idx, sc in ranked:
        entry = dict(chunks[doc_idx])
        entry["score"] = round(sc, 4)
        top.append(entry)

    formatted = "\n\n".join(
        f"[{c['breadcrumb']} · L{c['start_line']}-L{c['end_line']} · score={c['score']}]\n{c['text']}"
        for c in top
    )
    return {
        "matches": top,
        "text": truncate_utf8_fence_safe(formatted, budget_bytes),
    }


def query_bm25_cached(
    cache_key: str,
    text: str,
    query: str,
    *,
    budget_bytes: int = 2400,
    top_k: int = 5,
    line_offset: int = 0,
) -> dict[str, Any]:
    """Retrieve BM25 top-K chunks using a bounded 8 MiB content-addressed LRU index cache."""
    global _BM25_INDEX_BYTES
    key = f"{cache_key}:{line_offset}"
    idx_obj: dict[str, Any] | None = None
    hit = False
    with _LOCK:
        idx_obj = _BM25_INDEX_CACHE.get(key)
        if idx_obj is not None:
            hit = True
            _STATS["bm25_index_hits"] += 1
            if key in _BM25_INDEX_ORDER:
                _BM25_INDEX_ORDER.remove(key)
            _BM25_INDEX_ORDER.append(key)

    if idx_obj is None:
        idx_obj = build_bm25_index(text, line_offset=line_offset)
        approx_b = int(idx_obj.get("approx_bytes") or 0)
        with _LOCK:
            _STATS["bm25_index_builds"] += 1
            if approx_b <= _BM25_INDEX_CACHE_MAX_BYTES:
                if key in _BM25_INDEX_CACHE:
                    _BM25_INDEX_BYTES -= int(_BM25_INDEX_CACHE[key].get("approx_bytes") or 0)
                    if key in _BM25_INDEX_ORDER:
                        _BM25_INDEX_ORDER.remove(key)
                _BM25_INDEX_CACHE[key] = idx_obj
                _BM25_INDEX_ORDER.append(key)
                _BM25_INDEX_BYTES += approx_b
                while (
                    len(_BM25_INDEX_ORDER) > _BM25_INDEX_CACHE_MAX_ENTRIES
                    or _BM25_INDEX_BYTES > _BM25_INDEX_CACHE_MAX_BYTES
                ) and _BM25_INDEX_ORDER:
                    evict_k = _BM25_INDEX_ORDER.pop(0)
                    ev = _BM25_INDEX_CACHE.pop(evict_k, None)
                    if ev is not None:
                        _BM25_INDEX_BYTES = max(0, _BM25_INDEX_BYTES - int(ev.get("approx_bytes") or 0))

    res = query_bm25_index(idx_obj, query, budget_bytes=budget_bytes, top_k=top_k)
    res["index_cache_hit"] = hit
    res["indexed_chunks"] = int(idx_obj.get("n_docs") or 0)
    return res


def trim_bm25_cache() -> int:
    """Clear the bounded BM25 index cache under Law 7 memory pressure."""
    global _BM25_INDEX_BYTES
    with _LOCK:
        evicted = len(_BM25_INDEX_CACHE)
        _BM25_INDEX_CACHE.clear()
        _BM25_INDEX_ORDER.clear()
        _BM25_INDEX_BYTES = 0
        return evicted
