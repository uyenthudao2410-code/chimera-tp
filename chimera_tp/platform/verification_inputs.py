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
_MAX_BYTES = 128 * 1024 * 1024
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


class VerificationTree:
    """Optional per-transaction directory receipts. No source or file stat cache.

    A short-lived owner may pass this object through successive captures. Even
    a complete directory hit requires hashing every child file again. A missed
    watcher event, a preserved mtime or an untracked edit cannot certify reuse.
    """

    def __init__(self):
        self._nodes = {}
        self.scanned = self.reused = 0

    def _measure(self, directories):
        updated = {}
        reused = 0
        # Entries are sorted at enumeration. Every parent was enumerated
        # before its children so reverse insertion order is a post-order.
        for prefix in reversed(directories):
            members = tuple(
                (name, mode, size, value if value is not None else updated[prefix + name + "/"][1])
                for name, mode, size, value in directories[prefix]
            )
            cached = self._nodes.get(prefix)
            if cached is not None and cached[0] == members:
                updated[prefix] = cached
                reused += 1
            else:
                updated[prefix] = members, hashlib.sha256(_encode(members)).hexdigest()
        return updated, reused

    def _publish(self, nodes, reused):
        self._nodes = nodes
        self.scanned, self.reused = len(nodes), reused


def _content(entry, info, buffer):
    with open(entry.path, "rb", buffering=0) as src:
        # Windows DirEntry.stat omits dev/ino. Check the actual descriptor
        # across the entire read and reject partial, short or growing files.
        opened = _version(os.fstat(src.fileno()))
        expected = _version(info)
        if opened[2:] != expected[2:] or (info.st_ino and opened != expected):
            raise _Incomplete("unstable_read")
        if info.st_size <= len(buffer):
            count = src.readinto(buffer[:info.st_size + 1])
            digest = hashlib.sha256(buffer[:count])
        else:
            count = 0
            digest = hashlib.sha256()
            while length := src.readinto(buffer):
                count += length
                if count > info.st_size:
                    raise _Incomplete("unstable_read")
                digest.update(buffer[:length])
        if count != info.st_size or opened != _version(os.fstat(src.fileno())):
            raise _Incomplete("unstable_read")
    return digest.hexdigest()


def capture(
    root: Path, policy: Any, *, executables: tuple[str, ...] = (),
    disabled: str = "", max_entries: int = _MAX_FILES, max_bytes: int = _MAX_BYTES,
    generated_dirs: frozenset[str] = frozenset(),
    content_hashes: dict[str, str] | None = None,
    tree: VerificationTree | None = None,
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
            "chimera-local-verify-3", str(root), policy, env, sys.version, sorted(generated_dirs),
            sys.prefix, _tools(root, executables),
        ]))
        active = tree if tree is not None else VerificationTree()
        directories = {}
        # Enumerate before opening files. A rejected snapshot cannot authorize
        # reuse, so reading its prefix only blocks the edit that triggered it.
        # DirEntry caches the exact no-follow stat used for admission. _content
        # still checks the descriptor on both sides of every accepted read.
        admitted_bytes = 0
        stack = [(str(root), "")]
        while stack:
            dirname, prefix = stack.pop()
            members = directories[prefix] = []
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
                    members.append((child.name, info.st_mode, -1, None))
                    stack.append((child.path, rel + "/"))
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise _Incomplete("special_input")
                admitted_bytes += info.st_size
                if admitted_bytes > max_bytes:
                    raise _Incomplete("byte_limit")
                members.append(child)

        # Consume the bounded plan in place. No paths, descriptors or stats
        # survive the transaction. Preserve the original sorted Merkle order.
        buffer = memoryview(bytearray(131072))
        for prefix, members in directories.items():
            for index, child in enumerate(members):
                if isinstance(child, tuple):  # already a directory record
                    continue
                info = child.stat(follow_symlinks=False)
                file_hash = _content(child, info, buffer)
                size += info.st_size
                if manifest is not None:
                    manifest[prefix + child.name] = file_hash
                members[index] = child.name, info.st_mode, info.st_size, file_hash
                files += 1
        if size != admitted_bytes:
            raise _Incomplete("unstable_read")
        updated, reused = active._measure(directories)
        digest.update(bytes.fromhex(updated[""][1]))
        if env != environment_id():
            raise _Incomplete("unstable_environment")
        if content_hashes is not None:
            content_hashes.update(manifest)
        active._publish(updated, reused)
        return Inputs(digest.hexdigest(), files, size, has_bytecode=has_bytecode)
    except _Incomplete as exc:
        reason = str(exc)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, OverflowError):
        reason = "unreadable_inputs"
    return Inputs(os.urandom(32).hex(), files, size, reason)


def capture_declared(root: Path, paths: list[str], *, executable: str, policy: Any) -> Inputs:
    """Receipt for an explicitly complete, deterministic regular-file read set.

    This deliberately has no discovery or glob semantics. Callers whose code
    consults directories, mtimes, Git, caches or external state cannot opt in.
    Missing, partial and linked sets never authorize reuse.
    """
    from types import SimpleNamespace

    try:
        if not 1 <= len(paths) <= 256:
            raise _Incomplete("declared_count")
        root = root.resolve(strict=True)
        env = environment_id()
        tools = _tools(root, (executable,))
        digest = hashlib.sha256(_encode([
            "chimera-declared-files-v1", str(root), env, tools, sys.version, sys.prefix, policy,
        ]))
        seen, plan = set(), []
        size = 0
        for item in paths:
            if not isinstance(item, str) or not item or ":" in item or "\x00" in item:
                raise _Incomplete("invalid_input")
            rel = Path(item)
            if rel.anchor or ".." in rel.parts or not rel.parts:
                raise _Incomplete("external_input")
            path = root
            for part in rel.parts:
                path /= part
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise _Incomplete("linked_input")
            if not stat.S_ISREG(info.st_mode) or not path.resolve(strict=True).is_relative_to(root):
                raise _Incomplete("special_input")
            if path in seen:
                raise _Incomplete("duplicate_input")
            seen.add(path)
            size += info.st_size
            if size > 16 * 1024 * 1024:
                raise _Incomplete("byte_limit")
            plan.append((path, info))
        buffer = memoryview(bytearray(131072))
        for path, info in plan:
            content = _content(SimpleNamespace(path=path), info, buffer)
            digest.update(_encode([str(path.relative_to(root)), info.st_mode, info.st_size, content]))
        if any(_version(path.lstat()) != _version(info) for path, info in plan):
            raise _Incomplete("unstable_read")
        if env != environment_id() or tools != _tools(root, (executable,)):
            raise _Incomplete("unstable_environment")
        return Inputs(digest.hexdigest(), len(paths), size)
    except _Incomplete as exc:
        reason = str(exc)
    except (OSError, ValueError, RuntimeError, TypeError, OverflowError):
        reason = "unreadable_inputs"
    return Inputs(os.urandom(32).hex(), 0, 0, reason)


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
