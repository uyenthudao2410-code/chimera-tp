"""Alternate two SQLite implementations on an identical, synthetic co-edit graph.

No live database is opened. Capture Python allocations separately from wall
times. Check every returned prediction and all persisted rows for equality.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sqlite3
import statistics
import tempfile
import time
import tracemalloc

SOURCE = "chimera_tp/platform/bios/stigmergy.py"
STAMP = 1700000000
REPO = "fixture"


def digest(value):
    text = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def load(root):
    path = (root / SOURCE).resolve(strict=True)
    spec = importlib.util.spec_from_file_location("coedit_benchmark", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.StigmergicEpigenome, hashlib.sha256(path.read_bytes()).hexdigest()


def seed(conn, size, fanout):
    def edge(i):
        first = "agent.py" if i < fanout else f"paths/p{i % 128:04}.py"
        second = f"tests/test_{i:05}.py"
        return REPO, first, second, .03 if i % 7 == 0 else i % 9 + .751, i % 3 + 1, 86400, STAMP

    with conn:
        conn.executemany("INSERT INTO trail_edges VALUES(?,?,?,?,?,?,?)", map(edge, range(size)))
        conn.executemany("INSERT INTO alarm_pheromones VALUES(?,?,?,?,?,?,?,?,?)",
                         ((REPO, str(i), "lock", i / 100, 86400, 1, "", "", STAMP) for i in range(100)))
        conn.executemany("INSERT INTO methylation_marks VALUES(?,?,?,?,?,?,?,?)",
                         ((REPO, str(i), "lease", i / 100, "true", 86400, "", STAMP) for i in range(100)))


def fingerprint(conn):
    h = hashlib.sha256()
    for name in ("trail_edges", "alarm_pheromones", "methylation_marks"):
        for row in conn.execute(f"SELECT * FROM {name} ORDER BY 1, 2, 3"):
            h.update(bytes.fromhex(digest(tuple(row))))
    return h.hexdigest()


def run(store, size, fanout, allocation):
    measurements = {}
    values = {}

    def record(name, operation, repeats=1):
        gc.collect()
        if allocation:
            tracemalloc.start()
        try:
            start = time.perf_counter_ns()
            for _ in range(repeats):
                result = operation()
            ns = time.perf_counter_ns() - start
            cost = tracemalloc.get_traced_memory()[1] if allocation else ns
        finally:
            if allocation:
                tracemalloc.stop()
        values[name] = result
        measurements[name] = cost

    with tempfile.TemporaryDirectory(prefix="chimera-coedit-") as directory:
        with store(directory) as instance:
            db = instance._conn
            assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            seed(db, size, fanout)
            files = [f"path{index:04}.cs" for index in reversed(range(50))]
            record("predict", lambda: instance.predict_trail_prefetch(
                REPO, "agent.py", top_k=5, now_ts=STAMP + 100), 16)
            record("sweep", lambda: instance.evaporate(now_ts=STAMP + 86400))
            record("insert", lambda: instance.record_coedit(REPO, files, now_ts=STAMP + 86500))
            record("reinforce", lambda: instance.record_coedit(
                REPO, files, weight=.650059, now_ts=STAMP + 86600))
            assert not db.in_transaction and db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            values["tables"] = fingerprint(db)
        with store(directory) as reopened:
            assert fingerprint(reopened._conn) == values["tables"]
    return dict(cost=measurements, result=digest(values), audit=values)


def validate(data):
    summary = {}
    expected = data["runs"][0]["result"]
    jobs = ("predict", "sweep", "insert", "reinforce")
    count = data["pairs"]
    assert type(count) is int and 1 <= count <= 64 and len(data["runs"]) == 2 * count
    assert 5 <= data["fanout"] <= data["size"] <= 100000
    assert set(data["sources"]) == {"baseline", "candidate"}
    assert len(set(data["sources"].values())) == 2
    for block in ("runs", "allocations"):
        rows = data[block]
        assert len(rows) == (2 if block == "allocations" else 2 * count)
        for index, row in enumerate(rows):
            pair, pos = divmod(index, 2)
            assert row["arm"] == ("candidate" if (pair + pos) % 2 else "baseline")
            assert digest(row["audit"]) == row["result"] == expected
            assert set(row["cost"]) == set(jobs)
            assert all(type(v) is int and v > 0 for v in row["cost"].values())
            assert row["audit"]["sweep"]["trails_pruned"] == math.ceil(data["size"] / 7)
            assert row["audit"]["sweep"]["trails_decayed"] == data["size"] - math.ceil(data["size"] / 7)
            assert len(row["audit"]["predict"]) == 5
            for name in ("insert", "reinforce"):
                assert row["audit"][name]["edges_updated"] == 1225
    for job in jobs:
        costs = {}
        for arm in ("baseline", "candidate"):
            v = sorted(r["cost"][job] for r in data["runs"] if r["arm"] == arm)
            allocated = next(r["cost"][job] for r in data["allocations"] if r["arm"] == arm)
            costs[arm] = dict(median_ns=statistics.median(v), p95_ns=v[math.ceil(.95 * count) - 1],
                              python_peak_bytes=allocated)
        costs["ratio"] = costs["baseline"]["median_ns"] / costs["candidate"]["median_ns"]
        summary[job] = costs
    return summary


def measure(baseline, candidate, pairs, size, fanout):
    loaded = {key: load(path) for key, path in (("baseline", baseline), ("candidate", candidate))}
    data = dict(size=size, fanout=fanout, pairs=pairs, sqlite=sqlite3.sqlite_version,
                sources={k: v[1] for k, v in loaded.items()}, runs=[], allocations=[])
    for pair in range(pairs):
        for arm in list(loaded)[::(-1 if pair % 2 else 1)]:
            data["runs"].append(dict(arm=arm, **run(loaded[arm][0], size, fanout, False)))
    for arm in loaded:
        data["allocations"].append(dict(arm=arm, **run(loaded[arm][0], size, fanout, True)))
    data["summary"] = validate(data)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--size", type=int, default=2135)
    parser.add_argument("--fanout", type=int, default=53)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if (not __debug__ or args.out.exists() or not 5 <= args.fanout <= args.size <= 100000
            or not 1 <= args.pairs <= 64):
        parser.error("require assertions, fresh output and bounded workload")
    record = measure(args.baseline, args.candidate, args.pairs, args.size, args.fanout)
    with args.out.open("x", encoding="utf8") as out:
        json.dump(record, out, allow_nan=False)
    print(json.dumps(record["summary"]))


if __name__ == "__main__":
    main()
