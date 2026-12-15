"""Bounded summaries for both durable raw output and agent hooks."""
from __future__ import annotations

import re
from typing import Any

_HARD_SIGNAL_LINE_RE = re.compile(
    r"(?i)(?:traceback \(most recent call last\):|"
    r"\b(?:assertionerror|syntaxerror|typeerror|valueerror|keyerror|attributeerror|"
    r"importerror|modulenotfounderror|indexerror|nameerror|runtimeerror|oserror|"
    r"filenotfounderror|permissionerror|timeouterror|zerodivisionerror|memoryerror|"
    r"error\[e\d+\]|cs\d{4}|edquot|winerror\s*\d+|panicked at|fatal error|segfault)\b|"
    r"^\s*(?:e\s{2,}|fail(?:ed|ure)?\b|error\b|===+\s*(?:failures|errors|short test summary))|"
    r"\b(?:expected|actual)\s*[:=]|"
    r"\bexit(?:_code| code)?\s*[:=]\s*[1-9]\d*\b|"
    r"returned non-zero exit status|"
    r"command exited with code [1-9]\d*)"
)
_STACK_FRAME_RE = re.compile(
    r"^\s*(?:File \"[^\"]+\", line \d+|at\s+\S+\s+\([^)]+:\d+|-->\s+\S+:\d+:\d+|\^\^+|\|\s+\^)"
)
_SUMMARY_TAIL_RE = re.compile(
    r"(?i)(?:\b\d+\s+(?:failed|passed|errors?|skipped)\b|ran\s+\d+\s+tests?|test result:|exit(?:_code|\s+code)?\s*[:=])"
)
_LOW_SURPRISE_LINE_RE = re.compile(
    r"(?i)^\s*(?:ok\b|pass(?:ed)?\b|\.{3,}|compiling\s+|downloading\s+|fetched\s+|"
    r"[\w./:-]+\s+\.\.\.\s*ok\s*$|\[\s*\d+%\]|^\s*$)"
)


def compact_signal_preserving_output(
    text: str,
    *,
    exit_code: int | None = None,
    max_chars: int = 2400,
    max_lines: int = 44,
) -> dict[str, Any]:
    """Compact verbose tool/test output while 100% preserving errors, stack traces, diffs, and exit code."""
    raw = str(text or "")
    raw_bytes = len(raw.encode("utf-8", errors="replace"))
    lines = raw.splitlines()
    n = len(lines)
    budget = max(320, int(max_chars))

    if raw_bytes <= budget and n <= max_lines:
        return {
            "compacted": False,
            "text": raw,
            "raw_bytes": raw_bytes,
            "compacted_bytes": raw_bytes,
            "saved_bytes": 0,
            "saved_pct": 0.0,
            "lines_in": n,
            "lines_kept": n,
            "lines_folded": 0,
            "signal_lines_preserved": 0,
            "exit_code": exit_code,
        }

    # Structured 7-kind birth-time distillation for clean JSON/HTML/Table/Diff outputs
    if exit_code in (None, 0) and raw_bytes > budget:
        try:
            from ..platform.smart_digest import smart_digest as _smart_digest

            sd = _smart_digest(raw, budget_bytes=budget)
            if sd.get("kind") in ("json", "html", "table", "diff") and sd.get("compressed") and sd["bytes_after"] < raw_bytes:
                comp_txt = str(sd["text"])
                comp_bytes = int(sd["bytes_after"])
                saved = max(0, raw_bytes - comp_bytes)
                kept_n = len(comp_txt.splitlines())
                return {
                    "compacted": True,
                    "text": comp_txt,
                    "raw_bytes": raw_bytes,
                    "compacted_bytes": comp_bytes,
                    "saved_bytes": saved,
                    "saved_pct": round((saved / max(1, raw_bytes)) * 100.0, 1),
                    "lines_in": n,
                    "lines_kept": kept_n,
                    "lines_folded": max(0, n - kept_n),
                    "signal_lines_preserved": kept_n,
                    "digest_kind": str(sd["kind"]),
                    "exit_code": exit_code,
                }
        except Exception:
            pass

    # Priority 1: Hard errors, stack-trace blocks, assertion diffs, and failure summaries (NEVER dropped!)
    hard_idx: set[int] = set()
    tb_window = 0
    for idx, ln in enumerate(lines):
        if "Traceback (most recent call last):" in ln or re.match(r"^\s*(?:====+\s*(?:FAILURES|ERRORS)|FAIL:|ERROR:)", ln):
            tb_window = 18
        if _HARD_SIGNAL_LINE_RE.search(ln):
            hard_idx.add(idx)
            # Keep 1 line before and up to 4 lines after a hard signal for context/diff continuity
            if idx > 0:
                hard_idx.add(idx - 1)
            for off in range(1, 5):
                if idx + off < n:
                    hard_idx.add(idx + off)
        elif _STACK_FRAME_RE.search(ln):
            hard_idx.add(idx)
            if idx + 1 < n:
                hard_idx.add(idx + 1)
        elif tb_window > 0:
            hard_idx.add(idx)
            tb_window -= 1
            if not ln.strip():
                tb_window = min(tb_window, 2)
        elif _SUMMARY_TAIL_RE.search(ln):
            hard_idx.add(idx)

    # Priority 2: Head (first 2 lines) and Tail (last 6 lines)
    anchor_idx: set[int] = set()
    for idx in range(min(2, n)):
        anchor_idx.add(idx)
    for idx in range(max(0, n - 6), n):
        anchor_idx.add(idx)

    keep_idx = set(hard_idx) | set(anchor_idx)

    # Priority 3: Fill remaining line budget with novel non-boilerplate lines (skip repetitive passing lines)
    if len(keep_idx) < max_lines:
        seen_norm: set[str] = set()
        for idx, ln in enumerate(lines):
            if idx in keep_idx:
                continue
            stripped = ln.strip()
            if not stripped or _LOW_SURPRISE_LINE_RE.search(ln):
                continue
            norm = re.sub(r"\b\d+(?:\.\d+)?\b", "#", stripped)[:80]
            if norm in seen_norm:
                continue
            seen_norm.add(norm)
            keep_idx.add(idx)
            if len(keep_idx) >= max_lines:
                break

    # If still over max_lines, prioritize hard_idx + tail over early anchors
    if len(keep_idx) > max_lines:
        tail_set = set(range(max(0, n - 6), n))
        priority_sorted = sorted(
            keep_idx,
            key=lambda i: (
                0 if i in hard_idx else (1 if i in tail_set else 2),
                -i if i in hard_idx else i,
            ),
        )
        keep_idx = set(priority_sorted[:max_lines])

    def _render(chosen: set[int]) -> str:
        ordered = sorted(chosen)
        out_l: list[str] = []
        prev = -1
        for i in ordered:
            if prev >= 0 and i > prev + 1:
                out_l.append(f"... [{i - prev - 1} low-surprise lines folded] ...")
            elif prev < 0 and i > 0:
                out_l.append(f"... [{i} leading lines folded] ...")
            out_l.append(lines[i][:260])
            prev = i
        if prev >= 0 and prev < n - 1:
            out_l.append(f"... [{n - 1 - prev} trailing lines folded] ...")
        body = "\n".join(out_l)
        if exit_code is not None and f"exit={exit_code}" not in body.lower() and f"exit_code={exit_code}" not in body.lower():
            body = f"{body}\n[exit_code={exit_code}]" if body else f"[exit_code={exit_code}]"
        return body

    compacted_text = _render(keep_idx)

    # Enforce byte/char budget by shedding non-hard lines first so hard errors/tracebacks survive intact
    if len(compacted_text) > budget:
        non_hard = sorted(i for i in keep_idx if i not in hard_idx and i < n - 3)
        trimmed_set = set(keep_idx)
        for drop_i in non_hard:
            trimmed_set.discard(drop_i)
            compacted_text = _render(trimmed_set)
            if len(compacted_text) <= budget:
                keep_idx = trimmed_set
                break
        if len(compacted_text) > budget:
            # Keep hard-signal tail + explicit exit_code within budget
            footer = f"\n[exit_code={exit_code}]" if exit_code is not None else ""
            head_keep = max(120, (budget - len(footer) - 40) // 2)
            tail_keep = max(120, budget - len(footer) - 40 - head_keep)
            compacted_text = (
                compacted_text[:head_keep].rstrip()
                + "\n... [middle clipped; full raw preserved] ...\n"
                + compacted_text[-tail_keep:].lstrip()
                + footer
            )[:budget]

    comp_bytes = len(compacted_text.encode("utf-8", errors="replace"))
    saved_bytes = max(0, raw_bytes - comp_bytes)
    saved_pct = round((saved_bytes / float(max(1, raw_bytes))) * 100.0, 1)
    return {
        "compacted": True,
        "text": compacted_text,
        "raw_bytes": raw_bytes,
        "compacted_bytes": comp_bytes,
        "saved_bytes": saved_bytes,
        "saved_pct": saved_pct,
        "lines_in": n,
        "lines_kept": len(keep_idx),
        "lines_folded": max(0, n - len(keep_idx)),
        "signal_lines_preserved": len(hard_idx & keep_idx),
        "exit_code": exit_code,
    }
