"""CHIMERA Parallel Topological DAG Batch Executor (`exec_batch`) + Time-Travel Precog.

Collapses multi-step shell/build/test workflows into ONE MCP / HTTP call with:
  - Kahn topological sort + cycle detection + Windows case-insensitive duplicate-ID rejection
  - Wave-level parallelism (`ThreadPoolExecutor`, bounded concurrency)
  - `after` (require upstream ok) and `after_any` (run regardless of upstream failure)
  - `OUT_<id>` and `FILE_<id>` environment propagation to downstream DAG jobs
  - Zero-stall `DirectExecEngine` execution (WarmWorkerPool + 50ms probe + 30s circuit + 150ms pipe-detach)
  - BLAKE2s workspace-fingerprinted Time-Travel Result Cache + background `prewarm_batch` (< 1 ms hit)
  - Birth-time 7-kind `smart_digest`, BM25 `query`, or breadcrumb `find` distillation (<= 8.8 KB wire summary)
"""

from __future__ import annotations

import collections
import copy
import hashlib
import json
import os
import re
import shlex
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .smart_digest import (
    extract_find_with_breadcrumbs,
    extract_query_chunks,
    get_smart_digest_stats,
    smart_digest,
    truncate_utf8_fence_safe,
)
from .spine_client import DEFAULT_PIPE_DETACH_MS, spine_circuit_status

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_MAX_JOBS = 16
_MAX_CONCURRENCY = 4
_MAX_OUT_ENV_CHARS = 4096
_DEFAULT_COMBINED_BUDGET = 8800
_BATCH_CACHE_MAX = 32
_BATCH_CACHE_TTL_S = 60.0
_FP_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "target",
    "dist", "build", ".next", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})
_MUTATING_BINS = frozenset({
    "rm", "rmdir", "del", "erase", "mv", "move", "cp", "copy", "xcopy", "robocopy",
    "mkdir", "md", "touch", "chmod", "chown", "kill", "taskkill", "pkill",
    "dd", "mkfs", "format", "tee", "truncate", "patch", "apply",
})
_MUTATING_GIT_SUBCMDS = frozenset({
    "add", "commit", "push", "pull", "merge", "rebase", "reset", "checkout",
    "switch", "clean", "stash", "cherry-pick", "revert", "am", "apply", "rm", "mv",
})
_MUTATING_CODE_RE = re.compile(
    r"\b(?:writeFile|writeFileSync|appendFile|unlink|rmSync|mkdirSync|renameSync|"
    r"write_text|write_bytes|os\.remove|os\.unlink|shutil\.rmtree|open\([^)]*['\"][wax+])"
)


def compute_workspace_fingerprint(root: Path, *, max_entries: int = 1200) -> str:
    """Fast (<1-2 ms) BLAKE2s workspace fingerprint covering git state + shallow/source mtimes."""
    h = hashlib.blake2s(digest_size=16)
    try:
        root_resolved = root.resolve()
        h.update(str(root_resolved).encode("utf-8", errors="replace"))
    except OSError:
        return "fp_err"

    # 1. Track .git HEAD + ref + index mtimes/sizes (instant commit/stage invalidation)
    git_dir = root_resolved / ".git"
    if git_dir.is_dir():
        for rel in ("HEAD", "index", "FETCH_HEAD"):
            p = git_dir / rel
            try:
                st = p.stat()
                h.update(f"g:{rel}:{st.st_mtime_ns}:{st.st_size};".encode("utf-8"))
                if rel == "HEAD" and st.st_size <= 256:
                    head_txt = p.read_text(encoding="utf-8", errors="ignore").strip()
                    h.update(head_txt.encode("utf-8"))
                    if head_txt.startswith("ref: "):
                        ref_p = git_dir / head_txt[5:].strip()
                        try:
                            rst = ref_p.stat()
                            h.update(f"r:{rst.st_mtime_ns}:{rst.st_size};".encode("utf-8"))
                        except OSError:
                            pass
            except OSError:
                pass

    # 2. Bounded BFS over workspace files (mtime_ns + size)
    scanned = 0
    queue_dirs: collections.deque[tuple[Path, int]] = collections.deque([(root_resolved, 0)])
    while queue_dirs and scanned < max_entries:
        cur_dir, depth = queue_dirs.popleft()
        try:
            with os.scandir(cur_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for ent in entries:
            if scanned >= max_entries:
                break
            name = ent.name
            if name in _FP_SKIP_DIRS:
                continue
            try:
                if ent.is_dir(follow_symlinks=False):
                    if depth < 3:
                        queue_dirs.append((Path(ent.path), depth + 1))
                elif ent.is_file(follow_symlinks=False):
                    st = ent.stat(follow_symlinks=False)
                    h.update(f"{depth}:{name}:{st.st_mtime_ns}:{st.st_size};".encode("utf-8", errors="replace"))
                    scanned += 1
            except OSError:
                continue
    return h.hexdigest()


def _is_job_cacheable(spec: dict[str, Any]) -> bool:
    """Return True if a DAG job appears side-effect-free for Time-Travel caching."""
    if spec.get("cacheable") is False:
        return False
    if spec.get("cacheable") is True:
        return True
    argv = spec.get("argv") or []
    if not argv:
        return False
    exe = Path(argv[0]).stem.lower()
    if exe in _MUTATING_BINS:
        return False
    if exe == "git" and len(argv) >= 2 and argv[1].lower() in _MUTATING_GIT_SUBCMDS:
        return False
    if exe in ("npm", "pnpm", "yarn", "pip", "pip3") and len(argv) >= 2:
        if argv[1].lower() in ("install", "i", "add", "remove", "uninstall", "publish", "update", "upgrade"):
            return False
    if exe in ("node", "python", "python3") and len(argv) >= 3 and argv[1] in ("-e", "--eval", "-c"):
        if _MUTATING_CODE_RE.search(argv[2]):
            return False
    # Shell redirection / inline shell mutation markers
    joined = " ".join(argv)
    if any(tok in joined for tok in (" > ", " >> ", "Remove-Item", "Set-Content", "Out-File")):
        return False
    return True


def _normalize_argv(raw_job: dict[str, Any]) -> list[str]:
    argv = raw_job.get("argv")
    if isinstance(argv, list) and argv:
        return [str(x) for x in argv if str(x)]
    cmd = raw_job.get("cmd")
    if isinstance(cmd, list) and cmd:
        return [str(x) for x in cmd if str(x)]
    if isinstance(cmd, str) and cmd.strip():
        try:
            parts = shlex.split(cmd.strip(), posix=(os.name != "nt"))
            cleaned = []
            for p in parts:
                if len(p) >= 2 and ((p[0] == '"' and p[-1] == '"') or (p[0] == "'" and p[-1] == "'")):
                    cleaned.append(p[1:-1])
                else:
                    cleaned.append(p)
            return [x for x in cleaned if x]
        except ValueError:
            return cmd.strip().split()
    return []


def validate_exec_dag(jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate DAG jobs, reject cycles/missing deps/case-colliding IDs, and return topological waves."""
    if not isinstance(jobs, list) or not jobs:
        return {"ok": False, "error": "jobs_must_be_non_empty_list"}
    if len(jobs) > _MAX_JOBS:
        return {"ok": False, "error": f"too_many_jobs: max={_MAX_JOBS}, got={len(jobs)}"}

    normalized: list[dict[str, Any]] = []
    seen_lower: dict[str, str] = {}
    by_id: dict[str, dict[str, Any]] = {}

    for idx, raw in enumerate(jobs):
        if not isinstance(raw, dict):
            return {"ok": False, "error": f"job_at_{idx}_must_be_object"}
        jid = str(raw.get("id") or f"j{idx + 1}").strip()
        if not _JOB_ID_RE.match(jid):
            return {"ok": False, "error": f"invalid_job_id:{jid}"}
        low = jid.lower()
        if low in seen_lower:
            return {"ok": False, "error": f"duplicate_job_id_case_insensitive:{jid}=={seen_lower[low]}"}
        seen_lower[low] = jid

        argv = _normalize_argv(raw)
        if not argv:
            return {"ok": False, "error": f"empty_argv_for_job:{jid}"}

        after_raw = raw.get("after") or []
        after_any_raw = raw.get("after_any") or []
        if isinstance(after_raw, str):
            after_raw = [after_raw]
        if isinstance(after_any_raw, str):
            after_any_raw = [after_any_raw]
        after = [str(x).strip() for x in after_raw if str(x).strip()]
        after_any = [str(x).strip() for x in after_any_raw if str(x).strip()]

        spec = {
            "id": jid,
            "argv": argv,
            "cwd": raw.get("cwd"),
            "after": after,
            "after_any": after_any,
            "timeout_s": float(raw.get("timeout_s") or 30.0),
            "pipe_detach_ms": int(raw.get("pipe_detach_ms") or DEFAULT_PIPE_DETACH_MS),
            "stdin_text": raw.get("stdin_text"),
            "env": (dict(raw["env"]) if isinstance(raw.get("env"), dict) else {}),
            "digest_budget": int(raw.get("digest_budget") or raw.get("max_preview_chars") or 1800),
            "query": (str(raw["query"]).strip() if raw.get("query") else None),
            "find": (str(raw["find"]).strip() if raw.get("find") else None),
            "hint_kind": (str(raw["hint_kind"]).strip().lower() if raw.get("hint_kind") else None),
            "cacheable": (bool(raw["cacheable"]) if "cacheable" in raw else None),
            "use_warm_pool": bool(raw.get("use_warm_pool", True)),
        }
        normalized.append(spec)
        by_id[jid] = spec

    # Validate dependencies & build Kahn indegree graph
    indegree: dict[str, int] = {j["id"]: 0 for j in normalized}
    dependents: dict[str, list[str]] = {j["id"]: [] for j in normalized}
    for j in normalized:
        jid = j["id"]
        all_deps = list(dict.fromkeys(j["after"] + j["after_any"]))
        for dep in all_deps:
            if dep == jid:
                return {"ok": False, "error": f"self_dependency:{jid}"}
            if dep not in by_id:
                return {"ok": False, "error": f"unknown_dependency:{jid}->{dep}"}
            indegree[jid] += 1
            dependents[dep].append(jid)

    # Kahn topological layering into parallel waves
    waves: list[list[str]] = []
    ready = [j["id"] for j in normalized if indegree[j["id"]] == 0]
    visited = 0
    while ready:
        waves.append(list(ready))
        next_ready: list[str] = []
        for cur in ready:
            visited += 1
            for nxt in dependents[cur]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    next_ready.append(nxt)
        ready = next_ready

    if visited != len(normalized):
        return {"ok": False, "error": "dag_cycle_detected"}

    return {"ok": True, "jobs": normalized, "by_id": by_id, "waves": waves}


class ExecBatchEngine:
    """Executes validated topological DAG batches with WarmWorkerPool & Time-Travel Precog."""

    def __init__(self, direct_exec: Any) -> None:
        self.direct_exec = direct_exec
        self._lock = threading.Lock()
        self._batch_cache: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._inflight_prewarms: set[str] = set()
        self._stats: dict[str, Any] = {
            "batches": 0,
            "jobs_total": 0,
            "jobs_ok": 0,
            "jobs_failed": 0,
            "jobs_skipped": 0,
            "parallel_waves": 0,
            "llm_turns_collapsed": 0,
            "pipe_detaches": 0,
            "warm_pool_hits": 0,
            "cache_hits": 0,
            "time_travel_hits": 0,
            "prewarms_started": 0,
            "prewarms_completed": 0,
            "bytes_before": 0,
            "bytes_after": 0,
            "bytes_saved": 0,
        }

    def _make_cache_key(
        self,
        workspace_fp: str,
        normalized_jobs: list[dict[str, Any]],
        base_cwd: Path,
        fail_fast: bool,
        cap_total: int,
    ) -> str:
        payload = json.dumps(
            {
                "fp": workspace_fp,
                "cwd": str(base_cwd),
                "ff": bool(fail_fast),
                "cap": int(cap_total),
                "jobs": normalized_jobs,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.blake2s(payload.encode("utf-8"), digest_size=16).hexdigest()

    def _lookup_cache(self, key: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._batch_cache.get(key)
            if entry is None:
                return None
            if (now - entry["stored_at"]) > _BATCH_CACHE_TTL_S:
                self._batch_cache.pop(key, None)
                return None
            self._batch_cache.move_to_end(key)
            return {
                "result": copy.deepcopy(entry["result"]),
                "prewarmed": bool(entry.get("prewarmed", False)),
            }

    def _store_cache(self, key: str, result: dict[str, Any], *, prewarmed: bool = False) -> None:
        with self._lock:
            self._batch_cache[key] = {
                "stored_at": time.monotonic(),
                "prewarmed": prewarmed,
                "result": copy.deepcopy(result),
            }
            self._batch_cache.move_to_end(key)
            while len(self._batch_cache) > _BATCH_CACHE_MAX:
                self._batch_cache.popitem(last=False)

    def clear_cache(self) -> None:
        with self._lock:
            self._batch_cache.clear()

    def prewarm_batch(
        self,
        jobs: list[dict[str, Any]],
        *,
        cwd: str | Path = ".",
        fail_fast: bool = False,
        max_concurrency: int = 2,
        combined_budget_bytes: int = _DEFAULT_COMBINED_BUDGET,
        confine_root: str | Path | None = None,
    ) -> dict[str, Any]:
        """Speculatively pre-execute a cacheable DAG in a background daemon thread."""
        base_cwd = Path(cwd).resolve()
        if not base_cwd.is_dir():
            return {"ok": False, "scheduled": False, "error": "cwd_not_found"}
        plan = validate_exec_dag(jobs)
        if not plan.get("ok"):
            return {"ok": False, "scheduled": False, "error": plan.get("error")}
        if not all(_is_job_cacheable(j) for j in plan["jobs"]):
            return {"ok": True, "scheduled": False, "reason": "non_cacheable_mutating_job"}

        cap_total = max(512, min(32768, int(combined_budget_bytes or _DEFAULT_COMBINED_BUDGET)))
        fp = compute_workspace_fingerprint(base_cwd)
        cache_key = self._make_cache_key(fp, plan["jobs"], base_cwd, fail_fast, cap_total)

        if self._lookup_cache(cache_key) is not None:
            return {"ok": True, "scheduled": False, "reason": "already_cached", "cache_key": cache_key}

        with self._lock:
            if cache_key in self._inflight_prewarms:
                return {"ok": True, "scheduled": False, "reason": "already_inflight", "cache_key": cache_key}
            self._inflight_prewarms.add(cache_key)
            self._stats["prewarms_started"] += 1

        def _bg() -> None:
            try:
                self.run_batch(
                    jobs,
                    cwd=base_cwd,
                    fail_fast=fail_fast,
                    max_concurrency=max_concurrency,
                    combined_budget_bytes=cap_total,
                    confine_root=confine_root,
                    use_cache=True,
                    force=True,
                    _is_prewarm=True,
                )
                with self._lock:
                    self._stats["prewarms_completed"] += 1
            except Exception:
                pass
            finally:
                with self._lock:
                    self._inflight_prewarms.discard(cache_key)

        threading.Thread(target=_bg, name=f"chimera-precog-{cache_key[:8]}", daemon=True).start()
        return {"ok": True, "scheduled": True, "cache_key": cache_key, "workspace_fp": fp}

    def run_batch(
        self,
        jobs: list[dict[str, Any]],
        *,
        cwd: str | Path = ".",
        fail_fast: bool = False,
        max_concurrency: int = _MAX_CONCURRENCY,
        combined_budget_bytes: int = _DEFAULT_COMBINED_BUDGET,
        confine_root: str | Path | None = None,
        use_cache: bool = True,
        force: bool = False,
        _is_prewarm: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        base_cwd = Path(cwd).resolve()
        if not base_cwd.is_dir():
            return {"ok": False, "error": "cwd_not_found", "cwd": str(base_cwd)}
        confine = Path(confine_root).resolve() if confine_root is not None else None

        plan = validate_exec_dag(jobs)
        if not plan.get("ok"):
            return plan

        by_id: dict[str, dict[str, Any]] = plan["by_id"]
        waves: list[list[str]] = plan["waves"]
        ordered_ids = [j["id"] for j in plan["jobs"]]
        workers = max(1, min(_MAX_CONCURRENCY, int(max_concurrency or _MAX_CONCURRENCY)))
        cap_total = max(512, min(32768, int(combined_budget_bytes or _DEFAULT_COMBINED_BUDGET)))

        batch_cacheable = use_cache and all(_is_job_cacheable(j) for j in plan["jobs"])
        workspace_fp: str | None = None
        cache_key: str | None = None
        if batch_cacheable:
            workspace_fp = compute_workspace_fingerprint(base_cwd)
            cache_key = self._make_cache_key(workspace_fp, plan["jobs"], base_cwd, fail_fast, cap_total)
            if not force:
                hit = self._lookup_cache(cache_key)
                if hit is not None:
                    cached = hit["result"]
                    was_prewarm = hit["prewarmed"]
                    cached["cache_hit"] = True
                    cached["time_travel_hit"] = was_prewarm
                    cached["workspace_fp"] = workspace_fp
                    cached["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                    with self._lock:
                        self._stats["cache_hits"] += 1
                        if was_prewarm:
                            self._stats["time_travel_hits"] += 1
                    return cached

        completed: dict[str, dict[str, Any]] = {}
        failed_any = False
        parallel_waves = 0

        def resolve_job_cwd(raw_cwd: Any) -> Path | None:
            if not raw_cwd:
                return base_cwd
            cand = Path(str(raw_cwd))
            if not cand.is_absolute():
                cand = (base_cwd / cand).resolve()
            else:
                cand = cand.resolve()
            if confine is not None:
                try:
                    cand.relative_to(confine)
                except ValueError:
                    return None
            return cand

        def execute_one(jid: str, inherited_env: dict[str, str]) -> dict[str, Any]:
            spec = by_id[jid]
            job_cwd = resolve_job_cwd(spec["cwd"])
            if job_cwd is None:
                return {
                    "id": jid,
                    "ok": False,
                    "rc": -1,
                    "skipped": False,
                    "error": "cwd_outside_repo",
                    "elapsed_ms": 0.0,
                    "digest_kind": "flat",
                    "bytes_before": 0,
                    "bytes_after": 0,
                    "preview": "error: cwd_outside_repo",
                }
            env_overrides = dict(inherited_env)
            for k, v in spec["env"].items():
                if isinstance(k, str) and k and v is not None:
                    env_overrides[k] = str(v)

            raw_res = self.direct_exec.run(
                spec["argv"],
                cwd=job_cwd,
                stdin_text=spec["stdin_text"],
                env_overrides=(env_overrides if env_overrides else None),
                timeout_s=spec["timeout_s"],
                max_preview_chars=spec["digest_budget"],
                pipe_detach_ms=spec["pipe_detach_ms"],
                query=spec["query"],
                find=spec["find"],
                hint_kind=spec["hint_kind"],
                use_warm_pool=spec["use_warm_pool"],
            )
            return {
                "id": jid,
                "ok": bool(raw_res.get("ok")),
                "rc": int(raw_res.get("rc", -1)),
                "skipped": False,
                "timed_out": bool(raw_res.get("timed_out", False)),
                "pipe_detached": bool(raw_res.get("pipe_detached", False)),
                "warm_pool_hit": bool(raw_res.get("warm_pool_hit", False)),
                "engine": str(raw_res.get("engine") or "direct-exec"),
                "digest_kind": str(raw_res.get("digest_kind") or "flat"),
                "digest_mode": str(raw_res.get("digest_mode") or "smart_digest"),
                "bytes_before": int(raw_res.get("bytes_before") or 0),
                "bytes_after": int(raw_res.get("bytes_after") or 0),
                "bytes_saved": int(raw_res.get("bytes_saved") or 0),
                "stdout_bytes": int(raw_res.get("stdout_bytes") or 0),
                "stderr_bytes": int(raw_res.get("stderr_bytes") or 0),
                "log_path": raw_res.get("log_path"),
                "preview": str(raw_res.get("preview") or ""),
                "error": raw_res.get("error"),
                "elapsed_ms": float(raw_res.get("elapsed_ms") or 0.0),
            }

        for wave in waves:
            runnable: list[tuple[str, dict[str, str]]] = []
            for jid in wave:
                spec = by_id[jid]
                skip_reason: str | None = None
                if fail_fast and failed_any and not spec["after_any"]:
                    skip_reason = "fail_fast"
                else:
                    for dep in spec["after"]:
                        dep_res = completed.get(dep)
                        if not dep_res or not dep_res.get("ok") or dep_res.get("skipped"):
                            skip_reason = f"upstream_failed:{dep}"
                            break
                if skip_reason is not None:
                    completed[jid] = {
                        "id": jid,
                        "ok": False,
                        "rc": -1,
                        "skipped": True,
                        "skip_reason": skip_reason,
                        "timed_out": False,
                        "pipe_detached": False,
                        "warm_pool_hit": False,
                        "digest_kind": "flat",
                        "bytes_before": 0,
                        "bytes_after": 0,
                        "bytes_saved": 0,
                        "preview": f"[skipped: {skip_reason}]",
                        "elapsed_ms": 0.0,
                    }
                    continue

                inherited_env: dict[str, str] = {}
                for dep in dict.fromkeys(spec["after"] + spec["after_any"]):
                    dep_res = completed.get(dep)
                    if not dep_res:
                        continue
                    safe_out = str(dep_res.get("preview") or "").replace("\x00", "")[:_MAX_OUT_ENV_CHARS]
                    inherited_env[f"OUT_{dep}"] = safe_out
                    if dep_res.get("log_path"):
                        inherited_env[f"FILE_{dep}"] = str(dep_res["log_path"])
                runnable.append((jid, inherited_env))

            if not runnable:
                continue
            if len(runnable) > 1 and workers > 1:
                parallel_waves += 1
                with ThreadPoolExecutor(max_workers=min(workers, len(runnable))) as pool:
                    futs = [(jid, pool.submit(execute_one, jid, env_map)) for jid, env_map in runnable]
                    for jid, fut in futs:
                        res = fut.result()
                        completed[jid] = res
                        if not res.get("ok"):
                            failed_any = True
            else:
                jid, env_map = runnable[0]
                res = execute_one(jid, env_map)
                completed[jid] = res
                if not res.get("ok"):
                    failed_any = True

        ordered_results = [completed[jid] for jid in ordered_ids]
        n_ok = sum(1 for r in ordered_results if r.get("ok"))
        n_skipped = sum(1 for r in ordered_results if r.get("skipped"))
        n_failed = sum(1 for r in ordered_results if (not r.get("ok")) and (not r.get("skipped")))
        n_detached = sum(1 for r in ordered_results if r.get("pipe_detached"))
        n_warm = sum(1 for r in ordered_results if r.get("warm_pool_hit"))
        total_before = sum(int(r.get("bytes_before") or 0) for r in ordered_results)
        total_after = sum(int(r.get("bytes_after") or 0) for r in ordered_results)
        total_saved = max(0, total_before - total_after)
        turns_saved = max(0, len(ordered_results) - 1)

        summary_blocks = []
        for r in ordered_results:
            tag = "SKIP" if r.get("skipped") else ("OK" if r.get("ok") else f"FAIL(rc={r.get('rc')})")
            extra = " [pipe-detached]" if r.get("pipe_detached") else ""
            warm_lbl = " [warm]" if r.get("warm_pool_hit") else ""
            kind_lbl = f" · {r.get('digest_kind')}" if r.get("digest_kind") else ""
            summary_blocks.append(
                f"=== [{r['id']}] {tag} ({r.get('elapsed_ms', 0):.1f}ms{kind_lbl}){extra}{warm_lbl} ===\n{r.get('preview', '')}"
            )
        combined_summary = truncate_utf8_fence_safe("\n\n".join(summary_blocks), cap_total)

        if not _is_prewarm:
            with self._lock:
                self._stats["batches"] += 1
                self._stats["jobs_total"] += len(ordered_results)
                self._stats["jobs_ok"] += n_ok
                self._stats["jobs_failed"] += n_failed
                self._stats["jobs_skipped"] += n_skipped
                self._stats["parallel_waves"] += parallel_waves
                self._stats["llm_turns_collapsed"] += turns_saved
                self._stats["pipe_detaches"] += n_detached
                self._stats["warm_pool_hits"] += n_warm
                self._stats["bytes_before"] += total_before
                self._stats["bytes_after"] += total_after
                self._stats["bytes_saved"] += total_saved

        out = {
            "ok": n_failed == 0 and n_skipped == 0,
            "cache_hit": False,
            "time_travel_hit": False,
            "workspace_fp": workspace_fp,
            "jobs_total": len(ordered_results),
            "jobs_ok": n_ok,
            "jobs_failed": n_failed,
            "jobs_skipped": n_skipped,
            "waves": waves,
            "parallel_waves": parallel_waves,
            "llm_turns_collapsed": turns_saved,
            "pipe_detaches": n_detached,
            "warm_pool_hits": n_warm,
            "bytes_before": total_before,
            "bytes_after": total_after,
            "bytes_saved": total_saved,
            "summary": combined_summary,
            "results": ordered_results,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        if batch_cacheable and cache_key is not None and not any(r.get("timed_out") for r in ordered_results):
            self._store_cache(cache_key, out, prewarmed=_is_prewarm)

        return out

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            st["cache_entries"] = len(self._batch_cache)
            st["inflight_prewarms"] = len(self._inflight_prewarms)
        st["smart_digest"] = get_smart_digest_stats()
        st["spine_circuit"] = spine_circuit_status()
        try:
            from .warm_worker_pool import get_warm_worker_pool

            st["warm_pool"] = get_warm_worker_pool().stats()
        except Exception:
            pass
        return st
