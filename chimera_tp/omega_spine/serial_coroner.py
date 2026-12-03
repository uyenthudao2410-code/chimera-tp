"""CHIMERA Omega-Spine Transcript Serial-Tax Coroner (Law-6 Evidence Engine).

Offline, read-only, lazy-loaded (0 B daemon RSS) analyzer for Antigravity
`transcript.jsonl` conversation logs. Builds a lightweight Tool-Dependency DAG
across consecutive `PLANNER_RESPONSE` turns to quantify:
  1. Fake-Serial turns (independent 1-tool turns that could have been batched).
  2. Pipe-Collapsible dependent turns (search/list -> read chains collapsible via
     `chimera_xray_batch` `slice_hits` / `outline_from` / `related_tests`).
  3. Redundant re-reads (identical file + range read repeatedly without edits).
  4. Ground-truth token waste (`input_tokens`, `cache_read_tokens`, `output_tokens`)
     broken down by `model` and `YYYY-MM-DD` date so silent IDE harness regressions
     (e.g. removed `enable-work-efficiently-reminder`) are caught with hard evidence.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any


_READ_OR_SEARCH_TOOLS = frozenset({
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "list_dir",
    "find_by_name",
    "grep_search",
    "glob",
    "read",
    "ls",
    "search_web",
})
_EDIT_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "apply_patch",
    "create_file",
    "patch",
})
_MACRO_OR_CONTROL_TOOLS = frozenset({
    "chimera_bootstrap",
    "chimera_xray_batch",
    "chimera_surgical_bundle",
    "chimera_atomic_patch",
    "chimera_commit_verify",
    "chimera_hive_cortex",
    "update_focus",
    "update_steps",
    "invoke_subagent",
    "send_message",
    "ask_question",
    "run_workflow",
})
_SEARCH_OR_LIST_TOOLS = frozenset({
    "grep_search",
    "find_by_name",
    "list_dir",
    "glob",
    "ls",
    "search_web",
})
_PATH_ARG_KEYS = ("Path", "path", "AbsolutePath", "file_path", "TargetFile", "DirectoryPath", "SearchPath")


def discover_brain_dir(explicit: str | Path | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_dir() else None
    env_dir = os.environ.get("CHIMERA_BRAIN_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser()
        if p.is_dir():
            return p
    home = Path.home()
    for cand in (
        home / ".gemini" / "antigravity" / "brain",
        home / ".antigravity" / "brain",
    ):
        if cand.is_dir():
            return cand
    return None


def _unquote_arg(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded.strip()
        except Exception:
            return s[1:-1].strip()
    return s


def _norm_path_token(raw: str) -> str:
    s = _unquote_arg(raw).replace("\\", "/")
    if not s:
        return ""
    return s.lower()


def _extract_effective_tool_name(tc: dict[str, Any]) -> str:
    raw_name = str(tc.get("name") or "").strip().lower()
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    if raw_name in ("call_mcp_tool", "mcp_tool", "use_mcp_tool"):
        inner = _unquote_arg(args.get("ToolName") or args.get("tool_name") or args.get("name")).lower()
        if inner:
            return inner
    return raw_name


def _extract_tool_target(tc: dict[str, Any]) -> tuple[str, str]:
    """Return (normalized_path, range_signature) for a transcript tool call."""
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    path_val = ""
    for k in _PATH_ARG_KEYS:
        if k in args and args[k]:
            path_val = _norm_path_token(str(args[k]))
            if path_val:
                break
    s_line = _unquote_arg(args.get("StartLine") or args.get("start_line") or "0")
    e_line = _unquote_arg(args.get("EndLine") or args.get("end_line") or "0")
    b_off = _unquote_arg(args.get("ByteOffset") or args.get("byte_offset") or "0")
    return path_val, f"{path_val}:{s_line}:{e_line}:{b_off}" if path_val else ""


def _path_mentioned_in_output(path_norm: str, output_blob: str) -> bool:
    if not path_norm or not output_blob:
        return False
    low_out = output_blob.lower().replace("\\", "/")
    if path_norm in low_out:
        return True
    base = path_norm.rsplit("/", 1)[-1]
    if len(base) >= 5 and base in low_out:
        return True
    return False


def audit_transcript_file(transcript_path: str | Path) -> dict[str, Any]:
    """Audit one Antigravity `transcript.jsonl` file and classify every single-tool turn."""
    tp = Path(transcript_path)
    conv_id = tp.parent.parent.parent.name if tp.parent.name == "logs" else tp.stem
    if not tp.is_file():
        return {"ok": False, "conversation_id": conv_id, "error": f"File not found: {tp}"}

    turns: list[dict[str, Any]] = []
    cur_turn: dict[str, Any] | None = None
    had_user_boundary = False
    model_seen = "unknown"
    first_date = ""

    try:
        with tp.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                ev_type = str(ev.get("type") or "").upper()
                if ev_type == "USER_INPUT":
                    had_user_boundary = True
                    continue
                if ev_type == "PLANNER_RESPONSE":
                    created = str(ev.get("created_at") or "")
                    date_str = created[:10] if len(created) >= 10 else ""
                    if date_str and not first_date:
                        first_date = date_str
                    mod = str(ev.get("model") or "").strip()
                    if mod:
                        model_seen = mod
                    raw_tcs = ev.get("tool_calls") if isinstance(ev.get("tool_calls"), list) else []
                    # Exclude pure UI/progress calls (update_focus / update_steps) from effective work fanout
                    work_tcs = [
                        tc for tc in raw_tcs
                        if isinstance(tc, dict)
                        and _extract_effective_tool_name(tc) not in ("update_focus", "update_steps")
                    ]
                    cur_turn = {
                        "step_index": int(ev.get("step_index") or len(turns)),
                        "created_at": created,
                        "date": date_str or first_date or "unknown",
                        "model": mod or model_seen,
                        "input_tokens": max(0, int(ev.get("input_tokens") or 0)),
                        "cache_read_tokens": max(0, int(ev.get("cache_read_tokens") or 0)),
                        "output_tokens": max(0, int(ev.get("output_tokens") or 0)),
                        "raw_tool_count": len(raw_tcs),
                        "work_tools": work_tcs,
                        "work_tool_names": [_extract_effective_tool_name(tc) for tc in work_tcs],
                        "work_targets": [_extract_tool_target(tc) for tc in work_tcs],
                        "after_user_input": had_user_boundary,
                        "had_error": False,
                        "output_blob": "",
                    }
                    had_user_boundary = False
                    turns.append(cur_turn)
                elif cur_turn is not None and ev_type in ("GENERIC", "TOOL_RESULT", "COMMAND_OUTPUT"):
                    if str(ev.get("status") or "").upper() == "ERROR" or ev.get("error"):
                        cur_turn["had_error"] = True
                    content = str(ev.get("content") or "")
                    if content and len(cur_turn["output_blob"]) < 24_000:
                        cur_turn["output_blob"] += "\n" + content[:6000]
    except OSError as exc:
        return {"ok": False, "conversation_id": conv_id, "error": str(exc)}

    tool_turns = [t for t in turns if len(t["work_tools"]) > 0]
    single_tool_turns = 0
    parallel_turns = 0
    fake_serial_turns = 0
    pipe_collapsible_turns = 0
    redundant_rereads = 0
    total_fanout = 0

    fake_in = fake_cache = fake_out = 0
    pipe_in = pipe_cache = pipe_out = 0
    total_in = total_cache = total_out = 0

    seen_read_ranges: set[str] = set()
    prev_turn: dict[str, Any] | None = None

    for t in turns:
        total_in += t["input_tokens"]
        total_cache += t["cache_read_tokens"]
        total_out += t["output_tokens"]
        n_work = len(t["work_tools"])
        if n_work == 0:
            prev_turn = None
            continue

        total_fanout += n_work
        if n_work >= 2:
            parallel_turns += 1
        else:
            single_tool_turns += 1

        # Track edits & redundant re-reads
        for tname, (p_norm, r_sig) in zip(t["work_tool_names"], t["work_targets"]):
            if tname in _EDIT_TOOLS or tname == "chimera_atomic_patch":
                if p_norm:
                    seen_read_ranges = {k for k in seen_read_ranges if not k.startswith(p_norm + ":")}
            elif tname in _READ_OR_SEARCH_TOOLS and r_sig:
                if r_sig in seen_read_ranges:
                    redundant_rereads += 1
                else:
                    seen_read_ranges.add(r_sig)

        # Classify consecutive single-tool turns
        if (
            n_work == 1
            and prev_turn is not None
            and len(prev_turn["work_tools"]) == 1
            and not t["after_user_input"]
            and not prev_turn["had_error"]
        ):
            cur_name = t["work_tool_names"][0]
            prev_name = prev_turn["work_tool_names"][0]
            cur_path, _ = t["work_targets"][0]
            prev_path, _ = prev_turn["work_targets"][0]

            if cur_name not in _MACRO_OR_CONTROL_TOOLS and prev_name not in _MACRO_OR_CONTROL_TOOLS:
                # Case A: Consecutive single-tool reads/searches
                if cur_name in _READ_OR_SEARCH_TOOLS and prev_name in _READ_OR_SEARCH_TOOLS:
                    discovered = (
                        prev_name in _SEARCH_OR_LIST_TOOLS
                        and cur_path
                        and _path_mentioned_in_output(cur_path, prev_turn["output_blob"])
                    )
                    if discovered:
                        pipe_collapsible_turns += 1
                        pipe_in += t["input_tokens"]
                        pipe_cache += t["cache_read_tokens"]
                        pipe_out += t["output_tokens"]
                    elif not cur_path or cur_path != prev_path or cur_name == "read_file":
                        # Even consecutive slices of same file (e.g. L1-100 then L101-200) or disjoint files
                        fake_serial_turns += 1
                        fake_in += t["input_tokens"]
                        fake_cache += t["cache_read_tokens"]
                        fake_out += t["output_tokens"]
                # Case B: Consecutive single-tool edits on disjoint files
                elif cur_name in _EDIT_TOOLS and prev_name in _EDIT_TOOLS:
                    if cur_path and prev_path and cur_path != prev_path:
                        fake_serial_turns += 1
                        fake_in += t["input_tokens"]
                        fake_cache += t["cache_read_tokens"]
                        fake_out += t["output_tokens"]
                # Case C: Search -> Read pipeline via shell or read
                elif cur_name in _READ_OR_SEARCH_TOOLS and prev_name in ("run_command", "bash", "powershell"):
                    if cur_path and _path_mentioned_in_output(cur_path, prev_turn["output_blob"]):
                        pipe_collapsible_turns += 1
                        pipe_in += t["input_tokens"]
                        pipe_cache += t["cache_read_tokens"]
                        pipe_out += t["output_tokens"]

        prev_turn = t

    n_tool_turns = len(tool_turns)
    mean_fanout = round(total_fanout / float(n_tool_turns), 2) if n_tool_turns else 0.0
    total_collapsible = fake_serial_turns + pipe_collapsible_turns
    total_replay_all = total_in + total_cache
    collapsible_replay = fake_in + fake_cache + pipe_in + pipe_cache

    return {
        "ok": True,
        "conversation_id": conv_id,
        "transcript_path": str(tp).replace("\\", "/"),
        "date": first_date or "unknown",
        "model": model_seen,
        "total_planner_turns": len(turns),
        "tool_using_turns": n_tool_turns,
        "single_tool_turns": single_tool_turns,
        "parallel_turns": parallel_turns,
        "mean_fanout": mean_fanout,
        "fake_serial_turns": fake_serial_turns,
        "fake_serial_pct": round((fake_serial_turns / float(max(1, n_tool_turns))) * 100.0, 1),
        "pipe_collapsible_turns": pipe_collapsible_turns,
        "redundant_rereads": redundant_rereads,
        "total_collapsible_turns": total_collapsible,
        "collapsible_pct": round((total_collapsible / float(max(1, n_tool_turns))) * 100.0, 1),
        "tokens": {
            "total_input": total_in,
            "total_cache_read": total_cache,
            "total_output": total_out,
            "fake_serial_input": fake_in,
            "fake_serial_cache_read": fake_cache,
            "fake_serial_output": fake_out,
            "pipe_collapsible_input": pipe_in,
            "pipe_collapsible_cache_read": pipe_cache,
            "pipe_collapsible_output": pipe_out,
            "collapsible_replay_tokens": collapsible_replay,
            "collapsible_replay_pct": round((collapsible_replay / float(max(1, total_replay_all))) * 100.0, 1),
        },
    }


def audit_brain_dir(
    brain_dir: str | Path | None = None,
    *,
    limit: int = 25,
) -> dict[str, Any]:
    """Scan the N most recent Antigravity conversation transcripts and compute aggregate Serial-Tax."""
    t0 = time.perf_counter()
    root = discover_brain_dir(brain_dir)
    if root is None:
        return {
            "ok": False,
            "error": "Antigravity brain directory not found (pass brain_dir or set CHIMERA_BRAIN_DIR).",
            "conversations_audited": 0,
        }

    cap = max(1, min(150, int(limit or 25)))
    candidates: list[tuple[float, Path]] = []
    skipped_unreadable = 0
    try:
        children = list(root.iterdir())
    except OSError as exc:
        return {"ok": False, "error": str(exc), "brain_dir": str(root).replace("\\", "/")}

    for child in children:
        try:
            if not child.is_dir():
                continue
            tp = child / ".system_generated" / "logs" / "transcript.jsonl"
            if tp.is_file():
                candidates.append((tp.stat().st_mtime, tp))
        except OSError:
            skipped_unreadable += 1
            continue

    candidates.sort(key=lambda x: x[0], reverse=True)
    selected = [p for _, p in candidates[:cap]]

    per_conv: list[dict[str, Any]] = []
    by_model: dict[str, dict[str, Any]] = {}
    by_date: dict[str, dict[str, Any]] = {}

    agg_planner = agg_tool_turns = agg_single = agg_parallel = 0
    agg_fake = agg_pipe = agg_rereads = 0
    agg_fanout_sum = 0.0
    agg_total_in = agg_total_cache = agg_total_out = 0
    agg_fake_in = agg_fake_cache = agg_fake_out = 0
    agg_pipe_in = agg_pipe_cache = agg_pipe_out = 0

    for tp in selected:
        rep = audit_transcript_file(tp)
        if not rep.get("ok") or rep.get("tool_using_turns", 0) == 0:
            continue
        per_conv.append(rep)
        tu = int(rep["tool_using_turns"])
        agg_planner += int(rep["total_planner_turns"])
        agg_tool_turns += tu
        agg_single += int(rep["single_tool_turns"])
        agg_parallel += int(rep["parallel_turns"])
        agg_fake += int(rep["fake_serial_turns"])
        agg_pipe += int(rep["pipe_collapsible_turns"])
        agg_rereads += int(rep["redundant_rereads"])
        agg_fanout_sum += float(rep["mean_fanout"]) * tu

        tk = rep["tokens"]
        agg_total_in += tk["total_input"]
        agg_total_cache += tk["total_cache_read"]
        agg_total_out += tk["total_output"]
        agg_fake_in += tk["fake_serial_input"]
        agg_fake_cache += tk["fake_serial_cache_read"]
        agg_fake_out += tk["fake_serial_output"]
        agg_pipe_in += tk["pipe_collapsible_input"]
        agg_pipe_cache += tk["pipe_collapsible_cache_read"]
        agg_pipe_out += tk["pipe_collapsible_output"]

        for bucket_map, key in ((by_model, rep["model"]), (by_date, rep["date"])):
            b = bucket_map.setdefault(
                key,
                {
                    "conversations": 0,
                    "tool_using_turns": 0,
                    "fanout_sum": 0.0,
                    "single_tool_turns": 0,
                    "fake_serial_turns": 0,
                    "pipe_collapsible_turns": 0,
                    "collapsible_replay_tokens": 0,
                    "total_replay_tokens": 0,
                },
            )
            b["conversations"] += 1
            b["tool_using_turns"] += tu
            b["fanout_sum"] += float(rep["mean_fanout"]) * tu
            b["single_tool_turns"] += int(rep["single_tool_turns"])
            b["fake_serial_turns"] += int(rep["fake_serial_turns"])
            b["pipe_collapsible_turns"] += int(rep["pipe_collapsible_turns"])
            b["collapsible_replay_tokens"] += int(tk["collapsible_replay_tokens"])
            b["total_replay_tokens"] += int(tk["total_input"] + tk["total_cache_read"])

    def _finalize_buckets(src: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        for k in sorted(src.keys()):
            b = src[k]
            tu = max(1, b["tool_using_turns"])
            tot_rep = max(1, b["total_replay_tokens"])
            coll = b["fake_serial_turns"] + b["pipe_collapsible_turns"]
            res[k] = {
                "conversations": b["conversations"],
                "tool_using_turns": b["tool_using_turns"],
                "mean_fanout": round(b["fanout_sum"] / float(tu), 2),
                "single_tool_pct": round((b["single_tool_turns"] / float(tu)) * 100.0, 1),
                "fake_serial_turns": b["fake_serial_turns"],
                "pipe_collapsible_turns": b["pipe_collapsible_turns"],
                "collapsible_pct": round((coll / float(tu)) * 100.0, 1),
                "collapsible_replay_tokens": b["collapsible_replay_tokens"],
                "collapsible_replay_pct": round((b["collapsible_replay_tokens"] / float(tot_rep)) * 100.0, 1),
            }
        return res

    mean_fanout = round(agg_fanout_sum / float(max(1, agg_tool_turns)), 2) if agg_tool_turns else 0.0
    total_collapsible = agg_fake + agg_pipe
    collapsible_pct = round((total_collapsible / float(max(1, agg_tool_turns))) * 100.0, 1) if agg_tool_turns else 0.0
    fake_pct = round((agg_fake / float(max(1, agg_tool_turns))) * 100.0, 1) if agg_tool_turns else 0.0
    total_replay = agg_total_in + agg_total_cache
    collapsible_replay = agg_fake_in + agg_fake_cache + agg_pipe_in + agg_pipe_cache
    collapsible_output = agg_fake_out + agg_pipe_out

    if len(per_conv) < 2 or agg_tool_turns < 6:
        verdict = "INSUFFICIENT_DATA"
    elif collapsible_pct >= 18.0 or mean_fanout < 1.6:
        verdict = "PROMOTE_REFLEX_CANDIDATE"
    else:
        verdict = "HEALTHY_BATCHING"

    top_offenders = sorted(
        per_conv,
        key=lambda r: (r["tokens"]["collapsible_replay_tokens"], r["total_collapsible_turns"]),
        reverse=True,
    )[:8]

    return {
        "ok": True,
        "brain_dir": str(root).replace("\\", "/"),
        "transcripts_found": len(candidates),
        "skipped_unreadable": skipped_unreadable,
        "conversations_audited": len(per_conv),
        "total_planner_turns": agg_planner,
        "tool_using_turns": agg_tool_turns,
        "single_tool_turns": agg_single,
        "parallel_turns": agg_parallel,
        "single_tool_pct": round((agg_single / float(max(1, agg_tool_turns))) * 100.0, 1) if agg_tool_turns else 0.0,
        "mean_fanout": mean_fanout,
        "fake_serial_turns": agg_fake,
        "fake_serial_pct": fake_pct,
        "pipe_collapsible_turns": agg_pipe,
        "redundant_rereads": agg_rereads,
        "total_collapsible_turns": total_collapsible,
        "collapsible_pct": collapsible_pct,
        "tokens": {
            "total_input": agg_total_in,
            "total_cache_read": agg_total_cache,
            "total_output": agg_total_out,
            "fake_serial_replay": agg_fake_in + agg_fake_cache,
            "pipe_collapsible_replay": agg_pipe_in + agg_pipe_cache,
            "collapsible_replay_tokens": collapsible_replay,
            "collapsible_output_tokens": collapsible_output,
            "collapsible_replay_pct": round((collapsible_replay / float(max(1, total_replay))) * 100.0, 1)
            if total_replay
            else 0.0,
        },
        "by_model": _finalize_buckets(by_model),
        "by_date": _finalize_buckets(by_date),
        "top_serial_conversations": [
            {
                "conversation_id": r["conversation_id"],
                "date": r["date"],
                "model": r["model"],
                "tool_using_turns": r["tool_using_turns"],
                "mean_fanout": r["mean_fanout"],
                "fake_serial_turns": r["fake_serial_turns"],
                "pipe_collapsible_turns": r["pipe_collapsible_turns"],
                "redundant_rereads": r["redundant_rereads"],
                "collapsible_replay_tokens": r["tokens"]["collapsible_replay_tokens"],
            }
            for r in top_offenders
        ],
        "law6_shadow_verdict": {
            "verdict": verdict,
            "auto_activated": False,
            "requires_human_approval": True,
        },
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


_HOOK_TAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("session_start", re.compile(r"\[CHIMERA Omega-Spine\]|injected by a SessionStart hook", re.IGNORECASE)),
    ("bigfile_symbol_map", re.compile(r"\[CHIMERA BIG-FILE SYMBOL MAP", re.IGNORECASE)),
    ("telepathy_focus", re.compile(r"\[STIGMERGIC TELEPATHY FOCUS\]", re.IGNORECASE)),
    ("pinned_coords", re.compile(r"\[CHIMERA PINNED COORDS", re.IGNORECASE)),
    ("mnemosyne_genesis", re.compile(r"\[MNEMOSYNE GENESIS CAPSULE\]", re.IGNORECASE)),
    ("batch_reflex", re.compile(r"\[CHIMERA BATCH-REFLEX\]", re.IGNORECASE)),
    ("psychic_trailer", re.compile(r"\[CHIMERA PSYCHIC TRAILER", re.IGNORECASE)),
    ("quota_radar", re.compile(r"\[CHIMERA QUOTA-RADAR", re.IGNORECASE)),
)
_AGE_STRIP_RE = re.compile(r"\(\d+s ago\)")
_FILE_REF_RE = re.compile(r"([A-Za-z0-9_./-]+\.(?:py|cs|js|mjs|ts|tsx|md|json))")


def audit_hook_atp(
    brain_dir: str | Path | None = None,
    *,
    limit: int = 25,
) -> dict[str, Any]:
    """CHIMERA-AUTOPHAGY Hook-ATP Auditor: measure real token ROI of every injected hook block.

    Computes per-hook injected chars, total replayed chars across remaining conversation turns,
    duplicate self-echo injections, reference hits, metabolic ATP score, and Law-6 Apoptosis proposals.
    """
    t0 = time.perf_counter()
    root = discover_brain_dir(brain_dir)
    if root is None:
        return {"ok": False, "error": "Antigravity brain directory not found.", "conversations_audited": 0}

    cap = max(1, min(150, int(limit or 25)))
    candidates: list[tuple[float, Path]] = []
    skipped_unreadable = 0
    try:
        children = list(root.iterdir())
    except OSError as exc:
        return {"ok": False, "error": str(exc), "brain_dir": str(root).replace("\\", "/")}
    for child in children:
        try:
            if not child.is_dir():
                continue
            tp = child / ".system_generated" / "logs" / "transcript.jsonl"
            if tp.is_file():
                candidates.append((tp.stat().st_mtime, tp))
        except OSError:
            skipped_unreadable += 1
            continue
    candidates.sort(key=lambda x: x[0], reverse=True)
    selected = [p for _, p in candidates[:cap]]

    hook_stats: dict[str, dict[str, Any]] = {}
    convs_audited = 0

    for tp in selected:
        events: list[dict[str, Any]] = []
        try:
            with tp.open("r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    s = raw.strip()
                    if not s:
                        continue
                    try:
                        ev = json.loads(s)
                        if isinstance(ev, dict):
                            events.append(ev)
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
        if not events:
            continue
        convs_audited += 1

        # Precompute suffix count of remaining PLANNER_RESPONSE turns after each event index
        n_ev = len(events)
        rem_turns = [0] * (n_ev + 1)
        for i in range(n_ev - 1, -1, -1):
            is_pr = 1 if str(events[i].get("type") or "").upper() == "PLANNER_RESPONSE" else 0
            rem_turns[i] = rem_turns[i + 1] + is_pr

        # Precompute files touched by subsequent tool calls for reference-hit attribution
        future_files_by_idx: list[set[str]] = [set() for _ in range(n_ev + 1)]
        for i in range(n_ev - 1, -1, -1):
            cur_f = set(future_files_by_idx[i + 1])
            if str(events[i].get("type") or "").upper() == "PLANNER_RESPONSE":
                for tc in (events[i].get("tool_calls") or []):
                    if isinstance(tc, dict):
                        p_norm, _ = _extract_tool_target(tc)
                        if p_norm:
                            cur_f.add(p_norm.rsplit("/", 1)[-1])
            future_files_by_idx[i] = cur_f

        seen_norm_sigs: dict[str, set[str]] = {}
        for i, ev in enumerate(events):
            if str(ev.get("type") or "").upper() != "SYSTEM_MESSAGE":
                continue
            content = str(ev.get("content") or "")
            if "hook" not in content.lower() and "[CHIMERA" not in content and "[STIGMERGIC" not in content and "[MNEMOSYNE" not in content:
                continue
            matched_tags = [tag for tag, rx in _HOOK_TAG_PATTERNS if rx.search(content)]
            if not matched_tags:
                continue
            turns_left = max(1, rem_turns[i + 1])
            per_tag_chars = max(1, len(content) // len(matched_tags))
            mentioned_basenames = {m.group(1).rsplit("/", 1)[-1].lower() for m in _FILE_REF_RE.finditer(content)}
            fut_files = future_files_by_idx[i + 1]
            hit_any = bool(mentioned_basenames & fut_files)
            norm_sig = _AGE_STRIP_RE.sub("", content).strip()[:240]

            for tag in matched_tags:
                b = hook_stats.setdefault(
                    tag,
                    {
                        "injections": 0,
                        "duplicate_injections": 0,
                        "injected_chars": 0,
                        "replayed_chars_total": 0,
                        "reference_hits": 0,
                    },
                )
                b["injections"] += 1
                b["injected_chars"] += per_tag_chars
                b["replayed_chars_total"] += per_tag_chars * turns_left
                if hit_any:
                    b["reference_hits"] += 1
                sig_set = seen_norm_sigs.setdefault(tag, set())
                if norm_sig in sig_set:
                    b["duplicate_injections"] += 1
                else:
                    sig_set.add(norm_sig)

    hooks_out: dict[str, dict[str, Any]] = {}
    apoptosis_proposals: list[dict[str, Any]] = []
    for tag, b in sorted(hook_stats.items()):
        inj = max(1, b["injections"])
        dup_ratio = b["duplicate_injections"] / float(inj)
        hit_ratio = b["reference_hits"] / float(inj)
        replayed_k = b["replayed_chars_total"] / 1000.0
        # ATP metabolic efficiency (0..1): rewards high reference hit rate & penalizes duplicate/high-replay waste
        atp = round(max(0.0, min(1.0, (hit_ratio * 0.75 + 0.25) * (1.0 - 0.75 * dup_ratio) / (1.0 + replayed_k / 120.0))), 3)
        parasitic = (b["duplicate_injections"] >= 2) or (b["replayed_chars_total"] >= 30_000 and hit_ratio < 0.25)
        hooks_out[tag] = {
            **b,
            "duplicate_pct": round(dup_ratio * 100.0, 1),
            "reference_hit_pct": round(hit_ratio * 100.0, 1),
            "atp_score": atp,
            "parasitic": parasitic,
        }
        if parasitic:
            apoptosis_proposals.append({
                "hook_tag": tag,
                "atp_score": atp,
                "duplicate_injections": b["duplicate_injections"],
                "replayed_chars_total": b["replayed_chars_total"],
                "recommended_action": (
                    f"Deduplicate / suppress self-echo on `{tag}` (Efference Copy)"
                    if b["duplicate_injections"] >= 2
                    else f"Trim `{tag}` injection budget to cut {b['replayed_chars_total']:,} replayed chars"
                ),
                "auto_activated": False,
                "requires_human_approval": True,
            })

    return {
        "ok": True,
        "brain_dir": str(root).replace("\\", "/"),
        "conversations_audited": convs_audited,
        "skipped_unreadable": skipped_unreadable,
        "hooks": hooks_out,
        "apoptosis_proposals": apoptosis_proposals,
        "law6_policy": {"auto_activated": False, "requires_human_approval": True},
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def format_hook_atp_markdown(report: dict[str, Any]) -> str:
    if not report.get("ok"):
        return f"[CHIMERA Autophagy Hook-ATP] ERROR: {report.get('error', 'unknown')}"
    lines = [
        "# CHIMERA Autophagy Hook-ATP Metabolic Report",
        f"- Brain dir: `{report.get('brain_dir')}` ({report.get('conversations_audited')} conversations in `{report.get('elapsed_ms')} ms`)",
    ]
    hooks = report.get("hooks") or {}
    if hooks:
        lines.append("\n| Hook Block | Injections | Duplicates | Ref Hit % | Replayed Chars | ATP Score | Status |")
        lines.append("|---|---:|---:|---:|---:|---:|---|")
        for tag, row in hooks.items():
            st = "PARASITIC" if row["parasitic"] else "HEALTHY"
            lines.append(
                f"| `{tag}` | {row['injections']} | {row['duplicate_injections']} ({row['duplicate_pct']}%) | "
                f"{row['reference_hit_pct']}% | {row['replayed_chars_total']:,} | `{row['atp_score']}` | {st} |"
            )
    props = report.get("apoptosis_proposals") or []
    if props:
        lines.append("\n## Law-6 Apoptosis Proposals (`auto_activated=False`)")
        for p in props:
            lines.append(f"- `{p['hook_tag']}` (ATP={p['atp_score']}): {p['recommended_action']}")
    return "\n".join(lines)


def format_batch_audit_markdown(report: dict[str, Any]) -> str:
    if not report.get("ok"):
        return f"[CHIMERA Serial-Tax Coroner] ERROR: {report.get('error', 'unknown')}"
    tk = report.get("tokens") or {}
    lines = [
        "# CHIMERA Transcript Serial-Tax Coroner Report",
        f"- Brain dir: `{report.get('brain_dir')}` ({report.get('conversations_audited')}/{report.get('transcripts_found')} transcripts audited in `{report.get('elapsed_ms')} ms`)",
        f"- Tool-using turns: `{report.get('tool_using_turns')}` | Single-tool: `{report.get('single_tool_turns')}` (`{report.get('single_tool_pct')}%`) | Parallel: `{report.get('parallel_turns')}` | Mean fanout: **`{report.get('mean_fanout')}`**",
        f"- Collapsible turns: **`{report.get('total_collapsible_turns')}` (`{report.get('collapsible_pct')}%`)** = Fake-Serial `{report.get('fake_serial_turns')}` (`{report.get('fake_serial_pct')}%`) + Pipe-Collapsible `{report.get('pipe_collapsible_turns')}` | Redundant re-reads: `{report.get('redundant_rereads')}`",
        f"- Ground-truth collapsible replay tokens: **`{tk.get('collapsible_replay_tokens', 0):,}`** (`{tk.get('collapsible_replay_pct', 0.0)}%` of total context replay) + `{tk.get('collapsible_output_tokens', 0):,}` thinking/output tokens",
        f"- Law-6 Verdict: **`{(report.get('law6_shadow_verdict') or {}).get('verdict', 'UNKNOWN')}`** (`auto_activated=False`)",
    ]
    by_date = report.get("by_date") or {}
    if by_date:
        lines.append("\n## Daily Fanout & Serial-Tax Trend")
        lines.append("| Date | Convs | Tool Turns | Mean Fanout | Single-Tool % | Collapsible % | Wasted Replay Tokens |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for d, row in by_date.items():
            lines.append(
                f"| `{d}` | {row['conversations']} | {row['tool_using_turns']} | "
                f"{row['mean_fanout']} | {row['single_tool_pct']}% | {row['collapsible_pct']}% | "
                f"{row['collapsible_replay_tokens']:,} |"
            )
    by_model = report.get("by_model") or {}
    if by_model:
        lines.append("\n## By Model")
        lines.append("| Model | Convs | Tool Turns | Mean Fanout | Collapsible % | Wasted Replay Tokens |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for m, row in by_model.items():
            lines.append(
                f"| `{m}` | {row['conversations']} | {row['tool_using_turns']} | "
                f"{row['mean_fanout']} | {row['collapsible_pct']}% | {row['collapsible_replay_tokens']:,} |"
            )
    return "\n".join(lines)
