"""PROJECT SINGULARITY-ZERO (Packages S2 + S3) — 100% Pure Python Stdlib, 0% Codex, Lazy-Loaded (+0 B Boot RSS).

Provides:
  - S2.1 Cross-Session Thought-Crystal Bus (bounded in-RAM LRU + Akashic mirror, PII-scrubbed)
  - S2.2 Active EAGLE Pre-Materialization Stash (read-only precog bundles staged while Gemini thinks)
  - S3   Tier-1 Local / svhome / Colab GPU Cerebellum Pre-Solver:
           * Probes loopback/remote local GPU LLM endpoints (Ollama :11434, vLLM :8000, llama.cpp :8080,
             LM Studio :1234, optional configured Colab tunnel URL) + local NVIDIA GPU telemetry.
           * Routes read-only scouting / log triage / diff compression to Tier-1 GPU when online
             (0 Google tokens, 0 Codex tokens!).
           * Automatically fails open to Tier-0 deterministic AST Hologram + Log Distiller + Precog
             (< 35 ms, 0 Google tokens, 0 Codex tokens) + emits ready-to-launch Colab 389 CU worker spec!
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECRET_RE = re.compile(r"(?:sk-[A-Za-z0-9]{18,}|AIza[0-9A-Za-z\-_]{25,}|ghp_[A-Za-z0-9]{25,}|Bearer\s+[A-Za-z0-9._-]{20,})")
_NON_LOOPBACK_IP_RE = re.compile(r"\b(?!127\.)(?!0\.0\.0\.0)(?:\d{1,3}\.){3}\d{1,3}\b")
_LOOPBACK_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:/.*)?$", re.IGNORECASE)
_GREP_FILE_LINE_RE = re.compile(
    r"(?:^|[\s\"'(])([A-Za-z]:[\\/][^:\r\n\"'<>|]+?\.(?:py|js|mjs|cjs|ts|tsx|cs|go|rs|java|json|toml|md)|"
    r"[A-Za-z0-9_./\\-]+?\.(?:py|js|mjs|cjs|ts|tsx|cs|go|rs|java|json|toml|md))[:(](\d+)(?:[:),]|$)",
    re.MULTILINE,
)
_PY_TRACE_FILE_LINE_RE = re.compile(r'File\s+"([^"]+\.py)",\s+line\s+(\d+)')
_EDIT_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "chimera_atomic_patch",
})
_SEARCH_TOOLS = frozenset({
    "grep_search",
    "find_by_name",
    "regex_search",
    "chimera_xray_batch",
    "list_files",
    "run_command",
})


def _scrub(text: str) -> str:
    s = _EMAIL_RE.sub("<email>", str(text or ""))
    s = _SECRET_RE.sub("<redacted>", s)
    return _NON_LOOPBACK_IP_RE.sub("<ip>", s)


def _norm_repo(repo: str | Path) -> str:
    return str(repo or "").strip().replace("\\", "/").rstrip("/").lower()


def _probe_http_json(url: str, timeout_s: float = 0.45) -> tuple[bool, dict[str, Any] | None]:
    if not _LOOPBACK_URL_RE.match(url):
        return False, None
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return False, None
            raw = resp.read(32768).decode("utf-8", errors="replace")
            return True, json.loads(raw) if raw.strip().startswith("{") else {}
    except Exception:
        return False, None


def _probe_nvidia_gpu() -> dict[str, Any]:
    if not shutil.which("nvidia-smi"):
        return {"available": False, "name": None, "vram_total_mb": 0, "vram_free_mb": 0, "temp_c": None}
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free,temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=1.5,
            creationflags=flags,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return {"available": False, "name": None, "vram_total_mb": 0, "vram_free_mb": 0, "temp_c": None}
        parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
        return {
            "available": True,
            "name": parts[0] if len(parts) > 0 else "GPU",
            "vram_total_mb": int(float(parts[1])) if len(parts) > 1 else 0,
            "vram_free_mb": int(float(parts[2])) if len(parts) > 2 else 0,
            "temp_c": float(parts[3]) if len(parts) > 3 else None,
        }
    except Exception:
        return {"available": False, "name": None, "vram_total_mb": 0, "vram_free_mb": 0, "temp_c": None}


def _probe_tier1_backends(extra_url: str | None = None, *, timeout_s: float = 0.12) -> dict[str, Any]:
    candidates: list[tuple[str, str, str]] = []
    env_url = str(extra_url or os.environ.get("CHIMERA_TIER1_LLM_URL") or "").strip().rstrip("/")
    if env_url and _LOOPBACK_URL_RE.match(env_url):
        candidates.append(("configured_tier1", f"{env_url}/v1/models", env_url))
    candidates.extend([
        ("ollama_local", "http://127.0.0.1:11434/api/tags", "http://127.0.0.1:11434"),
        ("vllm_local", "http://127.0.0.1:8000/v1/models", "http://127.0.0.1:8000"),
        ("llama_cpp_local", "http://127.0.0.1:8080/v1/models", "http://127.0.0.1:8080"),
        ("lmstudio_local", "http://127.0.0.1:1234/v1/models", "http://127.0.0.1:1234"),
    ])
    for kind, probe_url, base_url in candidates:
        ok, payload = _probe_http_json(probe_url, timeout_s=timeout_s)
        if ok:
            models: list[str] = []
            if isinstance(payload, dict):
                if isinstance(payload.get("models"), list):
                    models = [str(m.get("name") or "") for m in payload["models"] if isinstance(m, dict) and m.get("name")]
                elif isinstance(payload.get("data"), list):
                    models = [str(m.get("id") or "") for m in payload["data"] if isinstance(m, dict) and m.get("id")]
            return {
                "online": True,
                "backend": kind,
                "base_url": base_url,
                "models": models[:8],
            }
    return {"online": False, "backend": None, "base_url": None, "models": []}


def _current_process_rss_mb() -> float:
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            hproc = k32.GetCurrentProcess()
            psapi = ctypes.windll.psapi
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            if psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 2)
        else:
            status_path = Path("/proc/self/status")
            if status_path.exists():
                for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return round(kb / 1024.0, 2)
    except Exception:
        pass
    return 0.0


class SingularityZeroEngine:
    """Bounded Law-7-safe engine for S2 Thought-Crystals, Active EAGLE Stash, S3 Pre-Solver, and Hyperion Reflex."""

    _MAX_CRYSTALS = 32
    _CRYSTAL_TTL_S = 180.0
    _MAX_STASH = 32
    _STASH_TTL_S = 60.0
    _TIER1_PROBE_TTL_S = 20.0

    def __init__(
        self,
        *,
        mcp_server: Any = None,
        runtime_ref: Any = None,
        vsa_db_path: str | Path | None = None,
    ) -> None:
        self._mcp = mcp_server
        self._runtime_ref = runtime_ref
        self._lock = threading.Lock()
        self._crystals: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._eagle_stash: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._vsa: Any = None
        self._vsa_db_path = Path(vsa_db_path) if vsa_db_path is not None else (Path.home() / ".chimera" / "vsa_episodes.sqlite")
        self._gpu_cache: tuple[float, dict[str, Any]] | None = None
        self._tier1_cache: tuple[float, dict[str, Any]] | None = None
        self._radar_refresh_ts: float = 0.0
        self._radar_refresh_inflight: bool = False
        self._stats: dict[str, int] = {
            "crystals_published": 0,
            "crystals_recalled": 0,
            "eagle_materialized": 0,
            "eagle_popped": 0,
            "piggyback_calls": 0,
            "piggyback_hits": 0,
            "piggyback_grep_hits": 0,
            "piggyback_edit_hits": 0,
            "piggyback_error_hits": 0,
            "vsa_records": 0,
            "vsa_recalls": 0,
            "vsa_hits": 0,
            "presolve_runs": 0,
            "presolve_tier1_gpu_hits": 0,
            "presolve_tier0_ast_hits": 0,
            "reflex_audits": 0,
            "google_tokens_spent": 0,
            "codex_tokens_spent": 0,
        }

    def _get_vsa(self) -> Any:
        if self._vsa is not None:
            return self._vsa
        with self._lock:
            if self._vsa is not None:
                return self._vsa
            try:
                from ..vsa_memory_service import SharedVsaMemoryService
                self._vsa_db_path.parent.mkdir(parents=True, exist_ok=True)
                self._vsa = SharedVsaMemoryService(self._vsa_db_path)
            except Exception:
                self._vsa = False
        return self._vsa if self._vsa else None

    def _resolve_valid_repo(self, repo: str | Path, candidate_paths: list[str] | None = None) -> Path | None:
        raw = str(repo or "").strip()
        if raw:
            try:
                p = Path(raw).expanduser().resolve()
                if p.is_dir():
                    return p
            except Exception:
                pass
        from .prometheus_zero import _infer_repo_root_from_paths
        inferred = _infer_repo_root_from_paths(candidate_paths or [])
        if inferred is not None:
            return inferred
        rt = self._runtime_ref
        sessions = getattr(rt, "sessions", None) if rt is not None else None
        if sessions is not None and hasattr(sessions, "get_workspace"):
            try:
                ws = sessions.get_workspace()
                if ws:
                    p = Path(ws).expanduser().resolve()
                    if p.is_dir():
                        return p
            except Exception:
                pass
        return None

    def _get_prometheus(self) -> Any:
        rt = self._runtime_ref
        pz = getattr(rt, "prometheus_zero", None) if rt is not None else None
        if pz is not None:
            return pz
        from .prometheus_zero import PrometheusZeroEngine
        return PrometheusZeroEngine(mcp_server=self._mcp, runtime_ref=rt)

    # ------------------------------------------------------------------
    # S2.1 Cross-Session Thought-Crystal Bus
    # ------------------------------------------------------------------
    def publish_crystal(
        self,
        repo: str | Path,
        *,
        session_id: str = "",
        crystal_text: str = "",
        files: list[str] | None = None,
        symbols: list[str] | None = None,
    ) -> dict[str, Any]:
        rk = _norm_repo(repo)
        clean = _scrub(crystal_text).strip()[:1400]
        if not rk or not clean:
            return {"ok": False, "error": "repo_and_crystal_text_required"}
        entry = {
            "repo": str(repo).replace("\\", "/"),
            "session_id": str(session_id or ""),
            "crystal_text": clean,
            "files": [str(f) for f in (files or [])[:8]],
            "symbols": [str(s) for s in (symbols or [])[:8]],
            "ts": time.time(),
            "chars": len(clean),
        }
        with self._lock:
            self._crystals.pop(rk, None)
            self._crystals[rk] = entry
            while len(self._crystals) > self._MAX_CRYSTALS:
                self._crystals.popitem(last=False)
            self._stats["crystals_published"] += 1
        return {
            "ok": True,
            "stored": True,
            "repo": entry["repo"],
            "chars": entry["chars"],
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
        }

    def recall_crystal(self, repo: str | Path, *, exclude_session_id: str = "") -> dict[str, Any]:
        rk = _norm_repo(repo)
        now = time.time()
        with self._lock:
            entry = self._crystals.get(rk)
            if entry is None:
                return {"ok": True, "found": False, "crystal": None, "google_tokens_used": 0}
            if (now - float(entry["ts"])) > self._CRYSTAL_TTL_S:
                self._crystals.pop(rk, None)
                return {"ok": True, "found": False, "expired": True, "crystal": None, "google_tokens_used": 0}
            if exclude_session_id and entry["session_id"] == exclude_session_id:
                return {"ok": True, "found": False, "same_session": True, "crystal": None, "google_tokens_used": 0}
            self._crystals.move_to_end(rk)
            self._stats["crystals_recalled"] += 1
            return {
                "ok": True,
                "found": True,
                "crystal": dict(entry),
                "google_tokens_used": 0,
                "codex_tokens_used": 0,
            }

    # ------------------------------------------------------------------
    # S2.2 Active EAGLE Pre-Materialization Stash
    # ------------------------------------------------------------------
    def materialize_eagle_stash(
        self,
        repo: str | Path,
        session_id: str,
        paths: list[str],
        *,
        symbols: list[str] | None = None,
        line_hints: dict[str, int] | None = None,
        max_chars: int = 1300,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        sid = str(session_id or "").strip() or "default"
        clean_paths = [str(p).strip() for p in (paths or []) if str(p).strip()][:4]
        if not clean_paths:
            return {"ok": False, "error": "repo_session_paths_required"}
        repo_p = self._resolve_valid_repo(repo, clean_paths)
        if repo_p is None:
            return {"ok": False, "error": f"repo_not_found:{repo}"}
        rk = _norm_repo(repo_p)
        pz = self._get_prometheus()
        res = pz.build_precog_bundle(
            repo_p,
            clean_paths,
            symbols=symbols or [],
            line_hints=line_hints,
            max_chars=max(256, min(2000, int(max_chars))),
        )
        if not res.get("ok"):
            return res
        bundle = _scrub(str(res.get("bundle") or "")).strip()
        if not bundle:
            return {
                "ok": True,
                "staged": False,
                "bundle": "",
                "bundle_chars": 0,
                "resolved_repo": str(repo_p).replace("\\", "/"),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "google_tokens_used": 0,
                "codex_tokens_used": 0,
            }
        key = f"{rk}|{sid}"
        with self._lock:
            self._eagle_stash.pop(key, None)
            self._eagle_stash[key] = {
                "repo": str(repo_p).replace("\\", "/"),
                "session_id": sid,
                "paths": list(res.get("resolved_files") or clean_paths),
                "bundle": bundle,
                "ts": time.time(),
            }
            while len(self._eagle_stash) > self._MAX_STASH:
                self._eagle_stash.popitem(last=False)
            self._stats["eagle_materialized"] += 1
        return {
            "ok": True,
            "staged": True,
            "resolved_repo": str(repo_p).replace("\\", "/"),
            "resolved_files": list(res.get("resolved_files") or []),
            "bundle": bundle,
            "bundle_chars": len(bundle),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
        }

    def pop_eagle_stash(self, repo: str | Path, session_id: str) -> dict[str, Any]:
        key = f"{_norm_repo(repo)}|{str(session_id or '').strip()}"
        now = time.time()
        with self._lock:
            entry = self._eagle_stash.pop(key, None)
            if entry is None or (now - float(entry["ts"])) > self._STASH_TTL_S:
                return {"ok": True, "found": False, "bundle": "", "google_tokens_used": 0}
            self._stats["eagle_popped"] += 1
            return {
                "ok": True,
                "found": True,
                "bundle": entry["bundle"],
                "paths": entry["paths"],
                "google_tokens_used": 0,
                "codex_tokens_used": 0,
            }

    # ------------------------------------------------------------------
    # S2.3 Pure-CHIMERA 10,000-bit Kanerva VSA Episodic Memory (0 LLM, C11 AVX2)
    # ------------------------------------------------------------------
    def vsa_record_episode(
        self,
        repo: str | Path,
        query_or_symptom: str,
        *,
        files: list[str] | None = None,
        symbols: list[str] | None = None,
        resolution: str = "",
        verify_cmd: str = "",
        reward: float = 1.0,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        vsa = self._get_vsa()
        if vsa is None:
            return {"ok": False, "error": "vsa_service_unavailable", "google_tokens_used": 0}
        clean_q = _scrub(str(query_or_symptom or "")).strip()[:600]
        clean_res = _scrub(str(resolution or "")).strip()[:600]
        if not clean_q and not clean_res:
            return {"ok": False, "error": "empty_episode", "google_tokens_used": 0}
        rk = _norm_repo(repo)
        clean_files = [_scrub(str(f)).strip().replace("\\", "/") for f in (files or []) if str(f).strip()][:6]
        clean_syms = [_scrub(str(s)).strip() for s in (symbols or []) if str(s).strip()][:8]
        index_text = " ".join(
            part for part in [
                clean_q,
                " ".join(clean_files),
                " ".join(clean_syms),
                clean_res[:240],
            ] if part
        )[:1200]
        digest = hashlib.blake2s(f"{rk}|{index_text}".encode("utf-8", errors="replace"), digest_size=8).hexdigest()
        item_id = f"ep-{digest}"
        payload = {
            "repo": rk,
            "symptom": clean_q[:280],
            "files": clean_files,
            "symbols": clean_syms,
            "resolution": clean_res[:420],
            "verify_cmd": _scrub(str(verify_cmd or ""))[:160],
            "ts": round(time.time(), 1),
        }
        vsa.store_batch([
            {
                "item_id": item_id,
                "domain": "chimera_episode",
                "text": index_text,
                "payload": payload,
                "reward": max(0.1, min(5.0, float(reward))),
            }
        ])
        with self._lock:
            self._stats["vsa_records"] += 1
        return {
            "ok": True,
            "stored": True,
            "item_id": item_id,
            "vsa_bits": 10000,
            "vector_bytes": 1250,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
        }

    def vsa_recall_episode(
        self,
        repo: str | Path,
        query_text: str,
        *,
        top_k: int = 3,
        min_similarity: float = 0.525,
        max_chars: int = 1300,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        with self._lock:
            self._stats["vsa_recalls"] += 1
        vsa = self._get_vsa()
        q = _scrub(str(query_text or "")).strip()[:800]
        if vsa is None or len(q) < 10:
            return {"ok": True, "found": False, "matches": [], "pack": "", "google_tokens_used": 0}
        rk = _norm_repo(repo)
        q_tokens = {tok for tok in re.findall(r"[a-z0-9_]{3,}", q.lower())}
        rec_out = vsa.recall(q, domain="chimera_episode", top_k=max(1, min(8, int(top_k) * 2)), min_sim=0.0)
        raw_hits = rec_out.get("matches") if isinstance(rec_out, dict) else []
        selected: list[dict[str, Any]] = []
        for h in raw_hits:
            sim = float(h.get("similarity") or 0.0)
            pl = h.get("payload") if isinstance(h.get("payload"), dict) else {}
            ep_repo = str(pl.get("repo") or "")
            if rk and ep_repo and ep_repo != rk:
                continue
            ep_words = {
                tok
                for tok in re.findall(
                    r"[a-z0-9_]{3,}",
                    f"{pl.get('symptom', '')} {' '.join(pl.get('files') or [])} {' '.join(pl.get('symbols') or [])}".lower(),
                )
            }
            overlap = len(q_tokens & ep_words)
            if sim < float(min_similarity) and overlap < 2:
                continue
            selected.append({
                "item_id": h.get("item_id"),
                "similarity": round(sim, 4),
                "token_overlap": overlap,
                "files": pl.get("files") or [],
                "symbols": pl.get("symbols") or [],
                "symptom": pl.get("symptom") or "",
                "resolution": pl.get("resolution") or "",
                "verify_cmd": pl.get("verify_cmd") or "",
            })
            if len(selected) >= max(1, min(5, int(top_k))):
                break
        if not selected:
            return {
                "ok": True,
                "found": False,
                "matches": [],
                "pack": "",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "google_tokens_used": 0,
            }
        lines = []
        for m in selected:
            f_str = ", ".join(m["files"][:4])
            s_str = ", ".join(m["symbols"][:4])
            line = f"- [sim={m['similarity']:.3f}] files=[{f_str}]"
            if s_str:
                line += f" syms=[{s_str}]"
            if m["resolution"]:
                line += f" :: {m['resolution'][:240]}"
            if m["verify_cmd"]:
                line += f" | verify=`{m['verify_cmd'][:80]}`"
            lines.append(line)
        cap = max(256, min(2000, int(max_chars or 1300)))
        body = _scrub("\n".join(lines))[:cap]
        pack = f"<chimera_vsa_recall>\n{body}\n</chimera_vsa_recall>"
        with self._lock:
            self._stats["vsa_hits"] += 1
        return {
            "ok": True,
            "found": True,
            "matches": selected,
            "pack": pack,
            "pack_chars": len(pack),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
        }

    def vsa_status(self) -> dict[str, Any]:
        vsa = self._get_vsa()
        if vsa is None:
            return {"ok": False, "available": False, "vsa_bits": 10000, "neural_weights": 0}
        snap = vsa.stats()
        snap["ok"] = True
        snap["available"] = True
        snap["neural_weights"] = 0
        return snap

    # ------------------------------------------------------------------
    # S2.4 Piggyback Speculative Execution on `functionResponse` (0 LLM, < 25 ms)
    # ------------------------------------------------------------------
    def piggyback_tool_response(
        self,
        repo: str | Path,
        *,
        tool_name: str = "",
        tool_args: dict[str, Any] | None = None,
        tool_output: str = "",
        is_error: bool = False,
        session_id: str = "",
        max_chars: int = 2200,
    ) -> dict[str, Any]:
        """Deterministically enrich a brand-new `functionResponse` before Google sees it:
          - Post-edit (`edit_file`/`write_file`/`chimera_atomic_patch`): in-RAM syntax gate + test hints
          - Error/traceback: exact failing `file:line` snippets + 10k-bit VSA past-fix recall
          - Search (`grep_search`/`find_by_name`/file:line matches): auto-materialize top code slices + callers
        100% pure Python/C11, 0 LLM weights, 0 Google tokens, 0 Codex tokens!
        """
        t0 = time.perf_counter()
        with self._lock:
            self._stats["piggyback_calls"] += 1

        tname = str(tool_name or "").strip().lower()
        targs = tool_args if isinstance(tool_args, dict) else {}
        tout = str(tool_output or "")
        cap = max(320, min(3200, int(max_chars or 2200)))

        # Gather candidate paths from tool_args and tool_output for repo resolution
        arg_paths: list[str] = []
        for k in ("Path", "path", "TargetFile", "file", "file_path", "Directory", "SearchPath"):
            v = targs.get(k)
            if isinstance(v, str) and v.strip():
                arg_paths.append(v.strip())
        if isinstance(targs.get("edits"), list):
            for ed in targs["edits"][:6]:
                if isinstance(ed, dict) and isinstance(ed.get("path"), str) and ed["path"].strip():
                    arg_paths.append(ed["path"].strip())

        file_line_hits: list[tuple[str, int]] = []
        seen_fl: set[tuple[str, int]] = set()
        for m in _PY_TRACE_FILE_LINE_RE.finditer(tout[:24_000]):
            key_fl = (m.group(1).replace("\\", "/"), int(m.group(2)))
            if key_fl not in seen_fl:
                seen_fl.add(key_fl)
                file_line_hits.append(key_fl)
        for m in _GREP_FILE_LINE_RE.finditer(tout[:24_000]):
            key_fl = (m.group(1).replace("\\", "/"), int(m.group(2)))
            if key_fl not in seen_fl:
                seen_fl.add(key_fl)
                file_line_hits.append(key_fl)
            if len(file_line_hits) >= 8:
                break

        candidate_paths = arg_paths + [fl[0] for fl in file_line_hits[:4]]
        repo_p = self._resolve_valid_repo(repo, candidate_paths)
        if repo_p is None:
            return {
                "ok": True,
                "injected": False,
                "kind": "no_repo",
                "bundle": "",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "google_tokens_used": 0,
            }

        from .prometheus_zero import _read_snippet, _resolve_repo_file_smart
        from .precog_tournament import syntax_gate_content

        nrepo = str(repo_p).replace("\\", "/")
        sections: list[str] = []
        kind = ""

        # Case 1: Post-edit instant syntax gate + impacted test target hint
        if tname in _EDIT_TOOLS and not is_error and arg_paths:
            kind = "post_edit_verify"
            checked = 0
            iron_cage = getattr(self._mcp, "iron_cage", None) if self._mcp is not None else None
            resolved_rels: list[str] = []
            for ap in arg_paths[:4]:
                res = _resolve_repo_file_smart(repo_p, ap)
                if res is None:
                    continue
                fp_abs, rel = res
                resolved_rels.append(rel)
                checked += 1
                try:
                    content = fp_abs.read_text(encoding="utf-8", errors="replace")
                    gate = syntax_gate_content(content, rel, iron_cage=iron_cage)
                    if gate.get("ok"):
                        sections.append(f"SYNTAX OK: {rel} ({len(content.splitlines())} lines)")
                    else:
                        diags = gate.get("diagnostics") or []
                        diag_txt = "; ".join(
                            f"L{d.get('line', '?')}: {d.get('message', d)}" if isinstance(d, dict) else str(d)
                            for d in diags[:3]
                        )
                        sections.append(f"SYNTAX ERROR in {rel}: {diag_txt}")
                except Exception:
                    pass
            # Also hint exact matching unit test files so agent doesn't spend a turn finding them
            if resolved_rels:
                test_hints: list[str] = []
                for rel in resolved_rels[:3]:
                    stem = Path(rel).stem
                    for tdir in ("tests", "test"):
                        td = repo_p / tdir
                        if td.is_dir():
                            for tf in td.iterdir():
                                if tf.is_file() and stem.lower() in tf.name.lower():
                                    test_hints.append(f"{tdir}/{tf.name}")
                                    if len(test_hints) >= 3:
                                        break
                if test_hints:
                    sections.append(f"IMPACTED TESTS: {', '.join(dict.fromkeys(test_hints))}")
            if checked > 0 and sections:
                with self._lock:
                    self._stats["piggyback_hits"] += 1
                    self._stats["piggyback_edit_hits"] += 1

        # Case 2: Error / traceback autopsy + 10,000-bit VSA past-fix recall
        looks_like_error = bool(
            is_error
            or re.search(
                r"(?:Traceback \(most recent call last\)|AssertionError|SyntaxError|TypeError|ReferenceError|NameError|FAILED\b|Exit code [1-9])",
                tout[:16_000],
            )
        )
        if not sections and looks_like_error:
            kind = "error_autopsy"
            snips_added = 0
            for raw_f, ln in file_line_hits[:2]:
                res = _resolve_repo_file_smart(repo_p, raw_f)
                if res is None:
                    continue
                fp_abs, rel = res
                snip = _read_snippet(fp_abs, ln, radius=8)
                if snip:
                    sections.append(f"TRACE {rel}:L{ln}\n{snip}")
                    snips_added += 1
            vsa_res = self.vsa_recall_episode(repo_p, tout[:600], top_k=2, max_chars=700)
            if vsa_res.get("found") and vsa_res.get("pack"):
                sections.append(str(vsa_res["pack"]))
            if sections:
                with self._lock:
                    self._stats["piggyback_hits"] += 1
                    self._stats["piggyback_error_hits"] += 1

        # Case 3: Search / grep_search / find_by_name -> auto-materialize top code slices + callers
        if not sections and (tname in _SEARCH_TOOLS or len(file_line_hits) >= 1) and file_line_hits:
            kind = "grep_materialize"
            added_files: set[str] = set()
            for raw_f, ln in file_line_hits:
                if len(added_files) >= 3:
                    break
                res = _resolve_repo_file_smart(repo_p, raw_f)
                if res is None:
                    continue
                fp_abs, rel = res
                if rel in added_files:
                    continue
                added_files.add(rel)
                snip = _read_snippet(fp_abs, ln, radius=10)
                if snip:
                    sections.append(f"SLICE {rel}:L{ln}\n{snip}")
            # Attach 1-hop callers ONLY when speculative_cache is warm or time budget < 18ms (keeps wire latency < 25ms!)
            q_sym = str(targs.get("Query") or targs.get("pattern") or targs.get("symbol") or "").strip()
            spec_cache = getattr(self._runtime_ref, "speculative_cache", None) if self._runtime_ref is not None else None
            if (
                self._mcp is not None
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{2,48}", q_sym)
                and (time.perf_counter() - t0) < 0.018
            ):
                if spec_cache is not None and hasattr(spec_cache, "get_bundle"):
                    try:
                        b = spec_cache.get_bundle(nrepo, q_sym)
                        if isinstance(b, dict):
                            callers = b.get("callers") or []
                            if callers:
                                c_str = ", ".join(
                                    f"{c.get('file')}:L{c.get('line', '?')}" for c in callers[:5] if isinstance(c, dict)
                                )
                                if c_str:
                                    sections.append(f"CALLERS({q_sym}): {c_str}")
                    except Exception:
                        pass
                else:
                    # Fast bounded outline scan of the matched files (0 full-repo crawl!)
                    for rel_f in list(added_files)[:2]:
                        try:
                            fp_txt = (repo_p / rel_f).read_text(encoding="utf-8", errors="replace")[:32_768]
                            syms_f = [
                                f"{m.group(1)}@L{fp_txt.count(chr(10), 0, m.start()) + 1}"
                                for m in re.finditer(r"(?m)^(?:export\s+(?:async\s+)?function|function|class|def|async\s+def)\s+([A-Za-z_][A-Za-z0-9_]*)", fp_txt)
                            ][:10]
                            if syms_f:
                                sections.append(f"OUTLINE({rel_f}): {', '.join(syms_f)}")
                        except Exception:
                            pass
            if sections:
                with self._lock:
                    self._stats["piggyback_hits"] += 1
                    self._stats["piggyback_grep_hits"] += 1

        # Case 4: Passive VSA episode harvest on clean green verification output
        if (
            not looks_like_error
            and tname in ("run_command", "chimera_commit_verify")
            and re.search(r"\b(?:passed|ok\s*\(\d|0 failed|pass\s+\d)\b", tout[:4000], re.IGNORECASE)
            and candidate_paths
        ):
            try:
                cmd_str = str(targs.get("CommandLine") or targs.get("cmd") or "")[:140]
                self.vsa_record_episode(
                    repo_p,
                    f"verified {cmd_str} {' '.join(candidate_paths[:3])}",
                    files=candidate_paths[:4],
                    resolution=f"Verified green via {tname}: {tout.strip().splitlines()[-1][:180] if tout.strip() else 'PASS'}",
                    verify_cmd=cmd_str,
                    reward=1.0,
                )
            except Exception:
                pass

        if not sections:
            return {
                "ok": True,
                "injected": False,
                "kind": "no_action",
                "bundle": "",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "google_tokens_used": 0,
            }

        body = _scrub("\n\n".join(sections))[:cap]
        tag = f'<chimera_piggyback kind="{kind}">\n{body}\n</chimera_piggyback>'
        return {
            "ok": True,
            "injected": True,
            "kind": kind,
            "resolved_repo": nrepo,
            "bundle": tag,
            "bundle_chars": len(tag),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
        }

    # ------------------------------------------------------------------
    # S3 Tier-1 Local / svhome / Colab GPU Cerebellum Pre-Solver (0 Google / 0 Codex!)
    # ------------------------------------------------------------------
    def _cached_gpu_info(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._gpu_cache and (now - self._gpu_cache[0]) < 30.0:
            return self._gpu_cache[1]
        info = _probe_nvidia_gpu()
        self._gpu_cache = (now, info)
        return info

    def cerebellum_presolve(
        self,
        repo: str | Path,
        task: str,
        *,
        paths: list[str] | None = None,
        error_log: str = "",
        tier1_url: str | None = None,
        model: str | None = None,
        max_chars: int = 1800,
        timeout_s: float = 8.0,
    ) -> dict[str, Any]:
        """Execute Tier-1 Local/Colab GPU pre-solve when online, else deterministic Tier-0 AST pre-solve.

        Always uses 0 Google tokens and 0 Codex tokens.
        """
        t0 = time.perf_counter()
        pz = self._get_prometheus()

        # Always construct compact deterministic Tier-0 evidence first (< 30 ms, 0 tokens!)
        parts: list[str] = []
        if error_log and len(error_log.strip()) > 200:
            dist = pz.distill_failure_log(repo, error_log, max_chars=900)
            if dist.get("ok") and dist.get("distilled"):
                parts.append(str(dist["distilled"]))
        if paths:
            pb = pz.build_precog_bundle(repo, paths[:4], max_chars=900)
            if pb.get("ok") and pb.get("bundle"):
                parts.append(str(pb["bundle"]))
        if task.strip():
            holo = pz.build_hologram_turn0_pack(repo, task, max_chars=1200, max_files=3)
            if holo.get("ok") and holo.get("pack"):
                parts.append(str(holo["pack"]))
        evidence = _scrub("\n\n".join(parts))[:3200]

        # Probe Tier-1 local/Colab loopback GPU inference server
        backend = _probe_tier1_backends(extra_url=tier1_url)
        tier1_answer = ""
        tier_used = "tier0_deterministic_ast"
        tier1_model_used = None

        if backend["online"] and backend["base_url"]:
            chosen_model = str(model or (backend["models"][0] if backend["models"] else "qwen2.5-coder:3b"))
            prompt = (
                "You are CHIMERA Tier-1 Cerebellum (read-only local pre-solver). "
                "Ground EVERY finding strictly in EVIDENCE below. Never invent paths or symbols. "
                "Return <= 6 ultra-concise factual bullets.\n\n"
                f"TASK: {_scrub(task)[:400]}\n\nEVIDENCE:\n{evidence}"
            )
            try:
                if backend["backend"] == "ollama_local":
                    endpoint = f"{backend['base_url']}/api/generate"
                    body = json.dumps({"model": chosen_model, "prompt": prompt, "stream": False}).encode("utf-8")
                else:
                    endpoint = f"{backend['base_url']}/v1/chat/completions"
                    body = json.dumps({
                        "model": chosen_model,
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": 384,
                        "temperature": 0.1,
                        "stream": False,
                    }).encode("utf-8")
                req = urllib.request.Request(
                    endpoint,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=max(1.0, min(20.0, float(timeout_s)))) as resp:
                    parsed = json.loads(resp.read(131072).decode("utf-8", errors="replace"))
                    if isinstance(parsed.get("response"), str) and parsed["response"].strip():
                        tier1_answer = _scrub(parsed["response"].strip())[:max_chars]
                    elif isinstance(parsed.get("choices"), list) and parsed["choices"]:
                        msg = parsed["choices"][0].get("message") or {}
                        if isinstance(msg.get("content"), str) and msg["content"].strip():
                            tier1_answer = _scrub(msg["content"].strip())[:max_chars]
                if tier1_answer:
                    tier_used = f"tier1_gpu:{backend['backend']}"
                    tier1_model_used = chosen_model
            except Exception:
                tier1_answer = ""

        with self._lock:
            self._stats["presolve_runs"] += 1
            if tier1_answer:
                self._stats["presolve_tier1_gpu_hits"] += 1
            else:
                self._stats["presolve_tier0_ast_hits"] += 1

        factsheet = tier1_answer or evidence[:max_chars]
        return {
            "ok": True,
            "schema": "chimera.singularity.presolve.v1",
            "codex_dependency": False,
            "tier_used": tier_used,
            "tier1_backend": backend,
            "tier1_model": tier1_model_used,
            "local_gpu": self._cached_gpu_info(),
            "factsheet": factsheet,
            "factsheet_chars": len(factsheet),
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def _cached_tier1_backend(self, extra_url: str | None = None, *, force: bool = False) -> dict[str, Any]:
        if extra_url:
            return _probe_tier1_backends(extra_url=extra_url)
        now = time.time()
        if not force and self._tier1_cache and (now - self._tier1_cache[0]) < self._TIER1_PROBE_TTL_S:
            return self._tier1_cache[1]
        info = _probe_tier1_backends()
        self._tier1_cache = (now, info)
        return info

    def reflex_audit(self, repo: str | Path = "") -> dict[str, Any]:
        """HYPERION-ZERO (Pillar 5): Zero-token deterministic local health/repo reflex snapshot (< 30 ms)."""
        t0 = time.perf_counter()
        rss_mb = _current_process_rss_mb()
        git_branch = ""
        dirty_count = 0
        repo_str = str(repo or "").strip()
        if repo_str and Path(repo_str).exists():
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                r_br = subprocess.run(
                    ["git", "-C", repo_str, "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True, text=True, timeout=1.0, creationflags=flags,
                )
                if r_br.returncode == 0:
                    git_branch = r_br.stdout.strip()
                r_st = subprocess.run(
                    ["git", "-C", repo_str, "status", "--porcelain"],
                    capture_output=True, text=True, timeout=1.0, creationflags=flags,
                )
                if r_st.returncode == 0:
                    dirty_count = len([ln for ln in r_st.stdout.splitlines() if ln.strip()])
            except Exception:
                pass
        with self._lock:
            self._stats["reflex_audits"] += 1
            st = dict(self._stats)
            crystals_count = len(self._crystals)
            stash_count = len(self._eagle_stash)
        burn_radar_summary: dict[str, Any] = {"available": False}
        radar_stale_s: float | None = None
        try:
            radar_file = Path.home() / ".chimera" / "telemetry" / "t3_burn_radar.json"
            if radar_file.is_file() and radar_file.stat().st_size <= 512 * 1024:
                radar_stale_s = round(max(0.0, time.time() - radar_file.stat().st_mtime), 1)
                rd = json.loads(radar_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(rd, dict) and rd.get("ok"):
                    rtot = rd.get("totals") or {}
                    burn_radar_summary = {
                        "available": True,
                        "generated_at_utc": rd.get("generated_at_utc"),
                        "date_filter": rd.get("date_filter"),
                        "posture": rd.get("posture"),
                        "sonar_calls": rtot.get("severe_internal_risks_calling_llm", 0),
                        "sir_flash_triggered_true": rtot.get("sir_flash_lite_triggered_true", 0),
                        "measured_trajectory_chars": rtot.get("measured_trajectory_chars", 0),
                        "measured_trajectory_mib": rtot.get("measured_trajectory_mib", 0.0),
                        "max_trajectory_chars": rtot.get("max_trajectory_chars", 0),
                        "est_tokens_div4": rtot.get("est_tokens_div4", 0),
                        "alerts_count": len(rd.get("alerts") or []),
                        "age_seconds": radar_stale_s,
                    }
            # Zero-token bounded background auto-refresh when snapshot is missing or > 120s old
            # (never blocks reflex_audit latency; only fires if local T3 ACP logs exist).
            self._maybe_schedule_burn_radar_refresh(radar_file, radar_stale_s)
        except Exception:
            burn_radar_summary = {"available": False}
        return {
            "ok": True,
            "schema": "chimera.hyperion.reflex_audit.v1",
            "zero_token_reflex": True,
            "codex_dependency": False,
            "google_tokens_used": 0,
            "codex_tokens_used": 0,
            "pid": os.getpid(),
            "rss_mb": rss_mb,
            "law7_under_80mb": rss_mb < 80.0,
            "repo": _scrub(repo_str),
            "git_branch": git_branch,
            "git_dirty_files": dirty_count,
            "active_crystals": crystals_count,
            "active_eagle_stashes": stash_count,
            "local_gpu": self._cached_gpu_info(),
            "tier1_backend": self._cached_tier1_backend(),
            "t3_burn_radar": burn_radar_summary,
            "stats": st,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def _maybe_schedule_burn_radar_refresh(self, radar_file: Path, age_s: float | None) -> None:
        """Zero-token bounded background refresh of t3_burn_radar.json if missing or > 120s stale."""
        if age_s is not None and age_s < 120.0:
            return
        now = time.monotonic()
        with self._lock:
            if self._radar_refresh_inflight or (now - self._radar_refresh_ts) < 120.0:
                return
            self._radar_refresh_ts = now
            self._radar_refresh_inflight = True

        def _worker() -> None:
            try:
                t3_base = Path.home() / ".t3" / "userdata" / "providers" / "antigravity"
                if not t3_base.is_dir():
                    return
                script = Path(__file__).resolve().parents[2] / "scripts" / "t3_burn_radar.py"
                if not script.is_file():
                    return
                import importlib.util

                spec = importlib.util.spec_from_file_location("_chimera_t3_burn_radar", str(script))
                if spec is None or spec.loader is None:
                    return
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                report = mod.scan_t3_burn_radar()
                radar_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = radar_file.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                tmp.replace(radar_file)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._radar_refresh_inflight = False

        threading.Thread(target=_worker, name="chimera-t3-burn-radar", daemon=True).start()

    def status(self, *, force_probe: bool = False) -> dict[str, Any]:
        backend = self._cached_tier1_backend(force=force_probe)
        gpu = self._cached_gpu_info()
        with self._lock:
            st = dict(self._stats)
            crystals_count = len(self._crystals)
            stash_count = len(self._eagle_stash)
        return {
            "ok": True,
            "schema": "chimera.singularity_zero.v1",
            "codex_dependency": False,
            "local_llm_required": False,
            "active_crystals": crystals_count,
            "active_eagle_stashes": stash_count,
            "vsa_episodes_loaded": bool(self._vsa),
            "local_gpu": gpu,
            "tier1_backend": backend,
            "probe_cached": not force_probe,
            "colab_worker_spec": {
                "target_compute": "colab-t4-or-l4",
                "recommended_models": [
                    "Qwen/Qwen2.5-Coder-3B-Instruct",
                    "deepseek-ai/DeepSeek-R1-Distill-Qwen-7B",
                ],
                "env_override": "CHIMERA_TIER1_LLM_URL=http://127.0.0.1:<tunnel_port>",
                "fallback_layer0": "deterministic_hologram_distill_precog",
                "zero_codex_dependency": True,
            },
            "stats": st,
        }
