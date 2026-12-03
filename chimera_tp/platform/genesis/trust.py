"""Local authority, signed grants and recipient-bound encrypted peer messages."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import Rejected, canonical, decode, encode, fields, hex_id, integer, label

MAX_WIRE = 4 * 1024 * 1024


def endpoint(value: str) -> str:
    if not isinstance(value, str) or len(value) > 512:
        raise Rejected("invalid_peer_endpoint")
    u = urlsplit(value)
    if (u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password
            or u.query or u.fragment or u.path not in {"", "/"}):
        raise Rejected("expected_http_origin")
    try:
        _ = u.port
    except ValueError as exc:
        raise Rejected("invalid_peer_port") from exc
    return value.rstrip("/")


class Authority:
    def __init__(self, root: Path):
        try:
            from .sodium import Identity
        except ImportError as exc:
            raise Rejected("install_chimera_tp_genesis_extra", 503) from exc
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = root / "authority.sqlite3"
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5)
        with self.db:
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS pins (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS objects (
                    scope TEXT, digest TEXT, size INTEGER, PRIMARY KEY(scope, digest));
                CREATE TABLE IF NOT EXISTS replay (
                    author TEXT, nonce TEXT, until_s REAL, PRIMARY KEY(author, nonce));
            """)
            row = self.db.execute("SELECT v FROM state WHERE k='identity'").fetchone()
            seed = row[0] if row else os.urandom(32)
            if row is None:
                self.db.execute("INSERT INTO state VALUES ('identity', ?)", (seed,))
        self.key = Identity(seed)
        self.id = self.key.public.hex()
        self.pins = {k: json.loads(v) for k, v in self.db.execute("SELECT k,v FROM pins")}
        self._recent = {}
        self._recent_count = 0
        self._awaiting = {}
        self._boxes = {}

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT v FROM state WHERE k=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, canonical(value)))

    def set_many(self, values):
        with self.lock, self.db:
            self.db.executemany("INSERT OR REPLACE INTO state VALUES (?,?)",
                                [(k, canonical(v)) for k, v in values.items()])

    def enroll(self, key: str, url: str | None = None, ring: int = 1, project="", memory_mib=8, fuel=2000000):
        key = hex_id(key)
        if key == self.id:
            raise Rejected("cannot_enroll_self")
        integer(ring, 1, 3, "ring")
        if ring == 2:
            label(project)
            if project == "personal":
                raise Rejected("team_requires_separate_project")
        elif project:
            raise Rejected("unexpected_project")
        origin = None if ring == 3 and url is None else endpoint(url)
        pin = {"key": key, "url": origin, "ring": ring, "project": project,
               "memory_mib": integer(memory_mib, 1, 32, "memory_mib"),
               "fuel": integer(fuel, 1000, 10000000, "fuel")}
        with self.lock, self.db:
            if key not in self.pins and len(self.pins) >= 99:
                raise Rejected("mesh_capacity", 409)
            self.db.execute("INSERT OR REPLACE INTO pins VALUES (?,?)", (key, canonical(pin)))
            self.pins[key] = pin
        return dict(pin)

    def pin(self, key):
        with self.lock:
            pin = self.pins.get(hex_id(key))
            if not pin:
                raise Rejected("untrusted_identity", 403)
            return dict(pin)

    def peers(self):
        with self.lock:
            return list(self.pins.values())

    def revoke(self, key):
        with self.lock, self.db:
            self.db.execute("DELETE FROM pins WHERE k=?", (hex_id(key),))
            self.pins.pop(key, None)
            self._boxes.pop(key, None)
            self._awaiting = {n: v for n, v in self._awaiting.items() if v[0] != key}

    def own(self, scope, dg, size):
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO objects VALUES (?,?,?)", (scope, hex_id(dg), size))

    def owns(self, scope, dg):
        with self.lock:
            return self.db.execute("SELECT 1 FROM objects WHERE scope=? AND digest=?",
                                   (scope, hex_id(dg))).fetchone() is not None

    def usage(self, scope):
        with self.lock:
            return self.db.execute("SELECT count(*), coalesce(sum(size),0) FROM objects WHERE scope=?",
                                   (scope,)).fetchone()

    def sign(self, kind, body):
        record = {"v": 1, "kind": kind, "author": self.id, "body": body}
        return {**record, "sig": self.key.signature(canonical(record)).hex()}

    @staticmethod
    def verify(record, kind, author):
        from .sodium import verify

        fields(record, ("v", "kind", "author", "body", "sig"))
        if record["author"] != author or record["v"] != 1 or record["kind"] != kind:
            raise Rejected("signed_context_mismatch", 403)
        try:
            signature = bytes.fromhex(record["sig"])
            msg = {k: v for k, v in record.items() if k != "sig"}
            verify(bytes.fromhex(hex_id(author)), canonical(msg), signature)
        except (ValueError, TypeError) as exc:
            raise Rejected("bad_signature", 403) from exc
        return record["body"]

    def grant(self, pin):
        return self.sign("project-grant", {"subject": pin["key"], "project": pin["project"],
                         "memory_mib": pin["memory_mib"], "fuel": pin["fuel"],
                         "expires": int(time.time()) + 120})

    def check_grant(self, pin, project, token):
        if pin["ring"] == 1:
            return
        if pin["ring"] != 2 or project != pin["project"]:
            raise Rejected("project_denied", 403)
        g = self.verify(token, "project-grant", self.id)
        if (g["expires"] < time.time() or g["subject"] != pin["key"] or
                any(g[k] != pin[k] for k in ("project", "memory_mib", "fuel"))):
            raise Rejected("grant_revoked_or_expired", 403)

    def _box(self, peer):
        with self.lock:
            box = self._boxes.get(peer)
            if box is None:
                try:
                    box = self.key.box(bytes.fromhex(peer))
                except ValueError as exc:
                    raise Rejected("invalid_peer_encryption_key", 403) from exc
                if peer in self.pins:
                    self._boxes[peer] = box
            return box

    def seal(self, peer, action, body, reply_to=""):
        nonce = os.urandom(16).hex()
        msg = self.sign("peer-rpc", {"to": peer, "action": action, "body": body, "nonce": nonce,
                                    "ts": int(time.time()), "reply_to": reply_to})
        wire = {"sender": self.id, "box": encode(self._box(peer).encrypt(canonical(msg)))}
        if not reply_to:
            with self.lock:
                now = time.monotonic()
                # Challenges enter in deadline order. Completed calls remove theirs immediately.
                while self._awaiting:
                    oldest = next(iter(self._awaiting))
                    if self._awaiting[oldest][1] >= now:
                        break
                    del self._awaiting[oldest]
                if len(self._awaiting) >= 8192:
                    raise Rejected("peer_rate_limit", 429)
                self._awaiting[nonce] = (peer, now + 60)
        return wire, nonce

    def unseal(self, wire, *, expected_peer=None, reply_to=""):
        fields(wire, ("sender", "box"))
        pin = self.pin(wire["sender"])
        if pin["ring"] == 3 or (expected_peer and pin["key"] != expected_peer):
            raise Rejected("peer_not_authorized_for_rpc", 403)
        try:
            record = json.loads(self._box(pin["key"]).decrypt(decode(wire["box"], MAX_WIRE)))
        except ValueError as exc:
            raise Rejected("invalid_encrypted_message", 403) from exc
        msg = self.verify(record, "peer-rpc", pin["key"])
        fields(msg, ("to", "reply_to", "ts", "nonce", "action", "body"))
        now = time.time()
        if (msg["to"] != self.id or msg["reply_to"] != reply_to or type(msg["ts"]) is not int or
                abs(now - msg["ts"]) > 30 or not isinstance(msg["nonce"], str) or len(msg["nonce"]) != 32):
            raise Rejected("stale_or_misdirected_message", 403)
        try:
            key = bytes.fromhex(pin["key"] + msg["nonce"])
        except ValueError as exc:
            raise Rejected("invalid_peer_nonce", 403) from exc
        with self.lock:
            if self.pins.get(pin["key"]) != pin:
                raise Rejected("peer_authorization_changed", 403)
            if reply_to:
                pending = self._awaiting.get(reply_to)
                if not pending or pending[0] != pin["key"] or pending[1] < time.monotonic():
                    raise Rejected("replayed_or_unsolicited_reply", 409)
                del self._awaiting[reply_to]
                return pin, msg

            # Group signed requests by their exact expiry second. Only unexpired nonces take space.
            for expiry in tuple(self._recent):
                if expiry < now:
                    self._recent_count -= len(self._recent.pop(expiry))
            if any(key in bucket for bucket in self._recent.values()):
                raise Rejected("replayed_message", 409)
            if self._recent_count >= 8192:
                raise Rejected("peer_rate_limit", 429)
            if msg["action"] != "heartbeat":
                with self.db:
                    self.db.execute("DELETE FROM replay WHERE until_s < ?", (now,))
                    try:
                        self.db.execute("INSERT INTO replay VALUES (?,?,?)", (pin["key"], msg["nonce"], now + 65))
                    except sqlite3.IntegrityError as exc:
                        raise Rejected("replayed_message", 409) from exc
            self._recent.setdefault(msg["ts"] + 30, set()).add(key)
            self._recent_count += 1
        return pin, msg

    def close(self):
        with self.lock:
            self.db.close()
