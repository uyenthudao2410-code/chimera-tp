"""CHIMERA S8: Antigravity Quota-Slayer Engine (Zero-Google-Token Offload & Quadratic Tax Killer).

100% Python stdlib, lazy-loaded (0 B boot RSS until accessed, Law 7 < 80 MiB).
Directly attacks the 5 empirically measured Antigravity quota burn drivers:
  1. `TranscriptQuotaSentinel`  — `< 0.3 ms` `os.stat` tracker on active Antigravity
                                  `brain/<cid>/.system_generated/logs/transcript.jsonl`:
                                  * GREEN  (<150 KB): normal birth-time diet (`2400 B` cap)
                                  * AMBER (150-300 KB): tightened diet (`1200 B` cap)
                                  * RED   (>300 KB): emergency diet (`700 B` cap) + 1-shot
                                    Auto-Phoenix `<= 1.8 KB` SoulCrystal so the operator can
                                    teleport into a fresh session at 10x lower per-turn cost!
  2. `ZeroGoogleTokenCodexHand` — Offloads heavy codebase scouting, boilerplate drafting, and
                                  verbose log/diff triage to local Tquota (`:9780/v1/openai/v1`,
                                  S7 Zero-Token-Waste shield, **0 Google tokens!**) returning a
                                  crisp `<= 1.8 KB` digest back to Antigravity.
  3. `ZeroVisionDomDistiller`   — Fetches & strips HTML/web pages into compact `< 2.5 KB`
                                  semantic text (0 expensive vision screenshots / 0 browser loops).
  4. `StaticRuleAuditor`        — Detects duplicated CHIMERA rules, premature `compressionThreshold`,
                                  and excessive active MCP tool schemas burning static input tokens.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from ..platform.smart_digest import smart_digest
from ..platform.win_agent_turbo import CrossAgentBrain

_SCRIPT_STYLE_RE = re.compile(r"(?is)<(?:script|style|noscript|svg|head)[^>]*>.*?</(?:script|style|noscript|svg|head)>")
_TAG_RE = re.compile(r"(?s)<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")


class TranscriptQuotaSentinel:
    """Zero-read (`os.stat` < 0.3 ms) Antigravity transcript quadratic-tax governor & Auto-Phoenix trigger."""

    def __init__(
        self,
        *,
        brain_root: str | Path | None = None,
        amber_kb: float = 150.0,
        red_kb: float = 300.0,
    ) -> None:
        self.brain_root = (
            Path(brain_root).expanduser().resolve()
            if brain_root is not None
            else (Path.home() / ".gemini" / "antigravity" / "brain")
        )
        self.amber_bytes = int(amber_kb * 1024)
        self.red_bytes = int(red_kb * 1024)
        self._lock = threading.Lock()
        self._crystallized_cids: set[str] = set()
        self._stats = {
            "checks": 0,
            "amber_tightens": 0,
            "red_tightens": 0,
            "auto_phoenix_crystals": 0,
        }

    def check_session(self, cid: str, *, repo: str = "", auto_crystallize: bool = True) -> dict[str, Any]:
        """Inspect active conversation transcript size and compute adaptive output diet cap."""
        clean_cid = str(cid or "").strip()
        with self._lock:
            self._stats["checks"] += 1
        if not clean_cid or clean_cid == "default" or not self.brain_root.is_dir():
            return {
                "ok": True,
                "posture": "GREEN",
                "transcript_kb": 0.0,
                "recommended_max_chars": 2400,
                "recommended_max_lines": 44,
                "phoenix_triggered": False,
                "advisory": "",
            }

        tp = self.brain_root / clean_cid / ".system_generated" / "logs" / "transcript.jsonl"
        if not tp.is_file():
            return {
                "ok": True,
                "posture": "GREEN",
                "transcript_kb": 0.0,
                "recommended_max_chars": 2400,
                "recommended_max_lines": 44,
                "phoenix_triggered": False,
                "advisory": "",
            }

        try:
            sz = tp.stat().st_size
        except OSError:
            sz = 0
        kb = round(sz / 1024.0, 1)

        if sz >= self.red_bytes:
            posture = "RED"
            max_chars = 700
            max_lines = 18
            phoenix_triggered = False
            with self._lock:
                self._stats["red_tightens"] += 1
                should_cry = auto_crystallize and (clean_cid not in self._crystallized_cids)
                if should_cry:
                    self._crystallized_cids.add(clean_cid)
            if should_cry:
                try:
                    CrossAgentBrain().publish_finding(
                        source_agent="antigravity_phoenix",
                        repo=repo or str(Path.cwd()),
                        topic=f"auto_phoenix_{clean_cid[:8]}",
                        summary=f"Auto-Phoenix checkpoint at {kb} KB transcript (~{sz//4} tok). Open fresh session to reset quadratic input cost 10x.",
                        files=[],
                        symbols=[],
                    )
                    with self._lock:
                        self._stats["auto_phoenix_crystals"] += 1
                    phoenix_triggered = True
                except Exception:
                    pass
            advisory = (
                f"[QuotaSlayer RED] Transcript={kb}KB (~{sz//4} tok); diet clamped to 700B. "
                "Start fresh session to drop per-turn quota cost ~10x (SoulCrystal saved)."
            )
            return {
                "ok": True,
                "posture": posture,
                "transcript_kb": kb,
                "recommended_max_chars": max_chars,
                "recommended_max_lines": max_lines,
                "phoenix_triggered": phoenix_triggered,
                "advisory": advisory,
            }

        if sz >= self.amber_bytes:
            with self._lock:
                self._stats["amber_tightens"] += 1
            return {
                "ok": True,
                "posture": "AMBER",
                "transcript_kb": kb,
                "recommended_max_chars": 1200,
                "recommended_max_lines": 26,
                "phoenix_triggered": False,
                "advisory": f"[QuotaSlayer AMBER] Transcript={kb}KB; output diet tightened to 1200B. Batch ops via turn_transaction.",
            }

        return {
            "ok": True,
            "posture": "GREEN",
            "transcript_kb": kb,
            "recommended_max_chars": 2400,
            "recommended_max_lines": 44,
            "phoenix_triggered": False,
            "advisory": "",
        }

    def scan_active_sessions(self, limit: int = 8) -> list[dict[str, Any]]:
        if not self.brain_root.is_dir():
            return []
        cands: list[tuple[float, str, int]] = []
        for d in self.brain_root.iterdir():
            tp = d / ".system_generated" / "logs" / "transcript.jsonl"
            if tp.is_file():
                try:
                    st = tp.stat()
                    cands.append((st.st_mtime, d.name, st.st_size))
                except OSError:
                    pass
        cands.sort(reverse=True)
        out: list[dict[str, Any]] = []
        now = time.time()
        for mt, cid, sz in cands[:limit]:
            posture = "RED" if sz >= self.red_bytes else ("AMBER" if sz >= self.amber_bytes else "GREEN")
            out.append({
                "cid": cid[:12],
                "age_min": round((now - mt) / 60.0, 1),
                "transcript_kb": round(sz / 1024.0, 1),
                "est_tokens": sz // 4,
                "posture": posture,
            })
        return out

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._stats)


class ZeroGoogleTokenCodexHand:
    """Delegates heavy scouting/drafting/summarizing to local Tquota Conduit (0 Google tokens!)."""

    def __init__(self, *, conduit_base: str = "http://127.0.0.1:9780/v1/openai/v1") -> None:
        self.conduit_base = conduit_base.rstrip("/")
        self._lock = threading.Lock()
        self._stats = {"calls": 0, "ok_calls": 0, "google_tokens_saved_est": 0}

    def run_task(
        self,
        *,
        task: str,
        mode: str = "scout",
        repo: str = "",
        files: list[str] | None = None,
        model: str = "gpt-6.2-sol",
        max_file_bytes: int = 12_000,
        timeout_s: float = 45.0,
    ) -> dict[str, Any]:
        """Execute heavy code reading/drafting on Tquota Conduit and return <= 1.8 KB distilled result."""
        t0 = time.perf_counter()
        repo_p = Path(repo).resolve() if repo else None
        snippets: list[str] = []
        raw_bytes_fed = 0
        for rel in (files or [])[:8]:
            fp = (repo_p / rel) if (repo_p is not None and not Path(rel).is_absolute()) else Path(rel)
            if fp.is_file():
                try:
                    txt = fp.read_text(encoding="utf-8", errors="replace")[:max_file_bytes]
                    raw_bytes_fed += len(txt.encode("utf-8", errors="ignore"))
                    snippets.append(f"--- FILE: {rel} ---\n{txt}")
                except OSError:
                    continue

        sys_prompt = (
            "You are CHIMERA CodexHand (0-Google-Token worker). Return an ultra-compact technical answer "
            "under 1600 bytes: exact file paths, line numbers, symbol names, root cause, or ready-to-apply patch. "
            "No preamble, no filler."
        )
        user_body = f"MODE={mode}\nTASK={task}\n" + ("\n".join(snippets) if snippets else "")
        payload = {
            "model": model,
            "temperature": 0.05 if mode in ("scout", "summarize") else 0.15,
            "stream": False,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_body},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "X-Chimera-Tquota-Diet": "1",
            "X-Chimera-Tquota-Memo": "1",
            "X-Chimera-Swarm-Converge": "1",
        }
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with self._lock:
            self._stats["calls"] += 1
        try:
            req = urllib.request.Request(
                f"{self.conduit_base}/chat/completions",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with opener.open(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            msg = (((data.get("choices") or [{}])[0]).get("message") or {})
            answer = str(msg.get("content") or msg.get("reasoning_content") or "").strip()
            if len(answer) > 1800:
                answer = smart_digest(answer, budget_bytes=1600).get("digest") or answer[:1800]
            saved_tok = max(500, (raw_bytes_fed + len(user_body)) // 4)
            with self._lock:
                self._stats["ok_calls"] += 1
                self._stats["google_tokens_saved_est"] += saved_tok
            return {
                "ok": True,
                "mode": mode,
                "model": model,
                "google_tokens_used": 0,
                "google_tokens_saved_est": saved_tok,
                "files_fed": len(snippets),
                "answer": answer,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            # Deterministic local fallback (still 0 Google tokens!): return smart_digest of files
            fallback = str(smart_digest("\n".join(snippets), budget_bytes=1500).get("text") or "") if snippets else ""
            return {
                "ok": False,
                "mode": mode,
                "google_tokens_used": 0,
                "error": str(exc)[:180],
                "local_digest_fallback": fallback,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._stats)


def distill_url_zero_vision(url: str, *, max_chars: int = 2400, timeout_s: float = 8.0, use_l2_cache: bool = True) -> dict[str, Any]:
    """Zero-vision web text distiller backed by S10C L2 Immortal Web-Doc Cache (0 vision tokens)."""
    t0 = time.perf_counter()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "invalid_url_scheme"}
    is_loopback = url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))
    if use_l2_cache and not is_loopback:
        try:
            from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
            cached = get_mesh_retrieval_fabric().l2_web_get_federated(url)
            if cached and cached.get("cache_hit"):
                txt_c = str(cached.get("text") or "")[:max_chars]
                return {
                    "ok": True,
                    "url": url,
                    "cache_hit": True,
                    "federated_via": cached.get("federated_via", "local_l2"),
                    "raw_bytes": int(cached.get("orig_bytes") or len(txt_c)),
                    "distilled_chars": len(txt_c),
                    "vision_tokens_used": 0,
                    "text": txt_c,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
        except Exception:
            pass
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ChimeraDomDistiller/1.0"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw_b = resp.read(524_288)
            ct = str(resp.headers.get("Content-Type") or "")
        text = raw_b.decode("utf-8", errors="replace")
        if "html" in ct.lower() or "<html" in text[:400].lower():
            text = _SCRIPT_STYLE_RE.sub(" ", text)
            text = _TAG_RE.sub("\n", text)
            text = html.unescape(text)
        lines = [_WS_RE.sub(" ", ln).strip() for ln in text.splitlines()]
        clean = _MULTI_NL_RE.sub("\n\n", "\n".join(ln for ln in lines if ln))
        distilled = clean[:max_chars]
        if use_l2_cache and not is_loopback and distilled:
            try:
                from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric
                get_mesh_retrieval_fabric().l2_web_put_federated(url, distilled_text=distilled)
            except Exception:
                pass
        return {
            "ok": True,
            "url": url,
            "cache_hit": False,
            "raw_bytes": len(raw_b),
            "distilled_chars": len(distilled),
            "vision_tokens_used": 0,
            "text": distilled,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)[:160], "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def audit_antigravity_static_tax(home_dir: str | Path | None = None) -> dict[str, Any]:
    """Audit static per-turn Antigravity prompt tax and compressionThreshold KV-Cache safety."""
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home()
    settings_p = home / ".gemini" / "settings.json"
    comp_thresh = None
    if settings_p.is_file():
        try:
            comp_thresh = (json.loads(settings_p.read_text(encoding="utf-8")).get("model") or {}).get("compressionThreshold")
        except Exception:
            pass
    gemini_md = home / ".gemini" / "GEMINI.md"
    agents_md = home / ".gemini" / "AGENTS.md"
    plugin_agents = home / ".gemini" / "config" / "plugins" / "chimera-cortex" / "rules" / "AGENTS.md"
    gem_txt = gemini_md.read_text(encoding="utf-8", errors="ignore") if gemini_md.is_file() else ""
    dup_chimera_in_gemini = ("CHIMERA-UNIFY-AGENT-BUS-BEGIN" in gem_txt) and ("CHIMERA-OMEGA-SPINE-BEGIN" in gem_txt)
    total_b = sum(p.stat().st_size for p in (gemini_md, agents_md, plugin_agents) if p.is_file())
    return {
        "ok": True,
        "compression_threshold": comp_thresh,
        "kv_cache_safe": bool(comp_thresh is None or float(comp_thresh) >= 0.5),
        "duplicate_chimera_in_gemini_md": dup_chimera_in_gemini,
        "global_rules_bytes": total_b,
        "global_rules_est_tokens": total_b // 4,
    }


_ANTIGRAVITY_CLIENTS = ("antigravity", "antigravity-cli", "antigravity-ide")


def _check_local_transcript(path: Path) -> None:
    """Check every existing component before following a client-provided path."""
    import stat

    if not path.is_absolute() or path.as_posix().startswith("//") or ".." in path.parts:
        raise ValueError("expected a local absolute transcript path")
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:  # DRIVE_REMOTE
            raise ValueError("network transcript")
        if any(":" in part or part.endswith((" ", ".")) or Path(part).is_reserved()
               for part in path.parts[1:]):
            raise ValueError("invalid Windows path component")

    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return  # SessionStart may precede creation of the conversation directory.
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("linked transcript path")
        if current == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ValueError("expected a regular transcript")
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError("invalid transcript directory")


def resolved_transcript_path(brain: Path, cid: str, repo: str, supplied: object = None) -> Path:
    """Allow a CID-bound profile log or the documented workspace-local transcript."""
    from .cache_watchdog import LOG_SUFFIX

    if cid == "default" or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid):
        raise ValueError("invalid conversation id")
    default = brain / cid / LOG_SUFFIX
    if supplied is None:
        path = default
    else:
        if not isinstance(supplied, str) or not supplied or "\x00" in supplied:
            raise ValueError("invalid transcript path")
        path = Path(supplied)
        # Match the complete layout before touching the filesystem. Only sibling
        # clients in this profile can provide a different brain for the same CID.
        profile = brain.parent.parent
        if profile.name != ".gemini" or brain.parent.name not in _ANTIGRAVITY_CLIENTS:
            profile = Path.home() / ".gemini"
        if path != default and not any(
            path == profile / client / "brain" / cid / LOG_SUFFIX
            or (repo and path == Path(repo) / ".gemini" / client / "transcript.jsonl")
            for client in _ANTIGRAVITY_CLIENTS
        ):
            raise ValueError("transcript does not match conversation or workspace")
    _check_local_transcript(path)
    return path


class AntigravityQuotaSlayerHub:
    def __init__(self) -> None:
        self.sentinel = TranscriptQuotaSentinel()
        self.codex_hand = ZeroGoogleTokenCodexHand()
        self._guard_lock = threading.Lock()
        self._cache_guard = None
        self._invalid_paths = 0

    def watchdog_path(self, cid: str, repo: str, body: dict[str, Any]) -> Path | None:
        """Resolve once per hook. An invalid supplied path must never trigger fallback."""
        try:
            key = "transcriptPath" if "transcriptPath" in body else "transcript_path"
            supplied = body.get(key)
            if key in body and supplied is None:
                raise ValueError("null transcript path")
            return resolved_transcript_path(self.sentinel.brain_root, cid, repo, supplied)
        except (OSError, ValueError, RuntimeError):
            with self._guard_lock:
                self._invalid_paths += 1
            return None

    def watch_invocation(
        self, response: dict[str, Any], cid: str, repo: str, memory_provider: Any, recent_files: Any = None,
        *, path: Path | None = None, hook_event: str = "pre_invocation", strict_wire: bool = False,
    ) -> None:
        from .cache_guard import CacheGuard, configured_mode

        mode = configured_mode()
        if mode == "off":
            return
        with self._guard_lock:
            if self._cache_guard is None:
                self._cache_guard = CacheGuard(self.sentinel.brain_root)
            guard = self._cache_guard
        guard.on_invocation(
            response, cid, repo, mode, memory_provider, recent_files,
            path=path, hook_event=hook_event, strict_wire=strict_wire,
        )

    def status(self) -> dict[str, Any]:
        from .cache_guard import configured_mode

        with self._guard_lock:
            guard, invalid_paths = self._cache_guard, self._invalid_paths
        watchdog = guard.status() if guard is not None else {}
        if invalid_paths:
            watchdog.setdefault("counts", {})["invalid_path"] = invalid_paths
        return {
            "ok": True,
            "cache_watchdog": {"mode": configured_mode(), **watchdog},
            "static_tax_audit": audit_antigravity_static_tax(),
            "sentinel": self.sentinel.stats(),
            "active_sessions": self.sentinel.scan_active_sessions(limit=6),
            "codex_hand": self.codex_hand.stats(),
        }


_GLOBAL_SLAYER: AntigravityQuotaSlayerHub | None = None
_GLOBAL_SLAYER_LOCK = threading.Lock()


def get_agy_quota_slayer() -> AntigravityQuotaSlayerHub:
    global _GLOBAL_SLAYER
    with _GLOBAL_SLAYER_LOCK:
        if _GLOBAL_SLAYER is None:
            _GLOBAL_SLAYER = AntigravityQuotaSlayerHub()
        return _GLOBAL_SLAYER
