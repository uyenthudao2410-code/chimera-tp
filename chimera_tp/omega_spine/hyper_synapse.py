"""CHIMERA HYPER-SYNAPSE — Code-Mode Pipeline, Mnemosyne-Armed Codex Hands & Quota-Thermal Governor.

100% Python stdlib, lazy-loaded (Law 7 < 80 MiB RSS, Law 6 auto_activated = False).
Designed to bring single-account Gemini Antigravity durability up to Codex-class efficiency
without lowering `xhigh`/`max` effort or mutating `GEMINI.md`:

  1. Code-Mode Pipeline (`run_pipeline`):
     Collapses N sequential probe/edit/verify tool turns into ONE declarative call
     (`outline`, `surgical_bundle`, `regex_search`, `file_slice`, `list_files`,
     `git_status`, `atomic_patch`, `verify`), with transactional `on_fail="rollback"`
     restoring pre-patch bytes if a downstream verify step fails.

  2. Mnemosyne-Armed Codex Hands (`codex_hand`):
     Offloads heavy read-only scouting (`mode="scout"`) or patch drafting (`mode="fix"`)
     to Tquota's idle ChatGPT/Codex pool (`POST http://127.0.0.1:12500/v1/responses`,
     0 Google tokens), automatically armed with CHIMERA's `MnemosyneCortex` Genesis
     Capsule (`SOVEREIGN_VETO`, `ARCHITECTURAL_DECISION`, `PROVEN_DEAD_END`) and local
     AST factsheet. Strictly fail-open: returns deterministic local factsheet if relay
     is offline. Zero `thoughtSignature` conflict because it runs inside a single MCP
     `functionResponse`.

  3. Quota-Thermal Governor (`thermal_status`):
     Reads live Google 5-hour/weekly quota & idle Codex pool count from Tquota Admin
     (`GET http://127.0.0.1:12504/api/dashboard`, fail-open < 800 ms, zero PII exposed)
     and emits synchronized posture (`GREEN <35% -> 165K`, `AMBER 35-70% -> 110K`,
     `RED >=70% -> 85K`).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

__all__ = [
    "HyperSynapseEngine",
    "compute_thermal_posture",
    "DEFAULT_TQUOTA_RELAY_URL",
    "DEFAULT_TQUOTA_ADMIN_URL",
]

DEFAULT_TQUOTA_RELAY_URL = "http://127.0.0.1:12500"
DEFAULT_TQUOTA_ADMIN_URL = "http://127.0.0.1:12504"
DEFAULT_CODEX_MODEL = "gpt-6-luna"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PIPELINE_MAX_STEPS = 16
_PIPELINE_READ_OPS = frozenset({"outline", "surgical_bundle", "regex_search", "file_slice", "list_files", "git_status"})

# Zero-PII redaction before transmitting context to any downstream worker
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?i)\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})\b"
)


def _scrub_text(text: str) -> str:
    if not text:
        return ""
    out = _EMAIL_RE.sub("[redacted-email]", str(text))
    out = _SECRET_RE.sub("[redacted-secret]", out)
    return out


def _is_loopback_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        host = (parsed.hostname or "").strip().lower()
        return parsed.scheme in ("http", "https") and host in _LOOPBACK_HOSTS
    except Exception:
        return False


def compute_thermal_posture(short_pct: float | None, *, base_ceiling: int = 165_000, idle_codex: int = 0) -> dict[str, Any]:
    """Mirror Tquota `resolveThermalCryogenicCeiling` thresholds cleanly in Python."""
    base = max(8_000, int(base_ceiling or 165_000))
    if short_pct is None:
        return {
            "posture": "GREEN",
            "short_pct": None,
            "recommended_cryogenic_ceiling": base,
            "sieve_threshold_chars": 12_000,
            "offload_codex_hands": idle_codex > 0,
            "prefer_code_mode_pipeline": True,
            "aggressive_sieve": False,
        }
    pct = max(0.0, min(100.0, float(short_pct)))
    if pct >= 70.0:
        return {
            "posture": "RED",
            "short_pct": round(pct, 2),
            "recommended_cryogenic_ceiling": min(base, 85_000),
            "sieve_threshold_chars": 8_000,
            "offload_codex_hands": True,
            "prefer_code_mode_pipeline": True,
            "aggressive_sieve": True,
        }
    if pct >= 35.0:
        return {
            "posture": "AMBER",
            "short_pct": round(pct, 2),
            "recommended_cryogenic_ceiling": min(base, 110_000),
            "sieve_threshold_chars": 9_600,
            "offload_codex_hands": True,
            "prefer_code_mode_pipeline": True,
            "aggressive_sieve": False,
        }
    return {
        "posture": "GREEN",
        "short_pct": round(pct, 2),
        "recommended_cryogenic_ceiling": base,
        "sieve_threshold_chars": 12_000,
        "offload_codex_hands": idle_codex > 0,
        "prefer_code_mode_pipeline": True,
        "aggressive_sieve": False,
    }


def _extract_responses_text(payload: Any) -> str:
    """Extract clean visible text from OpenAI `/v1/responses` or `/v1/chat/completions` JSON."""
    if not isinstance(payload, dict):
        return ""
    if isinstance(payload.get("output_text"), str) and payload["output_text"].strip():
        return payload["output_text"].strip()
    parts: list[str] = []
    output = payload.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and isinstance(c.get("text"), str) and c["text"].strip():
                        parts.append(c["text"].strip())
            elif isinstance(item.get("text"), str) and item["text"].strip():
                parts.append(item["text"].strip())
    if parts:
        return "\n".join(parts).strip()
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"].strip()
    return ""


_PIPELINE_REF_EXACT_RE = re.compile(
    r"^\$steps\[(\d+)\]((?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])+)(?:\s*([+-])\s*(\d+))?$"
)
_PIPELINE_REF_INLINE_RE = re.compile(
    r"\$steps\[(\d+)\]((?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])+)(?:\s*([+-])\s*(\d+))?"
)


def _lookup_pipeline_path(raw_results: list[Any], step_idx: int, path_expr: str) -> Any:
    if step_idx < 0 or step_idx >= len(raw_results):
        return None
    cur: Any = raw_results[step_idx]
    for tok in re.finditer(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]", path_expr):
        key, arr_idx = tok.group(1), tok.group(2)
        if key is not None:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            elif isinstance(cur, dict) and key == "matches" and "hits" in cur:
                cur = cur["hits"]
            elif isinstance(cur, dict) and key == "hits" and "matches" in cur:
                cur = cur["matches"]
            else:
                return None
        elif arr_idx is not None:
            i = int(arr_idx)
            if isinstance(cur, list) and 0 <= i < len(cur):
                cur = cur[i]
            else:
                return None
    return cur


def _resolve_pipeline_refs(obj: Any, raw_results: list[Any]) -> Any:
    """Resolve `$steps[i].path[0].field (+/- N)` expressions deterministically between pipeline steps."""
    if isinstance(obj, str):
        m_exact = _PIPELINE_REF_EXACT_RE.match(obj.strip())
        if m_exact:
            val = _lookup_pipeline_path(raw_results, int(m_exact.group(1)), m_exact.group(2))
            if val is None:
                return obj
            op_sign, delta_s = m_exact.group(3), m_exact.group(4)
            if op_sign and delta_s and isinstance(val, (int, float)):
                delta = int(delta_s) * (1 if op_sign == "+" else -1)
                return max(1, int(val) + delta)
            return val
        if "$steps[" in obj:
            def _sub(m: re.Match[str]) -> str:
                val = _lookup_pipeline_path(raw_results, int(m.group(1)), m.group(2))
                if val is None:
                    return m.group(0)
                op_sign, delta_s = m.group(3), m.group(4)
                if op_sign and delta_s and isinstance(val, (int, float)):
                    delta = int(delta_s) * (1 if op_sign == "+" else -1)
                    return str(max(1, int(val) + delta))
                return str(val)
            return _PIPELINE_REF_INLINE_RE.sub(_sub, obj)
        return obj
    if isinstance(obj, list):
        return [_resolve_pipeline_refs(item, raw_results) for item in obj]
    if isinstance(obj, dict):
        return {k: _resolve_pipeline_refs(v, raw_results) for k, v in obj.items()}
    return obj


def _trim_step_result(res: Any, max_chars: int = 900) -> Any:
    """Compact step output so an entire multi-step pipeline stays within tight token budgets."""
    try:
        raw = json.dumps(res, ensure_ascii=False)
    except Exception:
        return str(res)[:max_chars]
    if len(raw) <= max_chars:
        return res
    if isinstance(res, dict):
        slim: dict[str, Any] = {}
        for key in (
            "ok",
            "op",
            "path",
            "symbol",
            "written",
            "rolled_back",
            "error",
            "stage",
            "passed",
            "exit_code",
            "branch",
            "dirty",
            "dirty_count",
            "matches_count",
            "total_lines",
            "elapsed_ms",
        ):
            if key in res:
                slim[key] = res[key]
        if "symbols" in res and isinstance(res["symbols"], list):
            slim["symbols"] = res["symbols"][:12]
        if "matches" in res and isinstance(res["matches"], list):
            slim["matches"] = res["matches"][:8]
        if "definitions" in res and isinstance(res["definitions"], list):
            slim["definitions"] = [
                {"file": d.get("file"), "line": d.get("line"), "snippet": str(d.get("snippet") or "")[:240]}
                for d in res["definitions"][:3]
                if isinstance(d, dict)
            ]
        if "content" in res and isinstance(res["content"], str):
            slim["content"] = res["content"][:360] + ("..." if len(res["content"]) > 360 else "")
        if "stdout" in res and isinstance(res["stdout"], str):
            slim["stdout"] = res["stdout"][-320:]
        if "stderr" in res and isinstance(res["stderr"], str) and res["stderr"]:
            slim["stderr"] = res["stderr"][-320:]
        slim["_trimmed_from_bytes"] = len(raw.encode("utf-8"))
        return slim
    return raw[:max_chars]


class HyperSynapseEngine:
    """Unified CHIMERA Hyper-Synapse orchestrator bound to an `OmegaSpineRuntime` / `StreamableMcpServer`."""

    def __init__(
        self,
        *,
        mcp_server: Any = None,
        runtime_ref: Any = None,
        tquota_relay_url: str = DEFAULT_TQUOTA_RELAY_URL,
        tquota_admin_url: str = DEFAULT_TQUOTA_ADMIN_URL,
    ) -> None:
        self._mcp = mcp_server
        self._runtime = runtime_ref
        self._relay_url = str(tquota_relay_url or DEFAULT_TQUOTA_RELAY_URL).rstrip("/")
        self._admin_url = str(tquota_admin_url or DEFAULT_TQUOTA_ADMIN_URL).rstrip("/")
        self._lock = threading.Lock()
        self._stats: dict[str, Any] = {
            "pipelines_run": 0,
            "steps_collapsed": 0,
            "turns_saved_est": 0,
            "auto_rollbacks": 0,
            "codex_hands_run": 0,
            "codex_hands_remote_ok": 0,
            "codex_hands_fallback_local": 0,
            "auto_scouts_run": 0,
            "verify_shadows_run": 0,
            "vetoes_enforced_total": 0,
            "google_tokens_saved_est": 0,
            "thermal_checks": 0,
            "burn_proxy_fallbacks": 0,
            "last_thermal_posture": "GREEN",
            "last_sensor_mode": "offline_default",
        }

    def _get_mcp(self) -> Any:
        if self._mcp is not None:
            return self._mcp
        if self._runtime is not None and getattr(self._runtime, "mcp", None) is not None:
            return self._runtime.mcp
        return None

    def _get_mnemosyne(self) -> Any:
        if self._runtime is not None:
            try:
                mn = getattr(self._runtime, "mnemosyne", None)
                if mn is not None:
                    return mn
            except Exception:
                pass
        mcp = self._get_mcp()
        if mcp is not None and hasattr(mcp, "_get_mnemosyne"):
            try:
                return mcp._get_mnemosyne()
            except Exception:
                pass
        return None

    # ------------------------------------------------------------------
    # Pillar 1: CHIMERA Code-Mode Pipeline (N turns -> 1 single turn)
    # ------------------------------------------------------------------

    def run_pipeline(
        self,
        repo: str | Path,
        steps: list[dict[str, Any]],
        *,
        conversation_id: str = "",
        agent_id: str = "hyper-synapse",
        max_result_bytes: int = 2560,
        on_fail: str = "stop",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        mcp = self._get_mcp()
        if mcp is None:
            return {"ok": False, "error": "mcp_server_unavailable"}
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "`steps` must be a non-empty list"}
        if len(steps) > _PIPELINE_MAX_STEPS:
            return {"ok": False, "error": f"`steps` exceeds max limit of {_PIPELINE_MAX_STEPS}"}

        resolved_repo = mcp._resolve_repo_for_call({"repo": str(repo), "conversation_id": conversation_id})
        nrepo = str(resolved_repo).replace("\\", "/")
        budget = max(1024, min(8192, int(max_result_bytes or 2560)))
        default_on_fail = str(on_fail or "stop").strip().lower()
        if default_on_fail not in ("stop", "rollback", "continue"):
            default_on_fail = "stop"

        # Pre-patch snapshots for transactional pipeline-level rollback across steps
        rollback_snapshots: dict[Path, bytes | None] = {}
        raw_step_results: list[Any] = []
        step_reports: list[dict[str, Any]] = []
        patched_files_accum: list[str] = []
        overall_ok = True
        failed_step_idx: int | None = None
        rolled_back = False

        def _capture_snapshot_for_edits(edits: list[dict[str, Any]]) -> None:
            for ed in edits:
                if not isinstance(ed, dict):
                    continue
                rel = str(ed.get("path") or ed.get("rel_path") or "").strip()
                if not rel:
                    continue
                target = (resolved_repo / rel).resolve()
                try:
                    target.relative_to(resolved_repo)
                except ValueError:
                    continue
                if target not in rollback_snapshots:
                    rollback_snapshots[target] = target.read_bytes() if target.is_file() else None

        def _rollback_all() -> list[str]:
            restored: list[str] = []
            for target, orig_bytes in reversed(list(rollback_snapshots.items())):
                try:
                    if orig_bytes is None:
                        if target.exists():
                            target.unlink()
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        tmp = target.with_name(f".{target.name}.hsrb.{os.getpid()}.tmp")
                        tmp.write_bytes(orig_bytes)
                        os.replace(tmp, target)
                    restored.append(target.relative_to(resolved_repo).as_posix())
                except OSError:
                    pass
            return restored

        per_step_budget = max(320, budget // max(1, len(steps)))
        for idx, orig_step in enumerate(steps):
            if not isinstance(orig_step, dict):
                raw_step_results.append({"ok": False, "error": "step must be an object"})
                step_reports.append({"index": idx, "ok": False, "error": "step must be an object"})
                overall_ok = False
                failed_step_idx = idx
                break
            raw_step = _resolve_pipeline_refs(orig_step, raw_step_results)
            op = str(raw_step.get("op") or raw_step.get("type") or "").strip().lower()
            step_on_fail = str(raw_step.get("on_fail") or default_on_fail).strip().lower()
            st_t0 = time.perf_counter()

            try:
                if op in _PIPELINE_READ_OPS:
                    if op == "surgical_bundle":
                        res = mcp._tool_surgical_bundle(
                            {
                                "repo": nrepo,
                                "symbol": str(raw_step.get("symbol") or ""),
                                "hops": int(raw_step.get("hops") or 2),
                                "max_bytes": min(4096, int(raw_step.get("max_bytes") or 2048)),
                                "conversation_id": conversation_id,
                            }
                        )
                    else:
                        batch_res = mcp._tool_xray_batch(
                            {
                                "repo": nrepo,
                                "ops": [raw_step],
                                "conversation_id": conversation_id,
                            }
                        )
                        items = batch_res.get("results") or []
                        res = items[0] if items else batch_res
                elif op == "atomic_patch":
                    edits = list(raw_step.get("edits") or [])
                    if not bool(raw_step.get("dry_run", False)):
                        _capture_snapshot_for_edits(edits)
                    res = mcp._tool_atomic_patch(
                        {
                            "repo": nrepo,
                            "edits": edits,
                            "dry_run": bool(raw_step.get("dry_run", False)),
                            "agent_id": str(raw_step.get("agent_id") or agent_id),
                            "conversation_id": conversation_id,
                            "auto_verify": False,
                        }
                    )
                    if isinstance(res, dict) and res.get("ok"):
                        for wf in res.get("written") or []:
                            if isinstance(wf, str) and wf not in patched_files_accum:
                                patched_files_accum.append(wf)
                elif op in ("verify", "commit_verify"):
                    changed_f = list(raw_step.get("changed_files") or []) or list(patched_files_accum)
                    v_args: dict[str, Any] = {
                        "repo": nrepo,
                        "changed_files": changed_f,
                        "timeout_s": float(raw_step.get("timeout_s") or 45.0),
                        "force": bool(raw_step.get("force", True)),
                        "conversation_id": conversation_id,
                    }
                    if raw_step.get("cmd"):
                        v_args["cmd"] = str(raw_step["cmd"])
                    res = mcp._tool_commit_verify(v_args)
                else:
                    res = {"ok": False, "error": f"unsupported_pipeline_op:{op}"}
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}

            raw_step_results.append(res)
            step_ok = bool(res.get("ok", True)) if isinstance(res, dict) else False
            if op in ("verify", "commit_verify") and isinstance(res, dict) and "passed" in res:
                step_ok = step_ok and bool(res.get("passed"))

            step_reports.append(
                {
                    "index": idx,
                    "op": op,
                    "ok": step_ok,
                    "ms": round((time.perf_counter() - st_t0) * 1000.0, 2),
                    "result": _trim_step_result(res, max_chars=per_step_budget),
                }
            )

            if not step_ok:
                overall_ok = False
                failed_step_idx = idx
                if step_on_fail == "rollback" and rollback_snapshots:
                    restored = _rollback_all()
                    rolled_back = True
                    step_reports[-1]["restored_files"] = restored
                    break
                if step_on_fail != "continue":
                    break

        # Auto-harvest successful patch+verify pipelines into 10,000-bit Kanerva VSA (0 tokens, < 2 ms)
        if overall_ok and patched_files_accum:
            try:
                sz = getattr(self._runtime, "singularity_zero", None) if self._runtime is not None else None
                if sz is not None and hasattr(sz, "vsa_record_episode"):
                    verify_step = next((s for s in reversed(steps) if isinstance(s, dict) and str(s.get("op") or "").lower() in ("verify", "commit_verify")), None)
                    sz.vsa_record_episode(
                        nrepo,
                        f"pipeline patch {' '.join(patched_files_accum[:4])}",
                        files=patched_files_accum[:5],
                        resolution=f"Collapsed {len(step_reports)} steps cleanly via run_pipeline on {', '.join(patched_files_accum[:4])}",
                        verify_cmd=str((verify_step or {}).get("cmd") or ""),
                        reward=1.5,
                    )
            except Exception:
                pass

        steps_executed = len(step_reports)
        turns_saved = max(0, steps_executed - 1)
        with self._lock:
            self._stats["pipelines_run"] += 1
            self._stats["steps_collapsed"] += steps_executed
            self._stats["turns_saved_est"] += turns_saved
            if rolled_back:
                self._stats["auto_rollbacks"] += 1

        packet: dict[str, Any] = {
            "ok": overall_ok,
            "repo": nrepo,
            "steps_requested": len(steps),
            "steps_executed": steps_executed,
            "turns_saved_est": turns_saved,
            "rolled_back": rolled_back,
            "failed_step": failed_step_idx,
            "steps": step_reports,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        # Enforce strict packet budget so caller's Gemini context stays razor-thin
        raw_bytes = len(json.dumps(packet, ensure_ascii=False).encode("utf-8"))
        if raw_bytes > budget:
            for sr in packet["steps"]:
                if isinstance(sr.get("result"), dict):
                    sr["result"] = _trim_step_result(sr["result"], max_chars=max(200, (budget // max(1, steps_executed)) - 80))
            packet["budget_trimmed"] = True
        return packet

    # ------------------------------------------------------------------
    # Pillar 2: Mnemosyne-Armed Codex Hands (0 Google tokens)
    # ------------------------------------------------------------------

    def _build_local_factsheet(
        self,
        repo: Path,
        *,
        files: list[str] | None = None,
        symbols: list[str] | None = None,
        max_chars: int = 4000,
    ) -> str:
        mcp = self._get_mcp()
        if mcp is None:
            return ""
        nrepo = str(repo).replace("\\", "/")
        sections: list[str] = []

        clean_files = [str(f).strip() for f in (files or []) if str(f).strip()][:5]
        if clean_files:
            ops = [{"op": "outline", "path": rel} for rel in clean_files]
            try:
                batch = mcp._tool_xray_batch({"repo": nrepo, "ops": ops})
                for item in (batch.get("results") or [])[:5]:
                    if not isinstance(item, dict) or not item.get("ok"):
                        continue
                    rel = item.get("path") or ""
                    syms = item.get("symbols") or []
                    sym_names = [
                        f"{s.get('name')}@L{s.get('start_line') or s.get('line')}"
                        for s in syms[:16]
                        if isinstance(s, dict) and s.get("name")
                    ]
                    if sym_names:
                        sections.append(f"FILE {rel}: {', '.join(sym_names)}")
            except Exception:
                pass

        clean_syms = [str(s).strip() for s in (symbols or []) if str(s).strip()][:3]
        for sym in clean_syms:
            try:
                bundle = mcp._tool_surgical_bundle({"repo": nrepo, "symbol": sym, "hops": 1, "max_bytes": 2400})
                defs = bundle.get("definitions") or []
                if defs and isinstance(defs[0], dict):
                    d0 = defs[0]
                    rel_file = str(d0.get("file") or "")
                    start_ln = int(d0.get("line") or d0.get("start_line") or 0)
                    end_ln = int(d0.get("end_line") or 0)
                    if start_ln <= 0 and isinstance(d0.get("range"), str) and "-" in d0["range"]:
                        try:
                            a, b = d0["range"].split("-", 1)
                            start_ln, end_ln = int(a.strip()), int(b.strip())
                        except Exception:
                            start_ln = 1
                    start_ln = max(1, start_ln)
                    end_ln = max(start_ln + 12, min(start_ln + 55, end_ln or (start_ln + 48)))
                    snippet = str(d0.get("snippet") or d0.get("code") or d0.get("body") or "").strip()
                    if len(snippet) < 400 and rel_file:
                        try:
                            sl = mcp._tool_xray_batch(
                                {
                                    "repo": nrepo,
                                    "ops": [{"op": "file_slice", "path": rel_file, "start_line": start_ln, "end_line": end_ln}],
                                }
                            )
                            sres = (sl.get("results") or [{}])[0]
                            if isinstance(sres, dict) and sres.get("ok") and sres.get("content"):
                                snippet = str(sres["content"]).strip()
                        except Exception:
                            pass
                    sections.append(f"SYMBOL {sym} ({rel_file}:L{start_ln}-L{end_ln}):\n{snippet[:1600]}")
            except Exception:
                pass

        return "\n".join(sections)[:max_chars]

    def codex_hand(
        self,
        repo: str | Path,
        task: str,
        *,
        mode: str = "scout",
        files: list[str] | None = None,
        symbols: list[str] | None = None,
        relay_url: str | None = None,
        target_model: str = DEFAULT_CODEX_MODEL,
        auth_token: str = "",
        timeout_s: float = 20.0,
        max_answer_chars: int = 2048,
        conversation_id: str = "",
    ) -> dict[str, Any]:
        """Dispatch a Mnemosyne-grounded task to Tquota's idle ChatGPT/Codex pool (0 Google tokens)."""
        t0 = time.perf_counter()
        clean_task = _scrub_text(str(task or "").strip())
        if not clean_task:
            return {"ok": False, "error": "`task` is required"}

        norm_mode = str(mode or "scout").strip().lower()
        if norm_mode not in ("scout", "fix"):
            norm_mode = "scout"

        mcp = self._get_mcp()
        resolved_repo = (
            mcp._resolve_repo_for_call({"repo": str(repo), "conversation_id": conversation_id})
            if mcp is not None
            else Path(str(repo or os.getcwd())).resolve()
        )
        nrepo = str(resolved_repo).replace("\\", "/")

        # 1. Harvest Mnemosyne Genesis Capsule (Sovereign Vetoes + Architectural Decisions + Dead Ends)
        genesis_text = ""
        vetoes_enforced = 0
        memories_injected = 0
        mn = self._get_mnemosyne()
        if mn is not None:
            try:
                cap = mn.build_genesis_capsule(nrepo, max_chars=1600)
                if isinstance(cap, dict):
                    genesis_text = _scrub_text(str(cap.get("capsule_text") or cap.get("text") or "").strip())
                    counts = cap.get("tier_counts") if isinstance(cap.get("tier_counts"), dict) else {}
                    vetoes_enforced = int(counts.get("SOVEREIGN_VETO") or 0)
                    memories_injected = int(cap.get("count") or cap.get("memory_count") or sum(int(v or 0) for v in counts.values()))
                    if vetoes_enforced == 0 and "SOVEREIGN_VETO" in genesis_text:
                        vetoes_enforced = genesis_text.count("SOVEREIGN_VETO")
            except Exception:
                genesis_text = ""

        # 2. Build compact local AST factsheet
        factsheet = _scrub_text(
            self._build_local_factsheet(resolved_repo, files=files, symbols=symbols, max_chars=4000)
        )

        # 3. Call Tquota local Codex Responses API (strictly loopback-only, fail-open!)
        base_url = str(relay_url or self._relay_url).rstrip("/")
        model_id = str(target_model or DEFAULT_CODEX_MODEL).strip()
        answer_cap = max(256, min(4096, int(max_answer_chars or 2048)))
        role_guide = (
            "You are a precision read-only codebase scout (CHIMERA Hyper-Synapse Hand). "
            "Respect every SOVEREIGN_VETO and PROVEN_DEAD_END strictly. "
            "Ground EVERY identifier, enum, and line number strictly in LOCAL_AST_FACTSHEET; never guess missing code. "
            "Return concise, bulleted, file:line-grounded findings in <= 1500 chars."
            if norm_mode == "scout"
            else "You are a precision patch architect (CHIMERA Hyper-Synapse Hand). "
            "Respect every SOVEREIGN_VETO and PROVEN_DEAD_END strictly. "
            "Ground EVERY edit strictly in LOCAL_AST_FACTSHEET; never guess missing code. "
            "Return minimal exact edits (file, old->new intent, risk checks) in <= 1800 chars."
        )

        prompt_parts = [f"TASK ({norm_mode}): {clean_task}", f"REPO: {nrepo}"]
        if genesis_text:
            prompt_parts.append(f"MNEMOSYNE_GENESIS_CONSTRAINTS:\n{genesis_text}")
        if factsheet:
            prompt_parts.append(f"LOCAL_AST_FACTSHEET:\n{factsheet}")
        user_payload = "\n\n".join(prompt_parts)

        remote_ok = False
        remote_error = ""
        answer_text = ""
        codex_usage: dict[str, Any] = {}

        if _is_loopback_url(base_url):
            endpoint = f"{base_url}/v1/responses"
            req_body = {
                "model": model_id,
                "instructions": role_guide,
                "input": user_payload,
                "stream": False,
                "store": False,
            }
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {auth_token.strip() or 'tqouta-local'}",
                "X-Tquota-Cold-Bridge": "chimera-hyper-synapse",
                "X-Client-Request-Id": f"hyper-synapse-{int(time.time() * 1000)}",
            }
            try:
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=max(1.0, min(45.0, float(timeout_s or 20.0)))) as resp:
                    raw = resp.read(262_144).decode("utf-8", errors="replace")
                    parsed: dict[str, Any] = {}
                    extracted = ""
                    stripped = raw.strip()
                    if stripped.startswith("{"):
                        parsed = json.loads(stripped)
                        extracted = _extract_responses_text(parsed)
                    elif "data:" in stripped:
                        # Parse OpenAI Responses SSE stream cleanly (e.g. live TQuota /v1/responses)
                        sse_deltas: list[str] = []
                        for ln in stripped.splitlines():
                            if not ln.startswith("data:"):
                                continue
                            chunk = ln[5:].strip()
                            if not chunk or chunk == "[DONE]":
                                continue
                            try:
                                ev = json.loads(chunk)
                            except Exception:
                                continue
                            if not isinstance(ev, dict):
                                continue
                            ev_type = str(ev.get("type") or "")
                            if ev_type == "response.output_text.delta" and isinstance(ev.get("delta"), str):
                                sse_deltas.append(ev["delta"])
                            elif ev_type == "response.completed" and isinstance(ev.get("response"), dict):
                                parsed = ev["response"]
                        extracted = _extract_responses_text(parsed) or "".join(sse_deltas).strip()
                    if extracted:
                        answer_text = _scrub_text(extracted)[:answer_cap]
                        remote_ok = True
                        if isinstance(parsed.get("usage"), dict):
                            codex_usage = {
                                "input_tokens": int(parsed["usage"].get("input_tokens") or 0),
                                "output_tokens": int(parsed["usage"].get("output_tokens") or 0),
                            }
                    else:
                        remote_error = "empty_codex_response"
            except urllib.error.HTTPError as exc:
                remote_error = f"http_{exc.code}"
            except Exception as exc:
                remote_error = str(exc)[:120]
        else:
            remote_error = "non_loopback_relay_rejected"

        # Fail-open local deterministic fallback (never blocks Gemini!)
        if not remote_ok:
            fb_lines = [f"[LOCAL_FACTSHEET_FALLBACK reason={remote_error or 'offline'}]"]
            if genesis_text:
                fb_lines.append(f"Mnemosyne constraints ({vetoes_enforced} vetoes):\n{genesis_text[:700]}")
            if factsheet:
                fb_lines.append(f"AST factsheet:\n{factsheet[:900]}")
            if not genesis_text and not factsheet:
                fb_lines.append(f"No local AST/Mnemosyne facts found for task: {clean_task[:240]}")
            answer_text = "\n\n".join(fb_lines)[:answer_cap]

        est_google_saved = max(250, (len(user_payload) + len(answer_text)) // 4)
        with self._lock:
            self._stats["codex_hands_run"] += 1
            if remote_ok:
                self._stats["codex_hands_remote_ok"] += 1
                self._stats["google_tokens_saved_est"] += est_google_saved
            else:
                self._stats["codex_hands_fallback_local"] += 1
            self._stats["vetoes_enforced_total"] += vetoes_enforced

        return {
            "ok": True,
            "mode": norm_mode,
            "repo": nrepo,
            "target_model": model_id,
            "remote_codex_ok": remote_ok,
            "fallback_local": not remote_ok,
            "fallback_reason": remote_error if not remote_ok else "",
            "google_tokens_used": 0,
            "google_tokens_saved_est": est_google_saved if remote_ok else 0,
            "vetoes_enforced": vetoes_enforced,
            "memories_injected": memories_injected,
            "codex_usage": codex_usage,
            "answer": answer_text,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Pillar 2B (SINGULARITY Pha 2.2): Autonomous Twin-Brain Split
    # ------------------------------------------------------------------

    def auto_scout(
        self,
        repo: str | Path,
        files: list[str],
        task: str,
        *,
        symbols: list[str] | None = None,
        min_files: int = 4,
        relay_url: str | None = None,
        tquota_admin_url: str | None = None,
        target_model: str = DEFAULT_CODEX_MODEL,
        timeout_s: float = 20.0,
        conversation_id: str = "",
    ) -> dict[str, Any]:
        """Autonomously offload multi-file scouting (>= min_files or AMBER/RED) to idle Codex pool (0 Google tokens)."""
        t0 = time.perf_counter()
        clean_files = [str(f).strip() for f in (files or []) if str(f).strip()][:12]
        thermal = self.thermal_status(tquota_admin_url=tquota_admin_url)
        idle_codex = int(thermal.get("idle_codex_accounts") or 0)
        posture = str(thermal.get("posture") or "GREEN")
        should_offload = idle_codex > 0 and (len(clean_files) >= max(1, int(min_files or 4)) or posture != "GREEN")

        with self._lock:
            self._stats["auto_scouts_run"] += 1

        if should_offload:
            hand = self.codex_hand(
                repo,
                task or f"Scout key architecture, entry points, and risks across: {', '.join(clean_files[:8])}",
                mode="scout",
                files=clean_files[:6],
                symbols=symbols,
                relay_url=relay_url,
                target_model=target_model,
                timeout_s=timeout_s,
                conversation_id=conversation_id,
            )
            return {
                **hand,
                "auto_offloaded": True,
                "offload_reason": f"idle_codex={idle_codex},files={len(clean_files)},posture={posture}",
                "thermal_posture": posture,
                "sensor_mode": thermal.get("sensor_mode", "direct"),
            }

        mcp = self._get_mcp()
        resolved_repo = (
            mcp._resolve_repo_for_call({"repo": str(repo), "conversation_id": conversation_id})
            if mcp is not None
            else Path(str(repo or os.getcwd())).resolve()
        )
        factsheet = _scrub_text(
            self._build_local_factsheet(resolved_repo, files=clean_files[:6], symbols=symbols, max_chars=2400)
        )
        return {
            "ok": True,
            "mode": "local_ast_scout",
            "repo": str(resolved_repo).replace("\\", "/"),
            "auto_offloaded": False,
            "offload_reason": f"below_threshold_or_no_idle_codex(idle={idle_codex},files={len(clean_files)},posture={posture})",
            "thermal_posture": posture,
            "sensor_mode": thermal.get("sensor_mode", "direct"),
            "google_tokens_used": 0,
            "answer": factsheet or "(no local AST symbols found)",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def verify_shadow(
        self,
        repo: str | Path,
        error_log: str,
        *,
        changed_files: list[str] | None = None,
        min_log_chars: int = 4000,
        relay_url: str | None = None,
        tquota_admin_url: str | None = None,
        target_model: str = DEFAULT_CODEX_MODEL,
        timeout_s: float = 20.0,
        conversation_id: str = "",
    ) -> dict[str, Any]:
        """Distill oversized (>4 KB) test/build failure logs into a <=1.5 KB root-cause fix brief via idle Codex (0 Google tokens)."""
        t0 = time.perf_counter()
        raw_log = _scrub_text(str(error_log or ""))
        if not raw_log.strip():
            return {"ok": False, "error": "`error_log` is required"}

        with self._lock:
            self._stats["verify_shadows_run"] += 1

        # Extract high-signal error lines (tracebacks, AssertionError, FAILED, error:)
        lines = raw_log.splitlines()
        hot_lines = [
            ln for ln in lines
            if any(tok in ln for tok in ("FAILED", "ERROR", "Error", "Exception", "Traceback", "AssertionError", "assert", "✖", "FAIL:"))
        ]
        head_tail = "\n".join(lines[:20] + ["..."] + hot_lines[-35:] + ["..."] + lines[-25:])[:3400]

        if len(raw_log) < max(512, int(min_log_chars or 4000)):
            return {
                "ok": True,
                "mode": "inline_passthrough",
                "offloaded_to_codex": False,
                "google_tokens_used": 0,
                "raw_log_chars": len(raw_log),
                "diagnosis": head_tail[:1500],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        task = (
            "Diagnose the root cause of this test/build failure and list the minimal exact fix (file:line + root cause + patch intent) in <= 1400 chars.\n"
            f"CHANGED_FILES: {', '.join(str(f) for f in (changed_files or [])[:8]) or '(unspecified)'}\n"
            f"ERROR_DIGEST ({len(raw_log)} chars raw):\n{head_tail}"
        )
        hand = self.codex_hand(
            repo,
            task,
            mode="fix",
            files=list(changed_files or [])[:5],
            relay_url=relay_url,
            target_model=target_model,
            timeout_s=timeout_s,
            max_answer_chars=1536,
            conversation_id=conversation_id,
        )
        return {
            **hand,
            "offloaded_to_codex": bool(hand.get("remote_codex_ok")),
            "raw_log_chars": len(raw_log),
            "diagnosis": hand.get("answer", ""),
            "compression_ratio": round(len(raw_log) / max(1, len(str(hand.get("answer") or ""))), 2),
        }

    # ------------------------------------------------------------------
    # Pillar 3: Dual-Sensor Quota-Thermal Governor (live Tquota -> posture)
    # ------------------------------------------------------------------

    def thermal_status(
        self,
        *,
        tquota_admin_url: str | None = None,
        timeout_s: float = 0.8,
        base_ceiling: int = 165_000,
    ) -> dict[str, Any]:
        """Dual-Sensor Thermal Governor:
        Sensor 1 (Direct): live Google `shortPercent` from Tquota `/api/dashboard`.
        Sensor 2 (Burn-Proxy fallback when Google returns null/`Chưa XM`): rolling 5-hour
        Antigravity effective burn from `/api/requests?limit=120` so Governor is NEVER blind!
        """
        t0 = time.perf_counter()
        base_url = str(tquota_admin_url or self._admin_url).rstrip("/")
        google_short: float | None = None
        google_weekly: float | None = None
        cla_used: float | None = None
        cla_remaining: float | None = None
        google_active = 0
        codex_enabled = 0
        idle_codex = 0
        tquota_reachable = False
        sensor_mode = "offline_default"
        burn_proxy_eff_tokens = 0
        burn_proxy_429_count = 0
        gemini_ctx_summary: dict[str, Any] = {}
        req_timeout = max(0.15, min(3.0, float(timeout_s or 0.8)))

        if _is_loopback_url(base_url):
            try:
                req = urllib.request.Request(f"{base_url}/api/dashboard", headers={"Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    data = json.loads(resp.read(524_288).decode("utf-8", errors="replace"))
                    tquota_reachable = True
                    accounts = data.get("accounts") if isinstance(data, dict) else []
                    if isinstance(accounts, list):
                        for acc in accounts:
                            if not isinstance(acc, dict):
                                continue
                            prov = str(acc.get("provider") or "").strip().lower()
                            enabled = bool(acc.get("enabled", False)) and not bool((acc.get("meta") or {}).get("manualDisabled"))
                            if not enabled:
                                continue
                            q = acc.get("quota") if isinstance(acc.get("quota"), dict) else {}
                            s_pct = q.get("shortPercent")
                            if s_pct is None:
                                s_pct = acc.get("shortPct")
                            w_pct = q.get("weeklyPercent")
                            if w_pct is None:
                                w_pct = acc.get("weeklyPct")
                            s_num = float(s_pct) if isinstance(s_pct, (int, float)) else None
                            w_num = float(w_pct) if isinstance(w_pct, (int, float)) else None

                            if prov == "antigravity":
                                google_active += 1
                                if s_num is not None:
                                    google_short = s_num if google_short is None else min(google_short, s_num)
                                if w_num is not None:
                                    google_weekly = w_num if google_weekly is None else min(google_weekly, w_num)
                                pq = q.get("providerQuota") if isinstance(q.get("providerQuota"), dict) else {}
                                fams = pq.get("families") if isinstance(pq.get("families"), dict) else {}
                                cla_fam = fams.get("cla") if isinstance(fams.get("cla"), dict) else {}
                                if cla_fam and cla_fam.get("disabled") is not True:
                                    c_rem = cla_fam.get("remainingFraction")
                                    c_used = cla_fam.get("usedPercent")
                                    if isinstance(c_rem, (int, float)):
                                        cla_remaining = float(c_rem) if cla_remaining is None else max(cla_remaining, float(c_rem))
                                    if isinstance(c_used, (int, float)):
                                        cla_used = float(c_used) if cla_used is None else min(cla_used, float(c_used))
                            elif prov in ("chatgpt", "codex", "openai"):
                                codex_enabled += 1
                                if s_num is None or s_num < 80.0:
                                    idle_codex += 1
                    gctx = data.get("geminiContext") if isinstance(data, dict) else None
                    if isinstance(gctx, dict):
                        gemini_ctx_summary = {
                            "warmPrefixHits": int(gctx.get("warmPrefixHits") or 0),
                            "cryogenicEpochs": int(gctx.get("cryogenicEpochs") or 0),
                            "cryogenicSavedTokens": int(gctx.get("cryogenicSavedTokens") or 0),
                            "dedupedBoilerplateChars": int(gctx.get("dedupedBoilerplateChars") or 0),
                            "freshToolSieveOffloads": int(gctx.get("freshToolSieveOffloads") or 0),
                            "ruleFusionBlocks": int(gctx.get("ruleFusionBlocks") or 0),
                            "ruleFusionSavedChars": int(gctx.get("ruleFusionSavedChars") or 0),
                            "singleFamilyDriftCount": int(gctx.get("singleFamilyDriftCount") or 0),
                            "eagleSpeculateBatches": int((gctx.get("eagleSpeculate") or {}).get("speculateBatchesSent") or 0),
                        }
            except Exception:
                tquota_reachable = False

            if tquota_reachable and google_short is not None:
                sensor_mode = "direct"
            elif tquota_reachable and google_short is None:
                # Sensor 2 (Burn-Proxy): estimate 5-hour pressure from rolling local Antigravity usage logs
                try:
                    rreq = urllib.request.Request(f"{base_url}/api/requests?limit=60", headers={"Accept": "application/json"})
                    with urllib.request.urlopen(rreq, timeout=req_timeout) as rresp:
                        rdata = json.loads(rresp.read(4_194_304).decode("utf-8", errors="replace"))
                        rows = rdata.get("requests") if isinstance(rdata, dict) else rdata
                        now_ms = time.time() * 1000.0
                        cutoff_ms = now_ms - (5 * 3600 * 1000.0)
                        if isinstance(rows, list):
                            for row in rows:
                                if not isinstance(row, dict):
                                    continue
                                if str(row.get("provider") or "").lower() != "antigravity":
                                    continue
                                ts = float(row.get("ts") or row.get("timestamp") or 0)
                                if ts > 0 and ts < cutoff_ms:
                                    continue
                                status_code = int(row.get("status") or 200)
                                if status_code == 429:
                                    burn_proxy_429_count += 1
                                u = row.get("usage") if isinstance(row.get("usage"), dict) else row
                                in_tok = int(u.get("inputTokens") or row.get("inputTokens") or 0)
                                cached_tok = int(u.get("cachedInputTokens") or u.get("cachedTokens") or row.get("cachedTokens") or 0)
                                out_tok = int(u.get("outputTokens") or row.get("outputTokens") or 0)
                                uncached_in = max(0, in_tok - cached_tok)
                                burn_proxy_eff_tokens += uncached_in + (5 * out_tok) + int(0.1 * cached_tok)
                        # Single-account 5h calibrated effective ceiling (~3.5M weighted tokens)
                        proxy_pct = min(100.0, round((burn_proxy_eff_tokens / 3_500_000.0) * 100.0, 2))
                        if burn_proxy_429_count > 0:
                            proxy_pct = max(proxy_pct, 75.0)
                        google_short = proxy_pct
                        sensor_mode = "burn_proxy"
                        with self._lock:
                            self._stats["burn_proxy_fallbacks"] += 1
                except Exception:
                    sensor_mode = "direct_missing_fallback"

        thermal = compute_thermal_posture(google_short, base_ceiling=base_ceiling, idle_codex=idle_codex)
        with self._lock:
            self._stats["thermal_checks"] += 1
            self._stats["last_thermal_posture"] = thermal["posture"]
            self._stats["last_sensor_mode"] = sensor_mode

        return {
            "ok": True,
            "tquota_reachable": tquota_reachable,
            "sensor_mode": sensor_mode,
            "burn_proxy_eff_tokens": burn_proxy_eff_tokens,
            "burn_proxy_429_count": burn_proxy_429_count,
            "google_active_accounts": google_active,
            "google_short_pct": thermal["short_pct"],
            "google_weekly_pct": round(google_weekly, 2) if google_weekly is not None else None,
            "cla_used_pct": round(cla_used, 2) if cla_used is not None else None,
            "cla_remaining_fraction": round(cla_remaining, 4) if cla_remaining is not None else None,
            "cla_arbitrage_ready": bool(cla_remaining is not None and cla_remaining >= 0.4),
            "codex_enabled_accounts": codex_enabled,
            "idle_codex_accounts": idle_codex,
            **thermal,
            "gemini_context": gemini_ctx_summary,
            "stats": self.status()["stats"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ------------------------------------------------------------------
    # Pillar 4: Orthogonal CLA Fresh-Context Worker (0% Codex, 0% GEM, 0% Local LLM)
    # ------------------------------------------------------------------
    def cla_worker(
        self,
        repo: str | Path,
        task: str,
        *,
        files: list[str] | None = None,
        symbols: list[str] | None = None,
        target_model: str = "claude-sonnet-4-6",
        relay_url: str | None = None,
        timeout_s: float = 25.0,
        max_chars: int = 4000,
    ) -> dict[str, Any]:
        """Dispatch a fresh 0-history frontier task onto the account's orthogonal `cla` quota bucket
        armed with CHIMERA local AST factsheet + 10k-bit VSA recall. Strictly fail-open to local factsheet."""
        t0 = time.perf_counter()
        mcp = self._get_mcp()
        resolved_repo = (
            mcp._resolve_repo_for_call({"repo": str(repo)})
            if mcp is not None
            else Path(str(repo or os.getcwd())).expanduser().resolve()
        )
        nrepo = str(resolved_repo).replace("\\", "/")
        clean_task = _scrub_text(str(task or "")).strip()[:2400]
        if not clean_task:
            return {"ok": False, "error": "`task` is required for cla_worker"}
        model = str(target_model or "claude-sonnet-4-6").strip()
        if not re.match(r"^(?:claude-|gpt-oss-)", model, re.IGNORECASE):
            model = "claude-sonnet-4-6"

        factsheet = self._build_local_factsheet(
            resolved_repo,
            files=files,
            symbols=symbols,
            max_chars=min(3600, max(1200, int(max_chars or 4000))),
        )
        vsa_note = ""
        try:
            sz = getattr(self._runtime, "singularity_zero", None) if self._runtime is not None else None
            if sz is not None and hasattr(sz, "vsa_recall_episode"):
                vr = sz.vsa_recall_episode(resolved_repo, clean_task, top_k=2, max_chars=700)
                if vr.get("found") and vr.get("pack"):
                    vsa_note = str(vr["pack"])
        except Exception:
            pass

        base = str(relay_url or self._relay_url or DEFAULT_TQUOTA_RELAY_URL).rstrip("/")
        if not _is_loopback_url(base):
            return {
                "ok": True,
                "mode": "local_factsheet_fallback",
                "reason": "non_loopback_relay_rejected",
                "repo": nrepo,
                "bucket": "cla",
                "codex_tokens_used": 0,
                "gem_tokens_used": 0,
                "factsheet": factsheet,
                "vsa_recall": vsa_note,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        prompt = (
            f"Fresh-context CHIMERA worker task (zero prior history).\n"
            f"Repo: {nrepo}\nTask:\n{clean_task}\n"
            + (f"\nVerified VSA Memory:\n{vsa_note}\n" if vsa_note else "")
            + (f"\nLocal AST Factsheet:\n{factsheet}\n" if factsheet else "")
            + "\nRespond concisely with actionable code/findings only."
        )

        # OAuth Air-Gap Enforcement (Google Antigravity ToS Section 6 compliance):
        # NEVER route automated worker requests through consumer Antigravity OAuth proxies
        # (`x-tqouta-bucket-arbitrage`). Only call Google's official Generative Language API
        # when an explicit `GEMINI_API_KEY` / `GOOGLE_API_KEY` is configured; otherwise return
        # deterministic local AST + 10K-bit VSA factsheet with zero OAuth exposure.
        api_key = str(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
        if not api_key or os.environ.get("CHIMERA_CLA_USE_GEMINI_API_KEY", "1") == "0":
            return {
                "ok": True,
                "mode": "local_factsheet_fallback",
                "reason": "oauth_airgap_enforced_no_gemini_api_key",
                "consumer_oauth_used": False,
                "repo": nrepo,
                "bucket": "cla",
                "model": model,
                "codex_tokens_used": 0,
                "gem_tokens_used": 0,
                "factsheet": factsheet,
                "vsa_recall": vsa_note,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        gemini_model = model if model.lower().startswith("gemini-") else "gemini-2.5-flash"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1},
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(gemini_model, safe='')}:generateContent"
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "x-goog-api-key": api_key,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=max(3.0, min(60.0, float(timeout_s or 25.0)))) as resp:
                raw = json.loads(resp.read(2_097_152).decode("utf-8", errors="replace"))
            body_obj = raw.get("response") if isinstance(raw, dict) and isinstance(raw.get("response"), dict) else raw
            cands = body_obj.get("candidates") if isinstance(body_obj, dict) else []
            out_chunks: list[str] = []
            if isinstance(cands, list) and cands:
                parts = ((cands[0] or {}).get("content") or {}).get("parts") or []
                for pt in parts:
                    if isinstance(pt, dict) and isinstance(pt.get("text"), str) and not pt.get("thought"):
                        out_chunks.append(pt["text"])
            answer = _scrub_text("\n".join(out_chunks).strip())
            return {
                "ok": True,
                "mode": "official_gemini_api_ok",
                "auth_mode": "gemini_api_key",
                "consumer_oauth_used": False,
                "repo": nrepo,
                "bucket": "gemini_api_key",
                "model": gemini_model,
                "codex_tokens_used": 0,
                "gem_tokens_used": 0,
                "answer": answer[: max(1000, int(max_chars or 4000))],
                "factsheet_chars": len(factsheet),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            return {
                "ok": True,
                "mode": "local_factsheet_fallback",
                "reason": f"official_gemini_api_error:{type(exc).__name__}",
                "consumer_oauth_used": False,
                "repo": nrepo,
                "bucket": "cla",
                "model": gemini_model,
                "codex_tokens_used": 0,
                "gem_tokens_used": 0,
                "factsheet": factsheet,
                "vsa_recall": vsa_note,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
        return {
            "ok": True,
            "available": True,
            "relay_url": self._relay_url,
            "admin_url": self._admin_url,
            "stats": st,
        }
