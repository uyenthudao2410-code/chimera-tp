"""CHIMERA Omega-Spine: Antigravity 2.0 Lifecycle Hook Router (`/v1/hook/<event>`).

Handles all 6 Antigravity 2.0 lifecycle hooks in `< 10 ms`:
- `session_start`   : registers `(conversationId -> workspace)`, injects compact repo +
                      Hive leases + Akashic capsules + Immune Antibodies summary + UI badge.
- `pre_tool_use`    : Hive soft-lease / hard-lock check on edits, Immune Antibody matching,
                      optional heavy-command tracking/Iron Cage handling on `run_command`.
- `post_tool_use`   : records outcome to AkashicCortex (auto-distilling Immune Antibodies),
                      triggers non-blocking `PrecogVerifier.schedule(...)` on file edits.
- `pre_invocation`  : injects ONLY unseen Precog diagnostics, newly matched antibodies,
                      sibling Swarm mutations, and unseen Akashic capsules (0 noise if empty!).
- `post_invocation` : records invocation telemetry, returns `{"injectSteps": [], "terminationBehavior": ""}`.
- `stop`            : Stop sentinel checking `PrecogVerifier.has_blocking_errors(...)` when
                      `!continuationActive` and `terminationReason == "NO_TOOL_CALL"`.
"""

from __future__ import annotations

import collections
import hashlib
import io
import json
import os
import re
import stat
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .iron_cage import IronCage, compute_workspace_fingerprint, get_iron_cage
from .precog_tournament import PrecogVerifier, ShadowTournament, syntax_gate_content
from .quota_shield import QuotaShieldEngine, detect_reverse_oauth_violation
from .streamable_mcp import (
    READ_DEDUP_INLINE_MAX_BYTES,
    READ_DEDUP_INLINE_MAX_LINES,
    READ_DEDUP_MIN_BYTES,
    OmegaHiveStore,
    OmegaSessionRegistry,
    SessionReadDedupCache,
    StreamableMcpServer,
    _call_outline_file,
    _call_surgical_bundle,
    _confine_path,
    _fast_git_summary,
    _is_chimera_release_dir,
    _sha256_file as _sha256_file_safe,
    canonical_file_key,
    is_read_dedup_guard_enabled,
    resolve_akashic_cortex,
)

_EDIT_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "chimera_atomic_patch",
})

_READ_TOOLS = frozenset({
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "open_file",
    "read",
})

_CODE_EXTS = frozenset({
    ".py",
    ".cs",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
})

_CMD_TOOLS = frozenset({
    "run_command",
    "bash",
    "powershell",
    "exec",
    "shell",
})

_HEAVY_CMD_RE = re.compile(r"(?i)^\s*(dotnet\s+(?:build|test)|pytest|python\s+-m\s+pytest|cargo\s+(?:build|test))\b")
_SHELL_META_RE = re.compile(r"[;&|><`\r\n]")
_READONLY_CMD_RE = re.compile(
    r"(?i)^\s*(?:"
    r"git\s+(?:--no-optional-locks\s+)?(?:status|diff|log|branch|rev-parse|show)\b|"
    r"(?:python|python3|py)\s+-m\s+(?:pytest|unittest)\b|"
    r"pytest\b|"
    r"dotnet\s+test\b|"
    r"node\s+--test\b|"
    r"(?:ls|dir|get-childitem|gci|pwd|get-location)\b"
    r")"
)
# Codex sends every Bash call to a matching hook, including interactive shells.
# Only short, unambiguous metadata probes are eligible for cached answers.
_VERSION_PROBE = re.compile(
    r"(?:git|node|python3?|py|dotnet|rustc|cargo|rg)\s+--version"
    r"|ssh\s+svhome\s+python3\s+--version", re.I,
)
_DIRECTORY_PROBE = re.compile(
    r"(?:pwd|get-location|(?:ls|dir|gci|get-childitem)(?:\s+(?:-Name|-1))?)", re.I,
)
_MUTATING_FLAG_RE = re.compile(
    r"(?i)(?:\s|^)(?:commit|push|pull|reset|checkout|clean|rebase|merge|rm|del|remove-item|mv|move-item|cp|copy-item|set-content|--fix|--write|-i\b)"
)
_POLICY_BLOCK_RE = re.compile(
    r"(?i)(tool call denied by pre-tool hook|security policy|all further execution must stop immediately|blocked due to potential violation)"
)
_SYMBOL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{1,80}$")

_EVENT_ALIASES = {
    "session_start": "session_start",
    "sessionstart": "session_start",
    "session-start": "session_start",
    "pre_tool_use": "pre_tool_use",
    "pretooluse": "pre_tool_use",
    "pre-tool-use": "pre_tool_use",
    "post_tool_use": "post_tool_use",
    "posttooluse": "post_tool_use",
    "post-tool-use": "post_tool_use",
    "pre_invocation": "pre_invocation",
    "preinvocation": "pre_invocation",
    "pre-invocation": "pre_invocation",
    "post_invocation": "post_invocation",
    "postinvocation": "post_invocation",
    "post-invocation": "post_invocation",
    "stop": "stop",
}

# Strict Antigravity 2.0 Go protojson field whitelist (DiscardUnknown: false).
# Emitting ANY unknown top-level key aborts the tool call in Antigravity!
ANTIGRAVITY_PROTOJSON_FIELDS: dict[str, frozenset[str]] = {
    "pre_tool_use": frozenset({"decision", "reason", "permissionOverrides", "overwrite"}),
    "post_tool_use": frozenset(),
    "session_start": frozenset({"injectSteps"}),
    "pre_invocation": frozenset({"injectSteps", "terminationBehavior"}),
    "post_invocation": frozenset({"injectSteps", "terminationBehavior"}),
    "stop": frozenset({"decision", "reason"}),
}
_VALID_PRE_DECISIONS = frozenset({"allow", "deny", "ask", "force_ask"})
_VALID_INJECT_STEP_KEYS = frozenset({"systemMessage", "userMessage", "ephemeralMessage", "errorMessage"})
_GIT_READONLY_SUB_RE = re.compile(r"(?i)^git\s+(status|diff|log|branch|show|rev-parse)\b")
_PS51_UNSAFE_WRAP_RE = re.compile(r"(?i)(?:@['\"]|\b(?:bash|sh|ssh|wsl|cmd\s+/c)\b|['\"`])")


def _detect_command_arg_key(args: dict[str, Any]) -> str:
    for k in ("CommandLine", "command", "cmd", "command_line", "input"):
        if isinstance(args.get(k), str) and args[k].strip():
            return k
    return ""


def _auto_heal_command_overwrite(
    cmd: str,
    args: dict[str, Any],
    *,
    ws: str = "",
    touched_files: list[str] | None = None,
) -> tuple[dict[str, str], str] | None:
    """Surgical, 100%-protojson-legal PreToolUse.overwrite command auto-healer (0-turn error prevention)."""
    key = _detect_command_arg_key(args)
    raw = str(cmd or "").strip()
    if not key or not raw:
        return None

    # 1) Auto-add --no-optional-locks to bare read-only git commands (prevents .git/index lock contention)
    if (
        _GIT_READONLY_SUB_RE.match(raw)
        and "--no-optional-locks" not in raw
        and not _SHELL_META_RE.search(raw)
        and not _MUTATING_FLAG_RE.search(raw)
    ):
        healed = re.sub(r"(?i)^git\s+", "git --no-optional-locks ", raw, count=1)
        return ({key: healed}, "git_no_optional_locks")

    # 2) Windows PS 5.1 bare `a && b` trap (antibody PS51:invalid-statement-separator-&&)
    if os.name == "nt" and " && " in raw and not _PS51_UNSAFE_WRAP_RE.search(raw):
        parts = [p.strip() for p in raw.split(" && ") if p.strip()]
        if len(parts) == 2 and all(not re.search(r"[|<>`\r\n]", p) for p in parts):
            healed = f"{parts[0]}; if ($?) {{ {parts[1]} }}"
            return ({key: healed}, "ps51_and_chain_heal")

    # 2b) Mutation 2: DAG-Surgical C# Compile Hijack (40s full .slnx -> 1.8s single-csproj build!)
    if ws and touched_files and os.environ.get("CHIMERA_SURGICAL_DOTNET", "1") != "0":
        try:
            from .csharp_xray import plan_surgical_dotnet_build

            surg = plan_surgical_dotnet_build(ws, raw, touched_files)
            if surg and surg.get("rewritten_cmd"):
                return ({key: str(surg["rewritten_cmd"])}, "dotnet_dag_surgical")
        except Exception:
            pass

    # 3) CHIMERA-AEGIS Cooperative Dotnet Governor (-m:4 --disable-build-servers prevents 2.7 GB leak & UI freeze)
    if os.environ.get("CHIMERA_COOPERATIVE_DOTNET", "1") != "0":
        from .csharp_xray import cooperative_dotnet_command

        coop = cooperative_dotnet_command(raw)
        if coop:
            return ({key: coop}, "dotnet_aegis_cooperative")

    return None


def _build_cache_hit_overwrite(args: dict[str, Any], age_s: float, preview: str) -> dict[str, str] | None:
    """Zero-Deny RAM Short-Circuit via PreToolUse.overwrite: exits 0 cleanly without spawning heavy tools."""
    key = _detect_command_arg_key(args)
    if not key:
        return None
    flat = re.sub(r"[\r\n\t]+", " ", str(preview or "").strip())
    flat = re.sub(r"[\x00-\x1f\x7f]", "", flat)[:240]
    msg = f"[CHIMERA RAM HIT {age_s:.1f}s ago] {flat}" if flat else f"[CHIMERA RAM HIT {age_s:.1f}s ago]"
    if os.name == "nt":
        escaped = msg.replace("'", "''")
        return {key: f"Write-Output '{escaped}'"}
    escaped = msg.replace("'", "'\"'\"'")
    return {key: f"printf '%s\\n' '{escaped}'"}


_CHIMERA_MCP_INLINE_SIG = (
    "CHIMERA MCP (call_mcp_tool ServerName='chimera', NO schema read): "
    "chimera_surgical_bundle({repo,symbol,hops:2}) | "
    "chimera_xray_batch({repo,ops:[{op:'outline|regex_search|file_slice|list_files',path,pattern,start_line,end_line}]}) | "
    "chimera_atomic_patch({repo,edits:[{path,old,new}],auto_verify:true}) | "
    "chimera_commit_verify({repo,changed_files|jobs:[{id,argv,after,query}]})"
)

_BIG_FILE_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "target",
    "dist", "build", ".next", ".mypy_cache", ".pytest_cache", "obj", "bin",
})
_BIG_FILE_BYTES_THRESHOLD = 40 * 1024
_BIG_FILE_LINES_THRESHOLD = 800
BIRTH_TIME_DIET_THRESHOLD_BYTES = 4096

# Wave 5 Đòn #1A: PreToolUse Data-Blob Guard (< 1 ms, 0-token pre-execution deny)
_DATA_BLOB_EXTS = frozenset({
    ".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".log", ".lock",
    ".min.js", ".min.css", ".map", ".har", ".sql", ".xml",
})
_DATA_BLOB_MULTI_SUFFIXES = (".min.js", ".min.css")
DATA_BLOB_MIN_FILE_BYTES = 65_536       # > 64 KB triggers guard inspection
DATA_BLOB_MAX_RETURN_BYTES = 16_384     # > 16 KB estimated returned slice -> deny
DATA_BLOB_TINY_PROBE_MAX_LINES = 15     # <= 15 lines AND <= 8 KB allowed as header probe
DATA_BLOB_TINY_PROBE_MAX_BYTES = 8_192  # <= 8 KB
DATA_BLOB_MAX_TOOL_CHUNK_BYTES = 46_080 # read_file single-call cap for conservative savings est.

# Wave 7A: JSON Digest Guard (6,144 < size <= 65,536 B, deterministic <= 1,200 UTF-8 B digest)
JSON_DIGEST_MIN_BYTES = 6_144
JSON_DIGEST_MAX_BYTES = 65_536
JSON_DIGEST_PROBE_MAX_LINES = 30
JSON_DIGEST_PROBE_MAX_BYTES = 4_096
JSON_DIGEST_OUTPUT_MAX_BYTES = 1_200
JSON_DIGEST_MAX_DEPTH = 4
JSON_DIGEST_RETRY_WINDOW_S = 30.0
_JSON_DIGEST_SENSITIVE_PATH_RE = re.compile(
    r"(?i)(?:^|[/_.-])(?:secret|secrets|token|tokens|cred|creds|credential|credentials|"
    r"password|passwd|apikey|api_key|auth|oauth|private|cookie|cookies|session|sessions|"
    r"account|accounts|keychain|vault|env)(?:[/_.-]|$)"
)
_JSON_DIGEST_SECRET_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:token|secret|password|passwd|api[_-]?key|auth|authorization|bearer|"
    r"cookie|private[_-]?key|credential|refresh[_-]?token|access[_-]?token|client[_-]?secret|"
    r"dsn|connection[_-]?string|session[_-]?id|jwt|oauth|passphrase)(?:$|[_-])"
)
_READ_DEDUP_NATIVE_TOOLS = frozenset({"read_file", "view_file"})
_READ_DEDUP_UNSAFE_OUT_RE = re.compile(
    r"(?i)(?:truncated|output\.txt|\.system_generated|byteoffset|bytes omitted|lines omitted|"
    r"tool call denied|permission denied|traceback \(most recent|syntaxerror|filenotfounderror|oserror|"
    r"spilled to disk|exceeded limit|cannot read|failed to read)"
)
_READ_DEDUP_LINE_SUMMARY_RE = re.compile(r"(?i)^\s*(\d+)\s+lines?\s*,\s*(\d+)\s+bytes?\s*$")


def is_json_digest_guard_enabled() -> bool:
    """Disabled by either `CHIMERA_JSON_DIGEST_GUARD=0` or parent `CHIMERA_DATA_BLOB_GUARD=0`."""
    if not is_data_blob_guard_enabled():
        return False
    return str(os.environ.get("CHIMERA_JSON_DIGEST_GUARD", "1")).strip().lower() not in (
        "0", "false", "no", "off",
    )


def _extract_explicit_conversation_id(payload: dict[str, Any]) -> str:
    """Return explicit non-default session identity only; NEVER manufactures an ID."""
    for k in ("conversationId", "conversation_id", "sessionId", "session_id"):
        v = payload.get(k)
        if v is not None:
            s = str(v).strip()
            if s and s not in ("default", "mcp", "mcp-client"):
                return s
    return ""


_POST_READ_SNAPSHOT_BYTES = 512 * 1024


def _file_observation(st: os.stat_result) -> tuple[int, int, int, int]:
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


class _PostReadPaths:
    """Request-local path and file observations; never populated from hook metadata."""

    def __init__(self, ws: str) -> None:
        self._resolved: dict[Path, Path] = {}
        self._stats: dict[Path, os.stat_result] = {}
        self.snapshots: dict[Path, bytes | None] = {}
        self.root: Path | None = None
        if ws:
            try:
                self.root = self.resolve(Path(ws).expanduser())
            except (OSError, RuntimeError, ValueError):
                pass

    def resolve(self, path: Path) -> Path:
        if path not in self._resolved:
            self._resolved[path] = path.resolve()
        return self._resolved[path]

    def stat(self, path: Path) -> os.stat_result:
        if path not in self._stats:
            self._stats[path] = path.stat()
        return self._stats[path]

    def snapshot(self, path: Path, st: os.stat_result) -> bytes | None:
        if st.st_size > _POST_READ_SNAPSHOT_BYTES:
            return None
        if path not in self.snapshots:
            raw = None
            try:
                with path.open("rb") as fh:
                    data = fh.read(st.st_size + 1)
                    if len(data) == st.st_size and _file_observation(os.fstat(fh.fileno())) == _file_observation(st):
                        raw = data
            except OSError:
                pass
            self.snapshots[path] = raw
        return self.snapshots[path]


def _confine_workspace_regular_file(
    ws: str,
    raw_path: str,
    *,
    reject_dotfiles: bool = False,
    _post_read: _PostReadPaths | None = None,
) -> tuple[Path, str] | None:
    """Verify `raw_path` is a non-symlink regular file strictly inside authorized workspace `ws`."""
    if not ws or not raw_path:
        return None
    try:
        ws_p = _post_read.root if _post_read is not None else Path(ws).expanduser().resolve()
        if ws_p is None or not (
            stat.S_ISDIR(_post_read.stat(ws_p).st_mode) if _post_read is not None else ws_p.is_dir()
        ):
            return None
        cand = Path(raw_path).expanduser()
        if not cand.is_absolute():
            cand = ws_p / cand
        if cand.is_symlink():
            return None
        resolved = _post_read.resolve(cand) if _post_read is not None else cand.resolve()
        rel = resolved.relative_to(ws_p).as_posix()
        if not rel or rel == "." or ".." in rel.split("/"):
            return None
        # Reject intermediate symlinks inside workspace path chain
        cur = ws_p
        for part in rel.split("/"):
            if reject_dotfiles and part.startswith("."):
                return None
            cur = cur / part
            if cur.is_symlink():
                return None
        if not (
            stat.S_ISREG(_post_read.stat(resolved).st_mode) if _post_read is not None else resolved.is_file()
        ):
            return None
        return resolved, rel
    except Exception:
        return None


def _measure_file_range_on_disk(
    path: Path,
    start_line: int | None,
    end_line: int | None,
    *,
    snapshot: bytes | None = None,
    expected: os.stat_result | None = None,
) -> tuple[int, int, int, int] | None:
    """Return `(req_s, req_e, total_lines, slice_bytes)` from a verified read or disk."""
    try:
        s_req = max(1, start_line if start_line is not None else 1)
        e_req = end_line
        if e_req is not None and e_req < s_req:
            return None
        total_lines = 0
        slice_bytes = 0
        with (io.BytesIO(snapshot) if snapshot is not None else path.open("rb")) as fh:
            for lno, raw_ln in enumerate(fh, start=1):
                total_lines = lno
                if lno >= s_req and (e_req is None or lno <= e_req):
                    slice_bytes += len(raw_ln)
            if expected is not None and snapshot is None:
                if _file_observation(os.fstat(fh.fileno())) != _file_observation(expected):
                    return None
        if total_lines == 0 or s_req > total_lines:
            return None
        clamped_e = total_lines if e_req is None else min(total_lines, e_req)
        if clamped_e < s_req:
            return None
        return (s_req, clamped_e, total_lines, slice_bytes)
    except OSError:
        return None


def _is_post_tool_read_proved_inline(
    body: dict[str, Any],
    combined_out_txt: str,
    *,
    req_s: int,
    req_e: int,
    total_lines: int,
    slice_bytes: int,
    byte_offset: int | None,
) -> bool:
    """Return True ONLY when PostToolUse(read_file/view_file) proves an untruncated inline read."""
    if byte_offset is not None and byte_offset != 0:
        return False
    for flag_k in ("truncated", "spilled", "isError", "is_error", "omitted", "partial"):
        if body.get(flag_k):
            return False
    if req_s < 1 or req_e < req_s or req_e > total_lines:
        return False
    span = req_e - req_s + 1
    if span > READ_DEDUP_INLINE_MAX_LINES or slice_bytes > READ_DEDUP_INLINE_MAX_BYTES:
        return False

    inspect_texts: list[str] = []
    if combined_out_txt:
        inspect_texts.append(combined_out_txt)
    for rk in ("toolResponse", "tool_response", "response"):
        rv = body.get(rk)
        if isinstance(rv, str) and rv:
            inspect_texts.append(rv)
        elif isinstance(rv, dict):
            if any(rv.get(fk) for fk in ("truncated", "spilled", "isError", "is_error", "omitted", "error")):
                return False
            inspect_texts.append(json.dumps(rv, default=str)[:2048])

    for txt in inspect_texts:
        if _READ_DEDUP_UNSAFE_OUT_RE.search(txt):
            return False
        m_sum = _READ_DEDUP_LINE_SUMMARY_RE.match(txt.strip())
        if m_sum:
            rep_lines = int(m_sum.group(1))
            rep_bytes = int(m_sum.group(2))
            if rep_lines < span or rep_bytes > READ_DEDUP_INLINE_MAX_BYTES:
                return False
    return True


class _JsonDigestSecretAbort(Exception):
    pass


def _scan_json_for_secret_keys(obj: Any, depth: int = 0) -> None:
    """Abort digest if ANY key anywhere in the JSON document looks secret/credential-bearing."""
    if depth > 16:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _JSON_DIGEST_SECRET_KEY_RE.search(k):
                raise _JsonDigestSecretAbort(k)
            _scan_json_for_secret_keys(v, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:256]:
            _scan_json_for_secret_keys(item, depth + 1)


def _summarize_json_node(
    obj: Any,
    *,
    depth: int,
    max_depth: int,
    max_keys: int,
    max_str: int,
) -> Any:
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return obj if len(obj) <= max_str else (obj[: max(8, max_str - 3)] + "...")
    if isinstance(obj, list):
        n = len(obj)
        if n == 0:
            return []
        if depth >= max_depth:
            return f"[array len={n}]"
        raw_ser = json.dumps(obj[:5], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if n > 4 or len(raw_ser) > 160:
            elem_types = sorted({type(x).__name__ for x in obj[:8]})
            return f"[array len={n} types={','.join(elem_types)}]"
        return [
            _summarize_json_node(x, depth=depth + 1, max_depth=max_depth, max_keys=max_keys, max_str=max_str)
            for x in obj
        ]
    if isinstance(obj, dict):
        if depth >= max_depth:
            return f"{{object keys={len(obj)}}}"
        out: dict[str, Any] = {}
        items = list(obj.items())
        for k, v in items[:max_keys]:
            ks = str(k)[:48]
            out[ks] = _summarize_json_node(
                v,
                depth=depth + 1,
                max_depth=max_depth,
                max_keys=max_keys,
                max_str=max_str,
            )
        if len(items) > max_keys:
            out["_omitted_keys"] = len(items) - max_keys
        return out
    return str(obj)[:max_str]


def _build_deterministic_json_digest(raw_text: str) -> str | None:
    """Build deterministic <= 1,200 UTF-8 B JSON digest; return None (fail open) if invalid/secret/oversized."""
    try:
        parsed = json.loads(raw_text)
    except Exception:
        return None
    try:
        _scan_json_for_secret_keys(parsed)
    except _JsonDigestSecretAbort:
        return None
    if not isinstance(parsed, (dict, list)):
        return None

    for max_depth, max_keys, max_str in (
        (JSON_DIGEST_MAX_DEPTH, 16, 72),
        (3, 12, 56),
        (2, 10, 40),
        (2, 6, 28),
        (1, 8, 24),
    ):
        summarized = _summarize_json_node(
            parsed,
            depth=0,
            max_depth=max_depth,
            max_keys=max_keys,
            max_str=max_str,
        )
        digest = json.dumps(summarized, ensure_ascii=False, separators=(",", ":"))
        if len(digest.encode("utf-8")) <= JSON_DIGEST_OUTPUT_MAX_BYTES:
            return digest
    return None


def is_data_blob_guard_enabled() -> bool:
    """Instant kill-switch `CHIMERA_DATA_BLOB_GUARD=0` disables PreToolUse data-blob blocking."""
    return str(os.environ.get("CHIMERA_DATA_BLOB_GUARD", "1")).strip().lower() not in (
        "0", "false", "no", "off",
    )


def _is_data_blob_path(path: Path) -> bool:
    low = path.name.lower()
    if low.endswith(_DATA_BLOB_MULTI_SUFFIXES):
        return True
    return path.suffix.lower() in _DATA_BLOB_EXTS


def _parse_optional_int(args: dict[str, Any], *keys: str) -> int | None:
    for k in keys:
        val = args.get(k)
        if val is None or isinstance(val, bool):
            continue
        try:
            return int(val)
        except (TypeError, ValueError):
            continue
    return None


def _estimate_read_slice_bytes(
    target: Path,
    file_size: int,
    *,
    start_line: int | None,
    end_line: int | None,
    byte_offset: int | None,
) -> tuple[int, bool]:
    """Estimate bytes a `read_file`/`view_file` call will inject into context (< 0.5 ms).

    Returns `(estimated_bytes, allowed_small_probe)`.
    Uses bounded head reads + a single mid-file seek sample so files with tiny metadata
    headers (e.g. L1-7 short header, L8+ multi-KB JSON records) cannot fool the estimator.
    """
    # Explicit small ByteOffset probe (e.g. bounded offset <= 16 KB) is allowed.
    if byte_offset is not None and 0 < byte_offset <= DATA_BLOB_MAX_RETURN_BYTES:
        rem = max(0, file_size - byte_offset)
        return (min(rem, DATA_BLOB_TINY_PROBE_MAX_BYTES), True)

    s_line = max(1, start_line if start_line is not None else 1)
    e_line = end_line
    if e_line is not None and e_line < s_line:
        e_line = s_line
    line_span = (e_line - s_line + 1) if e_line is not None else None

    # 1) Tiny header probe (<= 15 lines near top): verify actual bytes <= 8 KB.
    if (
        s_line <= DATA_BLOB_TINY_PROBE_MAX_LINES
        and e_line is not None
        and line_span is not None
        and line_span <= DATA_BLOB_TINY_PROBE_MAX_LINES
    ):
        probe_cap = DATA_BLOB_MAX_RETURN_BYTES + 256
        slice_bytes = 0
        exceeded_cap = False
        try:
            with target.open("rb") as fh:
                for lno in range(1, e_line + 1):
                    chunk = fh.readline(probe_cap)
                    if not chunk:
                        break
                    if lno >= s_line:
                        slice_bytes += len(chunk)
                        if slice_bytes > DATA_BLOB_MAX_RETURN_BYTES:
                            exceeded_cap = True
                            break
                        if len(chunk) >= probe_cap and not chunk.endswith(b"\n"):
                            exceeded_cap = True
                            break
        except OSError:
            return (0, True)
        if not exceeded_cap and slice_bytes <= DATA_BLOB_TINY_PROBE_MAX_BYTES:
            return (slice_bytes, True)
        if not exceeded_cap and slice_bytes <= DATA_BLOB_MAX_RETURN_BYTES:
            return (slice_bytes, False)
        return (min(file_size, max(slice_bytes, DATA_BLOB_MAX_RETURN_BYTES + 1)), False)

    # 2) Top-of-file range (StartLine == 1, explicit EndLine > 15): exact bounded prefix read.
    if s_line == 1 and e_line is not None:
        acc = 0
        lines_read = 0
        exceeded = False
        try:
            with target.open("rb") as fh:
                for lno in range(1, e_line + 1):
                    chunk = fh.readline(DATA_BLOB_MAX_RETURN_BYTES + 256)
                    if not chunk:
                        break
                    lines_read = lno
                    acc += len(chunk)
                    if acc > DATA_BLOB_MAX_RETURN_BYTES:
                        exceeded = True
                        break
                    if len(chunk) >= DATA_BLOB_MAX_RETURN_BYTES + 256 and not chunk.endswith(b"\n"):
                        exceeded = True
                        break
        except OSError:
            return (0, True)
        if not exceeded:
            return (acc, False)
        extrap = int(acc * (float(e_line) / float(max(1, lines_read))))
        return (min(file_size, max(acc, extrap)), False)

    # 3) Unbounded read from StartLine == 1 (no EndLine) on > 64 KB blob -> full file / max chunk.
    if s_line == 1 and e_line is None:
        return (file_size, False)

    # 4) Deep/mid-file slice (StartLine > 1) or open-ended slice from StartLine > 1:
    # Sample BOTH 4 KB head AND 8 KB mid-file to get robust bytes-per-line estimate in < 0.2 ms.
    try:
        with target.open("rb") as fh:
            head = fh.read(4096)
            mid_off = max(0, (file_size // 2) - 4096)
            fh.seek(mid_off)
            mid = fh.read(8192)
    except OSError:
        return (0, True)

    head_nl = head.count(b"\n")
    mid_nl = mid.count(b"\n")
    if head_nl == 0 and mid_nl == 0:
        # Single-line minified blob (e.g. minified JSON/JS/CSS)
        return (file_size, False)

    head_bpl = (len(head) / float(max(1, head_nl))) if head else 0.0
    if mid_nl >= 2:
        first_nl = mid.find(b"\n")
        last_nl = mid.rfind(b"\n")
        inner_len = max(1, last_nl - first_nl)
        mid_bpl = inner_len / float(max(1, mid_nl - 1))
    else:
        mid_bpl = (len(mid) / float(max(1, mid_nl))) if mid else head_bpl

    bpl = max(head_bpl, mid_bpl, 1.0)
    if line_span is not None:
        est = min(file_size, int(round(line_span * bpl)))
        is_tiny = (
            line_span <= DATA_BLOB_TINY_PROBE_MAX_LINES
            and est <= DATA_BLOB_TINY_PROBE_MAX_BYTES
        )
        return (est, is_tiny)

    total_est_lines = max(1, int(file_size / bpl))
    rem_lines = max(1, min(800, total_est_lines - s_line + 1))
    est = min(file_size, int(round(rem_lines * bpl)))
    return (est, False)

_HARD_SIGNAL_LINE_RE = re.compile(
    r"(?i)(?:traceback \(most recent call last\):|"
    r"\b(?:assertionerror|syntaxerror|typeerror|valueerror|keyerror|attributeerror|"
    r"importerror|modulenotfounderror|indexerror|nameerror|runtimeerror|oserror|"
    r"filenotfounderror|permissionerror|timeouterror|zerodivisionerror|memoryerror|"
    r"error\[e\d+\]|cs\d{4}|edquot|winerror\s*\d+|panicked at|fatal error|segfault)\b|"
    r"^\s*(?:e\s{2,}|fail(?:ed|ure)?\b|error\b|===+\s*(?:failures|errors|short test summary))|"
    r"\b(?:expected|actual)\s*[:=]|"
    r"\bexit(?:_code| code)?\s*[:=]\s*[1-9]\d*\b|"
    r"returned non-zero exit status|"
    r"command exited with code [1-9]\d*)"
)
_STACK_FRAME_RE = re.compile(
    r"^\s*(?:File \"[^\"]+\", line \d+|at\s+\S+\s+\([^)]+:\d+|-->\s+\S+:\d+:\d+|\^\^+|\|\s+\^)"
)
_SUMMARY_TAIL_RE = re.compile(
    r"(?i)(?:\b\d+\s+(?:failed|passed|errors?|skipped)\b|ran\s+\d+\s+tests?|test result:|exit(?:_code|\s+code)?\s*[:=])"
)
_LOW_SURPRISE_LINE_RE = re.compile(
    r"(?i)^\s*(?:ok\b|pass(?:ed)?\b|\.{3,}|compiling\s+|downloading\s+|fetched\s+|"
    r"[\w./:-]+\s+\.\.\.\s*ok\s*$|\[\s*\d+%\]|^\s*$)"
)


def is_strict_preinvocation_hygiene_enabled() -> bool:
    """Model-agnostic prompt-cache hygiene (default ON; set CHIMERA_STRICT_PREINVOCATION_HYGIENE=0 to revert)."""
    val = str(os.environ.get("CHIMERA_STRICT_PREINVOCATION_HYGIENE", "1")).strip().lower()
    return val not in ("0", "false", "no", "off")


def is_birth_time_diet_enabled() -> bool:
    """Signal-preserving >4KB PostToolUse output compaction (default ON; CHIMERA_BIRTH_TIME_DIET=0 to disable)."""
    val = str(os.environ.get("CHIMERA_BIRTH_TIME_DIET", "1")).strip().lower()
    return val not in ("0", "false", "no", "off")


def birth_time_diet_threshold_bytes() -> int:
    raw = str(os.environ.get("CHIMERA_OUTPUT_DIET_BYTES", "")).strip()
    if raw:
        try:
            return max(512, int(raw))
        except ValueError:
            pass
    return BIRTH_TIME_DIET_THRESHOLD_BYTES


def compact_signal_preserving_output(
    text: str,
    *,
    exit_code: int | None = None,
    max_chars: int = 2400,
    max_lines: int = 44,
) -> dict[str, Any]:
    """Compact verbose tool/test output while 100% preserving errors, stack traces, diffs, and exit code."""
    raw = str(text or "")
    raw_bytes = len(raw.encode("utf-8", errors="replace"))
    lines = raw.splitlines()
    n = len(lines)
    budget = max(320, int(max_chars))

    if raw_bytes <= budget and n <= max_lines:
        return {
            "compacted": False,
            "text": raw,
            "raw_bytes": raw_bytes,
            "compacted_bytes": raw_bytes,
            "saved_bytes": 0,
            "saved_pct": 0.0,
            "lines_in": n,
            "lines_kept": n,
            "lines_folded": 0,
            "signal_lines_preserved": 0,
            "exit_code": exit_code,
        }

    # Structured 7-kind birth-time distillation for clean JSON/HTML/Table/Diff outputs
    if exit_code in (None, 0) and raw_bytes > budget:
        try:
            from ..platform.smart_digest import smart_digest as _smart_digest

            sd = _smart_digest(raw, budget_bytes=budget)
            if sd.get("kind") in ("json", "html", "table", "diff") and sd.get("compressed") and sd["bytes_after"] < raw_bytes:
                comp_txt = str(sd["text"])
                comp_bytes = int(sd["bytes_after"])
                saved = max(0, raw_bytes - comp_bytes)
                kept_n = len(comp_txt.splitlines())
                return {
                    "compacted": True,
                    "text": comp_txt,
                    "raw_bytes": raw_bytes,
                    "compacted_bytes": comp_bytes,
                    "saved_bytes": saved,
                    "saved_pct": round((saved / max(1, raw_bytes)) * 100.0, 1),
                    "lines_in": n,
                    "lines_kept": kept_n,
                    "lines_folded": max(0, n - kept_n),
                    "signal_lines_preserved": kept_n,
                    "digest_kind": str(sd["kind"]),
                    "exit_code": exit_code,
                }
        except Exception:
            pass

    # Priority 1: Hard errors, stack-trace blocks, assertion diffs, and failure summaries (NEVER dropped!)
    hard_idx: set[int] = set()
    tb_window = 0
    for idx, ln in enumerate(lines):
        if "Traceback (most recent call last):" in ln or re.match(r"^\s*(?:====+\s*(?:FAILURES|ERRORS)|FAIL:|ERROR:)", ln):
            tb_window = 18
        if _HARD_SIGNAL_LINE_RE.search(ln):
            hard_idx.add(idx)
            # Keep 1 line before and up to 4 lines after a hard signal for context/diff continuity
            if idx > 0:
                hard_idx.add(idx - 1)
            for off in range(1, 5):
                if idx + off < n:
                    hard_idx.add(idx + off)
        elif _STACK_FRAME_RE.search(ln):
            hard_idx.add(idx)
            if idx + 1 < n:
                hard_idx.add(idx + 1)
        elif tb_window > 0:
            hard_idx.add(idx)
            tb_window -= 1
            if not ln.strip():
                tb_window = min(tb_window, 2)
        elif _SUMMARY_TAIL_RE.search(ln):
            hard_idx.add(idx)

    # Priority 2: Head (first 2 lines) and Tail (last 6 lines)
    anchor_idx: set[int] = set()
    for idx in range(min(2, n)):
        anchor_idx.add(idx)
    for idx in range(max(0, n - 6), n):
        anchor_idx.add(idx)

    keep_idx = set(hard_idx) | set(anchor_idx)

    # Priority 3: Fill remaining line budget with novel non-boilerplate lines (skip repetitive passing lines)
    if len(keep_idx) < max_lines:
        seen_norm: set[str] = set()
        for idx, ln in enumerate(lines):
            if idx in keep_idx:
                continue
            stripped = ln.strip()
            if not stripped or _LOW_SURPRISE_LINE_RE.search(ln):
                continue
            norm = re.sub(r"\b\d+(?:\.\d+)?\b", "#", stripped)[:80]
            if norm in seen_norm:
                continue
            seen_norm.add(norm)
            keep_idx.add(idx)
            if len(keep_idx) >= max_lines:
                break

    # If still over max_lines, prioritize hard_idx + tail over early anchors
    if len(keep_idx) > max_lines:
        tail_set = set(range(max(0, n - 6), n))
        priority_sorted = sorted(
            keep_idx,
            key=lambda i: (
                0 if i in hard_idx else (1 if i in tail_set else 2),
                -i if i in hard_idx else i,
            ),
        )
        keep_idx = set(priority_sorted[:max_lines])

    def _render(chosen: set[int]) -> str:
        ordered = sorted(chosen)
        out_l: list[str] = []
        prev = -1
        for i in ordered:
            if prev >= 0 and i > prev + 1:
                out_l.append(f"... [{i - prev - 1} low-surprise lines folded] ...")
            elif prev < 0 and i > 0:
                out_l.append(f"... [{i} leading lines folded] ...")
            out_l.append(lines[i][:260])
            prev = i
        if prev >= 0 and prev < n - 1:
            out_l.append(f"... [{n - 1 - prev} trailing lines folded] ...")
        body = "\n".join(out_l)
        if exit_code is not None and f"exit={exit_code}" not in body.lower() and f"exit_code={exit_code}" not in body.lower():
            body = f"{body}\n[exit_code={exit_code}]" if body else f"[exit_code={exit_code}]"
        return body

    compacted_text = _render(keep_idx)

    # Enforce byte/char budget by shedding non-hard lines first so hard errors/tracebacks survive intact
    if len(compacted_text) > budget:
        non_hard = sorted(i for i in keep_idx if i not in hard_idx and i < n - 3)
        trimmed_set = set(keep_idx)
        for drop_i in non_hard:
            trimmed_set.discard(drop_i)
            compacted_text = _render(trimmed_set)
            if len(compacted_text) <= budget:
                keep_idx = trimmed_set
                break
        if len(compacted_text) > budget:
            # Keep hard-signal tail + explicit exit_code within budget
            footer = f"\n[exit_code={exit_code}]" if exit_code is not None else ""
            head_keep = max(120, (budget - len(footer) - 40) // 2)
            tail_keep = max(120, budget - len(footer) - 40 - head_keep)
            compacted_text = (
                compacted_text[:head_keep].rstrip()
                + "\n... [middle clipped; full raw preserved] ...\n"
                + compacted_text[-tail_keep:].lstrip()
                + footer
            )[:budget]

    comp_bytes = len(compacted_text.encode("utf-8", errors="replace"))
    saved_bytes = max(0, raw_bytes - comp_bytes)
    saved_pct = round((saved_bytes / float(max(1, raw_bytes))) * 100.0, 1)
    return {
        "compacted": True,
        "text": compacted_text,
        "raw_bytes": raw_bytes,
        "compacted_bytes": comp_bytes,
        "saved_bytes": saved_bytes,
        "saved_pct": saved_pct,
        "lines_in": n,
        "lines_kept": len(keep_idx),
        "lines_folded": max(0, n - len(keep_idx)),
        "signal_lines_preserved": len(hard_idx & keep_idx),
        "exit_code": exit_code,
    }

_UNSUPPORTED_SELECT_STRING_FLAGS = frozenset({
    "-context", "-notmatch", "-raw", "-list", "-quiet", "-allmatches",
    "-encoding", "-exclude", "-include", "-inputobject", "-stream", "-culture",
})
_SUPPORTED_RG_GREP_FLAGS = frozenset({"-n", "--line-number", "-i", "--ignore-case", "-f", "--fixed-strings", "-e", "--extended-regexp", "-r", "-R", "-h", "-H"})


def _scan_big_code_files(
    repo_p: Path,
    *,
    max_depth: int = 3,
    max_results: int = 5,
    max_walk: int = 350,
) -> list[tuple[str, int]]:
    """Bounded <8ms BFS scan surfacing large code files (>40KiB / ~800L) in SessionStart."""
    if not repo_p.is_dir():
        return []
    found: list[tuple[int, str]] = []
    q: collections.deque[tuple[Path, int]] = collections.deque([(repo_p, 0)])
    visited = 0
    try:
        root_res = repo_p.resolve()
    except OSError:
        root_res = repo_p
    while q and visited < max_walk:
        cur, depth = q.popleft()
        try:
            with os.scandir(cur) as it:
                for ent in it:
                    visited += 1
                    if visited > max_walk:
                        break
                    name = ent.name
                    if name.startswith(".") or name in _BIG_FILE_SKIP_DIRS:
                        continue
                    try:
                        if ent.is_dir(follow_symlinks=False):
                            if depth < max_depth:
                                q.append((Path(ent.path), depth + 1))
                            continue
                        if not ent.is_file(follow_symlinks=False):
                            continue
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in _CODE_EXTS:
                            continue
                        sz = ent.stat(follow_symlinks=False).st_size
                        if sz >= _BIG_FILE_BYTES_THRESHOLD:
                            rel = Path(ent.path).resolve().relative_to(root_res).as_posix()
                            found.append((sz, rel))
                    except OSError:
                        continue
        except OSError:
            continue
    found.sort(key=lambda t: (-t[0], t[1]))
    return [(rel, max(1, int(round(sz / 1024.0)))) for sz, rel in found[:max_results]]


def _format_compact_symbol_map(
    rel: str,
    outline: dict[str, Any],
    *,
    max_syms: int = 28,
    max_chars: int = 850,
) -> str:
    """Build a compact `sym@Lline` map for files exceeding read_file's 800-line slice cap."""
    syms = list(outline.get("symbols") or [])
    total_lines = int(outline.get("lines") or 0)
    if not syms:
        return ""
    classes = [s for s in syms if str(s.get("kind") or "").lower() in ("class", "interface", "struct", "enum")]
    others = [s for s in syms if s not in classes]
    ordered = classes[:10] + others[: max(0, max_syms - min(10, len(classes)))]
    ordered.sort(key=lambda s: int(s.get("start_line") or 0))
    prefix = f"{rel} ({total_lines}L, {len(syms)} syms): "
    items: list[str] = []
    used = len(prefix)
    for s in ordered:
        name = str(s.get("name") or "").strip()
        line = int(s.get("start_line") or 0)
        if not name or line <= 0:
            continue
        kind = str(s.get("kind") or "").lower()
        tag = f"class {name}@L{line}" if kind in ("class", "interface", "struct") else f"{name}@L{line}"
        add_len = len(tag) + (2 if items else 0)
        if used + add_len > max_chars:
            break
        items.append(tag)
        used += add_len
    if not items:
        return ""
    suffix = f" (+{len(syms) - len(items)} more)" if len(syms) > len(items) else ""
    return prefix + ", ".join(items) + suffix


def _has_unquoted_shell_ops(s: str) -> bool:
    """Detect pipes, redirects, or subshell expansion outside single/double quotes."""
    in_sq = False
    in_dq = False
    n = len(s)
    i = 0
    while i < n:
        ch = s[i]
        if in_sq:
            if ch == "'":
                if i + 1 < n and s[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == "`" or (ch == "$" and i + 1 < n and s[i + 1] == "("):
                return True
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "'":
            in_sq = True
        elif ch == '"':
            in_dq = True
        elif ch in ("|", ">", "<", "`"):
            return True
        elif ch == "&" and i + 1 < n and s[i + 1] == "&":
            return True
        elif ch == "$" and i + 1 < n and s[i + 1] == "(":
            return True
        i += 1
    return in_sq or in_dq


def _split_statements_quote_aware(s: str) -> list[str]:
    """Split shell statements on unquoted `;` or newlines."""
    out: list[str] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_sq:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and s[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                in_sq = False
        elif in_dq:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(s[i + 1])
                i += 2
                continue
            if ch == '"':
                in_dq = False
        else:
            if ch == "'":
                in_sq = True
                buf.append(ch)
            elif ch == '"':
                in_dq = True
                buf.append(ch)
            elif ch in (";", "\n", "\r"):
                stmt = "".join(buf).strip()
                if stmt:
                    out.append(stmt)
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def _tokenize_ps_args(s: str) -> list[str]:
    """Lightweight quote-preserving tokenizer for PowerShell / CLI search commands."""
    tokens: list[str] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_sq:
            if ch == "'":
                if i + 1 < n and s[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                in_sq = False
            else:
                buf.append(ch)
        elif in_dq:
            if ch == "\\" and i + 1 < n and s[i + 1] in ('"', "\\"):
                buf.append(s[i + 1])
                i += 2
                continue
            if ch == '"':
                in_dq = False
            else:
                buf.append(ch)
        else:
            if ch == "'":
                in_sq = True
            elif ch == '"':
                in_dq = True
            elif ch.isspace():
                if buf:
                    tokens.append("".join(buf))
                    buf = []
            else:
                buf.append(ch)
        i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens


def _parse_readonly_search_cmd(cmd: str, default_ws: str) -> dict[str, Any] | None:
    """Safely parse pure read-only Select-String / rg / grep commands for instant in-RAM execution.

    Returns None on ANY unsupported flag, pipe, redirect, or ambiguous construct (100% safe fallback).
    """
    raw = str(cmd or "").strip()
    if not raw or len(raw) > 2400 or _has_unquoted_shell_ops(raw):
        return None
    stmts = _split_statements_quote_aware(raw)
    if not stmts or len(stmts) > 4:
        return None

    base_dir = Path(default_ws).expanduser() if default_ws else None
    for prefix in stmts[:-1]:
        if re.match(r"(?i)^\$ErrorActionPreference\s*=\s*['\"]?(?:Stop|Continue|SilentlyContinue)['\"]?$", prefix):
            continue
        m_cd = re.match(r"(?i)^(?:Set-Location|cd|sl)(?:\s+-Path)?\s+(.+)$", prefix)
        if m_cd:
            toks = _tokenize_ps_args(m_cd.group(1).strip())
            if len(toks) != 1:
                return None
            cand = Path(toks[0]).expanduser()
            if not cand.is_absolute() and base_dir is not None:
                cand = base_dir / cand
            base_dir = cand
            continue
        return None

    if base_dir is None or not base_dir.is_dir():
        return None

    last = stmts[-1]
    tokens = _tokenize_ps_args(last)
    if len(tokens) < 3:
        return None
    head = tokens[0].lower()

    if head in ("select-string", "sls"):
        path_specs: list[str] = []
        pattern = ""
        case_sensitive = False
        literal = False
        i = 1
        while i < len(tokens):
            t = tokens[i]
            tl = t.lower()
            if tl in _UNSUPPORTED_SELECT_STRING_FLAGS:
                return None
            if tl in ("-path", "-literalpath"):
                i += 1
                while i < len(tokens) and not tokens[i].startswith("-"):
                    for part in tokens[i].split(","):
                        sp = part.strip().strip("'\"")
                        if sp:
                            path_specs.append(sp)
                    i += 1
                continue
            if tl == "-pattern":
                if i + 1 >= len(tokens):
                    return None
                pattern = tokens[i + 1]
                i += 2
                continue
            if tl == "-casesensitive":
                case_sensitive = True
                i += 1
                continue
            if tl == "-simplematch":
                literal = True
                i += 1
                continue
            if tl.startswith("-"):
                return None
            if not pattern:
                pattern = t
            else:
                for part in t.split(","):
                    sp = part.strip()
                    if sp:
                        path_specs.append(sp)
            i += 1
        if not pattern or not path_specs:
            return None
        return {
            "tool": "select-string",
            "base_dir": base_dir,
            "path_specs": path_specs,
            "pattern": pattern,
            "case_sensitive": case_sensitive,
            "literal": literal,
        }

    if head in ("rg", "grep"):
        case_sensitive = True
        literal = False
        pos: list[str] = []
        for t in tokens[1:]:
            if t.startswith("-"):
                if t in ("-i", "--ignore-case"):
                    case_sensitive = False
                elif t in ("-F", "--fixed-strings"):
                    literal = True
                elif t.lower() in _SUPPORTED_RG_GREP_FLAGS or re.fullmatch(r"-[niFErH]+", t):
                    if "i" in t:
                        case_sensitive = False
                    if "F" in t:
                        literal = True
                else:
                    return None
            else:
                pos.append(t)
        if not pos:
            return None
        pattern = pos[0]
        path_specs = pos[1:] if len(pos) > 1 else ["."]
        return {
            "tool": head,
            "base_dir": base_dir,
            "path_specs": path_specs,
            "pattern": pattern,
            "case_sensitive": case_sensitive,
            "literal": literal,
        }

    return None


def _execute_inram_search(
    spec: dict[str, Any],
    *,
    ghost_ring: Any = None,
    max_files: int = 600,
    max_matches: int = 35,
    max_output_chars: int = 2900,
) -> dict[str, Any] | None:
    """Execute a parsed read-only regex search in RAM (warming GhostReadRing ONLY for matched files)."""
    t0 = time.perf_counter()
    base_dir: Path = spec["base_dir"].resolve()
    raw_pat = str(spec.get("pattern") or "")
    if not raw_pat:
        return None
    flags = 0 if spec.get("case_sensitive") else re.IGNORECASE
    try:
        rx = re.compile(re.escape(raw_pat) if spec.get("literal") else raw_pat, flags)
    except re.error:
        return None

    files: list[Path] = []
    seen: set[str] = set()
    for pspec in spec.get("path_specs") or []:
        norm_spec = str(pspec).replace("\\", "/").strip()
        if not norm_spec or ".." in Path(norm_spec).parts:
            return None
        cand_list: list[Path] = []
        if any(ch in norm_spec for ch in ("*", "?", "[")):
            try:
                cand_list = sorted(base_dir.glob(norm_spec))
            except Exception:
                return None
        else:
            p = Path(norm_spec)
            p = p if p.is_absolute() else (base_dir / p)
            if p.is_file():
                cand_list = [p]
            elif p.is_dir():
                for root, dirs, fnames in os.walk(p):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _BIG_FILE_SKIP_DIRS]
                    for fn in sorted(fnames):
                        cand_list.append(Path(root) / fn)
                        if len(cand_list) >= max_files:
                            break
                    if len(cand_list) >= max_files:
                        break
        for c in cand_list:
            try:
                rc = c.resolve()
            except OSError:
                continue
            if not rc.is_file():
                continue
            key = str(rc).lower() if os.name == "nt" else str(rc)
            if key in seen:
                continue
            seen.add(key)
            files.append(rc)
            if len(files) >= max_files:
                break
        if len(files) >= max_files:
            break

    if not files:
        return None

    hits: list[str] = []
    matched_coords: dict[str, list[int]] = {}
    matched_abs: list[str] = []
    total_matches = 0
    files_scanned = 0
    # Avoid N SQLite WAL commits on cold bulk glob scans: use GhostReadRing directly only on <=12 targeted files,
    # otherwise scan via fast OS page cache and passively ingest ONLY matched files at the end.
    use_ring_read = ghost_ring is not None and len(files) <= 12
    for fp in files:
        try:
            st = fp.stat()
            if st.st_size > 1_500_000:
                continue
        except OSError:
            continue
        raw_bytes: bytes | None = None
        if use_ring_read:
            try:
                raw_bytes, _meta = ghost_ring.get_or_read(str(fp))
            except Exception:
                raw_bytes = None
        if raw_bytes is None:
            try:
                raw_bytes = fp.read_bytes()
            except OSError:
                continue
        if b"\x00" in raw_bytes[:4096]:
            continue
        files_scanned += 1
        try:
            rel = fp.relative_to(base_dir).as_posix()
        except ValueError:
            rel = fp.name
        text = raw_bytes.decode("utf-8", errors="replace")
        file_had_match = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            if rx.search(line):
                total_matches += 1
                file_had_match = True
                matched_coords.setdefault(rel, [])
                if len(matched_coords[rel]) < 12:
                    matched_coords[rel].append(lineno)
                if len(hits) < max_matches:
                    snippet = line.strip()[:150]
                    hits.append(f"{rel}:{lineno}: {snippet}")
        if file_had_match and len(matched_abs) < 6:
            matched_abs.append(str(fp))

    if ghost_ring is not None and not use_ring_read and matched_abs:
        try:
            ghost_ring.ingest_paths(matched_abs, source="hook:inram_search")
        except Exception:
            pass

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    header = (
        f"[CHIMERA IN-RAM SEARCH: {total_matches} matches (showing {len(hits)}) in {files_scanned} files, {elapsed_ms}ms | "
        f"TIP: use read_file(StartLine,EndLine) or chimera_surgical_bundle]"
    )
    out_lines = [header]
    used = len(header)
    for h in hits:
        if used + len(h) + 1 > max_output_chars:
            out_lines.append(f"... ({total_matches - (len(out_lines) - 1)} more matches truncated)")
            break
        out_lines.append(h)
        used += len(h) + 1
    return {
        "ok": True,
        "files_scanned": files_scanned,
        "total_matches": total_matches,
        "shown": len(hits),
        "elapsed_ms": elapsed_ms,
        "matched_coords": matched_coords,
        "output": "\n".join(out_lines),
    }


def _build_inram_search_overwrite(args: dict[str, Any], output_text: str) -> dict[str, str] | None:
    """Emit a safe, zero-disk-scan PreToolUse.overwrite command printing Chimera's in-RAM search result."""
    key = _detect_command_arg_key(args)
    if not key:
        return None
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(output_text or "").replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = cleaned[:3100]
    if os.name == "nt":
        escaped = cleaned.replace("'", "''")
        return {key: f"Write-Output '{escaped}'"}
    escaped = cleaned.replace("'", "'\"'\"'")
    return {key: f"printf '%s\\n' '{escaped}'"}


def _parse_readonly_fs_cmd(cmd: str, default_ws: str) -> dict[str, Any] | None:
    """Safely parse pure read-only Get-Content/cat/Get-ChildItem/ls/dir inside workspace."""
    raw = str(cmd or "").strip()
    if not raw or len(raw) > 1000 or _has_unquoted_shell_ops(raw):
        return None
    if not default_ws or not Path(default_ws).is_dir():
        return None
    tokens = _tokenize_ps_args(raw)
    if not tokens:
        return None
    head = tokens[0].lower()
    base = Path(default_ws).resolve()

    if head in ("get-content", "gc", "cat"):
        target = ""
        first_n: int | None = None
        tail_n: int | None = None
        i = 1
        while i < len(tokens):
            t = tokens[i]
            tl = t.lower()
            if tl in ("-path", "-literalpath") and i + 1 < len(tokens):
                target = tokens[i + 1]
                i += 2
            elif tl in ("-totalcount", "-first", "-head") and i + 1 < len(tokens):
                try:
                    first_n = max(1, min(200, int(tokens[i + 1])))
                except ValueError:
                    return None
                i += 2
            elif tl in ("-tail", "-last") and i + 1 < len(tokens):
                try:
                    tail_n = max(1, min(200, int(tokens[i + 1])))
                except ValueError:
                    return None
                i += 2
            elif tl in ("-raw",):
                i += 1
            elif tl.startswith("-"):
                return None
            elif not target:
                target = t
                i += 1
            else:
                return None
        if not target or any(ch in target for ch in ("*", "?", "[")):
            return None
        p = Path(target).expanduser()
        if not p.is_absolute():
            p = base / p
        try:
            rp = p.resolve(strict=True)
        except OSError:
            return None
        if not rp.is_file() or (rp != base and base not in rp.parents):
            return None
        return {"op": "read", "path": rp, "base": base, "first_n": first_n, "tail_n": tail_n}

    if head in ("get-childitem", "gci", "ls", "dir"):
        target = "."
        names_only = False
        files_only = False
        dirs_only = False
        i = 1
        while i < len(tokens):
            t = tokens[i]
            tl = t.lower()
            if tl in ("-path", "-literalpath") and i + 1 < len(tokens):
                target = tokens[i + 1]
                i += 2
            elif tl in ("-name", "-1"):
                names_only = True
                i += 1
            elif tl == "-file":
                files_only = True
                i += 1
            elif tl == "-directory":
                dirs_only = True
                i += 1
            elif tl.startswith("-"):
                return None
            elif target == ".":
                target = t
                i += 1
            else:
                return None
        if any(ch in target for ch in ("*", "?", "[")):
            return None
        p = Path(target).expanduser()
        if not p.is_absolute():
            p = base / p
        try:
            rp = p.resolve(strict=True)
        except OSError:
            return None
        if not rp.is_dir() or (rp != base and base not in rp.parents):
            return None
        return {"op": "list", "path": rp, "base": base, "names_only": names_only, "files_only": files_only, "dirs_only": dirs_only}

    return None


def _execute_inram_fs_cmd(spec: dict[str, Any]) -> dict[str, Any] | None:
    """Execute validated read-only Get-Content / Get-ChildItem in < 2 ms without disk scan storm."""
    t0 = time.perf_counter()
    op = spec.get("op")
    rp: Path = spec["path"]
    try:
        if op == "read":
            st = rp.stat()
            if st.st_size > 262_144:
                return None
            lines = rp.read_text(encoding="utf-8", errors="replace").splitlines()
            if spec.get("first_n"):
                lines = lines[: int(spec["first_n"])]
            elif spec.get("tail_n"):
                lines = lines[-int(spec["tail_n"]) :]
            else:
                lines = lines[:120]
            out = "\n".join(lines)[:2900]
            return {"ok": True, "op": "read", "output": out, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
        if op == "list":
            entries = sorted(rp.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            rows: list[str] = []
            for e in entries[:120]:
                if spec.get("files_only") and not e.is_file():
                    continue
                if spec.get("dirs_only") and not e.is_dir():
                    continue
                if spec.get("names_only"):
                    rows.append(e.name)
                else:
                    tag = "d" if e.is_dir() else "f"
                    sz = e.stat().st_size if e.is_file() else 0
                    rows.append(f"[{tag}] {e.name}" + (f" ({sz}B)" if tag == "f" else "/"))
            return {"ok": True, "op": "list", "output": "\n".join(rows)[:2900], "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}
    except OSError:
        return None
    return None


def _sanitize_inject_steps(steps: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list):
        return []
    clean: list[dict[str, Any]] = []
    for item in steps:
        if not isinstance(item, dict):
            continue
        sub = {k: v for k, v in item.items() if k in _VALID_INJECT_STEP_KEYS}
        if not sub:
            continue
        if "systemMessage" in sub:
            sm = sub["systemMessage"]
            if isinstance(sm, str):
                sm_text = sm
            elif isinstance(sm, dict):
                sm_text = str(sm.get("systemMessage") or "")
            else:
                continue
            # Antigravity Desktop 2.36.0 `utils.ScrubInternalFields` panics with
            # `type mismatch: cannot convert string to message` whenever `systemMessage.metadata`
            # contains any string map value. Omit `metadata` on strict wire projection and drop
            # empty HUD-only systemMessage steps so hooks never panic.
            if not sm_text.strip():
                continue
            sub["systemMessage"] = {"systemMessage": sm_text}
        clean.append(sub)
    return clean


def project_antigravity_wire(event_name: str, payload: dict[str, Any] | None) -> tuple[dict[str, Any], int]:
    """Project internal HookRouter dict strictly onto Antigravity 2.0 Go protojson schema.

    Returns `(wire_dict, stripped_key_count)` — mathematically preventing protojson unmarshal errors.
    """
    ev = normalize_hook_event(event_name)
    src = payload if isinstance(payload, dict) else {}
    allowed = ANTIGRAVITY_PROTOJSON_FIELDS.get(ev)
    if allowed is None:
        return src, 0

    stripped = sum(1 for k in src.keys() if k not in allowed)

    if ev == "post_tool_use":
        return {}, len(src)

    if ev == "pre_tool_use":
        dec = str(src.get("decision") or "allow").strip().lower()
        if dec not in _VALID_PRE_DECISIONS:
            dec = "allow"
        out: dict[str, Any] = {"decision": dec}
        reason = src.get("reason")
        if isinstance(reason, str) and reason.strip() and dec != "allow":
            out["reason"] = reason.strip()
        po = src.get("permissionOverrides")
        if isinstance(po, list) and po:
            clean_po = [str(x) for x in po if isinstance(x, str) and x.strip()]
            if clean_po:
                out["permissionOverrides"] = clean_po
        ov = src.get("overwrite")
        if isinstance(ov, dict) and ov:
            out["overwrite"] = ov
        return out, stripped

    if ev == "session_start":
        return {"injectSteps": _sanitize_inject_steps(src.get("injectSteps"))}, stripped

    if ev in ("pre_invocation", "post_invocation"):
        out = {"injectSteps": _sanitize_inject_steps(src.get("injectSteps"))}
        tb = str(src.get("terminationBehavior") or "").strip()
        if tb in ("terminate", "force_continue"):
            out["terminationBehavior"] = tb
        elif ev == "post_invocation" and "terminationBehavior" in src:
            out["terminationBehavior"] = ""
        return out, stripped

    if ev == "stop":
        dec = str(src.get("decision") or "").strip().lower()
        if dec == "continue":
            out = {"decision": "continue"}
            reason = src.get("reason")
            if isinstance(reason, str) and reason.strip():
                out["reason"] = reason.strip()
            return out, stripped
        return {}, stripped

    return {k: v for k, v in src.items() if k in allowed}, stripped


def normalize_hook_event(event: str) -> str:
    key = str(event or "").strip().lower()
    return _EVENT_ALIASES.get(key, key)


def _extract_conversation_id(payload: dict[str, Any]) -> str:
    for k in ("conversationId", "conversation_id", "sessionId", "session_id"):
        v = payload.get(k)
        if v:
            return str(v).strip()
    return "default"


def _extract_workspace(payload: dict[str, Any], sessions: OmegaSessionRegistry, cid: str) -> str:
    ws_list = payload.get("workspacePaths") or payload.get("workspace_paths") or payload.get("workspace_roots")
    if isinstance(ws_list, list):
        for item in ws_list:
            s = str(item or "").strip()
            if s and not _is_chimera_release_dir(Path(s)):
                return str(Path(s).expanduser()).replace("\\", "/")
    for k in ("cwd", "repo", "workspace"):
        s = str(payload.get(k) or "").strip()
        if s and not _is_chimera_release_dir(Path(s)):
            return str(Path(s).expanduser()).replace("\\", "/")
    known = sessions.get_workspace(cid)
    return known or ""


def _extract_tool_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tc = payload.get("toolCall") or payload.get("tool_call") or {}
    if (not isinstance(tc, dict) or not tc) and (payload.get("tool_name") or payload.get("toolName")):
        tc = {
            "name": payload.get("tool_name") or payload.get("toolName"),
            "input": payload.get("tool_input") if payload.get("tool_input") is not None else payload.get("arguments"),
        }
    if not isinstance(tc, dict):
        return "", {}
    name = str(tc.get("name") or tc.get("toolName") or tc.get("tool") or "").strip()
    raw_args = tc.get("arguments")
    if raw_args is None:
        raw_args = tc.get("input") if tc.get("input") is not None else tc.get("args")
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            args = parsed if isinstance(parsed, dict) else {"raw": raw_args}
        except Exception:
            args = {"raw": raw_args}
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        args = {}
    return name, args


def _extract_target_paths(args: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for k in ("Path", "path", "TargetFile", "target_file", "file_path", "filePath"):
        v = args.get(k)
        if v and isinstance(v, str):
            paths.append(v.strip())
    edits = args.get("edits")
    if isinstance(edits, list):
        for ed in edits:
            if isinstance(ed, dict) and ed.get("path"):
                paths.append(str(ed["path"]).strip())
    return list(dict.fromkeys(paths))


def _to_rel_path(workspace: str, file_path: str, *, _post_read: _PostReadPaths | None = None) -> str:
    if not file_path:
        return ""
    if workspace:
        try:
            ws_p = _post_read.root if _post_read is not None else Path(workspace).resolve()
            if ws_p is not None:
                fp = Path(file_path)
                if not fp.is_absolute():
                    fp = ws_p / fp
                resolved = _post_read.resolve(fp) if _post_read is not None else fp.resolve()
                return resolved.relative_to(ws_p).as_posix()
        except Exception:
            pass
    return file_path.replace("\\", "/").lstrip("./")


def _extract_command(args: dict[str, Any]) -> str:
    for k in ("CommandLine", "command", "cmd", "command_line", "input"):
        v = args.get(k)
        if v and isinstance(v, str):
            return v.strip()
    return ""


_CODEX_POLL_JSON_PATH_RE = re.compile(
    r"""(?ix)
    (?:['"](?P<qpath>[A-Za-z0-9_./\\:-]*?(?:status|progress|matrix-progress|pilot-review|run-status|state)\.json)['"])
    |
    (?P<bpath>(?:[A-Za-z]:[/\\])?[A-Za-z0-9_./\\-]*?(?:status|progress|matrix-progress|pilot-review|run-status)\.json)
    """
)
_CODEX_POLL_READER_RE = re.compile(
    r"(?i)\b(?:python(?:\.exe|3)?|Get-Content|gc\b|cat\b|type\b|jq\b|ConvertFrom-Json|read_text|json\.load)"
)
_CODEX_MUTATING_CMD_RE = re.compile(
    r"(?i)(?:\bwrite_text\b|\bwrite_bytes\b|open\([^)]*['\"][wa+]['\"]|\bRemove-Item\b|\brm\s+|\bmv\s+|\bgit\s+(?:commit|push|reset|checkout)\b|\bpytest\b|\bdotnet\s+build\b|\bcargo\s+build\b|\bnpm\s+run\b|\bfinish_reviewed_atlas\b|\brun_motion_pilot\b)"
)
_WATCH_PROGRESS_SEM = threading.Semaphore(4)


def _is_codex_status_poll_command(cmd: str) -> bool:
    s = str(cmd or "").strip()
    if not s or len(s) > 2400:
        return False
    if "/v1/omega/watch-progress" in s:
        return False
    if _CODEX_MUTATING_CMD_RE.search(s):
        return False
    return bool(_CODEX_POLL_JSON_PATH_RE.search(s) and _CODEX_POLL_READER_RE.search(s))


def _extract_polled_json_paths(cmd: str) -> list[str]:
    out: list[str] = []
    for m in _CODEX_POLL_JSON_PATH_RE.finditer(str(cmd or "")):
        raw = (m.group("qpath") or m.group("bpath") or "").strip()
        if raw and raw not in out:
            out.append(raw)
    return out[:4]


def _discover_progress_files(root: Path, explicit: list[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[str] = set()
    for p in explicit:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        k = str(rp).lower()
        if k not in seen and rp.is_file():
            seen.add(k)
            files.append(rp)

    # Generic lightweight discovery of sibling *progress*.json files (0 domain hardcoding)
    probe_dirs: list[Path] = [root, root / "reports", root / "public", root / "web" / "public"]
    for pub_base in (root / "public", root / "web" / "public"):
        if pub_base.is_dir():
            try:
                for child in list(pub_base.iterdir())[:8]:
                    if child.is_dir():
                        probe_dirs.append(child)
            except OSError:
                pass
    for d in probe_dirs:
        if len(files) >= 3:
            break
        if not d.is_dir():
            continue
        try:
            for entry in list(d.iterdir())[:16]:
                if entry.is_file() and entry.suffix.lower() == ".json" and "progress" in entry.name.lower():
                    rp = entry.resolve()
                    k = str(rp).lower()
                    if k not in seen:
                        seen.add(k)
                        files.append(rp)
                        if len(files) >= 3:
                            break
        except OSError:
            continue
    return files[:3]


def compact_progress_diet(
    cwd: str,
    target_paths: list[str] | None = None,
    cmd: str = "",
) -> dict[str, Any]:
    """Birth-Time Output Diet: compress verbose status/progress JSONs into <=220 chars (<1ms, 0 domain coupling)."""
    base_dir = Path(cwd) if cwd else Path.cwd()
    raw_candidates = list(target_paths or []) + _extract_polled_json_paths(cmd)
    explicit_paths: list[Path] = []
    primary_rel = ""
    for raw in raw_candidates:
        if not raw:
            continue
        p = Path(raw)
        abs_p = p if p.is_absolute() else (base_dir / p)
        if not primary_rel:
            try:
                primary_rel = str(abs_p.resolve().relative_to(base_dir.resolve())).replace("\\", "/")
            except Exception:
                primary_rel = str(raw).replace("\\", "/")
        explicit_paths.append(abs_p)

    files = _discover_progress_files(base_dir, explicit_paths)
    phase_tokens: list[str] = []
    file_summaries: list[str] = []
    progress_counter = 0

    for fp in files:
        try:
            if fp.stat().st_size > 256 * 1024:
                continue
            data = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue

        bits: list[str] = []
        for sk in ("phase", "state", "status", "stage", "step", "done", "ok"):
            if sk in data and isinstance(data[sk], (str, int, float, bool)):
                val = str(data[sk])[:32]
                phase_tokens.append(f"{fp.name}:{sk}={val}")
                bits.append(f"{sk}={val}")

        for nk in ("collected", "completed", "processed", "done_count", "requested_frames", "expected", "total", "count", "pct"):
            if nk in data:
                v = data[nk]
                if isinstance(v, list):
                    cnt = len(v)
                    phase_tokens.append(f"{fp.name}:{nk}={cnt}")
                    bits.append(f"{nk}={cnt}")
                    progress_counter += cnt
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    bits.append(f"{nk}={v}")
                    if nk in ("collected", "completed", "processed", "done_count", "count"):
                        progress_counter += int(v)

        # Generic nested dict-of-dicts progress map (e.g. {"tasks": {"a": {"phase": ..., "collected": 225, "expected": 1044}}})
        for _top_k, top_v in data.items():
            if not isinstance(top_v, dict) or not (1 <= len(top_v) <= 12):
                continue
            sub_items = [kv for kv in top_v.items() if isinstance(kv[1], dict)]
            if not sub_items:
                continue
            for sub_name, sub_obj in sub_items[:6]:
                ph = sub_obj.get("phase") or sub_obj.get("state") or sub_obj.get("status")
                done_v = sub_obj.get("collected", sub_obj.get("completed", sub_obj.get("done", sub_obj.get("processed"))))
                exp_v = sub_obj.get("expected", sub_obj.get("total", sub_obj.get("requested_frames")))
                if ph is None and done_v is None:
                    continue
                if ph is not None:
                    phase_tokens.append(f"{sub_name}:{ph}")
                if isinstance(done_v, (int, float)) and not isinstance(done_v, bool):
                    progress_counter += int(done_v)
                    if isinstance(exp_v, (int, float)) and not isinstance(exp_v, bool):
                        if int(done_v) >= int(exp_v) > 0:
                            phase_tokens.append(f"{sub_name}:full")
                        seg = f"{sub_name}={int(done_v)}/{int(exp_v)}"
                    else:
                        seg = f"{sub_name}={int(done_v)}"
                    if ph is not None:
                        seg += f"({ph})"
                    bits.append(seg)
                elif ph is not None:
                    bits.append(f"{sub_name}({ph})")

        if bits:
            file_summaries.append(f"{fp.name}: {', '.join(bits[:6])}")

    summary = " | ".join(file_summaries)[:220] if file_summaries else "no_readable_status_json"
    phase_sig = "|".join(phase_tokens) if phase_tokens else "empty"
    return {
        "ok": True,
        "primary_path": primary_rel or (files[0].name if files else ""),
        "files": [str(f).replace("\\", "/") for f in files],
        "phase_sig": phase_sig,
        "progress_counter": progress_counter,
        "summary": summary,
    }


def watch_progress_until_change(
    cwd: str,
    path: str = "",
    *,
    wait_s: float = 60.0,
    min_delta: int = 25,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    """OS-level zero-token blocking progress watcher for `/v1/omega/watch-progress`."""
    bounded_wait = max(0.1, min(300.0, float(wait_s)))
    delta_gate = max(1, int(min_delta))
    targets = [path] if path else None
    t0 = time.monotonic()
    base = compact_progress_diet(cwd, target_paths=targets)

    acquired = _WATCH_PROGRESS_SEM.acquire(blocking=False)
    if not acquired:
        return {
            "ok": True,
            "changed": False,
            "reason": "watcher_cap_immediate",
            "waited_s": 0.0,
            "phase_sig": base["phase_sig"],
            "progress_counter": base["progress_counter"],
            "summary": base["summary"],
            "effortMutationAllowed": False,
        }
    try:
        step_s = min(0.5, max(0.05, bounded_wait / 12.0))
        deadline = t0 + bounded_wait
        cur = base
        while time.monotonic() < deadline:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            sleep_chunk = min(step_s, rem)
            if stop_event is not None:
                if stop_event.wait(timeout=sleep_chunk):
                    break
            else:
                time.sleep(sleep_chunk)
            cur = compact_progress_diet(cwd, target_paths=targets)
            if not base["files"] and cur["files"]:
                return {
                    "ok": True,
                    "changed": True,
                    "reason": "file_appeared",
                    "waited_s": round(time.monotonic() - t0, 3),
                    "phase_sig": cur["phase_sig"],
                    "progress_counter": cur["progress_counter"],
                    "summary": cur["summary"],
                    "effortMutationAllowed": False,
                }
            if cur["phase_sig"] != base["phase_sig"]:
                return {
                    "ok": True,
                    "changed": True,
                    "reason": "phase_changed",
                    "waited_s": round(time.monotonic() - t0, 3),
                    "phase_sig": cur["phase_sig"],
                    "progress_counter": cur["progress_counter"],
                    "summary": cur["summary"],
                    "effortMutationAllowed": False,
                }
            if abs(int(cur["progress_counter"]) - int(base["progress_counter"])) >= delta_gate:
                return {
                    "ok": True,
                    "changed": True,
                    "reason": "delta_reached",
                    "waited_s": round(time.monotonic() - t0, 3),
                    "phase_sig": cur["phase_sig"],
                    "progress_counter": cur["progress_counter"],
                    "summary": cur["summary"],
                    "effortMutationAllowed": False,
                }
        return {
            "ok": True,
            "changed": False,
            "reason": "timeout",
            "waited_s": round(time.monotonic() - t0, 3),
            "phase_sig": cur["phase_sig"],
            "progress_counter": cur["progress_counter"],
            "summary": cur["summary"],
            "effortMutationAllowed": False,
        }
    finally:
        _WATCH_PROGRESS_SEM.release()


_CODEX_SHELL_TOOL_NAMES = frozenset({"Bash", "bash", "exec_command", "shell", "shell_command", "powershell", "pwsh"})


def _codex_probe_body(event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    args = payload.get("tool_input")
    tname = str(payload.get("tool_name") or "").strip()
    if tname not in _CODEX_SHELL_TOOL_NAMES or not isinstance(args, dict):
        return None
    cmd = args.get("command") if isinstance(args.get("command"), str) else args.get("cmd")
    if isinstance(cmd, str) and event == "pre_tool_use" and os.environ.get("CHIMERA_OAUTH_DIODE", "1") != "0":
        viol = detect_reverse_oauth_violation(cmd, caller_source="codex")
        if viol.get("violated"):
            cwd_v = str(args.get("workdir") or payload.get("cwd") or os.getcwd())
            sess_v = str(payload.get("session_id") or "codex")
            return {
                "cwd": cwd_v,
                "conversationId": sess_v,
                "callerSource": "codex",
                "toolCall": {"name": "bash", "arguments": {"command": cmd}},
            }
    if isinstance(cmd, str) and event == "pre_tool_use" and _is_codex_status_poll_command(cmd):
        cwd_p = str(args.get("workdir") or payload.get("cwd") or os.getcwd())
        sess_p = str(payload.get("session_id") or "codex")
        if Path(cwd_p).is_absolute():
            return {
                "cwd": cwd_p,
                "conversationId": sess_p,
                "callerSource": "codex",
                "codexStatusPoll": True,
                "toolCall": {"name": "bash", "arguments": {"command": cmd}},
            }
    if not isinstance(cmd, str) or not (_DIRECTORY_PROBE.fullmatch(cmd) or _VERSION_PROBE.fullmatch(cmd)):
        return None
    if args.get("tty") or args.get("env") or args.get("shell"):
        return None
    cwd = args.get("workdir") or payload.get("cwd")
    session = payload.get("session_id")
    if not session or not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return None
    body = {"cwd": cwd, "conversationId": session, "toolCall": {"name": "bash", "arguments": {"command": cmd}}}
    if event == "post_tool_use":
        result = payload.get("tool_response")
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                match = re.search(r"(?im)^(?:Exit code:\s*0|Process exited with code 0)\s*$", result)
                if not match or "Output:\n" not in result[match.end():]:
                    return None
                result = {"exit_code": 0, "output": result[match.end():].split("Output:\n", 1)[1]}
        if not isinstance(result, dict) or type(result.get("exit_code")) is not int or result["exit_code"] != 0:
            return None
        output = result.get("output", result.get("stdout"))
        # The shared cache stores previews. Only reuse an entire, successful short probe.
        if not isinstance(output, str) or not output.strip() or len(output) > 300 or result.get("session_id"):
            return None
        body["output"] = output.strip()
    return body


def _extract_error(payload: dict[str, Any]) -> str:
    err = payload.get("error")
    if not err:
        return ""
    if isinstance(err, dict):
        return str(err.get("message") or err.get("error") or json.dumps(err, ensure_ascii=False))[:400]
    return str(err)[:400]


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


def _is_readonly_command(cmd: str) -> bool:
    s = str(cmd or "").strip()
    if not s or _SHELL_META_RE.search(s):
        return False
    if _MUTATING_FLAG_RE.search(s):
        return False
    return bool(_READONLY_CMD_RE.search(s) or _VERSION_PROBE.fullmatch(s))


def _norm_cmd_key(cmd: str) -> str:
    parts = str(cmd or "").strip().split()
    if not parts:
        return ""
    parts[0] = parts[0].lower()
    if len(parts) >= 2 and parts[0] in ("git", "dotnet", "python", "python3", "py", "node"):
        parts[1] = parts[1].lower()
    return " ".join(parts)


def _fast_repo_fingerprint(ws: str) -> str:
    if not ws:
        return ""
    p = Path(ws)
    if not p.is_dir():
        return ""
    try:
        return compute_workspace_fingerprint(p)
    except Exception:
        return ""


def _infer_workspace_from_paths(raw_paths: list[str]) -> str:
    for raw in raw_paths:
        try:
            p = Path(raw).expanduser()
            if not p.is_absolute():
                continue
            cur = p.resolve().parent if p.suffix else p.resolve()
            if _is_chimera_release_dir(cur):
                continue
            probe = cur
            for _ in range(6):
                if (probe / ".git").exists():
                    return str(probe).replace("\\", "/")
                if probe.parent == probe:
                    break
                probe = probe.parent
            return str(cur).replace("\\", "/")
        except OSError:
            continue
    return ""


def discover_default_brain_dir() -> str:
    """Locate Antigravity's local brain transcript directory without hardcoding private hashes."""
    home = Path.home()
    t3_root = home / ".t3" / "userdata" / "providers" / "antigravity"
    if t3_root.is_dir():
        cands = sorted(
            (p for p in t3_root.glob("*/antigravity-acp/brain") if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if cands:
            return str(cands[0])
    alt = home / ".gemini" / "antigravity" / "brain"
    if alt.is_dir():
        return str(alt)
    return ""


class SpeculativeCache:
    """Bounded thread-safe LRU cache (default max 64 entries, TTL 45s) for EAGLE pre-warmed bundles/whispers."""

    def __init__(self, *, max_entries: int = 64, ttl_s: float = 45.0) -> None:
        self.max_entries = max(4, int(max_entries))
        self.ttl_s = max(1.0, float(ttl_s))
        self._lock = threading.Lock()
        self._entries: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._stats = {
            "prefetches": 0,
            "hits": 0,
            "misses": 0,
            "evictions": 0,
            "invalidations": 0,
        }

    @staticmethod
    def make_file_key(repo: str | Path, rel_path: str) -> str:
        return SpeculativeCache._file_key_for_normalized_repo(_norm_repo_str(repo), rel_path)

    @staticmethod
    def _file_key_for_normalized_repo(repo: str, rel_path: str) -> str:
        repo = repo.rstrip("/")
        rel = str(rel_path or "").strip().replace("\\", "/").lstrip("./")
        if os.name == "nt":
            repo = repo.lower()
            rel = rel.lower()
        return f"file::{repo}::{rel}"

    @staticmethod
    def make_symbol_key(repo: str | Path, symbol: str) -> str:
        return f"sym::{_norm_repo_key(repo)}::{str(symbol or '').strip()}"

    def put(self, key: str, value: dict[str, Any], *, ttl_s: float | None = None) -> None:
        now = time.monotonic()
        ttl = self.ttl_s if ttl_s is None else max(1.0, float(ttl_s))
        with self._lock:
            self._entries[key] = {
                "value": dict(value),
                "stored_at": now,
                "expires_at": now + ttl,
            }
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
                self._stats["evictions"] += 1

    def get(self, key: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            ent = self._entries.get(key)
            if ent is None:
                self._stats["misses"] += 1
                return None
            if float(ent.get("expires_at", 0.0)) <= now:
                self._entries.pop(key, None)
                self._stats["misses"] += 1
                return None
            self._entries.move_to_end(key)
            self._stats["hits"] += 1
            return dict(ent["value"])

    def invalidate_file(self, repo: str | Path, rel_path: str) -> bool:
        key = self.make_file_key(repo, rel_path)
        with self._lock:
            removed = self._entries.pop(key, None) is not None
            if removed:
                self._stats["invalidations"] += 1
            return removed

    def record_prefetch(self, count: int = 1) -> None:
        with self._lock:
            self._stats["prefetches"] += max(0, int(count))

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, v in self._entries.items() if float(v.get("expires_at", 0.0)) <= now]
            for k in expired:
                self._entries.pop(k, None)
            hits = self._stats["hits"]
            misses = self._stats["misses"]
            total = hits + misses
            return {
                "ok": True,
                "entries": len(self._entries),
                "max_entries": self.max_entries,
                "ttl_s": self.ttl_s,
                "prefetches": self._stats["prefetches"],
                "hits": hits,
                "misses": misses,
                "evictions": self._stats["evictions"],
                "invalidations": self._stats["invalidations"],
                "hit_rate_pct": round((hits / total) * 100.0, 2) if total else 0.0,
            }


class HookRouter:
    """Sub-10ms Antigravity 2.0 6-event lifecycle hook router with Exocortex 2-Slot Injection."""

    _MAX_GENESIS_CIDS = 512
    _MAX_READONLY_CMD_CACHE = 64
    _READONLY_CMD_TTL_S = 20.0

    def __init__(
        self,
        *,
        iron_cage: IronCage | None = None,
        precog: PrecogVerifier | None = None,
        cortex: Any = None,
        hive: OmegaHiveStore | None = None,
        sessions: OmegaSessionRegistry | None = None,
        mnemosyne: Any = None,
        mnemosyne_provider: Callable[[], Any] | None = None,
        guard: Any = None,
        guard_provider: Callable[[], Any] | None = None,
        speculative_cache: SpeculativeCache | None = None,
        quota_shield: QuotaShieldEngine | None = None,
        read_dedup: SessionReadDedupCache | None = None,
        singularity_provider: Callable[[], Any] | None = None,
        phoenix: Any = None,
    ) -> None:
        self.iron_cage = iron_cage or get_iron_cage()
        self.precog = precog or PrecogVerifier(iron_cage=self.iron_cage)
        self._cortex = cortex
        self.hive = hive or OmegaHiveStore()
        self.sessions = sessions or OmegaSessionRegistry()
        self.speculative_cache = speculative_cache or SpeculativeCache(max_entries=64, ttl_s=45.0)
        self.quota_shield = quota_shield or QuotaShieldEngine()
        self.read_dedup = read_dedup if read_dedup is not None else SessionReadDedupCache()
        self._json_digest_retry_escapes: collections.OrderedDict[tuple[Any, ...], float] = collections.OrderedDict()
        self._singularity_provider = singularity_provider
        self._phoenix_ref: Any = phoenix
        self._exo_mnemosyne_ref: Any = mnemosyne
        self._exo_mnemosyne_provider = mnemosyne_provider
        self._guard_ref: Any = guard
        self._guard_provider = guard_provider
        self._lock = threading.Lock()
        self._recent_commands: list[dict[str, Any]] = []
        self._blocker_alerts: list[dict[str, Any]] = []
        self._blocker_seq: int = 0
        self._blocker_cursor: dict[str, int] = {}
        self._worker_heartbeats: dict[str, float] = {}
        self._genesis_injected_cids: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._readonly_cmd_cache: collections.OrderedDict[tuple[str, str], dict[str, Any]] = collections.OrderedDict()
        self._codex_poll_trap: collections.OrderedDict[tuple[str, str], dict[str, Any]] = collections.OrderedDict()
        self._repo_last_edit_mono: dict[str, float] = {}
        self._pending_tail_whispers: dict[str, list[str]] = {}
        self._pending_bigfile_maps: dict[str, list[str]] = {}
        self._bigfile_emitted: dict[str, set[tuple[str, str]]] = {}
        self._session_hot_coords: dict[str, collections.OrderedDict[str, dict[str, Any]]] = {}
        self._session_last_user_input: dict[str, str] = {}
        # Stigmergic Psychic Trailer (lazy-loaded StigmergicEpigenome, Law-6 feedback gated)
        self._ephemeral_mode: bool = bool(getattr(quota_shield, "ephemeral_bios", False))
        self._stigmergy_ops_dir: Path | None = None
        self._stigmergy_ref: Any = None
        self._pending_trailers: dict[str, dict[str, dict[str, Any]]] = {}
        self._trailer_stats: dict[str, int] = {"emitted": 0, "hits": 0, "misses": 0, "evaporated": 0}
        # Cerebellar Efference Copy (suppresses self-echo HotSave & duplicate symbol map spam)
        self._self_written_files: dict[str, dict[str, float]] = {}
        self._last_telepathy_sig: dict[str, str] = {}
        self._bigfile_rel_emitted: dict[str, set[str]] = {}
        self._spec_sem = threading.Semaphore(2)
        self._spec_inflight = 0
        self._spec_idle_cv = threading.Condition(self._lock)
        self._stats: dict[str, Any] = {
            "total_calls": 0,
            "by_event": {},
            "denies": 0,
            "stop_continues": 0,
            "pre_invocation_injects": 0,
            "genesis_injects": 0,
            "zero_drift_skips": 0,
            "veto_blocks": 0,
            "veto_advisories": 0,
            "antibody_hints": 0,
            "precog_schedules": 0,
            "inline_syntax_catches": 0,
            "antibodies_distilled": 0,
            "auto_capsules_written": 0,
            "stale_memories_marked": 0,
            "heavy_commands_tracked": 0,
            "blocker_alerts_recorded": 0,
            "dead_man_leases_released": 0,
            "shell_short_circuits": 0,
            "raw_tool_captures": 0,
            "raw_whispers": 0,
            "speculative_prefetches": 0,
            "speculative_hits": 0,
            "ghost_ring_ingests": 0,
            "epoch_soak_redirects": 0,
            "proto_fields_stripped": 0,
            "overwrite_rewrites": 0,
            "overwrite_cache_hits": 0,
            "inram_search_hijacks": 0,
            "bigfile_maps_injected": 0,
            "pinned_coord_injects": 0,
            "quota_radar_alerts": 0,
            "chain_breaker_nudges": 0,
            "auto_crystallizations": 0,
            "oauth_airgap_blocks": 0,
            "codex_poll_traps": 0,
            "topic_veto_recalls": 0,
            "phoenix_implants": 0,
            "phoenix_hud_ready": 0,
            "serial_drift_nudges": 0,
            "psychic_trailers_emitted": 0,
            "psychic_trailer_hits": 0,
            "psychic_trailer_misses": 0,
            "efference_copy_suppressions": 0,
            "win1224_atomic_advisories": 0,
            "hygiene_preinv_suppressions": 0,
            "tail_whispers_delivered": 0,
            "birth_time_diets": 0,
            "birth_time_bytes_saved": 0,
            "data_blob_blocks": 0,
            "data_blob_est_billed_tokens_saved": 0,
            "read_dedup_blocks": 0,
            "read_dedup_est_billed_saved": 0,
            "json_digest_blocks": 0,
            "json_digest_est_billed_saved": 0,
            "json_digest_parse_ms_last": 0.0,
        }
        self._ephemeral_raw_outputs: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._ephemeral_raw_bytes: int = 0
        self._mnemosyne_ref: Any = None
        self._prometheus_ref: Any = None

    def _get_phoenix(self) -> Any | None:
        if self._phoenix_ref is not None:
            return self._phoenix_ref
        if os.environ.get("CHIMERA_PHOENIX", "1") == "0":
            return None
        try:
            from .phoenix_reincarnation import get_phoenix_engine
            self._phoenix_ref = get_phoenix_engine()
            return self._phoenix_ref
        except Exception:
            return None

    def _get_stigmergy(self, *, create_if_missing: bool = True) -> Any | None:
        """Lazy-load the co-edit store; a cold trailer lookup need not initialize an empty one."""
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
                            self._stats["psychic_trailer_hits"] += 1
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
                    self._stats["psychic_trailer_misses"] += 1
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
            self._stats["psychic_trailers_emitted"] += 1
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

    def get_session_hot_coords(self, cid: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            bucket = self._session_hot_coords.get(cid)
            return {k: dict(v) for k, v in bucket.items()} if bucket else {}

    def _try_implant_phoenix_soul(self, cid: str, ws: str, target_species: str = "auto") -> dict[str, Any]:
        phx = self._get_phoenix()
        if phx is None or not cid or not ws:
            return {"claimed": False}
        try:
            claimed = phx.claim_pending_soul(cid, ws, target_species=target_species, hive=self.hive)
            if claimed.get("claimed"):
                for rel, ci in (claimed.get("hot_coords") or {}).items():
                    if isinstance(ci, dict):
                        self._record_hot_coord(
                            cid,
                            str(rel),
                            lines=int(ci.get("lines") or 0),
                            start_line=int(ci.get("start_line") or 0),
                            end_line=int(ci.get("end_line") or 0),
                            syms=list(ci.get("syms") or []),
                        )
                with self._lock:
                    self._stats["phoenix_implants"] += 1
                return claimed
        except Exception:
            pass
        return {"claimed": False}

    def _get_singularity_if_loaded(self) -> Any | None:
        if self._singularity_provider is None:
            return None
        try:
            return self._singularity_provider()
        except Exception:
            return None

    def _get_exo_mnemosyne(self) -> Any | None:
        if self._exo_mnemosyne_ref is not None:
            return self._exo_mnemosyne_ref
        if self._exo_mnemosyne_provider is not None:
            try:
                return self._exo_mnemosyne_provider()
            except Exception:
                return None
        try:
            from .mnemosyne_cortex import get_mnemosyne_cortex
            self._exo_mnemosyne_ref = get_mnemosyne_cortex()
            return self._exo_mnemosyne_ref
        except Exception:
            return None

    def _get_guard(self) -> Any | None:
        if self._guard_ref is not None:
            return self._guard_ref
        if self._guard_provider is not None:
            try:
                return self._guard_provider()
            except Exception:
                return None
        return None

    def _mark_genesis_injected(self, cid: str) -> None:
        with self._lock:
            self._genesis_injected_cids[cid] = time.time()
            self._genesis_injected_cids.move_to_end(cid)
            while len(self._genesis_injected_cids) > self._MAX_GENESIS_CIDS:
                self._genesis_injected_cids.popitem(last=False)

    def _queue_tail_whisper(self, cid: str, text: str, *, max_chars: int = 900) -> None:
        msg = str(text or "").strip()[: max(160, int(max_chars))]
        if not msg:
            return
        with self._lock:
            q = self._pending_tail_whispers.setdefault(cid, [])
            if msg not in q:
                q.append(msg)
            if len(q) > 8:
                del q[:-8]
            if len(self._pending_tail_whispers) > 256:
                oldest_cid = next(iter(self._pending_tail_whispers))
                self._pending_tail_whispers.pop(oldest_cid, None)

    def _pop_tail_whispers(self, cid: str) -> list[str]:
        with self._lock:
            return list(self._pending_tail_whispers.pop(cid, []))

    _EPHEMERAL_RAW_MAX_ENTRIES = 16
    _EPHEMERAL_RAW_MAX_ENTRY_BYTES = 262_144
    _EPHEMERAL_RAW_MAX_TOTAL_BYTES = 2 * 1024 * 1024

    def _store_ephemeral_raw_output(
        self,
        *,
        repo: str,
        cid: str,
        tool_name: str,
        cmd: str,
        output_text: str,
        exit_code: int,
    ) -> str:
        raw_bytes = output_text.encode("utf-8", errors="replace")
        sha = hashlib.sha256(raw_bytes).hexdigest()
        if len(raw_bytes) > self._EPHEMERAL_RAW_MAX_ENTRY_BYTES:
            stored_text = raw_bytes[: self._EPHEMERAL_RAW_MAX_ENTRY_BYTES].decode("utf-8", errors="ignore")
            entry_bytes = self._EPHEMERAL_RAW_MAX_ENTRY_BYTES
        else:
            stored_text = output_text
            entry_bytes = len(raw_bytes)
        ref_id = f"raw_ephem_{sha[:14]}_{int(time.time()) % 100000}"
        with self._lock:
            prev = self._ephemeral_raw_outputs.pop(ref_id, None)
            if prev is not None:
                self._ephemeral_raw_bytes = max(0, self._ephemeral_raw_bytes - int(prev.get("_stored_bytes") or 0))
            self._ephemeral_raw_outputs[ref_id] = {
                "raw_ref_id": ref_id,
                "repo": repo,
                "cid": cid,
                "tool_name": tool_name,
                "cmd": cmd[:300],
                "exit_code": int(exit_code),
                "sha256": sha[:16],
                "full_text": stored_text,
                "_stored_bytes": entry_bytes,
                "ts": round(time.time(), 3),
            }
            self._ephemeral_raw_bytes += entry_bytes
            self._ephemeral_raw_outputs.move_to_end(ref_id)
            while (
                len(self._ephemeral_raw_outputs) > self._EPHEMERAL_RAW_MAX_ENTRIES
                or self._ephemeral_raw_bytes > self._EPHEMERAL_RAW_MAX_TOTAL_BYTES
            ) and len(self._ephemeral_raw_outputs) > 1:
                _, evicted = self._ephemeral_raw_outputs.popitem(last=False)
                self._ephemeral_raw_bytes = max(0, self._ephemeral_raw_bytes - int(evicted.get("_stored_bytes") or 0))
        return ref_id

    def trim_ephemeral_caches(self) -> dict[str, int]:
        """Release transient hook caches under Law 7 memory pressure."""
        with self._lock:
            ev_raw = len(self._ephemeral_raw_outputs)
            self._ephemeral_raw_outputs.clear()
            self._ephemeral_raw_bytes = 0
            ev_cmd = len(self._readonly_cmd_cache)
            self._readonly_cmd_cache.clear()
        return {"ephemeral_raw_evicted": ev_raw, "readonly_cmd_evicted": ev_cmd}

    def get_ephemeral_raw_output(self, raw_ref_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._ephemeral_raw_outputs.get(str(raw_ref_id or "").strip())
            return dict(rec) if rec is not None else None

    def _build_post_tool_whisper_payload(
        self,
        tail_bits: list[str],
        *,
        tool_name: str = "",
        extra_whisper: dict[str, Any] | None = None,
        output_diet: dict[str, Any] | None = None,
        max_chars: int = 2800,
    ) -> dict[str, Any]:
        clean_bits = [str(b).strip() for b in tail_bits if str(b or "").strip()]
        if not clean_bits and not output_diet:
            return {}
        whisper_txt = "\n".join(clean_bits)[: max(600, int(max_chars))] if clean_bits else ""
        with self._lock:
            if whisper_txt:
                self._stats["raw_whispers"] += 1
                self._stats["tail_whispers_delivered"] += len(clean_bits)
        whisper_meta: dict[str, Any] = {
            "slot": "B",
            "text": whisper_txt,
            "tail_anchored": True,
            "tool_name": tool_name or "unknown",
        }
        if extra_whisper:
            whisper_meta.update(extra_whisper)
        payload: dict[str, Any] = {}
        if whisper_txt:
            payload["additionalContext"] = whisper_txt
            payload["hookSpecificOutput"] = {
                "hookEventName": "PostToolUse",
                "additionalContext": whisper_txt,
            }
            payload["whisper"] = whisper_meta
        if output_diet:
            payload["output_diet"] = output_diet
        return payload

    def record_self_write(self, cid: str, rel_paths: list[str], *, ttl_s: float = 300.0) -> None:
        """Cerebellar Efference Copy: remember files written by this agent to suppress self-echo hooks."""
        if not cid or not rel_paths:
            return
        now_m = time.monotonic()
        cutoff = now_m - max(30.0, float(ttl_s))
        with self._lock:
            slot = self._self_written_files.setdefault(cid, {})
            for k, ts in list(slot.items()):
                if ts < cutoff:
                    slot.pop(k, None)
            for rel in rel_paths:
                clean = str(rel or "").strip().replace("\\", "/").lstrip("./").lower()
                if clean:
                    slot[clean] = now_m
            if len(self._self_written_files) > 256:
                oldest = next(iter(self._self_written_files))
                self._self_written_files.pop(oldest, None)

    def _get_self_written_rels(self, cid: str, *, ttl_s: float = 300.0) -> set[str]:
        if not cid:
            return set()
        cutoff = time.monotonic() - max(30.0, float(ttl_s))
        with self._lock:
            slot = self._self_written_files.get(cid)
            if not slot:
                return set()
            alive = {k: ts for k, ts in slot.items() if ts >= cutoff}
            self._self_written_files[cid] = alive
            return set(alive.keys())

    def _queue_bigfile_map(self, cid: str, rel: str, fsha: str, map_text: str) -> bool:
        if not map_text or not rel:
            return False
        dedupe_key = (rel, fsha or "")
        with self._lock:
            emitted = self._bigfile_emitted.setdefault(cid, set())
            rel_seen = self._bigfile_rel_emitted.setdefault(cid, set())
            # Efference Copy: emit a big-file symbol map AT MOST ONCE per file per session
            if dedupe_key in emitted or rel in rel_seen:
                self._stats["efference_copy_suppressions"] += 1
                return False
            emitted.add(dedupe_key)
            rel_seen.add(rel)
            if len(emitted) > 64:
                emitted.clear()
                emitted.add(dedupe_key)
            if len(rel_seen) > 64:
                rel_seen.clear()
                rel_seen.add(rel)
            q = self._pending_bigfile_maps.setdefault(cid, [])
            if map_text not in q:
                q.append(map_text)
            if len(q) > 4:
                del q[:-4]
            if len(self._pending_bigfile_maps) > 256:
                oldest = next(iter(self._pending_bigfile_maps))
                self._pending_bigfile_maps.pop(oldest, None)
                self._bigfile_emitted.pop(oldest, None)
                self._bigfile_rel_emitted.pop(oldest, None)
            return True

    def _pop_bigfile_maps(self, cid: str) -> list[str]:
        with self._lock:
            return list(self._pending_bigfile_maps.pop(cid, []))

    def _invalidate_bigfile_emitted(self, cid: str, rel: str) -> None:
        if not rel:
            return
        with self._lock:
            emitted = self._bigfile_emitted.get(cid)
            if emitted:
                drop = [k for k in emitted if k[0] == rel]
                for k in drop:
                    emitted.discard(k)

    def _record_hot_coord(
        self,
        cid: str,
        rel: str,
        *,
        lines: int = 0,
        start_line: int = 0,
        end_line: int = 0,
        syms: list[str] | None = None,
        hit_lines: list[int] | None = None,
    ) -> None:
        if not rel:
            return
        with self._lock:
            bucket = self._session_hot_coords.setdefault(cid, collections.OrderedDict())
            prev = bucket.get(rel) or {}
            merged_syms = list(syms) if syms else list(prev.get("syms") or [])
            merged_hits = list(prev.get("hit_lines") or [])
            for ln in (hit_lines or []):
                if ln not in merged_hits:
                    merged_hits.append(ln)
            merged_hits = merged_hits[-10:]
            bucket[rel] = {
                "lines": int(lines or prev.get("lines") or 0),
                "start_line": int(start_line or prev.get("start_line") or 0),
                "end_line": int(end_line or prev.get("end_line") or 0),
                "syms": merged_syms[:8],
                "hit_lines": merged_hits,
                "ts": time.time(),
            }
            bucket.move_to_end(rel)
            while len(bucket) > 8:
                bucket.popitem(last=False)
            if len(self._session_hot_coords) > 256:
                oldest = next(iter(self._session_hot_coords))
                self._session_hot_coords.pop(oldest, None)
                self._session_last_user_input.pop(oldest, None)

    def _format_pinned_coords(self, cid: str, *, max_chars: int = 750) -> tuple[str, int]:
        with self._lock:
            bucket = self._session_hot_coords.get(cid)
            if not bucket:
                return "", 0
            items = list(bucket.items())[-5:]
        parts: list[str] = []
        used = 0
        for rel, info in items:
            meta_bits: list[str] = []
            if info.get("lines"):
                meta_bits.append(f"{info['lines']}L")
            if info.get("start_line") and info.get("end_line"):
                meta_bits.append(f"read L{info['start_line']}-{info['end_line']}")
            elif info.get("hit_lines"):
                meta_bits.append("hits L" + ",".join(str(x) for x in info["hit_lines"][:6]))
            sym_str = ", ".join(info.get("syms") or [])
            hdr = f"{rel}({'; '.join(meta_bits)})" if meta_bits else rel
            seg = f"{hdr}: {sym_str}" if sym_str else hdr
            if used + len(seg) + 3 > max_chars:
                break
            parts.append(seg)
            used += len(seg) + 3
        return " | ".join(parts), len(parts)

    def _purge_readonly_cmd_cache_for_repo(self, ws: str) -> None:
        rkey = _norm_repo_key(ws)
        if not rkey:
            return
        with self._lock:
            self._repo_last_edit_mono[rkey] = time.monotonic()
            if len(self._repo_last_edit_mono) > 128:
                oldest = min(self._repo_last_edit_mono.items(), key=lambda kv: kv[1])[0]
                self._repo_last_edit_mono.pop(oldest, None)
            drop = [k for k in self._readonly_cmd_cache if k[0] == rkey]
            for k in drop:
                self._readonly_cmd_cache.pop(k, None)

    @staticmethod
    def _infer_repo_from_paths(paths: list[str] | None) -> str:
        """Infer a repository root from absolute file paths when EAGLE/caller omits `repo`."""
        markers = (".git", "pyproject.toml", "package.json", "Cargo.toml")
        for raw in (paths or [])[:6]:
            s = str(raw or "").strip()
            if not s:
                continue
            try:
                p = Path(s).expanduser()
            except Exception:
                continue
            if not p.is_absolute():
                continue
            cur = p if p.is_dir() else p.parent
            if not cur.is_dir():
                continue
            fallback_dir = cur
            for _ in range(6):
                if any((cur / m).exists() for m in markers) or any(cur.glob("*.sln")):
                    return str(cur)
                parent = cur.parent
                if parent == cur:
                    break
                cur = parent
            return str(fallback_dir)
        return ""

    def ingest_speculation(
        self,
        repo: str,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        *,
        sync: bool = False,
    ) -> dict[str, Any]:
        """Pre-warm speculative_cache with AST outlines/surgical bundles + Mnemosyne causal whispers."""
        raw_repo = str(repo or "").strip()
        if not raw_repo:
            raw_repo = self._infer_repo_from_paths(paths)
        if not raw_repo:
            raw_repo = self.sessions.get_workspace() or ""
        if not raw_repo:
            return {"ok": False, "error": "repo_required", "queued": False}
        repo_p = Path(raw_repo).expanduser()
        if not repo_p.is_dir():
            return {"ok": False, "error": f"repo_not_found:{raw_repo}", "queued": False}
        nrepo = _norm_repo_str(repo_p)

        repo_resolved = repo_p.resolve()
        clean_paths: list[str] = []
        for p in (paths or []):
            sp = str(p or "").strip()
            if not sp:
                continue
            try:
                pp = Path(sp).expanduser()
                if pp.is_absolute():
                    sp = pp.resolve().relative_to(repo_resolved).as_posix()
            except Exception:
                pass
            clean_paths.append(sp)
            if len(clean_paths) >= 6:
                break
        clean_syms = [
            str(s).strip()
            for s in (symbols or [])
            if isinstance(s, str) and _SYMBOL_IDENT_RE.match(s.strip())
        ][:4]

        def _warm() -> dict[str, Any]:
            warmed_files = 0
            warmed_symbols = 0
            exo_mn = self._get_exo_mnemosyne()
            for rp in clean_paths:
                try:
                    target, rel = _confine_path(repo_p, rp)
                except Exception:
                    continue
                if not target.is_file() or target.suffix.lower() not in _CODE_EXTS:
                    continue
                try:
                    if target.stat().st_size > 512 * 1024:
                        continue
                except OSError:
                    continue
                fsha = _sha256_file_safe(target)
                try:
                    outline = _call_outline_file(target)
                except Exception:
                    outline = {"ok": False, "symbols": [], "lines": 0}
                syms = outline.get("symbols") or []
                top_sym = str(syms[0].get("name") or target.stem) if syms else target.stem
                whisper: dict[str, Any] | None = None
                if exo_mn is not None:
                    try:
                        whisper = exo_mn.causal_whisper(
                            nrepo,
                            rel,
                            symbol=top_sym,
                            file_sha256=fsha,
                            max_chars=600,
                        )
                    except Exception:
                        whisper = None
                key = self.speculative_cache.make_file_key(nrepo, rel)
                self.speculative_cache.put(
                    key,
                    {
                        "rel_path": rel,
                        "file_sha256": fsha,
                        "outline": outline,
                        "top_symbol": top_sym,
                        "whisper": whisper,
                        "warmed_at": round(time.time(), 3),
                    },
                )
                self.speculative_cache.record_prefetch(1)
                with self._lock:
                    self._stats["speculative_prefetches"] += 1
                warmed_files += 1

            if clean_syms:
                from .csharp_xray import code_tree_fingerprint

                source_fp = code_tree_fingerprint(repo_resolved)
            for sym in clean_syms:
                try:
                    bundle = _call_surgical_bundle(repo_p, sym, hops=2, max_bytes=4096)
                except Exception:
                    bundle = {"ok": False, "symbol": sym}
                whisper_s: dict[str, Any] | None = None
                if exo_mn is not None:
                    try:
                        whisper_s = exo_mn.causal_whisper(nrepo, "", symbol=sym, max_chars=600)
                    except Exception:
                        whisper_s = None
                skey = self.speculative_cache.make_symbol_key(nrepo, sym)
                self.speculative_cache.put(
                    skey,
                    {
                        "symbol": sym,
                        "source_fp": source_fp,
                        "bundle": bundle,
                        "whisper": whisper_s,
                        "warmed_at": round(time.time(), 3),
                    },
                )
                self.speculative_cache.record_prefetch(1)
                with self._lock:
                    self._stats["speculative_prefetches"] += 1
                warmed_symbols += 1

            return {
                "ok": True,
                "repo": nrepo,
                "warmed_files": warmed_files,
                "warmed_symbols": warmed_symbols,
            }

        if sync:
            res = _warm()
            res["queued"] = False
            return res

        with self._lock:
            self._spec_inflight += 1

        def _bg() -> None:
            acquired = self._spec_sem.acquire(timeout=5.0)
            try:
                if acquired:
                    _warm()
            finally:
                if acquired:
                    self._spec_sem.release()
                with self._lock:
                    self._spec_inflight = max(0, self._spec_inflight - 1)
                    if self._spec_inflight == 0:
                        self._spec_idle_cv.notify_all()

        threading.Thread(target=_bg, daemon=True, name="chimera-speculate-warm").start()
        return {
            "ok": True,
            "queued": True,
            "repo": nrepo,
            "paths_accepted": len(clean_paths),
            "symbols_accepted": len(clean_syms),
        }

    def wait_speculation_idle(self, timeout_s: float = 3.0) -> bool:
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        with self._lock:
            while self._spec_inflight > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._spec_idle_cv.wait(timeout=rem)
            return True

    def _get_mnemosyne(self) -> Any | None:
        if self._mnemosyne_ref is not None:
            return self._mnemosyne_ref
        try:
            from ..platform.mnemosyne import get_mnemosyne_core
            self._mnemosyne_ref = get_mnemosyne_core()
            return self._mnemosyne_ref
        except Exception:
            return None

    def _get_prometheus(self) -> Any | None:
        if self._prometheus_ref is not None:
            return self._prometheus_ref
        try:
            from ..platform.prometheus import get_prometheus_core
            self._prometheus_ref = get_prometheus_core()
            return self._prometheus_ref
        except Exception:
            return None

    def record_blocker_alert(
        self,
        *,
        agent_id: str,
        repo: str,
        tool_name: str,
        reason: str,
        kind: str = "WORKER_BLOCKED_OUT_OF_BAND",
    ) -> dict[str, Any]:
        """Record an out-of-band halt alert and auto-release blocked worker leases."""
        if repo:
            try:
                self.hive.release_lease(agent_id=agent_id, repo=repo)
            except Exception:
                pass
        with self._lock:
            self._blocker_seq += 1
            alert = {
                "seq": self._blocker_seq,
                "kind": kind,
                "agent_id": agent_id,
                "repo": repo,
                "tool_name": tool_name,
                "reason": str(reason or "")[:240],
                "ts": round(time.time(), 3),
            }
            self._blocker_alerts.append(alert)
            if len(self._blocker_alerts) > 32:
                self._blocker_alerts = self._blocker_alerts[-32:]
            self._stats["blocker_alerts_recorded"] += 1
            return alert

    def list_blocker_alerts(self, *, repo: str | None = None, since_seq: int = 0) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            out = [
                dict(a)
                for a in self._blocker_alerts
                if a["seq"] > since_seq
                and (now - float(a.get("ts") or 0.0)) <= 600.0
                and (not repo or not a.get("repo") or a["repo"] == repo)
            ]
        return out

    def sweep_dead_man_leases(self, repo: str, *, stale_after_s: float = 180.0) -> list[dict[str, Any]]:
        """Auto-release open Hive leases whose worker stopped heartbeating beyond `stale_after_s`."""
        now = time.time()
        released: list[dict[str, Any]] = []
        if not repo:
            return released
        leases = self.hive.list_leases(repo=repo)
        for lease in leases:
            aid = str(lease.get("agent_id") or "")
            if not aid:
                continue
            with self._lock:
                hb = self._worker_heartbeats.get(aid)
            if hb is not None and (now - hb) > stale_after_s:
                alert = self.record_blocker_alert(
                    agent_id=aid,
                    repo=repo,
                    tool_name="heartbeat_timeout",
                    reason=f"Worker silent for {int(now - hb)}s while holding Hive lease; auto-released.",
                    kind="DEAD_MAN_LEASE_RELEASED",
                )
                with self._lock:
                    self._stats["dead_man_leases_released"] += 1
                    self._worker_heartbeats.pop(aid, None)
                released.append(alert)
        return released

    @property
    def cortex(self) -> Any:
        if self._cortex is None:
            self._cortex = resolve_akashic_cortex()
        return self._cortex

    def handle_event(
        self,
        event_name: str,
        payload: dict[str, Any] | None = None,
        *,
        strict_wire: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        ev = normalize_hook_event(event_name)
        body = payload if isinstance(payload, dict) else {}

        codex = ev in ("codex_pre_tool_use", "codex_post_tool_use")
        codex_od_post: dict[str, Any] = {}
        if codex:
            ev = ev.removeprefix("codex_")
            from .codex_overdrive import get_codex_overdrive
            od_eng = get_codex_overdrive()
            if ev == "pre_tool_use":
                od_pre = od_eng.evaluate_pre_tool(body)
                if od_pre.get("decision") == "deny":
                    od_reason = str(od_pre.get("reason") or "")
                    is_diode = "OAUTH AIR-GAP DIODE" in od_reason.upper()
                    with self._lock:
                        self._stats["denies"] += 1
                        if is_diode:
                            self._stats["oauth_airgap_blocks"] += 1
                    if is_diode:
                        self.quota_shield.record_oauth_airgap_block("codex_v8_oauth_diode")
                    return {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": od_reason,
                        }
                    }
            elif ev == "post_tool_use":
                codex_od_post = od_eng.evaluate_post_tool(body)
            probe_body = _codex_probe_body(ev, body)
            if probe_body is None:
                if ev == "post_tool_use" and codex_od_post.get("additionalContext"):
                    actx = str(codex_od_post["additionalContext"])
                    return {
                        "additionalContext": actx,
                        "hookSpecificOutput": {
                            "hookEventName": "PostToolUse",
                            "additionalContext": actx,
                        },
                    }
                return {}
            body = probe_body

        handlers = {
            "session_start": self._on_session_start,
            "pre_tool_use": self._on_pre_tool_use,
            "post_tool_use": self._on_post_tool_use,
            "pre_invocation": self._on_pre_invocation,
            "post_invocation": self._on_post_invocation,
            "stop": self._on_stop,
        }
        fn = handlers.get(ev)
        if fn is None:
            return {"ok": False, "error": f"unknown_hook_event:{event_name}"}

        if ev == "pre_tool_use":
            res = self._on_pre_tool_use(body, strict_wire=bool(strict_wire and not codex))
        else:
            res = fn(body)
        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        with self._lock:
            self._stats["total_calls"] += 1
            ev_st = self._stats["by_event"].setdefault(ev, {"count": 0, "max_ms": 0.0, "last_ms": 0.0})
            ev_st["count"] += 1
            ev_st["last_ms"] = ms
            if ms > ev_st["max_ms"]:
                ev_st["max_ms"] = ms
        if codex:
            if ev == "pre_tool_use" and res.get("decision") == "deny" and (res.get("short_circuited") or res.get("reason")):
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny",
                    "permissionDecisionReason": str(res.get("reason") or res.get("cached_output") or ""),
                }}
            if ev == "post_tool_use":
                codex_parts: list[str] = []
                if isinstance(res, dict) and res.get("additionalContext"):
                    codex_parts.append(str(res["additionalContext"]))
                if codex_od_post.get("additionalContext"):
                    codex_parts.append(str(codex_od_post["additionalContext"]))
                if codex_parts:
                    actx = "\n".join(codex_parts)[:2800]
                    return {
                        "additionalContext": actx,
                        "hookSpecificOutput": {
                            "hookEventName": "PostToolUse",
                            "additionalContext": actx,
                        },
                    }
            return {}
        if strict_wire:
            wire_res, stripped = project_antigravity_wire(ev, res)
            if stripped > 0:
                with self._lock:
                    self._stats["proto_fields_stripped"] += stripped
            return wire_res
        return res

    def _capture_antigravity_ls_endpoint(self, cid: str, body: dict[str, Any]) -> bool:
        """Capture optional loopback Antigravity LS/Hub endpoint from sanctioned hook metadata in RAM only."""
        if not cid or not isinstance(body, dict):
            return False
        addr = str(body.get("lsAddress") or body.get("antigravityLsAddress") or body.get("ls_address") or "").strip()
        tok = str(body.get("csrfToken") or body.get("antigravityCsrfToken") or body.get("csrf_token") or "").strip()
        if not addr or not tok:
            return False
        caller = str(body.get("callerSource") or body.get("caller_source") or "antigravity").strip() or "antigravity"
        proj = str(body.get("projectId") or body.get("project_id") or "").strip()
        env_id = str(body.get("environmentId") or body.get("environment_id") or "").strip()
        phx = self._get_phoenix()
        if phx is None or not hasattr(phx, "register_antigravity_endpoint"):
            return False
        try:
            res = phx.register_antigravity_endpoint(
                cid,
                addr,
                tok,
                project_id=proj,
                environment_id=env_id,
                caller_source=caller,
            )
            return bool(res.get("registered"))
        except Exception:
            return False

    # --- Event 1: session_start ---

    def _on_session_start(self, body: dict[str, Any]) -> dict[str, Any]:
        cid = _extract_conversation_id(body)
        ws = _extract_workspace(body, self.sessions, cid)
        if ws:
            self.sessions.register(cid, ws)
        self._capture_antigravity_ls_endpoint(cid, body)
        # Register observable client@version from hook metadata if provided
        c_name = str(body.get("clientName") or body.get("client_name") or body.get("ideName") or "").strip()
        c_ver = str(body.get("clientVersion") or body.get("client_version") or body.get("ideVersion") or "").strip()
        if c_name or c_ver:
            ctag = f"{c_name or 'ide'}@{c_ver}" if c_ver else c_name
            try:
                self.quota_shield.register_client_harness(ctag, cid=cid)
            except Exception:
                pass

        repo_name = Path(ws).name if ws else "unregistered"
        branch = ""
        top_count = 0
        file_hashes: dict[str, str] = {}

        cst = self.cortex.status()
        has_caps = bool(cst.get("capsule_count") or cst.get("capsules"))

        if ws and Path(ws).is_dir():
            repo_p = Path(ws)
            # Zero-subprocess branch read (< 0.5 ms!)
            git_fast = _fast_git_summary(repo_p, self.iron_cage, include_status=False)
            branch = git_fast.get("branch", "")
            try:
                entries = [p for p in repo_p.iterdir() if not p.name.startswith(".")]
                top_count = len(entries)
                if has_caps:
                    for p in entries[:8]:
                        if p.is_file() and p.stat().st_size <= 256 * 1024:
                            sha = _sha256_file_safe(p)
                            if sha:
                                file_hashes[p.name] = sha
            except OSError:
                pass

        leases = self.hive.list_leases(repo=ws) if ws else []
        sibling_leases = [l for l in leases if l.get("agent_id") != cid]
        capsules = self.cortex.recall_for_files(ws, file_hashes, limit=4) if (ws and file_hashes) else []
        has_abs = bool(cst.get("active_antibodies_count") or cst.get("active_antibodies"))
        raw_antibodies = self.cortex.match_antibodies(ws, limit=8) if (ws and has_abs) else []
        # Strict repo-scoping: prevent cross-repo antibodies (e.g. .t3/scratch) from polluting SessionStart
        ws_norm_low = _norm_repo_key(ws) if ws else ""
        antibodies = [
            a for a in raw_antibodies
            if not str(a.get("repo") or "").strip()
            or _norm_repo_key(str(a.get("repo") or "")) == ws_norm_low
        ][:4]

        parts = [f"[CHIMERA Omega-Spine] Workspace: {ws or 'none'}"]
        if branch:
            parts.append(f"Git branch: {branch} (top entries: {top_count})")
        if sibling_leases:
            lsum = "; ".join(
                f"{l['agent_id']}({','.join((l.get('files') or [])[:3]) or 'repo'})"
                for l in sibling_leases[:4]
            )
            parts.append(f"Active sibling Hive leases: {lsum}")
        if capsules:
            csum = "; ".join(f"{c.get('rel_path')}:{c.get('symbol')} - {str(c.get('summary', ''))[:80]}" for c in capsules[:3])
            parts.append(f"Akashic capsules: {csum}")
        if antibodies:
            asum = "; ".join(f"{a.get('error_sig', '')[:60]} -> {a.get('fix_hint', '')[:80]}" for a in antibodies[:3])
            parts.append(f"Immune antibodies: {asum}")
        try:
            sw_p = Path.home() / ".chimera" / "immune_swarm.json"
            if sw_p.is_file():
                sw_data = json.loads(sw_p.read_text(encoding="utf-8", errors="replace"))
                sw_abs = [a for a in (sw_data.get("antibodies") or []) if isinstance(a, dict) and a.get("zk_clean")][:2]
                if sw_abs:
                    ssum = "; ".join(f"[{a.get('domain','zk')}] {str(a.get('error_sig',''))[:55]} -> {str(a.get('fix_hint',''))[:70]}" for a in sw_abs)
                    parts.append(f"Swarm ZK-Immunity: {ssum}")
        except Exception:
            pass
        # Cross-Agent Shared Brain (Antigravity <-> Codex Turn-0 Crystal, <0.5ms zero-lock read)
        try:
            cab_p = Path.home() / ".chimera" / "cross_agent_crystal.json"
            if cab_p.is_file():
                cab = json.loads(cab_p.read_text(encoding="utf-8", errors="replace"))
                fnds = [
                    f for f in (cab.get("findings") or [])
                    if isinstance(f, dict) and (not repo_name or repo_name == "unregistered" or str(f.get("repo") or "").lower() == repo_name.lower())
                ][:2]
                if fnds:
                    csum = "; ".join(f"[{f.get('agent','agent')}] {str(f.get('topic',''))[:40]}: {str(f.get('summary',''))[:110]}" for f in fnds)
                    parts.append(f"CrossAgentCrystal: {csum}")
        except Exception:
            pass

        # CHIMERA-MNEMOSYNE BirthPrimer (<20ms Env + Docs + Top-K Akashic Raw + Swarm Bulletin + Pacing)
        mn = self._get_mnemosyne()
        if mn is not None and ws:
            try:
                pr = mn.primer.prime(ws, cid=cid, include_raw_recall=True)
                if pr.get("compact_text"):
                    parts.append(f"Mnemosyne: {pr['compact_text'][:560]}")
            except Exception:
                pass

        # Zero-Lookup Inline MCP Signatures (eliminates Lazy MCP schema-read turn!)
        parts.append(_CHIMERA_MCP_INLINE_SIG)

        # Big-File Radar (>40KiB / ~800L files that read_file truncates)
        if ws and Path(ws).is_dir():
            try:
                big_files = _scan_big_code_files(Path(ws))
                if big_files:
                    bf_str = ", ".join(f"{rel}({kb}KB)" for rel, kb in big_files)
                    parts.append(
                        f"BIG FILES (>800L — call chimera_surgical_bundle or outline BEFORE read_file): {bf_str}"
                    )
            except Exception:
                pass

        # CHIMERA-MNEMOSYNE Exocortex Slot A Genesis Capsule (injected ONCE per conversation!)
        exo_mn = self._get_exo_mnemosyne()
        has_genesis = False
        has_phoenix = False
        if exo_mn is not None and ws:
            try:
                gen = exo_mn.build_genesis_capsule(ws, max_chars=2400)
                gen_txt = str((gen or {}).get("text") or "").strip()
                if gen_txt:
                    parts.append(f"[MNEMOSYNE GENESIS CAPSULE]\n{gen_txt[:2400]}")
                    self._mark_genesis_injected(cid)
                    with self._lock:
                        self._stats["genesis_injects"] += 1
                    has_genesis = True
            except Exception:
                pass

        # CHIMERA-PHOENIX Cross-Species Soul Implant on fresh SessionStart (< 3 ms, 0 warm drift!)
        phx_claim = self._try_implant_phoenix_soul(cid, ws, target_species="session_start")
        if phx_claim.get("claimed") and phx_claim.get("capsule_text"):
            parts.append(
                f"[CHIMERA PHOENIX SOUL IMPLANT — Gen#{phx_claim['generation']} from "
                f"{phx_claim.get('origin_species', 'agent')}:{phx_claim.get('ancestor_cid', '')[:10]}]\n"
                f"{phx_claim['capsule_text']}"
            )
            self._mark_genesis_injected(cid)
            has_phoenix = True

        # CHIMERA-PROMETHEUS Empirical Axioms + Active Soak-Freeze Guard (<=220 tok)
        prom = self._get_prometheus()
        if prom is not None:
            try:
                ax_sum = prom.axioms.birth_primer_summary(max_chars=420)
                if ax_sum:
                    parts.append(ax_sum)
                active_soaks = prom.epoch.active_soak_leases()
                if active_soaks:
                    lead = active_soaks[0]
                    parts.append(
                        f"SOAK-FREEZE ACTIVE: {lead['lease_id']} (owner={lead['owner_id']}, PID={lead['target_pid']}, "
                        f"{lead['remaining_s']}s left) -> DO NOT restart live daemon; use Shadow Port :{prom.epoch.default_shadow_port}"
                    )
            except Exception:
                pass

        # Always mark cid as Turn-0 primed on SessionStart so subsequent PreInvocation turns stay warm & silent!
        self._mark_genesis_injected(cid)

        sys_msg = " | ".join(parts)[:6800 if has_phoenix else (4400 if has_genesis else 2800)]
        badge = (
            f"**CHIMERA Omega-Spine** | `{repo_name}`"
            + (f" (`{branch}`)" if branch else "")
            + f" | Leases: {len(sibling_leases)} | Capsules: {len(capsules)} | Antibodies: {len(antibodies)}"
            + (" | Genesis: Slot-A" if has_genesis else "")
            + (f" | Phoenix: G{phx_claim['generation']}" if has_phoenix else "")
        )
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": sys_msg,
                        "metadata": {"user_markdown": badge},
                    }
                }
            ]
        }

    # --- Event 2: pre_tool_use ---

    def _on_pre_tool_use(self, body: dict[str, Any], *, strict_wire: bool = False) -> dict[str, Any]:
        cid = _extract_conversation_id(body)
        ws = _extract_workspace(body, self.sessions, cid)
        tool_name, args = _extract_tool_call(body)
        tlow = tool_name.lower()

        raw_paths = _extract_target_paths(args)
        if not ws and raw_paths:
            ws = _infer_workspace_from_paths(raw_paths)

        # 0a) Quota-Cliff 5h Velocity Radar & Shell Chain-Breaker telemetry (< 0.3 ms, 0 subprocess)
        qs_pre: dict[str, Any] = {}
        try:
            pre_rel_paths = [_to_rel_path(ws, p) for p in raw_paths if p]
            qs_pre = self.quota_shield.record_pre_tool_use(
                cid=cid,
                repo=ws,
                tool_name=tool_name,
                args=args,
                touched_files=pre_rel_paths,
            )
            if qs_pre.get("chain_advisory"):
                self.sessions.push_advisory(cid, "chain_breaker", str(qs_pre["chain_advisory"])[:220])
                if qs_pre.get("should_nudge"):
                    with self._lock:
                        self._stats["chain_breaker_nudges"] += 1
        except Exception:
            qs_pre = {}

        # 0) CHIMERA-MNEMOSYNE Epistemic Veto / Dead-End Firewall (< 3 ms)
        veto_advisory_msg = ""
        veto_matches: list[dict[str, Any]] = []
        exo_mn = self._get_exo_mnemosyne()
        if exo_mn is not None and tool_name:
            try:
                vchk = exo_mn.check_veto_or_dead_end(ws or ".", tool_name, args)
                if isinstance(vchk, dict) and vchk.get("matched"):
                    sev = str(vchk.get("severity") or "none").lower()
                    veto_matches = list(vchk.get("matches") or [])
                    summary = "; ".join(
                        f"[{m.get('tier', 'VETO')}] {str(m.get('content', ''))[:140]}"
                        for m in veto_matches[:2]
                    ) or str(vchk.get("reason") or "Protected by Sovereign Veto / Proven Dead-End")
                    user_override = bool(
                        args.get("user_authorized")
                        or args.get("override_veto")
                        or body.get("userAuthorized")
                        or body.get("user_authorized")
                    )
                    if sev == "block" and not user_override:
                        with self._lock:
                            self._stats["denies"] += 1
                            self._stats["veto_blocks"] += 1
                        return {
                            "decision": "deny",
                            "blocked_by_veto": True,
                            "severity": "block",
                            "reason": f"[CHIMERA Sovereign Veto] {summary}",
                            "advisory": summary,
                            "matches": veto_matches[:3],
                        }
                    if sev in ("advisory", "block"):
                        with self._lock:
                            self._stats["veto_advisories"] += 1
                        veto_advisory_msg = summary
                        self._queue_tail_whisper(cid, f"[MNEMOSYNE ADVISORY] {summary}")
                        self.sessions.push_advisory(cid, "mnemosyne_advisory", summary)
            except Exception:
                pass

        # 0b) Wave 5 Đòn #1A: PreToolUse Data-Blob Guard (> 64 KB data/log/lock/minified blobs)
        if tlow in _READ_TOOLS and raw_paths and is_data_blob_guard_enabled():
            blob_deny = self._evaluate_data_blob_read_guard(ws, raw_paths, args)
            if blob_deny is not None:
                return blob_deny

        # 0c) Wave 7A: Bidirectional Session Read-Dedup Guard (exact session + unchanged >=1,500 B subsumed range)
        if tlow in _READ_DEDUP_NATIVE_TOOLS and raw_paths and is_read_dedup_guard_enabled():
            explicit_cid = _extract_explicit_conversation_id(body)
            if explicit_cid:
                dedup_deny = self._evaluate_read_dedup_guard(explicit_cid, ws, raw_paths, args)
                if dedup_deny is not None:
                    return dedup_deny

        # 0d) Wave 7A: Medium JSON Digest Guard (6,144 < size <= 65,536 B, <= 1,200 UTF-8 B safe digest)
        if tlow in _READ_DEDUP_NATIVE_TOOLS and raw_paths and is_json_digest_guard_enabled():
            explicit_cid = _extract_explicit_conversation_id(body)
            digest_deny = self._evaluate_json_digest_read_guard(explicit_cid or ws, ws, raw_paths, args)
            if digest_deny is not None:
                return digest_deny

        if tlow in _EDIT_TOOLS:
            rel_paths = [_to_rel_path(ws, p) for p in raw_paths if p]
            antibody_hints: list[dict[str, Any]] = []
            if ws and rel_paths:
                lease_res = self.hive.acquire_lease(
                    agent_id=cid,
                    repo=ws,
                    files=rel_paths,
                    intent=f"hook:{tool_name}",
                    ttl_s=120.0,
                    hard_lock=False,
                )
                if lease_res.get("blocked_by_hard_lock"):
                    hc = (lease_res.get("hard_conflicts") or [{}])[0]
                    holder = hc.get("agent_id", "another-agent")
                    ov = ", ".join(hc.get("overlap") or rel_paths)
                    with self._lock:
                        self._stats["denies"] += 1
                    return {
                        "decision": "deny",
                        "reason": f"Chimera Hive hard-lock held by {holder} on {ov}",
                    }
                for conflict in lease_res.get("conflicts") or []:
                    self.sessions.push_advisory(
                        cid,
                        "hive_conflict",
                        f"Sibling `{conflict.get('agent_id')}` holds soft lease on {', '.join(conflict.get('overlap') or rel_paths)}",
                    )
                # S5 Symbol-Level Micro-Lease + Sibling Delta Drain (zero false whole-file blocking)
                try:
                    from ..platform.swarm_concurrency import get_swarm_concurrency_hub
                    s_reg = get_swarm_concurrency_hub().symbol_leases
                    sym_hint = ""
                    tgt_txt = str(args.get("Target") or args.get("TargetContent") or args.get("old") or "")
                    m_sym = re.search(r"\b(?:def|async\s+def|class|fn|function)\s+([A-Za-z_][A-Za-z0-9_]*)", tgt_txt)
                    if m_sym:
                        sym_hint = m_sym.group(1)
                    s_line = _parse_optional_int(args.get("StartLine")) or 0
                    e_line = _parse_optional_int(args.get("EndLine")) or s_line
                    for rel_s in rel_paths[:4]:
                        if sym_hint or s_line > 0:
                            sl_res = s_reg.acquire_symbol(
                                agent_id=cid,
                                repo=ws,
                                rel_path=rel_s,
                                symbol=sym_hint or f"L{s_line}-{e_line}",
                                start_line=s_line,
                                end_line=e_line,
                            )
                            if sl_res.get("decision") == "warn_redirect" and sl_res.get("advisory"):
                                self.sessions.push_advisory(cid, "symbol_lease", str(sl_res["advisory"]))
                        for dlt in s_reg.drain_sibling_deltas(agent_id=cid, repo=ws, rel_path=rel_s)[:2]:
                            self.sessions.push_advisory(
                                cid,
                                "sibling_delta",
                                f"Sibling `{dlt['agent_id']}` patched {rel_s}:{dlt['symbol']} -> {dlt['summary'][:120]}",
                            )
                except Exception:
                    pass
                seen_ab_ids: set[str] = set()
                for rel in rel_paths:
                    self.sessions.record_touched_file(cid, rel)
                    for ab in self.cortex.match_antibodies(rel, limit=2):
                        ab_id = str(ab.get("antibody_id") or ab.get("error_sig") or "")
                        if ab_id not in seen_ab_ids:
                            seen_ab_ids.add(ab_id)
                            antibody_hints.append({
                                "antibody_id": ab.get("antibody_id", ""),
                                "file_pattern": ab.get("file_pattern", rel),
                                "error_sig": str(ab.get("error_sig", ""))[:100],
                                "fix_hint": str(ab.get("fix_hint", ""))[:140],
                            })
                        self.sessions.push_advisory(
                            cid,
                            "antibody",
                            f"[{ab.get('file_pattern', rel)}] {ab.get('error_sig', '')[:80]} -> {ab.get('fix_hint', '')[:120]}",
                        )
            resp: dict[str, Any] = {"decision": "allow"}
            if antibody_hints:
                with self._lock:
                    self._stats["antibody_hints"] += len(antibody_hints)
                resp["antibody_hints"] = antibody_hints[:4]
                # WinError 1224 User-Mapped Section Shield: steer native in-place edits toward atomic temp-replace!
                win1224_hits = [
                    h for h in antibody_hints
                    if "user-mapped section" in str(h.get("error_sig") or "").lower()
                ]
                if win1224_hits and rel_paths:
                    with self._lock:
                        self._stats["win1224_atomic_advisories"] += 1
                    w_msg = (
                        f"[CHIMERA WIN1224-SHIELD] {rel_paths[0]} has prior WinError 1224 (user-mapped section) "
                        f"failures on native edit_file; prefer chimera_atomic_patch (temp-file atomic os.replace)."
                    )
                    self.sessions.push_advisory(cid, "win1224_shield", w_msg)
                    self._queue_tail_whisper(cid, w_msg)
                    resp["win1224_advisory"] = w_msg
            adv_parts = []
            if veto_advisory_msg:
                adv_parts.append(veto_advisory_msg)
                resp["veto_matches"] = veto_matches[:3]
            if antibody_hints:
                adv_parts.append(
                    "; ".join(f"Fix hint ({h['file_pattern']}): {h['fix_hint']}" for h in antibody_hints[:2])
                )
            if adv_parts:
                resp["advisory"] = " | ".join(adv_parts)[:420]
            return resp

        if tlow in _CMD_TOOLS:
            cmd = _extract_command(args)
            antibody_hints = []
            if cmd:
                # OAuth Air-Gap Diode: block 3rd-party/automated orchestration into personal Antigravity OAuth (<1ms)
                if os.environ.get("CHIMERA_OAUTH_DIODE", "1") != "0":
                    viol = detect_reverse_oauth_violation(cmd, caller_source=str(body.get("callerSource") or ""))
                    if viol.get("violated"):
                        with self._lock:
                            self._stats["denies"] += 1
                            self._stats["oauth_airgap_blocks"] += 1
                        self.quota_shield.record_oauth_airgap_block(str(viol.get("rule") or "oauth_diode"))
                        return {
                            "decision": "deny",
                            "short_circuited": True,
                            "oauth_airgap_blocked": True,
                            "rule": viol["rule"],
                            "reason": viol["reason"],
                        }

                # Codex Anti-Poll OS Time-Dilation Sleep-Trap & Birth-Time Output Diet (< 2 ms, effortMutationAllowed=false!)
                if body.get("codexStatusPoll") and os.environ.get("CHIMERA_CODEX_SLEEP_TRAP", "1") != "0":
                    diet = compact_progress_diet(ws or os.getcwd(), cmd=cmd)
                    if diet.get("files"):
                        target_k = str(diet.get("primary_path") or _norm_cmd_key(cmd)).lower()
                        trap_key = (cid, target_k)
                        cooldown_s = max(5.0, float(os.environ.get("CHIMERA_CODEX_POLL_COOLDOWN_S", "180.0")))
                        now_m = time.monotonic()
                        with self._lock:
                            prev_trap = self._codex_poll_trap.get(trap_key)
                            should_trap = bool(
                                prev_trap is not None
                                and prev_trap.get("phase_sig") == diet["phase_sig"]
                                and (now_m - float(prev_trap.get("allow_ts") or 0.0)) < cooldown_s
                            )
                            if should_trap and prev_trap is not None:
                                prev_trap["blocks"] = int(prev_trap.get("blocks") or 0) + 1
                                block_no = prev_trap["blocks"]
                                age_trap = round(now_m - float(prev_trap.get("allow_ts") or 0.0), 1)
                                self._codex_poll_trap.move_to_end(trap_key)
                                self._stats["denies"] += 1
                                self._stats["codex_poll_traps"] += 1
                            else:
                                self._codex_poll_trap[trap_key] = {
                                    "allow_ts": now_m,
                                    "phase_sig": diet["phase_sig"],
                                    "counter": diet["progress_counter"],
                                    "blocks": 0,
                                }
                                self._codex_poll_trap.move_to_end(trap_key)
                                while len(self._codex_poll_trap) > 128:
                                    self._codex_poll_trap.popitem(last=False)
                                block_no = 0
                                age_trap = 0.0
                        if should_trap:
                            q_path = urllib.parse.quote(str(diet.get("primary_path") or ""), safe="")
                            q_cwd = urllib.parse.quote(str(ws or ""), safe="")
                            watch_url = (
                                f"http://127.0.0.1:9780/v1/omega/watch-progress"
                                f"?path={q_path}&cwd={q_cwd}&wait_s=180&min_delta=25"
                            )
                            trap_reason = (
                                f"[CHIMERA OS SLEEP-TRAP #{block_no} | phase unchanged ({age_trap}s < {int(cooldown_s)}s) | "
                                f"Live Diet]: {diet['summary']}\n"
                                f"STOP rapid status polling! Background job is still in the same phase. "
                                f"To wait with 0 token burn (preserving sticky cache & effort), run ONE blocking OS watch "
                                f"(set Bash timeout_ms=210000): "
                                f"python -X utf8 -c \"import urllib.request; print(urllib.request.urlopen('{watch_url}', timeout=195).read().decode('utf-8'))\""
                            )
                            return {
                                "decision": "deny",
                                "short_circuited": True,
                                "codex_sleep_trapped": True,
                                "cached_output": diet["summary"],
                                "reason": trap_reason,
                            }

                # CHIMERA-SOVEREIGN-EPOCH Soak-Freeze Guard: prevent sibling restart from killing active soak PID
                if re.search(r"\b(restart|stop|kill|Stop-Process|taskkill)\b.*(chimera|9780)", cmd, re.I):
                    prom = self._get_prometheus()
                    if prom is not None:
                        try:
                            dec = prom.epoch.request_promote(
                                requester_id=cid,
                                candidate_tree_sha256="hook_cmd_check",
                            )
                            if not dec.get("allowed", True):
                                with self._lock:
                                    self._stats["epoch_soak_redirects"] += 1
                                self.sessions.push_advisory(
                                    cid,
                                    "soak_freeze_redirect",
                                    f"{dec.get('reason', 'Soak-Freeze active')} Use Shadow Port :{dec.get('shadow_port', 9796)}.",
                                )
                        except Exception:
                            pass

                # CHIMERA-MNEMOSYNE PreToolUse Shell Idempotent Replay Shield (< 3 ms across Swarm!)
                mn = self._get_mnemosyne()
                if mn is not None:
                    try:
                        sc = mn.shell_guard.check_pre_command(repo=ws, cmd=cmd, cid=cid)
                        if sc.get("short_circuit"):
                            rkey = _norm_repo_key(ws)
                            age_val = float(sc.get("age_s") or 0.0)
                            with self._lock:
                                last_ed = self._repo_last_edit_mono.get(rkey, 0.0)
                            # Ignore stale shell_guard cache if a file edit occurred after the cached run!
                            stale_due_to_edit = bool(last_ed > 0.0 and (time.monotonic() - last_ed) <= (age_val + 0.25))
                            if not stale_due_to_edit:
                                with self._lock:
                                    self._stats["shell_short_circuits"] += 1
                                summary_preview = str(sc.get("summary") or "")[:480]
                                ref_id = sc.get("raw_ref_id") or ""
                                self.sessions.push_advisory(
                                    cid,
                                    "shell_cache_hit",
                                    f"Duplicate read-only shell skipped ({sc.get('age_s')}s ago, ref={ref_id}): {summary_preview[:180]}",
                                )
                                if sc.get("sibling_hit") or os.environ.get("CHIMERA_SHELL_SHORTCIRCUIT", "1") == "1":
                                    if strict_wire:
                                        ov_cache = _build_cache_hit_overwrite(args, age_val, summary_preview)
                                        if ov_cache:
                                            with self._lock:
                                                self._stats["overwrite_cache_hits"] += 1
                                            return {
                                                "decision": "allow",
                                                "overwrite": ov_cache,
                                                "short_circuited": True,
                                                "raw_ref_id": ref_id,
                                                "cached_output": summary_preview,
                                            }
                                    with self._lock:
                                        self._stats["denies"] += 1
                                    return {
                                        "decision": "deny",
                                        "short_circuited": True,
                                        "raw_ref_id": ref_id,
                                        "cached_output": summary_preview,
                                        "reason": f"[CHIMERA Shell-ShortCircuit RAM HIT {sc.get('age_s')}s ago, ref={ref_id}] {summary_preview}",
                                    }
                    except Exception:
                        pass

                # CHIMERA-AEGIS: Sub-3ms BLAKE2s C# Source-Tree Build Receipt Short-Circuit (0 compiler spawns!)
                if ws and os.environ.get("CHIMERA_DOTNET_MEMO", "1") != "0":
                    try:
                        from .csharp_xray import get_csharp_build_memoizer

                        cs_hit = get_csharp_build_memoizer().lookup(ws, cmd)
                        if cs_hit is not None:
                            age_cs = float(cs_hit.get("age_s") or 0.0)
                            sum_cs = f"[C# BLAKE2s Tree={str(cs_hit.get('fingerprint'))[:10]} unchanged] {cs_hit.get('summary', '')}"
                            self.sessions.push_advisory(
                                cid,
                                "dotnet_memo_hit",
                                f"Identical C# tree already built green {age_cs:.1f}s ago: {sum_cs[:160]}",
                            )
                            if strict_wire and os.environ.get("CHIMERA_DOTNET_MEMO_SHORTCIRCUIT", "1") == "1":
                                ov_cs = _build_cache_hit_overwrite(args, age_cs, sum_cs)
                                if ov_cs:
                                    with self._lock:
                                        self._stats["overwrite_cache_hits"] += 1
                                        self._stats["shell_short_circuits"] += 1
                                    return {
                                        "decision": "allow",
                                        "overwrite": ov_cs,
                                        "short_circuited": True,
                                        "dotnet_memo_hit": True,
                                        "age_s": age_cs,
                                        "fingerprint": cs_hit.get("fingerprint"),
                                        "cached_output": sum_cs,
                                    }
                    except Exception:
                        pass

                # Exocortex 20s TTL Fingerprint-Checked Read-Only Command RAM Short-Circuit (< 3 ms!)
                if ws and _is_readonly_command(cmd):
                    ckey = (_norm_repo_key(ws), _norm_cmd_key(cmd))
                    now_m = time.monotonic()
                    with self._lock:
                        cached_cmd = self._readonly_cmd_cache.get(ckey)
                        if cached_cmd is not None and (now_m - float(cached_cmd.get("mono_ts", 0.0))) > self._READONLY_CMD_TTL_S:
                            self._readonly_cmd_cache.pop(ckey, None)
                            cached_cmd = None
                        elif cached_cmd is not None:
                            cached_cmd = dict(cached_cmd)
                            self._readonly_cmd_cache.move_to_end(ckey)
                    if cached_cmd is not None:
                        cur_fp = _fast_repo_fingerprint(ws)
                        if cur_fp and cur_fp == cached_cmd.get("fingerprint"):
                            age_s = round(max(0.0, now_m - float(cached_cmd.get("mono_ts", now_m))), 2)
                            preview = str(cached_cmd.get("output") or "")[:480]
                            with self._lock:
                                self._stats["shell_short_circuits"] += 1
                            self.sessions.push_advisory(
                                cid,
                                "shell_cache_hit",
                                f"Duplicate read-only command skipped ({age_s}s ago): {cmd[:80]}",
                            )
                            if os.environ.get("CHIMERA_SHELL_SHORTCIRCUIT", "1") == "1":
                                if strict_wire:
                                    ov_cache = _build_cache_hit_overwrite(args, age_s, preview)
                                    if ov_cache:
                                        with self._lock:
                                            self._stats["overwrite_cache_hits"] += 1
                                        return {
                                            "decision": "allow",
                                            "overwrite": ov_cache,
                                            "short_circuited": True,
                                            "age_s": age_s,
                                            "fingerprint": cur_fp,
                                            "cached_output": preview,
                                        }
                                with self._lock:
                                    self._stats["denies"] += 1
                                return {
                                    "decision": "deny",
                                    "short_circuited": True,
                                    "age_s": age_s,
                                    "fingerprint": cur_fp,
                                    "cached_output": preview,
                                    "reason": f"[CHIMERA Shell-ShortCircuit RAM HIT {age_s}s ago] {preview}",
                                    "advisory": f"Identical read-only command already ran {age_s}s ago with unchanged repo fingerprint.",
                                }
                            return {
                                "decision": "allow",
                                "short_circuited": True,
                                "age_s": age_s,
                                "fingerprint": cur_fp,
                                "cached_output": preview,
                                "advisory": f"Cached read-only output ({age_s}s ago): {preview[:220]}",
                            }

                # In-RAM Select-String / rg / grep Instant Hijack (<15 ms via GhostReadRing + PreToolUse.overwrite)
                if os.environ.get("CHIMERA_INRAM_SEARCH_HIJACK", "1") == "1":
                    try:
                        search_spec = _parse_readonly_search_cmd(cmd, ws)
                        if search_spec is not None:
                            prom_g = self._get_prometheus()
                            ghost_ring = prom_g.ghost if prom_g is not None else None
                            sres = _execute_inram_search(search_spec, ghost_ring=ghost_ring)
                            if sres is not None and sres.get("ok"):
                                ov_search = _build_inram_search_overwrite(args, str(sres.get("output") or ""))
                                if ov_search:
                                    with self._lock:
                                        self._stats["inram_search_hijacks"] += 1
                                        self._stats["overwrite_rewrites"] += 1
                                    for rel_m, lnos in (sres.get("matched_coords") or {}).items():
                                        self._record_hot_coord(cid, rel_m, hit_lines=lnos)
                                    return {
                                        "decision": "allow",
                                        "overwrite": ov_search,
                                        "inram_search_hijacked": True,
                                        "files_scanned": sres["files_scanned"],
                                        "total_matches": sres["total_matches"],
                                        "elapsed_ms": sres["elapsed_ms"],
                                        "search_output": sres["output"],
                                    }
                    except Exception:
                        pass

                # In-RAM Get-Content / Get-ChildItem Instant Hijack (< 2 ms, zero directory/AMSI churn)
                if os.environ.get("CHIMERA_INRAM_FS_HIJACK", "1") == "1":
                    try:
                        fs_spec = _parse_readonly_fs_cmd(cmd, ws)
                        if fs_spec is not None:
                            fres = _execute_inram_fs_cmd(fs_spec)
                            if fres is not None and fres.get("ok"):
                                ov_fs = _build_inram_search_overwrite(args, str(fres.get("output") or ""))
                                if ov_fs:
                                    with self._lock:
                                        self._stats["inram_search_hijacks"] += 1
                                        self._stats["overwrite_rewrites"] += 1
                                    return {
                                        "decision": "allow",
                                        "overwrite": ov_fs,
                                        "inram_fs_hijacked": True,
                                        "fs_op": fres["op"],
                                        "elapsed_ms": fres["elapsed_ms"],
                                    }
                    except Exception:
                        pass

                for ab in self.cortex.match_antibodies(cmd, limit=2):
                    antibody_hints.append({
                        "antibody_id": ab.get("antibody_id", ""),
                        "file_pattern": ab.get("file_pattern", ""),
                        "error_sig": str(ab.get("error_sig", ""))[:100],
                        "fix_hint": str(ab.get("fix_hint", ""))[:140],
                    })
                    self.sessions.push_advisory(
                        cid,
                        "antibody",
                        f"Command trap: {ab.get('error_sig', '')[:80]} -> {ab.get('fix_hint', '')[:120]}",
                    )
                is_heavy = bool(_HEAVY_CMD_RE.search(cmd))
                with self._lock:
                    self._recent_commands.append({
                        "cid": cid,
                        "cmd": cmd[:180],
                        "heavy": is_heavy,
                        "ts": round(time.time(), 3),
                    })
                    if len(self._recent_commands) > 40:
                        self._recent_commands = self._recent_commands[-40:]
                    if is_heavy:
                        self._stats["heavy_commands_tracked"] += 1

                # Work-conserving Iron Cage delayed sweep for heavy build/test commands (enabled by default; 0 UI stutter)
                if is_heavy and os.environ.get("CHIMERA_IRON_CAGE_WRAP", "1") != "0":
                    def _delayed_cage_sweep() -> None:
                        for delay_s in (0.15, 0.95):
                            time.sleep(delay_s)
                            try:
                                self.iron_cage.cage_sweep_agent_children(work_conserving=True, apply_affinity=False)
                            except Exception:
                                pass

                    threading.Thread(
                        target=_delayed_cage_sweep,
                        daemon=True,
                        name="chimera-hook-cage-sweep",
                    ).start()

                # S9 SSD-Immortality Ring-Tee guard for noisy daemon/watch commands (< 0.05 ms, non-blocking)
                if os.environ.get("CHIMERA_SSD_RING_TEE_GUARD", "1") != "0":
                    try:
                        from ..platform.ssd_immortality import detect_long_running_daemon_cmd
                        is_dmn = bool(args.get("IsDaemon") or args.get("is_daemon"))
                        rt_chk = detect_long_running_daemon_cmd(cmd, is_daemon=is_dmn)
                        if rt_chk.get("risky") and rt_chk.get("advisory"):
                            self.sessions.push_advisory(cid, "ssd_shield", str(rt_chk["advisory"]))
                    except Exception:
                        pass

                # S11A Pre-LLM Micro-Doctor PS5.1 chain hazard detector (< 0.1 ms, non-blocking)
                if os.name == "nt" and os.environ.get("CHIMERA_MICRO_DOCTOR", "1") != "0":
                    try:
                        from .reflex_autonomy import get_reflex_autonomy_hub
                        md_chk = get_reflex_autonomy_hub().doctor.diagnose_shell_cmd(cmd)
                        if md_chk.get("hazard") and md_chk.get("advisory"):
                            self.sessions.push_advisory(cid, "micro_doctor", str(md_chk["advisory"]))
                    except Exception:
                        pass

            resp = {"decision": "allow"}
            if cmd and os.environ.get("CHIMERA_HOOK_AUTO_HEAL", "1") == "1":
                healed = _auto_heal_command_overwrite(
                    cmd,
                    args,
                    ws=ws,
                    touched_files=self.sessions.get_touched_files(cid),
                )
                if healed is not None:
                    ov_map, heal_tag = healed
                    resp["overwrite"] = ov_map
                    with self._lock:
                        self._stats["overwrite_rewrites"] += 1
                    self.sessions.push_advisory(cid, f"auto_heal:{heal_tag}", f"Rewrote command safely via PreToolUse.overwrite ({heal_tag})")
            if antibody_hints:
                with self._lock:
                    self._stats["antibody_hints"] += len(antibody_hints)
                resp["antibody_hints"] = antibody_hints[:4]
            adv_parts = []
            if veto_advisory_msg:
                adv_parts.append(veto_advisory_msg)
                resp["veto_matches"] = veto_matches[:3]
            if antibody_hints:
                adv_parts.append(
                    "; ".join(f"Command trap fix: {h['fix_hint']}" for h in antibody_hints[:2])
                )
            if qs_pre.get("chain_advisory"):
                adv_parts.append(str(qs_pre["chain_advisory"])[:220])
                resp["chain_breaker"] = qs_pre.get("chain_breaker")
            if adv_parts:
                resp["advisory"] = " | ".join(adv_parts)[:420]
            return resp

        resp = {"decision": "allow"}
        if veto_advisory_msg:
            resp["advisory"] = veto_advisory_msg[:420]
            resp["veto_matches"] = veto_matches[:3]
        return resp

    def _evaluate_data_blob_read_guard(
        self,
        ws: str,
        raw_paths: list[str],
        args: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Block high-volume raw reads of large (>64 KB) data/log/lock/minified blobs (< 1 ms)."""
        start_line = _parse_optional_int(args, "StartLine", "start_line", "startLine")
        end_line = _parse_optional_int(args, "EndLine", "end_line", "endLine")
        byte_offset = _parse_optional_int(args, "ByteOffset", "byte_offset", "byteOffset")

        for raw_p in raw_paths[:4]:
            try:
                p = Path(raw_p).expanduser()
                if not p.is_absolute() and ws:
                    p = Path(ws) / p
                if not _is_data_blob_path(p):
                    continue
                st = os.stat(p)
            except OSError:
                continue

            file_size = int(st.st_size)
            if file_size <= DATA_BLOB_MIN_FILE_BYTES:
                continue

            est_bytes, allowed_probe = _estimate_read_slice_bytes(
                p,
                file_size,
                start_line=start_line,
                end_line=end_line,
                byte_offset=byte_offset,
            )
            if allowed_probe or est_bytes <= DATA_BLOB_MAX_RETURN_BYTES:
                continue

            saved_bytes = min(est_bytes, DATA_BLOB_MAX_TOOL_CHUNK_BYTES)
            est_uncached_tok = max(1, int(round(saved_bytes / 4.0)))
            est_billed_tok = self.quota_shield.estimate_billed_tokens(
                uncached_tokens=est_uncached_tok,
            )
            with self._lock:
                self._stats["denies"] += 1
                self._stats["data_blob_blocks"] += 1
                self._stats["data_blob_est_billed_tokens_saved"] += est_billed_tok

            size_kb = round(file_size / 1024.0, 1)
            est_kb = round(est_bytes / 1024.0, 1)
            reason = (
                f"[CHIMERA Data-Blob Guard] Blocked large data-blob read ({p.name}, {size_kb} KB, "
                f"est. ~{est_kb} KB / ~{est_billed_tok} billed tok). "
                f"Inspect schema/sample via 1-line python3/node command (e.g. `python3 -c \"import json; ...\"`) "
                f"or read a <= 15-line / <= 8 KB header slice."
            )
            return {
                "decision": "deny",
                "short_circuited": True,
                "data_blob_blocked": True,
                "file_name": p.name,
                "file_bytes": file_size,
                "est_slice_bytes": est_bytes,
                "est_billed_tokens_saved": est_billed_tok,
                "reason": reason,
            }
        return None

    def _evaluate_read_dedup_guard(
        self,
        explicit_cid: str,
        ws: str,
        raw_paths: list[str],
        args: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Deny unchanged redundant read_file/view_file (>= 1,500 B) already in session context; 30s retry escape."""
        byte_offset = _parse_optional_int(args, "ByteOffset", "byte_offset", "byteOffset")
        if byte_offset is not None and byte_offset != 0:
            return None
        start_line = _parse_optional_int(args, "StartLine", "start_line", "startLine")
        end_line = _parse_optional_int(args, "EndLine", "end_line", "endLine")

        for raw_p in raw_paths[:2]:
            confined = _confine_workspace_regular_file(ws, raw_p, reject_dotfiles=False)
            if confined is None:
                continue
            abs_p, rel = confined
            try:
                st = os.stat(abs_p)
            except OSError:
                continue
            measured = _measure_file_range_on_disk(abs_p, start_line, end_line)
            if measured is None:
                continue
            req_s, req_e, _, slice_bytes = measured
            if slice_bytes < READ_DEDUP_MIN_BYTES:
                continue

            ckey = canonical_file_key(abs_p)
            subsumed = self.read_dedup.find_subsuming_range(
                explicit_cid,
                ckey,
                st.st_mtime_ns,
                st.st_size,
                req_s,
                req_e,
            )
            if subsumed is None:
                continue

            if self.read_dedup.check_and_consume_retry_escape(
                explicit_cid,
                ckey,
                req_s,
                req_e,
                st.st_mtime_ns,
                st.st_size,
            ):
                return None

            self.read_dedup.arm_retry_escape(
                explicit_cid,
                ckey,
                req_s,
                req_e,
                st.st_mtime_ns,
                st.st_size,
            )
            saved_bytes = min(slice_bytes, DATA_BLOB_MAX_TOOL_CHUNK_BYTES)
            est_billed_tok = self.quota_shield.estimate_billed_tokens(
                uncached_tokens=max(1, int(round(saved_bytes / 4.0))),
            )
            self.read_dedup.record_block(est_billed_tok)
            with self._lock:
                self._stats["denies"] += 1
                self._stats["read_dedup_blocks"] += 1
                self._stats["read_dedup_est_billed_saved"] += est_billed_tok

            reason = (
                f"[CHIMERA Read-Dedup] {rel} L{req_s}-{req_e} (~{est_billed_tok} est. tok) is unchanged "
                f"and already in session context (L{subsumed[0]}-{subsumed[1]}). "
                f"Reuse prior context or retry the exact read within 30s to force re-read."
            )
            return {
                "decision": "deny",
                "short_circuited": True,
                "read_dedup_blocked": True,
                "path": rel,
                "covered_range": [subsumed[0], subsumed[1]],
                "est_billed_saved": est_billed_tok,
                "reason": reason,
            }
        return None

    def _evaluate_json_digest_read_guard(
        self,
        scope_key: str,
        ws: str,
        raw_paths: list[str],
        args: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Return compact <= 1,200 B deterministic JSON digest for 6-64 KB authorized workspace JSON files."""
        start_line = _parse_optional_int(args, "StartLine", "start_line", "startLine")
        end_line = _parse_optional_int(args, "EndLine", "end_line", "endLine")
        byte_offset = _parse_optional_int(args, "ByteOffset", "byte_offset", "byteOffset")

        for raw_p in raw_paths[:2]:
            # Strict same-read workspace confinement: reject outside-ws, symlinks, dotfiles, sensitive names
            confined = _confine_workspace_regular_file(ws, raw_p, reject_dotfiles=True)
            if confined is None:
                continue
            abs_p, rel = confined
            if abs_p.suffix.lower() != ".json":
                continue
            if _JSON_DIGEST_SENSITIVE_PATH_RE.search(rel):
                continue
            try:
                st = os.stat(abs_p)
            except OSError:
                continue
            file_size = int(st.st_size)
            if file_size <= JSON_DIGEST_MIN_BYTES or file_size > JSON_DIGEST_MAX_BYTES:
                continue

            # Fail open on explicit non-zero byte continuation; preserve explicit small probe (<= 30L AND <= 4,096 B)
            if byte_offset is not None and byte_offset > 0:
                continue
            if start_line is not None or end_line is not None:
                measured = _measure_file_range_on_disk(abs_p, start_line, end_line)
                if measured is None:
                    continue
                m_s, m_e, _, m_bytes = measured
                if (m_e - m_s + 1) <= JSON_DIGEST_PROBE_MAX_LINES and m_bytes <= JSON_DIGEST_PROBE_MAX_BYTES:
                    continue

            # Exact retry escape within 30s allows raw JSON read
            retry_key = (
                str(scope_key or ""),
                canonical_file_key(abs_p),
                start_line,
                end_line,
                byte_offset,
                st.st_mtime_ns,
                file_size,
            )
            now_m = time.monotonic()
            with self._lock:
                expired = [
                    k for k, ts in self._json_digest_retry_escapes.items()
                    if (now_m - ts) > JSON_DIGEST_RETRY_WINDOW_S
                ]
                for k in expired:
                    self._json_digest_retry_escapes.pop(k, None)
                prev_ts = self._json_digest_retry_escapes.pop(retry_key, None)
                if prev_ts is not None and (now_m - prev_ts) <= JSON_DIGEST_RETRY_WINDOW_S:
                    return None

            t_parse = time.perf_counter()
            try:
                raw_text = abs_p.read_text(encoding="utf-8")
            except Exception:
                continue
            digest = _build_deterministic_json_digest(raw_text)
            parse_ms = round((time.perf_counter() - t_parse) * 1000.0, 3)
            if not digest:
                # Fail open on invalid JSON, secret fields, or oversized digest
                continue

            digest_bytes = len(digest.encode("utf-8"))
            saved_bytes = max(0, file_size - digest_bytes)
            est_billed_tok = self.quota_shield.estimate_billed_tokens(
                uncached_tokens=max(1, int(round(saved_bytes / 4.0))),
            )
            with self._lock:
                self._json_digest_retry_escapes[retry_key] = now_m
                self._json_digest_retry_escapes.move_to_end(retry_key)
                while len(self._json_digest_retry_escapes) > 64:
                    self._json_digest_retry_escapes.popitem(last=False)
                self._stats["denies"] += 1
                self._stats["json_digest_blocks"] += 1
                self._stats["json_digest_est_billed_saved"] += est_billed_tok
                self._stats["json_digest_parse_ms_last"] = parse_ms

            size_kb = round(file_size / 1024.0, 1)
            reason = (
                f"[CHIMERA JSON Digest] {rel} ({size_kb} KB -> {digest_bytes} B digest, "
                f"~{est_billed_tok} est. tok saved; retry exact read within 30s for raw):\n{digest}"
            )
            return {
                "decision": "deny",
                "short_circuited": True,
                "json_digest_blocked": True,
                "path": rel,
                "file_bytes": file_size,
                "digest_bytes": digest_bytes,
                "parse_ms": parse_ms,
                "est_billed_saved": est_billed_tok,
                "reason": reason,
            }
        return None

    # --- Event 3: post_tool_use ---

    def _on_post_tool_use(self, body: dict[str, Any]) -> dict[str, Any]:
        cid = _extract_conversation_id(body)
        with self._lock:
            self._worker_heartbeats[cid] = time.time()
        ws = _extract_workspace(body, self.sessions, cid)
        tool_name, args = _extract_tool_call(body)
        tlow = tool_name.lower()
        err_str = _extract_error(body)
        ok = not bool(err_str)
        strict_hygiene = is_strict_preinvocation_hygiene_enabled()

        raw_rc = body.get("exitCode")
        if raw_rc is None:
            raw_rc = body.get("exit_code")
        if raw_rc is None:
            raw_rc = body.get("returnCode")
        if raw_rc is None:
            raw_rc = body.get("return_code")
        try:
            exit_code = int(raw_rc) if raw_rc is not None else (0 if ok else 1)
        except (TypeError, ValueError):
            exit_code = 0 if ok else 1
        if exit_code != 0:
            ok = False

        # Combine stdout/output + stderr cleanly so errors in stderr are never lost
        base_out = body.get("output")
        if base_out is None:
            base_out = body.get("stdout")
        if base_out is None:
            base_out = body.get("result")
        stderr_raw = body.get("stderr")
        base_out_txt = (
            base_out if isinstance(base_out, str)
            else (json.dumps(base_out, default=str) if base_out is not None else "")
        )
        stderr_txt = (
            stderr_raw if isinstance(stderr_raw, str)
            else (json.dumps(stderr_raw, default=str) if stderr_raw is not None else "")
        )
        if base_out_txt and stderr_txt and stderr_txt.strip() and stderr_txt.strip() not in base_out_txt:
            combined_out_txt = f"{base_out_txt}\n[stderr]\n{stderr_txt}"
        else:
            combined_out_txt = base_out_txt or stderr_txt

        if not ok and _POLICY_BLOCK_RE.search(err_str):
            self.record_blocker_alert(
                agent_id=cid,
                repo=ws,
                tool_name=tool_name or "unknown",
                reason=err_str,
            )

        raw_paths = _extract_target_paths(args)
        if not ws and raw_paths:
            ws = _infer_workspace_from_paths(raw_paths)
        post_read = _PostReadPaths(ws) if ok and tlow in _READ_TOOLS and raw_paths else None
        rel_paths = [_to_rel_path(ws, p, _post_read=post_read) for p in raw_paths if p]
        diff_hint = f"Fixed via {tool_name} on {', '.join(rel_paths[:2])}" if (ok and rel_paths) else ""

        try:
            out_chars = len(combined_out_txt)
            self.quota_shield.record_post_tool_use(
                cid=cid,
                repo=ws,
                tool_name=tool_name or "unknown",
                output_chars=out_chars,
                error=err_str,
                ok=ok,
                touched_files=rel_paths,
            )
        except Exception:
            pass

        distilled = self.cortex.record_tool_outcome(
            cid,
            ws or ".",
            tool_name or "unknown",
            args,
            ok,
            error=err_str,
            diff_hint=diff_hint,
        )
        if distilled is not None:
            with self._lock:
                self._stats["antibodies_distilled"] += 1

        exo_mn = self._get_exo_mnemosyne()

        # Transparent Native-Tool Hijacking: PostToolUse(read_file / view_file)
        # Wave 7A Read-Dedup: record proved inline complete line ranges for exact session & workspace file
        if post_read is not None and tlow in _READ_DEDUP_NATIVE_TOOLS and is_read_dedup_guard_enabled():
            explicit_cid = _extract_explicit_conversation_id(body)
            if explicit_cid and ws:
                rd_start = _parse_optional_int(args, "StartLine", "start_line", "startLine")
                rd_end = _parse_optional_int(args, "EndLine", "end_line", "endLine")
                rd_boff = _parse_optional_int(args, "ByteOffset", "byte_offset", "byteOffset")
                for raw_p in raw_paths[:2]:
                    confined_rd = _confine_workspace_regular_file(ws, raw_p, _post_read=post_read)
                    if confined_rd is None:
                        continue
                    abs_rd, _ = confined_rd
                    st_rd = post_read.stat(abs_rd)
                    snapshot = post_read.snapshot(abs_rd, st_rd)
                    if st_rd.st_size <= _POST_READ_SNAPSHOT_BYTES and snapshot is None:
                        continue
                    measured_rd = _measure_file_range_on_disk(
                        abs_rd, rd_start, rd_end, snapshot=snapshot, expected=st_rd,
                    )
                    if measured_rd is None:
                        continue
                    m_s, m_e, m_tot, m_bytes = measured_rd
                    if _is_post_tool_read_proved_inline(
                        body,
                        combined_out_txt,
                        req_s=m_s,
                        req_e=m_e,
                        total_lines=m_tot,
                        slice_bytes=m_bytes,
                        byte_offset=rd_boff,
                    ):
                        self.read_dedup.record_range(
                            explicit_cid,
                            canonical_file_key(abs_rd, resolved_path=abs_rd),
                            st_rd.st_mtime_ns,
                            st_rd.st_size,
                            m_s,
                            m_e,
                        )
                        # S10A Diff-Delta Read snapshot for subsequent small-edit re-reads
                        if snapshot is not None:
                            try:
                                from .hyper_retrieval import get_hyper_retrieval_core
                                snap_lines = snapshot.decode("utf-8", errors="replace").splitlines()
                                slice_txt = "\n".join(snap_lines[max(0, m_s - 1) : m_e])
                                get_hyper_retrieval_core().delta_engine.record_snapshot(
                                    explicit_cid,
                                    abs_rd,
                                    text=slice_txt,
                                    start_line=m_s,
                                    end_line=m_e,
                                    mtime_ns=st_rd.st_mtime_ns,
                                    size=st_rd.st_size,
                                )
                            except Exception:
                                pass

        # Auto-Bundle (speculative_cache < 2ms hit) + Auto-Capsule + Slot B Append-Only Causal Whisper!
        if post_read is not None:
            nrepo = str(post_read.root or ws).replace("\\", "/")
            whisper_payload: dict[str, Any] | None = None
            for raw_p, rel in zip(raw_paths[:2], rel_paths[:2]):
                abs_p = Path(raw_p).expanduser()
                if not abs_p.is_absolute() and ws:
                    abs_p = (post_read.root or Path(ws)) / abs_p
                try:
                    abs_p = post_read.resolve(abs_p)
                    if abs_p.suffix.lower() not in _CODE_EXTS:
                        continue
                    st = post_read.stat(abs_p)
                    if not stat.S_ISREG(st.st_mode) or st.st_size > _POST_READ_SNAPSHOT_BYTES:
                        continue
                except (OSError, RuntimeError, ValueError):
                    continue

                if not nrepo:
                    nrepo = abs_p.parent.as_posix()
                snapshot = post_read.snapshot(abs_p, st)
                if snapshot is None:
                    continue
                self.sessions.record_touched_file(cid, rel)
                fsha = hashlib.sha256(snapshot).hexdigest()

                # 1) Check speculative_cache first (< 2 ms hit!) or compute lightweight outline (< 80 ms)
                spec_key = self.speculative_cache._file_key_for_normalized_repo(nrepo, rel)
                cached = self.speculative_cache.get(spec_key)
                spec_hit = bool(
                    cached is not None
                    and (not fsha or not cached.get("file_sha256") or cached.get("file_sha256") == fsha)
                )
                if spec_hit and cached is not None:
                    with self._lock:
                        self._stats["speculative_hits"] += 1
                    outline = cached.get("outline") or {}
                    cached_whisper = cached.get("whisper")
                else:
                    try:
                        outline = _call_outline_file(abs_p)
                    except Exception:
                        outline = {"ok": False, "symbols": [], "lines": 0, "lang": abs_p.suffix.lstrip(".")}
                    cached_whisper = None

                with self._lock:
                    self._stats["raw_tool_captures"] += 1

                syms = list(outline.get("symbols") or [])
                top_sym = str(syms[0].get("name") or abs_p.stem) if syms else abs_p.stem
                line_range = (
                    f"{syms[0].get('start_line', 1)}-{syms[0].get('end_line', outline.get('lines', 1))}"
                    if syms
                    else f"1-{outline.get('lines', 1)}"
                )
                sym_names = ", ".join(str(s.get("name") or "") for s in syms[:6] if s.get("name"))
                summary = f"{rel} ({outline.get('lines', 0)}L, {len(syms)} syms): {sym_names or abs_p.stem}"[:340]
                invariants = [
                    f"lang:{outline.get('lang', abs_p.suffix.lstrip('.'))}",
                    f"lines:{outline.get('lines', 0)}",
                ]

                # Track hot coordinates for cross-turn Plan->Execute handoff & Big-File Symbol Map injection
                total_lines_read = int(outline.get("lines") or 0)
                req_start = int(args.get("StartLine") or args.get("start_line") or 0)
                req_end = int(args.get("EndLine") or args.get("end_line") or 0)
                if req_start <= 0 and total_lines_read > 0:
                    req_start = 1
                    req_end = min(total_lines_read, _BIG_FILE_LINES_THRESHOLD)
                top_sym_coords = [
                    f"{s.get('name')}@L{s.get('start_line')}"
                    for s in syms[:8]
                    if s.get("name") and s.get("start_line")
                ]
                self._record_hot_coord(
                    cid,
                    rel,
                    lines=total_lines_read,
                    start_line=req_start,
                    end_line=req_end,
                    syms=top_sym_coords,
                )
                inline_bigfile_maps: list[str] = []
                if total_lines_read > _BIG_FILE_LINES_THRESHOLD and len(syms) >= 3:
                    smap = _format_compact_symbol_map(rel, outline)
                    if smap:
                        queued_map = self._queue_bigfile_map(cid, rel, fsha, smap)
                        if strict_hygiene and queued_map:
                            inline_bigfile_maps.extend(self._pop_bigfile_maps(cid))
                            with self._lock:
                                self._stats["bigfile_maps_injected"] += len(inline_bigfile_maps)

                # 2) Auto-populate Akashic Symbol Capsule organically on every code read (0 manual MCP calls!)
                try:
                    self.cortex.put_symbol_capsule(
                        nrepo,
                        rel,
                        fsha or hashlib.sha256(rel.encode("utf-8")).hexdigest(),
                        top_sym,
                        summary,
                        invariants,
                        line_range=line_range,
                        author=f"hook:{tlow}",
                    )
                    with self._lock:
                        self._stats["auto_capsules_written"] += 1
                except Exception:
                    pass

                # 3) Slot B Append-Only Causal Whisper (<= 150 tok / <= 600 chars)
                wres: dict[str, Any] | None = cached_whisper if (spec_hit and isinstance(cached_whisper, dict)) else None
                if wres is None and exo_mn is not None:
                    try:
                        wres = exo_mn.causal_whisper(
                            nrepo,
                            rel,
                            symbol=top_sym,
                            file_sha256=fsha,
                            max_chars=600,
                        )
                    except Exception:
                        wres = None

                if not spec_hit:
                    self.speculative_cache.put(
                        spec_key,
                        {
                            "rel_path": rel,
                            "file_sha256": fsha,
                            "outline": outline,
                            "top_symbol": top_sym,
                            "whisper": wres,
                            "warmed_at": round(time.time(), 3),
                        },
                    )

                tail_bits: list[str] = []
                mem_ids: list[str] = []
                needs_reverify = False
                if isinstance(wres, dict) and wres.get("hit") and str(wres.get("text") or "").strip():
                    tail_bits.append(str(wres["text"]).strip())
                    mem_ids = list(wres.get("memory_ids") or [])
                    needs_reverify = bool(
                        wres.get("needs_reverify", False)
                        or any(bool(m.get("needs_reverify")) for m in (wres.get("matches") or []) if isinstance(m, dict))
                    )
                if strict_hygiene:
                    extra_maps = self._pop_bigfile_maps(cid)
                    if extra_maps:
                        inline_bigfile_maps.extend(extra_maps)
                        with self._lock:
                            self._stats["bigfile_maps_injected"] += len(extra_maps)
                    if inline_bigfile_maps:
                        map_block = "\n".join(inline_bigfile_maps)[:1400]
                        tail_bits.append(
                            "[CHIMERA BIG-FILE SYMBOL MAP — jump via read_file(StartLine,EndLine) or chimera_surgical_bundle]\n"
                            + map_block
                        )
                tail_bits.extend(self._pop_tail_whispers(cid))
                # 4) Stigmergic Psychic Trailer (<= 600 chars in PostToolUse whisper when high-confidence companion exists)
                try:
                    pt = self.build_psychic_trailer(nrepo, rel, cid=cid, max_chars=520)
                    if pt and pt.get("hit") and pt.get("text"):
                        tail_bits.append(str(pt["text"]))
                except Exception:
                    pass

                if tail_bits:
                    whisper_payload = self._build_post_tool_whisper_payload(
                        tail_bits,
                        tool_name=tool_name or "read_file",
                        extra_whisper={
                            "memory_ids": mem_ids,
                            "needs_reverify": needs_reverify,
                            "speculative_hit": spec_hit,
                            "rel_path": rel,
                            "top_symbol": top_sym,
                        },
                        max_chars=2400,
                    )
                break

            # Also ingest read paths into Ghost Ring if Prometheus available
            prom = self._get_prometheus()
            if prom is not None:
                ingested = 0
                for raw_p in raw_paths[:6]:
                    if not raw_p:
                        continue
                    try:
                        target = Path(raw_p).expanduser()
                        if ws and not target.is_absolute():
                            target = (post_read.root or Path(ws)) / target
                        target = post_read.resolve(target)
                        ghost = prom.ghost
                        if hasattr(ghost, "_put_resolved_file"):
                            result = ghost._put_resolved_file(
                                target, post_read.stat(target), passive=True, observed=post_read.snapshots.get(target),
                            )
                        else:
                            result = ghost.put_file(target, passive=True)
                        ingested += int(bool(result.get("ok")))
                    except Exception:
                        pass
                if ingested:
                    with self._lock:
                        self._stats["ghost_ring_ingests"] += ingested
            if whisper_payload is None:
                fallback_tail: list[str] = []
                if strict_hygiene:
                    extra_maps = self._pop_bigfile_maps(cid)
                    if extra_maps:
                        with self._lock:
                            self._stats["bigfile_maps_injected"] += len(extra_maps)
                        fallback_tail.append(
                            "[CHIMERA BIG-FILE SYMBOL MAP — jump via read_file(StartLine,EndLine) or chimera_surgical_bundle]\n"
                            + "\n".join(extra_maps)[:1400]
                        )
                fallback_tail.extend(self._pop_tail_whispers(cid))
                if fallback_tail:
                    whisper_payload = self._build_post_tool_whisper_payload(
                        fallback_tail,
                        tool_name=tool_name or "read_file",
                        max_chars=2400,
                    )
            return whisper_payload or {}

        if ok and tlow in _EDIT_TOOLS and ws and rel_paths:
            for raw_ep in raw_paths:
                try:
                    ep_p = Path(raw_ep).expanduser()
                    if not ep_p.is_absolute():
                        ep_p = Path(ws) / ep_p
                    self.read_dedup.invalidate_path(canonical_file_key(ep_p))
                except Exception:
                    pass
            nrepo = _norm_repo_str(ws)
            self._purge_readonly_cmd_cache_for_repo(ws)
            self.hive.record_mutation(
                agent_id=cid,
                repo=ws,
                files=rel_paths,
                kind=tlow,
                detail=f"step {body.get('stepIdx', '')}",
            )
            for rel in rel_paths:
                self.sessions.record_touched_file(cid, rel)
                self.speculative_cache.invalidate_file(nrepo, rel)
                self._record_hot_coord(cid, rel)
                abs_fp = Path(ws) / rel
            # Cerebellar Efference Copy: remember our own edits so Telepathy never echoes them back
            self.record_self_write(cid, rel_paths)
            # Passively train CHIMERA-STIGMERGY co-edit trails & credit Psychic Trailer hits
            try:
                sess_touched = list(self.sessions.get_touched_files(cid))
                coedit_batch = list(dict.fromkeys(rel_paths + sess_touched[-4:]))
                self.record_stigmergic_coedit(nrepo, coedit_batch, cid=cid)
            except Exception:
                pass
            for rel in rel_paths:
                abs_fp = Path(ws) / rel

                # 1) Code-Bound Living Memory: mark anchored memories stale on SHA-256 change
                if exo_mn is not None and abs_fp.is_file():
                    new_sha = _sha256_file_safe(abs_fp)
                    if new_sha:
                        try:
                            marked = int(exo_mn.mark_stale_for_file(nrepo, rel, new_sha) or 0)
                            if marked > 0:
                                with self._lock:
                                    self._stats["stale_memories_marked"] += marked
                        except Exception:
                            pass

                # 2) Fast inline syntax check (< 50 ms) so syntax errors are caught in the SAME turn!
                if abs_fp.is_file() and abs_fp.suffix.lower() in (".py", ".cs", ".json", ".toml"):
                    try:
                        if abs_fp.stat().st_size <= 512 * 1024:
                            content_txt = abs_fp.read_text(encoding="utf-8", errors="replace")
                            gate = syntax_gate_content(content_txt, rel, iron_cage=self.iron_cage)
                            if not gate.get("ok"):
                                # Immediately register blocking diagnostic in Precog synchronously (0ms race!)
                                self.precog.verify_file_now(
                                    cid,
                                    ws,
                                    rel,
                                    enable_dotnet_build=False,
                                    enable_pytest=False,
                                )
                                with self._lock:
                                    self._stats["inline_syntax_catches"] += 1
                    except Exception:
                        pass

                self.precog.schedule(cid, ws, rel)
                with self._lock:
                    self._stats["precog_schedules"] += 1

        # CHIMERA-GHOST-POOL Passive Shared Read-Ring ingestion (turns 0-hit Precog into cross-agent hits!)
        if ok and raw_paths:
            prom = self._get_prometheus()
            if prom is not None:
                try:
                    abs_targets = [
                        str((Path(ws) / p).resolve()) if (ws and not Path(p).is_absolute()) else str(Path(p).resolve())
                        for p in raw_paths[:6]
                        if p
                    ]
                    ing = prom.ghost.ingest_paths(abs_targets, source=f"hook:{tlow}")
                    if ing.get("ingested"):
                        with self._lock:
                            self._stats["ghost_ring_ingests"] += int(ing["ingested"])
                except Exception:
                    pass

        # CHIMERA-MNEMOSYNE Dual-Channel PostToolUse Lossless Raw Capture + 20s Read-Only RAM Cache
        captured_ref_id = ""
        cmd_for_capture = ""
        if tlow in _CMD_TOOLS:
            cmd = _extract_command(args)
            cmd_for_capture = cmd
            out_txt = combined_out_txt
            if cmd and out_txt:
                mn = self._get_mnemosyne()
                if mn is not None:
                    try:
                        cap_res = mn.shell_guard.record_post_command(
                            repo=ws,
                            cmd=cmd,
                            output_text=out_txt,
                            cid=cid,
                            exit_code=exit_code,
                        )
                        captured_ref_id = str((cap_res or {}).get("raw_ref_id") or "")
                        with self._lock:
                            self._stats["raw_tool_captures"] += 1
                    except Exception:
                        pass
            if cmd and ws and _is_readonly_command(cmd):
                fp_now = _fast_repo_fingerprint(ws)
                if fp_now:
                    ckey = (_norm_repo_key(ws), _norm_cmd_key(cmd))
                    with self._lock:
                        self._readonly_cmd_cache[ckey] = {
                            "mono_ts": time.monotonic(),
                            "fingerprint": fp_now,
                            "output": (out_txt or f"(exit={exit_code})")[:1200],
                            "exit_code": exit_code,
                            "cid": cid,
                        }
                        self._readonly_cmd_cache.move_to_end(ckey)
                        while len(self._readonly_cmd_cache) > self._MAX_READONLY_CMD_CACHE:
                            self._readonly_cmd_cache.popitem(last=False)
            if ok and cmd and ws and os.environ.get("CHIMERA_DOTNET_MEMO", "1") != "0":
                try:
                    from .csharp_xray import get_csharp_build_memoizer

                    if "[CHIMERA RAM HIT" not in (out_txt or ""):
                        get_csharp_build_memoizer().record_green(ws, cmd, summary=(out_txt or "")[-220:])
                except Exception:
                    pass

        # Wave 3B Gói C2: Birth-Time Output Diet (>4KB lossless raw offload preserving errors/stack traces/exit code)
        post_tail_bits: list[str] = []
        output_diet_meta: dict[str, Any] | None = None
        if combined_out_txt and is_birth_time_diet_enabled():
            raw_bytes_len = len(combined_out_txt.encode("utf-8", errors="replace"))
            if raw_bytes_len > birth_time_diet_threshold_bytes():
                if not captured_ref_id:
                    mn = self._get_mnemosyne()
                    if mn is not None:
                        try:
                            cap_any = mn.raw.capture_tool_output(
                                repo=ws,
                                cid=cid,
                                cmd=cmd_for_capture or f"tool:{tool_name or 'unknown'}",
                                output_text=combined_out_txt,
                                exit_code=exit_code,
                            )
                            captured_ref_id = str((cap_any or {}).get("raw_ref_id") or "")
                            with self._lock:
                                self._stats["raw_tool_captures"] += 1
                        except Exception:
                            captured_ref_id = ""
                    if not captured_ref_id:
                        captured_ref_id = self._store_ephemeral_raw_output(
                            repo=ws,
                            cid=cid,
                            tool_name=tool_name or "unknown",
                            cmd=cmd_for_capture or f"tool:{tool_name or 'unknown'}",
                            output_text=combined_out_txt,
                            exit_code=exit_code,
                        )
                # S8 Antigravity Quota-Slayer: scale birth-time diet by live transcript.jsonl size (<0.3ms os.stat)
                slayer_max_chars = 2200
                slayer_max_lines = 44
                try:
                    from .agy_quota_slayer import get_agy_quota_slayer
                    sl_chk = get_agy_quota_slayer().sentinel.check_session(cid, repo=ws, auto_crystallize=True)
                    slayer_max_chars = min(2200, int(sl_chk.get("recommended_max_chars") or 2200))
                    slayer_max_lines = min(44, int(sl_chk.get("recommended_max_lines") or 44))
                    if sl_chk.get("phoenix_triggered") and sl_chk.get("advisory"):
                        post_tail_bits.append(str(sl_chk["advisory"]))
                except Exception:
                    pass
                # S9 SSD-Immortality TaskLogGuillotine (rate-limited every 30s, < 1ms os.stat fuse)
                if os.environ.get("CHIMERA_SSD_GUILLOTINE", "1") != "0":
                    try:
                        from ..platform.ssd_immortality import get_ssd_immortality_hub
                        g_chk = get_ssd_immortality_hub().guillotine.maybe_scan(min_interval_s=30.0, apply=True)
                        if g_chk and (g_chk.get("actions") or g_chk.get("locked_alerts")):
                            n_act = len(g_chk.get("actions") or [])
                            n_lck = len(g_chk.get("locked_alerts") or [])
                            post_tail_bits.append(
                                f"[CHIMERA SSD-GUILLOTINE] Runaway task-*.log intercepted: actions={n_act} locked_alerts={n_lck} max_kb={g_chk.get('max_log_kb')}"
                            )
                    except Exception:
                        pass
                # S11A Pre-LLM Micro-Doctor instant failure prescription on non-zero exit (< 0.3 ms)
                if exit_code not in (None, 0) and os.environ.get("CHIMERA_MICRO_DOCTOR", "1") != "0":
                    try:
                        from .reflex_autonomy import get_reflex_autonomy_hub
                        d_err = get_reflex_autonomy_hub().doctor.diagnose_error(combined_out_txt[-2000:])
                        if d_err.get("diagnosable") and d_err.get("prescription"):
                            post_tail_bits.append(
                                f"[CHIMERA MICRO-DOCTOR auto={d_err.get('auto_healable')}] {d_err['prescription']}"
                            )
                    except Exception:
                        pass
                # S12 Traceback Scalpel on failed commands containing Python tracebacks (< 0.3 ms)
                if (
                    exit_code not in (None, 0)
                    and ("Traceback (most recent call last):" in combined_out_txt or "FAILED " in combined_out_txt)
                    and os.environ.get("CHIMERA_TRACEBACK_SCALPEL", "1") != "0"
                ):
                    try:
                        from .hyper_verbs import scalpel_traceback
                        sc_r = scalpel_traceback(combined_out_txt, repo_root=Path(ws) if ws else None, max_bytes=700)
                        if sc_r.get("ok") and sc_r.get("reduction_pct", 0) >= 35.0:
                            post_tail_bits.append(str(sc_r["text"]))
                    except Exception:
                        pass
                # S12 Think-Time Speculative Pre-Execution right after edit_file / write_file (< 1ms AST + bg PytestZygote)
                if (
                    tlow in ("edit_file", "write_file", "replace_file_content", "multi_replace_file_content", "write_to_file")
                    and ws
                    and rel_paths
                    and os.environ.get("CHIMERA_THINK_TIME_SPEC", "1") != "0"
                ):
                    try:
                        from ..platform.speculative_zygote import get_speculative_executor
                        spec_r = get_speculative_executor().trigger_after_edit(ws, rel_paths[0], run_pytest=False)
                        if spec_r.get("immediate_red"):
                            post_tail_bits.append(
                                f"[CHIMERA THINK-TIME SPEC RED] {spec_r['immediate_red'].get('error', '')}"
                            )
                    except Exception:
                        pass
                diet = compact_signal_preserving_output(
                    combined_out_txt,
                    exit_code=exit_code,
                    max_chars=slayer_max_chars,
                    max_lines=slayer_max_lines,
                )
                if diet.get("compacted"):
                    with self._lock:
                        self._stats["birth_time_diets"] += 1
                        self._stats["birth_time_bytes_saved"] += int(diet["saved_bytes"])
                    output_diet_meta = {
                        "ok": True,
                        "compacted": True,
                        "raw_ref_id": captured_ref_id,
                        "raw_bytes": diet["raw_bytes"],
                        "compacted_bytes": diet["compacted_bytes"],
                        "saved_bytes": diet["saved_bytes"],
                        "saved_pct": diet["saved_pct"],
                        "lines_in": diet["lines_in"],
                        "lines_kept": diet["lines_kept"],
                        "lines_folded": diet["lines_folded"],
                        "signal_lines_preserved": diet["signal_lines_preserved"],
                        "exit_code": exit_code,
                        "digest": diet["text"],
                    }
                    post_tail_bits.append(
                        f"[CHIMERA BIRTH-TIME DIET raw={diet['raw_bytes']}B->{diet['compacted_bytes']}B "
                        f"(-{diet['saved_pct']}%) exit={exit_code} ref={captured_ref_id}]\n{diet['text']}"
                    )

        # Wave 3B Gói C1: Tail-anchored PostToolUse delivery of non-blocking advisories & whispers
        if strict_hygiene:
            try:
                qs_tail = self.quota_shield.consume_pre_invocation_directives(
                    cid,
                    repo=ws,
                    cortex=self.cortex,
                    singularity=self._get_singularity_if_loaded(),
                )
                q_tail_secs = qs_tail.get("sections") or []
                if q_tail_secs:
                    with self._lock:
                        self._stats["quota_radar_alerts"] += len(q_tail_secs)
                        self._stats["hygiene_preinv_suppressions"] += len(q_tail_secs)
                        if any("BATCH-REFLEX" in str(s) for s in q_tail_secs):
                            self._stats["serial_drift_nudges"] += 1
                        if qs_tail.get("crystallized"):
                            self._stats["auto_crystallizations"] += 1
                    for sec in q_tail_secs:
                        post_tail_bits.append(str(sec)[:520])
            except Exception:
                pass
            pending_maps_tail = self._pop_bigfile_maps(cid)
            if pending_maps_tail:
                with self._lock:
                    self._stats["bigfile_maps_injected"] += len(pending_maps_tail)
                post_tail_bits.append(
                    "[CHIMERA BIG-FILE SYMBOL MAP — jump via read_file(StartLine,EndLine) or chimera_surgical_bundle]\n"
                    + "\n".join(pending_maps_tail)[:1400]
                )

        post_tail_bits.extend(self._pop_tail_whispers(cid))
        if post_tail_bits or output_diet_meta:
            return self._build_post_tool_whisper_payload(
                post_tail_bits,
                tool_name=tool_name or "unknown",
                output_diet=output_diet_meta,
                max_chars=2800,
            )

        return {}

    # --- Event 4: pre_invocation (Zero-Drift Policy: 2-Slot Cache-Safe!) ---

    def _on_pre_invocation(self, body: dict[str, Any]) -> dict[str, Any]:
        cid = _extract_conversation_id(body)
        with self._lock:
            self._worker_heartbeats[cid] = time.time()
        ws = _extract_workspace(body, self.sessions, cid)

        sections: list[str] = []
        badge_bits: list[str] = []
        hud_bits: list[str] = []

        # (a1) Out-of-band Swarm Dead-Man's Switch / Pre-Tool Policy Blocker Alerts
        if ws:
            self.sweep_dead_man_leases(ws)
        with self._lock:
            last_bseq = self._blocker_cursor.get(cid, 0)
        new_blockers = [
            b for b in self.list_blocker_alerts(repo=ws or None, since_seq=last_bseq)
            if b.get("agent_id") != cid
        ]
        if new_blockers:
            with self._lock:
                self._blocker_cursor[cid] = max(b["seq"] for b in new_blockers)
            bsum = "; ".join(
                f"[{b['kind']}] {b['agent_id']} halted on {b['tool_name']}: {b['reason'][:110]}"
                for b in new_blockers[:3]
            )
            sections.append(f"SWARM BLOCKER: {bsum}")
            badge_bits.append(f"BLOCKED: {len(new_blockers)}")

        # (a2) Blocking Precog ERROR diagnostics ONLY (non-blocking warnings stay in 0-token HUD!)
        diags = self.precog.consume_diagnostics(cid, ws or None)
        blocking_diags = [d for d in diags if str(d.get("severity") or "error").lower() == "error"]
        if blocking_diags:
            formatted = "; ".join(
                f"{d.get('file')}:{d.get('line')} [{d.get('code')}] {d.get('message')}"
                for d in blocking_diags[:5]
            )
            sections.append(f"PRECOG DIAGNOSTICS ({len(blocking_diags)}): {formatted}")
            badge_bits.append(f"Precog: {len(blocking_diags)} err")
        elif diags:
            hud_bits.append(f"PrecogWarn: {len(diags)}")

        strict_hygiene = is_strict_preinvocation_hygiene_enabled()

        # (a3) One-shot Big-File Symbol Map injection after truncated read_file (>800L)
        pending_maps = self._pop_bigfile_maps(cid)
        if pending_maps:
            map_block = "\n".join(pending_maps)[:1800]
            map_msg = (
                "[CHIMERA BIG-FILE SYMBOL MAP — jump via read_file(StartLine,EndLine) or chimera_surgical_bundle]\n"
                + map_block
            )
            if strict_hygiene:
                # Universal Prompt-Cache Hygiene: defer non-blocking symbol map to tail-anchored PostToolUse!
                self._queue_tail_whisper(cid, map_msg, max_chars=1500)
                with self._lock:
                    self._stats["hygiene_preinv_suppressions"] += len(pending_maps)
            else:
                sections.append(map_msg)
                badge_bits.append(f"Map:{len(pending_maps)}")
                with self._lock:
                    self._stats["bigfile_maps_injected"] += len(pending_maps)

        # (a4) Cross-turn Plan->Execute Pinned Coordinates (tail-anchored under strict hygiene!)
        cur_user_input = str(body.get("lastUserInput") or body.get("last_user_input") or "").strip()
        prev_user_input = ""
        if cur_user_input:
            with self._lock:
                prev_user_input = self._session_last_user_input.get(cid, "")
                self._session_last_user_input[cid] = cur_user_input
            if not prev_user_input or cur_user_input != prev_user_input:
                try:
                    self.quota_shield.mark_foreground_interaction(cid, repo=ws)
                except Exception:
                    pass
            if prev_user_input and cur_user_input != prev_user_input and not pending_maps:
                coord_txt, coord_cnt = self._format_pinned_coords(cid, max_chars=750)
                if coord_txt:
                    coord_msg = (
                        f"[CHIMERA PINNED COORDS (prev turn — jump directly, do NOT re-scan)]: {coord_txt}"
                    )
                    if strict_hygiene:
                        self._queue_tail_whisper(cid, coord_msg, max_chars=860)
                        with self._lock:
                            self._stats["hygiene_preinv_suppressions"] += 1
                            self._stats["pinned_coord_injects"] += 1
                    else:
                        sections.append(coord_msg)
                        badge_bits.append(f"Coords:{coord_cnt}")
                        with self._lock:
                            self._stats["pinned_coord_injects"] += 1
            elif (
                ws
                and not pending_maps
                and (not prev_user_input or cur_user_input != prev_user_input)
                and os.environ.get("CHIMERA_STIGMERGIC_TELEPATHY", "1") != "0"
            ):
                try:
                    from .godmode import StigmergicTelepathyEngine

                    ste = StigmergicTelepathyEngine()
                    if ste.should_inject(cur_user_input):
                        self_written = self._get_self_written_rels(cid)
                        af = ste.build_ambient_focus(
                            ws,
                            recent_window_s=600.0,
                            exclude_files=self_written,
                            include_age_s=False,
                        )
                        if af.get("hit") and af.get("text"):
                            sig = f"{af.get('hot_file', '')}:{af.get('hot_mtime', 0)}"
                            with self._lock:
                                prev_sig = self._last_telepathy_sig.get(cid, "")
                                if sig and sig == prev_sig:
                                    self._stats["efference_copy_suppressions"] += 1
                                    af = {"hit": False}
                                else:
                                    self._last_telepathy_sig[cid] = sig
                            if af.get("hit") and af.get("text"):
                                if strict_hygiene:
                                    self._queue_tail_whisper(cid, str(af["text"]), max_chars=700)
                                    with self._lock:
                                        self._stats["hygiene_preinv_suppressions"] += 1
                                else:
                                    sections.append(str(af["text"]))
                                    badge_bits.append("Telepathy:ON")
                except Exception:
                    pass

        # (a5) One-shot Bifrost Shadow-Forge Precog alert (ONLY if unseen fresh <10m failure exists!)
        try:
            bv_path = Path.home() / ".chimera" / "bifrost_verdicts.json"
            if bv_path.is_file():
                bv_raw = json.loads(bv_path.read_text(encoding="utf-8", errors="replace"))
                vlist = bv_raw.get("verdicts") if isinstance(bv_raw, dict) else None
                if isinstance(vlist, list):
                    now_bv = time.time()
                    unseen_fail = [
                        v for v in vlist
                        if isinstance(v, dict)
                        and not v.get("ok")
                        and not v.get("seen_by_hook")
                        and (now_bv - float(v.get("ts") or 0.0)) <= 600.0
                    ]
                    if unseen_fail:
                        top = unseen_fail[0]
                        errs = "; ".join(f"L{e.get('line',0)}:{str(e.get('msg',''))[:90]}" for e in (top.get("errors") or [])[:2])
                        sections.append(
                            f"[CHIMERA BIFROST PRECOG ({top.get('executed_on','forge')})]: "
                            f"{top.get('rel_path','file')} FAILED shadow check ({errs or 'syntax/test error'})"
                        )
                        badge_bits.append("Bifrost:FAIL")
                        for v in unseen_fail:
                            v["seen_by_hook"] = True
                        bv_path.write_text(json.dumps({"verdicts": vlist[:16]}, indent=2), encoding="utf-8")
        except Exception:
            pass

        # (a6) Quota-Cliff 5h Velocity Radar, Chain-Breaker, Serial-Drift Reflex & Auto-Crystallize (0 tokens when GREEN!)
        qs_dir: dict[str, Any] = {}
        try:
            qs_dir = self.quota_shield.consume_pre_invocation_directives(
                cid,
                repo=ws,
                cortex=self.cortex,
                singularity=self._get_singularity_if_loaded(),
            )
            q_secs = qs_dir.get("sections") or []
            if q_secs:
                with self._lock:
                    self._stats["quota_radar_alerts"] += len(q_secs)
                    if any("BATCH-REFLEX" in str(s) for s in q_secs):
                        self._stats["serial_drift_nudges"] += 1
                    if qs_dir.get("crystallized"):
                        self._stats["auto_crystallizations"] += 1
                if strict_hygiene:
                    # Universal Prompt-Cache Hygiene: route non-blocking advisories (CHAIN-BREAKER,
                    # BATCH-REFLEX, AUTO-CRYSTALLIZE, QUOTA-RADAR) to tail-anchored PostToolUse!
                    for sec in q_secs:
                        self._queue_tail_whisper(cid, str(sec), max_chars=520)
                    with self._lock:
                        self._stats["hygiene_preinv_suppressions"] += len(q_secs)
                else:
                    sections.extend(q_secs)
                    badge_bits.extend(qs_dir.get("badge_bits") or [])
            else:
                badge_bits.extend(qs_dir.get("badge_bits") or [])
            hud_bits.extend(qs_dir.get("hud_bits") or [])
        except Exception:
            qs_dir = {}

        # (b) Turn 0 of a fresh conversationId -> Slot A Genesis Capsule + Phoenix Soul Implant ONCE (0 warm-cache drift!)
        self._capture_antigravity_ls_endpoint(cid, body)
        has_phoenix_inv = False
        with self._lock:
            is_fresh_cid = cid not in self._genesis_injected_cids
        if is_fresh_cid:
            self._mark_genesis_injected(cid)
            exo_mn = self._get_exo_mnemosyne()
            if exo_mn is not None and ws:
                try:
                    gen = exo_mn.build_genesis_capsule(ws, max_chars=2400)
                    gen_txt = str((gen or {}).get("text") or "").strip()
                    if gen_txt:
                        sections.append(f"[MNEMOSYNE GENESIS CAPSULE]\n{gen_txt[:2400]}")
                        badge_bits.append("Genesis: Slot-A")
                        with self._lock:
                            self._stats["genesis_injects"] += 1
                except Exception:
                    pass
            phx_inv = self._try_implant_phoenix_soul(cid, ws, target_species="pre_invocation")
            if phx_inv.get("claimed") and phx_inv.get("capsule_text"):
                sections.append(
                    f"[CHIMERA PHOENIX SOUL IMPLANT — Gen#{phx_inv['generation']} from "
                    f"{phx_inv.get('origin_species', 'agent')}:{phx_inv.get('ancestor_cid', '')[:10]}]\n"
                    f"{phx_inv['capsule_text']}"
                )
                badge_bits.append(f"Phoenix:G{phx_inv['generation']}")
                has_phoenix_inv = True
        elif cur_user_input and cur_user_input != prev_user_input:
            exo_mn = self._get_exo_mnemosyne()
            if exo_mn is not None and hasattr(exo_mn, "recall_topic_vetoes"):
                try:
                    recalled_v = exo_mn.recall_topic_vetoes(cur_user_input, repo=ws, limit=2)
                    if recalled_v:
                        v_txt = " ; ".join(str(v.get("content") or "")[:190] for v in recalled_v if v.get("content"))
                        if v_txt:
                            sections.append(f"[MNEMOSYNE CONSTITUTIONAL VETO REMINDER]: {v_txt}")
                            badge_bits.append(f"VetoRecall:{len(recalled_v)}")
                            with self._lock:
                                self._stats["topic_veto_recalls"] += len(recalled_v)
                except Exception:
                    pass

        # (b3) Warm-Turn Context Viscosity Tachometer (0 LLM tokens — HUD badge ONLY, preserving sticky prompt cache!)
        if not is_fresh_cid:
            phx_v = self._get_phoenix()
            if phx_v is not None:
                try:
                    q_sess = (self.quota_shield.status(cid=cid).get("session") or {})
                    visc = phx_v.compute_viscosity(
                        cid=cid,
                        est_traj_chars=int(q_sess.get("est_traj_chars") or 0),
                        tool_calls=int(q_sess.get("tool_calls") or 0),
                        invocations=int(q_sess.get("invocations") or 0),
                        cortisol=float(qs_dir.get("cortisol_level") or 0.0),
                        serial_streak=int(qs_dir.get("serial_streak") or 0),
                    )
                    if visc.get("recommend_reincarnate") and visc.get("hud_badge"):
                        hud_bits.append(str(visc["hud_badge"]))
                        with self._lock:
                            self._stats["phoenix_hud_ready"] += 1
                except Exception:
                    pass

        # Routine status (0 LLM tokens — NEVER injected into injectSteps to preserve KV-cache!)
        advisories = self.sessions.drain_advisories(cid)
        if advisories:
            hud_bits.append(f"Alerts: {len(advisories)}")

        if ws:
            _, head_now = self.hive.sibling_mutations_since(agent_id=cid, repo=ws, since_seq=0)
            prev_seq = self.sessions.get_and_advance_mutation_seq(cid, head_now)
            sib_muts, _ = self.hive.sibling_mutations_since(agent_id=cid, repo=ws, since_seq=prev_seq)
            if sib_muts:
                hud_bits.append(f"Swarm: {len(sib_muts)} mut")

            mn = self._get_mnemosyne()
            if mn is not None:
                try:
                    mn.primer.register_worker_heartbeat(cid, ws)
                except Exception:
                    pass

        if not sections:
            if hud_bits:
                with self._lock:
                    self._stats["zero_drift_skips"] += 1
                return {
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": "",
                                "metadata": {
                                    "user_markdown": "**CHIMERA HUD** | " + " | ".join(hud_bits),
                                },
                            }
                        }
                    ]
                }
            return {"injectSteps": []}

        with self._lock:
            self._stats["pre_invocation_injects"] += 1

        all_badges = badge_bits + hud_bits
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": " | ".join(sections)[:6600 if has_phoenix_inv else 4200],
                        "metadata": {
                            "user_markdown": "**CHIMERA Pulse** | " + " | ".join(all_badges),
                        },
                    }
                }
            ]
        }

    # --- Event 5: post_invocation ---

    def _on_post_invocation(self, body: dict[str, Any]) -> dict[str, Any]:
        cid = _extract_conversation_id(body)
        ws = _extract_workspace(body, self.sessions, cid)
        self.sessions.bump_invocation(
            cid,
            {
                "invocationNum": body.get("invocationNum"),
                "stepIdx": body.get("stepIdx"),
                "terminationReason": body.get("terminationReason"),
            },
        )
        try:
            self._tick_trailer_feedback(cid, ws)
        except Exception:
            pass
        try:
            traj_raw = body.get("trajectoryChars") or body.get("trajectory_chars") or body.get("contextChars")
            prompt_raw = body.get("promptChars") or body.get("prompt_chars")
            c_name = str(body.get("clientName") or body.get("client_name") or "").strip()
            c_ver = str(body.get("clientVersion") or body.get("client_version") or "").strip()
            ctag = (f"{c_name or 'ide'}@{c_ver}" if c_ver else c_name) if (c_name or c_ver) else ""
            self.quota_shield.record_post_invocation(
                cid=cid,
                repo=ws,
                trajectory_chars=int(traj_raw) if traj_raw is not None else None,
                prompt_chars=int(prompt_raw) if prompt_raw is not None else None,
                invocation_num=int(body["invocationNum"]) if body.get("invocationNum") is not None else None,
                termination_reason=str(body.get("terminationReason") or ""),
                client_tag=ctag,
            )
        except Exception:
            pass
        return {"injectSteps": [], "terminationBehavior": ""}

    # --- Event 6: stop ---

    def _on_stop(self, body: dict[str, Any]) -> dict[str, Any]:
        cid = _extract_conversation_id(body)
        ws = _extract_workspace(body, self.sessions, cid)
        continuation_active = bool(body.get("continuationActive") or body.get("continuation_active"))
        term_reason = str(body.get("terminationReason") or body.get("termination_reason") or "").strip()

        if continuation_active or term_reason != "NO_TOOL_CALL":
            return {}

        if not self.precog.has_blocking_errors(cid, ws or None):
            return {}

        errors = self.precog.get_blocking_errors(cid, ws or None)
        summary = "; ".join(
            f"{e.get('file')}:{e.get('line')} [{e.get('code')}] {e.get('message')}"
            for e in errors[:5]
        )
        with self._lock:
            self._stats["stop_continues"] += 1
        return {
            "decision": "continue",
            "reason": f"Chimera Precog detected syntax/compile errors in your edited files: {summary}",
        }

    def status(self) -> dict[str, Any]:
        rd_st = self.read_dedup.status()
        with self._lock:
            return {
                "ok": True,
                "strict_preinvocation_hygiene": is_strict_preinvocation_hygiene_enabled(),
                "birth_time_diet_enabled": is_birth_time_diet_enabled(),
                "birth_time_diet_threshold_bytes": birth_time_diet_threshold_bytes(),
                "data_blob_guard_enabled": is_data_blob_guard_enabled(),
                "data_blob_blocks": int(self._stats.get("data_blob_blocks", 0)),
                "data_blob_est_billed_tokens_saved": int(self._stats.get("data_blob_est_billed_tokens_saved", 0)),
                "read_dedup_guard_enabled": is_read_dedup_guard_enabled(),
                "read_dedup_blocks": int(rd_st.get("read_dedup_blocks", 0)),
                "read_dedup_xray_stubs": int(rd_st.get("read_dedup_xray_stubs", 0)),
                "read_dedup_est_billed_saved": int(rd_st.get("read_dedup_est_billed_saved", 0)),
                "json_digest_guard_enabled": is_json_digest_guard_enabled(),
                "json_digest_blocks": int(self._stats.get("json_digest_blocks", 0)),
                "json_digest_est_billed_saved": int(self._stats.get("json_digest_est_billed_saved", 0)),
                "json_digest_parse_ms_last": float(self._stats.get("json_digest_parse_ms_last", 0.0)),
                "counters_are_estimates": True,
                "events_handled": int(self._stats.get("total_calls", 0)),
                "raw_tool_captures": int(self._stats.get("raw_tool_captures", 0)),
                "raw_whispers": int(self._stats.get("raw_whispers", 0)),
                "speculative_prefetches": int(self._stats.get("speculative_prefetches", 0)),
                "speculative_hits": int(self._stats.get("speculative_hits", 0)),
                "stats": {
                    **self._stats,
                    "by_event": {k: dict(v) for k, v in self._stats["by_event"].items()},
                },
                "genesis_cids_tracked": len(self._genesis_injected_cids),
                "readonly_cmd_cache_entries": len(self._readonly_cmd_cache),
                "read_dedup": rd_st,
                "speculative_cache": self.speculative_cache.status(),
                "quota_radar": self.quota_shield.status(),
                "recent_commands": list(self._recent_commands[-8:]),
                "sessions": self.sessions.status(),
            }


# ---------------------------------------------------------------------------
# Unified Facade Attached to ChimeraDaemon
# ---------------------------------------------------------------------------

class OmegaSpineRuntime:
    """Single clean container uniting IronCage, Precog, Tournament, MCP, Hooks, Akashic, Mnemosyne & Guard."""

    def __init__(
        self,
        *,
        ops_dir: Path | None = None,
        ephemeral: bool = False,
        enable_dotnet_build: bool | None = None,
        on_activity: Callable[[str, bool, int], None] | None = None,
    ) -> None:
        self._ops_dir = Path(ops_dir) if ops_dir is not None else None
        self._ephemeral = bool(ephemeral)
        if enable_dotnet_build is None:
            enable_dotnet_build = os.environ.get("CHIMERA_PRECOG_DOTNET_BUILD", "0") == "1"
        self.iron_cage = IronCage()
        self.precog = PrecogVerifier(
            iron_cage=self.iron_cage,
            enable_dotnet_build=bool(enable_dotnet_build),
        )
        self.tournament = ShadowTournament(iron_cage=self.iron_cage)
        self.hive = OmegaHiveStore()
        self.sessions = OmegaSessionRegistry()
        self.read_dedup = SessionReadDedupCache()
        self.speculative_cache = SpeculativeCache(max_entries=64, ttl_s=45.0)
        self.quota_shield = QuotaShieldEngine(ephemeral_bios=bool(ephemeral))
        db_path = (Path(ops_dir) / "omega_akashic.sqlite") if (ephemeral and ops_dir is not None) else None
        self._db_path = db_path
        self._cortex: Any = None
        self._release_conductor: Any = None
        self._mn_lock = threading.Lock()
        self._mnemosyne: Any = None
        self._guard: Any = None
        self._hyper_synapse: Any = None
        self._prometheus_zero: Any = None
        self._singularity_zero: Any = None
        self._darwin: Any = None
        self.mcp = StreamableMcpServer(
            iron_cage=self.iron_cage,
            precog=self.precog,
            tournament=self.tournament,
            cortex=self.cortex,
            hive=self.hive,
            sessions=self.sessions,
            read_dedup=self.read_dedup,
            on_activity=on_activity,
        )
        self.hooks = HookRouter(
            iron_cage=self.iron_cage,
            precog=self.precog,
            cortex=self.cortex,
            hive=self.hive,
            sessions=self.sessions,
            mnemosyne_provider=lambda: self.mnemosyne,
            guard_provider=lambda: self.guard,
            speculative_cache=self.speculative_cache,
            quota_shield=self.quota_shield,
            read_dedup=self.read_dedup,
            singularity_provider=lambda: self._singularity_zero,
        )
        if ephemeral:
            self.hooks._ephemeral_mode = True
            if ops_dir is not None:
                self.hooks._stigmergy_ops_dir = Path(ops_dir) / "stigmergy_eph"
            try:
                from ..platform.mnemosyne import MnemosyneCore
                self.hooks._mnemosyne_ref = MnemosyneCore(ephemeral=True)
            except Exception:
                pass
            try:
                from ..platform.prometheus import ChimeraPrometheusCore
                p_dir = (Path(ops_dir) / "prometheus") if ops_dir is not None else (Path.home() / ".chimera_ops" / "prometheus_eph")
                self.hooks._prometheus_ref = ChimeraPrometheusCore(data_dir=p_dir, ephemeral=True)
            except Exception:
                pass
        self.mcp.attach_runtime(self)

    @property
    def mnemosyne(self) -> Any | None:
        """Lazy-loaded MnemosyneCortex (+0 MB idle RSS until first accessed)."""
        if self._mnemosyne is not None:
            return self._mnemosyne
        with self._mn_lock:
            if self._mnemosyne is not None:
                return self._mnemosyne
            try:
                from .mnemosyne_cortex import MnemosyneCortex, get_mnemosyne_cortex
                if self._ephemeral:
                    mn_path = (self._ops_dir / "mnemosyne.sqlite") if self._ops_dir is not None else None
                    self._mnemosyne = MnemosyneCortex(db_path=mn_path, ephemeral=True)
                else:
                    self._mnemosyne = get_mnemosyne_cortex()
                return self._mnemosyne
            except Exception:
                return None

    @property
    def guard(self) -> Any | None:
        """Lazy-loaded 4D GuardEvolver (+0 MB idle RSS until first accessed)."""
        if self._guard is not None:
            return self._guard
        mn = self.mnemosyne
        if mn is None:
            return None
        with self._mn_lock:
            if self._guard is not None:
                return self._guard
            try:
                from .guard_evolver import GuardEvolver
                rules_p = (
                    (self._ops_dir / "crystallized_reflexes.json")
                    if (self._ephemeral and self._ops_dir is not None)
                    else None
                )
                self._guard = GuardEvolver(mn, akashic=self.cortex, rules_path=rules_p)
                return self._guard
            except Exception:
                return None

    def ingest_speculation(
        self,
        repo: str,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        *,
        sync: bool = False,
    ) -> dict[str, Any]:
        return self.hooks.ingest_speculation(repo, paths=paths, symbols=symbols, sync=sync)

    @property
    def hyper_synapse(self) -> Any:
        if self._hyper_synapse is None:
            with self._mn_lock:
                if self._hyper_synapse is None:
                    from .hyper_synapse import HyperSynapseEngine

                    self._hyper_synapse = HyperSynapseEngine(mcp_server=self.mcp, runtime_ref=self)
        return self._hyper_synapse

    @property
    def prometheus_zero(self) -> Any:
        """Lazy-loaded Wave 1+2+3 PrometheusZeroEngine (+0 B boot RSS until accessed)."""
        if self._prometheus_zero is None:
            with self._mn_lock:
                if self._prometheus_zero is None:
                    from .prometheus_zero import PrometheusZeroEngine

                    c_dir = (self._ops_dir / "cerebellum") if (self._ephemeral and self._ops_dir is not None) else None
                    self._prometheus_zero = PrometheusZeroEngine(
                        mcp_server=self.mcp,
                        runtime_ref=self,
                        cerebellum_dir=c_dir,
                    )
        return self._prometheus_zero

    @property
    def singularity_zero(self) -> Any:
        """Lazy-loaded PROJECT SINGULARITY-ZERO Engine (S2 Crystal/EAGLE + S3 Tier-1 GPU, +0 B boot RSS)."""
        if self._singularity_zero is None:
            with self._mn_lock:
                if self._singularity_zero is None:
                    from .singularity_zero import SingularityZeroEngine

                    self._singularity_zero = SingularityZeroEngine(
                        mcp_server=self.mcp,
                        runtime_ref=self,
                    )
        return self._singularity_zero

    @property
    def darwin(self) -> Any:
        """Lazy-loaded Wave 3.1 CHIMERA-DARWIN PURE UCB1 Evolver (+0 B boot RSS until accessed)."""
        if self._darwin is None:
            with self._mn_lock:
                if self._darwin is None:
                    from .darwin_evolver import ChimeraDarwinEvolver

                    d_path = (self._ops_dir / "darwin_genome.json") if (self._ephemeral and self._ops_dir is not None) else None
                    self._darwin = ChimeraDarwinEvolver(
                        state_path=d_path,
                        mnemosyne=self.mnemosyne,
                    )
        return self._darwin

    @property
    def release_conductor(self) -> Any:
        if self._release_conductor is None:
            from .release_conductor import ReleaseConductor

            self._release_conductor = ReleaseConductor()
        return self._release_conductor

    @property
    def cortex(self) -> Any:
        if self._cortex is None:
            self._cortex = resolve_akashic_cortex(db_path=self._db_path)
        return self._cortex

    def exocortex_status(self) -> dict[str, Any]:
        """Unified Exocortex telemetry combining hooks, akashic, mnemosyne, guard & speculative_cache."""
        hooks_st = self.hooks.status()
        ak_st = self.cortex.status()
        spec_st = self.speculative_cache.status()
        mn = self.mnemosyne
        gd = self.guard
        mn_st = mn.status() if mn is not None else {"ok": False, "available": False}
        gd_st = gd.status() if gd is not None else {"ok": False, "available": False}
        hstats = hooks_st.get("stats") or {}
        capsule_count = int(ak_st.get("capsule_count") if "capsule_count" in ak_st else (ak_st.get("capsules") or 0))
        return {
            "ok": True,
            "capsule_count": capsule_count,
            "raw_whispers": int(hstats.get("raw_whispers", 0)),
            "raw_tool_captures": int(hstats.get("raw_tool_captures", 0)),
            "speculative_prefetches": int(hstats.get("speculative_prefetches", 0)),
            "speculative_hits": int(hstats.get("speculative_hits", 0)),
            "genesis_injects": int(hstats.get("genesis_injects", 0)),
            "zero_drift_skips": int(hstats.get("zero_drift_skips", 0)),
            "shell_short_circuits": int(hstats.get("shell_short_circuits", 0)),
            "inline_syntax_catches": int(hstats.get("inline_syntax_catches", 0)),
            "hooks": hooks_st,
            "akashic": ak_st,
            "precog": self.precog.status(),
            "mnemosyne": mn_st,
            "guard": gd_st,
            "hyper_synapse": self._hyper_synapse.status() if self._hyper_synapse is not None else {"ok": True, "available": True, "loaded": False},
            "prometheus_zero": self._prometheus_zero.status() if self._prometheus_zero is not None else {"ok": True, "available": True, "loaded": False},
            "singularity_zero": self._singularity_zero.status() if self._singularity_zero is not None else {"ok": True, "available": True, "loaded": False},
            "darwin": self._darwin.status() if self._darwin is not None else {"ok": True, "available": True, "loaded": False},
            "speculative_cache": spec_st,
            "quota_radar": self.quota_shield.status(),
        }

    def status(self) -> dict[str, Any]:
        hooks_st = self.hooks.status()
        rd_st = self.read_dedup.status()
        return {
            "ok": True,
            "mcp": self.mcp.status(),
            "hooks": hooks_st,
            "wave7a_guards": {
                "read_dedup_blocks": int(rd_st.get("read_dedup_blocks", 0)),
                "read_dedup_xray_stubs": int(rd_st.get("read_dedup_xray_stubs", 0)),
                "read_dedup_est_billed_saved": int(rd_st.get("read_dedup_est_billed_saved", 0)),
                "json_digest_blocks": int(hooks_st.get("json_digest_blocks", 0)),
                "json_digest_est_billed_saved": int(hooks_st.get("json_digest_est_billed_saved", 0)),
                "counters_are_estimates": True,
            },
            "read_dedup_blocks": int(rd_st.get("read_dedup_blocks", 0)),
            "read_dedup_xray_stubs": int(rd_st.get("read_dedup_xray_stubs", 0)),
            "read_dedup_est_billed_saved": int(rd_st.get("read_dedup_est_billed_saved", 0)),
            "json_digest_blocks": int(hooks_st.get("json_digest_blocks", 0)),
            "json_digest_est_billed_saved": int(hooks_st.get("json_digest_est_billed_saved", 0)),
            "iron_cage": self.iron_cage.status(),
            "precog": self.precog.status(),
            "tournament": self.tournament.status(),
            "hive": self.hive.status(),
            "akashic": self.cortex.status(),
            "speculative_cache": self.speculative_cache.status(),
            "quota_radar": self.quota_shield.status(),
            "mnemosyne_loaded": self._mnemosyne is not None,
            "guard_loaded": self._guard is not None,
            "hyper_synapse_loaded": self._hyper_synapse is not None,
        }

    def close(self) -> None:
        self.iron_cage.close()
        try:
            import sys as _sys

            rz_mod = _sys.modules.get("chimera_tp.omega_spine.roslyn_zygote")
            if rz_mod is not None and getattr(rz_mod, "_ROSLYN_SINGLETON", None) is not None:
                rz_mod._ROSLYN_SINGLETON.shutdown()
        except Exception:
            pass
        if self._mnemosyne is not None and hasattr(self._mnemosyne, "close"):
            try:
                self._mnemosyne.close()
            except Exception:
                pass
        mn = getattr(self.hooks, "_mnemosyne_ref", None)
        if mn is not None and hasattr(mn, "close"):
            try:
                mn.close()
            except Exception:
                pass
        prom = getattr(self.hooks, "_prometheus_ref", None)
        if prom is not None and hasattr(prom, "close"):
            try:
                prom.close()
            except Exception:
                pass
        stigm = getattr(self.hooks, "_stigmergy_ref", None)
        if stigm is not None and hasattr(stigm, "close"):
            try:
                stigm.close()
            except Exception:
                pass
        endo = getattr(self.quota_shield, "_endocrine_ref", None)
        if endo is not None and hasattr(endo, "close"):
            try:
                endo.close()
            except Exception:
                pass
        close_fn = getattr(self._cortex, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass


_DEFAULT_HOOK_LOCK = threading.Lock()
_DEFAULT_HOOK_ROUTER: HookRouter | None = None


def get_hook_router() -> HookRouter:
    global _DEFAULT_HOOK_ROUTER
    with _DEFAULT_HOOK_LOCK:
        if _DEFAULT_HOOK_ROUTER is None:
            _DEFAULT_HOOK_ROUTER = HookRouter()
        return _DEFAULT_HOOK_ROUTER


def handle_hook_event(event_name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_hook_router().handle_event(event_name, payload)
