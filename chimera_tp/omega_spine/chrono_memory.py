"""CHIMERA Chrono-Mnemosyne (Mem0++ Zero-LLM Bi-Temporal Knowledge Graph).

Absorbs the strongest architectural ideas of modern agent memory layers
(append-only temporal truth, bi-temporal validity windows, entity-relation
graphs, automatic conflict/rule-shift superseding, multi-signal hybrid recall,
and multi-agent shared memory) WITHOUT violating any CHIMERA Constitutional Law:

- 0% local LLM or external API calls during ingestion/extraction (< 1 ms).
- 100% Python stdlib + existing SQLite WAL (`mnemosyne.sqlite`) + FTS5 + 10k-bit VSA.
- Law 7 safe (< 1 MiB incremental RAM, zero Qdrant/Neo4j/Torch dependencies).
- Law 6 safe (exposed via actions inside `chimera_hive_cortex`, exact 6 MCP tools).
- Cross-node bidirectional delta sync via `BLAKE2s`-verified Memory Spores over
  `X-Chimera-Peer-Auth` (`svhome` <-> `win-desktop` <-> `DaoChienThang`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .mnemosyne_cortex import MnemosyneCortex

_FACT_KINDS = frozenset(
    {"directive", "preference", "state", "agent_action", "decision", "veto", "dead_end", "causal"}
)
_POLARITIES = frozenset({"REQUIRE", "FORBID", "PREFER", "STATE", "AGENT_DONE"})

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "onto", "when", "where",
        "what", "which", "will", "should", "could", "would", "have", "has", "been", "were",
        "are", "was", "not", "but", "all", "any", "can", "use", "using", "about", "after",
        "before", "now", "then", "than", "also", "just", "only", "more", "most", "very",
        "cho", "của", "các", "một", "những", "được", "trong", "với", "từ", "đến", "sang",
        "thành", "này", "kia", "đó", "như", "khi", "nếu", "thì", "mà", "và", "hoặc", "hay",
        "không", "phải", "luôn", "đang", "vẫn", "rất", "quá", "hơn", "nhất", "cần", "nên",
        "về", "theo", "tại", "bằng", "qua", "trên", "dưới", "giữa", "sau", "trước", "mới",
    }
)

_THEME_LIGHT_RE = re.compile(
    r"(?i)(?:nền\s+sáng|màu\s+sáng|giao\s+diện\s+sáng|light\s*(?:mode|theme)|theme\s*(?:=|is|:|to)?\s*light\b|\bsáng\b(?=.*(?:giao\s+diện|theme|ui|dashboard|màu)))"
)
_THEME_DARK_RE = re.compile(
    r"(?i)(?:nền\s+tối|màu\s+tối|giao\s+diện\s+tối|dark\s*(?:mode|theme)|theme\s*(?:=|is|:|to)?\s*dark\b|\btối\b(?=.*(?:giao\s+diện|theme|ui|dashboard|màu)))"
)
_PORT_RE = re.compile(r"(?i)\bport\s*(?:=|:=|:|is|là|sang|to|->|=>)?\s*(\d{2,5})\b")
_RELEASE_RE = re.compile(r"(?i)\b(?:active[_\s-]?release|release)\s*(?:=|:=|:|is|là|sang|to|->|=>)?\s*([a-z0-9][a-z0-9_.-]{3,48})")
_BRANCH_RE = re.compile(r"(?i)\bbranch\s*(?:=|:=|:|is|là|sang|to|->|=>)?\s*([a-zA-Z0-9._/-]{2,64})")
_MODEL_RE = re.compile(r"(?i)\b(?:default[_\s-]?)?model\s*(?:=|:=|:|is|là|sang|to|->|=>)?\s*([a-zA-Z0-9._:/-]{2,64})")
_KV_ARROW_RE = re.compile(
    r"(?<![A-Za-z0-9_])([a-zA-Z][a-zA-Z0-9_.-]{1,36})\s*(?:=|:=|->|=>)\s*([a-zA-Z0-9_./:-]{1,64})"
)
_SWITCH_EN_RE = re.compile(
    r"(?i)\b(?:switch|change|set|move|update|migrate)\s+([a-zA-Z0-9_.-]+(?:\s+[a-zA-Z0-9_.-]+)?)\s+(?:from\s+\S+\s+)?(?:to|into)\s+([a-zA-Z0-9_./:-]+(?:\s+[a-zA-Z0-9_.-]+)?)"
)
_SWITCH_VI_RE = re.compile(
    r"(?i)\b(?:chuyển|đổi|sửa|cập\s+nhật)\s+([a-zA-Z0-9_.\-\u00C0-\u024F\u1E00-\u1EFF]+(?:\s+[a-zA-Z0-9_.\-\u00C0-\u024F\u1E00-\u1EFF]+){0,2})\s+(?:sang|thành)\s+([a-zA-Z0-9_./:\-\u00C0-\u024F\u1E00-\u1EFF]+(?:\s+[a-zA-Z0-9_.\-\u00C0-\u024F\u1E00-\u1EFF]+){0,2})"
)
_KNOWN_HOST_RE = re.compile(r"\b(svhome|win-desktop|DaoChienThang|chimera|dashboard|autocad|kioxia|mnemosyne|mycelium|genesis)\b", re.I)
_BACKTICK_RE = re.compile(r"`([A-Za-z0-9_./:-]{2,64})`")
_FORBID_RE = re.compile(r"(?i)\b(never|forbid|forbidden|do\s+not|don't|avoid|ban|cấm|đừng|không\s+được|tuyệt\s+đối\s+không|tránh)\b")
_REQUIRE_RE = re.compile(r"(?i)\b(always|must|require|required|mandatory|luôn|phải|bắt\s+buộc)\b")
_PREFER_RE = re.compile(r"(?i)\b(prefer|switch|change|chuyển|đổi|ưu\s+tiên|thích|chọn)\b")
_AGENT_DONE_RE = re.compile(r"(?i)\b(deployed|completed|fixed|created|synced|verified|booked|đã\s+triển\s+khai|đã\s+sửa|đã\s+đồng\s+bộ|đã\s+hoàn\s+thành|đã\s+tạo)\b")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u00C0-\u024F\u1E00-\u1EFF]{2,}")


def _blake2s_hex(data: bytes) -> str:
    return hashlib.blake2s(data, digest_size=16).hexdigest()


def _canon_entity(raw: str) -> str:
    s = re.sub(r"\s+", "_", str(raw or "").strip().lower())
    s = re.sub(r"[^\w.\-/\u00C0-\u024F\u1E00-\u1EFF]", "", s)
    return s.strip("_.-")[:64]


def _canon_rel(raw: str) -> str:
    s = re.sub(r"\s+", "_", str(raw or "").strip().lower())
    s = re.sub(r"[^a-z0-9_.-]", "", s)
    return (s.strip("_.-") or "related_to")[:48]


def _parse_as_of(as_of: float | int | str | None) -> float | None:
    if as_of is None or as_of == "":
        return None
    if isinstance(as_of, (int, float)):
        return float(as_of)
    raw = str(as_of).strip()
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        iso = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _fts_query_expr(query: str) -> str:
    toks = [t.lower() for t in _TOKEN_RE.findall(str(query or ""))]
    kept: list[str] = []
    for t in toks:
        if t in _STOPWORDS:
            continue
        if t not in kept:
            kept.append(t)
        if len(kept) >= 10:
            break
    if not kept:
        kept = toks[:6]
    if not kept:
        return ""
    return " OR ".join(f'"{t.replace(chr(34), "")}"' for t in kept)


def _extract_query_entities(text: str) -> list[str]:
    out: list[str] = []
    for m in _KNOWN_HOST_RE.finditer(text or ""):
        c = _canon_entity(m.group(1))
        if c and c not in out:
            out.append(c)
    for m in _BACKTICK_RE.finditer(text or ""):
        c = _canon_entity(m.group(1))
        if c and c not in out:
            out.append(c)
    for tok in _TOKEN_RE.findall(text or ""):
        low = tok.lower()
        if low in _STOPWORDS or len(low) < 3:
            continue
        c = _canon_entity(low)
        if c and c not in out:
            out.append(c)
        if len(out) >= 12:
            break
    return out


def _vsa_similarity(a_text: str, b_text: str) -> float:
    """Fast 10,000-bit VSA similarity with graceful lexical fallback."""
    try:
        from ..platform.kioxia_organ import VSA_BITS, encode_text_10k, vsa_hamming

        va = encode_text_10k(a_text)
        vb = encode_text_10k(b_text)
        dist = vsa_hamming(va, vb)
        raw_sim = 1.0 - (dist / float(VSA_BITS))
        # Rescale random orthogonal baseline (~0.5) into [0.0, 1.0]
        return max(0.0, min(1.0, (raw_sim - 0.5) * 2.0))
    except Exception:
        ta = {t.lower() for t in _TOKEN_RE.findall(a_text) if t.lower() not in _STOPWORDS}
        tb = {t.lower() for t in _TOKEN_RE.findall(b_text) if t.lower() not in _STOPWORDS}
        if not ta or not tb:
            return 0.0
        return len(ta & tb) / float(len(ta | tb))


def _format_age(seconds: float) -> str:
    s = max(0.0, float(seconds))
    if s < 90:
        return f"{int(s)}s"
    if s < 5400:
        return f"{int(s // 60)}m"
    if s < 172800:
        return f"{s / 3600.0:.1f}h"
    return f"{s / 86400.0:.1f}d"


def extract_temporal_facts(
    content: str,
    *,
    explicit_edges: list[dict[str, Any]] | None = None,
    subject: str = "",
    predicate: str = "",
    obj: str = "",
    file_path: str = "",
    symbol: str = "",
    fact_kind: str = "",
    polarity: str = "",
) -> dict[str, Any]:
    """Deterministic zero-LLM extractor yielding polarity, fact_kind, entities, and edges."""
    text = str(content or "").strip()
    low = text.lower()

    # 1. Detect polarity & fact_kind
    det_pol = str(polarity or "").strip().upper()
    if det_pol not in _POLARITIES:
        if _FORBID_RE.search(text):
            det_pol = "FORBID"
        elif _AGENT_DONE_RE.search(text):
            det_pol = "AGENT_DONE"
        elif _PREFER_RE.search(text):
            det_pol = "PREFER"
        elif _REQUIRE_RE.search(text):
            det_pol = "REQUIRE"
        else:
            det_pol = "STATE"

    det_kind = str(fact_kind or "").strip().lower()
    if det_kind not in _FACT_KINDS:
        if det_pol == "FORBID":
            det_kind = "veto"
        elif det_pol == "AGENT_DONE":
            det_kind = "agent_action"
        elif det_pol == "PREFER":
            det_kind = "preference"
        elif det_pol == "REQUIRE":
            det_kind = "directive"
        else:
            det_kind = "state"

    # Anchor subject hint (known host/component -> symbol -> filename -> "global")
    anchor = ""
    hm = _KNOWN_HOST_RE.search(text)
    if hm:
        anchor = _canon_entity(hm.group(1))
    elif symbol:
        anchor = _canon_entity(symbol)
    elif file_path:
        anchor = _canon_entity(Path(file_path).stem)

    edges: list[dict[str, Any]] = []
    seen_triples: set[tuple[str, str, str]] = set()

    def _add_edge(src_v: str, rel_v: str, dst_v: str, pol_v: str = det_pol, conf: float = 0.95) -> None:
        s = _canon_entity(src_v)
        r = _canon_rel(rel_v)
        d = _canon_entity(dst_v)
        if not s or not r or not d or s == d:
            return
        key = (s, r, d)
        if key in seen_triples:
            return
        seen_triples.add(key)
        edges.append(
            {
                "src_entity": s,
                "rel": r,
                "dst_entity": d,
                "polarity": pol_v if pol_v in _POLARITIES else det_pol,
                "confidence": round(float(conf), 3),
            }
        )

    # 2. Explicit structured triple or edge list (highest precision)
    if subject and predicate and obj:
        _add_edge(subject, predicate, obj, det_pol, 1.0)
    for item in explicit_edges or []:
        if isinstance(item, dict):
            _add_edge(
                str(item.get("src") or item.get("src_entity") or item.get("subject") or ""),
                str(item.get("rel") or item.get("predicate") or ""),
                str(item.get("dst") or item.get("dst_entity") or item.get("object") or ""),
                str(item.get("polarity") or det_pol).upper(),
                float(item.get("confidence", 1.0)),
            )

    # 3. Canonical cross-lingual domain extractors (VI + EN share identical canonical keys!)
    theme_src = anchor or ("dashboard" if any(k in low for k in ("dashboard", "ui", "giao diện", "theme")) else "ui")
    if _THEME_LIGHT_RE.search(text):
        _add_edge(theme_src, "theme", "light", det_pol, 0.98)
    elif _THEME_DARK_RE.search(text):
        _add_edge(theme_src, "theme", "dark", det_pol, 0.98)

    pm = _PORT_RE.search(text)
    if pm:
        _add_edge(anchor or "service", "port", pm.group(1), det_pol, 0.96)

    rm = _RELEASE_RE.search(text)
    if rm:
        _add_edge(anchor or "svhome", "active_release", rm.group(1), det_pol, 0.96)

    bm = _BRANCH_RE.search(text)
    if bm:
        _add_edge(anchor or "repo", "branch", bm.group(1), det_pol, 0.92)

    mm = _MODEL_RE.search(text)
    if mm:
        _add_edge(anchor or "agent", "model", mm.group(1), det_pol, 0.92)

    # 4. Key=Value / Key->Value config pairs (e.g., `dashboard.theme = light`, `mode -> federated`)
    for km in _KV_ARROW_RE.finditer(text):
        lhs, rhs = km.group(1), km.group(2)
        if "." in lhs:
            s_part, r_part = lhs.rsplit(".", 1)
            _add_edge(s_part, r_part, rhs, det_pol, 0.95)
        else:
            _add_edge(anchor or "config", lhs, rhs, det_pol, 0.9)

    # 5. Natural-language switch/change rules (EN & VI) if no canonical edge captured it yet
    if not edges:
        sm_en = _SWITCH_EN_RE.search(text)
        if sm_en:
            lhs_toks = sm_en.group(1).strip().split()
            rhs_val = sm_en.group(2).strip()
            if len(lhs_toks) >= 2:
                _add_edge(lhs_toks[0], lhs_toks[-1], rhs_val, "PREFER", 0.88)
            else:
                _add_edge(anchor or "config", lhs_toks[0], rhs_val, "PREFER", 0.86)
        else:
            sm_vi = _SWITCH_VI_RE.search(text)
            if sm_vi:
                lhs_toks = sm_vi.group(1).strip().split()
                rhs_val = sm_vi.group(2).strip()
                if len(lhs_toks) >= 2:
                    _add_edge(lhs_toks[0], lhs_toks[-1], rhs_val, "PREFER", 0.85)
                else:
                    _add_edge(anchor or "config", lhs_toks[0], rhs_val, "PREFER", 0.83)

    # 6. Collect all salient entities (from edges + known hosts + backticks + symbol)
    entities: list[str] = []
    for e in edges:
        for k in (e["src_entity"], e["dst_entity"]):
            if k not in entities:
                entities.append(k)
    for extra in [anchor, _canon_entity(symbol), *(_extract_query_entities(text)[:8])]:
        if extra and extra not in entities:
            entities.append(extra)

    return {
        "polarity": det_pol,
        "fact_kind": det_kind,
        "entities": entities[:16],
        "edges": edges[:12],
    }


class ChronoMemoryGraph:
    """Bi-temporal entity-relation graph, FTS5+VSA hybrid recall, and mesh sync layered onto MnemosyneCortex."""

    SPORE_SCHEMA = "chimera.chrono_memory.spore.v1"

    def __init__(
        self,
        cortex: MnemosyneCortex,
        *,
        kioxia_index_sink: Callable[[list[dict[str, Any]]], Any] | None = None,
        kioxia_recall_sink: Callable[..., dict[str, Any]] | None = None,
        mycelium_ref: Any = None,
        node_name: str | None = None,
    ) -> None:
        self.cortex = cortex
        self._kioxia_index_sink = kioxia_index_sink
        self._kioxia_recall_sink = kioxia_recall_sink
        self._mycelium = mycelium_ref
        self._node_name = (node_name or socket.gethostname() or "local").strip()[:64]
        self._fts_available = False
        self._schema_ready = False
        self.ensure_schema()

    def attach_sinks(
        self,
        *,
        kioxia_index_sink: Callable[[list[dict[str, Any]]], Any] | None = None,
        kioxia_recall_sink: Callable[..., dict[str, Any]] | None = None,
        mycelium_ref: Any = None,
    ) -> None:
        if kioxia_index_sink is not None:
            self._kioxia_index_sink = kioxia_index_sink
        if kioxia_recall_sink is not None:
            self._kioxia_recall_sink = kioxia_recall_sink
        if mycelium_ref is not None:
            self._mycelium = mycelium_ref

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self.cortex._lock:
            conn = self.cortex._conn
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_scopes (
                    memory_id TEXT PRIMARY KEY,
                    scope_user TEXT NOT NULL DEFAULT 'owner',
                    scope_agent TEXT NOT NULL DEFAULT 'agent',
                    scope_session TEXT NOT NULL DEFAULT '',
                    scope_node TEXT NOT NULL DEFAULT '',
                    fact_kind TEXT NOT NULL DEFAULT 'state',
                    polarity TEXT NOT NULL DEFAULT 'STATE',
                    entities_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mem_scopes_user_agent
                    ON memory_scopes(scope_user, scope_agent, fact_kind);
                CREATE INDEX IF NOT EXISTS idx_mem_scopes_session
                    ON memory_scopes(scope_session);

                CREATE TABLE IF NOT EXISTS memory_edges (
                    edge_id TEXT PRIMARY KEY,
                    repo_key TEXT NOT NULL,
                    scope_user TEXT NOT NULL DEFAULT 'owner',
                    src_entity TEXT NOT NULL,
                    rel TEXT NOT NULL,
                    dst_entity TEXT NOT NULL,
                    polarity TEXT NOT NULL DEFAULT 'STATE',
                    memory_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    superseded_by_edge TEXT NOT NULL DEFAULT '',
                    superseded_by_memory TEXT NOT NULL DEFAULT '',
                    valid_from REAL NOT NULL,
                    valid_to REAL,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    origin_node TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mem_edges_src_rel
                    ON memory_edges(repo_key, scope_user, src_entity, rel, status);
                CREATE INDEX IF NOT EXISTS idx_mem_edges_dst
                    ON memory_edges(repo_key, dst_entity, status);
                CREATE INDEX IF NOT EXISTS idx_mem_edges_mem
                    ON memory_edges(memory_id);
                CREATE INDEX IF NOT EXISTS idx_mem_edges_valid
                    ON memory_edges(valid_from, valid_to);

                CREATE TABLE IF NOT EXISTS memory_rule_shifts (
                    shift_id TEXT PRIMARY KEY,
                    repo_key TEXT NOT NULL,
                    src_entity TEXT NOT NULL,
                    rel TEXT NOT NULL,
                    old_dst TEXT NOT NULL,
                    new_dst TEXT NOT NULL,
                    old_memory_id TEXT NOT NULL,
                    new_memory_id TEXT NOT NULL,
                    scope_user TEXT NOT NULL DEFAULT 'owner',
                    scope_agent TEXT NOT NULL DEFAULT 'agent',
                    shifted_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rule_shifts_repo_time
                    ON memory_rule_shifts(repo_key, shifted_at DESC);
                CREATE INDEX IF NOT EXISTS idx_rule_shifts_src
                    ON memory_rule_shifts(src_entity, shifted_at DESC);
                """
            )
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                        memory_id UNINDEXED,
                        content,
                        rationale,
                        tags,
                        entities,
                        tokenize='unicode61'
                    );
                    """
                )
                self._fts_available = True
                # Lazy backfill if memories exist before Chrono-Mnemosyne attached
                fts_cnt = conn.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0]
                mem_cnt = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                if mem_cnt > 0 and fts_cnt == 0:
                    rows = conn.execute(
                        "SELECT memory_id, content, rationale, tags_json FROM memories"
                    ).fetchall()
                    for r in rows:
                        ents = " ".join(_extract_query_entities(r["content"] or ""))
                        conn.execute(
                            "INSERT INTO memory_fts(memory_id, content, rationale, tags, entities) VALUES (?, ?, ?, ?, ?)",
                            (r["memory_id"], r["content"] or "", r["rationale"] or "", r["tags_json"] or "", ents),
                        )
            except sqlite3.OperationalError:
                self._fts_available = False
            conn.commit()
            self._schema_ready = True

    def _upsert_fts_locked(
        self, memory_id: str, content: str, rationale: str, tags: list[str], entities: list[str]
    ) -> None:
        if not self._fts_available:
            return
        conn = self.cortex._conn
        conn.execute("DELETE FROM memory_fts WHERE memory_id = ?", (memory_id,))
        conn.execute(
            "INSERT INTO memory_fts(memory_id, content, rationale, tags, entities) VALUES (?, ?, ?, ?, ?)",
            (memory_id, content, rationale, " ".join(tags), " ".join(entities)),
        )

    def _make_edge_id(self, repo_key: str, scope_user: str, src: str, rel: str, dst: str, valid_from: float) -> str:
        raw = f"{repo_key}|{scope_user}|{src}|{rel}|{dst}|{int(valid_from * 1000)}".encode("utf-8")
        return f"edg_{_blake2s_hex(raw)[:16]}"

    def remember(
        self,
        content: str,
        *,
        repo: str = "global",
        tier: str | None = None,
        rationale: str = "",
        file_path: str = "",
        symbol: str = "",
        symbol_sha256: str = "",
        source: str = "chrono",
        scope_user: str = "owner",
        scope_agent: str = "agent",
        scope_session: str = "",
        fact_kind: str = "",
        polarity: str = "",
        subject: str = "",
        predicate: str = "",
        obj: str = "",
        edges: list[dict[str, Any]] | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        supersedes_id: str | None = None,
        valid_from: float | None = None,
        auto_supersede: bool = True,
        index_kioxia: bool = True,
    ) -> dict[str, Any]:
        """Append-only bi-temporal memory ingestion with zero-LLM extraction & automatic rule-shift superseding."""
        from .mnemosyne_cortex import (
            TIER_ARCHITECTURAL_DECISION,
            TIER_CAUSAL_CHAIN,
            TIER_EPISODIC_TRACE,
            TIER_SOVEREIGN_VETO,
            _norm_repo,
            scrub_sensitive_text,
        )

        self.ensure_schema()
        clean_text = scrub_sensitive_text(str(content or "")).strip()
        if not clean_text:
            return {"ok": False, "error": "empty_memory_content"}

        extracted = extract_temporal_facts(
            clean_text,
            explicit_edges=edges,
            subject=subject,
            predicate=predicate,
            obj=obj,
            file_path=file_path,
            symbol=symbol,
            fact_kind=fact_kind,
            polarity=polarity,
        )
        det_pol = extracted["polarity"]
        det_kind = extracted["fact_kind"]

        # Map polarity/kind -> Mnemosyne 5-tier hierarchy cleanly if tier omitted
        chosen_tier = tier
        if not chosen_tier:
            if det_kind == "veto" and (pinned is True or det_pol == "FORBID"):
                chosen_tier = TIER_ARCHITECTURAL_DECISION if pinned is False else TIER_ARCHITECTURAL_DECISION
                # Note: SOVEREIGN_VETO is reserved for explicit constitutional/owner vetoes
            if det_kind in ("directive", "preference", "decision", "veto"):
                chosen_tier = TIER_ARCHITECTURAL_DECISION
            elif det_kind == "agent_action":
                chosen_tier = TIER_CAUSAL_CHAIN
            else:
                chosen_tier = TIER_EPISODIC_TRACE if det_kind == "state" and not extracted["edges"] else TIER_ARCHITECTURAL_DECISION

        s_user = _canon_entity(scope_user) or "owner"
        s_agent = _canon_entity(scope_agent) or "agent"
        s_sess = scrub_sensitive_text(str(scope_session or "")).strip()[:64]
        n_repo = _norm_repo(repo or "global")
        rk = n_repo.lower()

        merged_tags = list(tags or [])
        for tg in (f"kind:{det_kind}", f"pol:{det_pol.lower()}", f"user:{s_user}"):
            if tg not in merged_tags:
                merged_tags.append(tg)

        rec = self.cortex.record_memory(
            chosen_tier,
            n_repo,
            clean_text,
            rationale=rationale,
            file_path=file_path,
            symbol=symbol,
            symbol_sha256=symbol_sha256,
            source=source or f"chrono:{s_agent}",
            pinned=pinned,
            supersedes_id=supersedes_id,
            tags=merged_tags,
        )
        mem_id = rec["memory_id"]
        ts = float(valid_from) if valid_from is not None else float(rec.get("valid_from") or time.time())

        created_edges: list[dict[str, Any]] = []
        rule_shifts: list[dict[str, Any]] = []
        superseded_memories: list[str] = []

        with self.cortex._lock:
            conn = self.cortex._conn
            if valid_from is not None:
                conn.execute("UPDATE memories SET valid_from = ? WHERE memory_id = ?", (ts, mem_id))

            conn.execute(
                """
                INSERT INTO memory_scopes (
                    memory_id, scope_user, scope_agent, scope_session, scope_node,
                    fact_kind, polarity, entities_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    scope_user = excluded.scope_user,
                    scope_agent = excluded.scope_agent,
                    scope_session = CASE WHEN excluded.scope_session != '' THEN excluded.scope_session ELSE memory_scopes.scope_session END,
                    fact_kind = excluded.fact_kind,
                    polarity = excluded.polarity,
                    entities_json = excluded.entities_json
                """,
                (
                    mem_id,
                    s_user,
                    s_agent,
                    s_sess,
                    self._node_name,
                    det_kind,
                    det_pol,
                    json.dumps(extracted["entities"], ensure_ascii=False),
                    ts,
                ),
            )
            self._upsert_fts_locked(
                mem_id,
                rec["content"],
                rec.get("rationale") or "",
                rec.get("tags") or [],
                extracted["entities"],
            )

            for e in extracted["edges"]:
                src_e = e["src_entity"]
                rel_e = e["rel"]
                dst_e = e["dst_entity"]
                pol_e = e["polarity"]
                conf_e = float(e["confidence"])

                # Avoid duplicate identical active edge for same memory
                dup = conn.execute(
                    """
                    SELECT edge_id FROM memory_edges
                    WHERE repo_key = ? AND scope_user = ? AND src_entity = ? AND rel = ?
                      AND dst_entity = ? AND status = 'active'
                    LIMIT 1
                    """,
                    (rk, s_user, src_e, rel_e, dst_e),
                ).fetchone()
                if dup is not None:
                    created_edges.append(
                        {"edge_id": dup["edge_id"], "src_entity": src_e, "rel": rel_e, "dst_entity": dst_e, "deduplicated": True}
                    )
                    continue

                edge_id = self._make_edge_id(rk, s_user, src_e, rel_e, dst_e, ts)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO memory_edges (
                        edge_id, repo_key, scope_user, src_entity, rel, dst_entity,
                        polarity, memory_id, status, superseded_by_edge, superseded_by_memory,
                        valid_from, valid_to, confidence, origin_node, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', '', '', ?, NULL, ?, ?, ?)
                    """,
                    (edge_id, rk, s_user, src_e, rel_e, dst_e, pol_e, mem_id, ts, conf_e, self._node_name, time.time()),
                )
                created_edges.append(
                    {"edge_id": edge_id, "src_entity": src_e, "rel": rel_e, "dst_entity": dst_e, "deduplicated": False}
                )

                # Automatic bi-temporal conflict detection & supersede (NEVER touches SOVEREIGN_VETO)
                if auto_supersede:
                    old_edges = conn.execute(
                        """
                        SELECT e.edge_id, e.dst_entity, e.memory_id, e.valid_from, m.tier
                        FROM memory_edges e
                        LEFT JOIN memories m ON m.memory_id = e.memory_id
                        WHERE e.repo_key = ? AND e.scope_user = ?
                          AND e.src_entity = ? AND e.rel = ?
                          AND e.dst_entity != ? AND e.status = 'active'
                          AND e.valid_from <= ?
                        """,
                        (rk, s_user, src_e, rel_e, dst_e, ts),
                    ).fetchall()
                    for oe in old_edges:
                        if oe["tier"] == TIER_SOVEREIGN_VETO:
                            continue
                        conn.execute(
                            """
                            UPDATE memory_edges
                            SET status = 'superseded', valid_to = ?, superseded_by_edge = ?, superseded_by_memory = ?
                            WHERE edge_id = ?
                            """,
                            (ts, edge_id, mem_id, oe["edge_id"]),
                        )
                        old_eid = oe["edge_id"]
                        shift_id = f"shf_{_blake2s_hex(f'{old_eid}|{edge_id}'.encode('utf-8'))[:16]}"
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO memory_rule_shifts (
                                shift_id, repo_key, src_entity, rel, old_dst, new_dst,
                                old_memory_id, new_memory_id, scope_user, scope_agent, shifted_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (shift_id, rk, src_e, rel_e, oe["dst_entity"], dst_e, oe["memory_id"], mem_id, s_user, s_agent, ts),
                        )
                        rule_shifts.append(
                            {
                                "shift_id": shift_id,
                                "src_entity": src_e,
                                "rel": rel_e,
                                "old_dst": oe["dst_entity"],
                                "new_dst": dst_e,
                                "old_memory_id": oe["memory_id"],
                                "new_memory_id": mem_id,
                                "shifted_at": ts,
                            }
                        )
                        # Mark old non-veto memory superseded if all its edges are now superseded
                        old_mid = oe["memory_id"]
                        if old_mid and old_mid != mem_id:
                            rem = conn.execute(
                                "SELECT COUNT(*) FROM memory_edges WHERE memory_id = ? AND status = 'active'",
                                (old_mid,),
                            ).fetchone()[0]
                            if rem == 0:
                                conn.execute(
                                    """
                                    UPDATE memories
                                    SET status = 'superseded', superseded_by = ?, valid_to = ?, updated_at = ?
                                    WHERE memory_id = ? AND tier != ? AND status = 'active'
                                    """,
                                    (mem_id, ts, time.time(), old_mid, TIER_SOVEREIGN_VETO),
                                )
                                if old_mid not in superseded_memories:
                                    superseded_memories.append(old_mid)

            conn.commit()
            self.cortex._bump_version()

        kioxia_indexed = 0
        if index_kioxia and self._kioxia_index_sink is not None:
            try:
                idx_res = self._kioxia_index_sink(
                    [
                        {
                            "item_id": f"chrono:{mem_id}",
                            "domain": "chrono_memory",
                            "text": f"[{det_kind}:{det_pol}] {rec['content']} {' '.join(extracted['entities'])}",
                            "reward": 0.9 if det_pol in ("REQUIRE", "FORBID", "PREFER") else 0.7,
                            "source": f"chrono:{s_agent}",
                            "ts": ts,
                        }
                    ]
                )
                if isinstance(idx_res, dict):
                    kioxia_indexed = int(idx_res.get("written") or 0)
            except Exception:
                pass

        return {
            "ok": True,
            "memory": rec,
            "memory_id": mem_id,
            "scope": {"user": s_user, "agent": s_agent, "session": s_sess, "node": self._node_name},
            "fact_kind": det_kind,
            "polarity": det_pol,
            "entities": extracted["entities"],
            "edges": created_edges,
            "rule_shifts": rule_shifts,
            "superseded_memories": superseded_memories,
            "kioxia_indexed": kioxia_indexed,
        }

    def supersede(
        self,
        old_memory_id: str,
        new_content: str,
        *,
        repo: str = "global",
        rationale: str = "",
        scope_user: str = "owner",
        scope_agent: str = "agent",
    ) -> dict[str, Any]:
        """Explicitly supersede an existing non-veto memory while preserving full bi-temporal lineage."""
        self.ensure_schema()
        old_mem = self.cortex.get_memory(old_memory_id)
        if old_mem is None:
            return {"ok": False, "error": f"memory_not_found:{old_memory_id}"}
        from .mnemosyne_cortex import TIER_SOVEREIGN_VETO

        if old_mem.get("tier") == TIER_SOVEREIGN_VETO:
            return {"ok": False, "error": "cannot_supersede_sovereign_veto"}
        res = self.remember(
            new_content,
            repo=repo or old_mem.get("repo") or "global",
            tier=old_mem.get("tier"),
            rationale=rationale or f"supersedes {old_memory_id}",
            file_path=old_mem.get("file_path") or "",
            symbol=old_mem.get("symbol") or "",
            scope_user=scope_user,
            scope_agent=scope_agent,
            supersedes_id=old_memory_id,
        )
        if res.get("ok"):
            now = time.time()
            with self.cortex._lock:
                self.cortex._conn.execute(
                    """
                    UPDATE memory_edges
                    SET status = 'superseded', valid_to = ?, superseded_by_memory = ?
                    WHERE memory_id = ? AND status = 'active'
                    """,
                    (now, res["memory_id"], old_memory_id),
                )
                self.cortex._conn.commit()
        return res

    def recall(
        self,
        query: str,
        *,
        repo: str = "",
        scope_user: str | None = None,
        scope_agent: str | None = None,
        scope_session: str | None = None,
        fact_kind: str | None = None,
        as_of: float | int | str | None = None,
        include_history: bool = False,
        top_k: int = 8,
        half_life_days: float = 30.0,
    ) -> dict[str, Any]:
        """4-signal hybrid bi-temporal recall: FTS5 BM25 + 10k-bit VSA + 2-hop Entity Graph + Ebbinghaus decay."""
        from .mnemosyne_cortex import TIER_SOVEREIGN_VETO, _norm_repo

        self.ensure_schema()
        t0 = time.perf_counter()
        q = str(query or "").strip()
        k = max(1, min(32, int(top_k)))
        as_of_ts = _parse_as_of(as_of)
        now = as_of_ts if as_of_ts is not None else time.time()
        rk = _norm_repo(repo).lower() if repo else ""
        q_entities = _extract_query_entities(q)
        fts_expr = _fts_query_expr(q)

        fts_scores: dict[str, float] = {}
        graph_scores: dict[str, float] = {}
        matched_edges: list[dict[str, Any]] = []
        kioxia_vsa_scores: dict[str, float] = {}

        # Optional Kioxia 64G mmap VSA slab boost (zero heap)
        if q and self._kioxia_recall_sink is not None:
            try:
                kres = self._kioxia_recall_sink(q, top_k=k * 2, domain="chrono_memory", min_similarity=0.505)
                for h in (kres or {}).get("hits") or []:
                    iid = str(h.get("item_id") or "")
                    if iid.startswith("chrono:"):
                        mid = iid[len("chrono:") :]
                        sim = max(0.0, min(1.0, (float(h.get("similarity") or 0.5) - 0.5) * 2.0))
                        kioxia_vsa_scores[mid] = max(kioxia_vsa_scores.get(mid, 0.0), sim)
            except Exception:
                pass

        with self.cortex._lock:
            conn = self.cortex._conn

            # Signal 1: SQLite FTS5 BM25
            if self._fts_available and fts_expr:
                try:
                    frows = conn.execute(
                        "SELECT memory_id, bm25(memory_fts) AS rank FROM memory_fts WHERE memory_fts MATCH ? ORDER BY rank LIMIT ?",
                        (fts_expr, k * 6),
                    ).fetchall()
                    for fr in frows:
                        bm = abs(float(fr["rank"] or 0.0))
                        fts_scores[fr["memory_id"]] = 1.0 / (1.0 + bm)
                except sqlite3.OperationalError:
                    pass

            # Signal 3: 2-Hop Bi-Temporal Entity Graph Traversal
            if q_entities:
                ph = ",".join("?" for _ in q_entities)
                if as_of_ts is not None:
                    e_sql = (
                        f"SELECT * FROM memory_edges "
                        f"WHERE (src_entity IN ({ph}) OR dst_entity IN ({ph})) "
                        f"AND valid_from <= ? AND (valid_to IS NULL OR valid_to > ?) "
                        f"ORDER BY valid_from DESC LIMIT 80"
                    )
                    e_params: list[Any] = [*q_entities, *q_entities, as_of_ts, as_of_ts]
                elif include_history:
                    e_sql = (
                        f"SELECT * FROM memory_edges "
                        f"WHERE (src_entity IN ({ph}) OR dst_entity IN ({ph})) "
                        f"ORDER BY valid_from DESC LIMIT 80"
                    )
                    e_params = [*q_entities, *q_entities]
                else:
                    e_sql = (
                        f"SELECT * FROM memory_edges "
                        f"WHERE (src_entity IN ({ph}) OR dst_entity IN ({ph})) "
                        f"AND status = 'active' ORDER BY valid_from DESC LIMIT 80"
                    )
                    e_params = [*q_entities, *q_entities]

                hop1_rows = conn.execute(e_sql, e_params).fetchall()
                hop1_neighbors: set[str] = set()
                for er in hop1_rows:
                    if rk and er["repo_key"] not in (rk, "global"):
                        continue
                    mid = er["memory_id"]
                    graph_scores[mid] = max(graph_scores.get(mid, 0.0), 0.55)
                    hop1_neighbors.add(er["src_entity"])
                    hop1_neighbors.add(er["dst_entity"])
                    matched_edges.append(dict(er))

                # 2-hop expansion
                hop2_seeds = [e for e in hop1_neighbors if e not in q_entities][:12]
                if hop2_seeds:
                    ph2 = ",".join("?" for _ in hop2_seeds)
                    if as_of_ts is not None:
                        h2_sql = (
                            f"SELECT memory_id, repo_key FROM memory_edges "
                            f"WHERE (src_entity IN ({ph2}) OR dst_entity IN ({ph2})) "
                            f"AND valid_from <= ? AND (valid_to IS NULL OR valid_to > ?) LIMIT 60"
                        )
                        h2_params: list[Any] = [*hop2_seeds, *hop2_seeds, as_of_ts, as_of_ts]
                    else:
                        h2_sql = (
                            f"SELECT memory_id, repo_key FROM memory_edges "
                            f"WHERE (src_entity IN ({ph2}) OR dst_entity IN ({ph2})) "
                            f"AND status = 'active' LIMIT 60"
                        )
                        h2_params = [*hop2_seeds, *hop2_seeds]
                    for h2 in conn.execute(h2_sql, h2_params).fetchall():
                        if rk and h2["repo_key"] not in (rk, "global"):
                            continue
                        graph_scores[h2["memory_id"]] = max(graph_scores.get(h2["memory_id"], 0.0), 0.28)

            # Candidate memory pool respecting bi-temporal validity & scopes
            where_clauses: list[str] = []
            params: list[Any] = []
            if as_of_ts is not None:
                where_clauses.append("m.valid_from <= ? AND (m.valid_to IS NULL OR m.valid_to > ?)")
                params.extend([as_of_ts, as_of_ts])
            elif not include_history:
                where_clauses.append("m.status = 'active'")
            if rk:
                where_clauses.append("m.repo_key IN (?, 'global')")
                params.append(rk)
            if scope_user:
                where_clauses.append("COALESCE(s.scope_user, 'owner') = ?")
                params.append(_canon_entity(scope_user))
            if scope_agent:
                where_clauses.append("COALESCE(s.scope_agent, 'agent') = ?")
                params.append(_canon_entity(scope_agent))
            if scope_session:
                where_clauses.append("COALESCE(s.scope_session, '') = ?")
                params.append(str(scope_session).strip())
            if fact_kind:
                where_clauses.append("COALESCE(s.fact_kind, 'state') = ?")
                params.append(str(fact_kind).strip().lower())

            w_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            cand_rows = conn.execute(
                f"""
                SELECT m.*, s.scope_user, s.scope_agent, s.scope_session, s.scope_node,
                       s.fact_kind, s.polarity, s.entities_json
                FROM memories m
                LEFT JOIN memory_scopes s ON s.memory_id = m.memory_id
                {w_sql}
                ORDER BY m.pinned DESC, m.valid_from DESC, m.weight DESC
                LIMIT 250
                """,
                params,
            ).fetchall()

            # Relevant recent rule shifts for queried entities
            shifts: list[dict[str, Any]] = []
            if q_entities:
                ph_s = ",".join("?" for _ in q_entities)
                s_rows = conn.execute(
                    f"""
                    SELECT * FROM memory_rule_shifts
                    WHERE src_entity IN ({ph_s}) OR rel IN ({ph_s}) OR new_dst IN ({ph_s}) OR old_dst IN ({ph_s})
                    ORDER BY shifted_at DESC LIMIT 8
                    """,
                    [*q_entities, *q_entities, *q_entities, *q_entities],
                ).fetchall()
                shifts = [dict(sr) for sr in s_rows if (not rk or sr["repo_key"] in (rk, "global"))]

        # Signal 2 + Signal 4: 10k-bit VSA + Ebbinghaus Recency Decay Fusion
        hl_s = max(1.0, float(half_life_days)) * 86400.0
        scored: list[dict[str, Any]] = []
        for r in cand_rows:
            mid = r["memory_id"]
            if as_of_ts is None and not include_history and not self.cortex._is_not_expired(r, now):
                continue

            f_sc = fts_scores.get(mid, 0.0)
            g_sc = graph_scores.get(mid, 0.0)
            v_sc = kioxia_vsa_scores.get(mid, 0.0)
            if q and v_sc == 0.0:
                v_sc = _vsa_similarity(q, f"{r['content']} {r['rationale']}")

            # If query is non-empty, require at least some semantic, keyword, or graph signal
            if q and (f_sc == 0.0 and g_sc == 0.0 and v_sc < 0.06):
                continue

            age_s = max(0.0, now - float(r["valid_from"] or r["created_at"] or now))
            is_immortal = bool(int(r["pinned"] or 0) or r["tier"] == TIER_SOVEREIGN_VETO)
            if is_immortal:
                decay = 1.0
            else:
                recency = math.exp(-age_s / hl_s)
                access_boost = min(1.4, 1.0 + 0.12 * math.log1p(max(0, int(r["hit_count"] or 0))))
                decay = 0.45 + 0.55 * recency * access_boost

            repo_bonus = 0.12 if (rk and r["repo_key"] == rk) else 0.0
            weight_bonus = min(0.35, float(r["weight"] or 1.0) * 0.08)
            base_rel = (f_sc * 1.15) + (v_sc * 0.85) + (g_sc * 1.05) + repo_bonus + weight_bonus
            if not q:
                base_rel = 1.0 + repo_bonus + weight_bonus
            final_score = round(base_rel * decay, 4)

            ents = []
            try:
                ents = json.loads(r["entities_json"] or "[]")
            except Exception:
                ents = []

            scored.append(
                {
                    "memory_id": mid,
                    "tier": r["tier"],
                    "repo": r["repo"],
                    "content": r["content"],
                    "rationale": r["rationale"],
                    "status": r["status"],
                    "superseded_by": r["superseded_by"],
                    "valid_from": r["valid_from"],
                    "valid_to": r["valid_to"],
                    "pinned": bool(r["pinned"]),
                    "scope_user": r["scope_user"] or "owner",
                    "scope_agent": r["scope_agent"] or "agent",
                    "scope_session": r["scope_session"] or "",
                    "fact_kind": r["fact_kind"] or "state",
                    "polarity": r["polarity"] or "STATE",
                    "entities": ents,
                    "score": final_score,
                    "signals": {
                        "fts5_bm25": round(f_sc, 4),
                        "vsa_10k": round(v_sc, 4),
                        "graph_2hop": round(g_sc, 4),
                        "ebbinghaus_decay": round(decay, 4),
                    },
                }
            )

        scored.sort(key=lambda x: (x["score"], float(x["valid_from"] or 0.0)), reverse=True)
        hits = scored[:k]

        return {
            "ok": True,
            "query": q,
            "as_of": as_of_ts,
            "include_history": include_history,
            "query_entities": q_entities,
            "hits": hits,
            "matched_edges": matched_edges[:16],
            "rule_shifts": shifts[:6],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def timeline(
        self,
        entity: str,
        *,
        repo: str = "",
        scope_user: str | None = None,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Return full chronological evolution (append-only edges + rule shifts) for an entity."""
        from .mnemosyne_cortex import _norm_repo

        self.ensure_schema()
        ent = _canon_entity(entity)
        if not ent:
            return {"ok": False, "error": "empty_entity"}
        rk = _norm_repo(repo).lower() if repo else ""
        su = _canon_entity(scope_user) if scope_user else None

        with self.cortex._lock:
            conn = self.cortex._conn
            params: list[Any] = [ent, ent]
            extra = ""
            if rk:
                extra += " AND e.repo_key IN (?, 'global')"
                params.append(rk)
            if su:
                extra += " AND e.scope_user = ?"
                params.append(su)
            params.append(max(1, min(200, int(limit))))

            erows = conn.execute(
                f"""
                SELECT e.*, m.content AS memory_content, m.tier AS memory_tier
                FROM memory_edges e
                LEFT JOIN memories m ON m.memory_id = e.memory_id
                WHERE (e.src_entity = ? OR e.dst_entity = ?) {extra}
                ORDER BY e.valid_from ASC, e.created_at ASC
                LIMIT ?
                """,
                params,
            ).fetchall()

            s_params: list[Any] = [ent, ent, ent]
            s_extra = ""
            if rk:
                s_extra += " AND repo_key IN (?, 'global')"
                s_params.append(rk)
            if su:
                s_extra += " AND scope_user = ?"
                s_params.append(su)
            srows = conn.execute(
                f"""
                SELECT * FROM memory_rule_shifts
                WHERE (src_entity = ? OR old_dst = ? OR new_dst = ?) {s_extra}
                ORDER BY shifted_at ASC
                LIMIT 40
                """,
                s_params,
            ).fetchall()

        events = [dict(r) for r in erows]
        active = [e for e in events if e.get("status") == "active"]
        history = [e for e in events if e.get("status") != "active"]
        return {
            "ok": True,
            "entity": ent,
            "active_edges": active,
            "superseded_edges": history,
            "timeline": events,
            "rule_shifts": [dict(r) for r in srows],
        }

    def rule_shift_whisper(
        self,
        repo: str = "",
        *,
        file_path: str = "",
        symbol: str = "",
        query_text: str = "",
        window_hours: float = 72.0,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Fast (< 0.5 ms) sentinel detecting recently changed rules so agents never obey stale rules."""
        from .mnemosyne_cortex import _norm_repo

        if not self._schema_ready:
            return []
        rk = _norm_repo(repo).lower() if repo else ""
        cutoff = time.time() - max(1.0, float(window_hours)) * 3600.0
        hints: set[str] = set()
        if file_path:
            hints.add(_canon_entity(Path(file_path).stem))
            hints.add(_canon_entity(Path(file_path).name))
        if symbol:
            hints.add(_canon_entity(symbol))
        for tok in _extract_query_entities(query_text):
            hints.add(tok)
        hints.discard("")

        with self.cortex._lock:
            conn = self.cortex._conn
            try:
                if rk:
                    rows = conn.execute(
                        """
                        SELECT * FROM memory_rule_shifts
                        WHERE repo_key IN (?, 'global') AND shifted_at >= ?
                        ORDER BY shifted_at DESC LIMIT 25
                        """,
                        (rk, cutoff),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memory_rule_shifts WHERE shifted_at >= ? ORDER BY shifted_at DESC LIMIT 25",
                        (cutoff,),
                    ).fetchall()
            except sqlite3.OperationalError:
                return []

        now = time.time()
        matched: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if hints:
                hay = {d["src_entity"], d["rel"], d["old_dst"], d["new_dst"]}
                if not (hints & hay) and not any(h in d["src_entity"] or d["src_entity"] in h for h in hints if len(h) >= 3):
                    continue
            d["age"] = _format_age(now - float(d["shifted_at"]))
            d["summary"] = f"[RULE_SHIFT {d['age']} ago] {d['src_entity']}.{d['rel']}: {d['old_dst']} -> {d['new_dst']}"
            matched.append(d)
            if len(matched) >= max(1, int(limit)):
                break
        return matched

    def export_spore(self, *, since_ts: float = 0.0, limit: int = 200) -> dict[str, Any]:
        """Export a BLAKE2s-verified bi-temporal Memory Spore for cross-node mesh sync."""
        self.ensure_schema()
        lim = max(1, min(1000, int(limit)))
        with self.cortex._lock:
            conn = self.cortex._conn
            mrows = conn.execute(
                "SELECT * FROM memories WHERE updated_at >= ? ORDER BY updated_at ASC LIMIT ?",
                (float(since_ts), lim),
            ).fetchall()
            mids = [r["memory_id"] for r in mrows]
            scopes: list[dict[str, Any]] = []
            if mids:
                ph = ",".join("?" for _ in mids)
                scopes = [dict(r) for r in conn.execute(f"SELECT * FROM memory_scopes WHERE memory_id IN ({ph})", mids).fetchall()]
            erows = conn.execute(
                "SELECT * FROM memory_edges WHERE created_at >= ? OR valid_from >= ? ORDER BY valid_from ASC LIMIT ?",
                (float(since_ts), float(since_ts), lim * 2),
            ).fetchall()
            srows = conn.execute(
                "SELECT * FROM memory_rule_shifts WHERE shifted_at >= ? ORDER BY shifted_at ASC LIMIT ?",
                (float(since_ts), lim),
            ).fetchall()

        body = {
            "schema": self.SPORE_SCHEMA,
            "origin_node": self._node_name,
            "exported_at": round(time.time(), 3),
            "since_ts": float(since_ts),
            "memories": [dict(r) for r in mrows],
            "scopes": scopes,
            "edges": [dict(r) for r in erows],
            "rule_shifts": [dict(r) for r in srows],
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return {
            "ok": True,
            **body,
            "blake2s": _blake2s_hex(canonical),
        }

    def ingest_spore(self, spore: dict[str, Any]) -> dict[str, Any]:
        """Verify BLAKE2s integrity and causally merge a peer Memory Spore (never weakens local SOVEREIGN_VETO)."""
        from .mnemosyne_cortex import TIER_SOVEREIGN_VETO, scrub_sensitive_text

        self.ensure_schema()
        if not isinstance(spore, dict) or spore.get("schema") != self.SPORE_SCHEMA:
            return {"ok": False, "error": "invalid_spore_schema"}

        expected_dg = str(spore.get("blake2s") or "").strip().lower()
        body_check = {k: spore[k] for k in ("schema", "origin_node", "exported_at", "since_ts", "memories", "scopes", "edges", "rule_shifts") if k in spore}
        canonical = json.dumps(body_check, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if expected_dg and _blake2s_hex(canonical) != expected_dg:
            return {"ok": False, "error": "spore_blake2s_mismatch"}

        mem_merged = 0
        edge_merged = 0
        shift_merged = 0
        auto_superseded = 0

        with self.cortex._lock:
            conn = self.cortex._conn
            for m in spore.get("memories") or []:
                if not isinstance(m, dict) or not m.get("memory_id"):
                    continue
                mid = str(m["memory_id"])
                existing = conn.execute("SELECT memory_id, tier, updated_at FROM memories WHERE memory_id = ?", (mid,)).fetchone()
                clean_content = scrub_sensitive_text(str(m.get("content") or ""))
                clean_rat = scrub_sensitive_text(str(m.get("rationale") or ""))
                if existing is None:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO memories (
                            memory_id, tier, repo, repo_key, content_hash, content,
                            rationale, file_path, file_path_key, symbol, symbol_sha256,
                            source, tags_json, status, superseded_by, pinned, weight,
                            hit_count, regret_pass_to_fail, regret_fail_to_pass,
                            needs_reverify, ttl_s, valid_from, valid_to, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            mid,
                            str(m.get("tier") or "ARCHITECTURAL_DECISION"),
                            str(m.get("repo") or "global"),
                            str(m.get("repo_key") or "global"),
                            str(m.get("content_hash") or _blake2s_hex(clean_content.encode("utf-8"))),
                            clean_content,
                            clean_rat,
                            str(m.get("file_path") or ""),
                            str(m.get("file_path_key") or ""),
                            str(m.get("symbol") or ""),
                            str(m.get("symbol_sha256") or ""),
                            str(m.get("source") or f"spore:{spore.get('origin_node', 'peer')}"),
                            str(m.get("tags_json") or "[]"),
                            str(m.get("status") or "active"),
                            str(m.get("superseded_by") or ""),
                            int(m.get("pinned") or 0),
                            float(m.get("weight") or 1.0),
                            int(m.get("hit_count") or 0),
                            int(m.get("regret_pass_to_fail") or 0),
                            int(m.get("regret_fail_to_pass") or 0),
                            int(m.get("needs_reverify") or 0),
                            float(m.get("ttl_s") or 0.0),
                            float(m.get("valid_from") or time.time()),
                            m.get("valid_to"),
                            float(m.get("created_at") or time.time()),
                            float(m.get("updated_at") or time.time()),
                        ),
                    )
                    self._upsert_fts_locked(mid, clean_content, clean_rat, [], _extract_query_entities(clean_content))
                    mem_merged += 1
                elif existing["tier"] != TIER_SOVEREIGN_VETO and float(m.get("updated_at") or 0.0) > float(existing["updated_at"] or 0.0):
                    if m.get("status") == "superseded" and m.get("superseded_by"):
                        conn.execute(
                            "UPDATE memories SET status = 'superseded', superseded_by = ?, valid_to = ?, updated_at = ? WHERE memory_id = ?",
                            (str(m["superseded_by"]), m.get("valid_to"), float(m["updated_at"]), mid),
                        )
                        mem_merged += 1

            for sc in spore.get("scopes") or []:
                if not isinstance(sc, dict) or not sc.get("memory_id"):
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO memory_scopes (
                        memory_id, scope_user, scope_agent, scope_session, scope_node,
                        fact_kind, polarity, entities_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(sc["memory_id"]),
                        str(sc.get("scope_user") or "owner"),
                        str(sc.get("scope_agent") or "agent"),
                        str(sc.get("scope_session") or ""),
                        str(sc.get("scope_node") or spore.get("origin_node") or ""),
                        str(sc.get("fact_kind") or "state"),
                        str(sc.get("polarity") or "STATE"),
                        str(sc.get("entities_json") or "[]"),
                        float(sc.get("created_at") or time.time()),
                    ),
                )

            for e in spore.get("edges") or []:
                if not isinstance(e, dict) or not e.get("edge_id"):
                    continue
                eid = str(e["edge_id"])
                ex = conn.execute("SELECT edge_id, status FROM memory_edges WHERE edge_id = ?", (eid,)).fetchone()
                if ex is None:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO memory_edges (
                            edge_id, repo_key, scope_user, src_entity, rel, dst_entity,
                            polarity, memory_id, status, superseded_by_edge, superseded_by_memory,
                            valid_from, valid_to, confidence, origin_node, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            eid,
                            str(e.get("repo_key") or "global"),
                            str(e.get("scope_user") or "owner"),
                            str(e.get("src_entity") or ""),
                            str(e.get("rel") or "related_to"),
                            str(e.get("dst_entity") or ""),
                            str(e.get("polarity") or "STATE"),
                            str(e.get("memory_id") or ""),
                            str(e.get("status") or "active"),
                            str(e.get("superseded_by_edge") or ""),
                            str(e.get("superseded_by_memory") or ""),
                            float(e.get("valid_from") or time.time()),
                            e.get("valid_to"),
                            float(e.get("confidence") or 1.0),
                            str(e.get("origin_node") or spore.get("origin_node") or ""),
                            float(e.get("created_at") or time.time()),
                        ),
                    )
                    edge_merged += 1
                    # Causal conflict resolution: newer active incoming edge supersedes older local non-veto edge
                    if e.get("status") == "active":
                        in_ts = float(e.get("valid_from") or time.time())
                        older = conn.execute(
                            """
                            SELECT le.edge_id, le.dst_entity, le.memory_id, lm.tier
                            FROM memory_edges le
                            LEFT JOIN memories lm ON lm.memory_id = le.memory_id
                            WHERE le.repo_key = ? AND le.scope_user = ?
                              AND le.src_entity = ? AND le.rel = ?
                              AND le.dst_entity != ? AND le.status = 'active'
                              AND le.valid_from < ? AND le.edge_id != ?
                            """,
                            (
                                str(e.get("repo_key") or "global"),
                                str(e.get("scope_user") or "owner"),
                                str(e.get("src_entity") or ""),
                                str(e.get("rel") or ""),
                                str(e.get("dst_entity") or ""),
                                in_ts,
                                eid,
                            ),
                        ).fetchall()
                        for oe in older:
                            if oe["tier"] == TIER_SOVEREIGN_VETO:
                                continue
                            conn.execute(
                                "UPDATE memory_edges SET status = 'superseded', valid_to = ?, superseded_by_edge = ?, superseded_by_memory = ? WHERE edge_id = ?",
                                (in_ts, eid, str(e.get("memory_id") or ""), oe["edge_id"]),
                            )
                            auto_superseded += 1

            for sh in spore.get("rule_shifts") or []:
                if not isinstance(sh, dict) or not sh.get("shift_id"):
                    continue
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO memory_rule_shifts (
                        shift_id, repo_key, src_entity, rel, old_dst, new_dst,
                        old_memory_id, new_memory_id, scope_user, scope_agent, shifted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(sh["shift_id"]),
                        str(sh.get("repo_key") or "global"),
                        str(sh.get("src_entity") or ""),
                        str(sh.get("rel") or ""),
                        str(sh.get("old_dst") or ""),
                        str(sh.get("new_dst") or ""),
                        str(sh.get("old_memory_id") or ""),
                        str(sh.get("new_memory_id") or ""),
                        str(sh.get("scope_user") or "owner"),
                        str(sh.get("scope_agent") or "agent"),
                        float(sh.get("shifted_at") or time.time()),
                    ),
                )
                if cur.rowcount:
                    shift_merged += 1

            conn.commit()
            if mem_merged or edge_merged or shift_merged:
                self.cortex._bump_version()

        return {
            "ok": True,
            "origin_node": spore.get("origin_node", ""),
            "blake2s_verified": bool(expected_dg),
            "memories_merged": mem_merged,
            "edges_merged": edge_merged,
            "shifts_merged": shift_merged,
            "auto_superseded": auto_superseded,
        }

    def sync_with_mesh(self, *, since_ts: float = 0.0, timeout_s: float = 10.0) -> dict[str, Any]:
        """Bidirectional 1-RTT Memory Spore delta sync across all reachable federated Mycelium peers."""
        mm = self._mycelium
        if mm is None:
            return {"ok": False, "error": "mycelium_not_attached", "peers_synced": []}
        if getattr(mm, "mode", "island") != "federated":
            return {"ok": False, "error": f"mesh_mode_not_federated:{getattr(mm, 'mode', 'island')}", "peers_synced": []}

        local_spore = self.export_spore(since_ts=since_ts)
        payload = json.dumps({"spore": local_spore, "since_ts": since_ts}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if hasattr(mm, "_auth_headers"):
            headers.update(mm._auth_headers())

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        synced: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        for peer in mm.list_peers() if hasattr(mm, "list_peers") else []:
            pname = str(peer.get("name") or "peer")
            done_peer = False
            last_err = ""
            for ep in peer.get("endpoints") or []:
                try:
                    req = urllib.request.Request(f"{ep}/v1/memory/sync-spore", data=payload, headers=headers, method="POST")
                    with opener.open(req, timeout=timeout_s) as r:
                        resp = json.loads(r.read().decode("utf-8", errors="replace"))
                    if resp.get("ok"):
                        pulled = None
                        if isinstance(resp.get("reciprocal_spore"), dict):
                            pulled = self.ingest_spore(resp["reciprocal_spore"])
                        synced.append(
                            {
                                "peer": pname,
                                "pushed": resp.get("ingested"),
                                "pulled": pulled,
                            }
                        )
                        done_peer = True
                        break
                    last_err = str(resp.get("error") or "sync_failed")
                except Exception as exc:
                    last_err = str(exc)[:120]
            if not done_peer:
                failed.append({"peer": pname, "error": last_err or "unreachable"})

        return {
            "ok": True,
            "node": self._node_name,
            "local_memories_sent": len(local_spore.get("memories") or []),
            "local_edges_sent": len(local_spore.get("edges") or []),
            "peers_synced": synced,
            "peers_unreachable": failed,
        }

    def status(self) -> dict[str, Any]:
        """Return compact Chrono-Mnemosyne graph telemetry."""
        self.ensure_schema()
        with self.cortex._lock:
            conn = self.cortex._conn
            ecnt = conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN status='active' THEN 1 ELSE 0 END), 0) AS active, COALESCE(SUM(CASE WHEN status='superseded' THEN 1 ELSE 0 END), 0) AS superseded FROM memory_edges"
            ).fetchone()
            scnt = conn.execute("SELECT COUNT(*) AS cnt FROM memory_rule_shifts").fetchone()
            ucnt = conn.execute("SELECT COUNT(DISTINCT scope_user) AS users, COUNT(DISTINCT scope_agent) AS agents FROM memory_scopes").fetchone()
            fts_cnt = conn.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0] if self._fts_available else 0
            recent_shifts = [
                dict(r)
                for r in conn.execute("SELECT * FROM memory_rule_shifts ORDER BY shifted_at DESC LIMIT 5").fetchall()
            ]
        base = self.cortex.status()
        return {
            "ok": True,
            "engine": "CHIMERA Chrono-Mnemosyne (Mem0++ Zero-LLM Bi-Temporal Graph)",
            "node": self._node_name,
            "fts5_available": self._fts_available,
            "fts5_indexed": int(fts_cnt),
            "memories_total": base.get("total_memories", 0),
            "memories_active": base.get("active_memories", 0),
            "edges_total": int(ecnt["total"]) if ecnt else 0,
            "edges_active": int(ecnt["active"]) if ecnt else 0,
            "edges_superseded": int(ecnt["superseded"]) if ecnt else 0,
            "rule_shifts_total": int(scnt["cnt"]) if scnt else 0,
            "distinct_users": int(ucnt["users"]) if ucnt else 0,
            "distinct_agents": int(ucnt["agents"]) if ucnt else 0,
            "recent_rule_shifts": recent_shifts,
            "mesh_attached": self._mycelium is not None,
            "kioxia_attached": self._kioxia_index_sink is not None,
            "zero_llm": True,
        }
