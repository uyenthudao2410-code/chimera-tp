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

    def __init__(self, *, mcp_server: Any = None, runtime_ref: Any = None) -> None:
        self._mcp = mcp_server
        self._runtime_ref = runtime_ref
        self._lock = threading.Lock()
        self._crystals: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._eagle_stash: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._gpu_cache: tuple[float, dict[str, Any]] | None = None
        self._tier1_cache: tuple[float, dict[str, Any]] | None = None
        self._radar_refresh_ts: float = 0.0
        self._radar_refresh_inflight: bool = False
        self._stats: dict[str, int] = {
            "crystals_published": 0,
            "crystals_recalled": 0,
            "eagle_materialized": 0,
            "eagle_popped": 0,
            "presolve_runs": 0,
            "presolve_tier1_gpu_hits": 0,
            "presolve_tier0_ast_hits": 0,
            "reflex_audits": 0,
            "google_tokens_spent": 0,
            "codex_tokens_spent": 0,
        }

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
        max_chars: int = 1100,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        rk = _norm_repo(repo)
        sid = str(session_id or "").strip()
        if not rk or not sid or not paths:
            return {"ok": False, "error": "repo_session_paths_required"}
        pz = self._get_prometheus()
        res = pz.build_precog_bundle(repo, paths[:4], symbols=symbols or [], max_chars=max(256, min(1600, int(max_chars))))
        if not res.get("ok"):
            return res
        bundle = _scrub(str(res.get("bundle") or "")).strip()
        key = f"{rk}|{sid}"
        with self._lock:
            self._eagle_stash.pop(key, None)
            self._eagle_stash[key] = {
                "repo": str(repo).replace("\\", "/"),
                "session_id": sid,
                "paths": [str(p) for p in paths[:4]],
                "bundle": bundle,
                "ts": time.time(),
            }
            while len(self._eagle_stash) > self._MAX_STASH:
                self._eagle_stash.popitem(last=False)
            self._stats["eagle_materialized"] += 1
        return {
            "ok": True,
            "staged": True,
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
            "active_crystals": crystals_count,
            "active_eagle_stashes": stash_count,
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
