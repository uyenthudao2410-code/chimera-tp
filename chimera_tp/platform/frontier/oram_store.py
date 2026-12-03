"""Transactional path-ORAM store with incremental SQLite state and restart recovery."""

import ctypes
import hmac
import json
import os
import secrets
import sqlite3
import struct
import threading
from contextlib import contextmanager
from pathlib import Path

from ...native import chacha20_xor
from ..agent_workspace import file_lock
from .path_oram import PathORAM, SqliteTree

_ORIG_SQLITE_READ = SqliteTree.read
_ORIG_SQLITE_WRITE = SqliteTree.write
_DPAPI_ENTROPY = b"CHIMERA-TP-ORAM-KEY-v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


if os.name == "nt":
    import ctypes.wintypes as _wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", _wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]


def _dpapi_funcs():
    if os.name != "nt":
        return None
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob_p = ctypes.POINTER(_DATA_BLOB)
    crypt32.CryptProtectData.argtypes = [
        blob_p,
        ctypes.c_wchar_p,
        blob_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        _wintypes.DWORD,
        blob_p,
    ]
    crypt32.CryptProtectData.restype = _wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        blob_p,
        ctypes.POINTER(ctypes.c_wchar_p),
        blob_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        _wintypes.DWORD,
        blob_p,
    ]
    crypt32.CryptUnprotectData.restype = _wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def _dpapi_protect(raw: bytes) -> bytes | None:
    if os.name != "nt":
        return None
    try:
        funcs = _dpapi_funcs()
        if funcs is None:
            return None
        crypt32, kernel32 = funcs
        in_buf = ctypes.create_string_buffer(raw, len(raw))
        ent_buf = ctypes.create_string_buffer(_DPAPI_ENTROPY, len(_DPAPI_ENTROPY))
        in_blob = _DATA_BLOB(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
        ent_blob = _DATA_BLOB(len(_DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DATA_BLOB()
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            ctypes.byref(ent_blob),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok:
            return None
        try:
            protected = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
        # Round-trip verify before persisting so restricted tokens fall back safely.
        if _dpapi_unprotect(protected) != raw:
            return None
        return protected
    except (AttributeError, OSError, ValueError):
        return None


def _dpapi_unprotect(blob: bytes) -> bytes:
    if os.name != "nt":
        raise ValueError("DPAPI-protected key cannot be opened on non-Windows host")
    funcs = _dpapi_funcs()
    if funcs is None:
        raise ValueError("Windows DPAPI unavailable")
    crypt32, kernel32 = funcs
    in_buf = ctypes.create_string_buffer(blob, len(blob))
    ent_buf = ctypes.create_string_buffer(_DPAPI_ENTROPY, len(_DPAPI_ENTROPY))
    in_blob = _DATA_BLOB(len(blob), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    ent_blob = _DATA_BLOB(len(_DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ValueError(f"DPAPI unprotect failed (winerr={ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _protect_key(raw_key: bytes) -> tuple[str, str]:
    protected = _dpapi_protect(raw_key)
    if protected is not None:
        return protected.hex(), "dpapi"
    return raw_key.hex(), "raw"


def _connect_wal(path: Path, *, set_wal: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    if set_wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def _tx(db: sqlite3.Connection):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _path_ids(leaves: int, leaf: int) -> list[int]:
    at = leaves + leaf
    return [at >> i for i in reversed(range(leaves.bit_length()))]


def _seal_bucket(enc: bytes, mac: bytes, idx: int, version: int, raw: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    cipher = bytes(chacha20_xor(raw, enc, nonce, 1))
    tag = hmac.digest(mac, struct.pack("!IQ", idx, version) + nonce + cipher, "sha256")
    return nonce + cipher + tag


def _open_bucket(enc: bytes, mac: bytes, idx: int, version: int, blob: bytes, expected_len: int) -> bytes:
    if len(blob) != expected_len:
        raise ValueError("invalid bucket size")
    nonce, cipher, tag = blob[:12], blob[12:-32], blob[-32:]
    expect = hmac.digest(mac, struct.pack("!IQ", idx, version) + nonce + cipher, "sha256")
    if not hmac.compare_digest(expect, tag):
        raise ValueError("bucket integrity or freshness failure")
    return bytes(chacha20_xor(cipher, enc, nonce, 1))


class DurableORAM:
    """Single writer, live client metadata and encrypted bucket tree in separate files.

    Client position map and bucket version counters are stored in normalized SQLite
    tables (WAL mode) so each access touches only O(log N) rows while keeping two-sided
    crash recovery idempotent across both initialization and path updates.

    Use as a context manager (`with DurableORAM(...) as store:`) to reuse persistent
    WAL connections across accesses without leaving OS file handles open afterward.
    """

    def __init__(self, private_dir, bucket_file=None, *, count=None, block_bytes=None, backend=None):
        if (bucket_file is None) == (backend is None):
            raise ValueError("choose one bucket file or a connected bucket backend")
        self.private = Path(private_dir)
        self.private.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.client = self.private / "oram-client.sqlite3"
        self.lock = self.private / "oram.lock"
        self.backend = SqliteTree(bucket_file) if backend is None else backend
        if bucket_file is not None and self.backend.file.resolve().parent == self.private.resolve():
            raise ValueError("choose a separate server directory for encrypted buckets")
        self._conn_lock = threading.Lock()
        self._client_conn = None
        self._tree_conn = None
        self._in_session = False
        self._key_cache = None

        with file_lock(self.lock, wait=True):
            db = _connect_wal(self.client)
            try:
                self._ensure_schema(db)
                row = db.execute("SELECT state FROM client WHERE id=1").fetchone()
                if row is None:
                    if count is None or block_bytes is None:
                        raise ValueError("initialization requires dimensions")

                    # Commit the private key and initialization intent before writing server data.
                    class PrepareTree:
                        @staticmethod
                        def initialize(buckets):
                            pass  # The generator will be recreated from the persisted client state.

                    engine = PathORAM(count, block_bytes, backend=PrepareTree())
                    key_hex, key_protection = _protect_key(engine.key)
                    state = dict(
                        format=2,
                        count=engine.n,
                        size=engine.size,
                        z=engine.z,
                        limit=engine.limit,
                        key=key_hex,
                        key_protection=key_protection,
                        stash={},
                        peak=0,
                    )
                    with _tx(db):
                        db.execute(
                            "INSERT INTO client VALUES(1,?,?)",
                            (json.dumps(state), json.dumps({"initialize": secrets.token_hex(16)})),
                        )
                        db.executemany("INSERT INTO positions VALUES(?,?)", enumerate(engine.positions))
                        db.executemany("INSERT INTO versions VALUES(?,?)", enumerate(engine._versions))
                elif count is not None:
                    raise ValueError("store already initialized")
                self._recover(db)
            finally:
                db.close()

    def __enter__(self):
        with self._conn_lock:
            self._in_session = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        with self._conn_lock:
            self._in_session = False
            if self._client_conn is not None:
                try:
                    self._client_conn.close()
                finally:
                    self._client_conn = None
            if self._tree_conn is not None:
                try:
                    self._tree_conn.close()
                finally:
                    self._tree_conn = None

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection):
        db.execute("CREATE TABLE IF NOT EXISTS client(id INTEGER PRIMARY KEY, state TEXT, pending TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS positions(block INTEGER PRIMARY KEY, leaf INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS versions(idx INTEGER PRIMARY KEY, ver INTEGER NOT NULL)")

    @contextmanager
    def _open_client_db(self):
        if self._in_session:
            if self._client_conn is None:
                self._client_conn = _connect_wal(self.client, set_wal=False)
            yield self._client_conn
            return
        db = _connect_wal(self.client, set_wal=False)
        try:
            yield db
        finally:
            db.close()

    def _can_use_fast_tree(self) -> bool:
        return (
            type(self.backend) is SqliteTree
            and SqliteTree.read is _ORIG_SQLITE_READ
            and SqliteTree.write is _ORIG_SQLITE_WRITE
            and "read" not in self.backend.__dict__
            and "write" not in self.backend.__dict__
        )

    @contextmanager
    def _open_tree_db(self):
        if not self._can_use_fast_tree():
            self._close_tree_conn()
            yield None
            return
        if self._in_session:
            if self._tree_conn is None:
                self._tree_conn = _connect_wal(self.backend.file, set_wal=True)
            yield self._tree_conn
            return
        conn = _connect_wal(self.backend.file, set_wal=False)
        try:
            yield conn
        finally:
            conn.close()

    def _close_tree_conn(self):
        if self._tree_conn is not None:
            try:
                self._tree_conn.close()
            finally:
                self._tree_conn = None

    def _backend_read(self, path: list[int], tree_conn: sqlite3.Connection | None = None) -> list[bytes]:
        if tree_conn is not None:
            placeholders = ",".join("?" * len(path))
            rows = dict(tree_conn.execute(f"SELECT id, value FROM buckets WHERE id IN ({placeholders})", path))
            if len(rows) != len(path):
                raise ValueError("incomplete encrypted path")
            return [rows[idx] for idx in path]
        return self.backend.read(path)

    def _backend_write(
        self, path: list[int], values: list[bytes], tree_conn: sqlite3.Connection | None = None
    ):
        if tree_conn is not None:
            with _tx(tree_conn):
                cursor = tree_conn.executemany("UPDATE buckets SET value=? WHERE id=?", zip(values, path))
                if cursor.rowcount != len(path):
                    raise ValueError("incomplete encrypted path")
            return
        self.backend.write(path, values)

    def _subkeys(self, state: dict) -> tuple[bytes, bytes]:
        key_hex = state["key"]
        prot = state.get("key_protection", "raw")
        cache_tag = (key_hex, prot)
        if self._key_cache is not None and self._key_cache[0] == cache_tag:
            return self._key_cache[1]
        raw_blob = bytes.fromhex(key_hex)
        if prot == "dpapi":
            master = _dpapi_unprotect(raw_blob)
        elif prot == "raw":
            master = raw_blob
        else:
            raise ValueError("unsupported ORAM key protection")
        if len(master) != 32:
            raise ValueError("invalid ORAM master key length")
        pair = (
            hmac.digest(master, b"enc/v1", "sha256"),
            hmac.digest(master, b"mac/v1", "sha256"),
        )
        self._key_cache = (cache_tag, pair)
        return pair

    @staticmethod
    def _validate_state(state: dict) -> tuple[int, int, int, int, int]:
        if state.get("format") not in (1, 2):
            raise ValueError("invalid checkpoint format")
        n, size, z, limit = state["count"], state["size"], state["z"], state["limit"]
        if (
            type(n) is not int
            or not 2 <= n <= 65536
            or type(size) is not int
            or not 1 <= size <= 4096
            or type(z) is not int
            or not 2 <= z <= 8
            or type(limit) is not int
            or not size + 4 <= limit <= 1048576
        ):
            raise ValueError("invalid checkpoint dimensions")
        leaves = 1 << (n - 1).bit_length()
        return n, size, z, limit, leaves

    def _migrate_v1(self, db: sqlite3.Connection, state: dict) -> dict:
        positions = state.pop("positions")
        versions = state.pop("versions")
        state["format"] = 2
        state.setdefault("key_protection", "raw")
        with _tx(db):
            db.executemany("INSERT OR REPLACE INTO positions VALUES(?,?)", enumerate(positions))
            db.executemany("INSERT OR REPLACE INTO versions VALUES(?,?)", enumerate(versions))
            db.execute("UPDATE client SET state=? WHERE id=1", (json.dumps(state),))
        return state

    def _recover(self, db: sqlite3.Connection, tree_conn: sqlite3.Connection | None = None) -> dict:
        state_json, pending_json = db.execute("SELECT state, pending FROM client WHERE id=1").fetchone()
        state = json.loads(state_json)
        if "positions" in state and "versions" in state:
            state = self._migrate_v1(db, state)
        if pending_json:
            record = json.loads(pending_json)
            if "initialize" in record:
                _, size, z, _, leaves = self._validate_state(state)
                enc, mac = self._subkeys(state)
                init_bucket = (b"\xff" * 4 + bytes(size)) * z
                empty = (_seal_bucket(enc, mac, i, 0, init_bucket) for i in range(1, 2 * leaves))
                self._close_tree_conn()
                self.backend.initialize_once(record["initialize"], empty)
                with _tx(db):
                    db.execute("UPDATE client SET pending=NULL WHERE id=1")
            else:
                self._backend_write(
                    record["path"], [bytes.fromhex(b) for b in record["buckets"]], tree_conn=tree_conn
                )
                new_state = record["state"]
                if "block" in record:
                    with _tx(db):
                        db.execute(
                            "UPDATE positions SET leaf=? WHERE block=?",
                            (record["new_leaf"], record["block"]),
                        )
                        db.executemany(
                            "UPDATE versions SET ver=? WHERE idx=?",
                            zip(record["versions"], record["path"]),
                        )
                        db.execute(
                            "UPDATE client SET state=?, pending=NULL WHERE id=1",
                            (json.dumps(new_state),),
                        )
                    state = new_state
                else:
                    # Legacy v1 journal replay with full checkpoint arrays.
                    positions = new_state.pop("positions")
                    versions = new_state.pop("versions")
                    new_state["format"] = 2
                    new_state.setdefault("key_protection", "raw")
                    with _tx(db):
                        db.executemany("INSERT OR REPLACE INTO positions VALUES(?,?)", enumerate(positions))
                        db.executemany("INSERT OR REPLACE INTO versions VALUES(?,?)", enumerate(versions))
                        db.execute(
                            "UPDATE client SET state=?, pending=NULL WHERE id=1",
                            (json.dumps(new_state),),
                        )
                    state = new_state
        return state

    def access(self, block, data=None):
        with (
            self._conn_lock,
            file_lock(self.lock, wait=True),
            self._open_client_db() as db,
            self._open_tree_db() as tree_conn,
        ):
            state = self._recover(db, tree_conn=tree_conn)
            n, size, z, limit, leaves = self._validate_state(state)
            if (
                type(block) is not int
                or not 0 <= block < n
                or (data is not None and (not isinstance(data, bytes) or len(data) != size))
            ):
                raise ValueError("expected one fixed-size logical block")

            enc, mac = self._subkeys(state)
            init_bucket = (b"\xff" * 4 + bytes(size)) * z
            expected_blob_len = len(init_bucket) + 44

            pos_row = db.execute("SELECT leaf FROM positions WHERE block=?", (block,)).fetchone()
            if pos_row is None:
                raise ValueError("missing block position metadata")
            old_leaf = pos_row[0]
            path = _path_ids(leaves, old_leaf)

            ver_placeholders = ",".join("?" * len(path))
            path_versions = dict(
                db.execute(f"SELECT idx, ver FROM versions WHERE idx IN ({ver_placeholders})", path)
            )
            if len(path_versions) != len(path):
                raise ValueError("missing bucket version metadata")

            buckets = self._backend_read(path, tree_conn=tree_conn)
            if len(buckets) != len(path):
                raise ValueError("incomplete path")

            working = {int(k): bytes.fromhex(v) for k, v in state["stash"].items()}
            stride = size + 4
            for i, blob in zip(path, buckets):
                raw = _open_bucket(enc, mac, i, path_versions[i], blob, expected_blob_len)
                for pos in range(0, len(raw), stride):
                    k = int.from_bytes(raw[pos : pos + 4], "big")
                    if k == 0xFFFFFFFF:
                        continue
                    if k >= n or k in working:
                        raise ValueError("duplicate or invalid block")
                    working[k] = raw[pos + 4 : pos + stride]

            old = working.get(block, bytes(size))
            working[block] = old if data is None else data

            new_leaf = secrets.randbelow(leaves)
            other_blocks = [k for k in working if k != block]
            pos_map = {}
            if other_blocks:
                blk_placeholders = ",".join("?" * len(other_blocks))
                pos_map = dict(
                    db.execute(
                        f"SELECT block, leaf FROM positions WHERE block IN ({blk_placeholders})",
                        other_blocks,
                    )
                )
                if len(pos_map) != len(other_blocks):
                    raise ValueError("missing stash block position metadata")

            slots = {i: [] for i in path}
            rev_path = list(reversed(path))
            for k, value in tuple(working.items()):
                leaf = new_leaf if k == block else pos_map[k]
                for i, ancestor in zip(rev_path, reversed(_path_ids(leaves, leaf))):
                    if ancestor == i and len(slots[i]) < z:
                        slots[i].append(k.to_bytes(4, "big") + value)
                        del working[k]
                        break
            if len(working) * stride > limit:
                raise BufferError("stash capacity reached")

            new_versions = [path_versions[i] + 1 for i in path]
            new_buckets = []
            for i, ver in zip(path, new_versions):
                occupied = b"".join(slots[i])
                new_buckets.append(_seal_bucket(enc, mac, i, ver, occupied + init_bucket[len(occupied) :]))

            new_state = dict(
                state,
                format=2,
                stash={str(k): v.hex() for k, v in working.items()},
                peak=max(state.get("peak", 0), len(working)),
            )
            pending = dict(
                block=block,
                new_leaf=new_leaf,
                path=path,
                versions=new_versions,
                buckets=[b.hex() for b in new_buckets],
                state=new_state,
            )

            # Stage intent before server commit so crashes on either side replay idempotently.
            with _tx(db):
                db.execute("UPDATE client SET pending=? WHERE id=1", (json.dumps(pending),))
            self._backend_write(path, new_buckets, tree_conn=tree_conn)
            with _tx(db):
                db.execute("UPDATE positions SET leaf=? WHERE block=?", (new_leaf, block))
                db.executemany("UPDATE versions SET ver=? WHERE idx=?", zip(new_versions, path))
                db.execute("UPDATE client SET state=?, pending=NULL WHERE id=1", (json.dumps(new_state),))

            return old, dict(
                path=path,
                transferred_bytes=2 * sum(map(len, new_buckets)),
                stash_payload_bytes=len(working) * stride,
                path_stash_heap_bytes=None,
            )
