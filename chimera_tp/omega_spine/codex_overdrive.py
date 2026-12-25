"""CHIMERA-OVERDRIVE — Codex V8 Code-Mode (`exec`) Interceptor, Pareto Convergence
Guillotine, Auto-Phoenix Corpse Crystallizer & <10ms HTTP/2 Wire-Queue Twin.

Solves the 4 measured bottlenecks in Codex Desktop (`GPT-6.2 Astra` `/goal` mode):
  1. Intercepts V8 JS sandbox `"exec"` tool calls (`tools.exec_command`, `tools.apply_patch`)
     that previously bypassed `Bash|exec_command` hook matchers, enforcing OAuth Air-Gap
     Diode, Status-Poll Sleep-Trap, and anti-truncation guidance.
  2. Pareto Convergence Guillotine: detects open-ended `/goal` micro-edit + Chromium
     build/audit loops (`>=3` build/audit cycles & `>=4` micro-patches, or `>=30` exec turns)
     and injects an authoritative convergence stop-gate via `PostToolUse.additionalContext`.
  3. Auto-Phoenix Corpse Crystallizer: detects bloated `>=100 MB` Codex rollout transcripts
     and automatically stages a `<=1 KB` `CHIMERA-PHOENIX` `SoulCrystal` for instant `<3s/turn`
     fresh-thread continuation without lowering `effort: max`.
  4. Deterministic HTTP/2 Wire-Queue Twin: computes exact frame-stall timings on throttled
     mobile links (`1.6 Mb/s`, `150ms` RTT, `4x` CPU) from asset byte sizes in `<10 ms`,
     replacing 20-second real-time throttled Chromium waits during iterative tuning.
"""

from __future__ import annotations

import collections
import glob
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from .quota_shield import detect_reverse_oauth_violation


_V8_EXEC_CMD_RE = re.compile(
    r"""exec_command\s*\(\s*\{[\s\S]*?\bcmd\s*:\s*(?:`([\s\S]*?)`|"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)')""",
    re.MULTILINE,
)
_V8_PATCH_FILE_RE = re.compile(r"\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+([^\r\n`'\"]+)", re.MULTILINE)
_V8_MAX_OUT_TOK_RE = re.compile(r"\bmax_output_tokens\s*:\s*(\d+)")
_PS_SLICE_RE = re.compile(
    r"Get-Content\b[^\n|]*?-LiteralPath\s+['\"]?([^'\"|\r\n]+?)['\"]?\s*"
    r"(?:\|\s*Select-Object\s+-Skip\s+(\d+)\s+-First\s+(\d+)|-TotalCount\s+(\d+))",
    re.IGNORECASE,
)
_BUILD_OR_AUDIT_RE = re.compile(
    r"\b(?:npm(?:\.cmd)?\s+run\s+build|vite\s+build|audit_[a-z0-9_]+\.py|playwright|chromium|check_gesture_sheets\.py)\b",
    re.IGNORECASE,
)


_SINGLE_READ = re.compile(
    r"(?:git\s+(?:diff|show|status|log|ls-files)|rg|cat|head|tail|ls|Get-(?:Content|ChildItem|Item)|"
    r"Select-String)\b[^;&|><\r\n]*", re.I,
)


def _completed_exec_read(parsed, response):
    # Only the custom V8 wrapper has no JSON command argument on the relay.
    # Native shell calls are counted in the relay, never in both places.
    commands = parsed["commands"]
    if len(commands) != 1 or parsed["patched_files"] or not _SINGLE_READ.fullmatch(commands[0]):
        return False
    if isinstance(response, dict):
        return (type(response.get("exit_code")) is int and response["exit_code"] == 0
                and not response.get("session_id") and not response.get("error"))
    if not isinstance(response, str):
        return False
    return bool(re.search(r"(?m)^(?:Exit code:|Process exited with code) 0[ \t]*\r?$", response[:512]))


def parse_codex_v8_exec_payload(tool_name: str, tool_input: Any) -> dict[str, Any]:
    """Extract embedded shell commands, patched files, and slice reads from Codex `exec` or shell calls."""
    tname = str(tool_name or "").strip()
    raw_script = ""
    direct_cmd = ""
    workdir = ""

    if isinstance(tool_input, str):
        raw_script = tool_input
    elif isinstance(tool_input, dict):
        workdir = str(tool_input.get("workdir") or tool_input.get("cwd") or "").strip()
        if tname == "exec":
            for k in ("code", "script", "input", "cmd", "command"):
                if isinstance(tool_input.get(k), str) and tool_input[k].strip():
                    raw_script = tool_input[k]
                    break
        elif tname == "apply_patch":
            raw_script = str(tool_input.get("patch") or tool_input.get("input") or "")
        else:
            direct_cmd = str(tool_input.get("command") or tool_input.get("cmd") or "").strip()

    commands: list[str] = []
    if direct_cmd:
        commands.append(direct_cmd)
    if raw_script:
        for m in _V8_EXEC_CMD_RE.finditer(raw_script):
            extracted = m.group(1) or m.group(2) or m.group(3) or ""
            if extracted.strip():
                commands.append(extracted.strip())
        # Fallback if `exec` received a plain shell snippet directly
        if not commands and tname != "apply_patch" and "tools." not in raw_script:
            commands.append(raw_script.strip())

    patched_files = [m.group(1).strip() for m in _V8_PATCH_FILE_RE.finditer(raw_script)]
    patch_added_removed_lines = 0
    if patched_files:
        for ln in raw_script.splitlines():
            if (ln.startswith("+") and not ln.startswith("+++")) or (ln.startswith("-") and not ln.startswith("---")):
                patch_added_removed_lines += 1

    slice_reads: list[dict[str, Any]] = []
    combined_cmd_blob = "\n".join(commands)
    for sm in _PS_SLICE_RE.finditer(combined_cmd_blob):
        fpath = sm.group(1).strip()
        skip = int(sm.group(2) or 0)
        first = int(sm.group(3) or sm.group(4) or 0)
        slice_reads.append({"path": fpath, "skip": skip, "first": first})

    low_caps = [int(m.group(1)) for m in _V8_MAX_OUT_TOK_RE.finditer(raw_script) if int(m.group(1)) < 220]
    is_build_or_audit = bool(_BUILD_OR_AUDIT_RE.search(combined_cmd_blob))

    return {
        "tool_name": tname,
        "is_v8_exec": tname == "exec",
        "workdir": workdir,
        "commands": commands,
        "combined_commands": combined_cmd_blob,
        "patched_files": patched_files,
        "patch_changed_lines": patch_added_removed_lines,
        "slice_reads": slice_reads,
        "low_token_caps": low_caps,
        "is_build_or_audit": is_build_or_audit,
    }


def simulate_http2_wire_stalls(
    assets: list[dict[str, Any]],
    *,
    bandwidth_mbps: float = 1.6,
    rtt_ms: float = 150.0,
    cpu_slowdown: float = 4.0,
    decode_ms_per_kb: float = 0.32,
    frame_interval_ms: float = 33.3,
    max_concurrent_streams: int = 6,
) -> dict[str, Any]:
    """Deterministic `<10 ms` HTTP/2 bandwidth + CPU decode simulator for gesture/atlas sheets.

    Each item in `assets` may provide:
      `{"id": "pose_0", "bytes": 18432, "poses_covered": 4, "cached": False}`
    or `{"path": "E:/DEV/webSK/web/public/gestures/...webp", "poses_covered": 4}`.
    """
    t0 = time.perf_counter()
    bw_bytes_per_ms = max(1.0, (bandwidth_mbps * 1_000_000.0 / 8.0) / 1000.0)
    streams_free_at = [0.0 for _ in range(max(1, int(max_concurrent_streams)))]
    pipe_free_at = 0.0

    pose_index = 0
    first_draw_ms = 0.0
    max_stall_ms = 0.0
    total_wire_bytes = 0
    timeline: list[dict[str, Any]] = []

    for idx, item in enumerate(assets or []):
        if not isinstance(item, dict):
            continue
        size_b = int(item.get("bytes") or 0)
        p_str = str(item.get("path") or "").strip()
        if size_b <= 0 and p_str and os.path.isfile(p_str):
            try:
                size_b = os.path.getsize(p_str)
            except OSError:
                size_b = 0
        poses = max(1, int(item.get("poses_covered") or 1))
        cached = bool(item.get("cached", False))

        if cached:
            ready_ms = (size_b / 1024.0) * decode_ms_per_kb * cpu_slowdown * 0.25
        else:
            total_wire_bytes += size_b
            earliest_slot = min(range(len(streams_free_at)), key=lambda i: streams_free_at[i])
            req_start_ms = streams_free_at[earliest_slot]
            handshake_ms = rtt_ms if idx == 0 else (rtt_ms * 0.2)
            wire_arrival_ms = max(pipe_free_at, req_start_ms + handshake_ms)
            transfer_ms = size_b / bw_bytes_per_ms
            finish_wire_ms = wire_arrival_ms + transfer_ms
            pipe_free_at = finish_wire_ms
            streams_free_at[earliest_slot] = finish_wire_ms
            decode_ms = (size_b / 1024.0) * decode_ms_per_kb * cpu_slowdown
            ready_ms = finish_wire_ms + decode_ms

        if idx == 0:
            first_draw_ms = round(ready_ms, 2)

        for p_off in range(poses):
            needed_at_ms = first_draw_ms + (pose_index * frame_interval_ms)
            stall_ms = max(0.0, ready_ms - needed_at_ms) if pose_index > 0 else 0.0
            if stall_ms > max_stall_ms:
                max_stall_ms = stall_ms
            pose_index += 1

        timeline.append(
            {
                "id": str(item.get("id") or Path(p_str).name or f"bundle_{idx}"),
                "bytes": size_b,
                "poses_covered": poses,
                "ready_ms": round(ready_ms, 2),
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "ok": True,
        "bandwidth_mbps": bandwidth_mbps,
        "rtt_ms": rtt_ms,
        "cpu_slowdown": cpu_slowdown,
        "bundles_count": len(timeline),
        "total_poses_served": pose_index,
        "total_wire_bytes": total_wire_bytes,
        "first_draw_ms": round(first_draw_ms, 2),
        "max_pose_stall_ms": round(max_stall_ms, 2),
        "smooth_under_100ms": max_stall_ms <= 100.0,
        "elapsed_ms": elapsed_ms,
        "timeline": timeline[:32],
    }


class CodexOverdriveEngine:
    """Stateful sub-millisecond governor for Codex `exec` hooks & Pareto convergence."""

    def __init__(
        self,
        *,
        pareto_cycle_limit: int = 3,
        pareto_turn_limit: int = 30,
        corpse_rollout_mb: float = 100.0,
        codex_sessions_dir: Path | None = None,
    ) -> None:
        self.pareto_cycle_limit = max(2, int(pareto_cycle_limit))
        self.pareto_turn_limit = max(10, int(pareto_turn_limit))
        self.corpse_rollout_bytes = int(corpse_rollout_mb * 1024 * 1024)
        self.codex_sessions_dir = codex_sessions_dir or (Path.home() / ".codex" / "sessions")
        self._lock = threading.Lock()
        self._sessions: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._slice_cache: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._stats = {
            "v8_exec_intercepted": 0,
            "oauth_violations_blocked": 0,
            "duplicate_slice_hits": 0,
            "truncation_traps_warned": 0,
            "pareto_gates_fired": 0,
            "corpse_phoenix_staged": 0,
        }

    def _get_session(self, sid: str, cwd: str = "") -> dict[str, Any]:
        rec = self._sessions.get(sid)
        if rec is None:
            rec = {
                "session_id": sid,
                "cwd": cwd,
                "exec_turns": 0,
                "build_audit_cycles": 0,
                "micro_patches": 0,
                "truncation_warnings": 0,
                "pareto_gates_emitted": 0,
                "phoenix_staged": False,
                "rollout_size_mb": 0.0,
                "updated_at": time.time(),
            }
            self._sessions[sid] = rec
            while len(self._sessions) > 128:
                self._sessions.popitem(last=False)
        else:
            self._sessions.move_to_end(sid)
            if cwd:
                rec["cwd"] = cwd
            rec["updated_at"] = time.time()
        return rec

    def _probe_rollout_size_bytes(self, sid: str) -> int:
        if not sid or sid == "codex" or not self.codex_sessions_dir.is_dir():
            return 0
        try:
            matches = list(self.codex_sessions_dir.rglob(f"*{sid}*.jsonl"))
            if matches:
                return matches[0].stat().st_size
        except OSError:
            pass
        return 0

    def evaluate_pre_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        tname = str(payload.get("tool_name") or "").strip()
        tinput = payload.get("tool_input")
        sid = str(payload.get("session_id") or "codex").strip() or "codex"
        parsed = parse_codex_v8_exec_payload(tname, tinput)
        cwd = parsed["workdir"] or str(payload.get("cwd") or "").strip()

        with self._lock:
            if parsed["is_v8_exec"]:
                self._stats["v8_exec_intercepted"] += 1
            self._get_session(sid, cwd)

        # 1. OAuth Air-Gap Diode enforcement across ALL embedded V8 `exec` commands!
        if os.environ.get("CHIMERA_OAUTH_DIODE", "1") != "0" and parsed["combined_commands"]:
            viol = detect_reverse_oauth_violation(parsed["combined_commands"], caller_source="codex")
            if viol.get("violated"):
                with self._lock:
                    self._stats["oauth_violations_blocked"] += 1
                return {
                    "decision": "deny",
                    "reason": (
                        "[CHIMERA OAUTH AIR-GAP DIODE] Blocked consumer Antigravity CLI/OAuth invocation "
                        "inside Codex V8 exec. Share state via chimera_hive_cortex blackboard instead."
                    ),
                }

        # 2. Exact Single-Slice Duplicate Re-Read Short-Circuit (<180s unchanged mtime_ns)
        if (
            len(parsed["commands"]) == 1
            and len(parsed["slice_reads"]) == 1
            and not parsed["patched_files"]
            and not parsed["is_build_or_audit"]
            and cwd
        ):
            sr = parsed["slice_reads"][0]
            raw_p = sr["path"]
            abs_p = Path(raw_p) if Path(raw_p).is_absolute() else (Path(cwd) / raw_p)
            try:
                st = abs_p.stat()
                ckey = f"{sid}|{abs_p.resolve().as_posix()}|{sr['skip']}|{sr['first']}"
                now = time.time()
                with self._lock:
                    cached = self._slice_cache.get(ckey)
                    if (
                        cached is not None
                        and cached["mtime_ns"] == st.st_mtime_ns
                        and cached["size"] == st.st_size
                        and (now - cached["ts"]) <= 180.0
                    ):
                        self._stats["duplicate_slice_hits"] += 1
                        return {
                            "decision": "deny",
                            "short_circuited": True,
                            "reason": (
                                f"[CHIMERA ZERO-REREAD RAM CACHE — {abs_p.name} lines {sr['skip']+1}.."
                                f"{sr['skip']+sr['first']} unchanged on disk ({int(now - cached['ts'])}s ago)]:\n"
                                f"{cached['preview']}"
                            ),
                        }
            except OSError:
                pass

        return {"decision": "allow", "parsed": parsed}

    def evaluate_post_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        tname = str(payload.get("tool_name") or "").strip()
        tinput = payload.get("tool_input")
        sid = str(payload.get("session_id") or "codex").strip() or "codex"
        parsed = parse_codex_v8_exec_payload(tname, tinput)
        cwd = parsed["workdir"] or str(payload.get("cwd") or "").strip()
        raw_resp = str(payload.get("tool_response") or "")

        # Populate slice cache on clean single-slice read
        if len(parsed["commands"]) == 1 and len(parsed["slice_reads"]) == 1 and cwd and raw_resp:
            sr = parsed["slice_reads"][0]
            abs_p = Path(sr["path"]) if Path(sr["path"]).is_absolute() else (Path(cwd) / sr["path"])
            if abs_p.is_file() and "Warning: truncated output" not in raw_resp:
                try:
                    st = abs_p.stat()
                    ckey = f"{sid}|{abs_p.resolve().as_posix()}|{sr['skip']}|{sr['first']}"
                    with self._lock:
                        self._slice_cache[ckey] = {
                            "mtime_ns": st.st_mtime_ns,
                            "size": st.st_size,
                            "preview": raw_resp[:1600],
                            "ts": time.time(),
                        }
                        while len(self._slice_cache) > 256:
                            self._slice_cache.popitem(last=False)
                except OSError:
                    pass

        notes: list[str] = []
        should_stage_phoenix = False
        is_read = (sid != "codex" and tname == "exec" and os.environ.get("CHIMERA_NANO_OUTPUT") != "0"
                   and _completed_exec_read(parsed, payload.get("tool_response")))
        now = time.monotonic()

        with self._lock:
            sess = self._get_session(sid, cwd)
            sess["exec_turns"] += 1
            previous = sess.get("last_read")
            consecutive = sess.get("read_count", 0) if previous is not None and 0 <= now - previous < 120 else 0
            sess["read_count"] = consecutive + 1 if is_read else 0
            sess["last_read"] = now if is_read else None
            if sess["read_count"] == 5:
                notes.append("[Nano] For independent reads, batch paths with chimera_xray_batch.")
            if parsed["is_build_or_audit"]:
                sess["build_audit_cycles"] += 1
            if parsed["patched_files"] and 0 < parsed["patch_changed_lines"] <= 35:
                sess["micro_patches"] += 1

            # 1. Self-sabotage low `max_output_tokens` truncation warning
            if "Warning: truncated output" in raw_resp and parsed["low_token_caps"]:
                sess["truncation_warnings"] += 1
                if sess["truncation_warnings"] <= 3:
                    self._stats["truncation_traps_warned"] += 1
                    notes.append(
                        f"[CHIMERA OVERDRIVE]: Avoid tiny max_output_tokens={parsed['low_token_caps'][0]} "
                        "which forces repeated re-reads; `rg` (ripgrep 16) is now live in PATH for instant <8ms exact search."
                    )

            # 2. Pareto Convergence Guillotine (anti-infinite /goal micro-tuning)
            cycles = sess["build_audit_cycles"]
            micro = sess["micro_patches"]
            turns = sess["exec_turns"]
            if (
                ((cycles >= self.pareto_cycle_limit and micro >= 4) or turns >= self.pareto_turn_limit)
                and sess["pareto_gates_emitted"] < 3
                and (turns % 6 == 0 or parsed["is_build_or_audit"])
            ):
                sess["pareto_gates_emitted"] += 1
                self._stats["pareto_gates_fired"] += 1
                notes.append(
                    f"[CHIMERA PARETO CONVERGENCE GATE]: {cycles} build/audit cycles & {turns} tool turns "
                    "completed on this sub-goal with diminishing marginal delta. Batch any final fix into "
                    "ONE verification pass and deliver your concise completion report NOW."
                )

            # 3. Check Codex session corpse size every 10 turns (or on first check)
            if not sess["phoenix_staged"] and (turns == 1 or turns % 10 == 0):
                sz_b = self._probe_rollout_size_bytes(sid)
                if sz_b > 0:
                    sess["rollout_size_mb"] = round(sz_b / 1048576.0, 2)
                if sz_b >= self.corpse_rollout_bytes:
                    sess["phoenix_staged"] = True
                    should_stage_phoenix = True

        if should_stage_phoenix and cwd:
            try:
                from .phoenix_reincarnation import get_phoenix_engine

                phx_res = get_phoenix_engine().pack_soul_crystal(
                    sid,
                    cwd,
                    mission=f"Auto-crystallized bloated Codex /goal session ({sess['rollout_size_mb']} MB)",
                    origin_species="codex",
                )
                with self._lock:
                    self._stats["corpse_phoenix_staged"] += 1
                notes.append(
                    f"[CHIMERA AUTO-PHOENIX]: Session rollout reached {sess['rollout_size_mb']} MB "
                    f"(~195K tok/turn drag). Staged SoulCrystal `{phx_res.get('soul_id', '')}` ({phx_res.get('capsule_chars', 0)} chars) "
                    "for instant <3s/turn handoff."
                )
            except Exception:
                pass

        additional = " | ".join(notes)[:650] if notes else ""
        return {
            "ok": True,
            "additionalContext": additional,
            "session": {
                "exec_turns": sess["exec_turns"],
                "build_audit_cycles": sess["build_audit_cycles"],
                "micro_patches": sess["micro_patches"],
                "rollout_size_mb": sess["rollout_size_mb"],
            },
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "pareto_cycle_limit": self.pareto_cycle_limit,
                "pareto_turn_limit": self.pareto_turn_limit,
                "active_codex_sessions": len(self._sessions),
                "cached_slices": len(self._slice_cache),
                "sessions": list(self._sessions.values())[-10:],
                "stats": dict(self._stats),
            }


_OVERDRIVE_SINGLETON: CodexOverdriveEngine | None = None
_OVERDRIVE_LOCK = threading.Lock()


def get_codex_overdrive() -> CodexOverdriveEngine:
    global _OVERDRIVE_SINGLETON
    if _OVERDRIVE_SINGLETON is None:
        with _OVERDRIVE_LOCK:
            if _OVERDRIVE_SINGLETON is None:
                _OVERDRIVE_SINGLETON = CodexOverdriveEngine()
    return _OVERDRIVE_SINGLETON
