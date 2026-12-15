"""CHIMERA Omega-Spine Quota-Cliff Defense, OAuth Air-Gap Diode & Stigmergic Blackboard.

Addresses multi-session tool-call velocity cliffs, trajectory bloat, and Google ToS Section 6
prohibitions on third-party agent orchestration of consumer Antigravity OAuth logins:
  1. Quota-Cliff 5h Velocity Radar — sliding 5-hour weighted tool-call pressure gauge
     across all local sessions (`GREEN` / `AMBER` / `RED` homeostatic posture).
  2. Shell Chain-Breaker Steering — quote-aware detection of chained shell commands
     (`&&`, `||`, `|`, `;`, redirects, subshells) with non-destructive steering.
  3. Trajectory Auto-Crystallize — per-session cumulative trajectory byte tracking with
     automatic `<= 2.2 KB` Akashic Handoff Capsule persistence before `280K`-char cliffs.
  4. OAuth Air-Gap Diode — one-way sovereignty firewall blocking third-party agents
     (Codex, Claude Code, background scripts) from invoking `agy` / consumer Antigravity
     OAuth endpoints (`permissionDecision: "deny"` in `< 1 ms`), enforcing official
     `GEMINI_API_KEY` or Stigmergic Blackboard collaboration instead.
  5. 3-Way Stigmergic Blackboard — zero-OAuth cross-agent & cross-host (`win-desktop` <->
     `svhome` <-> `Colab`) content-addressed memory board (`blackboard_post`, `blackboard_read`,
     `blackboard_sync`, `trinity_sync`) authenticated via `peer_guard` `X-Chimera-Peer-Auth`.
  6. Read-Only Prompt Hygiene & Sovereignty Audit — verifies clean `GEMINI.md` budgets
     and zero reverse-OAuth leakage paths.

Zero subprocesses, O(1) amortized hot-path overhead (<0.5 ms), bounded memory footprint.
"""

from __future__ import annotations

import collections
import datetime
import hashlib
import json
import os
import socket
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


_PURE_GEMINI_WEIGHT_DEFAULTS: dict[str, float] = {
    "uncached": 1.0,
    "cached": 0.1,
    "output": 1.0,
    "continuation_cliff_tokens": 65536.0,
    "ultra_short_to_weekly_ratio": 4.0,
    "ultra_prehold_settle_s": 135.0,
}


def load_pure_gemini_weights() -> dict[str, float]:
    """Load pure-Gemini token billing weights (uncached, cached, output).

    Default calibration matches Gemini billed-token telemetry:
      billed = uncached * 1.0 + cached * 0.1 + output * 1.0
    Overridable via `CHIMERA_GEMINI_WEIGHTS`, e.g.:
      - "1.0,0.1,1.0" (positional: uncached,cached,output)
      - "uncached=1.0,cached=0.05,output=5.0" (key=value pairs)
    """
    weights = dict(_PURE_GEMINI_WEIGHT_DEFAULTS)
    raw = str(os.environ.get("CHIMERA_GEMINI_WEIGHTS") or "").strip()
    if not raw:
        return weights
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    try:
        if parts and all("=" in p for p in parts):
            for part in parts:
                k, v = part.split("=", 1)
                kk = k.strip().lower()
                if kk in ("uncached", "cached", "output"):
                    val = float(v.strip())
                    if val >= 0.0:
                        weights[kk] = val
        elif len(parts) == 3:
            u, c, o = (float(parts[0]), float(parts[1]), float(parts[2]))
            if u >= 0.0 and c >= 0.0 and o >= 0.0:
                weights["uncached"] = u
                weights["cached"] = c
                weights["output"] = o
    except (ValueError, TypeError):
        return dict(_PURE_GEMINI_WEIGHT_DEFAULTS)
    return weights


WINDOW_5H_SECONDS = 18_000.0
RECENT_RATE_WINDOW_SECONDS = 900.0  # 15-minute burn-rate estimator
ACTIVE_SESSION_WINDOW_SECONDS = 300.0  # 5-minute concurrent session window

DEFAULT_CLIFF_BUDGET = 4800.0  # Conservative margin below observed ~5,600/5h cliff
AMBER_THRESHOLD_RATIO = 0.60
RED_THRESHOLD_RATIO = 0.80

DEFAULT_TRAJ_WARN_CHARS = 80_000
DEFAULT_TRAJ_CRIT_CHARS = 140_000
REFERENCE_CLIFF_TRAJ_CHARS = 280_000

MAX_RADAR_EVENTS = 12_000
MAX_SESSIONS = 512
MAX_CRYSTALS = 64
MAX_BLACKBOARD_ENTRIES = 128
MAX_TOUCHED_FILES_PER_SESSION = 24
MAX_RECENT_ERRORS_PER_SESSION = 6
MAX_TURN_FANOUT_HISTORY = 24
MAX_READ_FINGERPRINTS_PER_SESSION = 48
MAX_HARNESS_BUCKETS = 32

DEFAULT_SERIAL_STREAK_TRIGGER = 2
DEFAULT_SERIAL_NUDGE_COOLDOWN_S = 120.0
BASE_SPILL_CAP_BYTES = 8600
AMBER_SPILL_CAP_BYTES = 5200
RED_SPILL_CAP_BYTES = 3600

# Macro-batched or control tools whose single-tool turn is NOT serial drift
_MACRO_BATCH_OR_CONTROL_TOOLS = frozenset({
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

# Tool family classification (mirrors hook_router.py conventions)
_READ_TOOLS = frozenset({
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
    "notebook_edit",
})
_CMD_TOOLS = frozenset({
    "run_command",
    "bash",
    "shell",
    "execute_command",
    "terminal",
    "powershell",
    "run_in_terminal",
    "command",
})
_MCP_READ_TOOLS = frozenset({
    "chimera_bootstrap",
    "chimera_xray_batch",
    "chimera_surgical_bundle",
})

_READONLY_CMD_HEAD_RE = re.compile(
    r"(?i)^\s*(?:"
    r"git\s+(?:--no-optional-locks\s+)?(?:status|diff|log|branch|rev-parse|show|ls-files)\b|"
    r"(?:ls|dir|get-childitem|gci|pwd|get-location|cat|type|get-content|gc|head|tail|wc|stat)\b|"
    r"(?:select-string|sls|rg|ripgrep|grep|findstr|where\.exe|which|get-filehash)\b|"
    r"(?:python|python3|py|node|git|dotnet|cargo|rustc)\s+--version\b"
    r")"
)
_READONLY_INSPECT_CHAIN_RE = re.compile(
    r"(?i)\b(?:get-childitem|gci|select-string|sls|get-content|get-filehash|findstr|"
    r"grep|rg|find|ls|dir|cat|head|tail|wc|git\s+(?:status|diff|log|branch|show))\b"
)
_BUILD_OR_TEST_RE = re.compile(
    r"(?i)\b(?:pytest|unittest|dotnet\s+(?:build|test)|npm\s+(?:test|run)|cargo\s+(?:test|build)|tsc|mypy|ruff|eslint)\b"
)
_MUTATING_CMD_RE = re.compile(
    r"(?i)(?:^|\s)(?:rm|del|remove-item|mv|move-item|cp|copy-item|set-content|out-file|tee|"
    r"git\s+(?:commit|push|pull|reset|checkout|clean|rebase|merge|add|stash)|"
    r"pip\s+install|npm\s+install|--fix|--write)\b"
)

# OAuth Air-Gap Diode patterns (Google Antigravity Additional ToS Section 6 protection):
# Blocks third-party coding agents / automated shell invocations from wrapping or orchestrating
# personal Antigravity OAuth (`agy acp`, `agy -p`, consumer OAuth token scraping, or OAuth proxy arbitrage).
_REVERSE_AGY_INVOCATION_RE = re.compile(
    r"(?i)(?:^|[;&|\s\"'\\/])(?:agy(?:\.exe|\.cmd)?|antigravity-cli(?:\.exe)?)\s+"
    r"(?:acp\b|-p\b|--prompt\b|run\b|chat\b|exec\b|--dangerously-skip-permissions\b)"
)
_OAUTH_TOKEN_SCRAPE_RE = re.compile(
    r"(?i)(?:cat|type|get-content|gc|cp|copy|copy-item|curl|invoke-webrequest|python\w*)\b[^\r\n]*"
    r"(?:antigravity[^\r\n]*(?:oauth|token|credentials|auth\.json)|oauth_creds\.json|cliproxyapi)"
)
_CONSUMER_OAUTH_ARBITRAGE_RE = re.compile(
    r"(?i)(?:x-tqouta-bucket-arbitrage|cliproxyapi[^\r\n]*antigravity|antigravity[^\r\n]*cliproxyapi)"
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?i)\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{20,})\b"
)


def _scrub_sensitive(text: str) -> str:
    if not text:
        return ""
    out = _EMAIL_RE.sub("[redacted-email]", str(text))
    out = _SECRET_RE.sub("[redacted-secret]", out)
    return out


def detect_reverse_oauth_violation(cmd_or_target: str, *, caller_source: str = "") -> dict[str, Any]:
    """Detect prohibited third-party agent orchestration or scraping of consumer Antigravity OAuth.

    Strictly enforces Google Antigravity Additional Terms of Service Section 6 so external
    coding agents (Codex, Claude Code, shell wrappers) never auto-delegate into personal OAuth.
    """
    raw = str(cmd_or_target or "").strip()
    if not raw:
        return {"violated": False, "rule": "", "reason": "", "sanctioned_alternative": ""}

    sanctioned = (
        "Post shared state via chimera_hive_cortex(action='blackboard_post') for human-initiated T3 Code review, "
        "or configure an official Google AI Studio GEMINI_API_KEY instead of consumer Antigravity OAuth."
    )

    if _REVERSE_AGY_INVOCATION_RE.search(raw):
        src_note = f" (caller={caller_source})" if caller_source else ""
        return {
            "violated": True,
            "rule": "reverse_agy_cli_invocation",
            "reason": (
                f"[CHIMERA OAuth Air-Gap Diode] Blocked automated/third-party invocation of `agy` CLI{src_note} "
                f"to protect personal Google/Antigravity account from ToS Section 6 suspension. {sanctioned}"
            ),
            "sanctioned_alternative": sanctioned,
        }

    if _OAUTH_TOKEN_SCRAPE_RE.search(raw):
        return {
            "violated": True,
            "rule": "consumer_oauth_token_scraping",
            "reason": (
                f"[CHIMERA OAuth Air-Gap Diode] Blocked extraction/proxying of personal Antigravity OAuth credentials. "
                f"{sanctioned}"
            ),
            "sanctioned_alternative": sanctioned,
        }

    if _CONSUMER_OAUTH_ARBITRAGE_RE.search(raw):
        return {
            "violated": True,
            "rule": "consumer_oauth_proxy_arbitrage",
            "reason": (
                f"[CHIMERA OAuth Air-Gap Diode] Blocked consumer-OAuth proxy arbitrage request. {sanctioned}"
            ),
            "sanctioned_alternative": sanctioned,
        }

    return {"violated": False, "rule": "", "reason": "", "sanctioned_alternative": ""}


def _env_float(name: str, default: float, *, minimum: float = 1.0) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _env_int(name: str, default: int, *, minimum: int = 1000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _extract_command_text(args: dict[str, Any] | None) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("CommandLine", "command", "cmd", "command_line", "input"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _fast_git_head(repo_path: str) -> str:
    """Read current git branch directly from `.git/HEAD` with zero subprocesses."""
    if not repo_path:
        return ""
    try:
        head_p = Path(repo_path) / ".git" / "HEAD"
        if head_p.is_file():
            raw = head_p.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("ref: refs/heads/"):
                return raw[len("ref: refs/heads/"):].strip()
            return raw[:12]
    except OSError:
        pass
    return ""


def _short_sha256_file(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return ""
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()[:12]
    except OSError:
        return ""


def detect_shell_chain(cmd: str) -> dict[str, Any]:
    """Quote-aware detector for chained shell operators (`&&`, `||`, `|`, `;`, redirects, subshells)."""
    raw = str(cmd or "").strip()
    if not raw:
        return {
            "is_chained": False,
            "operators": [],
            "statement_count": 0,
            "is_readonly_chain": False,
            "is_test_or_build_chain": False,
            "recommended_replacement": "",
        }

    ops: list[str] = []
    in_sq = False
    in_dq = False
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if in_sq:
            if ch == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == "`":
                ops.append("`")
            elif ch == "$" and i + 1 < n and raw[i + 1] == "(":
                ops.append("$(")
                i += 2
                continue
            elif ch == "\\" and i + 1 < n:
                i += 2
                continue
            elif ch == '"':
                in_dq = False
            i += 1
            continue

        if ch == "'":
            in_sq = True
        elif ch == '"':
            in_dq = True
        elif ch == "&" and i + 1 < n and raw[i + 1] == "&":
            ops.append("&&")
            i += 2
            continue
        elif ch == "|" and i + 1 < n and raw[i + 1] == "|":
            ops.append("||")
            i += 2
            continue
        elif ch == "|":
            ops.append("|")
        elif ch == ";":
            ops.append(";")
        elif ch == "\n":
            ops.append("newline")
        elif ch in (">", "<"):
            if ch == ">" and i > 0 and raw[i - 1] == "2":
                tail = raw[i - 1 : i + 12]
                if "2>/dev/null" in tail or "2>&1" in tail:
                    ops.append("2>redirect")
                else:
                    ops.append(">")
            else:
                ops.append(ch)
        elif ch == "`":
            ops.append("`")
        elif ch == "$" and i + 1 < n and raw[i + 1] == "(":
            ops.append("$(")
            i += 2
            continue
        i += 1

    unique_ops: list[str] = []
    for op in ops:
        if op not in unique_ops:
            unique_ops.append(op)

    is_chained = bool(unique_ops)
    has_mut = bool(_MUTATING_CMD_RE.search(raw))
    is_test_or_build = bool(_BUILD_OR_TEST_RE.search(raw))
    is_readonly_chain = bool(is_chained and not has_mut and not is_test_or_build and _READONLY_INSPECT_CHAIN_RE.search(raw))

    replacement = ""
    if is_chained:
        if is_readonly_chain:
            replacement = "Use chimera_xray_batch (outline/regex_search/file_slice/list_files) or a single clean read-only command."
        elif is_test_or_build:
            replacement = "Use chimera_commit_verify({repo,jobs:[...]}) (parallel DAG + 7-kind smart_digest) or chimera_hive_cortex(action='turn_transaction') instead of chained build/test shell."
        else:
            replacement = "Avoid shell chaining (&&/|/;); batch reads/edits/verify via chimera_hive_cortex(action='turn_transaction')."

    return {
        "is_chained": is_chained,
        "operators": unique_ops,
        "operator_count": len(ops),
        "statement_count": 1 + sum(1 for o in ops if o in ("&&", "||", ";", "newline")),
        "is_readonly_chain": is_readonly_chain,
        "is_test_or_build_chain": is_test_or_build,
        "recommended_replacement": replacement,
    }


def is_clean_single_readonly_command(cmd: str) -> bool:
    """Return True iff `cmd` is a single unchained read-only shell command."""
    raw = str(cmd or "").strip()
    if not raw:
        return False
    chain = detect_shell_chain(raw)
    if chain["is_chained"]:
        return False
    if _MUTATING_CMD_RE.search(raw):
        return False
    return bool(_READONLY_CMD_HEAD_RE.match(raw))


def classify_tool_weight(tool_name: str, args: dict[str, Any] | None = None) -> tuple[str, float, dict[str, Any]]:
    """Classify tool-call trigger pressure weight calibrated to multi-session cliff dynamics."""
    tlow = str(tool_name or "").strip().lower()
    a = args if isinstance(args, dict) else {}

    if tlow in _READ_TOOLS:
        return "read_clean", 0.0, {}

    if tlow in _CMD_TOOLS:
        cmd = _extract_command_text(a)
        chain = detect_shell_chain(cmd)
        if chain["is_chained"]:
            return "shell_chained", 2.0, chain
        if is_clean_single_readonly_command(cmd):
            return "shell_readonly_clean", 0.0, chain
        return "shell_write", 1.2, chain

    if tlow in _EDIT_TOOLS:
        return "edit_tool", 1.0, {}

    if tlow == "call_mcp_tool":
        inner = str(a.get("ToolName") or a.get("tool_name") or a.get("name") or "").strip().lower()
        if inner in _MCP_READ_TOOLS:
            return "mcp_read_batch", 0.5, {"mcp_tool": inner}
        return "mcp_call", 0.75, {"mcp_tool": inner}

    if tlow in _MCP_READ_TOOLS:
        return "mcp_read_batch", 0.5, {"mcp_tool": tlow}

    if tlow.startswith("chimera_") or tlow.startswith("mcp_"):
        return "mcp_call", 0.75, {"mcp_tool": tlow}

    return "other_tool", 0.5, {}


def _estimate_payload_chars(obj: Any, *, cap: int = 24_000) -> int:
    if obj is None:
        return 0
    if isinstance(obj, str):
        return min(len(obj), cap)
    try:
        encoded = json.dumps(obj, ensure_ascii=False, default=str)
        return min(len(encoded), cap)
    except Exception:
        return min(len(str(obj)), cap)


_COUNTRY_UTC_BANDS: dict[str, tuple[float, float]] = {
    "VN": (7.0, 7.0),
    "TH": (7.0, 7.0),
    "LA": (7.0, 7.0),
    "KH": (7.0, 7.0),
    "ID": (7.0, 9.0),
    "SG": (8.0, 8.0),
    "MY": (8.0, 8.0),
    "TW": (8.0, 8.0),
    "HK": (8.0, 8.0),
    "CN": (8.0, 8.0),
    "PH": (8.0, 8.0),
    "JP": (9.0, 9.0),
    "KR": (9.0, 9.0),
    "IN": (5.5, 5.5),
    "AU": (8.0, 11.0),
    "DE": (1.0, 2.0),
    "FR": (1.0, 2.0),
    "NL": (1.0, 2.0),
    "GB": (0.0, 1.0),
    "US": (-10.0, -4.0),
    "CA": (-8.0, -3.5),
}


def check_network_timezone_alignment(
    *,
    local_utc_offset_hours: float | None = None,
    detected_country: str = "",
    proxy_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only diagnostic checking whether foreign proxy/VPN settings conflict with real OS timezone.

    Strictly read-only: NEVER spoofs or modifies OS timezone, network settings, or client telemetry.
    """
    if local_utc_offset_hours is None:
        now_dt = datetime.datetime.now().astimezone()
        utcoff = now_dt.utcoffset()
        offset_h = round(utcoff.total_seconds() / 3600.0, 2) if utcoff is not None else 0.0
        tz_name = str(now_dt.tzname() or f"UTC{offset_h:+g}")
    else:
        offset_h = round(float(local_utc_offset_hours), 2)
        tz_name = f"UTC{offset_h:+g}"

    env_map = proxy_env if proxy_env is not None else dict(os.environ)
    external_proxies: list[str] = []
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        val = str(env_map.get(k) or "").strip()
        if not val:
            continue
        parsed = urllib.parse.urlsplit(val if "://" in val else f"http://{val}")
        h = (parsed.hostname or "").strip().lower()
        if h and h not in ("127.0.0.1", "localhost", "::1"):
            external_proxies.append(f"{k}={h}:{parsed.port or ''}".rstrip(":"))

    cc = str(detected_country or env_map.get("CHIMERA_EXPECTED_COUNTRY") or "").strip().upper()
    aligned = True
    warning = ""
    if cc and cc in _COUNTRY_UTC_BANDS:
        lo, hi = _COUNTRY_UTC_BANDS[cc]
        if not (lo - 0.5 <= offset_h <= hi + 0.5):
            aligned = False
            warning = (
                f"Exit region {cc} (UTC{lo:+g}..UTC{hi:+g}) mismatches real OS timezone {tz_name} (UTC{offset_h:+g}). "
                f"Disable foreign VPN/Exit-Node before interactive sessions so IP region matches local timezone."
            )
    if external_proxies and not warning:
        warning = (
            f"Non-loopback proxy env active ({', '.join(external_proxies[:2])}); verify exit IP region matches {tz_name}."
        )

    return {
        "ok": aligned,
        "aligned": aligned,
        "local_tz": tz_name,
        "utc_offset_hours": offset_h,
        "checked_country": cc or None,
        "external_proxy_env": external_proxies,
        "warning": warning,
    }


def _norm_repo_path(repo: str | Path) -> str:
    s = str(repo or "").strip()
    if not s:
        return ""
    return s.replace("\\", "/").rstrip("/")


def compute_quadratic_turn_tax(
    est_traj_chars: int,
    *,
    fanout: int = 1,
    is_serial_drift: bool = False,
    base_thinking: float = 1.0,
    traj_scale_per_10k: float = 0.35,
    serial_penalty: float = 0.50,
) -> dict[str, Any]:
    """Model the true O(T^2) per-invocation quota tax: full-history replay + Thinking pass.

    Batching N independent tool calls into 1 turn pays (base_thinking + context_replay) ONCE
    instead of N times. Serial single-tool turns at high trajectory depth pay a quadratic penalty.
    """
    chars = max(0, int(est_traj_chars))
    n_tools = max(1, int(fanout))
    context_factor = float(chars) / 10_000.0
    base_turn_cost = float(base_thinking) + float(traj_scale_per_10k) * context_factor
    mult = (1.0 + float(serial_penalty)) if is_serial_drift else 1.0
    turn_tax = round(base_turn_cost * mult, 3)
    serial_waste = round(base_turn_cost * float(serial_penalty), 3) if is_serial_drift else 0.0
    amortized_per_tool = round(turn_tax / float(n_tools), 3)
    return {
        "turn_tax": turn_tax,
        "base_turn_cost": round(base_turn_cost, 3),
        "serial_waste": serial_waste,
        "amortized_per_tool": amortized_per_tool,
        "multiplier": round(mult, 2),
        "est_traj_chars": chars,
        "fanout": n_tools,
        "is_serial_drift": bool(is_serial_drift),
    }


def _extract_read_range_key(rel: str, args: dict[str, Any] | None) -> str:
    d = args if isinstance(args, dict) else {}
    s = int(d.get("StartLine") or d.get("start_line") or 0)
    e = int(d.get("EndLine") or d.get("end_line") or 0)
    bo = int(d.get("ByteOffset") or d.get("byte_offset") or 0)
    return f"{rel}:{s}:{e}:{bo}"


def _client_family(client_tag: str) -> str:
    raw = str(client_tag or "").strip().lower()
    if "@" in raw:
        return raw.split("@", 1)[0].strip() or "unknown"
    return raw or "unknown"


@dataclass
class _HarnessBucket:
    client_tag: str
    first_seen: float = 0.0
    last_seen: float = 0.0
    turns: int = 0
    total_fanout: int = 0
    serial_turns: int = 0
    parallel_turns: int = 0
    redundant_reads: int = 0
    total_turn_tax: float = 0.0
    serial_waste_tax: float = 0.0
    recent_fanouts: collections.deque[int] = field(default_factory=lambda: collections.deque(maxlen=64))


@dataclass
class _SessionState:
    cid: str
    repo: str = ""
    client_tag: str = ""
    first_seen: float = 0.0
    last_seen: float = 0.0
    invocations: int = 0
    tool_calls: int = 0
    shell_calls: int = 0
    shell_chained_calls: int = 0
    shell_readonly_clean_calls: int = 0
    mcp_calls: int = 0
    edit_calls: int = 0
    read_clean_calls: int = 0
    weighted_pressure: float = 0.0
    est_traj_chars: int = 0
    last_crystallized_chars: int = 0
    crystallize_count: int = 0
    crystallize_pending: bool = False
    crystallize_reason: str = ""
    last_posture_notified: str = "GREEN"
    last_posture_notice_mono: float = 0.0
    last_chain_nudge_mono: float = 0.0
    pending_chain_nudge: str = ""
    blackboard_cursor_seq: int = 0
    touched_files: collections.OrderedDict[str, float] = field(default_factory=collections.OrderedDict)
    recent_errors: collections.deque[str] = field(default_factory=lambda: collections.deque(maxlen=MAX_RECENT_ERRORS_PER_SESSION))
    # Serial-Drift Nociceptive Reflex + Quadratic Turn-Tax state
    current_turn_tools: int = 0
    current_turn_kinds: list[str] = field(default_factory=list)
    current_turn_tool_names: list[str] = field(default_factory=list)
    current_turn_paths: list[str] = field(default_factory=list)
    current_turn_had_error: bool = False
    recent_turn_fanouts: collections.deque[dict[str, Any]] = field(
        default_factory=lambda: collections.deque(maxlen=MAX_TURN_FANOUT_HISTORY)
    )
    serial_streak: int = 0
    max_serial_streak: int = 0
    serial_turns_total: int = 0
    parallel_turns_total: int = 0
    redundant_read_count: int = 0
    read_fingerprints: collections.OrderedDict[str, str] = field(default_factory=collections.OrderedDict)
    total_turn_tax: float = 0.0
    serial_waste_tax: float = 0.0
    last_serial_nudge_mono: float = 0.0
    pending_serial_nudge: str = ""
    last_cortisol_level: float = 0.0
    last_user_prompt_mono: float = 0.0


class QuotaShieldEngine:
    """Thread-safe 5h Radar, Chain-Breaker, Auto-Crystallizer, OAuth Diode & Stigmergic Blackboard."""

    def __init__(
        self,
        *,
        window_s: float = WINDOW_5H_SECONDS,
        cliff_budget: float | None = None,
        amber_ratio: float = AMBER_THRESHOLD_RATIO,
        red_ratio: float = RED_THRESHOLD_RATIO,
        traj_warn_chars: int | None = None,
        traj_crit_chars: int | None = None,
        posture_notice_cooldown_s: float = 120.0,
        chain_nudge_cooldown_s: float = 90.0,
        serial_streak_trigger: int = DEFAULT_SERIAL_STREAK_TRIGGER,
        serial_nudge_cooldown_s: float = DEFAULT_SERIAL_NUDGE_COOLDOWN_S,
        enable_bios_coupling: bool = True,
        ephemeral_bios: bool = False,
        node_name: str = "",
        blackboard_snapshot_path: Path | None = None,
        clock: Callable[[], float] | None = None,
        mono_clock: Callable[[], float] | None = None,
    ) -> None:
        self.window_s = max(60.0, float(window_s))
        self.cliff_budget = (
            max(10.0, float(cliff_budget))
            if cliff_budget is not None
            else _env_float("CHIMERA_QUOTA_CLIFF_BUDGET", DEFAULT_CLIFF_BUDGET, minimum=10.0)
        )
        self.amber_ratio = max(0.1, min(0.95, float(amber_ratio)))
        self.red_ratio = max(self.amber_ratio + 0.05, min(1.0, float(red_ratio)))
        self.traj_warn_chars = (
            max(4000, int(traj_warn_chars))
            if traj_warn_chars is not None
            else _env_int("CHIMERA_TRAJ_WARN_CHARS", DEFAULT_TRAJ_WARN_CHARS, minimum=4000)
        )
        self.traj_crit_chars = (
            max(self.traj_warn_chars + 4000, int(traj_crit_chars))
            if traj_crit_chars is not None
            else _env_int("CHIMERA_TRAJ_CRIT_CHARS", DEFAULT_TRAJ_CRIT_CHARS, minimum=8000)
        )
        self.posture_notice_cooldown_s = max(0.0, float(posture_notice_cooldown_s))
        self.chain_nudge_cooldown_s = max(0.0, float(chain_nudge_cooldown_s))
        self.serial_streak_trigger = max(2, int(serial_streak_trigger))
        self.serial_nudge_cooldown_s = max(0.0, float(serial_nudge_cooldown_s))
        self.enable_bios_coupling = bool(enable_bios_coupling)
        self.ephemeral_bios = bool(ephemeral_bios)
        # platform.node() also probes the Windows version via a subprocess
        # on Python 3.11. The quota ledger needs just the local hostname.
        node = node_name or os.environ.get("CHIMERA_NODE_NAME")
        if not node:
            try:
                node = socket.gethostname()
            except OSError:
                node = None
        self.node_name = str(node or "local").strip()
        self._blackboard_snapshot_path = blackboard_snapshot_path
        self._clock = clock or time.time
        self._mono = mono_clock or time.monotonic

        self._lock = threading.Lock()
        # Tuple: (mono_ts, wall_ts, weight, kind, cid)
        self._events: collections.deque[tuple[float, float, float, str, str]] = collections.deque()
        self._used_weight: float = 0.0
        self._by_kind_window: dict[str, int] = {}
        self._sessions: collections.OrderedDict[str, _SessionState] = collections.OrderedDict()
        self._crystals: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._blackboard: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._blackboard_seq: int = 0
        self._oauth_block_by_rule: dict[str, int] = {}
        # Rolling 5h HTTP 429 events: (mono_ts, wall_ts, domain, retry_after_s)
        self._http_429_events: collections.deque[tuple[float, float, str, float]] = collections.deque(maxlen=256)
        # Harness-Regression Seismograph + lazy BIOS bridges (0 B boot RSS)
        self._harness_buckets: collections.OrderedDict[str, _HarnessBucket] = collections.OrderedDict()
        self._active_client_tag: str = ""
        self._harness_regressions: collections.deque[dict[str, Any]] = collections.deque(maxlen=16)
        self._friston_brain: Any = None
        self._last_friston_surprise: float = 0.0
        self._endocrine_ref: Any = None
        self._last_endocrine_pulse_mono: float = 0.0
        self._stats: dict[str, Any] = {
            "total_pre_tool_events": 0,
            "total_post_tool_events": 0,
            "total_post_invocations": 0,
            "chained_shells_detected": 0,
            "chain_breaker_nudges": 0,
            "amber_transitions": 0,
            "red_transitions": 0,
            "pacer_blocks_advised": 0,
            "auto_crystallizations": 0,
            "manual_crystallizations": 0,
            "turn_transactions": 0,
            "turn_ops_collapsed": 0,
            "oauth_airgap_blocks": 0,
            "http_429_recorded": 0,
            "blackboard_posts": 0,
            "blackboard_syncs": 0,
            "blackboard_handoffs_injected": 0,
            "serial_drift_nudges": 0,
            "serial_turns_detected": 0,
            "parallel_turns_detected": 0,
            "redundant_reads_detected": 0,
            "quadratic_turn_tax_total": 0.0,
            "serial_waste_tax_total": 0.0,
            "harness_regressions_detected": 0,
            "endocrine_cortisol_pulses": 0,
            "stream_64k_continuations": 0,
            "stream_64k_reingest_tokens_est": 0,
        }
        self._pure_gemini_weights: dict[str, float] = load_pure_gemini_weights()

    def get_pure_gemini_weights(self) -> dict[str, float]:
        """Return active pure-Gemini billing weights, honoring dynamic `CHIMERA_GEMINI_WEIGHTS`."""
        if str(os.environ.get("CHIMERA_GEMINI_WEIGHTS") or "").strip():
            return load_pure_gemini_weights()
        return dict(self._pure_gemini_weights)

    def estimate_billed_tokens(
        self,
        *,
        uncached_tokens: float = 0.0,
        cached_tokens: float = 0.0,
        output_tokens: float = 0.0,
    ) -> int:
        """Compute estimated billed tokens under active pure-Gemini weights."""
        w = self.get_pure_gemini_weights()
        est = (
            max(0.0, float(uncached_tokens or 0.0)) * float(w.get("uncached", 1.0))
            + max(0.0, float(cached_tokens or 0.0)) * float(w.get("cached", 0.1))
            + max(0.0, float(output_tokens or 0.0)) * float(w.get("output", 1.0))
        )
        return max(0, int(round(est)))

    def record_stream_continuation(
        self,
        *,
        output_tokens: int,
        stream_calls: int = 1,
        turns: int = 1,
    ) -> dict[str, Any]:
        """Track hidden agy >= 65,536-token auto-continuation re-ingest events."""
        out = max(0, int(output_tokens or 0))
        safe_turns = max(1, int(turns or 1))
        hidden = max(0, int(stream_calls or safe_turns) - safe_turns)
        if hidden == 0 and out >= 65536:
            hidden = out // 65536
        reingest_est = min(out, hidden * 65536) if hidden > 0 else 0
        with self._lock:
            if hidden > 0:
                self._stats["stream_64k_continuations"] = int(self._stats.get("stream_64k_continuations", 0)) + hidden
                self._stats["stream_64k_reingest_tokens_est"] = (
                    int(self._stats.get("stream_64k_reingest_tokens_est", 0)) + reingest_est
                )
        return {
            "ok": True,
            "cliff_crossed": hidden > 0 or out >= 65536,
            "hidden_continuations": hidden,
            "estimated_reingest_tokens": reingest_est,
        }

    # --- Internal Helpers (caller holds self._lock) ---

    def _prune_locked(self, now_m: float) -> None:
        cutoff = now_m - self.window_s
        while self._events and self._events[0][0] < cutoff:
            _, _, w, kind, _ = self._events.popleft()
            self._used_weight = max(0.0, self._used_weight - w)
            cur = self._by_kind_window.get(kind, 0)
            if cur <= 1:
                self._by_kind_window.pop(kind, None)
            else:
                self._by_kind_window[kind] = cur - 1

        while len(self._events) > MAX_RADAR_EVENTS:
            _, _, w, kind, _ = self._events.popleft()
            self._used_weight = max(0.0, self._used_weight - w)
            cur = self._by_kind_window.get(kind, 0)
            if cur <= 1:
                self._by_kind_window.pop(kind, None)
            else:
                self._by_kind_window[kind] = cur - 1

        while self._http_429_events and self._http_429_events[0][0] < cutoff:
            self._http_429_events.popleft()

    def _get_session_locked(self, cid: str, repo: str, now_w: float) -> _SessionState:
        key = str(cid or "default").strip() or "default"
        sess = self._sessions.get(key)
        if sess is None:
            sess = _SessionState(
                cid=key,
                repo=repo,
                first_seen=now_w,
                last_seen=now_w,
                blackboard_cursor_seq=0,
            )
            self._sessions[key] = sess
        else:
            sess.last_seen = now_w
            if repo:
                sess.repo = repo
            self._sessions.move_to_end(key)
        while len(self._sessions) > MAX_SESSIONS:
            self._sessions.popitem(last=False)
        return sess

    def _posture_locked(self) -> tuple[str, float, int]:
        ratio = self._used_weight / float(max(1.0, self.cliff_budget))
        if ratio >= self.red_ratio:
            return "RED", ratio, 1
        if ratio >= self.amber_ratio:
            return "AMBER", ratio, 2
        return "GREEN", ratio, 3

    def _snapshot_metrics_locked(self, now_m: float, now_w: float) -> dict[str, Any]:
        self._prune_locked(now_m)
        posture, ratio, rec_workers = self._posture_locked()

        recent_cutoff = now_m - RECENT_RATE_WINDOW_SECONDS
        active_cutoff = now_w - ACTIVE_SESSION_WINDOW_SECONDS
        recent_weight = 0.0
        recent_calls = 0
        for ev_m, _, w, _, _ in reversed(self._events):
            if ev_m < recent_cutoff:
                break
            recent_weight += w
            recent_calls += 1

        burn_rate_per_hour = round(recent_weight * (3600.0 / RECENT_RATE_WINDOW_SECONDS), 2)
        remaining = max(0.0, self.cliff_budget - self._used_weight)
        eta_min: float | None = None
        if burn_rate_per_hour > 0.01:
            eta_min = round((remaining / burn_rate_per_hour) * 60.0, 1)

        active_sessions_5m = sum(1 for s in self._sessions.values() if s.last_seen >= active_cutoff)
        return {
            "posture": posture,
            "used_5h": round(self._used_weight, 2),
            "cliff_budget": round(self.cliff_budget, 2),
            "remaining_5h": round(remaining, 2),
            "pct_of_cliff": round(ratio * 100.0, 2),
            "calls_5h": len(self._events),
            "calls_15m": recent_calls,
            "weighted_15m": round(recent_weight, 2),
            "burn_rate_per_hour": burn_rate_per_hour,
            "eta_to_cliff_min": eta_min,
            "active_sessions_5m": active_sessions_5m,
            "recommended_max_workers": rec_workers,
            "allow_new_worker_spawn": posture != "RED" and active_sessions_5m < rec_workers,
            "by_kind_5h": dict(self._by_kind_window),
        }

    @staticmethod
    def apply_purity_throttle(
        radar_snapshot: dict[str, Any],
        *,
        degraded_accounts: int = 0,
        all_enabled_degraded: bool = False,
    ) -> dict[str, Any]:
        """Autonomic swarm reflex: cap parallel workers when Codex degradation is detected."""
        out = dict(radar_snapshot or {})
        deg = max(0, int(degraded_accounts or 0))
        if all_enabled_degraded:
            out["recommended_max_workers"] = 0
            out["allow_new_worker_spawn"] = False
            out["purity_throttle_reason"] = "all_codex_accounts_degraded_luna"
        elif deg > 0:
            cur_rec = int(out.get("recommended_max_workers") or 1)
            out["recommended_max_workers"] = min(cur_rec, 1)
            out["allow_new_worker_spawn"] = False
            out["purity_throttle_reason"] = f"codex_degraded_domino_shield({deg})"
        else:
            out["purity_throttle_reason"] = None
        return out

    def _maybe_flag_crystallize_locked(self, sess: _SessionState) -> bool:
        chars = sess.est_traj_chars
        if chars < self.traj_warn_chars:
            return False
        delta_since_last = chars - sess.last_crystallized_chars
        if sess.last_crystallized_chars == 0:
            sess.crystallize_pending = True
            sess.crystallize_reason = "critical_140k" if chars >= self.traj_crit_chars else "warn_80k"
            return True
        if chars >= self.traj_crit_chars and sess.last_crystallized_chars < self.traj_crit_chars:
            sess.crystallize_pending = True
            sess.crystallize_reason = "critical_140k"
            return True
        if delta_since_last >= 60_000:
            sess.crystallize_pending = True
            sess.crystallize_reason = "growth_60k"
            return True
        return False

    # --- Harness-Regression Seismograph & Endocrine Cortisol Coupling ---

    def _get_harness_bucket_locked(self, tag: str, now_w: float) -> _HarnessBucket:
        clean = str(tag or "unknown").strip()[:96] or "unknown"
        b = self._harness_buckets.get(clean)
        if b is None:
            b = _HarnessBucket(client_tag=clean, first_seen=now_w, last_seen=now_w)
            self._harness_buckets[clean] = b
        else:
            b.last_seen = now_w
            self._harness_buckets.move_to_end(clean)
        while len(self._harness_buckets) > MAX_HARNESS_BUCKETS:
            self._harness_buckets.popitem(last=False)
        return b

    def register_client_harness(
        self,
        client_tag: str,
        *,
        cid: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        """Register observable client@version tag (e.g. antigravity@2.37.0) for A/B efficiency tracking."""
        clean = str(client_tag or "").strip()[:96]
        if not clean:
            return {"ok": False, "error": "empty_client_tag"}
        now_w = self._clock()
        with self._lock:
            self._active_client_tag = clean
            b = self._get_harness_bucket_locked(clean, now_w)
            if cid:
                sess = self._get_session_locked(cid, "", now_w)
                sess.client_tag = clean
            return {
                "ok": True,
                "client_tag": b.client_tag,
                "session_id": session_id,
                "turns": b.turns,
                "buckets_tracked": len(self._harness_buckets),
            }

    def _evaluate_harness_regression_locked(self, tag: str) -> dict[str, Any] | None:
        cur = self._harness_buckets.get(tag)
        if cur is None or cur.turns < 3:
            return None
        cur_mean = cur.total_fanout / float(max(1, cur.turns))
        cur_serial_ratio = cur.serial_turns / float(max(1, cur.turns))
        fam = _client_family(tag)

        # Find highest-fanout baseline sibling in the same client family with >= 3 turns
        best_base: _HarnessBucket | None = None
        best_mean = 0.0
        for other_tag, ob in self._harness_buckets.items():
            if other_tag == tag or ob.turns < 3:
                continue
            if _client_family(other_tag) != fam:
                continue
            om = ob.total_fanout / float(max(1, ob.turns))
            if om > best_mean:
                best_mean = om
                best_base = ob

        drop_pct = 0.0
        if best_base is not None and best_mean > 0.0:
            drop_pct = round(((best_mean - cur_mean) / best_mean) * 100.0, 1)

        regressed = (
            (best_base is not None and drop_pct >= 35.0 and cur_serial_ratio >= 0.55)
            or (self._last_friston_surprise >= 0.65 and cur_serial_ratio >= 0.60 and cur_mean <= 1.35)
        )
        if not regressed:
            return None

        est_burn_mult = round(max(1.0, (best_mean / max(0.5, cur_mean)) if best_base else (1.0 + cur_serial_ratio)), 2)
        return {
            "client_tag": tag,
            "baseline_tag": best_base.client_tag if best_base is not None else "friston_prior",
            "baseline_mean_fanout": round(best_mean, 2) if best_base is not None else None,
            "current_mean_fanout": round(cur_mean, 2),
            "fanout_drop_pct": drop_pct,
            "serial_turn_ratio": round(cur_serial_ratio, 3),
            "friston_surprise": round(self._last_friston_surprise, 3),
            "est_burn_multiplier": est_burn_mult,
            "auto_activated": False,
            "requires_human_approval": True,
            "law6_stage": "shadow_advisory",
        }

    def _compute_cortisol_locked(self, sess: _SessionState | None, snap: dict[str, Any]) -> float:
        pct_ratio = min(1.0, float(snap.get("pct_of_cliff") or 0.0) / 100.0)
        traj_ratio = min(1.0, float(sess.est_traj_chars) / float(max(1, self.traj_crit_chars))) if sess is not None else 0.0
        serial_ratio = 0.0
        if sess is not None and sess.total_turn_tax > 0.0:
            serial_ratio = min(1.0, sess.serial_waste_tax / max(1.0, sess.total_turn_tax))
        streak_boost = min(0.35, float(sess.serial_streak) * 0.12) if (sess is not None and sess.serial_streak >= 2) else 0.0
        reg_boost = 0.20 if bool(self._harness_regressions) else 0.0
        raw = 0.40 * pct_ratio + 0.25 * traj_ratio + 0.25 * serial_ratio + streak_boost + reg_boost
        return round(max(0.0, min(1.0, raw)), 3)

    def _observe_friston_and_pulse_endocrine(
        self,
        *,
        friston_obs: dict[str, float] | None,
        cortisol_level: float,
        source_tag: str,
        now_m: float,
    ) -> dict[str, Any]:
        """Lazy-coupled CHIMERA-BIOS Friston surprise + Endocrine cortisol secretion (0 B boot RSS)."""
        out: dict[str, Any] = {"friston_surprise": self._last_friston_surprise, "endocrine_pulsed": False}
        if not self.enable_bios_coupling or os.environ.get("CHIMERA_QUOTA_BIOS_COUPLING", "1") == "0":
            return out

        if friston_obs:
            try:
                brain = self._friston_brain
                if brain is None:
                    from ..platform.bios.friston import ActiveInferenceBrain

                    brain = ActiveInferenceBrain()
                    self._friston_brain = brain
                res = brain.observe(friston_obs, context="harness_efficiency", learn=True)
                surp = float(res.get("surprise") or 0.0)
                with self._lock:
                    self._last_friston_surprise = surp
                out["friston_surprise"] = round(surp, 4)
            except Exception:
                pass

        if cortisol_level >= 0.45 and (now_m - self._last_endocrine_pulse_mono) >= 15.0:
            try:
                endo = self._endocrine_ref
                if endo is None:
                    from ..platform.bios.endocrine import EndocrineSystem

                    endo = EndocrineSystem(ephemeral=self.ephemeral_bios)
                    self._endocrine_ref = endo
                delta = round(min(0.35, max(0.08, cortisol_level * 0.35)), 3)
                endo.secrete("cortisol", delta, source=f"quota_shield:{source_tag[:32]}")
                with self._lock:
                    self._last_endocrine_pulse_mono = now_m
                    self._stats["endocrine_cortisol_pulses"] += 1
                out["endocrine_pulsed"] = True
                out["cortisol_delta"] = delta
            except Exception:
                pass
        return out

    def recommended_spill_cap_bytes(self, cid: str | None = None) -> int:
        """Dynamic Spill-Shield cap driven by 5h posture + Endocrine Cortisol."""
        now_m = self._mono()
        now_w = self._clock()
        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            sess = self._sessions.get(cid) if cid else None
            cort = self._compute_cortisol_locked(sess, snap)
            posture = snap["posture"]
            if posture == "RED" or cort >= 0.70:
                return RED_SPILL_CAP_BYTES
            if posture == "AMBER" or cort >= 0.45:
                return AMBER_SPILL_CAP_BYTES
            return BASE_SPILL_CAP_BYTES

    def harness_seismograph(self) -> dict[str, Any]:
        """Return client@version batching telemetry, Friston surprise, and Law-6 regression advisories."""
        now_m = self._mono()
        now_w = self._clock()
        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            buckets_out: list[dict[str, Any]] = []
            for b in self._harness_buckets.values():
                mean_f = round(b.total_fanout / float(max(1, b.turns)), 2) if b.turns else 0.0
                ser_r = round(b.serial_turns / float(max(1, b.turns)), 3) if b.turns else 0.0
                buckets_out.append({
                    "client_tag": b.client_tag,
                    "family": _client_family(b.client_tag),
                    "turns": b.turns,
                    "mean_fanout": mean_f,
                    "serial_turns": b.serial_turns,
                    "parallel_turns": b.parallel_turns,
                    "serial_turn_ratio": ser_r,
                    "redundant_reads": b.redundant_reads,
                    "total_turn_tax": round(b.total_turn_tax, 2),
                    "serial_waste_tax": round(b.serial_waste_tax, 2),
                })
            active_tag = self._active_client_tag or (buckets_out[-1]["client_tag"] if buckets_out else "unknown")
            live_reg = self._evaluate_harness_regression_locked(active_tag) if active_tag in self._harness_buckets else None
            cort = self._compute_cortisol_locked(None, snap)
            return {
                "ok": True,
                "active_client_tag": active_tag,
                "posture": snap["posture"],
                "cortisol_level": cort,
                "recommended_spill_cap_bytes": (
                    RED_SPILL_CAP_BYTES
                    if (snap["posture"] == "RED" or cort >= 0.70)
                    else (AMBER_SPILL_CAP_BYTES if (snap["posture"] == "AMBER" or cort >= 0.45) else BASE_SPILL_CAP_BYTES)
                ),
                "friston_surprise": round(self._last_friston_surprise, 4),
                "friston_loaded": self._friston_brain is not None,
                "endocrine_loaded": self._endocrine_ref is not None,
                "regression_detected": live_reg is not None or bool(self._harness_regressions),
                "active_regression": live_reg,
                "recent_regressions": list(self._harness_regressions)[-5:],
                "buckets": buckets_out,
                "law6_policy": {
                    "auto_activated": False,
                    "requires_human_approval": True,
                },
            }

    # --- Priority Foreground Quota Auctioneer (Multi-Worker Swarm Governance) ---

    def mark_foreground_interaction(self, cid: str, *, repo: str = "") -> None:
        """Record fresh interactive user prompt timestamp so Auctioneer prioritizes foreground session."""
        if not cid:
            return
        now_m = self._mono()
        now_w = self._clock()
        with self._lock:
            sess = self._get_session_locked(cid, repo, now_w)
            sess.last_user_prompt_mono = now_m

    def auction_quota(
        self,
        *,
        cid: str,
        role: str = "auto",
        requested_workers: int = 1,
        win_commit_pct: float = 0.0,
        foreground_window_s: float = 90.0,
    ) -> dict[str, Any]:
        """Allocate 5h quota priority between Foreground Interactive sessions and Background Swarm workers."""
        now_m = self._mono()
        now_w = self._clock()
        clean_role = str(role or "auto").strip().lower()
        commit_pct = max(0.0, min(100.0, float(win_commit_pct or 0.0)))
        req_w = max(1, int(requested_workers or 1))

        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            sess = self._sessions.get(cid) if cid else None
            posture = snap["posture"]
            pct = float(snap["pct_of_cliff"])
            active_s = int(snap["active_sessions_5m"])

            fg_cids = [
                s.cid
                for s in self._sessions.values()
                if s.last_user_prompt_mono > 0.0 and (now_m - s.last_user_prompt_mono) <= foreground_window_s
            ]
            if clean_role in ("foreground", "interactive"):
                eff_role = "foreground_interactive"
            elif clean_role in ("background", "worker", "swarm"):
                eff_role = "background_worker"
            elif sess is not None and sess.cid in fg_cids:
                eff_role = "foreground_interactive"
            else:
                eff_role = "background_worker"

            under_pressure = pct >= 50.0 or posture in ("AMBER", "RED") or commit_pct >= 72.0
            severe_pressure = posture == "RED" or pct >= 80.0 or commit_pct >= 78.0

            if eff_role == "foreground_interactive":
                allow = True
                priority = 1
                throttle_ms = 0
                route_hint = "foreground_reserved_lane"
                reason = (
                    f"Priority-1 foreground reservation active (5h={pct:.1f}%, commit={commit_pct:.1f}%, fg_sessions={len(fg_cids)})."
                )
            else:
                priority = 3
                if severe_pressure:
                    allow = False
                    throttle_ms = 5000
                    route_hint = "defer_or_offload_svhome_iron_cage"
                    reason = (
                        f"Background worker paused under severe pressure (posture={posture}, 5h={pct:.1f}%, commit={commit_pct:.1f}%) "
                        f"to protect foreground session(s): {fg_cids[:2]}."
                    )
                elif under_pressure and (fg_cids or active_s >= 3 or req_w > 1):
                    allow = False if (posture == "AMBER" and req_w > 1) else True
                    throttle_ms = 2500
                    route_hint = "pace_and_use_semantic_singleflight"
                    reason = (
                        f"Background worker paced (2500ms) while foreground active (5h={pct:.1f}%, commit={commit_pct:.1f}%)."
                    )
                else:
                    allow = True
                    throttle_ms = 0
                    route_hint = "normal_shared_lane"
                    reason = f"Shared quota healthy (5h={pct:.1f}%, active_sessions={active_s})."

            return {
                "ok": True,
                "cid": cid,
                "effective_role": eff_role,
                "priority": priority,
                "allow": allow,
                "throttle_ms": throttle_ms,
                "route_hint": route_hint,
                "reason": reason,
                "posture": posture,
                "pct_of_cliff": pct,
                "win_commit_pct": commit_pct,
                "active_foreground_cids": fg_cids[:4],
                "active_sessions_5m": active_s,
            }

    # --- Cryo State Export / Import (Zero-Downtime Hot-Graft Reload) ---

    def export_cryo_state(self) -> dict[str, Any]:
        """Serialize rolling 5h events, harness buckets, sessions & blackboard (<64 KB) for hot-reload."""
        now_m = self._mono()
        now_w = self._clock()
        with self._lock:
            self._prune_locked(now_m)
            events_out = [
                [round(wall_ts, 3), round(w, 3), kind, cid]
                for _, wall_ts, w, kind, cid in list(self._events)[-4000:]
            ]
            buckets_out = {
                tag: {
                    "first_seen": b.first_seen,
                    "last_seen": b.last_seen,
                    "turns": b.turns,
                    "total_fanout": b.total_fanout,
                    "serial_turns": b.serial_turns,
                    "parallel_turns": b.parallel_turns,
                    "redundant_reads": b.redundant_reads,
                    "total_turn_tax": b.total_turn_tax,
                    "serial_waste_tax": b.serial_waste_tax,
                }
                for tag, b in self._harness_buckets.items()
            }
            sessions_out = {
                cid: {
                    "repo": s.repo,
                    "client_tag": s.client_tag,
                    "first_seen": s.first_seen,
                    "last_seen": s.last_seen,
                    "invocations": s.invocations,
                    "tool_calls": s.tool_calls,
                    "est_traj_chars": s.est_traj_chars,
                    "serial_streak": s.serial_streak,
                    "max_serial_streak": s.max_serial_streak,
                    "serial_turns_total": s.serial_turns_total,
                    "parallel_turns_total": s.parallel_turns_total,
                    "total_turn_tax": s.total_turn_tax,
                    "serial_waste_tax": s.serial_waste_tax,
                    "blackboard_cursor_seq": s.blackboard_cursor_seq,
                }
                for cid, s in list(self._sessions.items())[-64:]
            }
            return {
                "schema": "chimera_quota_cryo_v1",
                "exported_at": round(now_w, 3),
                "active_client_tag": self._active_client_tag,
                "events": events_out,
                "harness_buckets": buckets_out,
                "sessions": sessions_out,
                "blackboard_seq": self._blackboard_seq,
                "blackboard": list(self._blackboard.values())[-64:],
                "stats": dict(self._stats),
            }

    def import_cryo_state(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Re-hydrate rolling 5h window, harness buckets, sessions & blackboard after hot-reload."""
        if not isinstance(snapshot, dict) or snapshot.get("schema") != "chimera_quota_cryo_v1":
            return {"ok": False, "error": "invalid_cryo_schema"}
        now_m = self._mono()
        now_w = self._clock()
        restored_events = 0
        restored_buckets = 0
        restored_sessions = 0
        with self._lock:
            for item in snapshot.get("events") or []:
                if not isinstance(item, list) or len(item) != 4:
                    continue
                wall_ts, w, kind, cid = float(item[0]), float(item[1]), str(item[2]), str(item[3])
                age_s = max(0.0, now_w - wall_ts)
                if age_s >= self.window_s:
                    continue
                ev_m = now_m - age_s
                self._events.append((ev_m, wall_ts, w, kind, cid))
                self._used_weight += w
                self._by_kind_window[kind] = self._by_kind_window.get(kind, 0) + 1
                restored_events += 1
            for tag, bdata in (snapshot.get("harness_buckets") or {}).items():
                if not isinstance(bdata, dict):
                    continue
                b = self._get_harness_bucket_locked(tag, now_w)
                b.first_seen = float(bdata.get("first_seen") or now_w)
                b.last_seen = float(bdata.get("last_seen") or now_w)
                b.turns = int(bdata.get("turns") or 0)
                b.total_fanout = int(bdata.get("total_fanout") or 0)
                b.serial_turns = int(bdata.get("serial_turns") or 0)
                b.parallel_turns = int(bdata.get("parallel_turns") or 0)
                b.redundant_reads = int(bdata.get("redundant_reads") or 0)
                b.total_turn_tax = float(bdata.get("total_turn_tax") or 0.0)
                b.serial_waste_tax = float(bdata.get("serial_waste_tax") or 0.0)
                restored_buckets += 1
            for cid, sdata in (snapshot.get("sessions") or {}).items():
                if not isinstance(sdata, dict):
                    continue
                s = self._get_session_locked(cid, str(sdata.get("repo") or ""), float(sdata.get("last_seen") or now_w))
                s.client_tag = str(sdata.get("client_tag") or "")
                s.first_seen = float(sdata.get("first_seen") or now_w)
                s.invocations = int(sdata.get("invocations") or 0)
                s.tool_calls = int(sdata.get("tool_calls") or 0)
                s.est_traj_chars = int(sdata.get("est_traj_chars") or 0)
                s.serial_streak = int(sdata.get("serial_streak") or 0)
                s.max_serial_streak = int(sdata.get("max_serial_streak") or 0)
                s.serial_turns_total = int(sdata.get("serial_turns_total") or 0)
                s.parallel_turns_total = int(sdata.get("parallel_turns_total") or 0)
                s.total_turn_tax = float(sdata.get("total_turn_tax") or 0.0)
                s.serial_waste_tax = float(sdata.get("serial_waste_tax") or 0.0)
                s.blackboard_cursor_seq = int(sdata.get("blackboard_cursor_seq") or 0)
                restored_sessions += 1
            if snapshot.get("active_client_tag"):
                self._active_client_tag = str(snapshot["active_client_tag"])
            bb_list = snapshot.get("blackboard")
            if isinstance(bb_list, list) and bb_list:
                for entry in bb_list:
                    if isinstance(entry, dict) and entry.get("entry_id"):
                        self._blackboard[str(entry["entry_id"])] = dict(entry)
                self._blackboard_seq = max(self._blackboard_seq, int(snapshot.get("blackboard_seq") or 0))
            self._prune_locked(now_m)
        return {
            "ok": True,
            "restored_events": restored_events,
            "restored_buckets": restored_buckets,
            "restored_sessions": restored_sessions,
            "used_5h": round(self._used_weight, 2),
        }

    # --- Public Lifecycle Recording Hooks ---

    def record_oauth_airgap_block(self, rule: str) -> None:
        rkey = str(rule or "unknown")
        with self._lock:
            self._stats["oauth_airgap_blocks"] += 1
            self._oauth_block_by_rule[rkey] = self._oauth_block_by_rule.get(rkey, 0) + 1

    def record_http_429(self, domain: str, *, retry_after_s: float = 0.0) -> dict[str, Any]:
        """Record an observed HTTP 429 rate-limit event and add protective braking weight."""
        now_m = self._mono()
        now_w = self._clock()
        dom = str(domain or "unknown").strip().lower() or "unknown"
        ra_val = max(0.0, float(retry_after_s or 0.0))
        penalty_w = 15.0
        with self._lock:
            self._prune_locked(now_m)
            self._http_429_events.append((now_m, now_w, dom, ra_val))
            self._events.append((now_m, now_w, penalty_w, "http_429_penalty", "egress"))
            self._used_weight += penalty_w
            self._by_kind_window["http_429_penalty"] = self._by_kind_window.get("http_429_penalty", 0) + 1
            self._stats["http_429_recorded"] += 1
            posture, ratio, _ = self._posture_locked()
            cnt_5h = len(self._http_429_events)
        return {
            "ok": True,
            "domain": dom,
            "http_429_last_5h": cnt_5h,
            "posture": posture,
            "pct_of_cliff": round(ratio * 100.0, 2),
        }

    def record_pre_tool_use(
        self,
        *,
        cid: str,
        repo: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        touched_files: list[str] | None = None,
        file_sha256: str = "",
        client_tag: str = "",
    ) -> dict[str, Any]:
        """Record a pre-tool-use event in O(1), classify shell chains, detect redundant reads, and evaluate 5h posture."""
        now_m = self._mono()
        now_w = self._clock()
        kind, weight, detail = classify_tool_weight(tool_name, args)
        args_chars = _estimate_payload_chars(args, cap=12_000)

        # Compute fast SHA-256 fingerprint for single read_file calls to catch unchanged re-reads
        read_sha = str(file_sha256 or "").strip()
        primary_rel = (touched_files[0] if touched_files else "")
        if not read_sha and kind == "read_clean" and repo and primary_rel:
            try:
                cand_p = Path(repo) / primary_rel
                if cand_p.is_file() and cand_p.stat().st_size <= 256 * 1024:
                    read_sha = _short_sha256_file(cand_p)
            except OSError:
                read_sha = ""

        tlow = str(tool_name or "").strip().lower()
        inner_mcp = ""
        if tlow in ("call_mcp_tool", "mcp_tool", "use_mcp_tool") and isinstance(args, dict):
            inner_mcp = str(args.get("ToolName") or args.get("tool_name") or args.get("name") or "").strip().lower()
        effective_tool = inner_mcp or tlow

        with self._lock:
            self._prune_locked(now_m)
            prev_posture, _, _ = self._posture_locked()

            self._events.append((now_m, now_w, weight, kind, str(cid or "default")))
            self._used_weight += weight
            self._by_kind_window[kind] = self._by_kind_window.get(kind, 0) + 1
            self._stats["total_pre_tool_events"] += 1

            sess = self._get_session_locked(cid, repo, now_w)
            if client_tag:
                sess.client_tag = str(client_tag).strip()[:96]
                self._active_client_tag = sess.client_tag
                self._get_harness_bucket_locked(sess.client_tag, now_w)
            sess.tool_calls += 1
            sess.weighted_pressure += weight
            sess.est_traj_chars += 160 + args_chars
            # Per-turn fanout accumulator (closed on record_post_invocation)
            sess.current_turn_tools += 1
            if len(sess.current_turn_kinds) < 16:
                sess.current_turn_kinds.append(kind)
            if len(sess.current_turn_tool_names) < 16:
                sess.current_turn_tool_names.append(effective_tool)

            if kind == "shell_chained":
                sess.shell_calls += 1
                sess.shell_chained_calls += 1
                self._stats["chained_shells_detected"] += 1
            elif kind == "shell_readonly_clean":
                sess.shell_calls += 1
                sess.shell_readonly_clean_calls += 1
            elif kind == "shell_write":
                sess.shell_calls += 1
            elif kind in ("mcp_call", "mcp_read_batch"):
                sess.mcp_calls += 1
            elif kind == "edit_tool":
                sess.edit_calls += 1
            elif kind == "read_clean":
                sess.read_clean_calls += 1

            # Invalidate read fingerprints for any edited paths
            is_edit_op = kind == "edit_tool" or effective_tool in ("chimera_atomic_patch",)
            for rel in touched_files or []:
                if rel:
                    sess.touched_files[rel] = now_w
                    sess.touched_files.move_to_end(rel)
                    while len(sess.touched_files) > MAX_TOUCHED_FILES_PER_SESSION:
                        sess.touched_files.popitem(last=False)
                    if len(sess.current_turn_paths) < 16 and rel not in sess.current_turn_paths:
                        sess.current_turn_paths.append(rel)
                    if is_edit_op:
                        prefix = f"{rel}:"
                        for k_fp in [k for k in sess.read_fingerprints if k.startswith(prefix)]:
                            sess.read_fingerprints.pop(k_fp, None)

            redundant_read = False
            if kind == "read_clean" and primary_rel and read_sha:
                rkey = _extract_read_range_key(primary_rel, args)
                prev_sha = sess.read_fingerprints.get(rkey)
                if prev_sha and prev_sha == read_sha:
                    redundant_read = True
                    sess.redundant_read_count += 1
                    self._stats["redundant_reads_detected"] += 1
                    b_tag = sess.client_tag or self._active_client_tag
                    if b_tag and b_tag in self._harness_buckets:
                        self._harness_buckets[b_tag].redundant_reads += 1
                    if (
                        sess.redundant_read_count >= 2
                        and not sess.pending_serial_nudge
                        and (now_m - sess.last_serial_nudge_mono) >= self.serial_nudge_cooldown_s
                    ):
                        sess.pending_serial_nudge = (
                            f"Redundant re-read detected ({sess.redundant_read_count}x unchanged SHA-256 on {primary_rel}). "
                            f"Reuse already-read lines or batch new probes into ONE chimera_xray_batch; never chain && in PS 5.1."
                        )[:280]
                else:
                    sess.read_fingerprints[rkey] = read_sha
                    sess.read_fingerprints.move_to_end(rkey)
                    while len(sess.read_fingerprints) > MAX_READ_FINGERPRINTS_PER_SESSION:
                        sess.read_fingerprints.popitem(last=False)

            posture, ratio, rec_workers = self._posture_locked()
            if posture != prev_posture:
                if posture == "AMBER":
                    self._stats["amber_transitions"] += 1
                elif posture == "RED":
                    self._stats["red_transitions"] += 1

            should_nudge = False
            chain_advisory = ""
            if kind == "shell_chained":
                ops_txt = ",".join(detail.get("operators") or [])
                repl = str(detail.get("recommended_replacement") or "")
                chain_advisory = (
                    f"Chained shell ({ops_txt}) increases 5h pre-check pressure (2x weight). {repl}"
                ).strip()
                if (posture in ("AMBER", "RED") or sess.shell_chained_calls >= 2) and (
                    (now_m - sess.last_chain_nudge_mono) >= self.chain_nudge_cooldown_s
                ):
                    sess.pending_chain_nudge = chain_advisory[:240]
                    should_nudge = True

            self._maybe_flag_crystallize_locked(sess)

            return {
                "kind": kind,
                "weight": weight,
                "posture": posture,
                "pct_of_cliff": round(ratio * 100.0, 2),
                "used_5h": round(self._used_weight, 2),
                "cliff_budget": round(self.cliff_budget, 2),
                "recommended_max_workers": rec_workers,
                "est_traj_chars": sess.est_traj_chars,
                "chain_breaker": detail if kind == "shell_chained" else None,
                "chain_advisory": chain_advisory,
                "should_nudge": should_nudge,
                "redundant_read": redundant_read,
                "current_turn_tools": sess.current_turn_tools,
                "serial_streak": sess.serial_streak,
            }

    def record_post_tool_use(
        self,
        *,
        cid: str,
        repo: str,
        tool_name: str,
        output_chars: int = 0,
        error: str = "",
        ok: bool = True,
        touched_files: list[str] | None = None,
    ) -> dict[str, Any]:
        """Accumulate trajectory size & error breadcrumbs after a tool completes."""
        now_w = self._clock()
        bounded_out = max(0, min(int(output_chars or 0), 40_000))
        err_clean = str(error or "").strip()
        tlow = str(tool_name or "").strip().lower()

        with self._lock:
            self._stats["total_post_tool_events"] += 1
            sess = self._get_session_locked(cid, repo, now_w)
            sess.est_traj_chars += bounded_out + min(len(err_clean), 4000)
            if not ok:
                sess.current_turn_had_error = True
                if err_clean:
                    sess.recent_errors.append(f"{tool_name}: {err_clean[:140]}")
            for rel in touched_files or []:
                if rel:
                    sess.touched_files[rel] = now_w
                    sess.touched_files.move_to_end(rel)
                    while len(sess.touched_files) > MAX_TOUCHED_FILES_PER_SESSION:
                        sess.touched_files.popitem(last=False)
                    if tlow in _EDIT_TOOLS or tlow == "chimera_atomic_patch":
                        prefix = f"{rel}:"
                        for k_fp in [k for k in sess.read_fingerprints if k.startswith(prefix)]:
                            sess.read_fingerprints.pop(k_fp, None)
            flagged = self._maybe_flag_crystallize_locked(sess)
            return {
                "est_traj_chars": sess.est_traj_chars,
                "crystallize_pending": sess.crystallize_pending,
                "flagged_now": flagged,
            }

    def record_post_invocation(
        self,
        *,
        cid: str,
        repo: str = "",
        trajectory_chars: int | None = None,
        prompt_chars: int | None = None,
        invocation_num: int | None = None,
        termination_reason: str = "",
        client_tag: str = "",
    ) -> dict[str, Any]:
        """Close an LLM invocation, score Quadratic Turn-Tax, detect Serial-Drift, and update Harness Seismograph."""
        now_m = self._mono()
        now_w = self._clock()
        friston_obs: dict[str, float] | None = None
        cortisol_level = 0.0
        effective_tag = ""
        tax_info: dict[str, Any] = {}
        regression_hit: dict[str, Any] | None = None
        serial_nudge_armed = False

        with self._lock:
            self._stats["total_post_invocations"] += 1
            sess = self._get_session_locked(cid, repo, now_w)
            sess.invocations += 1
            if client_tag:
                sess.client_tag = str(client_tag).strip()[:96]
                self._active_client_tag = sess.client_tag
            if trajectory_chars is not None and int(trajectory_chars) > 0:
                sess.est_traj_chars = max(sess.est_traj_chars, int(trajectory_chars))
            elif prompt_chars is not None and int(prompt_chars) > 0:
                sess.est_traj_chars = max(sess.est_traj_chars, int(prompt_chars))
            else:
                sess.est_traj_chars += 1800

            fanout = int(sess.current_turn_tools)
            turn_kinds = list(sess.current_turn_kinds)
            turn_tools = list(sess.current_turn_tool_names)
            had_error = bool(sess.current_turn_had_error)
            sess.current_turn_tools = 0
            sess.current_turn_kinds.clear()
            sess.current_turn_tool_names.clear()
            sess.current_turn_paths.clear()
            sess.current_turn_had_error = False

            effective_tag = sess.client_tag or self._active_client_tag or "unknown"
            is_macro_single = fanout == 1 and bool(turn_tools) and turn_tools[0] in _MACRO_BATCH_OR_CONTROL_TOOLS
            is_serial_drift = fanout == 1 and not had_error and not is_macro_single

            if fanout > 0:
                tax_info = compute_quadratic_turn_tax(
                    sess.est_traj_chars,
                    fanout=fanout,
                    is_serial_drift=is_serial_drift,
                )
                sess.total_turn_tax = round(sess.total_turn_tax + tax_info["turn_tax"], 3)
                sess.serial_waste_tax = round(sess.serial_waste_tax + tax_info["serial_waste"], 3)
                self._stats["quadratic_turn_tax_total"] = round(
                    float(self._stats["quadratic_turn_tax_total"]) + tax_info["turn_tax"], 3
                )
                self._stats["serial_waste_tax_total"] = round(
                    float(self._stats["serial_waste_tax_total"]) + tax_info["serial_waste"], 3
                )

                if is_serial_drift:
                    sess.serial_streak += 1
                    sess.serial_turns_total += 1
                    if sess.serial_streak > sess.max_serial_streak:
                        sess.max_serial_streak = sess.serial_streak
                    self._stats["serial_turns_detected"] += 1
                    # Apply proportional quadratic turn-tax pressure surcharge ONLY on deep sustained serial drift
                    if sess.serial_streak >= 2 and sess.est_traj_chars >= 16_000:
                        surcharge = min(6.0, round(max(0.25, tax_info["serial_waste"] * 0.5), 2))
                        self._events.append((now_m, now_w, surcharge, "quadratic_serial_tax", sess.cid))
                        self._used_weight += surcharge
                        self._by_kind_window["quadratic_serial_tax"] = (
                            self._by_kind_window.get("quadratic_serial_tax", 0) + 1
                        )
                elif fanout >= 2 or is_macro_single:
                    sess.serial_streak = 0
                    sess.parallel_turns_total += 1
                    self._stats["parallel_turns_detected"] += 1
                else:
                    sess.serial_streak = 0

                sess.recent_turn_fanouts.append({
                    "inv": sess.invocations,
                    "fanout": fanout,
                    "kinds": turn_kinds[:4],
                    "tools": turn_tools[:4],
                    "had_error": had_error,
                    "is_serial_drift": is_serial_drift,
                    "est_traj_chars": sess.est_traj_chars,
                    "turn_tax": tax_info["turn_tax"],
                    "client_tag": effective_tag,
                })

                # Update client@version Harness Seismograph bucket
                bucket = self._get_harness_bucket_locked(effective_tag, now_w)
                bucket.turns += 1
                bucket.total_fanout += fanout
                bucket.recent_fanouts.append(fanout)
                bucket.total_turn_tax = round(bucket.total_turn_tax + tax_info["turn_tax"], 3)
                bucket.serial_waste_tax = round(bucket.serial_waste_tax + tax_info["serial_waste"], 3)
                if is_serial_drift:
                    bucket.serial_turns += 1
                elif fanout >= 2 or is_macro_single:
                    bucket.parallel_turns += 1

                if bucket.turns >= 2:
                    friston_obs = {
                        "mean_fanout": round(bucket.total_fanout / float(bucket.turns), 3),
                        "serial_ratio": round(bucket.serial_turns / float(bucket.turns), 3),
                        "turn_tax": float(tax_info["turn_tax"]),
                    }
                regression_hit = self._evaluate_harness_regression_locked(effective_tag)
                if regression_hit is not None:
                    # Deduplicate identical consecutive regression entries
                    if not self._harness_regressions or self._harness_regressions[-1].get("client_tag") != effective_tag:
                        self._harness_regressions.append({**regression_hit, "ts": round(now_w, 3)})
                        self._stats["harness_regressions_detected"] += 1

                # Dynamic Serial-Drift Nociceptive Reflex (0 tokens when model is already batching!)
                eff_trigger = max(2, self.serial_streak_trigger - (1 if regression_hit is not None else 0))
                if (
                    sess.serial_streak >= eff_trigger
                    and (now_m - sess.last_serial_nudge_mono) >= self.serial_nudge_cooldown_s
                ):
                    traj_k = max(1, sess.est_traj_chars // 1000)
                    sess.pending_serial_nudge = (
                        f"Last {sess.serial_streak} turns were 1-tool serial calls "
                        f"(~{traj_k}K chars replayed/turn, turn_tax={tax_info['turn_tax']:.1f}). "
                        f"Batch independent reads/searches into ONE chimera_xray_batch (or parallel read_file), "
                        f"multi-file edits into ONE chimera_atomic_patch, or read+edit+verify into "
                        f"chimera_hive_cortex(action='turn_transaction'). Never chain && in PS 5.1."
                    )[:340]
                    serial_nudge_armed = True

            snap = self._snapshot_metrics_locked(now_m, now_w)
            cortisol_level = self._compute_cortisol_locked(sess, snap)
            sess.last_cortisol_level = cortisol_level
            flagged = self._maybe_flag_crystallize_locked(sess)

        bios_res = self._observe_friston_and_pulse_endocrine(
            friston_obs=friston_obs,
            cortisol_level=cortisol_level,
            source_tag=effective_tag,
            now_m=now_m,
        )
        return {
            "cid": sess.cid,
            "invocations": sess.invocations,
            "est_traj_chars": sess.est_traj_chars,
            "crystallize_pending": sess.crystallize_pending,
            "flagged_now": flagged,
            "termination_reason": termination_reason,
            "fanout": fanout,
            "is_serial_drift": is_serial_drift,
            "serial_streak": sess.serial_streak,
            "serial_nudge_armed": serial_nudge_armed,
            "turn_tax": tax_info,
            "cortisol_level": cortisol_level,
            "regression_detected": regression_hit is not None,
            "bios": bios_res,
        }

    def record_turn_transaction(self, *, ops_collapsed: int) -> dict[str, Any]:
        """Return the five wire fields without sorting sessions or copying history."""
        with self._lock:
            self._stats["turn_transactions"] += 1
            self._stats["turn_ops_collapsed"] += max(1, int(ops_collapsed))
            self._prune_locked(self._mono())
            posture, ratio, workers = self._posture_locked()
            return {
                "posture": posture,
                "used_5h": round(self._used_weight, 2),
                "cliff_budget": round(self.cliff_budget, 2),
                "pct_of_cliff": round(ratio * 100.0, 2),
                "recommended_max_workers": workers,
            }

    # --- 3-Way Stigmergic Blackboard (Zero-OAuth Cross-Agent & Cross-Host Memory) ---

    def _persist_blackboard_snapshot(self, entries: list[dict[str, Any]]) -> str:
        snap_path = self._blackboard_snapshot_path
        if snap_path is None:
            snap_path = Path.home() / ".chimera" / "trinity_blackboard.json"
        try:
            snap_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_p = snap_path.with_suffix(".json.tmp")
            payload = {
                "schema": "chimera.stigmergic_blackboard.v1",
                "node": self.node_name,
                "updated_at": round(self._clock(), 3),
                "count": len(entries),
                "entries": entries[-32:],
            }
            tmp_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_p, snap_path)
            return str(snap_path)
        except OSError:
            return ""

    def blackboard_post(
        self,
        *,
        repo: str,
        topic: str,
        summary: str,
        author_agent: str = "agent",
        origin_node: str = "",
        files: list[str] | None = None,
        file_hashes: dict[str, str] | None = None,
        verify_verdict: str = "",
        cortex: Any = None,
        peer_url: str = "",
        replicate: bool = False,
        persist_snapshot: bool = False,
    ) -> dict[str, Any]:
        """Post a verified Stigmergic Blackboard entry (0 OAuth tokens, idempotent content hash)."""
        clean_summary = _scrub_sensitive(str(summary or "").strip())[:1800]
        if not clean_summary:
            return {"ok": False, "error": "`summary` is required for blackboard_post"}
        clean_topic = _scrub_sensitive(str(topic or "handoff").strip())[:120] or "handoff"
        clean_author = _scrub_sensitive(str(author_agent or "agent").strip())[:80] or "agent"
        nrepo = _norm_repo_path(repo)
        node = str(origin_node or self.node_name).strip() or "local"
        clean_files = [str(f).strip().replace("\\", "/") for f in (files or []) if str(f).strip()][:12]

        computed_hashes: dict[str, str] = dict(file_hashes or {})
        if nrepo and clean_files and not computed_hashes:
            rp = Path(nrepo)
            if rp.is_dir():
                for rel in clean_files[:8]:
                    sha = _short_sha256_file(rp / rel)
                    if sha:
                        computed_hashes[rel] = sha

        entry_id = hashlib.sha256(
            f"{nrepo}|{clean_topic}|{clean_author}|{clean_summary}".encode("utf-8")
        ).hexdigest()[:16]
        now_w = round(self._clock(), 3)

        with self._lock:
            existing = self._blackboard.get(entry_id)
            if existing is not None:
                return {"ok": True, "deduplicated": True, "entry": dict(existing)}
            self._blackboard_seq += 1
            entry = {
                "entry_id": entry_id,
                "seq": self._blackboard_seq,
                "repo": nrepo,
                "topic": clean_topic,
                "author_agent": clean_author,
                "origin_node": node,
                "summary": clean_summary,
                "files": clean_files,
                "file_hashes": computed_hashes,
                "verify_verdict": str(verify_verdict or "").strip()[:120],
                "created_at": now_w,
            }
            self._blackboard[entry_id] = entry
            self._blackboard.move_to_end(entry_id)
            while len(self._blackboard) > MAX_BLACKBOARD_ENTRIES:
                self._blackboard.popitem(last=False)
            self._stats["blackboard_posts"] += 1
            all_entries = list(self._blackboard.values())

        if cortex is not None and nrepo:
            try:
                anchor = clean_files[0] if clean_files else "__blackboard__"
                asha = computed_hashes.get(anchor) or entry_id
                cortex.put_symbol_capsule(
                    nrepo,
                    anchor,
                    asha,
                    f"blackboard:{clean_topic[:40]}",
                    f"[{clean_author}@{node}] {clean_summary}"[:1200],
                    [f"entry_id:{entry_id}", f"author:{clean_author}", f"node:{node}"],
                )
            except Exception:
                pass

        snap_file = self._persist_blackboard_snapshot(all_entries) if persist_snapshot else ""
        sync_res = None
        if replicate and peer_url:
            sync_res = self.blackboard_sync(peer_url=peer_url, repo=nrepo, timeout_s=2.5)

        return {
            "ok": True,
            "deduplicated": False,
            "entry": entry,
            "snapshot_path": snap_file,
            "replicated": sync_res,
        }

    def blackboard_read(
        self,
        *,
        repo: str = "",
        topic: str = "",
        exclude_agent: str = "",
        since_seq: int = 0,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Read Stigmergic Blackboard entries filtered by repo/topic/agent."""
        nrepo = _norm_repo_path(repo)
        topic_q = str(topic or "").strip().lower()
        excl = str(exclude_agent or "").strip().lower()
        cap = max(1, min(64, int(limit or 12)))

        with self._lock:
            head_seq = self._blackboard_seq
            matched: list[dict[str, Any]] = []
            for e in reversed(self._blackboard.values()):
                if int(e.get("seq") or 0) <= int(since_seq or 0):
                    continue
                if nrepo and e.get("repo") and _norm_repo_path(e["repo"]).lower() != nrepo.lower():
                    continue
                if topic_q and topic_q not in str(e.get("topic") or "").lower():
                    continue
                if excl and str(e.get("author_agent") or "").lower() == excl:
                    continue
                matched.append(dict(e))
                if len(matched) >= cap:
                    break
        matched.reverse()
        return {
            "ok": True,
            "node": self.node_name,
            "head_seq": head_seq,
            "count": len(matched),
            "entries": matched,
        }

    def merge_blackboard_entries(
        self,
        entries: list[dict[str, Any]],
        *,
        persist_snapshot: bool = False,
    ) -> dict[str, Any]:
        """Idempotently merge peer Blackboard entries by content-addressed `entry_id`."""
        added = 0
        skipped = 0
        with self._lock:
            for raw in entries or []:
                if not isinstance(raw, dict):
                    continue
                summary = _scrub_sensitive(str(raw.get("summary") or "").strip())[:1800]
                if not summary:
                    continue
                nrepo = _norm_repo_path(str(raw.get("repo") or ""))
                topic = _scrub_sensitive(str(raw.get("topic") or "handoff").strip())[:120] or "handoff"
                author = _scrub_sensitive(str(raw.get("author_agent") or "peer").strip())[:80] or "peer"
                eid = str(raw.get("entry_id") or "").strip() or hashlib.sha256(
                    f"{nrepo}|{topic}|{author}|{summary}".encode("utf-8")
                ).hexdigest()[:16]
                if eid in self._blackboard:
                    skipped += 1
                    continue
                self._blackboard_seq += 1
                self._blackboard[eid] = {
                    "entry_id": eid,
                    "seq": self._blackboard_seq,
                    "repo": nrepo,
                    "topic": topic,
                    "author_agent": author,
                    "origin_node": str(raw.get("origin_node") or "peer")[:64],
                    "summary": summary,
                    "files": [str(f).strip().replace("\\", "/") for f in (raw.get("files") or []) if str(f).strip()][:12],
                    "file_hashes": dict(raw.get("file_hashes") or {}),
                    "verify_verdict": str(raw.get("verify_verdict") or "")[:120],
                    "created_at": float(raw.get("created_at") or round(self._clock(), 3)),
                }
                self._blackboard.move_to_end(eid)
                while len(self._blackboard) > MAX_BLACKBOARD_ENTRIES:
                    self._blackboard.popitem(last=False)
                added += 1
            all_entries = list(self._blackboard.values())
            head_seq = self._blackboard_seq

        snap_file = self._persist_blackboard_snapshot(all_entries) if persist_snapshot else ""
        return {
            "ok": True,
            "node": self.node_name,
            "added": added,
            "skipped": skipped,
            "total_entries": len(all_entries),
            "head_seq": head_seq,
            "snapshot_path": snap_file,
        }

    def blackboard_sync(
        self,
        *,
        peer_url: str,
        repo: str = "",
        timeout_s: float = 3.0,
        persist_snapshot: bool = True,
    ) -> dict[str, Any]:
        """1-RTT authenticated bidirectional Blackboard delta-sync with a peer Chimera node."""
        base = str(peer_url or "").strip().rstrip("/")
        if not base:
            return {"ok": False, "error": "`peer_url` is required for blackboard_sync"}

        local_entries = self.blackboard_read(repo=repo, limit=64)["entries"]
        target_url = f"{base}/v1/omega/blackboard/sync"
        body_bytes = json.dumps(
            {"origin_node": self.node_name, "repo": _norm_repo_path(repo), "entries": local_entries},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            target_url,
            data=body_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            from ..platform.peer_guard import authenticate_peer_request

            parsed = urllib.parse.urlsplit(base)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            authenticate_peer_request(req, origin)
        except Exception:
            pass

        t0 = time.perf_counter()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=max(0.5, float(timeout_s))) as resp:
                peer_resp = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            err_b = exc.read().decode("utf-8", errors="replace")[:240]
            return {"ok": False, "peer_url": target_url, "http_status": exc.code, "error": err_b}
        except Exception as exc:
            return {"ok": False, "peer_url": target_url, "error": str(exc)}

        peer_entries = peer_resp.get("entries") if isinstance(peer_resp, dict) else []
        merged = self.merge_blackboard_entries(
            peer_entries if isinstance(peer_entries, list) else [],
            persist_snapshot=persist_snapshot,
        )
        with self._lock:
            self._stats["blackboard_syncs"] += 1
        return {
            "ok": True,
            "node": self.node_name,
            "peer_url": base,
            "peer_node": peer_resp.get("node") if isinstance(peer_resp, dict) else "peer",
            "pushed_count": len(local_entries),
            "peer_accepted": peer_resp.get("added", 0) if isinstance(peer_resp, dict) else 0,
            "pulled_added": merged["added"],
            "total_entries": merged["total_entries"],
            "snapshot_path": merged["snapshot_path"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # --- OAuth Sovereignty Audit ---

    def oauth_sovereignty_audit(
        self,
        *,
        codex_dir: Path | None = None,
        detected_country: str = "",
        local_utc_offset_hours: float | None = None,
    ) -> dict[str, Any]:
        """Read-only verification of OAuth Air-Gap + 5-Layer Legitimate Trust-Hygiene Shield."""
        now_m = self._mono()
        now_w = self._clock()
        diode_on = os.environ.get("CHIMERA_OAUTH_DIODE", "1") != "0"
        cdir = Path(codex_dir) if codex_dir is not None else (Path.home() / ".codex")
        hooks_file = cdir / "hooks.json"
        codex_hook_wired = False
        if hooks_file.is_file():
            try:
                raw_h = hooks_file.read_text(encoding="utf-8", errors="replace")
                codex_hook_wired = "codex_pre_tool_use" in raw_h and "chimera-hook" in raw_h
            except OSError:
                codex_hook_wired = False

        api_key_present = bool(
            os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
        )
        net_tz = check_network_timezone_alignment(
            local_utc_offset_hours=local_utc_offset_hours,
            detected_country=detected_country,
        )

        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            blocks = int(self._stats.get("oauth_airgap_blocks", 0))
            by_rule = dict(self._oauth_block_by_rule)
            bb_count = len(self._blackboard)
            cnt_429 = len(self._http_429_events)
            recent_429 = [
                {"domain": d, "retry_after_s": ra, "age_s": round(max(0.0, now_w - wt), 1)}
                for _, wt, d, ra in list(self._http_429_events)[-5:]
            ]

        active_s = snap["active_sessions_5m"]
        rec_max = snap["recommended_max_workers"]
        within_cap = active_s <= rec_max

        score = 100
        if not diode_on:
            score -= 40
        if not net_tz["aligned"]:
            score -= 25
        if cnt_429 > 0:
            score -= min(25, cnt_429 * 10)
        if not within_cap:
            score -= 10
        score = max(0, score)

        verdict = "SOVEREIGN_AIRGAP_OK" if diode_on else "WARNING_DIODE_DISABLED"
        return {
            "ok": diode_on,
            "verdict": verdict,
            "node": self.node_name,
            "oauth_diode_enabled": diode_on,
            "codex_pre_tool_hook_wired": codex_hook_wired,
            "cla_worker_mode": "official_gemini_api_key_or_local_factsheet",
            "consumer_oauth_arbitrage_removed": True,
            "official_gemini_api_key_configured": api_key_present,
            "reverse_oauth_blocks_total": blocks,
            "reverse_oauth_blocks_by_rule": by_rule,
            "blackboard_entries_active": bb_count,
            "trust_hygiene": {
                "score": score,
                "egress_direct_isp_pin_enabled": True,
                "sovereign_domains_never_peer_hop": True,
                "blind_429_retry_disabled": True,
                "http_429_last_5h": cnt_429,
                "zero_429_ok": cnt_429 == 0,
                "recent_429": recent_429,
                "network_timezone": net_tz,
                "concurrency_funnel": {
                    "active_sessions_5m": active_s,
                    "recommended_max_workers": rec_max,
                    "within_safe_cap": within_cap,
                },
            },
        }

    # --- Pre-Invocation Directives (Zero-Drift KV-Cache Safe) ---

    def consume_pre_invocation_directives(
        self,
        cid: str,
        *,
        repo: str = "",
        cortex: Any = None,
        singularity: Any = None,
    ) -> dict[str, Any]:
        """Return strictly gated pre_invocation sections (0 LLM tokens when GREEN & no cross-agent updates)."""
        now_m = self._mono()
        now_w = self._clock()
        sections: list[str] = []
        badge_bits: list[str] = []
        hud_bits: list[str] = []
        do_crystallize = False
        cryst_reason = ""
        cryst_repo = repo

        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            sess = self._get_session_locked(cid, repo, now_w)
            if not cryst_repo:
                cryst_repo = sess.repo

            posture = snap["posture"]
            pct = snap["pct_of_cliff"]
            rec_w = snap["recommended_max_workers"]
            active_s = snap["active_sessions_5m"]

            # 1) Posture transition / cooldown-gated AMBER or RED braking directive
            tier_changed = posture != sess.last_posture_notified
            cooldown_ok = (now_m - sess.last_posture_notice_mono) >= self.posture_notice_cooldown_s
            if posture == "RED" and (tier_changed or cooldown_ok):
                eta = f" ETA~{snap['eta_to_cliff_min']}m" if snap["eta_to_cliff_min"] is not None else ""
                sections.append(
                    f"[CHIMERA QUOTA-RADAR RED {pct:.0f}%/5h{eta}] "
                    f"Batch-Only Mode: collapse reads/edits/verify into chimera_hive_cortex(action='turn_transaction'), "
                    f"cap sessions<=1 (active:{active_s}), offload loops to Iron-Cage/codex_hand."
                )
                badge_bits.append(f"Quota:RED {pct:.0f}%")
                sess.last_posture_notified = posture
                sess.last_posture_notice_mono = now_m
            elif posture == "AMBER" and (tier_changed or cooldown_ok):
                sections.append(
                    f"[CHIMERA QUOTA-RADAR AMBER {pct:.0f}%/5h] "
                    f"Prefer chimera_xray_batch / chimera_atomic_patch / turn_transaction, avoid chained shells, "
                    f"keep concurrent sessions<={rec_w} (active:{active_s})."
                )
                badge_bits.append(f"Quota:AMBER {pct:.0f}%")
                sess.last_posture_notified = posture
                sess.last_posture_notice_mono = now_m
            else:
                if posture == "GREEN":
                    sess.last_posture_notified = "GREEN"
                if pct >= 25.0:
                    hud_bits.append(f"Quota5h:{posture}({pct:.0f}%)")

            # 2) One-shot Shell Chain-Breaker steering tip
            if sess.pending_chain_nudge:
                sections.append(f"[CHIMERA CHAIN-BREAKER] {sess.pending_chain_nudge}")
                badge_bits.append(f"Chains:{sess.shell_chained_calls}")
                sess.pending_chain_nudge = ""
                sess.last_chain_nudge_mono = now_m
                self._stats["chain_breaker_nudges"] += 1

            # 2b) One-shot Serial-Drift Nociceptive Batch-Reflex (0 tokens when already batching!)
            if sess.pending_serial_nudge:
                sections.append(f"[CHIMERA BATCH-REFLEX] {sess.pending_serial_nudge}")
                badge_bits.append(f"SerialReflex:{sess.serial_streak}x")
                sess.pending_serial_nudge = ""
                sess.last_serial_nudge_mono = now_m
                self._stats["serial_drift_nudges"] += 1

            cortisol_now = self._compute_cortisol_locked(sess, snap)
            sess.last_cortisol_level = cortisol_now
            spill_cap_now = (
                RED_SPILL_CAP_BYTES
                if (posture == "RED" or cortisol_now >= 0.70)
                else (AMBER_SPILL_CAP_BYTES if (posture == "AMBER" or cortisol_now >= 0.45) else BASE_SPILL_CAP_BYTES)
            )
            if cortisol_now >= 0.45:
                hud_bits.append(f"Cortisol:{cortisol_now:.2f}")
            elif sess.serial_streak >= 1 and sess.est_traj_chars >= 16_000:
                hud_bits.append(f"Serial:{sess.serial_streak}x")

            # 3) Unseen Cross-Agent Stigmergic Blackboard Handoffs (Zero-OAuth Swarm Sync!)
            nrepo_cur = _norm_repo_path(cryst_repo).lower()
            unseen_bb: list[dict[str, Any]] = []
            max_seen_seq = sess.blackboard_cursor_seq
            for bb in self._blackboard.values():
                bseq = int(bb.get("seq") or 0)
                if bseq <= sess.blackboard_cursor_seq:
                    continue
                if bseq > max_seen_seq:
                    max_seen_seq = bseq
                if str(bb.get("author_agent") or "") == cid:
                    continue
                b_repo = _norm_repo_path(str(bb.get("repo") or "")).lower()
                if nrepo_cur and b_repo and b_repo != nrepo_cur:
                    continue
                unseen_bb.append(bb)
            sess.blackboard_cursor_seq = max_seen_seq
            if unseen_bb:
                bb_lines = [
                    f"({b['author_agent']}@{b['origin_node']} [{b['topic']}]) {b['summary'][:240]}"
                    for b in unseen_bb[-2:]
                ]
                sections.append("[CHIMERA STIGMERGIC BLACKBOARD] " + " | ".join(bb_lines))
                badge_bits.append(f"Blackboard:{len(unseen_bb)}")
                self._stats["blackboard_handoffs_injected"] += len(unseen_bb)

            # 4) Trajectory Auto-Crystallize trigger
            if sess.crystallize_pending:
                do_crystallize = True
                cryst_reason = sess.crystallize_reason or "threshold"
                sess.crystallize_pending = False
            elif sess.est_traj_chars >= (self.traj_warn_chars // 2):
                hud_bits.append(f"Traj:~{sess.est_traj_chars // 1000}K/{self.traj_warn_chars // 1000}K")

        crystal_res: dict[str, Any] | None = None
        if do_crystallize:
            crystal_res = self.crystallize_session(
                cid,
                repo=cryst_repo,
                cortex=cortex,
                singularity=singularity,
                reason=cryst_reason,
                auto=True,
            )
            k_now = crystal_res["est_traj_chars"] // 1000
            cap_bytes = crystal_res["capsule_chars"]
            sections.append(
                f"[CHIMERA AUTO-CRYSTALLIZE ~{k_now}K chars (cliff=280K)] "
                f"Saved compact Handoff Capsule ({cap_bytes}B, id={crystal_res['crystal_id']}) to Akashic Cortex. "
                f"Run /compact or start a fresh session + chimera_bootstrap to stay <80K chars."
            )
            badge_bits.append(f"Crystal:{k_now}K->{cap_bytes}B")

        return {
            "sections": sections,
            "badge_bits": badge_bits,
            "hud_bits": hud_bits,
            "crystallized": crystal_res,
            "posture": snap["posture"],
            "pct_of_cliff": snap["pct_of_cliff"],
            "cortisol_level": cortisol_now,
            "serial_streak": sess.serial_streak,
            "recommended_spill_cap_bytes": spill_cap_now,
        }

    # --- Trajectory Auto-Crystallize ---

    def crystallize_session(
        self,
        cid: str,
        *,
        repo: str = "",
        cortex: Any = None,
        singularity: Any = None,
        reason: str = "manual",
        max_chars: int = 2200,
        auto: bool = False,
    ) -> dict[str, Any]:
        """Distill a growing session into a compact `<= 2.2 KB` Akashic Handoff Capsule."""
        now_m = self._mono()
        now_w = self._clock()
        cap_budget = max(400, min(4000, int(max_chars or 2200)))

        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            sess = self._get_session_locked(cid, repo, now_w)
            ws = repo or sess.repo
            touched = list(sess.touched_files.keys())[-12:]
            errors = list(sess.recent_errors)
            est_chars = sess.est_traj_chars
            invocations = sess.invocations
            shell_calls = sess.shell_calls
            chained_calls = sess.shell_chained_calls
            mcp_calls = sess.mcp_calls
            edit_calls = sess.edit_calls
            sess.last_crystallized_chars = max(sess.last_crystallized_chars, est_chars)
            sess.crystallize_count += 1
            sess.crystallize_pending = False
            if auto:
                self._stats["auto_crystallizations"] += 1
            else:
                self._stats["manual_crystallizations"] += 1

        branch = _fast_git_head(ws)
        file_hashes: dict[str, str] = {}
        repo_p = Path(ws) if ws else None
        for rel in touched[:8]:
            if repo_p is not None:
                fp = (repo_p / rel) if not Path(rel).is_absolute() else Path(rel)
                sha = _short_sha256_file(fp)
                if sha:
                    file_hashes[rel] = sha

        lines: list[str] = [
            f"# CHIMERA HANDOFF CAPSULE ({cid[:16]} | reason={reason})",
            f"repo={ws or 'unknown'} branch={branch or 'unknown'}",
            (
                f"trajectory=~{est_chars}ch ({round((est_chars / float(REFERENCE_CLIFF_TRAJ_CHARS)) * 100.0, 1)}% of 280K cliff) | "
                f"invocations={invocations} | radar5h={snap['posture']}({snap['pct_of_cliff']}%)"
            ),
            f"tool_mix: mcp={mcp_calls} edit={edit_calls} shell={shell_calls} (chained={chained_calls})",
        ]
        if touched:
            f_parts = [
                f"{rel}@{file_hashes[rel]}" if rel in file_hashes else rel
                for rel in touched[:10]
            ]
            lines.append("touched_files: " + ", ".join(f_parts))
        if errors:
            lines.append("recent_errors: " + " || ".join(e[:120] for e in errors[-3:]))
        lines.append(
            "resume: call chimera_bootstrap(repo) + chimera_hive_cortex(action='recall_capsules') "
            "or chimera_hive_cortex(action='turn_transaction') for 1-call read+patch+verify."
        )

        capsule_text = "\n".join(lines)[:cap_budget]
        crystal_id = hashlib.sha256(f"{cid}|{ws}|{now_w:.3f}|{len(capsule_text)}".encode("utf-8")).hexdigest()[:12]
        saved_pct = round(
            max(0.0, (1.0 - (len(capsule_text) / float(max(len(capsule_text), est_chars, 1)))) * 100.0),
            1,
        )

        persisted_akashic = False
        if cortex is not None:
            try:
                anchor_file = touched[-1] if touched else "__session_handoff__"
                anchor_sha = file_hashes.get(anchor_file) or crystal_id
                cortex.put_symbol_capsule(
                    str(ws or ".").replace("\\", "/"),
                    anchor_file,
                    anchor_sha,
                    f"session_handoff:{cid[:16]}",
                    capsule_text[:1200],
                    [
                        f"reason:{reason}",
                        f"posture:{snap['posture']}",
                        f"est_traj_chars:{est_chars}",
                        f"crystal_id:{crystal_id}",
                    ],
                )
                persisted_akashic = True
            except Exception:
                persisted_akashic = False

        persisted_crystal = False
        if singularity is not None and ws:
            try:
                singularity.publish_crystal(
                    ws,
                    session_id=cid,
                    crystal_text=capsule_text,
                    files=touched[:10],
                    symbols=[f"session_handoff:{cid[:16]}"],
                )
                persisted_crystal = True
            except Exception:
                persisted_crystal = False

        record = {
            "ok": True,
            "crystal_id": crystal_id,
            "cid": cid,
            "repo": ws,
            "branch": branch,
            "reason": reason,
            "created_at": round(now_w, 3),
            "est_traj_chars": est_chars,
            "capsule_chars": len(capsule_text),
            "compression_saved_pct": saved_pct,
            "touched_files": touched,
            "file_hashes": file_hashes,
            "persisted_akashic": persisted_akashic,
            "persisted_crystal": persisted_crystal,
            "capsule_text": capsule_text,
        }
        with self._lock:
            self._crystals[crystal_id] = record
            self._crystals.move_to_end(crystal_id)
            while len(self._crystals) > MAX_CRYSTALS:
                self._crystals.popitem(last=False)
        return dict(record)

    # --- Homeostatic Swarm Pacer & Brain/Hands Advisor ---

    def pacer_check(
        self,
        *,
        cid: str = "",
        repo: str = "",
        requested_workers: int = 1,
        active_workers: int | None = None,
    ) -> dict[str, Any]:
        """Advise whether spawning additional concurrent sessions is safe vs the 5h cliff."""
        now_m = self._mono()
        now_w = self._clock()
        req_w = max(1, int(requested_workers or 1))

        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            posture = snap["posture"]
            rec_max = snap["recommended_max_workers"]
            active_s = snap["active_sessions_5m"]
            eff_active = max(active_s, int(active_workers)) if active_workers is not None else active_s
            projected = eff_active + req_w

            allow_spawn = (posture != "RED") and (projected <= rec_max)
            if not allow_spawn:
                self._stats["pacer_blocks_advised"] += 1

        if posture == "RED":
            offload = "iron_cage_or_codex_hand"
            advisory = (
                f"RED 5h pressure ({snap['pct_of_cliff']}%): pause new concurrent sessions, "
                f"use chimera_hive_cortex(action='turn_transaction') or offload heavy loops to codex_hand / Iron-Cage."
            )
        elif not allow_spawn:
            offload = "batch_and_cap_swarm"
            advisory = (
                f"Concurrency cap: {eff_active} active + {req_w} requested exceeds recommended max {rec_max} "
                f"under {posture} posture ({snap['pct_of_cliff']}%/5h). Offload broad scans to auto_scout / xray_batch."
            )
        else:
            offload = "none"
            advisory = f"{posture} posture ({snap['pct_of_cliff']}%/5h): safe for up to {rec_max} concurrent sessions."

        return {
            "ok": True,
            "cid": cid,
            "repo": repo,
            "posture": posture,
            "allow_spawn": allow_spawn,
            "active_sessions_5m": active_s,
            "effective_active_workers": eff_active,
            "requested_workers": req_w,
            "recommended_max_workers": rec_max,
            "used_5h": snap["used_5h"],
            "cliff_budget": snap["cliff_budget"],
            "pct_of_cliff": snap["pct_of_cliff"],
            "burn_rate_per_hour": snap["burn_rate_per_hour"],
            "eta_to_cliff_min": eta_min if (eta_min := snap["eta_to_cliff_min"]) is not None else None,
            "offload_strategy": offload,
            "advisory": advisory,
        }

    # --- Read-Only Prompt Hygiene & Duplication Audit ---

    @staticmethod
    def prompt_hygiene_report(workspace_paths: list[str] | None = None) -> dict[str, Any]:
        """Non-destructive audit of global + workspace GEMINI.md/AGENTS.md bloat & duplication."""
        try:
            from .release_conductor import context_hygiene_audit
            base_audit = context_hygiene_audit(workspace_paths)
        except Exception:
            base_audit = {"ok": True, "clean": True, "findings_count": 0, "findings": []}

        candidates: list[tuple[str, Path]] = [("global_gemini", Path.home() / ".gemini" / "GEMINI.md")]
        for wp in workspace_paths or []:
            p = Path(wp)
            if p.is_dir():
                candidates.append(("repo_gemini", p / "GEMINI.md"))
                candidates.append(("repo_agents", p / "AGENTS.md"))

        files_info: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        texts_by_label: dict[str, str] = {}
        total_chars = 0

        for role, fp in candidates:
            key = str(fp).lower()
            if key in seen_paths or not fp.is_file():
                continue
            seen_paths.add(key)
            try:
                txt = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            sha = hashlib.sha256(txt.encode("utf-8", errors="replace")).hexdigest()[:16]
            c_len = len(txt)
            total_chars += c_len
            texts_by_label[str(fp)] = txt
            files_info.append({
                "role": role,
                "path": str(fp),
                "chars": c_len,
                "est_tokens": c_len // 4,
                "sha256_16": sha,
                "bloated": c_len > 8192,
            })

        duplicates: list[dict[str, Any]] = []
        paths_list = list(texts_by_label.keys())
        for i in range(len(paths_list)):
            for j in range(i + 1, len(paths_list)):
                p1, p2 = paths_list[i], paths_list[j]
                t1, t2 = texts_by_label[p1], texts_by_label[p2]
                lines1 = {ln.strip() for ln in t1.splitlines() if len(ln.strip()) >= 20}
                lines2 = {ln.strip() for ln in t2.splitlines() if len(ln.strip()) >= 20}
                if not lines1 or not lines2:
                    continue
                inter = len(lines1 & lines2)
                union = len(lines1 | lines2)
                overlap = inter / float(max(1, union))
                if overlap >= 0.45:
                    wasted_chars = min(len(t1), len(t2))
                    duplicates.append({
                        "file_a": p1,
                        "file_b": p2,
                        "line_overlap_ratio": round(overlap, 3),
                        "exact_match": t1 == t2,
                        "est_duplicate_chars_per_turn": wasted_chars,
                        "est_duplicate_tokens_per_turn": wasted_chars // 4,
                    })

        target_chars = 3072
        trim_savings_chars = max(0, total_chars - target_chars)
        return {
            "ok": True,
            "read_only": True,
            "total_rule_chars_per_turn": total_chars,
            "total_rule_tokens_per_turn": total_chars // 4,
            "projected_100_turn_tokens": (total_chars // 4) * 100,
            "recommended_target_chars": target_chars,
            "potential_savings_chars_per_turn": trim_savings_chars,
            "potential_savings_tokens_per_turn": trim_savings_chars // 4,
            "files": files_info,
            "duplicates": duplicates,
            "context_hygiene": base_audit,
        }

    # --- Telemetry Snapshot ---

    def status(self, *, cid: str | None = None) -> dict[str, Any]:
        now_m = self._mono()
        now_w = self._clock()
        with self._lock:
            snap = self._snapshot_metrics_locked(now_m, now_w)
            top_sessions = sorted(
                self._sessions.values(),
                key=lambda s: s.est_traj_chars,
                reverse=True,
            )[:8]
            sessions_summary = [
                {
                    "cid": s.cid,
                    "repo": s.repo,
                    "invocations": s.invocations,
                    "tool_calls": s.tool_calls,
                    "shell_calls": s.shell_calls,
                    "shell_chained_calls": s.shell_chained_calls,
                    "mcp_calls": s.mcp_calls,
                    "weighted_pressure": round(s.weighted_pressure, 2),
                    "est_traj_chars": s.est_traj_chars,
                    "pct_of_280k_cliff": round((s.est_traj_chars / float(REFERENCE_CLIFF_TRAJ_CHARS)) * 100.0, 1),
                    "crystallize_count": s.crystallize_count,
                }
                for s in top_sessions
            ]
            session_detail = None
            if cid and cid in self._sessions:
                s = self._sessions[cid]
                session_detail = {
                    "cid": s.cid,
                    "repo": s.repo,
                    "client_tag": s.client_tag,
                    "invocations": s.invocations,
                    "tool_calls": s.tool_calls,
                    "shell_calls": s.shell_calls,
                    "shell_chained_calls": s.shell_chained_calls,
                    "shell_readonly_clean_calls": s.shell_readonly_clean_calls,
                    "mcp_calls": s.mcp_calls,
                    "edit_calls": s.edit_calls,
                    "read_clean_calls": s.read_clean_calls,
                    "weighted_pressure": round(s.weighted_pressure, 2),
                    "est_traj_chars": s.est_traj_chars,
                    "traj_warn_chars": self.traj_warn_chars,
                    "traj_crit_chars": self.traj_crit_chars,
                    "crystallize_count": s.crystallize_count,
                    "touched_files": list(s.touched_files.keys()),
                    "serial_streak": s.serial_streak,
                    "max_serial_streak": s.max_serial_streak,
                    "serial_turns_total": s.serial_turns_total,
                    "parallel_turns_total": s.parallel_turns_total,
                    "redundant_read_count": s.redundant_read_count,
                    "total_turn_tax": round(s.total_turn_tax, 2),
                    "serial_waste_tax": round(s.serial_waste_tax, 2),
                    "cortisol_level": s.last_cortisol_level,
                }

            bb_count = len(self._blackboard)
            bb_head = self._blackboard_seq
            oauth_blocks = int(self._stats.get("oauth_airgap_blocks", 0))
            sess_for_cort = self._sessions.get(cid) if cid else None
            cort_now = self._compute_cortisol_locked(sess_for_cort, snap)
            spill_cap = (
                RED_SPILL_CAP_BYTES
                if (snap["posture"] == "RED" or cort_now >= 0.70)
                else (AMBER_SPILL_CAP_BYTES if (snap["posture"] == "AMBER" or cort_now >= 0.45) else BASE_SPILL_CAP_BYTES)
            )

            return {
                "ok": True,
                "node": self.node_name,
                **snap,
                "cortisol_level": cort_now,
                "recommended_spill_cap_bytes": spill_cap,
                "active_client_tag": self._active_client_tag or "unknown",
                "harness_buckets_tracked": len(self._harness_buckets),
                "harness_regression_detected": bool(self._harness_regressions),
                "friston_surprise": round(self._last_friston_surprise, 4),
                "oauth_sovereignty": "SOVEREIGN_AIRGAP_OK" if os.environ.get("CHIMERA_OAUTH_DIODE", "1") != "0" else "WARNING_DIODE_DISABLED",
                "oauth_airgap_blocks": oauth_blocks,
                "http_429_last_5h": len(self._http_429_events),
                "blackboard_entries": bb_count,
                "blackboard_head_seq": bb_head,
                "window_s": self.window_s,
                "amber_ratio": self.amber_ratio,
                "red_ratio": self.red_ratio,
                "traj_warn_chars": self.traj_warn_chars,
                "traj_crit_chars": self.traj_crit_chars,
                "sessions_tracked": len(self._sessions),
                "crystals_cached": len(self._crystals),
                "recent_crystals": [
                    {
                        "crystal_id": c["crystal_id"],
                        "cid": c["cid"],
                        "reason": c["reason"],
                        "est_traj_chars": c["est_traj_chars"],
                        "capsule_chars": c["capsule_chars"],
                        "compression_saved_pct": c["compression_saved_pct"],
                    }
                    for c in list(self._crystals.values())[-5:]
                ],
                "top_sessions": sessions_summary,
                "session": session_detail,
                "pure_gemini_economics": {
                    **self.get_pure_gemini_weights(),
                    "stream_64k_continuations": int(self._stats.get("stream_64k_continuations", 0)),
                    "stream_64k_reingest_tokens_est": int(self._stats.get("stream_64k_reingest_tokens_est", 0)),
                    "default_ultra_model": "gemini-4-neon-xhigh",
                    "surgical_patch_model": "gemini-4-carbon-high",
                },
                "stats": dict(self._stats),
            }


_DEFAULT_SHIELD_LOCK = threading.Lock()
_DEFAULT_QUOTA_SHIELD: QuotaShieldEngine | None = None


def get_quota_shield() -> QuotaShieldEngine:
    global _DEFAULT_QUOTA_SHIELD
    with _DEFAULT_SHIELD_LOCK:
        if _DEFAULT_QUOTA_SHIELD is None:
            _DEFAULT_QUOTA_SHIELD = QuotaShieldEngine()
        return _DEFAULT_QUOTA_SHIELD
