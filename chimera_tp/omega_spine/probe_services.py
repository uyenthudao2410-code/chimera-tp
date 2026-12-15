"""Shared read-side state for MCP probes and agent lifecycle hooks."""
from __future__ import annotations

import os
from pathlib import Path
import threading
from typing import Any


class ProbeServices:
    """One set of stores per runtime, even if MCP reads precede the first hook."""

    def __init__(self, sessions, *, ephemeral: bool, ops_dir: Path | None):
        self.sessions = sessions
        self._lock = threading.Lock()
        self._service_lock = threading.RLock()
        self._ephemeral_mode = ephemeral
        self._stigmergy_ops_dir = ops_dir / "stigmergy_eph" if ops_dir is not None else None
        self._stigmergy_ref: Any = None
        self._mnemosyne_ref: Any = None
        self._pending_trailers: dict[str, dict[str, dict[str, Any]]] = {}
        self._trailer_stats = {"emitted": 0, "hits": 0, "misses": 0, "evaporated": 0}
        self._speculative_hits = 0

    def record_speculative_hit(self):
        with self._lock:
            self._speculative_hits += 1

    def counters(self):
        with self._lock:
            return {
                "speculative_hits": self._speculative_hits,
                "psychic_trailers_emitted": self._trailer_stats["emitted"],
                "psychic_trailer_hits": self._trailer_stats["hits"],
                "psychic_trailer_misses": self._trailer_stats["misses"],
            }

    def _get_mnemosyne(self) -> Any | None:
        with self._service_lock:
            if self._mnemosyne_ref is None:
                try:
                    if self._ephemeral_mode:
                        from ..platform.mnemosyne import MnemosyneCore
                        self._mnemosyne_ref = MnemosyneCore(ephemeral=True)
                    else:
                        from ..platform.mnemosyne import get_mnemosyne_core
                        self._mnemosyne_ref = get_mnemosyne_core()
                except Exception:
                    return None
            return self._mnemosyne_ref

    def _get_stigmergy(self, *, create_if_missing: bool = True) -> Any | None:
        """Lazy-load the co-edit store; a cold trailer lookup need not initialize an empty one."""
        with self._service_lock:
            return self._load_stigmergy(create_if_missing)

    def _load_stigmergy(self, create_if_missing: bool):
        if self._stigmergy_ref is not None:
            return self._stigmergy_ref
        if os.environ.get("CHIMERA_PSYCHIC_TRAILER", "1") == "0":
            return None
        try:
            ops_dir = self._stigmergy_ops_dir
            if not create_if_missing:
                if self._ephemeral_mode:
                    return None
                if ops_dir is None:
                    ops_dir = Path(os.environ.get("CHIMERA_HOME") or (Path.home() / ".chimera")) / "bios"
                if not (ops_dir / "stigmergy.sqlite3").is_file():
                    return None

            from ..platform.bios.stigmergy import StigmergicEpigenome

            self._stigmergy_ref = StigmergicEpigenome(
                ops_dir=ops_dir,
                ephemeral=self._ephemeral_mode,
            )
            return self._stigmergy_ref
        except Exception:
            return None

    def record_stigmergic_coedit(self, repo: str, files: list[str], *, cid: str = "", weight: float = 1.0) -> None:
        """Passively reinforce co-edit pheromone trails and credit any prior Psychic Trailer hit."""
        clean_files = [str(f).strip().replace("\\", "/").lstrip("./") for f in (files or []) if f]
        if cid and clean_files:
            with self._lock:
                pend = self._pending_trailers.get(cid)
                if pend:
                    for rel in clean_files:
                        entry = pend.get(rel)
                        if entry and not entry.get("used"):
                            entry["used"] = True
                            self._trailer_stats["hits"] += 1

        if not repo or len(clean_files) < 2:
            return
        st = self._get_stigmergy()
        if st is None:
            return
        try:
            st.record_coedit(repo, clean_files[:8], weight=weight)
        except Exception:
            pass

    def _tick_trailer_feedback(self, cid: str, repo: str) -> None:
        """Law-6 feedback decay: expire unused Psychic Trailers after 3 turns and dampen stale trails."""
        if not cid:
            return
        expired: list[tuple[str, str]] = []
        with self._lock:
            pend = self._pending_trailers.get(cid)
            if not pend:
                return
            for comp, info in list(pend.items()):
                if info.get("used"):
                    pend.pop(comp, None)
                    continue
                info["age_turns"] = int(info.get("age_turns", 0)) + 1
                if info["age_turns"] >= 3:
                    pend.pop(comp, None)
                    self._trailer_stats["misses"] += 1
                    expired.append((str(info.get("repo") or repo), comp))
        if expired:
            st = self._get_stigmergy()
            if st is not None:
                try:
                    # Mild evaporation keeps noisy companions from repeatedly firing
                    st.evaporate(prune_threshold=0.04)
                    with self._lock:
                        self._trailer_stats["evaporated"] += len(expired)
                except Exception:
                    pass

    def build_psychic_trailer(
        self,
        repo: str,
        rel_path: str,
        *,
        cid: str = "",
        exclude_paths: list[str] | None = None,
        min_strength: float = 0.35,
        max_chars: int = 1200,
    ) -> dict[str, Any] | None:
        """Predict top co-edited companion files via CHIMERA-STIGMERGY and bundle a <=1.2 KB outline trailer."""
        if not repo or not rel_path or os.environ.get("CHIMERA_PSYCHIC_TRAILER", "1") == "0":
            return None
        st = self._get_stigmergy(create_if_missing=False)
        if st is None:
            return None
        try:
            preds = st.predict_trail_prefetch(repo, rel_path, top_k=3, min_strength=min_strength)
        except Exception:
            return None
        if not preds:
            return None

        excluded = {str(p).strip().replace("\\", "/").lstrip("./") for p in (exclude_paths or [])}
        excluded.add(str(rel_path).strip().replace("\\", "/").lstrip("./"))
        if cid:
            for tf in self.sessions.get_touched_files(cid):
                excluded.add(str(tf).strip().replace("\\", "/").lstrip("./"))

        repo_p = Path(repo)
        companions: list[dict[str, Any]] = []
        parts: list[str] = []
        used = 0
        for item in preds:
            comp_rel = str(item.get("path") or item.get("rel_path") or "").strip().replace("\\", "/").lstrip("./")
            strength = float(item.get("strength") or 0.0)
            if not comp_rel or comp_rel in excluded or strength < min_strength:
                continue
            comp_abs = repo_p / comp_rel
            if not comp_abs.is_file():
                continue
            try:
                if comp_abs.stat().st_size > 512 * 1024:
                    continue
                from .streamable_mcp import _call_outline_file
                ol = _call_outline_file(comp_abs)
            except Exception:
                continue
            syms = list(ol.get("symbols") or [])[:10]
            sym_str = ", ".join(f"{s.get('name')}@L{s.get('start_line')}" for s in syms if s.get("name"))
            chunk = f"{comp_rel} ({ol.get('lines', 0)}L, co-edit={strength:.2f}): {sym_str or comp_abs.stem}"
            if used + len(chunk) > max_chars - 64:
                break
            used += len(chunk) + 3
            parts.append(chunk)
            companions.append({
                "path": comp_rel,
                "strength": round(strength, 3),
                "lines": int(ol.get("lines") or 0),
                "symbols": [f"{s.get('name')}@L{s.get('start_line')}" for s in syms if s.get("name")],
            })
            if len(companions) >= 2:
                break

        if not companions:
            return None

        text = ("[CHIMERA PSYCHIC TRAILER — co-edit companions, skip redundant scan] " + " | ".join(parts))[:max_chars]
        with self._lock:
            self._trailer_stats["emitted"] += 1
            if cid:
                pend = self._pending_trailers.setdefault(cid, {})
                for c in companions:
                    pend[c["path"]] = {"repo": repo, "age_turns": 0, "used": False}
        return {
            "hit": True,
            "source_file": rel_path,
            "companions": companions,
            "text": text,
            "chars": len(text),
        }

    def psychic_trailer_stats(self) -> dict[str, Any]:
        with self._lock:
            emitted = int(self._trailer_stats["emitted"])
            hits = int(self._trailer_stats["hits"])
            misses = int(self._trailer_stats["misses"])
            evap = int(self._trailer_stats["evaporated"])
        denom = hits + misses
        return {
            "ok": True,
            "enabled": os.environ.get("CHIMERA_PSYCHIC_TRAILER", "1") != "0",
            "stigmergy_loaded": self._stigmergy_ref is not None,
            "emitted": emitted,
            "hits": hits,
            "misses": misses,
            "evaporated": evap,
            "hit_rate_pct": round((hits / float(denom)) * 100.0, 1) if denom else None,
            "law6_policy": {"auto_activated": False, "feedback_decay_turns": 3},
        }
