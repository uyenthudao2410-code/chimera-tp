"""Local verification input identities. Partial scans never authorize reuse.

The caller declares whether an operation is deterministic over this workspace
and its inherited environment. A snapshot is a conservative superset of local
dependencies, not an assertion about network, clock, or out-of-tree inputs.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# A process-local keyed digest avoids exporting environment values or a
# reusable verifier for individual values. Receipts never cross processes.
_ENV_KEY = os.urandom(32)
_MAX_FILES = 4096
_MAX_BYTES = 32 * 1024 * 1024
_IGNORED = frozenset({".git", "__pycache__", ".pytest_cache"})
CACHE_TTL = 60.0


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")


def environment_id() -> str:
    return hashlib.blake2s(_encode(dict(os.environ)), key=_ENV_KEY, digest_size=16).hexdigest()


def _version(s: os.stat_result) -> tuple:
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _tools(root: Path, executables: tuple[str, ...]) -> list:
    tools = []
    for exe in sorted(set(executables)):
        path = Path(exe)
        if not path.is_absolute():
            resolved = shutil.which(exe)
            if (root / path).exists() or not resolved:
                raise _Incomplete("ambiguous_tool")
            path = Path(resolved)
        tools.append((str(path.resolve()), _version(path.stat())))
    return tools


class _Incomplete(Exception):
    pass


@dataclass(frozen=True)
class Inputs:
    sha256: str
    files: int
    size: int
    reason: str = ""
    has_bytecode: bool = field(default=False, compare=False)

    @property
    def reusable(self) -> bool:
        return not self.reason

    @property
    def key(self) -> str:
        return hashlib.blake2s(bytes.fromhex(self.sha256), digest_size=16).hexdigest()

    def receipt(self, *, reason: str = "") -> dict[str, Any]:
        return dict(sha256=self.sha256, files=self.files, bytes=self.size,
                    reusable=self.reusable and not reason, reason=reason or self.reason or "stable")


def capture(
    root: Path, policy: Any, *, executables: tuple[str, ...] = (),
    disabled: str = "", max_entries: int = _MAX_FILES, max_bytes: int = _MAX_BYTES,
    generated_dirs: frozenset[str] = frozenset(),
    content_hashes: dict[str, str] | None = None,
) -> Inputs:
    """Hash the full bounded tree and optionally export a complete file manifest."""
    manifest = None
    if content_hashes is not None:
        content_hashes.clear()
        manifest = {}
    if disabled:
        return Inputs(os.urandom(32).hex(), 0, 0, disabled)
    files = size = entries = 0
    has_bytecode = bool(os.environ.get("PYTHONPYCACHEPREFIX"))
    try:
        root = root.resolve()
        env = environment_id()
        digest = hashlib.sha256(_encode([
            "chimera-local-verify-2", str(root), policy, env, sys.version, sorted(generated_dirs),
            sys.prefix, _tools(root, executables),
        ]))
        stack = [(str(root), "")]
        while stack:
            dirname, prefix = stack.pop()
            listing = []
            with os.scandir(dirname) as children:
                for child in children:
                    if (child.name in _IGNORED or child.name in generated_dirs) and child.is_dir(follow_symlinks=False):
                        has_bytecode |= child.name == "__pycache__"
                        continue
                    entries += 1
                    if entries > max_entries:
                        raise _Incomplete("entry_limit")
                    listing.append(child)
            for child in sorted(listing, key=lambda c: c.name):
                rel = prefix + child.name
                info = child.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise _Incomplete("linked_input")
                if stat.S_ISDIR(info.st_mode):
                    digest.update(_encode(["dir", rel, info.st_mode]))
                    stack.append((child.path, rel + "/"))
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise _Incomplete("special_input")
                if size + info.st_size > max_bytes:
                    raise _Incomplete("byte_limit")
                h = hashlib.sha256()
                with open(child.path, "rb") as src:
                    # Windows DirEntry.stat omits dev/ino. Compare the open
                    # descriptor with itself across the read on all systems.
                    opened = _version(os.fstat(src.fileno()))
                    if opened[2:] != _version(info)[2:] or (info.st_ino and opened != _version(info)):
                        raise _Incomplete("unstable_read")
                    while chunk := src.read(131072):
                        size += len(chunk)
                        if size > max_bytes:
                            raise _Incomplete("byte_limit")
                        h.update(chunk)
                    if opened != _version(os.fstat(src.fileno())):
                        raise _Incomplete("unstable_read")
                file_hash = h.hexdigest()
                if manifest is not None:
                    manifest[rel] = file_hash
                digest.update(_encode(["file", rel, info.st_mode, info.st_size, file_hash]))
                files += 1
        if env != environment_id():
            raise _Incomplete("unstable_environment")
        if content_hashes is not None:
            content_hashes.update(manifest)
        return Inputs(digest.hexdigest(), files, size, has_bytecode=has_bytecode)
    except _Incomplete as exc:
        reason = str(exc)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, OverflowError):
        reason = "unreadable_inputs"
    return Inputs(os.urandom(32).hex(), files, size, reason)


def literal_probe(argv: Any, root: Path | None = None) -> bool:
    """Implicit custom-command reuse is limited to literal Python output.

    An explicit cacheable=True is required for scripts that consume files,
    read the environment or invoke other tools. Only trusted, deterministic
    checks with no external state should opt in.
    """
    if not isinstance(argv, (list, tuple)) or len(argv) < 2:
        return False
    import ast
    if Path(str(argv[0])).stem.lower() not in {"python", "python3", "pythonw"}:
        return False
    rest = list(argv[1:])
    while rest and rest[0] in ("-I", "-B", "-S", "-u"):
        rest.pop(0)
    try:
        if len(rest) == 2 and rest[0] == "-c":
            code = rest[1]
        elif len(rest) == 1 and root is not None:
            path = (root / str(rest[0])).resolve()
            path.relative_to(root)
            if path.suffix != ".py" or path.stat().st_size > 4096:
                return False
            code = path.read_text(encoding="utf-8")
        else:
            return False
        if not isinstance(code, str) or len(code) > 4096:
            return False
        printed = imported_time = False
        for stmt in ast.parse(code).body:
            if isinstance(stmt, ast.Import) and all(a.name == "time" and not a.asname for a in stmt.names):
                imported_time = True
                continue
            if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
                return False
            call = stmt.value
            if call.keywords or not all(isinstance(arg, ast.Constant) for arg in call.args):
                return False
            if isinstance(call.func, ast.Name) and call.func.id == "print":
                printed = True
            elif not (imported_time and isinstance(call.func, ast.Attribute)
                      and isinstance(call.func.value, ast.Name) and call.func.value.id == "time"
                      and call.func.attr == "sleep"):
                return False
        return printed
    except (OSError, UnicodeError, ValueError, SyntaxError, RecursionError):
        return False
