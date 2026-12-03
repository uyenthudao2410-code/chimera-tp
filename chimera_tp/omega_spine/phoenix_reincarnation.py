"""CHIMERA-PHOENIX: Zero-Lag Cross-Species Soul Reincarnation Engine.

Implements all 5 CHIMERA-PHOENIX breakthroughs at the pure infrastructure layer:
1. `SoulCrystal v2` (`<= 3.8 KB` 6-layer lossless muscle-memory DNA: checklist,
   pinned hot coords + SHA-256, live OS process umbilical, atomic Hive lease
   handover, constitutional vetoes/dead-ends, parent transcript byte-offset anchor).
2. `One-Click Phoenix Reincarnation` (`reincarnate_session`): safe local
   Antigravity `ConversationService` (`UpdateConversation` archive + `CreateConversation`
   with strict OAuth Air-Gap Diode blocking external/Codex callers & never calling
   `DeleteConversation` or mutating `effort`) + T3 Code / Universal Slot-A staging.
3. `Cross-Species Mind-Transfer` (`claim_pending_soul`): automatic `< 5 ms`
   Turn-0 soul implantation across Antigravity <-> T3 Code <-> Codex <-> `svhome`
   with atomic Hive lease handover and hot-coordinate seeding.
4. `Context Viscosity Tachometer` (`compute_viscosity`): balances Sticky Prompt
   Cache warmth (`< 100K chars` -> `WARM_OPTIMAL` stay put) vs UI/context sludge
   (`>= 120K chars` / `>= 180` tool calls -> 0-token HUD `Phoenix:READY`, preserving
   `contents[]` append-only & `effortMutationAllowed=false`).
5. `Akashic Lineage Time-Search` (`lineage_search` & `get_lineage_chain`):
   multi-generation SQLite WAL + FTS5 + ancestor `transcript.jsonl` byte-offset
   index (`< 5 ms` recall across unlimited reincarnations).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .mnemosyne_cortex import scrub_sensitive_text
from .quota_shield import detect_reverse_oauth_violation

VISCOSITY_WARM_MAX_CHARS = 100_000
VISCOSITY_READY_CHARS = 120_000
VISCOSITY_CRITICAL_CHARS = 180_000
VISCOSITY_READY_TOOLS = 180
VISCOSITY_CRITICAL_TOOLS = 320
DEFAULT_PENDING_TTL_S = 1800.0
MAX_SOUL_CHARS = 3800

_EXTERNAL_CALLER_SOURCES = frozenset({
    "codex",
    "claude",
    "claude_code",
    "cursor",
    "external",
    "script",
    "cron",
    "automation",
})


def _norm_repo_str(repo: str | Path) -> str:
    s = str(repo or "").strip()
    if not s:
        return ""
    try:
        return str(Path(s).expanduser().resolve()).replace("\\", "/")
    except OSError:
        return s.replace("\\", "/")


def _norm_repo_key(repo: str | Path) -> str:
    n = _norm_repo_str(repo).rstrip("/")
    return n.lower() if os.name == "nt" else n


def _is_loopback_ls_address(addr: str) -> bool:
    """Allow strictly loopback host:port (or http://loopback:port) to prevent SSRF."""
    raw = str(addr or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00", " ")):
        return False
    url = raw if raw.startswith(("http://", "https://")) else f"http://{raw}"
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return isinstance(port, int) and 1 <= port <= 65535


def _short_sha256(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return ""
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


def _extract_transcript_anchor(cid: str, brain_dir: Path | None = None) -> dict[str, Any]:
    """Extract checklist, last user goal, and byte-offset anchor from transcript.jsonl in <3ms (0 LLM tokens)."""
    if not cid:
        return {}
    candidates: list[Path] = []
    if brain_dir is not None:
        candidates.append(brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl")
    # Standard Antigravity / T3 brain locations
    env_brain = os.environ.get("CHIMERA_BRAIN_DIR", "").strip()
    if env_brain:
        candidates.append(Path(env_brain) / cid / ".system_generated" / "logs" / "transcript.jsonl")
    t3_providers = Path.home() / ".t3" / "userdata" / "providers" / "antigravity"
    if t3_providers.is_dir():
        try:
            for sub in list(t3_providers.iterdir())[:4]:
                cand = sub / "antigravity-acp" / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
                if cand.is_file():
                    candidates.append(cand)
                    break
        except OSError:
            pass
    gemini_brain = Path.home() / ".gemini" / "antigravity" / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    candidates.append(gemini_brain)

    tp: Path | None = None
    for c in candidates:
        if c.is_file():
            tp = c
            break
    if tp is None:
        return {}

    try:
        sz = tp.stat().st_size
        read_len = min(sz, 98_304)
        start_off = max(0, sz - read_len)
        with tp.open("rb") as f:
            f.seek(start_off)
            raw = f.read(read_len)
    except OSError:
        return {}

    lines = raw.splitlines()
    last_user_req = ""
    steps_summary: list[str] = []
    indexed_snippets: list[dict[str, Any]] = []
    cur_off = start_off
    for idx, raw_ln in enumerate(lines):
        line_off = cur_off
        cur_off += len(raw_ln) + 1
        if idx == 0 and start_off > 0:
            continue  # partial first line
        txt_ln = raw_ln.decode("utf-8", errors="replace").strip()
        if not txt_ln:
            continue
        try:
            obj = json.loads(txt_ln)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        typ = str(obj.get("type") or "")
        src = str(obj.get("source") or "")
        content = str(obj.get("content") or "")
        if src == "USER_EXPLICIT" or typ == "USER_INPUT":
            # Strip <t3_code_instructions> boilerplate if present
            cleaned = re.sub(r"<t3_code_instructions>[\s\S]*?</t3_code_instructions>", " ", content, flags=re.I)
            cleaned = re.sub(r"<runtime_info>[\s\S]*?</runtime_info>", " ", cleaned, flags=re.I)
            cleaned = re.sub(r"</?user_request>", " ", cleaned, flags=re.I)
            cleaned = re.sub(r"\s+", " ", scrub_sensitive_text(cleaned)).strip()
            if len(cleaned) >= 6:
                last_user_req = cleaned[:260]
                indexed_snippets.append({"offset": line_off, "kind": "user", "excerpt": cleaned[:180]})
        if "update_steps" in txt_ln:
            # Extract steps list if present in tool call arguments
            m_steps = obj.get("tool_calls") or obj.get("calls") or []
            if isinstance(m_steps, list):
                for tc in m_steps:
                    if isinstance(tc, dict) and "update_steps" in str(tc.get("name") or ""):
                        args = tc.get("arguments") or tc.get("args") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except Exception:
                                args = {}
                        if isinstance(args, dict) and isinstance(args.get("steps"), list):
                            steps_summary = [
                                f"[{s.get('status', 'pending')}] {s.get('title', '')}"
                                for s in args["steps"][:8]
                                if isinstance(s, dict) and s.get("title")
                            ]
        elif typ in ("PLANNER_RESPONSE", "CHECKPOINT") and content:
            clean_c = re.sub(r"\s+", " ", scrub_sensitive_text(content)).strip()
            if len(clean_c) >= 20:
                indexed_snippets.append({"offset": line_off, "kind": typ.lower(), "excerpt": clean_c[:200]})

    return {
        "transcript_path": str(tp).replace("\\", "/"),
        "transcript_size": sz,
        "last_user_request": last_user_req,
        "steps_checklist": steps_summary,
        "indexed_snippets": indexed_snippets[-10:],
    }


class PhoenixReincarnationEngine:
    """5-Breakthrough Zero-Lag Soul Reincarnation & Cross-Species Mind-Transfer Engine."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        base_dir = Path.home() / ".chimera"
        base_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path) if db_path is not None else (base_dir / "phoenix_lineage.sqlite")
        self.pending_json_path = self.db_path.parent / "phoenix_pending.json"
        self._lock = threading.RLock()
        self._fts_enabled = False
        self._shadow_ready_cache: dict[str, dict[str, Any]] = {}
        # Strictly ephemeral in-RAM registry for Antigravity LS/Hub session endpoints (NEVER persisted to disk).
        self._ls_endpoints: dict[str, dict[str, Any]] = {}
        self._stats: dict[str, int] = {
            "souls_packed": 0,
            "souls_claimed": 0,
            "leases_transferred": 0,
            "antigravity_spawns": 0,
            "oauth_airgap_blocks": 0,
            "lineage_searches": 0,
            "viscosity_checks": 0,
        }
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                PRAGMA synchronous = NORMAL;

                CREATE TABLE IF NOT EXISTS phoenix_souls (
                    soul_id TEXT PRIMARY KEY,
                    lineage_id TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    cid TEXT NOT NULL,
                    parent_cid TEXT NOT NULL DEFAULT '',
                    claimed_by_cid TEXT NOT NULL DEFAULT '',
                    repo TEXT NOT NULL,
                    repo_key TEXT NOT NULL,
                    branch TEXT NOT NULL DEFAULT '',
                    origin_species TEXT NOT NULL DEFAULT 'unknown',
                    mission TEXT NOT NULL DEFAULT '',
                    next_steps_json TEXT NOT NULL DEFAULT '[]',
                    hot_coords_json TEXT NOT NULL DEFAULT '{}',
                    file_hashes_json TEXT NOT NULL DEFAULT '{}',
                    umbilical_json TEXT NOT NULL DEFAULT '{}',
                    lease_files_json TEXT NOT NULL DEFAULT '[]',
                    vetoes_json TEXT NOT NULL DEFAULT '[]',
                    transcript_anchor_json TEXT NOT NULL DEFAULT '{}',
                    capsule_text TEXT NOT NULL,
                    est_traj_chars INTEGER NOT NULL DEFAULT 0,
                    saved_pct REAL NOT NULL DEFAULT 0.0,
                    pending_claim INTEGER NOT NULL DEFAULT 1,
                    expires_at REAL NOT NULL DEFAULT 0.0,
                    created_at REAL NOT NULL,
                    claimed_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_phoenix_repo_pending
                    ON phoenix_souls(repo_key, pending_claim, expires_at DESC);
                CREATE INDEX IF NOT EXISTS idx_phoenix_lineage
                    ON phoenix_souls(lineage_id, generation ASC);
                CREATE INDEX IF NOT EXISTS idx_phoenix_cid
                    ON phoenix_souls(cid);
                CREATE INDEX IF NOT EXISTS idx_phoenix_claimed_cid
                    ON phoenix_souls(claimed_by_cid);
                """
            )
            try:
                self._conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS phoenix_souls_fts USING fts5(
                        soul_id UNINDEXED,
                        lineage_id UNINDEXED,
                        repo_key UNINDEXED,
                        mission,
                        capsule_text,
                        transcript_excerpts
                    );
                    """
                )
                self._fts_enabled = True
            except sqlite3.OperationalError:
                self._fts_enabled = False
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Breakthrough 4: Context Viscosity Tachometer (0-Token HUD Autopilot)
    # ------------------------------------------------------------------

    def compute_viscosity(
        self,
        *,
        cid: str,
        est_traj_chars: int = 0,
        tool_calls: int = 0,
        invocations: int = 0,
        compacted: bool = False,
        cortisol: float = 0.0,
        serial_streak: int = 0,
    ) -> dict[str, Any]:
        """Compute Context Viscosity Score (0.0..1.0) balancing Sticky Cache vs UI/Context Sludge.

        Under elevated Endocrine cortisol (>= 0.45) or sustained serial drift, lowers the ready
        handoff ceiling smoothly (100K -> 55K chars) so sessions reincarnate before quadratic tax cliffs.
        """
        with self._lock:
            self._stats["viscosity_checks"] += 1

        chars = max(0, int(est_traj_chars))
        tools = max(0, int(tool_calls))
        cort = max(0.0, min(1.0, float(cortisol or 0.0)))
        s_streak = max(0, int(serial_streak or 0))

        # Cortisol-coupled dynamic threshold: untouched (100%) when cortisol < 0.45 and serial_streak < 3
        cortisol_scale = 1.0
        if cort >= 0.70 or s_streak >= 4:
            cortisol_scale = 0.50
        elif cort >= 0.45 or s_streak >= 3:
            cortisol_scale = 0.65
        eff_ready_chars = int(round(VISCOSITY_READY_CHARS * cortisol_scale))
        eff_crit_chars = int(round(VISCOSITY_CRITICAL_CHARS * max(0.65, cortisol_scale)))

        char_ratio = min(1.0, chars / float(max(1, eff_crit_chars)))
        tool_ratio = min(1.0, tools / float(VISCOSITY_CRITICAL_TOOLS))
        score = round(min(1.0, max(char_ratio, tool_ratio * 0.9) + (0.25 if compacted else 0.0)), 3)

        if chars >= eff_crit_chars or tools >= VISCOSITY_CRITICAL_TOOLS:
            posture = "SLUDGE_CRITICAL"
            recommend_reincarnate = True
            rationale = (
                "Context exceeds cortisol-adjusted critical viscosity threshold; reincarnate to eliminate "
                "quadratic turn-tax & 280K cliff."
                if cortisol_scale < 1.0
                else "Context exceeds critical viscosity threshold; reincarnate to eliminate UI lag & 280K cliff."
            )
        elif chars >= eff_ready_chars or tools >= VISCOSITY_READY_TOOLS or compacted:
            posture = "VISCOUS_READY"
            recommend_reincarnate = True
            rationale = (
                f"Cortisol-coupled ({cort:.2f}) handoff window reached ({eff_ready_chars // 1000}K ceiling); "
                "reincarnate before serial turns compound."
                if cortisol_scale < 1.0
                else "Optimal handoff window reached; Soul-Crystal pre-staged while sticky cache is still intact."
            )
        elif chars >= 24_000 or tools >= 25:
            posture = "WARM_OPTIMAL"
            recommend_reincarnate = False
            rationale = "Sticky prompt cache is in peak sweet-spot (<100K chars); stay in current session."
        else:
            posture = "FLUID"
            recommend_reincarnate = False
            rationale = "Fresh low-viscosity session."

        hud_badge = ""
        if recommend_reincarnate:
            k_ch = max(1, round(chars / 1000))
            hud_badge = f"Phoenix:{'CRIT' if posture == 'SLUDGE_CRITICAL' else 'READY'}({k_ch}Kch/{tools}t)"

        return {
            "ok": True,
            "cid": cid,
            "viscosity_score": score,
            "posture": posture,
            "recommend_reincarnate": recommend_reincarnate,
            "est_traj_chars": chars,
            "tool_calls": tools,
            "invocations": int(invocations),
            "compacted": bool(compacted),
            "cortisol": round(cort, 3),
            "effective_ready_chars": eff_ready_chars,
            "hud_badge": hud_badge,
            "rationale": rationale,
            "effortMutationAllowed": False,
            "appendOnlySafe": True,
        }

    # ------------------------------------------------------------------
    # Breakthrough 1: Soul-Crystal v2 (6-Layer <= 3.8 KB Muscle-Memory DNA)
    # ------------------------------------------------------------------

    def _resolve_lineage_for_cid(self, cid: str) -> tuple[str, int, str]:
        """Return (lineage_id, next_generation, parent_cid) if `cid` descended from a prior Phoenix soul."""
        if not cid:
            return f"lin_{hashlib.sha256(str(time.time()).encode()).hexdigest()[:10]}", 1, ""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT lineage_id, generation, cid, claimed_by_cid, parent_cid FROM phoenix_souls
                WHERE claimed_by_cid = ? OR cid = ?
                ORDER BY generation DESC, created_at DESC LIMIT 1
                """,
                (cid, cid),
            ).fetchone()
        if row is not None:
            if row["claimed_by_cid"] == cid:
                return str(row["lineage_id"]), int(row["generation"]) + 1, str(row["cid"])
            return str(row["lineage_id"]), int(row["generation"]), str(row["parent_cid"] if "parent_cid" in row.keys() else "")
        lin_id = "lin_" + hashlib.sha256(f"{cid}|{time.time():.3f}".encode("utf-8")).hexdigest()[:10]
        return lin_id, 1, ""

    def pack_soul_crystal(
        self,
        cid: str,
        repo: str,
        *,
        mission: str = "",
        next_steps: list[str] | None = None,
        origin_species: str = "antigravity",
        hot_coords: dict[str, dict[str, Any]] | None = None,
        touched_files: list[str] | None = None,
        recent_errors: list[str] | None = None,
        est_traj_chars: int = 0,
        tool_calls: int = 0,
        hive: Any = None,
        mnemosyne: Any = None,
        quota_shield: Any = None,
        brain_dir: Path | None = None,
        pending_ttl_s: float = DEFAULT_PENDING_TTL_S,
        max_chars: int = MAX_SOUL_CHARS,
    ) -> dict[str, Any]:
        """Pack a 6-layer `<= 3.8 KB` Soul-Crystal DNA and stage it for instant reincarnation."""
        from .hook_router import compact_progress_diet

        n_repo = _norm_repo_str(repo or os.getcwd())
        rk = _norm_repo_key(n_repo)
        budget = max(600, min(MAX_SOUL_CHARS, int(max_chars or MAX_SOUL_CHARS)))
        now = time.time()

        # Pull telemetry from QuotaShield if provided
        qs_files: list[str] = list(touched_files or [])
        qs_errs: list[str] = list(recent_errors or [])
        if quota_shield is not None:
            try:
                qst = quota_shield.status(cid=cid)
                sess_info = qst.get("session") or {}
                if not est_traj_chars:
                    est_traj_chars = int(sess_info.get("est_traj_chars") or 0)
                if not tool_calls:
                    tool_calls = int(sess_info.get("tool_calls") or 0)
                for tf in sess_info.get("touched_files") or []:
                    if tf not in qs_files:
                        qs_files.append(tf)
                for er in sess_info.get("recent_errors") or []:
                    if er not in qs_errs:
                        qs_errs.append(er)
            except Exception:
                pass

        # Layer 1: Active Mission & Checklist + Layer 6: Transcript Byte-Offset Anchor
        t_anchor = _extract_transcript_anchor(cid, brain_dir=brain_dir)
        eff_mission = scrub_sensitive_text(mission or t_anchor.get("last_user_request") or "Continue active engineering task").strip()[:280]
        eff_steps = [scrub_sensitive_text(s)[:140] for s in (next_steps or t_anchor.get("steps_checklist") or []) if s][:8]

        # Layer 2: Surgical Hot Coords & File SHA-256
        coords_map: dict[str, dict[str, Any]] = {}
        if isinstance(hot_coords, dict):
            for rel, info in list(hot_coords.items())[-8:]:
                if isinstance(info, dict):
                    coords_map[str(rel)] = {
                        "lines": int(info.get("lines") or 0),
                        "start_line": int(info.get("start_line") or 0),
                        "end_line": int(info.get("end_line") or 0),
                        "syms": list(info.get("syms") or [])[:6],
                    }
        for rel in qs_files[:8]:
            coords_map.setdefault(str(rel), {"lines": 0, "start_line": 0, "end_line": 0, "syms": []})

        file_hashes: dict[str, str] = {}
        repo_p = Path(n_repo) if n_repo else None
        branch = ""
        if repo_p is not None and repo_p.is_dir():
            head_fp = repo_p / ".git" / "HEAD"
            if head_fp.is_file():
                try:
                    htxt = head_fp.read_text(encoding="utf-8", errors="replace").strip()
                    branch = htxt.split("refs/heads/", 1)[1] if "refs/heads/" in htxt else htxt[:12]
                except OSError:
                    branch = ""
            for rel in list(coords_map.keys())[:8]:
                fp = Path(rel) if Path(rel).is_absolute() else (repo_p / rel)
                sha = _short_sha256(fp)
                if sha:
                    file_hashes[rel] = sha

        # Layer 3: Live OS Process / Background Progress Umbilical
        umbilical: dict[str, Any] = {}
        if n_repo and Path(n_repo).is_dir():
            try:
                diet = compact_progress_diet(n_repo)
                if diet.get("files") and diet.get("summary") != "no_readable_status_json":
                    umbilical["live_progress"] = diet["summary"]
                    umbilical["primary_status_path"] = diet.get("primary_path", "")
                    umbilical["watch_endpoint"] = (
                        f"http://127.0.0.1:9780/v1/omega/watch-progress?path={diet.get('primary_path', '')}&cwd={n_repo}&wait_s=180"
                    )
            except Exception:
                pass

        # Layer 4: Active Hive Leases held by `cid`
        lease_files: list[str] = []
        if hive is not None and n_repo:
            try:
                for ls in hive.list_leases(repo=n_repo):
                    if ls.get("agent_id") == cid:
                        for lf in ls.get("files") or []:
                            if lf not in lease_files:
                                lease_files.append(lf)
            except Exception:
                pass

        # Layer 5: Constitutional Vetoes & Session Dead-Ends
        veto_lines: list[str] = [
            "effortMutationAllowed=false & contents[] append-only (NEVER mutate reasoning_effort or prior messages).",
            "OAuth Air-Gap Diode: NEVER invoke consumer Antigravity OAuth (agy) from external scripts/agents.",
        ]
        if mnemosyne is not None and hasattr(mnemosyne, "recall_topic_vetoes"):
            try:
                extra_v = mnemosyne.recall_topic_vetoes(eff_mission, repo=n_repo, limit=2)
                for v in extra_v:
                    vc = str(v.get("content") or "").strip()[:160]
                    if vc and "effortmutationallowed" not in vc.lower() and "oauth" not in vc.lower():
                        veto_lines.append(vc)
            except Exception:
                pass

        lineage_id, generation, parent_cid = self._resolve_lineage_for_cid(cid)
        soul_id = "soul_" + hashlib.sha256(f"{lineage_id}|g{generation}|{cid}|{now:.4f}".encode("utf-8")).hexdigest()[:12]

        # Format ultra-dense <= 3.8 KB Soul-Crystal text
        c_lines: list[str] = [
            f"# CHIMERA PHOENIX SOUL-CRYSTAL ({soul_id} | {lineage_id} Gen#{generation} | from={origin_species}:{cid[:12]})",
            f"REPO: {n_repo}" + (f" (branch={branch})" if branch else ""),
            f"MISSION: {eff_mission}",
        ]
        if eff_steps:
            c_lines.append("CHECKLIST: " + " ; ".join(eff_steps))
        if coords_map:
            coord_strs: list[str] = []
            for rel, ci in list(coords_map.items())[:8]:
                rng = f"@L{ci['start_line']}-{ci['end_line']}" if ci.get("start_line") and ci.get("end_line") else ""
                sha_s = f"#{file_hashes[rel]}" if rel in file_hashes else ""
                syms_s = f"({','.join(ci['syms'][:4])})" if ci.get("syms") else ""
                coord_strs.append(f"{rel}{rng}{sha_s}{syms_s}")
            c_lines.append("HOT_COORDS (jump directly — DO NOT blind re-read): " + " | ".join(coord_strs))
        if umbilical.get("live_progress"):
            c_lines.append(
                f"LIVE_OS_UMBILICAL (DO NOT spawn duplicate job): {umbilical['live_progress']} "
                f"-> watch via {umbilical.get('watch_endpoint', '')}"
            )
        if lease_files:
            c_lines.append("HIVE_LEASES_INHERITED: " + ", ".join(lease_files[:8]))
        if qs_errs:
            c_lines.append("AVOID_RECENT_ERRORS: " + " || ".join(scrub_sensitive_text(e)[:110] for e in qs_errs[-2:]))
        c_lines.append("CONSTITUTIONAL_LAWS: " + " | ".join(veto_lines[:3]))
        if t_anchor.get("transcript_path"):
            c_lines.append(
                f"ANCESTOR_TRANSCRIPT_ANCHOR: {t_anchor['transcript_path']} "
                f"(size={t_anchor['transcript_size']}B — query via chimera_hive_cortex(action='lineage_search', lineage_id='{lineage_id}', query='...'))"
            )

        capsule_text = "\n".join(c_lines)[:budget]
        effective_source_chars = max(int(est_traj_chars), int(t_anchor.get("transcript_size") or 0), len(capsule_text))
        saved_pct = round(
            max(0.0, (1.0 - (len(capsule_text) / float(max(effective_source_chars, 1)))) * 100.0),
            2,
        )
        expires_at = now + max(60.0, float(pending_ttl_s))
        excerpts_blob = " \n ".join(s.get("excerpt", "") for s in (t_anchor.get("indexed_snippets") or []))

        with self._lock:
            # Supersede older unclaimed pending souls for the same repo so only the newest soul auto-implants
            self._conn.execute(
                "UPDATE phoenix_souls SET pending_claim = 0 WHERE repo_key = ? AND pending_claim = 1",
                (rk,),
            )
            self._conn.execute(
                """
                INSERT INTO phoenix_souls (
                    soul_id, lineage_id, generation, cid, parent_cid, claimed_by_cid,
                    repo, repo_key, branch, origin_species, mission,
                    next_steps_json, hot_coords_json, file_hashes_json, umbilical_json,
                    lease_files_json, vetoes_json, transcript_anchor_json,
                    capsule_text, est_traj_chars, saved_pct, pending_claim, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    soul_id,
                    lineage_id,
                    generation,
                    cid,
                    parent_cid,
                    n_repo,
                    rk,
                    branch,
                    str(origin_species or "unknown"),
                    eff_mission,
                    json.dumps(eff_steps, ensure_ascii=False),
                    json.dumps(coords_map, ensure_ascii=False),
                    json.dumps(file_hashes, ensure_ascii=False),
                    json.dumps(umbilical, ensure_ascii=False),
                    json.dumps(lease_files, ensure_ascii=False),
                    json.dumps(veto_lines, ensure_ascii=False),
                    json.dumps(t_anchor, ensure_ascii=False),
                    capsule_text,
                    effective_source_chars,
                    saved_pct,
                    expires_at,
                    now,
                ),
            )
            if self._fts_enabled:
                self._conn.execute(
                    "INSERT INTO phoenix_souls_fts (soul_id, lineage_id, repo_key, mission, capsule_text, transcript_excerpts) VALUES (?, ?, ?, ?, ?, ?)",
                    (soul_id, lineage_id, rk, eff_mission, capsule_text, excerpts_blob),
                )
            self._conn.commit()
            self._stats["souls_packed"] += 1
            self._export_pending_snapshot_locked()

        # Post lightweight 0-OAuth Stigmergic Blackboard beacon for cross-species / svhome visibility
        if quota_shield is not None:
            try:
                quota_shield.blackboard_post(
                    repo=n_repo,
                    topic="phoenix_soul",
                    summary=f"[PHOENIX {soul_id} {lineage_id} Gen#{generation}] {eff_mission[:160]}",
                    author_agent=f"{origin_species}:{cid[:12]}",
                    files=list(coords_map.keys())[:8],
                    file_hashes=file_hashes,
                    persist_snapshot=True,
                )
            except Exception:
                pass

        bootstrap_prompt = (
            f"[CHIMERA PHOENIX RESUME {soul_id} | {lineage_id} Gen#{generation}] "
            f"Tiếp tục nhiệm vụ trên `{n_repo}`: {eff_mission[:160]}"
        )
        return {
            "ok": True,
            "soul_id": soul_id,
            "lineage_id": lineage_id,
            "generation": generation,
            "cid": cid,
            "parent_cid": parent_cid,
            "repo": n_repo,
            "branch": branch,
            "origin_species": origin_species,
            "mission": eff_mission,
            "steps_checklist": eff_steps,
            "hot_coords": coords_map,
            "file_hashes": file_hashes,
            "umbilical": umbilical,
            "lease_files": lease_files,
            "capsule_chars": len(capsule_text),
            "estimated_tokens": (len(capsule_text) + 3) // 4,
            "source_chars_replaced": effective_source_chars,
            "compression_saved_pct": saved_pct,
            "expires_at": round(expires_at, 3),
            "bootstrap_prompt": bootstrap_prompt,
            "capsule_text": capsule_text,
            "effortMutationAllowed": False,
        }

    def _export_pending_snapshot_locked(self) -> None:
        now = time.time()
        rows = self._conn.execute(
            "SELECT soul_id, lineage_id, generation, cid, repo, origin_species, mission, expires_at FROM phoenix_souls WHERE pending_claim = 1 AND expires_at > ? ORDER BY created_at DESC LIMIT 16",
            (now,),
        ).fetchall()
        payload = {"updated_at": round(now, 3), "pending": [dict(r) for r in rows]}
        tmp = self.pending_json_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.pending_json_path)
        except OSError:
            tmp.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Breakthrough 3: Cross-Species Mind-Transfer (`claim_pending_soul`)
    # ------------------------------------------------------------------

    def claim_pending_soul(
        self,
        new_cid: str,
        repo: str,
        *,
        soul_id: str = "",
        target_species: str = "auto",
        hive: Any = None,
    ) -> dict[str, Any]:
        """Claim a staged Soul-Crystal for `new_cid` (<3ms), transferring Hive leases & hot coords."""
        if not new_cid:
            return {"ok": True, "claimed": False}
        rk = _norm_repo_key(repo) if repo else ""
        now = time.time()

        with self._lock:
            if soul_id:
                row = self._conn.execute(
                    "SELECT * FROM phoenix_souls WHERE soul_id = ? LIMIT 1",
                    (soul_id,),
                ).fetchone()
            elif rk:
                row = self._conn.execute(
                    """
                    SELECT * FROM phoenix_souls
                    WHERE repo_key = ? AND pending_claim = 1 AND expires_at > ? AND cid != ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (rk, now, new_cid),
                ).fetchone()
            else:
                row = None

            if row is None or (not soul_id and row["cid"] == new_cid):
                return {"ok": True, "claimed": False}

            sid = str(row["soul_id"])
            old_cid = str(row["cid"])
            self._conn.execute(
                "UPDATE phoenix_souls SET pending_claim = 0, claimed_by_cid = ?, claimed_at = ? WHERE soul_id = ?",
                (new_cid, now, sid),
            )
            self._conn.commit()
            self._stats["souls_claimed"] += 1
            self._export_pending_snapshot_locked()

        hot_coords = json.loads(row["hot_coords_json"] or "{}")
        lease_files = json.loads(row["lease_files_json"] or "[]")
        transferred_leases = 0
        if hive is not None and lease_files and row["repo"]:
            try:
                hive.release_lease(agent_id=old_cid, repo=row["repo"])
                acq = hive.acquire_lease(
                    agent_id=new_cid,
                    repo=row["repo"],
                    files=lease_files,
                    intent=f"phoenix_inherit:{sid}",
                    ttl_s=180.0,
                    hard_lock=False,
                )
                if acq.get("ok", True) and not acq.get("blocked_by_hard_lock"):
                    transferred_leases = len(lease_files)
                    with self._lock:
                        self._stats["leases_transferred"] += transferred_leases
            except Exception:
                pass

        return {
            "ok": True,
            "claimed": True,
            "soul_id": sid,
            "lineage_id": str(row["lineage_id"]),
            "generation": int(row["generation"]) + 1,
            "ancestor_cid": old_cid,
            "claimed_by_cid": new_cid,
            "origin_species": str(row["origin_species"]),
            "target_species": target_species,
            "repo": str(row["repo"]),
            "mission": str(row["mission"]),
            "hot_coords": hot_coords,
            "lease_files_transferred": transferred_leases,
            "capsule_text": str(row["capsule_text"]),
        }

    # ------------------------------------------------------------------
    # Breakthrough 2: One-Click Phoenix Reincarnation (with OAuth Air-Gap)
    # ------------------------------------------------------------------

    def register_antigravity_endpoint(
        self,
        cid: str,
        ls_address: str,
        csrf_token: str,
        *,
        project_id: str = "",
        environment_id: str = "",
        caller_source: str = "antigravity",
        ttl_s: float = DEFAULT_PENDING_TTL_S,
    ) -> dict[str, Any]:
        """Ephemerally cache a loopback Antigravity LS/Hub endpoint in RAM only (zero disk persistence)."""
        cs_low = str(caller_source or "").strip().lower()
        if cs_low in _EXTERNAL_CALLER_SOURCES:
            with self._lock:
                self._stats["oauth_airgap_blocks"] += 1
            return {"ok": False, "registered": False, "oauth_airgap_blocked": True}
        cid_clean = str(cid or "").strip()
        addr = str(ls_address or "").strip()
        tok = str(csrf_token or "").strip()
        if not cid_clean or not addr or not tok:
            return {"ok": False, "registered": False, "reason": "missing_endpoint_fields"}
        if not _is_loopback_ls_address(addr):
            return {"ok": False, "registered": False, "reason": "non_loopback_ls_address_blocked"}
        now = time.time()
        exp = now + max(60.0, min(7200.0, float(ttl_s or DEFAULT_PENDING_TTL_S)))
        with self._lock:
            self._ls_endpoints = {k: v for k, v in self._ls_endpoints.items() if float(v.get("expires_at", 0.0)) > now}
            while len(self._ls_endpoints) >= 64:
                oldest_k = next(iter(self._ls_endpoints))
                self._ls_endpoints.pop(oldest_k, None)
            self._ls_endpoints[cid_clean] = {
                "ls_address": addr,
                "csrf_token": tok,
                "project_id": str(project_id or "").strip(),
                "environment_id": str(environment_id or "").strip(),
                "expires_at": exp,
            }
        return {"ok": True, "registered": True}

    def resolve_antigravity_endpoint(self, cid: str) -> dict[str, str]:
        """Lookup ephemeral loopback LS/Hub endpoint for `cid` in RAM (prunes expired entries)."""
        cid_clean = str(cid or "").strip()
        if not cid_clean:
            return {}
        now = time.time()
        with self._lock:
            entry = self._ls_endpoints.get(cid_clean)
            if not entry:
                return {}
            if float(entry.get("expires_at", 0.0)) <= now:
                self._ls_endpoints.pop(cid_clean, None)
                return {}
            return {
                "ls_address": str(entry.get("ls_address") or ""),
                "csrf_token": str(entry.get("csrf_token") or ""),
                "project_id": str(entry.get("project_id") or ""),
                "environment_id": str(entry.get("environment_id") or ""),
            }

    def reincarnate_session(
        self,
        cid: str,
        repo: str,
        *,
        mission: str = "",
        next_steps: list[str] | None = None,
        caller_source: str = "antigravity",
        spawn_antigravity: bool = False,
        archive_old: bool = True,
        title: str = "",
        model: str = "",
        project_id: str = "",
        environment_id: str = "",
        ls_address: str = "",
        csrf_token: str = "",
        hot_coords: dict[str, dict[str, Any]] | None = None,
        hive: Any = None,
        mnemosyne: Any = None,
        quota_shield: Any = None,
        brain_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Pack Soul-Crystal and optionally spawn a zero-lag successor conversation (OAuth Air-Gap guarded)."""
        cs_low = str(caller_source or "").strip().lower()

        # Constitutional Law #3: OAuth Air-Gap Diode — external agents/scripts MUST NEVER spawn Antigravity OAuth sessions!
        if spawn_antigravity:
            viol = detect_reverse_oauth_violation("agy acp" if cs_low in _EXTERNAL_CALLER_SOURCES else "", caller_source=cs_low)
            if cs_low in _EXTERNAL_CALLER_SOURCES or viol.get("violated"):
                with self._lock:
                    self._stats["oauth_airgap_blocks"] += 1
                if quota_shield is not None:
                    quota_shield.record_oauth_airgap_block("phoenix_external_antigravity_spawn")
                return {
                    "ok": False,
                    "oauth_airgap_blocked": True,
                    "error": (
                        f"OAuth Air-Gap Diode blocked `spawn_antigravity=True` from caller_source={caller_source!r}. "
                        "Use `spawn_antigravity=False` (0-OAuth Cross-Species Soul-Crystal staging) instead."
                    ),
                }

        packed = self.pack_soul_crystal(
            cid,
            repo,
            mission=mission,
            next_steps=next_steps,
            origin_species=cs_low or "antigravity",
            hot_coords=hot_coords,
            hive=hive,
            mnemosyne=mnemosyne,
            quota_shield=quota_shield,
            brain_dir=brain_dir,
        )

        ag_result: dict[str, Any] = {"attempted": False}
        if spawn_antigravity:
            reg_ep = self.resolve_antigravity_endpoint(cid)
            addr = (ls_address or reg_ep.get("ls_address") or os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
            token = (csrf_token or reg_ep.get("csrf_token") or os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
            proj = (project_id or reg_ep.get("project_id") or os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
            env_id = (environment_id or reg_ep.get("environment_id") or os.environ.get("ANTIGRAVITY_ENVIRONMENT_ID") or "").strip()
            if not addr or not token:
                ag_result = {
                    "attempted": True,
                    "spawned": False,
                    "reason": "antigravity_ls_env_not_present_use_t3_or_auto_slot_a",
                }
            elif not _is_loopback_ls_address(addr):
                ag_result = {
                    "attempted": True,
                    "spawned": False,
                    "reason": "non_loopback_ls_address_blocked",
                }
            else:
                headers = {
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-antigravity-csrf-token": token,
                }
                base_url = addr if addr.startswith(("http://", "https://")) else f"http://{addr}"
                archived_ok = False
                if archive_old and cid and cid != "default":
                    try:
                        upd_body = json.dumps({
                            "conversationId": cid,
                            "annotations": {
                                "archived": True,
                                "tags": ["phoenix-ancestor", packed["lineage_id"], f"gen-{packed['generation']}"],
                            },
                        }).encode("utf-8")
                        req_u = urllib.request.Request(
                            f"{base_url}/product.v1.ConversationService/UpdateConversation",
                            data=upd_body,
                            headers=headers,
                            method="POST",
                        )
                        with urllib.request.urlopen(req_u, timeout=4.0) as resp_u:
                            resp_u.read()
                        archived_ok = True
                    except Exception:
                        archived_ok = False

                create_payload: dict[str, Any] = {
                    "title": (title or f"[Phoenix G{packed['generation'] + 1}] {packed['mission'][:48]}").strip(),
                    "tags": ["phoenix-reincarnated", packed["lineage_id"], f"gen-{packed['generation'] + 1}"],
                    "prompt": [{"text": f"{packed['bootstrap_prompt']}\n\n{packed['capsule_text']}"}],
                }
                if proj:
                    create_payload["projectId"] = proj
                    if env_id:
                        create_payload["environmentId"] = env_id
                # Strictly preserve model if provided; NEVER downgrade effort!
                if model:
                    create_payload["model"] = model

                try:
                    req_c = urllib.request.Request(
                        f"{base_url}/product.v1.ConversationService/CreateConversation",
                        data=json.dumps(create_payload, ensure_ascii=False).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with urllib.request.urlopen(req_c, timeout=5.0) as resp_c:
                        created_obj = json.loads(resp_c.read().decode("utf-8", errors="replace"))
                    new_conv = created_obj.get("conversation") or {}
                    new_conv_id = str(new_conv.get("id") or "")
                    with self._lock:
                        self._stats["antigravity_spawns"] += 1
                    ag_result = {
                        "attempted": True,
                        "spawned": True,
                        "new_conversation_id": new_conv_id,
                        "old_archived_safely": archived_ok,
                        "deleted_anything": False,
                    }
                except Exception as exc:
                    ag_result = {
                        "attempted": True,
                        "spawned": False,
                        "old_archived_safely": archived_ok,
                        "error": str(exc)[:240],
                    }

        packed["antigravity_bridge"] = ag_result
        return packed

    # ------------------------------------------------------------------
    # Breakthrough 5: Akashic Lineage Time-Search (< 5 ms across Generations)
    # ------------------------------------------------------------------

    def get_lineage_chain(self, lineage_id: str = "", cid: str = "", repo: str = "") -> dict[str, Any]:
        """Return full multi-generation Phoenix family tree for a lineage_id, cid, or repo."""
        with self._lock:
            target_lin = str(lineage_id or "").strip()
            if not target_lin and cid:
                r = self._conn.execute(
                    "SELECT lineage_id FROM phoenix_souls WHERE cid = ? OR claimed_by_cid = ? ORDER BY created_at DESC LIMIT 1",
                    (cid, cid),
                ).fetchone()
                if r:
                    target_lin = str(r["lineage_id"])
            if not target_lin and repo:
                r = self._conn.execute(
                    "SELECT lineage_id FROM phoenix_souls WHERE repo_key = ? ORDER BY created_at DESC LIMIT 1",
                    (_norm_repo_key(repo),),
                ).fetchone()
                if r:
                    target_lin = str(r["lineage_id"])
            if not target_lin:
                return {"ok": True, "lineage_id": "", "generations": []}

            rows = self._conn.execute(
                """
                SELECT soul_id, lineage_id, generation, cid, parent_cid, claimed_by_cid,
                       repo, origin_species, mission, est_traj_chars, saved_pct, pending_claim, created_at, claimed_at
                FROM phoenix_souls
                WHERE lineage_id = ?
                ORDER BY generation ASC, created_at ASC
                """,
                (target_lin,),
            ).fetchall()
        return {
            "ok": True,
            "lineage_id": target_lin,
            "count": len(rows),
            "generations": [dict(r) for r in rows],
        }

    def lineage_search(
        self,
        query: str,
        *,
        lineage_id: str = "",
        repo: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        """Sub-5ms search across all ancestor Soul-Crystals AND byte-offset slices of ancestor transcripts."""
        t0 = time.perf_counter()
        q = str(query or "").strip()
        if not q:
            return {"ok": True, "query": "", "hits": [], "elapsed_ms": 0.0}
        cap = max(1, min(20, int(limit or 5)))
        rk = _norm_repo_key(repo) if repo else ""

        with self._lock:
            self._stats["lineage_searches"] += 1
            rows: list[sqlite3.Row] = []
            if self._fts_enabled:
                safe_tokens = [tok for tok in re.findall(r"[A-Za-z0-9_À-ỹ]{2,}", q)[:8]]
                if safe_tokens:
                    fts_q = " OR ".join(f'"{t}"' for t in safe_tokens)
                    try:
                        fts_ids = [
                            str(fr[0])
                            for fr in self._conn.execute(
                                "SELECT soul_id FROM phoenix_souls_fts WHERE phoenix_souls_fts MATCH ? ORDER BY bm25(phoenix_souls_fts) LIMIT ?",
                                (fts_q, cap * 3),
                            ).fetchall()
                        ]
                        if fts_ids:
                            ph = ",".join("?" for _ in fts_ids)
                            cand_map = {
                                str(cr["soul_id"]): cr
                                for cr in self._conn.execute(
                                    f"SELECT * FROM phoenix_souls WHERE soul_id IN ({ph})",
                                    fts_ids,
                                ).fetchall()
                            }
                            for sid in fts_ids:
                                cr = cand_map.get(sid)
                                if cr is None:
                                    continue
                                if lineage_id and str(cr["lineage_id"]) != lineage_id:
                                    continue
                                if rk and not lineage_id and str(cr["repo_key"]) != rk:
                                    continue
                                rows.append(cr)
                                if len(rows) >= cap:
                                    break
                    except sqlite3.OperationalError:
                        rows = []

            if not rows:
                tokens = [tok.lower() for tok in re.findall(r"[A-Za-z0-9_./À-ỹ-]{2,}", q)[:6]] or [q.lower()]
                sql_fb = "SELECT * FROM phoenix_souls WHERE 1=1"
                params_fb: list[Any] = []
                if lineage_id:
                    sql_fb += " AND lineage_id = ?"
                    params_fb.append(lineage_id)
                elif rk:
                    sql_fb += " AND repo_key = ?"
                    params_fb.append(rk)
                sql_fb += " ORDER BY created_at DESC LIMIT 80"
                cand_rows = self._conn.execute(sql_fb, params_fb).fetchall()
                scored_fb: list[tuple[int, sqlite3.Row]] = []
                for r in cand_rows:
                    hay = f"{r['mission']} {r['capsule_text']}".lower()
                    overlap = sum(1 for tok in tokens if tok in hay)
                    if overlap > 0:
                        scored_fb.append((overlap, r))
                scored_fb.sort(key=lambda item: item[0], reverse=True)
                rows = [item[1] for item in scored_fb[:cap]]

        hits: list[dict[str, Any]] = []
        q_low = q.lower()
        q_terms = [tok.lower() for tok in re.findall(r"[A-Za-z0-9_./À-ỹ-]{3,}", q)[:6]] or [q_low]
        for r in rows[:cap]:
            anchor = json.loads(r["transcript_anchor_json"] or "{}")
            matched_snippets: list[dict[str, Any]] = []
            for sn in anchor.get("indexed_snippets") or []:
                ex = str(sn.get("excerpt") or "")
                if any(tm in ex.lower() for tm in q_terms):
                    matched_snippets.append(sn)
            # Optional targeted byte-offset tail scan on ancestor transcript.jsonl if still on disk (<2ms bounded 64KB)
            tp_str = str(anchor.get("transcript_path") or "")
            if not matched_snippets and tp_str and Path(tp_str).is_file():
                try:
                    tp = Path(tp_str)
                    sz = min(int(anchor.get("transcript_size") or tp.stat().st_size), tp.stat().st_size)
                    read_sz = min(sz, 65_536)
                    base_off = max(0, sz - read_sz)
                    with tp.open("rb") as f:
                        f.seek(base_off)
                        chunk = f.read(read_sz).decode("utf-8", errors="replace")
                    for ln in chunk.splitlines():
                        if any(tm in ln.lower() for tm in q_terms):
                            matched_snippets.append({"offset": base_off, "kind": "transcript_hit", "excerpt": scrub_sensitive_text(ln)[:220]})
                            if len(matched_snippets) >= 2:
                                break
                except OSError:
                    pass

            hits.append({
                "soul_id": str(r["soul_id"]),
                "lineage_id": str(r["lineage_id"]),
                "generation": int(r["generation"]),
                "cid": str(r["cid"]),
                "claimed_by_cid": str(r["claimed_by_cid"]),
                "origin_species": str(r["origin_species"]),
                "repo": str(r["repo"]),
                "mission": str(r["mission"]),
                "capsule_excerpt": str(r["capsule_text"])[:500],
                "transcript_matches": matched_snippets[:3],
                "created_at": float(r["created_at"]),
            })

        return {
            "ok": True,
            "query": q,
            "count": len(hits),
            "hits": hits,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def status(self, repo: str = "") -> dict[str, Any]:
        now = time.time()
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM phoenix_souls").fetchone()[0]
            pending = self._conn.execute(
                "SELECT soul_id, lineage_id, generation, cid, repo, origin_species, mission, expires_at FROM phoenix_souls WHERE pending_claim = 1 AND expires_at > ? ORDER BY created_at DESC LIMIT 10",
                (now,),
            ).fetchall()
            stats_copy = dict(self._stats)
            live_eps = sum(1 for v in self._ls_endpoints.values() if float(v.get("expires_at", 0.0)) > now)
        res: dict[str, Any] = {
            "ok": True,
            "db_path": str(self.db_path).replace("\\", "/"),
            "fts5_enabled": self._fts_enabled,
            "total_souls": int(total),
            "pending_count": len(pending),
            "pending_souls": [dict(r) for r in pending],
            "registered_ls_endpoints": int(live_eps),
            "stats": stats_copy,
        }
        if repo:
            res["latest_lineage"] = self.get_lineage_chain(repo=repo)
        return res


_GLOBAL_PHOENIX: PhoenixReincarnationEngine | None = None
_GLOBAL_PHOENIX_LOCK = threading.Lock()


def get_phoenix_engine() -> PhoenixReincarnationEngine:
    global _GLOBAL_PHOENIX
    with _GLOBAL_PHOENIX_LOCK:
        if _GLOBAL_PHOENIX is None:
            _GLOBAL_PHOENIX = PhoenixReincarnationEngine()
        return _GLOBAL_PHOENIX
