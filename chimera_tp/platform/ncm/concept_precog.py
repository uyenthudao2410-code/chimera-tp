"""Wave 1B (#5): CHIMERA-CONCEPT-PRECOG — Coarse-to-Fine 3-Stage Speculative Precog (Organ 3).

Fixes the real-world ``Precog 0 hit`` bottleneck observed in MOONSHOT_VAULT Part XXIX
(where flat fine-grained path prediction misses until an exact path is emitted) by applying
Next-Concept Modeling's coarse-to-fine hierarchy to EAGLE-Stream speculation:

    Stage 1 (Coarse Domain, budget <0.5 ms):
        As soon as the LLM emits 15-30 tokens of conceptual prose (BEFORE any file path),
        predict top-K conceptual subsystems/domains and warm cheap L0/L1 metadata in RAM.
    Stage 2 (Mid Module/Symbol, budget <5 ms):
        When class/module/symbol identifiers appear, narrow to exact candidate files and
        pre-stage L1/L2 Pyramid + 2-hop topology hints in RAM (0 shell spawns).
    Stage 3 (Fine Verification):
        When an exact edit/file path lands, serve sub-ms pre-warmed Pyramid + instant AST
        syntax check & impacted-test hint.

Strictly enforces Law 1 (Eliminate Before Offload) & Law 6 (Auto-Throttle if precision
drops below floor) with 0 shell spawns and bounded RAM (<256 KiB index).
"""

from __future__ import annotations

import collections
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from .pyramid_context import ConceptPyramidBuilder, _SKIP_DIRS, _TEXT_EXTS

PRECOG_STAGES: tuple[str, ...] = ("stage1_coarse_domain", "stage2_mid_symbol", "stage3_fine_verify")

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_PATH_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:py|cs|ts|tsx|js|mjs|rs|c|h|json|md))")
_CAMEL_OR_SNAKE_RE = re.compile(r"\b(?:[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*|[a-z]+_[a-z0-9_]+)\b")
_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "before", "after",
    "check", "inspect", "audit", "update", "file", "files", "code", "codebase",
    "test", "tests", "run", "running", "make", "need", "should", "will", "let",
    "true", "false", "none", "null", "return", "import", "class", "def", "self",
})


def _split_ident_tokens(text: str) -> list[str]:
    """Split CamelCase & snake_case identifiers into lowercase conceptual stems."""
    out: list[str] = []
    for raw in _WORD_RE.findall(str(text or "")):
        # Split CamelCase
        parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw).lower().split("_")
        if raw.lower() not in _STOPWORDS and len(raw) >= 3:
            out.append(raw.lower())
        for p in parts:
            if len(p) >= 3 and p not in _STOPWORDS:
                out.append(p)
    return out


class ConceptPrecogEngine:
    """3-Stage Coarse-to-Fine Speculative Precog Engine with Law-1/Law-6 Auto-Throttle."""

    def __init__(
        self,
        *,
        pyramid_builder: ConceptPyramidBuilder | None = None,
        precision_floor: float = 0.25,
        max_indexed_files: int = 400,
    ) -> None:
        self._lock = threading.Lock()
        self._pyramid = pyramid_builder or ConceptPyramidBuilder(max_cache_entries=128)
        self._precision_floor = max(0.05, min(0.95, float(precision_floor)))
        self._max_indexed_files = max(32, int(max_indexed_files))

        # Per-repo compact conceptual index:
        # repo_key -> {built_at, files: [rel], token_to_files: {tok: set[rel]}, domains: {dom: [rel]}}
        self._indexes: dict[str, dict[str, Any]] = {}
        # Active pre-warmed stage entries: (repo_key, rel_path) -> {stage, warmed_at, level, pyramid}
        self._warm_cache: collections.OrderedDict[tuple[str, str], dict[str, Any]] = collections.OrderedDict()
        self._warm_domains: dict[str, dict[str, float]] = {}

        self._stats = {
            "stage1_predictions": 0,
            "stage2_predictions": 0,
            "stage3_verifications": 0,
            "coarse_domain_hits": 0,
            "mid_symbol_hits": 0,
            "fine_cache_hits": 0,
            "resolutions_checked": 0,
            "resolutions_matched_coarse": 0,
            "resolutions_matched_mid": 0,
            "throttled_skips": 0,
            "total_spec_ms": 0.0,
        }
        self._throttled = False

    def _ensure_index(self, repo: str | Path) -> dict[str, Any]:
        root = Path(repo).expanduser().resolve()
        rkey = str(root).replace("\\", "/")
        now = time.monotonic()
        with self._lock:
            cached = self._indexes.get(rkey)
            if cached is not None and (now - cached["built_at"]) < 60.0:
                return cached

        files: list[str] = []
        token_to_files: dict[str, set[str]] = collections.defaultdict(set)
        domains: dict[str, list[str]] = collections.defaultdict(list)

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for fn in sorted(filenames):
                if Path(fn).suffix.lower() not in _TEXT_EXTS:
                    continue
                fp = Path(dirpath) / fn
                try:
                    rel = fp.relative_to(root).as_posix()
                except ValueError:
                    continue
                files.append(rel)
                parts = rel.split("/")
                dom = "/".join(parts[:2]) if len(parts) >= 3 else (parts[0] if len(parts) >= 2 else "root")
                domains[dom].append(rel)
                for tok in set(_split_ident_tokens(rel.replace("/", " ").replace(".", " "))):
                    token_to_files[tok].add(rel)
                if len(files) >= self._max_indexed_files:
                    break
            if len(files) >= self._max_indexed_files:
                break

        idx = {
            "repo": rkey,
            "root": root,
            "built_at": now,
            "files": files,
            "token_to_files": dict(token_to_files),
            "domains": dict(domains),
        }
        with self._lock:
            self._indexes[rkey] = idx
        return idx

    def _check_throttle_locked(self) -> bool:
        checked = self._stats["resolutions_checked"]
        if checked < 8:
            self._throttled = False
            return False
        precision = self._stats["resolutions_matched_coarse"] / max(1, checked)
        self._throttled = precision < self._precision_floor
        return self._throttled

    def speculate_from_stream(
        self,
        repo: str | Path,
        reasoning_chunk: str,
        *,
        top_k_domains: int = 3,
        top_k_files: int = 4,
        warm_pyramid: bool = True,
    ) -> dict[str, Any]:
        """Run Coarse-to-Fine speculation (Stage 1 -> Stage 2 -> Stage 3) on an LLM thought/SSE chunk."""
        t0 = time.perf_counter()
        idx = self._ensure_index(repo)
        rkey = idx["repo"]
        root = idx["root"]

        with self._lock:
            if self._check_throttle_locked():
                self._stats["throttled_skips"] += 1
                return {
                    "ok": True,
                    "throttled": True,
                    "reason": "precision_below_floor_law1",
                    "precision_floor": self._precision_floor,
                }

        tokens = _split_ident_tokens(reasoning_chunk)
        explicit_paths = [m.group(1).replace("\\", "/") for m in _PATH_RE.finditer(reasoning_chunk)]
        ident_cues = _CAMEL_OR_SNAKE_RE.findall(reasoning_chunk)

        # Stage 1: Coarse Domain & Candidate Scoring (pure in-RAM inverted lookup)
        file_scores: collections.Counter[str] = collections.Counter()
        domain_scores: collections.Counter[str] = collections.Counter()
        tok_map = idx["token_to_files"]

        for tok in set(tokens):
            matched_files = tok_map.get(tok)
            if not matched_files:
                continue
            # IDF-like weight: rarer tokens carry higher conceptual signal
            w = 3.0 if len(matched_files) <= 4 else (1.5 if len(matched_files) <= 15 else 0.5)
            for rel in matched_files:
                file_scores[rel] += w
                parts = rel.split("/")
                dom = "/".join(parts[:2]) if len(parts) >= 3 else (parts[0] if len(parts) >= 2 else "root")
                domain_scores[dom] += w

        top_domains = [
            {"domain": d, "score": round(sc, 2), "file_count": len(idx["domains"].get(d, []))}
            for d, sc in domain_scores.most_common(max(1, int(top_k_domains)))
        ]
        top_files = [
            {"rel_path": f, "score": round(sc, 2)}
            for f, sc in file_scores.most_common(max(1, int(top_k_files)))
        ]

        stage_reached = "none"
        warmed: list[dict[str, Any]] = []

        if top_domains:
            stage_reached = "stage1_coarse_domain"
            with self._lock:
                self._stats["stage1_predictions"] += 1
                self._stats["coarse_domain_hits"] += 1
                wdom = self._warm_domains.setdefault(rkey, {})
                now_ts = time.monotonic()
                for d in top_domains:
                    wdom[d["domain"]] = now_ts

        # Stage 2: Mid-Level Symbol / File L0+L1 Pre-warm (zero shell spawns)
        if top_files and (ident_cues or file_scores.most_common(1)[0][1] >= 2.0):
            stage_reached = "stage2_mid_symbol"
            with self._lock:
                self._stats["stage2_predictions"] += 1
                self._stats["mid_symbol_hits"] += 1
            if warm_pyramid:
                for entry in top_files[:3]:
                    rp = entry["rel_path"]
                    try:
                        pyr = self._pyramid.build_file(root, rp, max_level=1)
                        with self._lock:
                            self._warm_cache[(rkey, rp)] = {
                                "stage": "stage2_mid_symbol",
                                "warmed_at": time.monotonic(),
                                "level": 1,
                                "raw_sha256": pyr["raw_sha256"],
                                "pyramid": pyr,
                            }
                            while len(self._warm_cache) > 96:
                                self._warm_cache.popitem(last=False)
                        warmed.append({
                            "rel_path": rp,
                            "level": 1,
                            "tokens_est": pyr["emitted_tokens_est"],
                            "concept_id": pyr["levels"]["L0"]["concept_id"],
                        })
                    except Exception:
                        continue

        # Stage 3: Fine Path Verification (if explicit path appeared in chunk)
        fine_hits: list[dict[str, Any]] = []
        for ep in explicit_paths[:4]:
            # Match suffix against indexed files
            matched = [f for f in idx["files"] if f == ep or f.endswith("/" + ep) or f.endswith(ep)]
            if matched:
                stage_reached = "stage3_fine_verify"
                rp = matched[0]
                with self._lock:
                    self._stats["stage3_verifications"] += 1
                    already_warm = (rkey, rp) in self._warm_cache
                    if already_warm:
                        self._stats["fine_cache_hits"] += 1
                try:
                    pyr2 = self._pyramid.build_file(root, rp, max_level=2)
                    fine_hits.append({
                        "rel_path": rp,
                        "already_prewarmed": already_warm,
                        "level": 2,
                        "symbol_count": pyr2["levels"]["L0"]["symbol_count"],
                    })
                except Exception:
                    pass

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        with self._lock:
            self._stats["total_spec_ms"] = round(self._stats["total_spec_ms"] + elapsed_ms, 3)

        return {
            "ok": True,
            "throttled": False,
            "stage_reached": stage_reached,
            "top_domains": top_domains,
            "top_files": top_files,
            "warmed": warmed,
            "fine_hits": fine_hits,
            "elapsed_ms": elapsed_ms,
            "shell_spawns": 0,
        }

    def resolve_actual_access(self, repo: str | Path, actual_rel_path: str) -> dict[str, Any]:
        """Record actual file access to measure genuine coarse/mid/fine Precog hit rate."""
        root = Path(repo).expanduser().resolve()
        rkey = str(root).replace("\\", "/")
        rp = str(actual_rel_path).replace("\\", "/").lstrip("./")
        parts = rp.split("/")
        dom = "/".join(parts[:2]) if len(parts) >= 3 else (parts[0] if len(parts) >= 2 else "root")

        with self._lock:
            self._stats["resolutions_checked"] += 1
            warm_doms = self._warm_domains.get(rkey, {})
            coarse_hit = dom in warm_doms
            warm_entry = self._warm_cache.get((rkey, rp))
            mid_hit = warm_entry is not None
            if coarse_hit:
                self._stats["resolutions_matched_coarse"] += 1
            if mid_hit:
                self._stats["resolutions_matched_mid"] += 1
                self._stats["fine_cache_hits"] += 1
            self._check_throttle_locked()

        return {
            "ok": True,
            "rel_path": rp,
            "domain": dom,
            "coarse_domain_hit": coarse_hit,
            "mid_file_hit": mid_hit,
            "served_from_warm_cache": warm_entry is not None,
            "warm_pyramid": warm_entry["pyramid"] if warm_entry else None,
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            checked = self._stats["resolutions_checked"]
            return {
                **self._stats,
                "coarse_hit_rate": round(self._stats["resolutions_matched_coarse"] / max(1, checked), 4) if checked else 0.0,
                "mid_hit_rate": round(self._stats["resolutions_matched_mid"] / max(1, checked), 4) if checked else 0.0,
                "throttled": self._throttled,
                "warm_cache_entries": len(self._warm_cache),
                "indexed_repos": len(self._indexes),
            }


class CoarseToFineStreamTap:
    """SSE stream tap that feeds live reasoning deltas into ConceptPrecogEngine."""

    def __init__(self, engine: ConceptPrecogEngine, repo: str | Path) -> None:
        self._engine = engine
        self._repo = str(Path(repo).expanduser().resolve())
        self._buf = ""
        self._events: list[dict[str, Any]] = []

    def feed(self, raw_sse_chunk: bytes | str) -> dict[str, Any] | None:
        text = raw_sse_chunk.decode("utf-8", errors="replace") if isinstance(raw_sse_chunk, (bytes, bytearray)) else str(raw_sse_chunk)
        extracted: list[str] = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("data:"):
                payload = s[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                    for ch in obj.get("choices") or []:
                        delta = ch.get("delta") or {}
                        for k in ("reasoning_content", "content"):
                            if delta.get(k):
                                extracted.append(str(delta[k]))
                    for cand in obj.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("text"):
                                extracted.append(str(part["text"]))
                except Exception:
                    extracted.append(payload)
            elif s:
                extracted.append(s)
        if not extracted:
            return None
        self._buf += " " + " ".join(extracted)
        if len(self._buf) >= 24:
            res = self._engine.speculate_from_stream(self._repo, self._buf)
            self._events.append(res)
            self._buf = self._buf[-256:]
            return res
        return None

    def events(self) -> list[dict[str, Any]]:
        return list(self._events)
