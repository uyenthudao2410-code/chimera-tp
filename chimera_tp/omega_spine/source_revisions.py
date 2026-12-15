"""Content proofs for X-Ray snapshots and bounded, deterministic MCP batches.

A link created, edited and removed outside the repository does not trigger
a directory notification inside it. Verify file bytes, including on hot hits.
No volume privileges, watcher handles or resident worker threads are needed.
"""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

_MAX_PATHS = 512
_MAX_BYTES = 8 * 1024 * 1024
_MAX_FILE = 2 * 1024 * 1024
_HASH_BATCH = 1024


def _stream_digest(path: str, buffer: bytearray) -> tuple[str, int]:
    """Count bytes read. A short read is not EOF until readinto returns zero."""
    digest = hashlib.sha256()
    view = memoryview(buffer)
    size = 0
    try:
        with open(path, "rb", buffering=0) as stream:
            while True:
                count = stream.readinto(buffer)
                if count is None:
                    return "", -1
                if not count:
                    break
                digest.update(view[:count])
                size += count
        return digest.hexdigest(), size
    except OSError:
        return "", -1


def _hashes(paths: list[str]):
    # The native batch uses up to four threads. On the one-CPU Linux guest
    # OpenSSL plus one reusable 64 KiB buffer is faster and uses less CPU.
    if os.name == "nt":
        from .native_xray import _get_xray_lib, sha256_batch

        if _get_xray_lib() is not None:
            try:
                result = sha256_batch(paths)
                if len(result) == len(paths):
                    return result
            except (OSError, UnicodeError, ValueError):
                pass
    scratch = bytearray(64 * 1024)
    return [_stream_digest(path, scratch) for path in paths]


def _versions(entries: dict[str, tuple[int, int, int]]):
    # The native helper partitions consecutive file names into at most four
    # chunks. Stripe heavy files across these chunks instead of giving the
    # largest source directory to one thread. Keep the original traversal
    # order when ranking equally good symbol candidates.
    paths = list(entries)
    if os.name == "nt" and len(paths) >= 64:
        ranked = sorted(paths, key=lambda path: entries[path][1], reverse=True)
        paths = [path for lane in range(4) for path in ranked[lane::4]]
    hashes = dict(zip(paths, _hashes(paths), strict=True))
    for path, metadata in entries.items():
        digest, size = hashes[path]
        if size != metadata[1] or not digest:
            digest, size = _stream_digest(path, bytearray(64 * 1024))
        if size >= 0 and digest:
            yield path, (metadata[0], size, metadata[2], bytes.fromhex(digest))


def versions(root: Path, enumerate_entries):
    """Keep only a bounded batch of names live. Never retain file contents."""
    entries = {}
    for item in enumerate_entries(root):
        try:
            st = item.stat(follow_symlinks=False)
        except OSError:
            continue
        entries[item.path] = (st.st_mtime_ns, st.st_size, st.st_ctime_ns)
        if len(entries) >= _HASH_BATCH:
            yield from _versions(entries)
            entries.clear()
    if entries:
        yield from _versions(entries)


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _dynamic(value):
    if isinstance(value, str):
        return value.lstrip().startswith("$")
    if isinstance(value, list):
        return any(_dynamic(item) for item in value)
    if isinstance(value, dict):
        return any(key == "from" or _dynamic(item) for key, item in value.items())
    return False


class _Inputs:
    """Bound the cost of proving a hit. Unproved requests execute directly."""

    def __init__(self):
        self.names = set()
        self.sizes = {}
        self.walked = set()
        self.remaining = _MAX_BYTES
        self.entries = _MAX_PATHS

    def add(self, path, info, contents):
        if not stat.S_ISREG(info.st_mode) or _linked(info):
            raise ValueError("non-regular input")
        name = str(path)
        self.names.add(name)
        if len(self.names) > _MAX_PATHS:
            raise ValueError("too many paths")
        if contents and name not in self.sizes:
            self.remaining -= info.st_size
            if self.remaining < 0 or info.st_size > _MAX_FILE:
                raise ValueError("large input")
            self.sizes[name] = info.st_size

    def directory(self, path, contents, skip):
        todo = [str(path)]
        while todo:
            base = todo.pop()
            if (base, contents) in self.walked or (base, True) in self.walked:
                continue
            self.walked.add((base, contents))
            with os.scandir(base) as items:
                for item in items:
                    self.entries -= 1
                    if self.entries < 0:
                        raise ValueError("large directory")
                    info = item.stat(follow_symlinks=False)
                    if _linked(info):
                        raise ValueError("indirect input")
                    if stat.S_ISDIR(info.st_mode):
                        if item.name not in skip:
                            todo.append(item.path)
                    else:
                        self.add(item.path, info, contents)

    def fingerprint(self, source):
        key = hashlib.sha256()
        key.update(source.encode("ascii"))
        for name in sorted(self.names):
            key.update(b"\0" + os.fsencode(name))
        paths = sorted(self.sizes)
        if paths:
            for path, (digest, size) in zip(paths, _hashes(paths), strict=True):
                if not digest or size != self.sizes[path]:
                    return None
                key.update(b"\0" + os.fsencode(path) + b"\0" + bytes.fromhex(digest))
        return key.hexdigest()


def batch_key(repo: Path, ops: list, confine, skip, source: str) -> str | None:
    """Certify every static input. Dynamic pipes and live probes have no TTL."""
    inputs = _Inputs()
    # A mixed batch frequently references one file in several probes. Share
    # resolution only within this pass; the post-read proof starts from scratch.
    seen = set()
    try:
        for op in ops:
            if not isinstance(op, dict) or _dynamic(op) or op.get("allow_snapshot"):
                return None
            kind = str(op.get("op") or "").strip().lower()
            if kind == "surgical_bundle" and source:
                continue
            if kind == "git_status" and len(ops) > 1:
                # Always refreshed separately on a mixed hit.
                continue
            if kind not in {"outline", "file_slice", "file_hash", "sha256", "list_files", "regex_search"}:
                return None
            paths = [op.get("path") or "."]
            if kind in {"file_hash", "sha256"} and op.get("paths"):
                if not isinstance(op["paths"], list):
                    return None
                paths = op["paths"][:64]
            for raw in paths:
                name = str(raw)
                if (name, kind) in seen or (name, "file") in seen:
                    continue
                try:
                    target, _ = confine(repo, name)
                except ValueError:
                    # The executor emits a deterministic path error. Its
                    # interpretation is checked again before every reuse.
                    inputs.names.add("!rejected:" + str(raw))
                    continue
                info = target.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) and kind in {"list_files", "regex_search"}:
                    inputs.directory(target, kind == "regex_search", skip)
                    seen.add((name, kind))
                else:
                    inputs.add(target, info, True)
                    seen.add((name, "file"))
        return inputs.fingerprint(source)
    except (OSError, ValueError, RuntimeError):
        return None
