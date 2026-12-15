"""A smaller SQLite page cache must preserve every byte across reopen."""
from __future__ import annotations

import hashlib
from contextlib import closing

from chimera_tp.platform.mnemosyne import AkashicRawStore


def cache(store):
    return store._conn.execute("PRAGMA cache_size").fetchone()[0]


def test_compact_wal_and_default_read_same_raw_data(tmp_path, monkeypatch):
    db = tmp_path / "raw.sqlite"
    monkeypatch.setenv("CHIMERA_COMPACT_INDEX_CACHE", "1")
    receipts = {}
    with closing(AkashicRawStore(db_path=db)) as store:
        assert cache(store) == -256
        assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        for i in range(24):
            payload = "\n".join(f"{i}/{n} tiếng Việt " + str(i) * 150 for n in range(90))
            receipt = store.capture_tool_output(repo="fixture", cid="test", cmd="inspect", output_text=payload)
            assert receipt["ok"] and receipt["distilled"]
            receipts[receipt["raw_ref_id"]] = payload
        assert len(receipts) == 24
    assert db.stat().st_size > 256 * 1024
    with closing(AkashicRawStore(ephemeral=True)) as store:
        assert cache(store) == -4000
    for compact, target in (("0", -4000), ("1", -256)):
        monkeypatch.setenv("CHIMERA_COMPACT_INDEX_CACHE", compact)
        with closing(AkashicRawStore(db_path=db)) as store:
            assert cache(store) == target
            assert store._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            for key, text in receipts.items():
                row = store.get_raw_slice(key)
                assert row["ok"] and row["text"] == text
                assert row["sha256"] == hashlib.sha256(text.encode()).hexdigest()[:16]
