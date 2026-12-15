"""An ephemeral receipt for one successful, identical VSA import.

Only the source digest, row numbers, storage digest and encoder identity survive
the transaction. No template, secret, vector or user identifier is cached.
A change to any stored field (including timestamps) takes the ordinary path.
"""
from __future__ import annotations

import hashlib
import json

_COLUMNS = "rowid, item_id, domain, text, payload_json, vsa_blob, reward, updated_at"


def _ordinary_table(conn):
    # Preserve trigger side effects, even on an unchanged UPSERT.
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vsa_items' COLLATE NOCASE "
        "AND NOT EXISTS (SELECT 1 FROM sqlite_master WHERE type='trigger' "
        "AND tbl_name='vsa_items' COLLATE NOCASE) "
        "AND NOT EXISTS (SELECT 1 FROM sqlite_temp_master WHERE type IN ('trigger','table','view') "
        "AND tbl_name='vsa_items' COLLATE NOCASE)"
    ).fetchone() is not None


def _fingerprint(conn, values, records=None):
    """Issue by unique item_id, verify by immutable receipt row numbers."""
    key = "item_id" if records is not None else "rowid"
    params = ",".join("?" for _ in values)
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM vsa_items WHERE {key} IN ({params}) ORDER BY rowid",
        tuple(values),
    )
    ids = []
    digest = hashlib.sha256()
    try:
        for rowid, iid, domain, text, payload, vector, reward, stamp in rows:
            if (type(vector) is not bytes or type(reward) is not float
                    or not all(type(v) is str for v in (iid, domain, text, payload, stamp))):
                return None
            if records is not None:
                # Bind the receipt to what we meant to persist. Do not bless
                # writes silently ignored or transformed by storage.
                row = records.get(iid)
                if (row is None or domain != row["domain"] or text != row["text"]
                        or vector != row["vec"] or reward != row["reward"]
                        or payload != json.dumps(row["payload"], ensure_ascii=False)):
                    return None
            ids.append(rowid)
            for field in (iid.encode(), domain.encode(), text.encode(), payload.encode(),
                          vector, reward.hex().encode(), stamp.encode()):
                digest.update(len(field).to_bytes(8, "big"))
                digest.update(field)
    finally:
        rows.close()
    if len(ids) != len(values):
        return None
    return tuple(ids), digest.digest()


class ImportReceipt:
    __slots__ = ("source", "state", "policy")

    def __init__(self, source, state, policy):
        self.source = source
        self.state = state
        self.policy = policy

    @classmethod
    def issue(cls, conn, records, source, policy):
        """Call under the batch's write transaction. Publish only after commit."""
        if not 1 <= len(records) <= 300 or not _ordinary_table(conn):
            return None
        by_id = {row["item_id"]: row for row in records}
        if len(by_id) != len(records):
            # Repeated IDs may legitimately toggle values on every import.
            return None
        state = _fingerprint(conn, by_id, by_id)
        if state is None:
            return None
        return cls(source, state, policy)

    def matches(self, conn, source, policy):
        """The caller reads total_items in the very same SQLite snapshot."""
        return (self.source == source and self.policy == policy and _ordinary_table(conn)
                and _fingerprint(conn, self.state[0]) == self.state)

    @property
    def size(self):
        return len(self.state[0])
