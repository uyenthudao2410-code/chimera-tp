"""Force cross-connection writer races in a real WAL and compare to serial execution."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import itertools
import random
import sqlite3
import threading

import pytest

from chimera_tp.platform.bios.stigmergy import StigmergicEpigenome

T0 = 1_700_000_000
REPO = "workspace"


def snapshot(conn):
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3")]
        for table in ("alarm_pheromones", "trail_edges", "methylation_marks")
    }


def seed(store):
    store.record_coedit(REPO, ["a.py", "b.py"], weight=.25, now_ts=T0)
    store.deposit_alarm(REPO, "a.py", "lock", severity=.25, now_ts=T0)
    store.methylate(REPO, "a.py", "lease", strength=.25, now_ts=T0)


def reinforce(conn):
    conn.execute("UPDATE trail_edges SET weight=2, coedit_count=2, updated_ts=?", (T0 + 1,))
    conn.execute("UPDATE alarm_pheromones SET intensity=.8, hit_count=2, updated_ts=?", (T0 + 1,))
    conn.execute("UPDATE methylation_marks SET strength=.8, updated_ts=?", (T0 + 1,))


def invoke(store, op):
    ts = T0 + 2
    if op == "alarm":
        return store.deposit_alarm(REPO, "a.py", "lock", severity=.25, now_ts=ts)
    if op == "edge":
        return store.record_coedit(REPO, ["b.py", "a.py"], weight=.62555, now_ts=ts)
    if op == "mark":
        return store.methylate(REPO, "a.py", "lease", strength=.3, now_ts=ts)
    return store.evaporate(now_ts=ts, prune_threshold=.5)


@pytest.mark.parametrize("op", ["edge", "alarm", "mark", "sweep"])
def test_writer_observes_last_committed_state(tmp_path, op):
    # A WAL reader may still see the previous version while a writer owns
    # the slot. Signal immediately before SQLite tries to acquire that slot.
    with StigmergicEpigenome(tmp_path) as live, StigmergicEpigenome(ephemeral=True) as control:
        seed(live)
        seed(control)
        with control._conn:
            reinforce(control._conn)
        expected = invoke(control, op)
        waiting = threading.Event()

        def trace(query):
            if query.strip().upper().startswith("BEGIN"):
                waiting.set()

        live._conn.set_trace_callback(trace)
        with closing(sqlite3.connect(live.db_path)) as writer, ThreadPoolExecutor(1) as pool:
            writer.execute("BEGIN IMMEDIATE")
            reinforce(writer)
            job = pool.submit(invoke, live, op)
            try:
                assert waiting.wait(3), "worker did not start a transaction"
            finally:
                writer.commit()
            assert job.result(timeout=4) == expected
        assert snapshot(live._conn) == snapshot(control._conn)
        assert not live._conn.in_transaction


@pytest.mark.parametrize("op", ["edge", "sweep"])
def test_failure_mid_batch_cannot_leak_into_later_commit(tmp_path, op):
    with StigmergicEpigenome(tmp_path) as store:
        seed(store)
        conn = store._conn
        initial = snapshot(conn)
        if op == "edge":
            conn.execute("""
                CREATE TRIGGER abort_second BEFORE INSERT ON trail_edges
                WHEN NEW.file_b = 'z.py' BEGIN SELECT RAISE(ABORT, 'stop'); END
            """)
        else:
            conn.execute("""
                CREATE TRIGGER abort_sweep BEFORE UPDATE ON trail_edges
                BEGIN SELECT RAISE(ABORT, 'stop'); END
            """)
        with pytest.raises(sqlite3.IntegrityError, match="stop"):
            if op == "edge":
                store.record_coedit(REPO, ["a.py", "b.py", "z.py"], now_ts=T0 + 10)
            else:
                store.evaporate(now_ts=T0 + 1000)
        assert not conn.in_transaction
        assert snapshot(conn) == initial
        store.demethylate(REPO, "unrelated")
        with closing(sqlite3.connect(store.db_path)) as reader:
            assert snapshot(reader) == initial


def test_exact_threshold_before_rounding_and_unchanged_future_rows():
    with StigmergicEpigenome(ephemeral=True) as store:
        values = [.0399999, .04, .0400001, .678911, 4.5]
        store._conn.executemany("INSERT INTO trail_edges VALUES(?,?,?,?,?,?,?)", [
            (REPO, "a", str(i), v, 1, 60, T0) for i, v in enumerate(values)
        ])
        store.record_coedit(REPO, ["a", "future"], now_ts=T0 + 61)
        store.record_coedit(REPO, ["a", "same"], now_ts=T0 + 60)
        result = store.evaporate(now_ts=T0 + 60, prune_threshold=.02)
        assert result["trails_pruned"] == 1 and result["trails_decayed"] == 4
        rows = snapshot(store._conn)["trail_edges"]
        assert [(r[2], r[3]) for r in rows] == [
            (str(i), round(v / 2, 5)) for i, v in enumerate(values) if i
        ] + [("future", 1.0), ("same", 1.0)]
        assert rows[-2][-1] == T0 + 61


@pytest.mark.parametrize("compact", [False, True])
def test_file_cache_is_connection_local_and_persists_full_history(tmp_path, monkeypatch, compact):
    from chimera_tp.sentinel import SentinelEngine

    with closing(sqlite3.connect(":memory:")) as db:
        default = db.execute("PRAGMA cache_size").fetchone()[0]
    monkeypatch.setenv("CHIMERA_COMPACT_INDEX_CACHE", "1" if compact else "0")
    expected = -192 if compact else default
    with StigmergicEpigenome(ephemeral=True) as mem:
        assert mem._conn.execute("PRAGMA cache_size").fetchone()[0] == default
    with StigmergicEpigenome(tmp_path) as store, closing(SentinelEngine(tmp_path)) as sentinel:
        for conn in (store._conn, sentinel._conn):
            assert conn.execute("PRAGMA cache_size").fetchone()[0] == expected
        store.record_coedit(REPO, [f"file/{i:03}.py" for i in range(50)], now_ts=T0)
        doc = '{"history":"' + "x" * 3000 + '"}'
        with sentinel._conn:
            sentinel._conn.executemany(
                "INSERT INTO scans(ts_local,status,alert_count,summary_json) VALUES(?,?,?,?)",
                ((str(i), "OK", 0, doc) for i in range(220)),
            )
    monkeypatch.delenv("CHIMERA_COMPACT_INDEX_CACHE")
    with StigmergicEpigenome(tmp_path) as reopened, closing(SentinelEngine(tmp_path)) as sentinel:
        for conn in (reopened._conn, sentinel._conn):
            assert conn.execute("PRAGMA cache_size").fetchone()[0] == default
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert reopened.status()["trail_edges"] == 1225
        assert sentinel._conn.execute("SELECT count(*) FROM scans WHERE summary_json=?", (doc,)).fetchone()[0] == 220
        assert sentinel.latest_status()["history"] == "x" * 3000


def test_graph_and_rank_match_reference_arithmetic_across_updates():
    rng = random.Random(4219)
    oracle = {}
    paths = ["hub.py", "tests/t.py", "x.spec.ts"] + [f"lib/{i}.py" for i in range(60)]
    with StigmergicEpigenome(ephemeral=True) as store:
        for step in range(16):
            files = ["hub.py", "hub.py", *rng.sample(paths, 52 if not step else 10)]
            now, days, delta = T0 + step * 137, rng.uniform(.2, 20), rng.uniform(.05, 10)
            update = store.record_coedit(REPO, files, weight=delta, half_life_days=days, now_ts=now)
            pairs = list(itertools.combinations(sorted(set(files[:50])), 2))
            assert update["edges_updated"] == len(pairs)
            for edge in pairs:
                w, count, hl, prev = oracle.get(edge, (0, 0, 1, now))
                w = round(w * .5 ** ((now - prev) / hl) + delta, 4)
                oracle[edge] = w, count + 1, days * 86400, now
        actual = snapshot(store._conn)["trail_edges"]
        assert {r[1:3]: r[3:] for r in actual} == oracle
        scored = []
        for edge, (w, count, hl, prev) in oracle.items():
            if "hub.py" in edge:
                other = edge[1] if edge[0] == "hub.py" else edge[0]
                decay = w * .5 ** ((now + 1 - prev) / hl)
                if decay >= .02:
                    scored.append((-round(decay, 4), -count, other))
        for k in (0, 1, 5, 100):
            rows = store.predict_trail_prefetch(REPO, "hub.py", k, now_ts=now + 1)
            assert [(-r["strength"], -r["coedit_count"], r["path"]) for r in rows] == sorted(scored)[:max(k, 1)]
            assert all(r["is_test"] == (r["path"] in ("tests/t.py", "x.spec.ts")) for r in rows)
