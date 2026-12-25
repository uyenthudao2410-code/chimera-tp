"""Bounded JS/TS analysis and scoped clean-room tool permissions."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading

JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".cts", ".mts")
_MAX_FILE = 1_200_000
_MAX_BATCH = 3_000_000
_LOCK = threading.Lock()
_ACTIVE = ContextVar("nano_session", default=None)
_ROLES: dict[str, tuple[str, Path | None]] = {}


@contextmanager
def restricted_session(session_id: str, role: str, packet: Path | None = None):
    """Bind a broker-owned session ID. Tool arguments cannot relax its role."""
    if (not isinstance(session_id, str) or session_id != session_id.strip()
            or session_id in ("", "default") or role not in {"author", "tester", "auditor", "miner"}):
        raise ValueError("a dedicated session and known role are required")
    allowed = packet.resolve(strict=True) if packet else None
    if allowed is not None and not allowed.is_file():
        raise ValueError("expected one role packet")
    with _LOCK:
        if session_id in _ROLES:
            raise ValueError("role already bound")
        _ROLES[session_id] = (role, allowed)
    token = _ACTIVE.set(session_id)
    try:
        yield
    finally:
        _ACTIVE.reset(token)
        with _LOCK:
            _ROLES.pop(session_id, None)


def isolation_active() -> bool:
    """Workers handling an anonymous request cannot infer its role from ContextVar."""
    with _LOCK:
        return bool(_ROLES) or _ACTIVE.get() is not None


def tool_denied(session_id, name, args, claimed_role=None, *, issued_session: str = ""):
    active = _ACTIVE.get()
    if not active and not _ROLES and not claimed_role:
        return False
    with _LOCK:
        # A broker can bind an already-issued transport while the request
        # thread has no ContextVar. Tool arguments cannot override that binding.
        if issued_session and issued_session in _ROLES:
            return True
        binding = _ROLES.get(active or session_id)
        isolated = bool(_ROLES)
    if not binding:
        # Only a pre-existing server-issued HTTP session can carry ordinary
        # calls across a concurrent role scope. Never take trust from tool args.
        return bool(active or (isolated and not issued_session) or
                    claimed_role in ("miner", "author", "tester", "auditor"))
    _, packet = binding
    if packet is None or name.lower() not in {"read", "read_file", "view_file"}:
        return True
    paths = [args[k] for k in ("file_path", "path", "AbsolutePath", "Path") if k in args]
    if len(paths) != 1 or not isinstance(paths[0], str):
        return True
    if set(args) - {"file_path", "path", "AbsolutePath", "Path", "limit", "offset", "StartLine", "EndLine"}:
        return True
    try:
        file = Path(paths[0])
        return not file.is_absolute() or file.is_symlink() or file.resolve(strict=True) != packet
    except (ValueError, OSError, RuntimeError):
        return True


def _baseline(root: Path, rel: str, *, raw=False):
    try:
        target = (root / rel).resolve()
        if target.is_relative_to(root):
            with target.open("rb") as stream:
                data = stream.read(_MAX_FILE + 1)
            if len(data) <= _MAX_FILE:
                return data if raw else data.decode("utf-8")
    except FileNotFoundError:
        return b"" if raw else ""
    except (OSError, UnicodeError, ValueError):
        pass
    return None


def _adapter_payload(root: Path, staged: dict[str, str]) -> bytes:
    """Encode the same JSON list, with only one file baseline open at a time."""
    from io import BytesIO, TextIOWrapper

    result = BytesIO()
    result.write(b"[")

    def fragment(text):
        # Same JSON escaping as json.dumps(items). Each chunk ends at a
        # Unicode character boundary, including when decoding from bytes.
        result.write(json.dumps(text)[1:-1].encode("ascii"))

    for index, (file, source) in enumerate(staged.items()):
        if index:
            result.write(b", ")
        result.write(b'{"file": ' + json.dumps(file).encode("ascii") + b', "source": "')
        for i in range(0, len(source), 65536):
            fragment(source[i:i + 65536])
        result.write(b'", "before": ')
        data = _baseline(root, file, raw=True)
        if data is None:
            result.write(b"null")
        else:
            start = result.tell()
            result.write(b'"')
            try:
                with TextIOWrapper(BytesIO(data), encoding="utf-8", newline="") as stream:
                    while piece := stream.read(65536):
                        fragment(piece)
                result.write(b'"')
            except UnicodeDecodeError:
                # The old reader treated an invalid UTF-8 file as unavailable.
                result.seek(start)
                result.truncate()
                result.write(b"null")
        del data
        result.write(b"}")
    result.write(b"]")
    return result.getvalue()


def javascript_findings(repo, staged, *, strict=False):
    """Parse only with a trusted local adapter, never execute the target project."""
    from .contract_gate import nano_mode

    if not staged or nano_mode() == "off":
        return []
    root = Path(repo).resolve()
    finding = {
        "code": "NANO_UNAVAILABLE", "severity": "error" if strict else "warning",
        "message": "JS/TS nano analysis unavailable or beyond its budget", "line": 1, "col": 0,
    }
    try:
        config = Path.home() / ".chimera" / "nano-js.json"
        script = os.environ.get("CHIMERA_NANO_JS_ADAPTER")
        if not script:
            script = json.loads(config.read_text(encoding="utf-8"))["adapter"]
        entry = Path(script)
        if not entry.is_absolute() or not entry.is_file():
            raise ValueError("unconfigured adapter")
        adapter = entry.resolve()
        base = adapter.parent.parent
        node = shutil.which("node")
        if not node:
            raise ValueError("missing Node")
        size = 0
        for file, source in staged.items():
            if len(source) > _MAX_FILE or (size := size + len(source)) > _MAX_BATCH:
                return [{**finding, "file": file}]
        proc = subprocess.run(
            [node, "--permission", "--disable-warning=ExperimentalWarning", "--max-old-space-size=128",
             f"--allow-fs-read={adapter}", f"--allow-fs-read={base / 'src' / 'nano-islands.js'}",
             f"--allow-fs-read={base / 'node_modules' / 'acorn'}",
             f"--allow-fs-read={base / 'package.json'}", str(adapter)],
            cwd=base, timeout=4, input=_adapter_payload(root, staged), capture_output=True, check=True,
            env={k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TMP", "TEMP"}},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        found = json.loads(proc.stdout)
        for item in found:
            confirmed = item.pop("confirmed", False)
            if strict and (confirmed or item["code"] == "NANO_UNAVAILABLE"):
                item["severity"] = "error"
        return sorted(found, key=lambda d: d["severity"] != "error")[:8]
    except (ValueError, OSError, KeyError, subprocess.SubprocessError):
        return [{**finding, "file": next(iter(staged))}]


def edit_hints(repo, file, tool, args):
    from .contract_gate import nano_mode, nano_write_hints

    if not repo or nano_mode() == "off" or not file.lower().endswith((".py", *JS_SUFFIXES)):
        return []
    if tool in {"write", "write_file", "write_to_file"}:
        source = args.get("content", args.get("CodeContent"))
    else:
        source = _baseline(Path(repo).resolve(), file)
        chunks = args.get("ReplacementChunks", args.get("Edits", args.get("edits", [args])))
        if not source or not isinstance(chunks, list) or len(chunks) > 32:
            return []
        for part in chunks:
            if not isinstance(part, dict):
                return []
            old = part.get("old_string", part.get("old", part.get("TargetContent", part.get("Target"))))
            new = part.get("new_string", part.get("new", part.get("ReplacementContent", part.get("Replacement"))))
            if not isinstance(old, str) or not old or not isinstance(new, str) or source.count(old) != 1:
                return []
            if len(source) - len(old) + len(new) > _MAX_FILE:
                return []
            source = source.replace(old, new, 1)
    if not isinstance(source, str):
        return []
    if file.lower().endswith(".py"):
        return nano_write_hints(file, source)
    return javascript_findings(repo, {file: source})[:3]
