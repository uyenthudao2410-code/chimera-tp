"""Regression tests using isolated transcripts and local, disposable Mnemosyne stores."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import pytest

from chimera_tp.omega_spine import agy_quota_slayer, cache_guard
from chimera_tp.omega_spine.cache_guard import CacheGuard
from chimera_tp.omega_spine.cache_watchdog import (
    LOG_SUFFIX, MAX_LINE, TAIL_BYTES, TranscriptCursor, transcript_path,
)
from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex
from scripts import cache_watchdog as cli


def record(kind, **fields):
    return json.dumps({"type": kind, **fields}).encode() + b"\n"


def planner(cached, tokens=50001, model="m1", **fields):
    return record("PLANNER_RESPONSE", model=model, input_tokens=tokens,
                  cache_read_tokens=cached, **fields)


USER = record("USER_INPUT", content="<USER_REQUEST>Fix tests</USER_REQUEST>")
HIT = planner(45120, 300)
MISS = planner(0)
ERROR = record("ERROR_MESSAGE", error="do not retain raw error")


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "cid" / LOG_SUFFIX
    path.parent.mkdir(parents=True)
    path.write_bytes(USER + HIT)
    return path


def append(path, data):
    with path.open("ab") as stream:
        stream.write(data)


@pytest.mark.parametrize("boundary", [
    USER, record("CHECKPOINT"), record("SYSTEM_MESSAGE"), record("COMPACTION"),
    planner(1, model="m2"), planner(2, status="ERROR"), b"malformed\n", b"null\n",
    record("PLANNER_RESPONSE", input_tokens=60000, model="m1"),
])
def test_boundary_prevents_cross_turn_false_positive(log, boundary):
    append(log, boundary + MISS)
    assert not list(TranscriptCursor().replay(log))


@pytest.mark.parametrize("miss", [
    planner(0, 40000), planner(0, None), planner(0, "50000"), planner(0, True),
    planner(None), planner(False), planner("0"), planner(-3), planner(0, model="m2"),
    planner(0, model=""), planner(0, status="ERROR"),
])
def test_requires_explicit_valid_telemetry(log, miss):
    append(log, miss)
    assert not list(TranscriptCursor().replay(log))


@pytest.mark.parametrize("step", [10, 11, 12])
def test_do_not_bridge_out_of_order_rows(log, step):
    log.write_bytes(planner(51000, step_index=10) + record("GENERIC", step_index=12)
                    + planner(0, step_index=step))
    cursor = TranscriptCursor()
    assert not list(cursor.replay(log))
    assert cursor.detector.counts["out_of_order"] == 1


def test_ignore_replayed_warmup_and_backwards_timestamps(log):
    log.write_bytes(
        record("USER_INPUT", step_index=10)
        + planner(50000, step_index=10) + planner(0, step_index=11)
        + planner(50000, step_index=12, created_at="2026-12-12T00:00:02Z")
        + planner(0, step_index=13, created_at="2026-12-12T00:00:01Z")
        + planner(50000, step_index=14, created_at="2026-12-12T00:00:05Z")
        + planner(0, step_index=15, created_at="2026-12-12T00:00:33Z")
    )
    cursor = TranscriptCursor()
    result, = cursor.replay(log)
    assert result.step == 15 and result.gap_seconds == 28
    assert cursor.detector.counts["drops_4_to_28s"] == 1
    assert cursor.detector.counts["clock_reversals"] == 1


def test_mixed_stream_offsets_recovery_and_error_runs(log):
    generic = record("GENERIC")
    prefix = USER + MISS + HIT + generic
    log.write_bytes(prefix + MISS + MISS + HIT + planner(0, 40001) + ERROR + generic + ERROR * 5
                    + USER + ERROR + ERROR.rstrip())
    cursor = TranscriptCursor()
    events = list(cursor.replay(log))
    assert [(e.kind, e.streak) for e in events] == [
        ("cache_drop", 1), ("cache_drop", 2), ("cache_drop", 1),
        ("error_storm", 2), ("error_storm", 3), ("error_storm", 4), ("error_storm", 5),
        ("error_storm", 2),
    ]
    assert cursor.detector.counts["error_storms"] == 2
    assert cursor.detector.counts["guard_collapse_runs"] == 1
    assert events[0].offset == len(prefix)
    assert events[0].user_offset == 0
    assert events[0].previous_hit == 45120
    assert cursor.detector.counts["large_zero"] == 4
    assert cursor.detector.counts["errors"] == 8


def test_initial_tail_silent_partial_lines_and_oversize(log):
    append(log, MISS + HIT)
    cursor = TranscriptCursor()
    assert cursor.poll(log) is None
    append(log, MISS[:-1])
    assert cursor.poll(log) is None
    append(log, b"\n" + b'{"type":')
    assert cursor.poll(log) is None
    append(log, b'"GENERIC"}\n')
    assert cursor.poll(log).kind == "cache_drop"
    assert cursor.poll(log) is None
    append(log, HIT + b"x" * (MAX_LINE * 3) + b"\n" + MISS)
    for _ in range(3):
        assert cursor.poll(log) is None
    assert cursor.caught_up and cursor.detector.counts["oversized"] == 1
    append(log, HIT + MISS)
    assert cursor.poll(log).kind == "cache_drop"


def test_truncate_rewrite_rotation_and_bounded_prime(log):
    log.write_bytes(record("GENERIC", content="x" * (TAIL_BYTES + 100)) + HIT)
    cursor = TranscriptCursor()
    assert cursor.poll(log) is None
    assert cursor.detector.counts["records"] == 1
    append(log, MISS)
    assert cursor.poll(log).kind == "cache_drop"
    log.write_bytes(HIT)
    assert cursor.poll(log) is None
    log.write_bytes(USER + MISS)
    assert cursor.poll(log) is None
    replacement = log.with_suffix(".tmp")
    replacement.write_bytes(HIT + MISS)
    replacement.replace(log)
    assert cursor.poll(log) is None
    assert cursor.resets == 3


@pytest.mark.parametrize("cid", ["", "..", "C:evil", "/abs", "cid/other", "a\\b", "default"])
def test_path_restrictions(tmp_path, cid):
    with pytest.raises(ValueError):
        transcript_path(tmp_path, cid)


def test_shadow_concurrency_and_no_cross_conversation_state(tmp_path, log):
    second = tmp_path / "other" / LOG_SUFFIX
    second.parent.mkdir(parents=True)
    second.write_bytes(USER)
    guard = CacheGuard(tmp_path)

    def poll(cid):
        return guard.poll(cid, repo=str(tmp_path), mode="shadow", memory_provider=lambda: pytest.fail())

    assert not poll("cid") and not poll("other")
    append(log, MISS)
    append(second, MISS)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(poll, ["cid", "other"] * 5))
    assert len([r for r in results if r]) == 1
    assert guard.status()["counts"] == {"cache_drop": 1}


def test_guard_latch_failure_expiry_and_new_user(tmp_path, log, monkeypatch):
    guard = CacheGuard(tmp_path)
    now = [30.]
    monkeypatch.setattr(cache_guard.time, "monotonic", lambda: now[0])

    def broken():
        raise sqlite3.OperationalError("sensitive error")

    def poll():
        return guard.poll("cid", repo=str(tmp_path), mode="guard", memory_provider=broken)

    assert not poll()
    append(log, ERROR * 2)
    alert = poll()
    assert not alert.get("terminate") and alert["capsule_failed"]
    append(log, ERROR)
    assert poll()["terminate"]
    assert "sensitive" not in str(guard.status())
    assert poll() == {"terminate": True, "kind": "error_storm", "streak": 3}
    now[0] += 20
    assert not poll()
    append(log, ERROR)
    assert poll()["terminate"]
    append(log, HIT + MISS)
    assert not poll().get("terminate")
    append(log, MISS)
    assert poll()["terminate"]
    assert poll() == {"terminate": True, "kind": "cache_drop", "streak": 2}
    now[0] += 20
    assert not poll()
    append(log, MISS)
    assert poll()["terminate"]
    append(log, USER)
    assert not poll()


def test_capsule_privacy_dedup_and_readback(tmp_path, log, capsys):
    db = tmp_path / "memory.sqlite"
    memory = MnemosyneCortex(db_path=db)
    log.write_bytes(
        record("USER_INPUT", content="<USER_REQUEST>Fix tests a@example.org</USER_REQUEST>private_meta")
        + HIT
    )
    try:
        guard = CacheGuard(tmp_path)

        def poll():
            return guard.poll("cid", repo=str(tmp_path), mode="capsule", memory_provider=lambda: memory)

        assert not poll()
        append(log, planner(0, thinking="hidden", tool_calls=[{"name": "read_file", "args": "raw_args"}]))
        alert = poll()
        assert "terminate" not in alert and not poll()
        key = alert["memory_id"]
        assert cli.main(["show", key, "--db", str(db)]) == 0
        content = json.loads(capsys.readouterr().out)["content"]
        assert "Fix tests" in content and "read_file" in content and len(content) <= 700
        for secret in ["private_meta", "example.org", "hidden", "raw_args"]:
            assert secret not in content
        assert "Fix tests" not in json.dumps(guard.status())
        append(log, record("USER_INPUT", content='{"password":"notpublic"}') + ERROR * 2)
        row = memory.get_memory(poll()["memory_id"])
        assert row["tier"] == "EPISODIC_TRACE" and row["source"] == "cache_watchdog:cid"
        assert "notpublic" not in row["content"] and "raw error" not in row["content"]
        assert len(memory.list_memories(repo=str(tmp_path))) == 2
    finally:
        memory.close()


def test_cli_read_only_and_threshold(tmp_path, log, monkeypatch, capsys):
    db = tmp_path / "unused.sqlite"
    monkeypatch.setenv("CHIMERA_MNEMOSYNE_DB", str(db))
    append(log, MISS)
    assert cli.main(["replay", "--brain-dir", str(tmp_path), "--threshold", "50001"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["sessions"]["scanned"] == 1 and report["sessions"]["affected"] == 0
    assert report["counts"]["cache_drops"] == 0
    assert cli.main(["replay", "--brain-dir", str(tmp_path), "--cid", "cid"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["cache_drops"] == 1
    assert not db.exists()


def test_cli_auto_handoff_on_second_error(tmp_path, log, monkeypatch, capsys):
    db = tmp_path / "watch.sqlite"
    append(log, ERROR)

    def next_record(interval):
        assert interval == 0.5 and not db.exists()
        append(log, ERROR)

    monkeypatch.setattr(cli.time, "sleep", next_record)
    assert cli.main([
        "watch", "--brain-dir", str(tmp_path), "--cid", "cid", "--once",
        "--repo", str(tmp_path), "--db", str(db),
    ]) == 0
    started, alert = map(json.loads, capsys.readouterr().out.splitlines())
    assert started["mode"] == "capsule" and alert["kind"] == "error_storm"
    assert cli.main(["show", alert["memory_id"], "--db", str(db)]) == 0
    assert "Fix tests" in json.loads(capsys.readouterr().out)["content"]


def test_stale_or_unreadable_goal_not_copied(log, tmp_path):
    guard = CacheGuard(tmp_path)
    memory = MnemosyneCortex(ephemeral=True)
    try:
        def poll():
            return guard.poll("cid", repo=str(tmp_path), mode="capsule", memory_provider=lambda: memory)

        assert not poll()
        append(log, MISS + USER)
        assert not poll()
        append(log, b"bad json\n" + ERROR * 2)
        row = memory.get_memory(poll()["memory_id"])
        assert "Fix tests" not in row["content"]
        assert len(memory.list_memories()) == 1
    finally:
        memory.close()


def test_hook_strict_wire_and_quota_hub(tmp_path, log, monkeypatch):
    from chimera_tp.omega_spine.hook_router import HookRouter

    memory = MnemosyneCortex(ephemeral=True)
    hub = agy_quota_slayer.AntigravityQuotaSlayerHub()
    hub.sentinel.brain_root = tmp_path
    monkeypatch.setattr(agy_quota_slayer, "_GLOBAL_SLAYER", hub)
    router = HookRouter(ephemeral_ops_dir=tmp_path, mnemosyne=memory)
    body = {"conversationId": "cid", "cwd": str(tmp_path)}

    def invoke():
        return router.handle_event("post_invocation", body, strict_wire=True)

    try:
        normal = {"injectSteps": [], "terminationBehavior": ""}
        monkeypatch.delenv("CHIMERA_CACHE_WATCHDOG", raising=False)
        assert invoke() == normal and hub._cache_guard is None
        monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "shadow")
        assert invoke() == normal
        append(log, MISS)
        assert invoke() == normal and not memory.list_memories()
        monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "guard")
        append(log, ERROR * 2)
        alert = invoke()
        assert alert == normal
        assert len(memory.list_memories()) == 1
        append(log, ERROR)
        blocked = invoke()
        assert blocked["terminationBehavior"] == "terminate"
        step, = blocked["injectSteps"]
        assert set(step) == {"errorMessage"} and set(step["errorMessage"]) == {"userMessage"}
        assert "3 lỗi liên tiếp" in step["errorMessage"]["userMessage"]
        assert "do not retain" not in str(step)
        assert invoke() == blocked
        append(log, USER)
        assert invoke() == normal
        status = hub.status()["cache_watchdog"]
        assert status["counts"] == {"cache_drop": 1, "error_storm": 2, "capsules": 2}
    finally:
        memory.close()
