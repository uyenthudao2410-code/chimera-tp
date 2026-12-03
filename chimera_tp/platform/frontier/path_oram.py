"""Client-side Path ORAM with fixed-size authenticated buckets and atomic path replacement."""

from __future__ import annotations

import hmac
import secrets
import sqlite3
import struct
import threading
from contextlib import closing
from pathlib import Path

from ...native import chacha20_xor


class MemoryTree:
    """Untrusted backend interface: initialize once, read a path, atomically replace a path."""

    def initialize(self, buckets):
        if hasattr(self, "buckets"):
            raise ValueError("tree already exists")
        self.buckets = dict(enumerate(buckets, 1))

    def read(self, path):
        return [self.buckets[i] for i in path]

    def write(self, path, values):
        self.buckets.update(zip(path, values))


class SqliteTree:
    def __init__(self, path):
        self.file = Path(path)

    def initialize(self, buckets):
        self.initialize_once(None, buckets)

    def initialize_once(self, tree_id, buckets):
        """Publish an entire tree atomically. An interrupted client's retry is idempotent."""
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='buckets'").fetchone():
                has_id = db.execute("SELECT 1 FROM sqlite_master WHERE name='oram_identity'").fetchone()
                if (
                    tree_id
                    and has_id
                    and db.execute("SELECT tree_id FROM oram_identity").fetchone() == (tree_id,)
                ):
                    return
                raise ValueError("encrypted tree already exists")
            db.execute("CREATE TABLE buckets (id INTEGER PRIMARY KEY, value BLOB NOT NULL)")
            db.execute("CREATE TABLE oram_identity (tree_id TEXT)")
            db.execute("INSERT INTO oram_identity VALUES (?)", (tree_id,))
            db.executemany("INSERT INTO buckets VALUES (?,?)", enumerate(buckets, 1))

    def read(self, path):
        with closing(sqlite3.connect(self.file)) as db:
            data = []
            for idx in path:
                row = db.execute("SELECT value FROM buckets WHERE id=?", (idx,)).fetchone()
                if row is None:
                    raise ValueError("incomplete encrypted path")
                data.append(row[0])
            return data

    def write(self, path, values):
        with closing(sqlite3.connect(self.file)) as db, db:
            cursor = db.executemany("UPDATE buckets SET value=? WHERE id=?", zip(values, path))
            if cursor.rowcount != len(path):
                raise ValueError("incomplete encrypted path")


class PathORAM:
    """Single trusted client, public access count, external access schedule and block size."""

    def __init__(self, count, block_bytes, *, backend=None, bucket_size=4, stash_bytes=65536):
        if type(count) is not int or not 2 <= count <= 65536 or not 1 <= block_bytes <= 4096:
            raise ValueError("invalid ORAM dimensions")
        if not 2 <= bucket_size <= 8 or not block_bytes + 4 <= stash_bytes <= 1048576:
            raise ValueError("invalid bucket or stash limit")
        self.n, self.size, self.z, self.limit = count, block_bytes, bucket_size, stash_bytes
        self.leaves = 1 << (count - 1).bit_length()
        tree_bytes = (2 * self.leaves - 1) * (bucket_size * (block_bytes + 4) + 44)
        if tree_bytes > 64 * 1024 * 1024:
            raise ValueError("tree exceeds bounded allocation")
        self.backend = MemoryTree() if backend is None else backend
        self.key = secrets.token_bytes(32)
        self.enc = hmac.digest(self.key, b"enc/v1", "sha256")
        self.mac = hmac.digest(self.key, b"mac/v1", "sha256")
        self.positions = [secrets.randbelow(self.leaves) for _ in range(count)]
        self.stash = {}
        self._lock = threading.Lock()
        self._versions = [0] * (2 * self.leaves)
        self._init_bucket = bytes((b"\xff" * 4 + bytes(self.size)) * self.z)
        self.backend.initialize(self.empty_buckets())
        self.peak_stash_blocks = 0

    def empty_buckets(self):
        return (self._seal(i, 0, self._init_bucket) for i in range(1, 2 * self.leaves))

    def _seal(self, idx, version, raw):
        # Random per-bucket nonce, encrypt-then-MAC under independent keys.
        nonce = secrets.token_bytes(12)
        cipher = bytes(chacha20_xor(raw, self.enc, nonce, 1))
        tag = hmac.digest(self.mac, struct.pack("!IQ", idx, version) + nonce + cipher, "sha256")
        return nonce + cipher + tag

    def _open(self, idx, blob):
        if len(blob) != len(self._init_bucket) + 44:
            raise ValueError("invalid bucket size")
        nonce, cipher, tag = blob[:12], blob[12:-32], blob[-32:]
        expect = hmac.digest(
            self.mac, struct.pack("!IQ", idx, self._versions[idx]) + nonce + cipher, "sha256"
        )
        if not hmac.compare_digest(expect, tag):
            raise ValueError("bucket integrity or freshness failure")
        return bytes(chacha20_xor(cipher, self.enc, nonce, 1))

    def _path(self, leaf):
        at = self.leaves + leaf
        return [at >> i for i in reversed(range(self.leaves.bit_length()))]

    def access(self, block, data=None, *, measure_stash=False):
        if (
            type(block) is not int
            or not 0 <= block < self.n
            or (data is not None and (not isinstance(data, bytes) or len(data) != self.size))
        ):
            raise ValueError("expected one fixed-size logical block")
        with self._lock:
            path = self._path(self.positions[block])
            buckets = self.backend.read(path)
            if len(buckets) != len(path):
                raise ValueError("incomplete path")
            working = self.stash.copy()
            for i, blob in zip(path, buckets):
                raw = self._open(i, blob)
                for pos in range(0, len(raw), self.size + 4):
                    k = int.from_bytes(raw[pos : pos + 4], "big")
                    if k == 0xFFFFFFFF:
                        continue
                    if k >= self.n or k in working:
                        raise ValueError("duplicate or invalid block")
                    working[k] = raw[pos + 4 : pos + 4 + self.size]
            old = working.get(block, bytes(self.size))
            working[block] = old if data is None else data
            transient_bytes = None
            if measure_stash:
                import sys

                # Include the temporary path union, Python dictionary, keys and bytes objects.
                transient_bytes = sys.getsizeof(working) + sum(
                    sys.getsizeof(k) + sys.getsizeof(value) for k, value in working.items()
                )
            new_leaf = secrets.randbelow(self.leaves)
            slots = {i: [] for i in path}
            for k, value in tuple(working.items()):
                leaf = new_leaf if k == block else self.positions[k]
                for i, ancestor in zip(reversed(path), reversed(self._path(leaf))):
                    if ancestor == i and len(slots[i]) < self.z:
                        slots[i].append(k.to_bytes(4, "big") + value)
                        del working[k]
                        break
            if len(working) * (4 + self.size) > self.limit:
                raise BufferError("stash capacity reached")
            new = []
            for i in path:
                occupied = b"".join(slots[i])
                new.append(
                    self._seal(i, self._versions[i] + 1, occupied + self._init_bucket[len(occupied) :])
                )
            self.backend.write(path, new)
            for i in path:
                self._versions[i] += 1
            self.positions[block] = new_leaf
            self.stash = working
            self.peak_stash_blocks = max(self.peak_stash_blocks, len(working))
            return old, dict(
                path=path,
                transferred_bytes=2 * sum(map(len, new)),
                stash_payload_bytes=len(working) * (4 + self.size),
                path_stash_heap_bytes=transient_bytes,
            )

    def checkpoint(self):
        """Export trusted client state. Owner must keep this snapshot private and current."""
        with self._lock:
            return dict(
                format=1,
                count=self.n,
                size=self.size,
                z=self.z,
                limit=self.limit,
                key=self.key.hex(),
                positions=list(self.positions),
                versions=list(self._versions),
                stash={str(k): v.hex() for k, v in self.stash.items()},
                peak=self.peak_stash_blocks,
            )

    @classmethod
    def resume(cls, backend, checkpoint):
        c = checkpoint
        if c["format"] != 1 or not 2 <= c["count"] <= 65536 or not 1 <= c["size"] <= 4096:
            raise ValueError("invalid checkpoint dimensions")
        self = cls.__new__(cls)
        self.n, self.size, self.z, self.limit = c["count"], c["size"], c["z"], c["limit"]
        self.leaves = 1 << (self.n - 1).bit_length()
        self.positions, self._versions = list(c["positions"]), list(c["versions"])
        if (
            len(self.positions) != self.n
            or len(self._versions) != 2 * self.leaves
            or not 2 <= self.z <= 8
            or not self.size + 4 <= self.limit <= 1048576
            or any(type(k) is not int or not 0 <= k < self.leaves for k in self.positions)
            or any(type(v) is not int or not 0 <= v < 1 << 64 for v in self._versions)
        ):
            raise ValueError("invalid checkpoint metadata")
        self.key = bytes.fromhex(c["key"])
        self.stash = {int(k): bytes.fromhex(v) for k, v in c["stash"].items()}
        if (
            len(self.key) != 32
            or len(self.stash) * (4 + self.size) > self.limit
            or any(not 0 <= k < self.n or len(v) != self.size for k, v in self.stash.items())
        ):
            raise ValueError("invalid private checkpoint")
        self.enc = hmac.digest(self.key, b"enc/v1", "sha256")
        self.mac = hmac.digest(self.key, b"mac/v1", "sha256")
        self._init_bucket = (b"\xff" * 4 + bytes(self.size)) * self.z
        self.backend, self._lock, self.peak_stash_blocks = backend, threading.Lock(), c["peak"]
        return self
