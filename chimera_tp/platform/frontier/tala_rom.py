"""Disk-backed anchor ROM. Session names are logical keys, never filesystem paths."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import zlib
from pathlib import Path

from . import tala_delta as delta


def _name(value):
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 1024:
        raise ValueError("expected a nonempty name of at most 1024 bytes")
    return value


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("invalid SHA-256")
    return value


class AnchorROM:
    """One connection per caller. BEGIN IMMEDIATE serializes anchor and generation decisions."""

    def __init__(self, root):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(root / "tala.sqlite3", timeout=10)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA cache_size=-1024")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS objects (
                    id TEXT PRIMARY KEY, data BLOB NOT NULL
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS anchors (
                    stream TEXT NOT NULL, name TEXT NOT NULL,
                    id TEXT NOT NULL REFERENCES objects, PRIMARY KEY (stream, name)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS stages (
                    stream TEXT NOT NULL, name TEXT NOT NULL, seq INTEGER NOT NULL,
                    packet BLOB NOT NULL, UNIQUE (stream, name, seq),
                    FOREIGN KEY (stream, name) REFERENCES anchors
                );
            """)
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def _put(self, data):
        if not isinstance(data, bytes) or len(data) > delta.MAX_OBJECT:
            raise ValueError("object exceeds 4 MiB or is not bytes")
        key = delta.digest(data)
        self.db.execute("INSERT OR IGNORE INTO objects VALUES(?, ?)", (key, data))
        return key

    def get(self, key):
        row = self.db.execute("SELECT data FROM objects WHERE id=?", (_hash(key),)).fetchone()
        if not row:
            raise KeyError(key)
        if delta.digest(row[0]) != key:
            raise ValueError("ROM object failed its digest")
        return row[0]

    def pin_many(self, stream, items):
        _name(stream)
        receipts = {}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for name, raw in items:
                _name(name)
                key = self._put(raw)
                row = self.db.execute("SELECT id FROM anchors WHERE stream=? AND name=?",
                                      (stream, name)).fetchone()
                if row and row[0] != key:
                    raise ValueError("immutable anchor conflict")
                if not row:
                    self.db.execute("INSERT INTO anchors VALUES(?, ?, ?)", (stream, name, key))
                receipts[name] = key
        return receipts

    def anchor(self, stream, name):
        row = self.db.execute("SELECT id FROM anchors WHERE stream=? AND name=?",
                              (_name(stream), _name(name))).fetchone()
        if not row:
            raise KeyError((stream, name))
        return row[0]

    def append(self, stream, name, generation, content):
        base = self.get(self.anchor(stream, name))
        stage = delta.make_stage(base, content, generation)
        self.accept(stream, name, stage.packet, generation=generation,
                    expected=delta.digest(content), spill=stage.spill)
        return stage

    def accept(self, stream, name, packet, *, generation, expected, spill=None, checkpoint=False,
               bind_anchor=None):
        """A receiver may explicitly bootstrap a stream from an independently pinned checkpoint."""
        _name(stream)
        _name(name)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if bind_anchor is not None:
                base = self.get(bind_anchor)
                self.db.execute("INSERT OR IGNORE INTO anchors VALUES(?, ?, ?)",
                                (stream, name, bind_anchor))
                if self.anchor(stream, name) != bind_anchor:
                    raise ValueError("immutable anchor conflict")
            else:
                base = self.get(self.anchor(stream, name))
            if spill is not None:
                *_, referenced, body = delta.unpack(packet)
                if not referenced or self._put(spill) != body.hex():
                    raise ValueError("unexpected stage spill")
            value = delta.restore(base, packet, generation=generation, target_sha256=expected,
                                  resolve=self.get)
            key = (stream, name, generation)
            existing = self.db.execute(
                "SELECT packet FROM stages WHERE stream=? AND name=? AND seq=?", key).fetchone()
            if existing:
                if existing[0] != packet:
                    raise ValueError("generation already has a different stage")
                return value
            (last,) = self.db.execute("SELECT max(seq) FROM stages WHERE stream=? AND name=?",
                                      key[:2]).fetchone()
            if generation != (last or 0) + 1 and not (checkpoint and last is None):
                raise ValueError("out-of-order generation")
            self.db.execute("INSERT INTO stages VALUES(?, ?, ?, ?)", (*key, packet))
        return value

    def history(self, stream, name):
        return self.db.execute("SELECT seq,packet FROM stages WHERE stream=? AND name=? ORDER BY seq",
                               (_name(stream), _name(name)))

    def events(self, stream):
        return self.db.execute("SELECT name,seq,packet FROM stages WHERE stream=? ORDER BY rowid",
                               (_name(stream),))

    # crystal_exchange checks the IBLT reconciliation and snapshot root. Only immutable
    # objects cross this boundary. The caller supplies trusted digests and opens a scoped ROM.
    def inventory(self):
        return [r[0] for r in self.db.execute("SELECT id FROM objects ORDER BY id")]

    def export(self, key):
        raw = self.get(key)
        blob = zlib.compress(raw)
        return dict(work_sha256=key, output_sha256=key, bytes=len(raw), producer_wall_ns=0,
                    object_blake2s=hashlib.blake2s(blob, digest_size=16).hexdigest()), blob

    def receive(self, manifest, blob, *, expected_work, expected_output):
        from .maxwell_demon import _decode

        if not (_hash(expected_work) == expected_output == manifest["work_sha256"]
                == manifest["output_sha256"]):
            raise ValueError("unexpected ROM object identity")
        if hashlib.blake2s(blob, digest_size=16).hexdigest() != manifest["object_blake2s"]:
            raise ValueError("corrupt ROM transport")
        raw = _decode(blob, expected_work, manifest["bytes"])
        with self.db:
            cursor = self.db.execute("INSERT OR IGNORE INTO objects VALUES(?, ?)",
                                     (expected_work, raw))
            self.get(expected_work)
            return cursor.rowcount == 1
