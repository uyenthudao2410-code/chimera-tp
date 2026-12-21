"""Bounded, read-only source measurements. Never import code from the project."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..platform.verification_inputs import _version

MAX_FILES = 256
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
_PARSER_PACKET = 320 * 1024
_SUFFIXES = frozenset({".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".cjs"})
_JS_DECLARATIONS = re.compile(rb"\b(?:class|function|const|export|import|interface)\s+")


class ScanError(ValueError):
    """Only stable codes are sent to callers. Avoid exposing local absolute paths."""


@dataclass(frozen=True, slots=True)
class Fact:
    digest: bytes
    size: int
    newlines: int
    symbols: int
    occurrences: tuple[int, ...]


def validate_paths(items, *, empty: bool = False) -> tuple[str, ...]:
    if not isinstance(items, list) or not (int(not empty) <= len(items) <= MAX_FILES):
        raise ScanError("invalid_path_count")
    result = []
    seen = set()
    for name in items:
        if not isinstance(name, str) or not name or len(name) > 384:
            raise ScanError("invalid_path")
        name = name.replace("\\", "/")
        parts = name.split("/")
        if (len(parts) > 24 or ":" in name or "\x00" in name
                or any(p in ("", ".", "..") or p.lower() == ".git"
                       or p.endswith((" ", ".")) for p in parts)):
            raise ScanError("invalid_path")
        try:
            name.encode("utf-8")
        except UnicodeError:
            raise ScanError("invalid_path") from None
        if Path(name).suffix.lower() not in _SUFFIXES:
            raise ScanError("unsupported_source")
        key = os.path.normcase(name)
        if key in seen:
            raise ScanError("duplicate_path")
        seen.add(key)
        result.append(name)
    return tuple(result)


def validate_literals(values) -> tuple[str, ...]:
    if not isinstance(values, list) or len(values) > 8:
        raise ScanError("invalid_literals")
    for s in values:
        if (not isinstance(s, str) or not 1 <= len(s) <= 80 or "\x00" in s
                or "\n" in s or "\r" in s):
            raise ScanError("invalid_literals")
        try:
            s.encode("utf-8")
        except UnicodeError:
            raise ScanError("invalid_literals") from None
    if len(set(values)) != len(values):
        raise ScanError("duplicate_literal")
    return tuple(values)


def _regular(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ScanError("linked_input")
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise ScanError("invalid_file_type")
    if not directory and info.st_size > MAX_FILE_BYTES:
        raise ScanError("file_too_large")
    return info


def _inspect(root: Path, name: str, checked: dict[Path, os.stat_result]) -> tuple[Path, os.stat_result]:
    path = root / name
    if os.name == "nt" and any(Path(part).is_reserved() for part in name.split("/")):
        raise ScanError("invalid_path")
    # The list is always validated before use. Check all ancestors including
    # directory junctions. Recheck the directory tree on the verification pass.
    parent = root
    for part in name.split("/")[:-1]:
        parent /= part
        if parent not in checked:
            checked[parent] = _regular(parent, directory=True)
    before = _regular(path)
    if not path.is_relative_to(root):
        raise ScanError("linked_input")
    return path, before


def _read(path: Path, before: os.stat_result) -> bytes:
    if path.resolve(strict=True) != path:
        raise ScanError("linked_input")
    with path.open("rb", buffering=0) as f:
        if _version(os.fstat(f.fileno())) != _version(before):
            raise ScanError("inputs_changed")
        data = f.read(MAX_FILE_BYTES + 1)
        if len(data) != before.st_size or _version(os.fstat(f.fileno())) != _version(before):
            raise ScanError("inputs_changed")
    return data


def _finish(pending: list, facts: dict[str, Fact]) -> None:
    if not pending:
        return
    from ..platform.syntax_worker import definition_counts

    try:
        counts = definition_counts([item[-1] for item in pending])
    except (ValueError, OSError, subprocess.SubprocessError, RuntimeError):
        raise ScanError("source_parser_unavailable") from None
    for record, symbols in zip(pending, counts, strict=True):
        name, digest, size, newlines, hits, _ = record
        facts[name] = Fact(digest, size, newlines, symbols, hits)
    pending.clear()


def _hash_pass(plan: dict[str, tuple[Path, os.stat_result]]) -> dict[str, bytes]:
    """A batched content check for known, bounded, regular files only."""
    if os.name == "nt" and len(plan) >= 12:
        from .source_revisions import _hashes
        hashes = _hashes([str(path) for path, _ in plan.values()])
        if len(hashes) != len(plan):
            raise ScanError("incomplete_hashes")
        verified = {}
        for (name, (_, info)), (digest, size) in zip(plan.items(), hashes, strict=True):
            if size != info.st_size or not digest or len(digest) != 64:
                raise ScanError("inputs_changed")
            verified[name] = bytes.fromhex(digest)
        return verified
    return {name: hashlib.sha256(_read(*entry)).digest() for name, entry in plan.items()}


def _verify_plan(root, plan, directories):
    # All relative names were checked before the first read. Reuse the same
    # immutable Path objects, but check every directory and file anew.
    if root.resolve(strict=True) != root:
        raise ScanError("invalid_root")
    for directory, before in directories.items():
        current = _regular(directory, directory=True)
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
            raise ScanError("inputs_changed")
    for path, info in plan.values():
        if _version(_regular(path)) != _version(info):
            raise ScanError("inputs_changed")


def measure(root: Path, names: tuple[str, ...], literals: tuple[str, ...],
            previous: dict[str, Fact]) -> tuple[dict[str, Fact], int]:
    """Only reuse facts after reading the current content for the matching path.

    No file data survives a call. The old frame and metrics remain unmodified
    on every failure, including a write observed during a slow parser request.
    """
    terms = tuple(s.encode("utf-8") for s in literals)
    pending = []
    facts: dict[str, Fact] = {}
    packet_bytes = reused = 0
    try:
        directories = {root: _regular(root, directory=True)}
        plan = {name: _inspect(root, name, directories) for name in names}
        if sum(info.st_size for _, info in plan.values()) > MAX_TOTAL_BYTES:
            raise ScanError("manifest_too_large")
        known = {name: value for name, value in plan.items() if name in previous}
        initial = _hash_pass(known) if len(known) >= 12 and os.name == "nt" else {}
        for name, entry in plan.items():
            old = previous.get(name)
            if old is not None and initial.get(name) == old.digest:
                facts[name] = old
                reused += 1
                continue
            data = _read(*entry)
            size = len(data)
            digest = hashlib.sha256(data).digest()
            if name in initial and digest != initial[name]:
                raise ScanError("inputs_changed")
            if old is not None and digest == old.digest:
                facts[name] = old
                reused += 1
                continue
            newlines = data.count(b"\n")
            occurrences = tuple(data.count(term) for term in terms)
            if name.lower().endswith(".py"):
                if packet_bytes + size > _PARSER_PACKET:
                    _finish(pending, facts)
                    packet_bytes = 0
                packet_bytes += size
                encoded = base64.b64encode(data).decode("ascii")
                pending.append((name, digest, size, newlines, occurrences, encoded))
            else:
                count = sum(1 for _ in _JS_DECLARATIONS.finditer(data))
                facts[name] = Fact(digest, size, newlines, count, occurrences)
        _finish(pending, facts)
        _verify_plan(root, plan, directories)
        final = _hash_pass(plan)
        if any(final[name] != facts[name].digest for name in names):
            raise ScanError("inputs_changed")
        _verify_plan(root, plan, directories)
    except ScanError:
        raise
    except (OSError, ValueError, RuntimeError, OverflowError):
        raise ScanError("unreadable_input") from None
    return {name: facts[name] for name in names}, reused
