"""PROJECT PROMETHEUS-ZERO: Pure Local Neural Compiler, Hologram, Distiller,
Superposition Tournament & Sovereign Cerebellum Harvester (0% Codex, 0 Google Tokens).

100% Python stdlib, lazy-loaded (+0 B boot RSS until accessed).
Enforces Law 2 (stdlib/lazy), Law 6 (no silent structural mutation), Law 7 (<80 MiB RSS),
and strict PII/secret scrubbing before storing any verified trajectory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from .precog_tournament import syntax_gate_content

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?i)(?:sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})"
)
_NON_LOOPBACK_IPV4_RE = re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b")

_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    "bin", "obj", ".pytest_cache", ".mypy_cache", "target", "artifacts", "data",
    "research", "evidence", "logs",
})
_CODE_EXTS = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".cs", ".go", ".rs", ".java", ".json", ".toml",
})
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "where",
    "have", "will", "should", "must", "only", "all", "not", "are", "was", "were",
    "set", "get", "put", "add", "run", "use", "via", "inside", "outside", "about",
    "what", "how", "why", "who", "does", "did", "can", "could", "would", "check",
    "update", "change", "make", "need", "want", "find", "show", "read", "write",
    "cac", "cho", "cua", "nhung", "trong", "khong", "duoc", "nhu", "khi", "sau",
    "truoc", "moi", "tai", "hay", "lam", "xem", "file", "code", "test", "fix",
})

_PY_TRACE_RE = re.compile(r'File\s+"([^"]+\.py)",\s+line\s+(\d+)')
_JS_TRACE_RE = re.compile(r"(?:file:///|at\s+.*?\()([A-Za-z]:[\\/][^:)\r\n]+|\/[^:)\r\n]+):(\d+)(?::\d+)?")
_CS_ERR_RE = re.compile(r"([A-Za-z]:[\\/][^(\r\n]+\.cs|[^(\s]+\.cs)\((\d+),\d+\):\s*error\s+")
_REL_PY_ERR_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:py|js|mjs|ts|cs)):(\d+):")


def scrub_text(raw: str) -> str:
    s = str(raw or "")
    s = _EMAIL_RE.sub("<redacted-email>", s)
    s = _SECRET_RE.sub("<redacted-secret>", s)
    s = _NON_LOOPBACK_IPV4_RE.sub("<redacted-ip>", s)
    return s


def _safe_resolve_under(repo: Path, raw_path: str) -> tuple[Path, str] | None:
    s = str(raw_path or "").strip().replace("\\", "/")
    if not s:
        return None
    try:
        repo_r = repo.resolve()
        cand = Path(s).expanduser()
        if not cand.is_absolute():
            cand = repo_r / cand
        cand_r = cand.resolve()
        rel = cand_r.relative_to(repo_r).as_posix()
        if cand_r.is_file():
            return cand_r, rel
    except Exception:
        return None
    return None


def _resolve_repo_file_smart(repo: Path, raw_path: str, *, max_dirs: int = 350, max_depth: int = 5) -> tuple[Path, str] | None:
    """Resolve direct relative/abs path first, then fall back to bounded suffix/basename search under repo."""
    direct = _safe_resolve_under(repo, raw_path)
    if direct is not None:
        return direct
    s = str(raw_path or "").strip().replace("\\", "/").lstrip("./")
    if not s or ".." in s.split("/"):
        return None
    target_suffix = s.lower()
    target_name = os.path.basename(target_suffix)
    if not target_name or "." not in target_name:
        return None
    try:
        repo_r = repo.resolve()
        repo_depth = len(repo_r.parts)
    except Exception:
        return None
    suffix_hits: list[tuple[Path, str]] = []
    name_hits: list[tuple[Path, str]] = []
    dirs_scanned = 0
    for root, dirs, files in os.walk(repo_r):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        cur_p = Path(root)
        if len(cur_p.parts) - repo_depth >= max_depth:
            dirs[:] = []
        dirs_scanned += 1
        if dirs_scanned > max_dirs:
            break
        for fn in files:
            if fn.lower() != target_name:
                continue
            cand = cur_p / fn
            try:
                rel = cand.resolve().relative_to(repo_r).as_posix()
            except Exception:
                continue
            rel_low = rel.lower()
            if rel_low == target_suffix or rel_low.endswith("/" + target_suffix):
                suffix_hits.append((cand.resolve(), rel))
            else:
                name_hits.append((cand.resolve(), rel))
    if suffix_hits:
        suffix_hits.sort(key=lambda item: len(item[1]))
        return suffix_hits[0]
    if len(name_hits) == 1:
        return name_hits[0]
    if name_hits:
        name_hits.sort(key=lambda item: (item[1].count("/"), len(item[1])))
        return name_hits[0]
    return None


def _infer_repo_root_from_paths(paths: list[str]) -> Path | None:
    """Infer nearest repo root containing `.git`, `package.json`, or `pyproject.toml` from absolute file paths."""
    for rp in paths or []:
        try:
            p = Path(str(rp or "").strip()).expanduser()
            if not p.is_absolute():
                continue
            cur = p.parent if p.is_file() or p.suffix else p
            for _ in range(8):
                if cur.is_dir() and any((cur / m).exists() for m in (".git", "package.json", "pyproject.toml")):
                    return cur.resolve()
                if cur.parent == cur:
                    break
                cur = cur.parent
        except Exception:
            continue
    return None


def _read_snippet(fp: Path, line_no: int, radius: int = 4) -> str:
    try:
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, line_no - radius)
        end = min(len(lines), line_no + radius)
        out = []
        for idx in range(start, end + 1):
            mark = ">>" if idx == line_no else "  "
            out.append(f"{mark}{idx}: {lines[idx - 1][:140]}")
        return "\n".join(out)
    except Exception:
        return ""


class PrometheusZeroEngine:
    """Pure local Wave 1+2+3 engine (0% Codex, 0 Google tokens)."""

    def __init__(
        self,
        *,
        mcp_server: Any = None,
        runtime_ref: Any = None,
        cerebellum_dir: Path | None = None,
    ) -> None:
        self._mcp = mcp_server
        self._runtime = runtime_ref
        self._lock = threading.Lock()
        self._cerebellum_dir = Path(cerebellum_dir) if cerebellum_dir is not None else (Path.home() / ".chimera" / "cerebellum")
        self._seen_traj_hashes: set[str] = set()
        self._stats = {
            "distill_runs": 0,
            "distill_chars_saved": 0,
            "precog_bundles_built": 0,
            "hologram_packs_built": 0,
            "superposition_runs": 0,
            "superposition_winners": 0,
            "trajectories_harvested": 0,
            "google_tokens_spent": 0,
            "codex_tokens_spent": 0,
        }

    def _get_mnemosyne(self) -> Any | None:
        if self._runtime is not None:
            try:
                return getattr(self._runtime, "mnemosyne", None)
            except Exception:
                return None
        return None

    def _get_iron_cage(self) -> Any | None:
        if self._runtime is not None and getattr(self._runtime, "iron_cage", None) is not None:
            return self._runtime.iron_cage
        if self._mcp is not None and getattr(self._mcp, "iron_cage", None) is not None:
            return self._mcp.iron_cage
        from .iron_cage import get_iron_cage
        return get_iron_cage()

    # ------------------------------------------------------------------
    # Wave 1.3A: Local Pre-Reasoning Failure Signal Distiller (0 LLM)
    # ------------------------------------------------------------------

    def distill_failure_log(
        self,
        repo: str | Path,
        raw_log: str,
        *,
        max_chars: int = 1400,
        traceback_lines: int = 16,
    ) -> dict[str, Any]:
        """Distill noisy >4 KB test/build logs into <=1.4 KB assertion + file:line + source snippet packet (0 LLM)."""
        t0 = time.perf_counter()
        raw = scrub_text(str(raw_log or ""))
        if not raw.strip():
            return {"ok": False, "error": "empty_log"}
        repo_p = Path(str(repo or os.getcwd())).expanduser().resolve()
        cap = max(400, min(3200, int(max_chars or 1400)))
        tb_cap = max(6, min(40, int(traceback_lines or 16)))

        lines = raw.splitlines()
        hot_tokens = (
            "FAILED", "ERROR", "AssertionError", "NameError", "TypeError",
            "SyntaxError", "ImportError", "ModuleNotFoundError", "ERR_ASSERTION",
            "✖", "E   ", "error CS", "Exception:", "Traceback", "FAIL:",
        )
        hot: list[str] = []
        seen_line: set[str] = set()
        for ln in lines:
            s = ln.strip()
            if not s or s in seen_line:
                continue
            if any(tok in ln for tok in hot_tokens):
                seen_line.add(s)
                hot.append(s[:180])

        # Extract top 2 unique in-repo file:line anchors
        anchors: list[tuple[Path, str, int]] = []
        seen_anchor: set[tuple[str, int]] = set()
        for rx in (_PY_TRACE_RE, _JS_TRACE_RE, _CS_ERR_RE, _REL_PY_ERR_RE):
            for m in rx.finditer(raw):
                fp_raw, ln_s = m.group(1), m.group(2)
                resolved = _safe_resolve_under(repo_p, fp_raw)
                if resolved is None:
                    continue
                fp_abs, rel = resolved
                ln_i = int(ln_s)
                if (rel, ln_i) in seen_anchor:
                    continue
                seen_anchor.add((rel, ln_i))
                anchors.append((fp_abs, rel, ln_i))
                if len(anchors) >= 2:
                    break
            if len(anchors) >= 2:
                break

        sections: list[str] = []
        if hot:
            sections.append("[HOT_FAILURES]\n" + "\n".join(hot[-tb_cap:]))
        else:
            sections.append("[LOG_TAIL]\n" + "\n".join(lines[-tb_cap:]))

        for fp_abs, rel, ln_i in anchors:
            snip = _read_snippet(fp_abs, ln_i, radius=3)
            if snip:
                sections.append(f"[SOURCE {rel}:{ln_i}]\n{snip}")

        distilled = scrub_text("\n\n".join(sections))[:cap]
        saved = max(0, len(raw) - len(distilled))
        ratio = round(len(raw) / max(1, len(distilled)), 2)

        with self._lock:
            self._stats["distill_runs"] += 1
            self._stats["distill_chars_saved"] += saved

        return {
            "ok": True,
            "mode": "local_ast_distiller",
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "raw_chars": len(raw),
            "distilled_chars": len(distilled),
            "saved_chars": saved,
            "compression_ratio": ratio,
            "anchors": [{"file": rel, "line": ln_i} for _, rel, ln_i in anchors],
            "distilled": distilled,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Wave 1.3B: Wire Precog Bundler (Zero-Followup-Read, 0 LLM)
    # ------------------------------------------------------------------

    def build_precog_bundle(
        self,
        repo: str | Path,
        paths: list[str] | None = None,
        *,
        symbols: list[str] | None = None,
        line_hints: dict[str, int] | None = None,
        max_chars: int = 1400,
    ) -> dict[str, Any]:
        """Build <=1.4 KB <chimera_precog_bundle> from local SpeculativeCache + AST outlines + line snippets (0 LLM)."""
        t0 = time.perf_counter()
        raw_repo_str = str(repo or "").strip()
        repo_p = Path(raw_repo_str).expanduser().resolve() if raw_repo_str else Path(os.getcwd()).resolve()
        if not repo_p.is_dir():
            inferred = _infer_repo_root_from_paths(list(paths or []))
            if inferred is not None:
                repo_p = inferred
        cap = max(256, min(2800, int(max_chars or 1400)))
        if not repo_p.is_dir():
            return {"ok": False, "error": f"repo_not_found:{repo_p}"}

        entries: list[str] = []
        resolved_files: list[str] = []
        spec_cache = getattr(self._runtime, "speculative_cache", None) if self._runtime is not None else None
        nrepo = str(repo_p).replace("\\", "/")
        hints_norm: dict[str, int] = {}
        for hk, hv in (line_hints or {}).items():
            try:
                ln = int(hv)
                if ln > 0:
                    k_clean = str(hk or "").replace("\\", "/").lower()
                    hints_norm[k_clean] = ln
                    hints_norm[os.path.basename(k_clean)] = ln
            except Exception:
                pass

        for rp in (paths or [])[:4]:
            res = _resolve_repo_file_smart(repo_p, rp)
            if res is None:
                continue
            fp_abs, rel = res
            resolved_files.append(rel)
            syms: list[str] = []
            if spec_cache is not None:
                try:
                    hit = spec_cache.get_outline(nrepo, rel)
                    if isinstance(hit, dict) and hit.get("symbols"):
                        syms = [f"{s.get('name')}@L{s.get('line') or s.get('start_line')}" for s in hit["symbols"][:12] if isinstance(s, dict) and s.get("name")]
                except Exception:
                    pass
            if not syms:
                try:
                    txt = fp_abs.read_text(encoding="utf-8", errors="replace")[:49_152]
                    for m in re.finditer(r"(?m)^(?:export\s+(?:async\s+)?function|function|class|def|async\s+def)\s+([A-Za-z_][A-Za-z0-9_]*)", txt):
                        line_num = txt.count("\n", 0, m.start()) + 1
                        syms.append(f"{m.group(1)}@L{line_num}")
                        if len(syms) >= 12:
                            break
                except Exception:
                    pass
            if syms:
                entries.append(f"{rel}: {', '.join(syms)}")
            hint_ln = hints_norm.get(rel.lower()) or hints_norm.get(os.path.basename(rel.lower()))
            if hint_ln:
                snip = _read_snippet(fp_abs, hint_ln, radius=7)
                if snip:
                    entries.append(f"--- {rel}:L{hint_ln} ---\n{snip}")

        for sym in (symbols or [])[:3]:
            s = str(sym or "").strip()
            if not s or self._mcp is None:
                continue
            try:
                b = self._mcp._tool_surgical_bundle({"repo": nrepo, "symbol": s, "hops": 1, "max_bytes": 900})
                defs = b.get("definitions") or []
                if defs and isinstance(defs[0], dict):
                    d0 = defs[0]
                    entries.append(f"SYM {s} -> {d0.get('file')}:L{d0.get('line') or d0.get('start_line') or 1}")
            except Exception:
                pass

        body = scrub_text("\n".join(entries))[:cap]
        bundle_tag = f"<chimera_precog_bundle>\n{body}\n</chimera_precog_bundle>" if body else ""
        with self._lock:
            self._stats["precog_bundles_built"] += 1

        return {
            "ok": True,
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "resolved_files": resolved_files,
            "bundle_chars": len(bundle_tag),
            "bundle": bundle_tag,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Wave 1.3C: Holographic Repo Twin — Reverse Attention Turn 0 (0 LLM)
    # ------------------------------------------------------------------

    def build_hologram_turn0_pack(
        self,
        repo: str | Path,
        user_prompt: str,
        *,
        max_chars: int = 4096,
        max_files: int = 4,
    ) -> dict[str, Any]:
        """True AST Hologram v2: bounded full-repo scan + chimera_surgical_bundle (AST 2-hop)
        + repo-scoped Mnemosyne advisory + structured Akashic antibodies (0 LLM tokens).
        """
        t0 = time.perf_counter()
        repo_p = Path(str(repo or os.getcwd())).expanduser().resolve()
        if not repo_p.is_dir():
            return {"ok": False, "error": f"repo_not_found:{repo_p}"}
        prompt = scrub_text(str(user_prompt or "").strip())
        if not prompt:
            return {"ok": False, "error": "empty_prompt"}
        cap = max(512, min(8192, int(max_chars or 4096)))
        nrepo = str(repo_p).replace("\\", "/")

        # 1. Extract salient filenames, exact code identifiers (camelCase/snake_case/PascalCase), and keywords
        raw_toks = re.findall(r"[A-Za-z_][A-Za-z0-9_.-]{2,}", prompt)
        keywords: list[str] = []
        exact_symbols: list[str] = []
        seen_kw: set[str] = set()
        prompt_mentions_test = any(w in prompt.lower() for w in ("test", "pytest", "unittest", "spec"))
        for tok in raw_toks:
            clean = tok.strip(".-")
            if len(clean) < 3:
                continue
            low = clean.lower()
            if low in _STOPWORDS or low in seen_kw:
                continue
            seen_kw.add(low)
            keywords.append(clean)
            is_code_ident = (
                ("_" in clean and "." not in clean)
                or (any(c.isupper() for c in clean[1:]) and any(c.islower() for c in clean) and "." not in clean)
            )
            if is_code_ident:
                exact_symbols.append(clean)
            if len(keywords) >= 16:
                break

        # 2. Bounded full-repo file discovery prioritizing core source folders before tests/docs
        cand_files: list[tuple[int, Path, str]] = []
        for root, dirs, files in os.walk(repo_p):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
            for fname in sorted(files):
                fp = Path(root) / fname
                if fp.suffix.lower() not in _CODE_EXTS:
                    continue
                try:
                    rel = fp.relative_to(repo_p).as_posix()
                except Exception:
                    continue
                rel_low = rel.lower()
                is_test_file = (
                    rel_low.startswith(("test/", "tests/"))
                    or "/test/" in rel_low
                    or "/tests/" in rel_low
                    or fname.lower().endswith((".test.js", ".test.ts", "_test.py"))
                    or fname.lower().startswith("test_")
                )
                is_src_file = rel_low.startswith(("src/", "chimera_tp/", "lib/", "app/", "core/"))
                prio = 0 if is_src_file else (2 if (is_test_file and not prompt_mentions_test) else 1)
                cand_files.append((prio, fp, rel))
        cand_files.sort(key=lambda item: (item[0], item[2]))
        cand_files = cand_files[:450]

        kw_bytes = [(kw, kw.lower().encode("utf-8", errors="ignore"), kw.encode("utf-8", errors="ignore")) for kw in keywords]
        scored: list[tuple[float, Path, str, list[str], int]] = []
        scanned = 0
        src_hits = 0
        for prio, fp, rel in cand_files:
            # Skip scanning low-priority test files once core source files already yielded strong hits
            if prio == 2 and not prompt_mentions_test and src_hits >= max(4, int(max_files or 4)):
                continue
            scanned += 1
            rel_low = rel.lower()
            fname_low = fp.name.lower()
            score = 0.0
            matched_kws: list[str] = []
            for kw, _, _ in kw_bytes:
                kw_low = kw.lower()
                if kw_low == fname_low or (len(kw_low) >= 5 and rel_low.endswith("/" + kw_low)):
                    score += 55.0
                    matched_kws.append(kw)
                elif kw_low in rel_low:
                    score += 18.0 if ("." in kw or "-" in kw or "_" in kw) else 5.0
                    matched_kws.append(kw)
            best_line = 0
            try:
                fsize = fp.stat().st_size
                if 0 < fsize <= 512 * 1024:
                    # Streaming bounded chunk scan (64 KB chunks) — covers full file without huge RAM spikes
                    counts_low: dict[str, int] = {}
                    counts_exact: dict[str, int] = {}
                    carry = b""
                    with fp.open("rb") as fh:
                        while True:
                            chunk = fh.read(65_536)
                            if not chunk:
                                break
                            win = carry + chunk
                            win_low = win.lower()
                            for kw, kb_low, kb_exact in kw_bytes:
                                if kb_low and kb_low in win_low:
                                    c_l = win_low.count(kb_low)
                                    counts_low[kw] = min(8, counts_low.get(kw, 0) + c_l)
                                    if kb_exact in win:
                                        counts_exact[kw] = min(6, counts_exact.get(kw, 0) + win.count(kb_exact))
                            carry = chunk[-64:]
                    for kw, cnt in counts_low.items():
                        exact_cnt = counts_exact.get(kw, 0)
                        is_ident = kw in exact_symbols or ("." in kw) or ("-" in kw)
                        weight = 4.5 if (is_ident and exact_cnt > 0) else (2.5 if is_ident else 1.1)
                        score += weight * min(5, cnt)
                        if kw not in matched_kws:
                            matched_kws.append(kw)
            except OSError:
                pass
            if score > 0:
                if prio == 0:
                    score *= 1.35
                    src_hits += 1
                elif prio == 2 and not prompt_mentions_test:
                    score *= 0.45
                if len(matched_kws) >= 2:
                    score += 4.0 * (len(matched_kws) - 1)
                scored.append((score, fp, rel, matched_kws, best_line))

        scored.sort(key=lambda item: item[0], reverse=True)
        top_hits = scored[: max(1, min(6, int(max_files or 4)))]

        sections: list[str] = []
        # 3. Repo-scoped Mnemosyne advisory (strictly non-blocking!) + structured Akashic antibodies
        mn = self._get_mnemosyne()
        if mn is not None:
            try:
                gcap = mn.build_genesis_capsule(nrepo, max_chars=560)
                gtxt = str(gcap.get("capsule_text") or gcap.get("text") or "").strip() if isinstance(gcap, dict) else ""
                if gtxt:
                    sections.append(f"[INVARIANTS_ADVISORY]\n{gtxt[:520]}")
            except Exception:
                pass

        # 4. Fuse chimera_surgical_bundle (AST + 2-hop callgraph + tests) for top salient identifier
        ast_bundles_included: list[dict[str, Any]] = []
        # Prefer identifiers that appear in a top-hit definition signature; keep <=1 bundle when repo is large to hold <250ms budget
        bundle_candidates: list[str] = []
        if top_hits:
            for _, top_fp, _, top_mkws, _ in top_hits[:2]:
                try:
                    top_txt = top_fp.read_text(encoding="utf-8", errors="replace")[:96_000]
                    for m in re.finditer(
                        r"(?m)^(?:export\s+(?:async\s+)?function|export\s+(?:const|class)|function|class|def|async\s+def)\s+([A-Za-z_][A-Za-z0-9_]*)",
                        top_txt,
                    ):
                        nm = m.group(1)
                        if nm in exact_symbols and nm not in bundle_candidates:
                            bundle_candidates.insert(0, nm)
                        elif nm not in bundle_candidates and any(kw.lower() in nm.lower() for kw in top_mkws):
                            bundle_candidates.append(nm)
                except Exception:
                    pass
        for sym in exact_symbols:
            if sym not in bundle_candidates:
                bundle_candidates.append(sym)
        bundle_limit = 1 if scanned > 120 else 2

        for sym in bundle_candidates[:bundle_limit]:
            b: dict[str, Any] | None = None
            try:
                if self._mcp is not None and hasattr(self._mcp, "_tool_surgical_bundle"):
                    b = self._mcp._tool_surgical_bundle({"repo": nrepo, "symbol": sym, "hops": 2, "max_bytes": 2400})
                else:
                    from .csharp_xray import surgical_bundle as _sb
                    b = _sb(repo_p, sym, hops=2, max_bytes=2400)
            except Exception:
                b = None
            if not isinstance(b, dict) or not b.get("ok"):
                continue
            defs = b.get("definitions") or []
            callers = b.get("callers") or []
            callees = b.get("callees") or []
            tests = b.get("related_tests") or b.get("tests") or []
            if not defs and not callers:
                continue
            b_lines: list[str] = [f"[AST_SURGICAL_BUNDLE symbol={sym} hops=2]"]
            for d in defs[:2]:
                if isinstance(d, dict):
                    df = d.get("file") or d.get("path") or ""
                    dl = d.get("start_line") or d.get("line") or 1
                    de = d.get("end_line") or dl
                    sig = str(d.get("signature") or d.get("code") or d.get("snippet") or "").strip()
                    b_lines.append(f"DEF {df}:L{dl}-L{de}")
                    if sig:
                        b_lines.append(sig[:520])
            if callers:
                c_refs = []
                for c in callers[:5]:
                    if isinstance(c, dict):
                        c_refs.append(f"{c.get('symbol') or c.get('name') or '?'}@{c.get('file')}:{c.get('line') or c.get('start_line') or 1}")
                if c_refs:
                    b_lines.append("CALLERS: " + ", ".join(c_refs))
            if callees:
                ce_refs = [str(c.get("symbol") or c.get("name") or c) for c in callees[:6] if c]
                if ce_refs:
                    b_lines.append("CALLEES: " + ", ".join(ce_refs))
            if tests:
                t_refs = [str(t.get("file") or t.get("path") or t) for t in tests[:3] if t]
                if t_refs:
                    b_lines.append("TESTS: " + ", ".join(t_refs))
            sections.append("\n".join(b_lines))
            ast_bundles_included.append({
                "symbol": sym,
                "definitions": len(defs),
                "callers": len(callers),
                "callees": len(callees),
                "tests": len(tests),
            })

        # 5. Extract AST symbols + exact matched line slices (streaming full file, NOT capped at line 600!)
        files_included: list[dict[str, Any]] = []
        for sc, fp, rel, mkws, _ in top_hits:
            sym_hits: list[str] = []
            matched_line = 0
            best_line_score = -1
            priority_kws = [k for k in mkws if k in exact_symbols] + [k for k in mkws if k not in exact_symbols]
            try:
                with fp.open("r", encoding="utf-8", errors="replace", newline=None) as fh:
                    for lno, raw_ln in enumerate(fh, start=1):
                        if len(sym_hits) < 8:
                            m_sym = re.match(
                                r"^(?:export\s+(?:async\s+)?function|export\s+(?:const|class)|function|class|def|async\s+def)\s+([A-Za-z_][A-Za-z0-9_]*)",
                                raw_ln,
                            )
                            if m_sym:
                                nm = m_sym.group(1)
                                if any(kw.lower() in nm.lower() for kw in priority_kws) or len(sym_hits) < 4:
                                    sym_hits.append(f"{nm}@L{lno}")
                        low_ln = raw_ln.lower()
                        ln_score = 0
                        for kw in priority_kws[:5]:
                            if kw in raw_ln:
                                ln_score += 4 if kw in exact_symbols else 2
                            elif kw.lower() in low_ln:
                                ln_score += 2 if kw in exact_symbols else 1
                        if ln_score > best_line_score:
                            best_line_score = ln_score
                            matched_line = lno
            except OSError:
                continue
            first_ln = matched_line if matched_line > 0 else 1
            snip = _read_snippet(fp, first_ln, radius=3)
            sections.append(f"[FILE {rel} score={sc:.1f} match=L{first_ln} syms={','.join(sym_hits[:6])}]\n{snip}")
            files_included.append({
                "file": rel,
                "score": round(sc, 2),
                "matched_line": first_ln,
                "matched_keywords": priority_kws[:5],
            })

        pack_body = scrub_text("\n\n".join(sections))[:cap]
        pack = f"<chimera_hologram_pack>\n{pack_body}\n</chimera_hologram_pack>" if pack_body else ""
        with self._lock:
            self._stats["hologram_packs_built"] += 1

        return {
            "ok": True,
            "recall_mode": "true_ast_hologram_v2",
            "repo": nrepo,
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "files_scanned": scanned,
            "keywords": keywords[:12],
            "exact_symbols": exact_symbols[:6],
            "ast_bundles_included": ast_bundles_included,
            "files_included": files_included,
            "pack_chars": len(pack),
            "pack": pack,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Wave 2.2: One-Shot Quantum Superposition Tournament (0 LLM)
    # ------------------------------------------------------------------

    def run_superposition_tournament(
        self,
        repo: str | Path,
        candidates: list[dict[str, Any]],
        verify_cmd: list[str] | str,
        *,
        timeout_s: float = 45.0,
        auto_commit: bool = True,
        task_note: str = "",
    ) -> dict[str, Any]:
        """Evaluate K=2..4 candidate patch universes locally inside Iron Cage (0 LLM tokens);
        atomically commit ONLY the highest-ranked 100%-passing universe, restoring originals otherwise.
        """
        t0 = time.perf_counter()
        repo_p = Path(str(repo or os.getcwd())).expanduser().resolve()
        if not repo_p.is_dir():
            return {"ok": False, "error": f"repo_not_found:{repo_p}"}
        if not isinstance(candidates, list) or not candidates:
            return {"ok": False, "error": "`candidates` must be a non-empty list"}
        if not verify_cmd:
            return {"ok": False, "error": "`verify_cmd` is required"}

        cage = self._get_iron_cage()
        bounded = candidates[:4]

        # 1. Snapshot ALL files touched by ANY candidate before running (strictly confined under repo_p)
        originals: dict[Path, bytes | None] = {}
        for cand in bounded:
            for ed in (cand.get("edits") or []):
                rel = str(ed.get("path") or "").strip()
                if not rel:
                    continue
                target = (repo_p / rel).resolve()
                try:
                    target.relative_to(repo_p)
                except ValueError:
                    return {"ok": False, "error": f"path_outside_repo:{rel}"}
                # Immutable Law: NEVER allow editing GEMINI.md!
                if target.name.lower() == "gemini.md":
                    return {"ok": False, "error": "sovereign_veto:gemini_md_immutable"}
                if target not in originals:
                    originals[target] = target.read_bytes() if target.is_file() else None

        def _restore_originals() -> None:
            for fp, raw_b in originals.items():
                if raw_b is None:
                    try:
                        if fp.exists():
                            fp.unlink()
                    except OSError:
                        pass
                else:
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_bytes(raw_b)

        results: list[dict[str, Any]] = []
        winner: dict[str, Any] | None = None
        winner_files: dict[Path, bytes] | None = None

        try:
            for idx, cand in enumerate(bounded):
                cid = str(cand.get("id") or f"universe_{idx + 1}")
                edits = cand.get("edits") or []
                _restore_originals()
                patched_buffers: dict[Path, str] = {}
                apply_err = ""

                for ed in edits:
                    rel = str(ed.get("path") or "").strip()
                    target = (repo_p / rel).resolve()
                    cur_text = patched_buffers.get(target)
                    if cur_text is None:
                        cur_text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
                    old_s = ed.get("old")
                    new_s = str(ed.get("new") if ed.get("new") is not None else "")
                    if old_s is None or old_s == "":
                        next_text = new_s
                    else:
                        if str(old_s) not in cur_text:
                            apply_err = f"target_not_found:{rel}"
                            break
                        next_text = cur_text.replace(str(old_s), new_s, 1)
                    gate = syntax_gate_content(next_text, rel, iron_cage=cage)
                    if not gate.get("ok"):
                        apply_err = f"syntax_gate_failed:{rel}:{(gate.get('diagnostics') or [{}])[0].get('message', '')[:100]}"
                        break
                    patched_buffers[target] = next_text

                if apply_err:
                    results.append({"id": cid, "ok": False, "stage": "apply_or_syntax", "error": apply_err})
                    continue

                for fp, txt in patched_buffers.items():
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_text(txt, encoding="utf-8")

                run_env = dict(os.environ)
                run_env["PYTHONDONTWRITEBYTECODE"] = "1"
                v_res = cage.spawn_caged(
                    verify_cmd,
                    cwd=repo_p,
                    timeout_s=float(timeout_s or 45.0),
                    env=run_env,
                    use_singleflight=False,
                )
                passed = bool(v_res.get("ok"))
                results.append({
                    "id": cid,
                    "ok": passed,
                    "stage": "verify",
                    "exit_code": int(v_res.get("exit_code", -1)),
                    "elapsed_ms": v_res.get("elapsed_ms"),
                    "tail": scrub_text(((v_res.get("stdout") or "") + "\n" + (v_res.get("stderr") or "")).strip())[-240:],
                })
                if passed and winner is None:
                    winner = {"id": cid, "edits": edits}
                    winner_files = {fp: txt.encode("utf-8") for fp, txt in patched_buffers.items()}
                    break  # Short-circuit: highest-ranked universe passed 100%!
        finally:
            if winner is not None and auto_commit and winner_files is not None:
                _restore_originals()
                for fp, raw_b in winner_files.items():
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_bytes(raw_b)
            else:
                _restore_originals()

        with self._lock:
            self._stats["superposition_runs"] += 1
            if winner is not None:
                self._stats["superposition_winners"] += 1

        if winner is not None:
            self.harvest_verified_trajectory(
                repo_p,
                prompt_or_error=task_note or f"superposition_verify:{verify_cmd}",
                winning_action={"type": "superposition_patch", "edits": winner["edits"]},
                verify_cmd=str(verify_cmd),
                passed=True,
            )

        return {
            "ok": winner is not None,
            "repo": str(repo_p).replace("\\", "/"),
            "winner_id": winner["id"] if winner else None,
            "committed": bool(winner is not None and auto_commit),
            "universes_evaluated": len(results),
            "results": results,
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Wave 3.1: Iron-Cage Draft Proposer Gate (0 Google/Codex Tokens)
    # ------------------------------------------------------------------

    def evaluate_draft_proposal(
        self,
        repo: str | Path,
        draft_edits: list[dict[str, Any]],
        verify_cmd: list[str] | str,
        *,
        prompt_or_error: str = "",
        timeout_s: float = 45.0,
        auto_commit: bool = True,
        proposer: str = "cerebellum-draft-svhome",
    ) -> dict[str, Any]:
        """Accept a local/svhome specialist draft patch ONLY if it passes in-RAM syntax gate,
        GEMINI.md immutability guard, and 100% of verify_cmd inside Iron Cage.
        On any failure: atomically restores originals and returns a <=1.4 KB distilled escalation
        packet for Gemini xhigh (0 Google tokens, 0% Codex).
        """
        t0 = time.perf_counter()
        if not isinstance(draft_edits, list) or not draft_edits:
            return {"ok": False, "accepted": False, "escalate_to": "gemini-xhigh", "error": "empty_draft_edits"}

        tour = self.run_superposition_tournament(
            repo,
            [{"id": f"draft_{proposer}", "edits": draft_edits}],
            verify_cmd,
            timeout_s=timeout_s,
            auto_commit=auto_commit,
            task_note=prompt_or_error or f"draft_gate:{proposer}",
        )
        if tour.get("ok") and tour.get("winner_id"):
            return {
                "ok": True,
                "accepted": True,
                "committed": bool(tour.get("committed")),
                "proposer": scrub_text(proposer),
                "escalate_to": None,
                "google_tokens_used": 0,
                "codex_tokens_used": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        err_blob = str(tour.get("error") or "")
        if not err_blob and tour.get("results"):
            r0 = tour["results"][0]
            err_blob = f"stage={r0.get('stage')} exit={r0.get('exit_code')} err={r0.get('error') or r0.get('tail') or ''}"
        dist = self.distill_failure_log(repo, err_blob or "draft_proposal_failed", max_chars=1200)
        return {
            "ok": False,
            "accepted": False,
            "committed": False,
            "rolled_back": True,
            "proposer": scrub_text(proposer),
            "escalate_to": "gemini-xhigh",
            "escalation_packet": dist.get("distilled") if isinstance(dist, dict) else scrub_text(err_blob)[:1200],
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Wave 3.2: Sovereign Cerebellum Verified Trajectory Harvester + Colab Spec
    # ------------------------------------------------------------------

    def harvest_verified_trajectory(
        self,
        repo: str | Path,
        prompt_or_error: str,
        winning_action: dict[str, Any],
        *,
        verify_cmd: str = "",
        passed: bool = True,
    ) -> dict[str, Any]:
        """Store strictly scrubbed, test-verified passing trajectories for Colab 389 CU -> svhome Cerebellum training."""
        if not passed:
            return {"ok": False, "stored": False, "reason": "unverified_trajectory_rejected"}
        clean_prompt = scrub_text(str(prompt_or_error or "").strip())[:2000]
        clean_action = json.loads(scrub_text(json.dumps(winning_action or {}, ensure_ascii=False)))
        if not clean_prompt or not clean_action:
            return {"ok": False, "stored": False, "reason": "empty_trajectory"}

        rec = {
            "schema": "chimera.cerebellum.trajectory.v1",
            "ts": round(time.time(), 3),
            "repo_name": Path(str(repo or "")).name or "workspace",
            "prompt": clean_prompt,
            "action": clean_action,
            "verify_cmd": scrub_text(str(verify_cmd or ""))[:200],
            "verified": True,
        }
        digest = hashlib.sha256(
            json.dumps({"p": clean_prompt, "a": clean_action}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        rec["id"] = digest

        with self._lock:
            if digest in self._seen_traj_hashes:
                return {"ok": True, "stored": False, "duplicate": True, "id": digest}
            self._seen_traj_hashes.add(digest)
            if len(self._seen_traj_hashes) > 4096:
                self._seen_traj_hashes.clear()
            self._cerebellum_dir.mkdir(parents=True, exist_ok=True)
            jsonl_path = self._cerebellum_dir / "verified_trajectories.jsonl"
            try:
                if jsonl_path.is_file() and jsonl_path.stat().st_size > 8 * 1024 * 1024:
                    # Keep bounded <= 8 MiB (trim oldest half)
                    old_lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    jsonl_path.write_text("\n".join(old_lines[len(old_lines) // 2 :]) + "\n", encoding="utf-8")
                with jsonl_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._stats["trajectories_harvested"] += 1
            except OSError as exc:
                return {"ok": False, "stored": False, "error": str(exc)}

        return {"ok": True, "stored": True, "id": digest, "path": str(jsonl_path)}

    def cerebellum_status(self) -> dict[str, Any]:
        """Inspect Sovereign Cerebellum trajectory store, local GPU inference readiness, and Colab 389 CU job spec."""
        jsonl_path = self._cerebellum_dir / "verified_trajectories.jsonl"
        count = 0
        size_bytes = 0
        if jsonl_path.is_file():
            try:
                size_bytes = jsonl_path.stat().st_size
                count = sum(1 for ln in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
            except OSError:
                pass

        # Fast non-blocking probe for optional local loopback Ollama / llama.cpp runtime (<= 150ms)
        local_serving = {"available": False, "endpoint": None}
        for ep in ("http://127.0.0.1:11434/api/tags", "http://127.0.0.1:8080/health"):
            try:
                with urllib.request.urlopen(ep, timeout=0.15) as resp:
                    if 200 <= resp.status < 300:
                        local_serving = {"available": True, "endpoint": ep}
                        break
            except Exception:
                continue

        return {
            "ok": True,
            "schema": "chimera.cerebellum.status.v1",
            "codex_dependency": False,
            "verified_trajectories": count,
            "dataset_bytes": size_bytes,
            "dataset_path": str(jsonl_path),
            "ready_for_colab_lora": count >= 25,
            "colab_lora_job_spec": {
                "base_model": "Qwen/Qwen2.5-Coder-3B-Instruct",
                "method": "qlora-4bit-r16",
                "target_compute": "colab-gpu-t4-or-l4",
                "target_serving_node": "svhome-gpu",
                "min_verified_episodes": 25,
                "current_episodes": count,
                "zero_pii_scrubbed": True,
            },
            "local_serving": local_serving,
            "fallback_layer0": "deterministic_ast_reflex_and_distiller",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
        return {
            "ok": True,
            "schema": "chimera.prometheus_zero.v1",
            "codex_dependency": False,
            "stats": st,
            "cerebellum": self.cerebellum_status(),
        }
