"""Check observer clocks, identity, platform units and history minimization."""
from __future__ import annotations

import datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest

from scripts import measure_scope_residency as observe


def test_history_contains_only_counters_and_only_requested_interval(tmp_path):
    db = tmp_path / "sentinel.db"
    base = datetime.datetime(2026, 12, 15, 2, 30)
    report = json.dumps(dict(
        resources=dict(daemon_rss_bytes=47 << 20, daemon_peak_rss_bytes=55 << 20,
                       daemon_private_bytes=32 << 20, disk="/internal/"),
        logs_scanned=[dict(path="not-for-publication")],
        services=[dict(url="localhost", secret="sensitive")] * 3,
        elapsed_ms=23.5, alerts=["do not export"],
    ))
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE scans(id INTEGER PRIMARY KEY, ts_local TEXT, summary_json TEXT)")
        for delta in (-60, 0, 300, 600):
            when = base + datetime.timedelta(seconds=delta)
            conn.execute("INSERT INTO scans(ts_local,summary_json) VALUES(?,?)",
                         (when.strftime("%Y-%m-%d %H:%M:%S"), report))
        conn.commit()
    finally:
        conn.close()
    before = db.read_bytes()
    at = int(base.timestamp())
    rows = observe._read_scans(db, at, at + 600)
    assert rows == [dict(at=at + offset, rss=47 << 20, peak=55 << 20,
                         private=32 << 20, logs=1, services=3, scan_ms=23.5)
                    for offset in (0, 300)]
    assert db.read_bytes() == before


def test_no_unintended_database_creation(tmp_path):
    path = tmp_path / "absent.db"
    with pytest.raises(sqlite3.OperationalError):
        observe._read_scans(path, 0, 10)
    assert not path.exists()


def test_schedule_survives_early_wakes_and_does_not_drift(monkeypatch):
    times = iter((100.0, 100.5, 101.99, 102.0, 103.0, 104.01))
    delays = []
    monkeypatch.setattr(observe.time, "perf_counter", lambda: next(times))
    monkeypatch.setattr(observe.time, "sleep", delays.append)
    samples = list(observe._schedule(100.0, 2.0, 3))
    assert [i for i, _ in samples] == [0, 1, 2]
    assert [t for _, t in samples] == pytest.approx([0, 2.0, 4.01])
    assert delays == pytest.approx([1.5, .01, 1.0])


def test_linux_counts_kib_and_private_separately(monkeypatch):
    status = "VmRSS:  32768 kB\nVmHWM: 51200 kB\nVmSwap: 0 kB\nRssFile: 4096 kB\nRssAnon: 28672 kB\n"
    monkeypatch.setattr(observe.sys, "platform", "linux")
    monkeypatch.setattr(observe, "Path", lambda name: SimpleNamespace(read_text=lambda: status))
    result = observe._memory(SimpleNamespace(pid=97, num_fds=lambda: 3))
    assert result == dict(rss=32 << 20, peak=50 << 20, private=28 << 20, file=4 << 20,
                          swap=0, handles=3)


def test_windows_commit_can_exceed_working_set(monkeypatch):
    monkeypatch.setattr(observe.sys, "platform", "win32")
    memory = SimpleNamespace(rss=3000, peak_wset=4000, private=5000)
    result = observe._memory(SimpleNamespace(memory_info=lambda: memory, num_handles=lambda: 12))
    assert result == dict(rss=3000, peak=4000, private=5000, file=None, swap=None, handles=12)


def test_passive_preserves_nanoseconds_and_catches_pid_reuse(monkeypatch):
    states = iter((True, True, True, False))
    proc = SimpleNamespace(pid=41, create_time=lambda: 1.0, is_running=lambda: next(states),
                           num_threads=lambda: 3, cpu_times=lambda: SimpleNamespace(user=1.5, system=.5),
                           io_counters=lambda: SimpleNamespace(read_bytes=10, write_bytes=20))
    stamp = 1797290193724777261
    monkeypatch.setattr(observe.time, "time_ns", lambda: stamp)
    monkeypatch.setattr(observe, "_identity", lambda p, e: None)
    monkeypatch.setattr(observe, "_schedule", lambda *args: enumerate([0.0, 30.0]))
    monkeypatch.setattr(observe, "_memory", lambda p: dict(rss=100, peak=101))
    samples = observe.passive(proc, "trial", count=2, interval=30)
    first = next(samples)
    assert first["pid"] == 41 and first["birth"] == 1.0
    assert first["cpu"] == 2 and first["read"] == 10 and first["write"] == 20
    assert type(first["at_ns"]) is int and first["at_ns"] == stamp
    with pytest.raises(ValueError, match="during sample"):
        next(samples)


@pytest.mark.parametrize(("count", "period"), [(1, 2), (2, 0), (2, 121), (1300, 30)])
def test_impossible_sampling_schedule(count, period):
    with pytest.raises(ValueError, match="duration"):
        next(observe.passive(None, "trial", count, period))
