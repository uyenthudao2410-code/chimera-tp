"""CHIMERA Omega-Spine: Precog Speculative Verifier + Shadow Tournament Arena.

1. `PrecogVerifier`: Asynchronous (max 2 concurrent daemon workers inside Iron Cage)
   speculative verification triggered immediately on `PostToolUse(edit_file|write_file)`.
   - `.cs`: `< 5 ms` in-RAM `syntax_gate_csharp` + optional debounced `dotnet build --no-restore`
     extracting `CS####` compiler diagnostics. Syntax reuse is keyed by content.
   - `.py`: bounded Python compile gate + optional impacted `pytest`.
   - `.js`/`.mjs`/`.cjs`: instant `node --check` gate (inside Iron Cage).
   - `.json`/`.toml`: instant stdlib parser gate.
   Feeds `PreInvocation` (`consume_diagnostics`) and `Stop` sentinel (`has_blocking_errors`).

2. `ShadowTournament`: Runs 2-3 competing candidate patches/algorithms in isolated
   temporary workspaces (detached `git worktree` or fast filtered copy/hardlink sandbox,
   always auto-cleaned in `finally`), evaluates each with a deterministic `oracle_cmd`,
   ranks strictly by verified metrics (`pass`, `score`, `elapsed_ms`), and supports
   atomic winner promotion via `promote_winner(tournament_id)`.
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .iron_cage import IronCage, get_iron_cage

_CS_DIAG_RE = re.compile(
    r"^\s*(?P<file>[^\r\n(]+?)\((?P<line>\d+)(?:,(?P<col>\d+))?\):\s*"
    r"(?P<severity>error|warning)\s+(?P<code>CS\d{4}):\s*(?P<message>.+?)\s*(?:\[[^\]]+\])?\s*$",
    re.MULTILINE,
)

_SKIP_SANDBOX_DIRS = frozenset({
    ".git",
    "bin",
    "obj",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "target",
    "dist",
    "build",
    "artifacts",
    ".pytest_cache",
    ".mypy_cache",
})


def _norm_repo(repo: str | Path) -> str:
    try:
        return str(Path(repo).resolve()).replace("\\", "/")
    except OSError:
        return str(repo).replace("\\", "/")


def _norm_rel(repo: Path, file_path: str | Path) -> tuple[str, Path]:
    p = Path(file_path)
    if not p.is_absolute():
        p = repo / p
    try:
        rp = p.resolve()
        rr = repo.resolve()
        rel = rp.relative_to(rr).as_posix()
        return rel, rp
    except Exception:
        return str(file_path).replace("\\", "/").lstrip("./"), p


def _fallback_syntax_gate_csharp(content: str, path: str = "") -> dict[str, Any]:
    """Minimal string/comment-aware brace/paren/bracket balance fallback if csharp_xray is not yet present."""
    stack: list[tuple[str, int]] = []
    pairs = {"{": "}", "(": ")", "[": "]"}
    closers = {"}": "{", ")": "(", "]": "["}
    errors: list[dict[str, Any]] = []
    i = 0
    n = len(content)
    line = 1
    while i < n:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < n else ""
        if ch == "\n":
            line += 1
            i += 1
            continue
        # Line comment
        if ch == "/" and nxt == "/":
            nl = content.find("\n", i + 2)
            if nl < 0:
                break
            line += 1
            i = nl + 1
            continue
        # Block comment
        if ch == "/" and nxt == "*":
            end = content.find("*/", i + 2)
            if end < 0:
                errors.append({"line": line, "message": "Unterminated block comment"})
                break
            line += content.count("\n", i, end + 2)
            i = end + 2
            continue
        # Verbatim string @"..." or $@"..."
        if (ch == "@" and nxt == '"') or (ch == "$" and nxt == "@" and i + 2 < n and content[i + 2] == '"'):
            start_line = line
            i += 3 if ch == "$" else 2
            closed = False
            while i < n:
                if content[i] == "\n":
                    line += 1
                elif content[i] == '"':
                    if i + 1 < n and content[i + 1] == '"':
                        i += 2
                        continue
                    closed = True
                    i += 1
                    break
                i += 1
            if not closed:
                errors.append({"line": start_line, "message": "Unterminated verbatim string"})
            continue
        # Regular string "..."
        if ch == '"':
            start_line = line
            i += 1
            closed = False
            while i < n:
                c = content[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    break
                if c == '"':
                    closed = True
                    i += 1
                    break
                i += 1
            if not closed:
                errors.append({"line": start_line, "message": "Unterminated string literal"})
            continue
        # Char literal '...'
        if ch == "'":
            start_line = line
            i += 1
            closed = False
            while i < n:
                c = content[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    break
                if c == "'":
                    closed = True
                    i += 1
                    break
                i += 1
            if not closed:
                errors.append({"line": start_line, "message": "Unterminated char literal"})
            continue
        if ch in pairs:
            stack.append((ch, line))
        elif ch in closers:
            if not stack or stack[-1][0] != closers[ch]:
                errors.append({"line": line, "message": f"Unmatched closing '{ch}'"})
            else:
                stack.pop()
        i += 1
    for opener, oline in stack:
        errors.append({"line": oline, "message": f"Unclosed '{opener}'"})
    return {"ok": len(errors) == 0, "errors": errors, "path": path}


def is_embedded_code_gate_enabled() -> bool:
    return os.environ.get("CHIMERA_EMBEDDED_CODE_GATE", "1").strip().lower() not in {"0", "false", "no", "off"}


def _decode_js_string_literal(raw_inner: str) -> str:
    def decode(match: re.Match[str]) -> str:
        escape = match[0][1:]
        if escape[0] in "\r\n\u2028\u2029":
            return ""
        if len(escape) > 1 and escape[0] in "xu":
            digits = escape[2:-1] if escape[1] == "{" else escape[1:]
            value = int(digits.lstrip("0") or "0", 16)
            return chr(value) if value <= 0x10FFFF else "\ufffd"
        return {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}.get(escape, escape)

    text = re.sub(r"\\(?:\r\n|x[0-9a-fA-F]{2}|u(?:[0-9a-fA-F]{4}|\{[0-9a-fA-F]+\})|[\s\S])", decode, raw_inner)
    if re.search(r"[\ud800-\udfff]", text):
        # JS strings use UTF-16 code units; combine pairs before writing a UTF-8 syntax fixture.
        text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return text


def _js_literal_tokens(content: str):
    # Python 3.11 possessive repetitions keep the lexer from saving a
    # backtracking state per character of a large JS template. The escape
    # branch starts with a backslash, which the other branch excludes. No
    # following delimiter can require undoing a complete repetition.
    lexer = re.compile(
        r"(?P<trivia>\s+|//[^\r\n\u2028\u2029]*|/\*[\s\S]*?\*/)"
        r"|(?P<string>'(?:\\(?:\r\n|[\s\S])|[^'\\]++)*+'|\"(?:\\(?:\r\n|[\s\S])|[^\"\\]++)*+\")"
        r"|\x60(?:\\[\s\S]|[^\x60\\]++)*+\x60|[\w$]+|[\s\S]"
    )
    return lexer.finditer(content)


def _extract_js_joined_code_arrays(content: str) -> list[dict[str, Any]]:
    """Recognize literal-only code builders, not arbitrary JS expressions or templates."""
    if ".join(" not in content:
        return []
    blocks: list[dict[str, Any]] = []
    elements: list[tuple[int, str]] = []
    line = 1
    counted = 0
    size = 0
    state = ""
    suffix = {"dot": (".", "join"), "join": ("join", "open"), "open": ("(", "newline")}
    for match in _js_literal_tokens(content):
        group = match.lastgroup
        if group == "trivia":
            continue
        token = match[0]
        if token == "[":
            state, size, elements = "item", 0, []
            continue
        if not state:
            continue
        if state == "item" and group == "string":
            decoded = _decode_js_string_literal(token[1:-1])
            size += len(decoded) + bool(elements)
            if size <= 131_072:
                # Only a candidate string needs a source location. Count
                # disjoint spans with no list or iterator per JS token.
                offset = match.start()
                line += (content.count("\n", counted, offset)
                         + content.count("\r", counted, offset)
                         - content.count("\r\n", counted, offset)
                         + content.count("\u2028", counted, offset)
                         + content.count("\u2029", counted, offset))
                counted = offset
                elements.append((line, decoded))
                state = "separator"
                continue
        elif state == "separator" and token == ",":
            state = "item"
            continue
        elif state in {"item", "separator"} and token == "]" and len(elements) >= 3:
            state = "dot"
            continue
        elif state in suffix and token == suffix[state][0]:
            state = suffix[state][1]
            continue
        elif state == "newline" and group == "string" and _decode_js_string_literal(token[1:-1]) == "\n":
            state = "close"
            continue
        elif state == "close" and token == ")":
            joined = "\n".join(text for _, text in elements)
            first = next((s for ln in joined.splitlines() if (s := ln.strip())
                          and not s.startswith(("//", "/*", "*", "*/"))
                          and (not s.startswith("#") or s.startswith("#!/usr/bin/env python"))), "")
            markers = ("export function ", "export const ", "function ", "return {", "=> {")
            if first.startswith(("def ", "async def ", "from ", "#!/usr/bin/env python")) or (
                first.startswith("class ") and first.endswith(":")
            ) or (first.startswith("import ") and re.fullmatch(r"import [\w.,\s]+", first)):
                lang = "python"
            elif first.startswith(("export ", "import ", "function ", "async function ", "class ", "'use strict'", '"use strict"')) or sum(m in joined for m in markers) >= 2:
                lang = "javascript"
            else:
                lang = ""
            if lang:
                blocks.append({"lang": lang, "elements": elements, "joined": joined})
                if len(blocks) == 4:
                    break
        state, elements = "", []
    return blocks


def _lint_js_embedded_code_literals(content: str, path: str, *, iron_cage: IronCage | None = None) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    for block in _extract_js_joined_code_arrays(content):
        lang = block["lang"]
        ext, code = (".mjs", "JS_EMBEDDED_SYNTAX") if lang == "javascript" else (".py", "PY_EMBEDDED_SYNTAX")
        elements = block["elements"]
        line_map: list[tuple[int, bool]] = []
        for line, text in elements:
            count = len(re.findall(r"\r\n|[\r\n\u2028\u2029]", text))
            line_map.extend([(line, bool(count))] * (count + 1))
        fallback = next((entry for entry in line_map if entry[1]), line_map[0])
        result = syntax_gate_content(block["joined"], f"{path}::<embedded>{ext}", iron_cage=iron_cage, _check_embedded=False)
        for diag in result["diagnostics"]:
            inner = diag.get("line") or 1
            outer, split = line_map[inner - 1] if 1 <= inner <= len(line_map) else fallback
            hint = r" Unescaped '\n' split the embedded line; use '\\n' in the outer literal." if split else ""
            message = f"Embedded {lang} line {inner}: {str(diag['message'])[:140]}{hint}"
            diagnostics.append({"file": path, "line": outer, "severity": "error", "code": code, "message": message[:260]})
        if lang == "javascript":
            regex_arg = re.compile(r"\bRegExp\s*\(\s*(?:\"((?:\\.|[^\"\\])*)\"|'((?:\\.|[^'\\])*)')")
            control = re.compile(r"(?:^|[^\\])(?:\\\\)*\\[bfv]|[\x08\x0c\x0b]")
            for outer, text in elements:
                if len(diagnostics) >= 8:
                    break
                if text.lstrip().startswith(("//", "/*", "*")):
                    continue
                if any(control.search(arg[1] if arg[1] is not None else arg[2]) for arg in regex_arg.finditer(text)):
                    diagnostics.append({
                        "file": path, "line": outer, "severity": "error", "code": "JS_EMBEDDED_REGEX_BACKSPACE",
                        "message": r"Embedded RegExp string has a control escape (e.g. '\b' becomes a backspace); use '\\\\b' in the outer literal for a word boundary.",
                    })
        if len(diagnostics) >= 8:
            break
    return diagnostics[:8]


def syntax_gate_content(
    content: str, path: str, *, iron_cage: IronCage | None = None, _check_embedded: bool = True,
) -> dict[str, Any]:
    """Run instant in-RAM syntax gate for .cs/.py/.json/.toml/.js/.mjs/.cjs."""
    ext = Path(path).suffix.lower()
    if ext == ".cs":
        try:
            from .csharp_xray import syntax_gate_csharp
            res = syntax_gate_csharp(content, path=path)
        except ImportError:
            res = _fallback_syntax_gate_csharp(content, path=path)
        diags = []
        for err in res.get("errors") or []:
            diags.append({
                "file": path,
                "line": int(err.get("line") or 1),
                "severity": "error",
                "code": str(err.get("code") or "CS_SYNTAX"),
                "message": str(err.get("message") or "C# syntax error"),
            })
        return {"ok": bool(res.get("ok")) and not diags, "diagnostics": diags, "lang": "csharp"}

    if ext == ".py":
        from .contract_gate import python_syntax
        return python_syntax(content, path)

    if ext == ".json":
        if not content.strip():
            return {"ok": True, "diagnostics": [], "lang": "json"}
        try:
            json.loads(content)
            return {"ok": True, "diagnostics": [], "lang": "json"}
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "diagnostics": [{
                    "file": path,
                    "line": int(exc.lineno or 1),
                    "col": int(exc.colno or 0),
                    "severity": "error",
                    "code": "JSON_SYNTAX",
                    "message": str(exc.msg),
                }],
                "lang": "json",
            }

    if ext == ".toml":
        import tomllib

        try:
            tomllib.loads(content)
            return {"ok": True, "diagnostics": [], "lang": "toml"}
        except Exception as exc:
            return {
                "ok": False,
                "diagnostics": [{
                    "file": path,
                    "line": 1,
                    "severity": "error",
                    "code": "TOML_SYNTAX",
                    "message": str(exc),
                }],
                "lang": "toml",
            }

    if ext in (".js", ".mjs", ".cjs"):
        def check_embedded() -> list[dict[str, Any]]:
            if _check_embedded and is_embedded_code_gate_enabled():
                return _lint_js_embedded_code_literals(content, path, iron_cage=iron_cage)
            return []

        node_bin = shutil.which("node")
        if node_bin:
            cage = iron_cage or get_iron_cage()
            # Preserve the exact UTF-8 source on Windows as well. Text-mode
            # translation turns CRLF into CRCRLF, changes parser line numbers
            # and allocates a second full-width string before encoding.
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", suffix=ext, prefix="chimera_jsgate_", delete=False,
                ) as tf:
                    tmp_path = tf.name
                    for offset in range(0, len(content), 65536):
                        tf.write(content[offset:offset + 65536].encode("utf-8"))
                out = cage.spawn_caged([node_bin, "--check", tmp_path], cwd=Path(tmp_path).parent, timeout_s=8.0)
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            if out["ok"]:
                embedded = check_embedded()
                return {"ok": not embedded, "diagnostics": embedded, "lang": "javascript"}
            err_txt = (out.get("stderr") or out.get("stdout") or "JS syntax error").strip()
            line_no = 1
            m = re.search(r":(\d+)\b", err_txt)
            if m:
                line_no = int(m.group(1))
            first_msg = next((ln.strip() for ln in err_txt.splitlines() if "SyntaxError" in ln), err_txt.splitlines()[-1] if err_txt else "SyntaxError")
            return {
                "ok": False,
                "diagnostics": [{
                    "file": path,
                    "line": line_no,
                    "severity": "error",
                    "code": "JS_SYNTAX",
                    "message": first_msg[:260],
                }],
                "lang": "javascript",
            }
        # Fallback if node binary is absent
        fb = _fallback_syntax_gate_csharp(content, path=path)
        diags = [{
            "file": path,
            "line": int(e.get("line") or 1),
            "severity": "error",
            "code": "JS_SYNTAX",
            "message": str(e.get("message") or "JS syntax error"),
        } for e in (fb.get("errors") or [])]
        diags = diags or check_embedded()
        return {"ok": not diags, "diagnostics": diags, "lang": "javascript"}

    return {"ok": True, "diagnostics": [], "lang": ext.lstrip(".") or "text"}


def parse_dotnet_diagnostics(output: str, repo_root: Path | None = None) -> list[dict[str, Any]]:
    """Parse MSBuild / Roslyn CS#### diagnostics from `dotnet build` output."""
    diags: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str, str]] = set()
    for m in _CS_DIAG_RE.finditer(output or ""):
        raw_file = m.group("file").strip()
        rel = raw_file.replace("\\", "/")
        if repo_root is not None:
            try:
                p = Path(raw_file)
                if p.is_absolute():
                    rel = p.resolve().relative_to(repo_root.resolve()).as_posix()
            except Exception:
                pass
        line = int(m.group("line"))
        col = int(m.group("col") or 0)
        sev = m.group("severity").lower()
        code = m.group("code").upper()
        msg = m.group("message").strip()
        dedup = (rel, line, code, msg)
        if dedup in seen:
            continue
        seen.add(dedup)
        diags.append({
            "file": rel,
            "line": line,
            "col": col,
            "severity": sev,
            "code": code,
            "message": msg[:260],
        })
    return diags


def _find_nearest_dotnet_project(file_path: Path, repo_root: Path) -> Path | None:
    cur = file_path.parent if file_path.is_file() or file_path.suffix else file_path
    try:
        root_res = repo_root.resolve()
        cur_res = cur.resolve()
    except OSError:
        return None
    while True:
        try:
            for ext in ("*.csproj", "*.sln"):
                found = sorted(cur_res.glob(ext))
                if found:
                    return found[0]
        except OSError:
            pass
        if cur_res == root_res or cur_res.parent == cur_res:
            break
        if root_res not in cur_res.parents:
            break
        cur_res = cur_res.parent
    return None


class PrecogVerifier:
    """Asynchronous speculative verifier feeding PreInvocation + Stop hook sentinel."""

    def __init__(
        self,
        *,
        iron_cage: IronCage | None = None,
        max_concurrent: int = 2,
        enable_dotnet_build: bool = True,
        enable_pytest: bool = False,
        dotnet_debounce_s: float = 0.25,
    ) -> None:
        self.iron_cage = iron_cage or get_iron_cage()
        self._sem = threading.Semaphore(max(1, int(max_concurrent)))
        self.enable_dotnet_build = bool(enable_dotnet_build)
        self.enable_pytest = bool(enable_pytest)
        self.dotnet_debounce_s = max(0.0, float(dotnet_debounce_s))
        self._lock = threading.Lock()
        # (conversation_id, norm_repo, rel_path) -> entry dict
        self._entries: dict[tuple[str, str, str], dict[str, Any]] = {}
        # Only syntax checks can be reused by source alone.
        self._mtime_cache: collections.OrderedDict[tuple[str, str, str], dict[str, Any]] = collections.OrderedDict()
        self._recent: collections.deque[dict[str, Any]] = collections.deque(maxlen=40)
        self._inflight = 0
        self._idle_cv = threading.Condition(self._lock)
        self._stats = {
            "scheduled": 0,
            "completed": 0,
            "syntax_catches": 0,
            "dotnet_builds": 0,
            "pytest_runs": 0,
            "cache_hits": 0,
        }

    def schedule(
        self,
        conversation_id: str,
        repo: str | Path,
        file_path: str | Path,
        *,
        enable_dotnet_build: bool | None = None,
        enable_pytest: bool | None = None,
    ) -> dict[str, Any]:
        """Schedule non-blocking speculative verification for an edited file."""
        cid = str(conversation_id or "default")
        repo_p = Path(repo)
        nrepo = _norm_repo(repo_p)
        rel_path, abs_path = _norm_rel(repo_p, file_path)

        use_dotnet = self.enable_dotnet_build if enable_dotnet_build is None else bool(enable_dotnet_build)
        use_pytest = self.enable_pytest if enable_pytest is None else bool(enable_pytest)

        with self._lock:
            self._stats["scheduled"] += 1
            self._inflight += 1

        def _worker() -> None:
            acquired = self._sem.acquire(timeout=15.0)
            try:
                if acquired:
                    self.verify_file_now(
                        cid,
                        repo_p,
                        abs_path,
                        enable_dotnet_build=use_dotnet,
                        enable_pytest=use_pytest,
                    )
            finally:
                if acquired:
                    self._sem.release()
                with self._lock:
                    self._inflight = max(0, self._inflight - 1)
                    if self._inflight == 0:
                        self._idle_cv.notify_all()

        t = threading.Thread(target=_worker, daemon=True, name=f"chimera-precog-{rel_path[:24]}")
        t.start()
        return {"ok": True, "scheduled": True, "conversation_id": cid, "repo": nrepo, "file": rel_path}

    def wait_idle(self, timeout_s: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        with self._lock:
            while self._inflight > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._idle_cv.wait(timeout=rem)
            return True

    def verify_file_now(
        self,
        conversation_id: str,
        repo: str | Path,
        file_path: str | Path,
        *,
        enable_dotnet_build: bool | None = None,
        enable_pytest: bool | None = None,
    ) -> dict[str, Any]:
        """Run immediate verification and record keyed diagnostics for (conversation_id, repo, rel_path)."""
        t0 = time.perf_counter()
        cid = str(conversation_id or "default")
        repo_p = Path(repo)
        nrepo = _norm_repo(repo_p)
        rel_path, abs_path = _norm_rel(repo_p, file_path)

        if not abs_path.is_file():
            entry = {
                "conversation_id": cid,
                "repo": nrepo,
                "file": rel_path,
                "mtime_ns": 0,
                "ok": True,
                "blocking": False,
                "diagnostics": [],
                "seen": True,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "verified_at": round(time.time(), 3),
                "stage": "missing",
            }
            with self._lock:
                self._entries.pop((cid, nrepo, rel_path), None)
            return entry

        try:
            st = abs_path.stat()
            mtime_ns = int(st.st_mtime_ns)
            content = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {
                "conversation_id": cid,
                "repo": nrepo,
                "file": rel_path,
                "ok": False,
                "blocking": False,
                "diagnostics": [{"file": rel_path, "line": 1, "severity": "warning", "code": "IO_ERR", "message": str(exc)}],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        ext = abs_path.suffix.lower()
        use_dotnet = self.enable_dotnet_build if enable_dotnet_build is None else bool(enable_dotnet_build)
        if os.environ.get("CHIMERA_PRECOG_DOTNET_BUILD") == "0":
            use_dotnet = False
        use_pytest = self.enable_pytest if enable_pytest is None else bool(enable_pytest)
        syntax_only = not ((ext == ".cs" and use_dotnet) or (ext == ".py" and use_pytest))
        content_id = hashlib.sha256(content.encode("utf-8")).hexdigest()
        cache_key = (nrepo, rel_path, content_id)
        with self._lock:
            cached = self._mtime_cache.get(cache_key) if syntax_only else None
            if cached is not None:
                self._mtime_cache.move_to_end(cache_key)
                self._stats["cache_hits"] += 1
                entry = dict(cached, conversation_id=cid, mtime_ns=mtime_ns, seen=not cached.get("diagnostics"))
                self._entries[(cid, nrepo, rel_path)] = entry
                return entry

        gate = syntax_gate_content(content, rel_path, iron_cage=self.iron_cage)
        diags: list[dict[str, Any]] = list(gate.get("diagnostics") or [])
        stage = "syntax_gate"

        if not diags and ext == ".cs" and use_dotnet and shutil.which("dotnet"):
            proj = _find_nearest_dotnet_project(abs_path, repo_p)
            if proj is not None:
                stage = "dotnet_build"
                cmd = [
                    "dotnet",
                    "build",
                    str(proj),
                    "--no-restore",
                    "--nologo",
                    "-v:q",
                    "-m:4",
                    "--disable-build-servers",
                ]
                res = self.iron_cage.spawn_caged(
                    cmd,
                    cwd=proj.parent,
                    timeout_s=45.0,
                    use_singleflight=False,
                )
                with self._lock:
                    self._stats["dotnet_builds"] += 1
                if not res.get("ok"):
                    parsed = parse_dotnet_diagnostics(
                        (res.get("stdout") or "") + "\n" + (res.get("stderr") or ""),
                        repo_root=repo_p,
                    )
                    if parsed:
                        diags.extend(parsed)
                    else:
                        diags.append({
                            "file": rel_path,
                            "line": 1,
                            "severity": "error",
                            "code": "CS_BUILD",
                            "message": ((res.get("stderr") or res.get("stdout") or "dotnet build failed").strip())[:260],
                        })

        elif not diags and ext == ".py" and use_pytest:
            test_cand = _find_matching_py_test(repo_p, rel_path)
            if test_cand is not None:
                stage = "pytest"
                res = self.iron_cage.spawn_caged(
                    [sys.executable, "-m", "pytest", "-q", str(test_cand)],
                    cwd=repo_p,
                    timeout_s=25.0,
                    use_singleflight=False,
                )
                with self._lock:
                    self._stats["pytest_runs"] += 1
                if not res.get("ok"):
                    tail = ((res.get("stdout") or "") + "\n" + (res.get("stderr") or "")).strip().splitlines()[-3:]
                    diags.append({
                        "file": rel_path,
                        "line": 1,
                        "severity": "error",
                        "code": "PYTEST_FAIL",
                        "message": " | ".join(t.strip() for t in tail if t.strip())[:260] or "pytest failed",
                    })

        blocking = any(str(d.get("severity") or "error").lower() == "error" for d in diags)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        entry = {
            "conversation_id": cid,
            "repo": nrepo,
            "file": rel_path,
            "mtime_ns": mtime_ns,
            "content_id": content_id,
            "ok": not blocking,
            "blocking": blocking,
            "diagnostics": diags,
            "seen": False if diags else True,
            "elapsed_ms": elapsed_ms,
            "verified_at": round(time.time(), 3),
            "stage": stage,
        }

        with self._lock:
            self._stats["completed"] += 1
            if blocking:
                self._stats["syntax_catches"] += 1
            self._entries[(cid, nrepo, rel_path)] = entry
            if syntax_only and not any(d.get("code") == "PY_WORKER" for d in diags):
                self._mtime_cache[cache_key] = dict(entry)
                self._mtime_cache.move_to_end(cache_key)
                while len(self._mtime_cache) > 128:
                    self._mtime_cache.popitem(last=False)
            self._recent.append({
                "conversation_id": cid,
                "file": rel_path,
                "ok": entry["ok"],
                "blocking": blocking,
                "diag_count": len(diags),
                "stage": stage,
                "elapsed_ms": elapsed_ms,
            })
        return entry

    def _refresh_if_stale(self, entry: dict[str, Any]) -> dict[str, Any]:
        """If file changed on disk since last check, re-run fast in-RAM syntax gate (< 2 ms)."""
        repo_p = Path(entry["repo"])
        fp = repo_p / entry["file"]
        if not fp.is_file():
            entry["blocking"] = False
            entry["ok"] = True
            entry["diagnostics"] = []
            return entry
        try:
            st = fp.stat()
            content = fp.read_text(encoding="utf-8", errors="replace")
            content_id = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if content_id == entry.get("content_id"):
                return entry
            entry["content_id"] = content_id
            gate = syntax_gate_content(content, entry["file"], iron_cage=self.iron_cage)
            diags = list(gate.get("diagnostics") or [])
            blocking = any(str(d.get("severity") or "error").lower() == "error" for d in diags)
            entry["mtime_ns"] = int(st.st_mtime_ns)
            entry["diagnostics"] = diags
            entry["blocking"] = blocking
            entry["ok"] = not blocking
            if diags:
                entry["seen"] = False
        except OSError:
            pass
        return entry

    def consume_diagnostics(
        self,
        conversation_id: str,
        repo: str | Path | None = None,
    ) -> list[dict[str, Any]]:
        """Return unseen diagnostics for PreInvocation injection and mark them seen."""
        cid = str(conversation_id or "default")
        nrepo = _norm_repo(repo) if repo else None
        out: list[dict[str, Any]] = []
        with self._lock:
            for (ecid, erepo, _rel), entry in list(self._entries.items()):
                if ecid != cid:
                    continue
                if nrepo is not None and erepo != nrepo:
                    continue
                self._refresh_if_stale(entry)
                if not entry.get("seen") and entry.get("diagnostics"):
                    for d in entry["diagnostics"]:
                        out.append({
                            **d,
                            "repo": erepo,
                            "stage": entry.get("stage", "syntax_gate"),
                        })
                    entry["seen"] = True
        return out

    def get_blocking_errors(
        self,
        conversation_id: str,
        repo: str | Path | None = None,
    ) -> list[dict[str, Any]]:
        """Return all current blocking syntax/compile errors for files edited by conversation_id."""
        cid = str(conversation_id or "default")
        nrepo = _norm_repo(repo) if repo else None
        blocking_diags: list[dict[str, Any]] = []
        with self._lock:
            for (ecid, erepo, _rel), entry in list(self._entries.items()):
                if ecid != cid:
                    continue
                if nrepo is not None and erepo != nrepo:
                    continue
                self._refresh_if_stale(entry)
                if entry.get("blocking"):
                    for d in entry.get("diagnostics") or []:
                        if str(d.get("severity") or "error").lower() == "error":
                            blocking_diags.append({**d, "repo": erepo})
        return blocking_diags

    def has_blocking_errors(
        self,
        conversation_id: str,
        repo: str | Path | None = None,
    ) -> bool:
        """True if conversation_id has unresolved blocking syntax/compile errors."""
        return len(self.get_blocking_errors(conversation_id, repo)) > 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            blocking_entries = sum(1 for e in self._entries.values() if e.get("blocking"))
            return {
                "ok": True,
                "inflight": self._inflight,
                "active_entries": len(self._entries),
                "blocking_count": blocking_entries,
                "stats": dict(self._stats),
                "recent": list(reversed(self._recent))[:12],
            }


def _find_matching_py_test(repo_root: Path, rel_path: str) -> Path | None:
    stem = Path(rel_path).stem
    if stem.startswith("test_"):
        cand = repo_root / rel_path
        return cand if cand.is_file() else None
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        return None
    direct = tests_dir / f"test_{stem}.py"
    if direct.is_file():
        return direct
    return None


def _apply_candidate_edits(sandbox_root: Path, candidate: dict[str, Any]) -> list[str]:
    """Apply candidate `files` dict and/or `edits` list inside an isolated sandbox root."""
    touched: list[str] = []
    root_res = sandbox_root.resolve()

    def _safe_target(rel: str) -> Path:
        p = (sandbox_root / rel).resolve()
        if p != root_res and root_res not in p.parents:
            raise ValueError(f"path_escape_denied:{rel}")
        return p

    files_map = candidate.get("files")
    if isinstance(files_map, dict):
        for rel, content in files_map.items():
            tp = _safe_target(str(rel))
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(str(content), encoding="utf-8")
            touched.append(str(rel).replace("\\", "/"))

    edits = candidate.get("edits")
    if isinstance(edits, list):
        for ed in edits:
            if not isinstance(ed, dict):
                continue
            rel = str(ed.get("path") or "").strip()
            if not rel:
                continue
            tp = _safe_target(rel)
            if ed.get("delete"):
                if tp.exists():
                    tp.unlink()
            elif "content" in ed and ed["content"] is not None:
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_text(str(ed["content"]), encoding="utf-8")
            elif "old" in ed and "new" in ed:
                if not tp.is_file():
                    raise FileNotFoundError(f"edit_target_missing:{rel}")
                cur = tp.read_text(encoding="utf-8")
                old = str(ed["old"])
                new = str(ed["new"])
                if old not in cur:
                    raise ValueError(f"edit_target_not_found:{rel}")
                updated = cur.replace(old, new) if ed.get("replace_all") else cur.replace(old, new, 1)
                tp.write_text(updated, encoding="utf-8")
            touched.append(rel.replace("\\", "/"))
    return sorted(set(touched))


def _parse_oracle_metric(stdout: str, exit_code: int) -> dict[str, Any]:
    """Parse deterministic scorer JSON from oracle stdout (last JSON object wins)."""
    text = (stdout or "").strip()
    parsed: dict[str, Any] | None = None
    if text:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            for line in reversed(text.splitlines()):
                ln = line.strip()
                if not (ln.startswith("{") and ln.endswith("}")):
                    continue
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        parsed = obj
                        break
                except json.JSONDecodeError:
                    continue

    if parsed is not None:
        # A tool printing a green metric before crashing is still a failure.
        passed = exit_code == 0 and parsed.get("pass", True) is True
        try:
            score = float(parsed.get("score", 1.0 if passed else 0.0))
        except (TypeError, ValueError):
            score = 1.0 if passed else 0.0
        import math
        if not math.isfinite(score):
            return {"pass": False, "score": 0.0, "raw_metric": None}
        return {"pass": passed, "score": score, "raw_metric": parsed}

    passed = exit_code == 0
    return {"pass": passed, "score": 1.0 if passed else 0.0, "raw_metric": None}


def _copy_filtered_sandbox(src_repo: Path, dst_dir: Path) -> None:
    """Use private copies and fail when a selected source cannot be copied."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src_repo):
        dirs[:] = [d for d in dirs if d not in _SKIP_SANDBOX_DIRS]
        for directory in dirs:
            folder = Path(root) / directory
            if folder.is_symlink() or (getattr(folder.lstat(), "st_file_attributes", 0) & 0x400):
                raise ValueError(f"linked_sandbox_directory:{directory}")
        rel_root = Path(root).relative_to(src_repo)
        target_root = dst_dir / rel_root
        target_root.mkdir(parents=True, exist_ok=True)
        for fn in files:
            sp = Path(root) / fn
            dp = target_root / fn
            if sp.is_symlink():
                raise ValueError(f"linked_sandbox_input:{sp.name}")
            try:
                shutil.copy2(sp, dp)
            except OSError:
                shutil.copyfile(sp, dp)


class ShadowTournament:
    """Isolated multi-candidate patch/algorithm arena with deterministic oracle scoring."""

    MAX_HISTORY = 32

    def __init__(self, *, iron_cage: IronCage | None = None) -> None:
        self.iron_cage = iron_cage or get_iron_cage()
        self._lock = threading.Lock()
        self._tournaments: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._total = 0

    def run_nano(
        self, root: str | Path, recipe: str | Path, *, seed: int = 48121,
        model_tokens: bool = False, mode: str = "nano", cold: bool = False,
    ) -> dict[str, Any]:
        """Run a local function tournament without registering a promotable patch."""
        from .nano_tournament import run_nano_tournament

        return run_nano_tournament(self, root, recipe, seed=seed, model_tokens=model_tokens,
                                   mode=mode, cold=cold)

    def _prepare_sandbox(self, repo_path: Path, sandbox_dir: Path, isolation: str) -> str:
        use_wt = isolation == "worktree" or (isolation == "auto" and (repo_path / ".git").exists())
        if use_wt and shutil.which("git"):
            res = self.iron_cage.spawn_caged(
                ["git", "worktree", "add", "--detach", "--force", str(sandbox_dir), "HEAD"],
                cwd=repo_path,
                timeout_s=15.0,
            )
            if res.get("ok") and sandbox_dir.is_dir():
                return "git_worktree"
            if sandbox_dir.exists():
                shutil.rmtree(sandbox_dir, ignore_errors=True)
        _copy_filtered_sandbox(repo_path, sandbox_dir)
        return "filtered_copy"

    def _cleanup_sandbox(self, repo_path: Path, sandbox_dir: Path, mode: str) -> None:
        try:
            if mode == "git_worktree" and shutil.which("git"):
                self.iron_cage.spawn_caged(
                    ["git", "worktree", "remove", "--force", str(sandbox_dir)],
                    cwd=repo_path,
                    timeout_s=10.0,
                )
        finally:
            if sandbox_dir.exists():
                shutil.rmtree(sandbox_dir, ignore_errors=True)

    def run(
        self,
        repo: str | Path,
        candidates: list[dict[str, Any]],
        oracle_cmd: str | list[str] | None = None,
        *,
        timeout_s: float = 30.0,
        isolation: str = "auto",
        holdout_spec: dict[str, Any] | None = None,
        aa_gate_spec: dict[str, Any] | None = None,
        record_history: bool = True,
    ) -> dict[str, Any]:
        """Execute 2-3+ competing candidates in isolated sandboxes and rank by oracle metrics."""
        from .aa_holdout_gate import (
            Verdict,
            benchmark_paired_aa,
            derive_edge_case_inputs,
            split_holdout_corpus,
            verify_differential_replay,
        )

        repo_path = Path(repo).resolve()
        if not repo_path.is_dir():
            return {"ok": False, "error": f"repo_not_found:{repo_path}"}
        if not candidates or not isinstance(candidates, list):
            return {"ok": False, "error": "candidates_required"}
        if len(candidates) > 8:
            return {"ok": False, "error": "too_many_candidates_max_8"}

        t0 = time.perf_counter()
        tid = f"trn_{uuid.uuid4().hex[:10]}"
        results: list[dict[str, Any]] = []
        cand_specs: dict[str, dict[str, Any]] = {}
        holdout_meta: dict[str, Any] | None = None
        if isinstance(holdout_spec, dict) and holdout_spec.get("recorded_calls") is not None:
            _hsplit = split_holdout_corpus(
                holdout_spec["recorded_calls"],
                every_n=int(holdout_spec.get("every_n") or 5),
            )
            holdout_meta = {
                "enabled": True,
                "every_n": _hsplit.every_n,
                "visible_count": len(_hsplit.visible),
                "holdout_count": len(_hsplit.holdout),
                "holdout_sha256": _hsplit.holdout_sha256,
            }

        for idx, raw_cand in enumerate(candidates):
            cand = dict(raw_cand) if isinstance(raw_cand, dict) else {}
            cname = str(cand.get("name") or f"cand_{idx + 1}")
            cmd = cand.get("cmd") or oracle_cmd
            if not cmd:
                results.append({
                    "name": cname,
                    "pass": False,
                    "score": float("-inf"),
                    "exit_code": -1,
                    "elapsed_ms": 0.0,
                    "error": "oracle_cmd_missing",
                })
                continue

            if cname in cand_specs:
                return {"ok": False, "error": "duplicate_candidate_name"}
            cand_specs[cname] = {
                "files": cand.get("files") if isinstance(cand.get("files"), dict) else None,
                "edits": cand.get("edits") if isinstance(cand.get("edits"), list) else None,
            }

            tmp_parent = Path(tempfile.mkdtemp(prefix=f"chimera_trn_{tid}_{idx}_"))
            sandbox_dir = tmp_parent / "ws"
            iso_mode = "filtered_copy"
            try:
                iso_mode = self._prepare_sandbox(repo_path, sandbox_dir, isolation=isolation)
                touched = _apply_candidate_edits(sandbox_dir, cand)
                run_res = self.iron_cage.spawn_caged(cmd, cwd=sandbox_dir, timeout_s=timeout_s)
                metric = _parse_oracle_metric(run_res.get("stdout", ""), int(run_res.get("exit_code", -1)))
                cand_pass = bool(metric["pass"] and run_res.get("ok") and not run_res.get("timed_out"))
                holdout_report: dict[str, Any] | None = None
                aa_report: dict[str, Any] | None = None
                disqual_reason: str | None = None

                # 20% Blind Holdout + Derived Edge-Case Verification (hidden from candidate prompt!)
                h_run: dict[str, Any] | None = None
                if cand_pass and isinstance(holdout_spec, dict):
                    if callable(holdout_spec.get("original_fn")) and callable(holdout_spec.get("candidate_factory")):
                        cand_fn = holdout_spec["candidate_factory"](sandbox_dir)
                        edge_list = holdout_spec.get("edge_cases")
                        if edge_list is None and holdout_spec.get("edge_domain"):
                            edge_list = derive_edge_case_inputs(str(holdout_spec["edge_domain"]))
                        hres = verify_differential_replay(
                            holdout_spec["original_fn"],
                            cand_fn,
                            holdout_spec.get("recorded_calls") or [],
                            every_n=int(holdout_spec.get("every_n") or 5),
                            edge_cases=edge_list,
                            float_atol=float(holdout_spec.get("float_atol") or 0.0),
                            float_rtol=float(holdout_spec.get("float_rtol") or 0.0),
                        )
                        holdout_report = hres.to_dict()
                        if not hres.ok:
                            cand_pass = False
                            disqual_reason = "blind_holdout_or_edge_mismatch"
                    elif holdout_spec.get("holdout_cmd"):
                        h_run = self.iron_cage.spawn_caged(holdout_spec["holdout_cmd"], cwd=sandbox_dir, timeout_s=timeout_s)
                        h_metric = _parse_oracle_metric(h_run.get("stdout", ""), int(h_run.get("exit_code", -1)))
                        holdout_report = {
                            "ok": bool(h_metric["pass"] and h_run.get("ok") and not h_run.get("timed_out")),
                            "exit_code": int(h_run.get("exit_code", -1)),
                            "raw_metric": h_metric["raw_metric"],
                        }
                        if not holdout_report["ok"]:
                            cand_pass = False
                            disqual_reason = "blind_holdout_cmd_failed"

                # Optional Paired A/A Quartile Noise-Band Gate
                if cand_pass and isinstance(aa_gate_spec, dict):
                    if callable(aa_gate_spec.get("original_fn")) and callable(aa_gate_spec.get("candidate_factory")):
                        cand_fn_aa = aa_gate_spec["candidate_factory"](sandbox_dir)
                        aa_res = benchmark_paired_aa(
                            aa_gate_spec["original_fn"],
                            cand_fn_aa,
                            aa_gate_spec.get("inputs") or [],
                            rounds=int(aa_gate_spec.get("rounds") or 15),
                            warmup=int(aa_gate_spec.get("warmup") or 2),
                            inner_iters=int(aa_gate_spec.get("inner_iters") or 1),
                        )
                        aa_report = aa_res.to_dict()
                        if bool(aa_gate_spec.get("require_faster", True)) and aa_res.verdict != Verdict.FASTER:
                            cand_pass = False
                            disqual_reason = f"aa_gate_{aa_res.verdict.value}"

                measured_runs = [run_res] + ([h_run] if isinstance(h_run, dict) else [])
                peaks: list[float] = []
                for r in measured_runs:
                    val = r.get("peak_rss_mib") if isinstance(r, dict) else None
                    if (
                        isinstance(val, (int, float))
                        and type(val) is not bool
                        and math.isfinite(float(val))
                        and float(val) > 0
                    ):
                        peaks.append(float(val))
                    else:
                        peaks = []
                        break
                results.append({
                    "name": cname,
                    "pass": cand_pass,
                    "oracle_pass": bool(metric["pass"]),
                    "score": float(metric["score"]),
                    "raw_metric": metric["raw_metric"],
                    "holdout_verified": bool(holdout_report and holdout_report.get("ok")),
                    "holdout_report": holdout_report,
                    "aa_cleared": bool(aa_report and aa_report.get("cleared_noise_band")),
                    "aa_report": aa_report,
                    "disqualified_reason": disqual_reason,
                    "exit_code": int(run_res.get("exit_code", -1)),
                    "timed_out": bool(run_res.get("timed_out", False)),
                    "elapsed_ms": float(run_res.get("elapsed_ms", 0.0)),
                    "peak_rss_mib": (max(peaks) if peaks else None),
                    "isolation": iso_mode,
                    "touched_files": touched,
                    "stdout_tail": (run_res.get("stdout") or "")[-600:],
                    "stderr_tail": (run_res.get("stderr") or "")[-400:],
                })
            except Exception as exc:
                results.append({
                    "name": cname,
                    "pass": False,
                    "score": float("-inf"),
                    "exit_code": -1,
                    "elapsed_ms": 0.0,
                    "isolation": iso_mode,
                    "error": str(exc),
                })
            finally:
                self._cleanup_sandbox(repo_path, sandbox_dir, iso_mode)
                shutil.rmtree(tmp_parent, ignore_errors=True)

        ranked = sorted(
            results,
            key=lambda r: (
                1 if r.get("pass") else 0,
                float(r.get("score") if r.get("score") != float("-inf") else -1e18),
                -float(r.get("elapsed_ms", 0.0)),
            ),
            reverse=True,
        )
        for rank_idx, r in enumerate(ranked, start=1):
            r["rank"] = rank_idx
            if r.get("score") == float("-inf"):
                r["score"] = 0.0

        winner = ranked[0] if (ranked and ranked[0].get("pass")) else None
        record = {
            "ok": True,
            "tournament_id": tid,
            "repo": str(repo_path).replace("\\", "/"),
            "candidates_count": len(ranked),
            "rankings": ranked,
            "winner": winner,
            "holdout_gate": holdout_meta,
            "promoted": False,
            "promoted_at": None,
            "promoted_files": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "created_at": round(time.time(), 3),
            "_specs": cand_specs,
        }
        if not record_history:
            return {k: v for k, v in record.items() if not k.startswith("_")}
        with self._lock:
            self._total += 1
            self._tournaments[tid] = record
            self._tournaments.move_to_end(tid)
            while len(self._tournaments) > self.MAX_HISTORY:
                self._tournaments.popitem(last=False)

        return {k: v for k, v in record.items() if not k.startswith("_")}

    def promote_winner(self, tournament_id: str, *, force: bool = False) -> dict[str, Any]:
        """Atomically apply the winning candidate's edits to the real repository."""
        with self._lock:
            rec = self._tournaments.get(str(tournament_id))
        if rec is None:
            return {"ok": False, "error": f"tournament_not_found:{tournament_id}"}
        winner = rec.get("winner")
        if not winner:
            if not force or not rec.get("rankings"):
                return {"ok": False, "error": "no_passing_winner", "tournament_id": tournament_id}
            winner = rec["rankings"][0]

        wname = str(winner["name"])
        spec = (rec.get("_specs") or {}).get(wname) or {}
        repo_path = Path(rec["repo"])
        if not repo_path.is_dir():
            return {"ok": False, "error": f"repo_not_found:{repo_path}"}

        # Compute full target snapshot for atomic rollback safety
        target_rels: set[str] = set()
        if isinstance(spec.get("files"), dict):
            target_rels.update(str(k) for k in spec["files"].keys())
        if isinstance(spec.get("edits"), list):
            for ed in spec["edits"]:
                if isinstance(ed, dict) and ed.get("path"):
                    target_rels.add(str(ed["path"]))

        backups: dict[Path, bytes | None] = {}
        root_res = repo_path.resolve()
        for rel in target_rels:
            tp = (repo_path / rel).resolve()
            if tp != root_res and root_res not in tp.parents:
                return {"ok": False, "error": f"path_escape_denied:{rel}"}
            backups[tp] = tp.read_bytes() if tp.is_file() else None

        try:
            touched = _apply_candidate_edits(repo_path, spec)
            # Syntax gate check after staging; roll back if any edited file fails syntax
            gate_errors: list[dict[str, Any]] = []
            for rel in touched:
                tp = (repo_path / rel).resolve()
                if tp.is_file():
                    g = syntax_gate_content(tp.read_text(encoding="utf-8", errors="replace"), rel, iron_cage=self.iron_cage)
                    if not g["ok"]:
                        gate_errors.extend(g["diagnostics"])
            if gate_errors:
                raise ValueError(f"winner_syntax_gate_failed:{gate_errors[0].get('message')}")
        except Exception as exc:
            for tp, orig in backups.items():
                try:
                    if orig is None:
                        if tp.exists():
                            tp.unlink()
                    else:
                        tp.parent.mkdir(parents=True, exist_ok=True)
                        tp.write_bytes(orig)
                except OSError:
                    pass
            return {"ok": False, "rolled_back": True, "error": str(exc), "tournament_id": tournament_id}

        with self._lock:
            rec["promoted"] = True
            rec["promoted_at"] = round(time.time(), 3)
            rec["promoted_files"] = touched

        return {
            "ok": True,
            "tournament_id": tournament_id,
            "winner": wname,
            "score": winner.get("score"),
            "promoted_files": touched,
            "rolled_back": False,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            recent = [
                {
                    "tournament_id": r["tournament_id"],
                    "repo": r["repo"],
                    "candidates_count": r["candidates_count"],
                    "winner": (r["winner"]["name"] if r.get("winner") else None),
                    "winner_score": (r["winner"]["score"] if r.get("winner") else None),
                    "promoted": bool(r.get("promoted")),
                    "elapsed_ms": r.get("elapsed_ms"),
                }
                for r in reversed(self._tournaments.values())
            ][:12]
            return {
                "ok": True,
                "tournaments_total": self._total,
                "stored_count": len(self._tournaments),
                "recent": recent,
            }


_DEFAULT_PRECOG_LOCK = threading.Lock()
_DEFAULT_PRECOG: PrecogVerifier | None = None
_DEFAULT_TOURNAMENT: ShadowTournament | None = None


def get_precog_verifier() -> PrecogVerifier:
    global _DEFAULT_PRECOG
    with _DEFAULT_PRECOG_LOCK:
        if _DEFAULT_PRECOG is None:
            _DEFAULT_PRECOG = PrecogVerifier()
        return _DEFAULT_PRECOG


def get_shadow_tournament() -> ShadowTournament:
    global _DEFAULT_TOURNAMENT
    with _DEFAULT_PRECOG_LOCK:
        if _DEFAULT_TOURNAMENT is None:
            _DEFAULT_TOURNAMENT = ShadowTournament()
        return _DEFAULT_TOURNAMENT
