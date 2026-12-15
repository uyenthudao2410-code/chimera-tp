"""Content, policy and transaction boundaries for repeated loopback exports."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
import sqlite3
from types import SimpleNamespace

import pytest

from chimera_tp import vsa_memory_service as vsa


def item(name="alpha", text="a query for user@example.com", **kw):
    return dict(item_id=name, domain="test", text=text, **kw)


@pytest.fixture
def store(tmp_path):
    with closing(vsa.SharedVsaMemoryService(tmp_path / "test.db")) as instance:
        yield instance


@pytest.fixture
def export(monkeypatch):
    data = [item(payload={"mail": "user@example.com"}), item("beta", "different")]

    def serve(url, timeout):
        assert url.startswith("http://127.0.0.1:12504/api/thought-briefs/export?limit=")
        return io.BytesIO(json.dumps({"items": data}).encode())

    monkeypatch.setattr(vsa.urllib.request, "urlopen", serve)
    return data


def test_replay_reads_rows_and_recounts_without_reencoding_or_writing(store, export, monkeypatch):
    original = vsa.encode_text_10k
    calls = []

    def encode(text):
        calls.append(text)
        return original(text)

    monkeypatch.setattr(vsa, "encode_text_10k", encode)
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 2
    receipt = store._last_import
    assert receipt.size == 2 and len(receipt.source) == 32
    assert len(receipt.state[1]) == 32 and all(type(n) is int for n in receipt.state[0])
    assert "user@example.com" not in str([calls, store._get("alpha")])
    store.store_batch([item("other")])
    before = store._conn.total_changes
    calls.clear()
    result = store.ingest_tquota_thought_briefs()
    assert result["total_items"] == 3
    assert result["stored_count"] == result["fetched"] == 2 and result["changed_count"] == 0
    assert not calls and store._conn.total_changes == before
    assert store._last_import is receipt


@pytest.mark.parametrize(("field", "other"), [
    ("domain", "zest"),
    ("text", "same timestamp"),
    ("reward", -1.25),
    ("vsa_blob", bytes(vsa.VSA_BYTES)),
    ("payload_json", '{"extra": 1}'),
    ("item_id", "delta"),
    ("updated_at", "other"),
    ("rowid", 91),
    ("delete", None),
])
def test_external_change_to_any_persisted_field_invalidates_proof(store, export, field, other):
    store.ingest_tquota_thought_briefs()
    receipt = store._last_import
    saved = store._get("alpha")
    with closing(sqlite3.connect(store.db_path)) as db, db:
        if field == "delete":
            db.execute("DELETE FROM vsa_items WHERE item_id='alpha'")
        else:
            db.execute(f"UPDATE vsa_items SET {field}=? WHERE item_id='alpha'", (other,))
    result = store.ingest_tquota_thought_briefs()
    assert store._last_import is not receipt
    assert result["changed_count"] == (0 if field in {"rowid", "updated_at"} else 1)
    current = store._get("alpha")
    for key in ("domain", "text", "reward", "vec", "payload"):
        assert current[key] == saved[key]


def test_reapply_redaction_and_projector_even_when_source_is_identical(store, export, monkeypatch):
    store.ingest_tquota_thought_briefs()
    monkeypatch.setattr(vsa.EgressDlpGuard, "redact_text", staticmethod(lambda text: "updated policy"))
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 2
    assert store._get("alpha")["text"] == "updated policy"
    monkeypatch.setattr(vsa, "_token_hypervector", lambda token: bytes(vsa.VSA_BYTES))
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 2
    assert store._get("alpha")["vec"] == bytes(vsa.VSA_BYTES)


def test_unchanged_bytes_respect_new_midbrain_feedback(store, export):
    store.ingest_tquota_thought_briefs()
    flag = {"ema_impact": 1, "immune_pinned": True}
    store.store_batch([item(payload={"_midbrain": flag})])
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 1
    assert store._get("alpha")["payload"]["_midbrain"] == flag
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 0


def test_supplied_vector_same_length_and_changed_origin_require_real_comparison(store, export):
    export[0]["vsa_hex"] = "11" * vsa.VSA_BYTES
    store.ingest_tquota_thought_briefs()
    export[0]["vsa_hex"] = "12" * vsa.VSA_BYTES
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 1
    assert store._get("alpha")["vec"] == bytes([18]) * vsa.VSA_BYTES


def test_duplicate_ids_and_partial_import_never_issue_receipts(store, export):
    export[:] = [item("a", "one"), item("a", "two")]
    for _ in range(2):
        assert store.ingest_tquota_thought_briefs()["changed_count"] == 2
        assert store._last_import is None
    export[:] = [item("a", "one"), None, {}]
    result = store.ingest_tquota_thought_briefs()
    assert result["fetched"] == 3 and result["stored_count"] == 1 and store._last_import is None
    export[:] = [item(str(i)) for i in range(301)]
    assert store.ingest_tquota_thought_briefs()["stored_count"] == 301
    assert store._last_import is None


@pytest.mark.parametrize("temporary", ["", "TEMP"])
def test_trigger_added_after_import_still_runs_for_unchanged_rows(store, export, temporary):
    store.ingest_tquota_thought_briefs()
    store._conn.executescript(f"""
        CREATE TABLE events (id TEXT);
        CREATE {temporary} TRIGGER observe BEFORE INSERT ON vsa_items
        BEGIN INSERT INTO events VALUES(NEW.item_id); END;
    """)
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 0
    assert store._conn.execute("SELECT count(*) FROM events").fetchone()[0] == 2
    assert store._last_import is None


def test_failed_commit_cannot_publish_receipt(store, export):
    def authorize(action, name, *rest):
        if action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    store._conn.set_authorizer(authorize)
    with pytest.raises(sqlite3.DatabaseError):
        store.ingest_tquota_thought_briefs()
    store._conn.set_authorizer(None)
    assert store._last_import is None and store._count() == 0
    assert store.ingest_tquota_thought_briefs()["changed_count"] == 2


def test_concurrent_imports_have_a_single_effect_and_close_drops_receipt(store, export):
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda n: store.ingest_tquota_thought_briefs(), range(24)))
    assert all(row["total_items"] == 2 for row in rows)
    assert sum(row["changed_count"] for row in rows) == 2
    assert store._last_import is not None
    store.close()
    assert store._last_import is None
    with pytest.raises(RuntimeError, match="closed"):
        store.ingest_tquota_thought_briefs()


def test_nonpersistent_memory_remains_uncached(export):
    with closing(vsa.SharedVsaMemoryService()) as svc:
        assert svc.ingest_tquota_thought_briefs()["changed_count"] == 2
        assert svc.ingest_tquota_thought_briefs()["changed_count"] == 0
        assert svc._last_import is None


def test_aggressive_maintenance_uses_the_current_projection_cache(monkeypatch):
    from chimera_tp.platform import zygote_worker as worker

    monkeypatch.setattr(worker, "os", SimpleNamespace(name="test"))
    monkeypatch.setattr(worker, "_process_memory_mib", lambda: (1, 1))
    monkeypatch.setattr(worker, "detect_allocator", lambda: "test")
    monkeypatch.setattr(worker, "gc", SimpleNamespace(collect=lambda *a: None))
    monkeypatch.setattr(worker, "sys", SimpleNamespace(modules={vsa.__name__: vsa}))
    vsa.encode_text_10k("token")
    assert vsa._expand_token.cache_info().currsize > 0
    worker.purge_process_memory(aggressive=False)
    assert vsa._expand_token.cache_info().currsize > 0
    worker.purge_process_memory(aggressive=True)
    assert vsa._expand_token.cache_info().currsize == 0
