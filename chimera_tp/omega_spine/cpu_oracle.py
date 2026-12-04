"""Deterministic CPU-Oracle Micro-Slice Diagnostic Emitter & SVG-Geometry Visibility Gate.

Born from the 2026-12-04 svhome Google AI Ultra 3-way showdown:
- Sending 17-78 KB full files without measured CPU diagnostics caused >600s thinking spirals.
- Pinpointing +-12-line micro-slices + measured CPU facts reduced surgical repair to 12.3s / 637 output tokens (-99.26%).
- Inspecting static SVG <line> lengths caught collapsed 0-px trusses (floating gussets) in < 2 ms and 0 LLM tokens.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

_STACK_LOC_PATTERNS = (
    # Python traceback: File "/path/to/foo.py", line 123
    re.compile(r'File\s+"([^"\r\n]+)",\s+line\s+(\d+)'),
    # Node ESM / file:///path/to/foo.mjs:123:45 or foo.js:123:45
    re.compile(r'(?:file:///)?([A-Za-z]:[\\/][^\s:()"\']+\.(?:m?js|cjs|ts|tsx|py|cs)|[^\s:()"\']+\.(?:m?js|cjs|ts|tsx|py|cs)):(\d+)(?::\d+)?'),
    # C# MSBuild: Foo.cs(123,45): error CS...
    re.compile(r'([^\s()"\']+\.cs)\((\d+),\d+\):\s*(?:error|warning)'),
)

_LINE_TAG_RE = re.compile(r"<line\b([^>]*)>", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s'\"<>)]+", re.IGNORECASE)


def compact_runtime_shape(sample: Any, *, max_bytes: int = 240) -> str:
    """Serialize a compact deterministic runtime shape snapshot (e.g. first element keys/sample)."""
    if sample is None:
        return ""
    if isinstance(sample, str):
        raw = sample.strip()
    else:
        try:
            raw = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            raw = str(sample).strip()
    raw = " ".join(raw.split())
    if not raw:
        return ""
    encoded = raw.encode("utf-8")
    if len(encoded) <= max_bytes:
        return raw
    trimmed = encoded[: max(32, max_bytes - 3)].decode("utf-8", errors="ignore").rstrip()
    return trimmed + "..."


def parse_failure_locations(
    log_text: str,
    repo: Path,
    *,
    max_hits: int = 3,
) -> list[tuple[str, int]]:
    """Extract unique in-repo (rel_path, line_no) coordinates from stderr/stdout."""
    if not log_text:
        return []
    repo_resolved = repo.resolve()
    hits: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()

    for pat in _STACK_LOC_PATTERNS:
        for m in pat.finditer(log_text):
            raw_path = m.group(1).strip().replace("\\", "/")
            try:
                line_no = max(1, int(m.group(2)))
            except ValueError:
                continue
            cand = Path(raw_path)
            resolved: Path | None = None
            if cand.is_absolute():
                try:
                    resolved = cand.resolve()
                except OSError:
                    continue
            else:
                try:
                    resolved = (repo_resolved / raw_path.lstrip("./")).resolve()
                except OSError:
                    continue
            if resolved is None or not resolved.is_file():
                continue
            try:
                rel = resolved.relative_to(repo_resolved).as_posix()
            except ValueError:
                continue
            key = (rel, line_no)
            if key not in seen:
                seen.add(key)
                hits.append(key)
                if len(hits) >= max_hits:
                    return hits
    return hits


def build_micro_slice_diagnostic(
    repo: Path,
    stderr: str = "",
    stdout: str = "",
    *,
    radius: int = 12,
    max_slices: int = 2,
    max_total_bytes: int = 2400,
) -> dict[str, Any]:
    """Build bounded +-radius line micro-slices around failing lines for surgical patches."""
    combined = f"{stderr or ''}\n{stdout or ''}"
    locs = parse_failure_locations(combined, repo, max_hits=max_slices)
    slices: list[dict[str, Any]] = []
    used_bytes = 0
    for rel, line_no in locs:
        fp = repo / rel
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not lines:
            continue
        target = max(1, min(len(lines), line_no))
        start = max(1, target - max(1, radius))
        end = min(len(lines), target + max(1, radius))
        snippet = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))
        sb = len(snippet.encode("utf-8"))
        if used_bytes + sb > max_total_bytes and slices:
            break
        if sb > max_total_bytes:
            snippet = snippet[: max(120, max_total_bytes - 20)] + "\n...<truncated>"
            sb = len(snippet.encode("utf-8"))
        used_bytes += sb
        slices.append(
            {
                "rel_path": rel,
                "fault_line": target,
                "start_line": start,
                "end_line": end,
                "snippet": snippet,
            }
        )
    return {
        "ok": True,
        "slice_count": len(slices),
        "total_bytes": used_bytes,
        "slices": slices,
    }


def _read_numeric_attr(attrs: str, name: str) -> float | None:
    m = re.search(rf"(?:^|\s){name}\s*=\s*['\"]?(-?\d+(?:\.\d+)?)", attrs, re.IGNORECASE)
    if not m:
        return None
    try:
        v = float(m.group(1))
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def inspect_svg_geometry_contract(
    html_or_svg_path: Path,
    *,
    min_line_length_px: float = 10.0,
    min_visible_lines: int = 0,
) -> dict[str, Any]:
    """Static SVG geometry sanity gate: catches collapsed 0-px lines and forbidden external URLs."""
    try:
        content = html_or_svg_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": f"read_failed:{exc}"}

    ext_urls = [
        u
        for u in _URL_RE.findall(content)
        if not u.lower().startswith(("http://www.w3.org/", "https://www.w3.org/"))
    ]
    total_lines = 0
    zero_length_lines = 0
    visible_lines = 0
    for m in _LINE_TAG_RE.finditer(content):
        attrs = m.group(1)
        x1 = _read_numeric_attr(attrs, "x1")
        y1 = _read_numeric_attr(attrs, "y1")
        x2 = _read_numeric_attr(attrs, "x2")
        y2 = _read_numeric_attr(attrs, "y2")
        if None not in (x1, y1, x2, y2):
            total_lines += 1
            length = math.hypot(x2 - x1, y2 - y1)
            if length < 1e-3:
                zero_length_lines += 1
            if length >= min_line_length_px:
                visible_lines += 1

    has_collapsed = total_lines > 0 and (
        zero_length_lines == total_lines
        or (zero_length_lines >= 3 and (zero_length_lines / total_lines) >= 0.25)
    )
    low = content.lower()
    dynamic_svg_suspected = total_lines == 0 and "<svg" in low and "<script" in low
    ok = (len(ext_urls) == 0) and (not has_collapsed) and (visible_lines >= min_visible_lines)
    return {
        "ok": ok,
        "path": html_or_svg_path.name,
        "external_urls": ext_urls[:8],
        "total_static_lines": total_lines,
        "zero_length_lines": zero_length_lines,
        "visible_lines": visible_lines,
        "has_collapsed_lines": has_collapsed,
        "dynamic_svg_suspected": dynamic_svg_suspected,
    }
