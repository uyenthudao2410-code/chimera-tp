"""Guard policy, silent hooks and single-use Genesis handoffs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

from chimera_tp.omega_spine import agy_quota_slayer, cache_guard
from chimera_tp.omega_spine.cache_guard import CacheGuard
from chimera_tp.omega_spine.cache_watchdog import (
    LOG_SUFFIX, TAIL_BYTES, TranscriptCursor, is_fresh_transcript,
)
from chimera_tp.omega_spine.hook_router import HookRouter
from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex
from scripts.cache_watchdog import replay
from scripts.install_omega_spine_clients import _build_hooks_json


def event(kind, **values):
    return json.dumps(dict(type=kind, **values)).encode() + b"\n"


def response(cached, tokens=50001, model="m", **kw):
    return event("PLANNER_RESPONSE", model=model, cache_read_tokens=cached, input_tokens=tokens, **kw)


USER = event("USER_INPUT", content="<USER_REQUEST>Fix preview</USER_REQUEST>")
WARM = response(100000, 1200)
ZERO = response(0)
PARTIAL = response(20000, 90000)
ERROR = event("ERROR_MESSAGE")


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "brain" / "source" / LOG_SUFFIX
    path.parent.mkdir(parents=True)
    path.write_bytes(USER + WARM)
    return path


def append(path, data):
    with path.open("ab") as stream:
        stream.write(data)


@pytest.mark.parametrize(("row", "expected"), [
    (response(59999), True), (response(60000), False), (response(60001), False),
    (response(80000, 90000), False), (response(80000, 80000), False),
    (response(5000, 40000), False), (response(2000, 40001), True),
    (response(110000, 150000), False), (response(20000, model="other"), False),
    (response(20000, status="ERROR"), False), (ERROR + PARTIAL, False),
])
def test_partial_thresholds(log, row, expected):
    append(log, row)
    events = list(TranscriptCursor().replay(log))
    assert bool(events) is expected
    if expected:
        assert events[0].kind == "partial_collapse"
        assert events[0].previous_hit == 100000 and not events[0].should_pause


@pytest.mark.parametrize("interrupt", [
    USER, event("SYSTEM_MESSAGE"), event("CHECKPOINT"), ERROR, WARM,
    response(None), response(0, 40000), response(0, model="other"), b"broken\n",
])
def test_breaks_do_not_escalate(log, interrupt):
    append(log, ZERO + interrupt + ZERO)
    assert not any(e.should_pause for e in TranscriptCursor().replay(log))


@pytest.mark.parametrize("sequence", [
    ZERO + PARTIAL, PARTIAL + ZERO, PARTIAL + PARTIAL, ZERO + event("GENERIC") + ZERO,
])
def test_combined_streaks_and_recovery(log, sequence):
    append(log, sequence + ZERO + WARM + ZERO)
    cursor = TranscriptCursor()
    incidents = list(cursor.replay(log))
    assert [e.streak for e in incidents] == [1, 2, 3, 1]
    assert [e.should_pause for e in incidents] == [False, True, True, False]
    assert cursor.detector.counts["guard_collapse_runs"] == 1
    assert cursor.detector.counts["guard_collapse_steps"] == 2


def test_ceiling_is_advisory_and_deduplicated(log, tmp_path):
    guard = CacheGuard(tmp_path / "brain")

    def poll():
        return guard.poll("source", repo=str(tmp_path), mode="shadow")

    assert not poll()
    append(log, response(149999, 1) + response(164998, 1))
    assert not poll() and not guard.status()["ceiling"]
    append(log, response(164999, 1))
    assert poll() == {"ceiling": {"context_tokens": 165000, "recommendation": "prepare_handoff"}}
    append(log, response(194998, 1))
    assert not poll()
    append(log, response(194999, 1))
    assert poll() == {"ceiling": {"context_tokens": 195000, "recommendation": "switch_after_turn"}}
    append(log, response(165000, 100))
    assert poll()["ceiling"]["recommendation"] == "prepare_handoff"
    append(log, response(0, 175000))
    alert = poll()
    assert alert["ceiling"]["recommendation"] == "switch_after_turn"
    assert not alert["guard_eligible"] and "terminate" not in alert
    assert guard.status()["ceiling"][0]["context_tokens"] == 175000
    append(log, response(175000, 1000))
    assert not poll()
    assert guard.status()["ceiling"][0]["recommendation"] == "switch_after_turn"
    append(log, event("CHECKPOINT"))
    assert not poll() and not guard.status()["ceiling"]


@pytest.fixture
def router_env(tmp_path, monkeypatch):
    memory = MnemosyneCortex(ephemeral=True)
    hub = agy_quota_slayer.AntigravityQuotaSlayerHub()
    hub.sentinel.brain_root = tmp_path / "brain"
    monkeypatch.setattr(agy_quota_slayer, "_GLOBAL_SLAYER", hub)
    monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "capsule")
    router = HookRouter(ephemeral_ops_dir=tmp_path, mnemosyne=memory)
    monkeypatch.setattr(router, "_try_implant_phoenix_soul", lambda *a, **k: {"claimed": False})
    try:
        yield router, hub, memory
    finally:
        memory.close()


def invoke(router, repo, cid="source", hook="pre_invocation"):
    return router.handle_event(hook, {"conversationId": cid, "cwd": str(repo)}, strict_wire=True)


@pytest.mark.parametrize("hook", ["pre_invocation", "session_start"])
def test_silent_capsule_real_pre_invocation_and_next_genesis(tmp_path, log, router_env, hook, monkeypatch):
    router, hub, memory = router_env
    invoke(router, tmp_path)
    router.record_self_write("source", ["src/edited.py"])
    monkeypatch.setattr(router.precog, "consume_diagnostics", lambda *a: [
        {"severity": "error", "file": "calc.py", "line": 5, "code": "E", "message": "retain this"},
    ])
    append(log, PARTIAL)
    result = invoke(router, tmp_path)
    assert len(result["injectSteps"]) == 1 and "retain this" in str(result)
    assert "terminationBehavior" not in result and "handoff" not in str(result).lower()
    key = hub.status()["cache_watchdog"]["last"]["memory_id"]
    assert "src/edited.py" in memory.get_memory(key)["rationale"]
    assert key not in str(invoke(router, tmp_path))
    assert key not in str(invoke(router, tmp_path / "other", "other"))
    new = invoke(router, tmp_path, "fresh", hook)
    assert "MNEMOSYNE GENESIS HANDOFF" in str(new)
    assert key in str(new) and "src/edited.py" in str(new) and "Fix preview" in str(new)
    assert key not in str(invoke(router, tmp_path, "fresh"))
    assert key not in str(invoke(router, tmp_path, "another"))


@pytest.mark.parametrize("hook", ["session_start", "pre_invocation"])
def test_daemon_restart_does_not_give_a_handoff_to_a_warm_cid(tmp_path, log, router_env, hook):
    router, hub, _ = router_env
    invoke(router, tmp_path)
    append(log, PARTIAL)
    invoke(router, tmp_path)
    key = hub.status()["cache_watchdog"]["last"]["memory_id"]

    # Neither CID is in the daemon's in-memory list. Only one is really new.
    brain = hub.sentinel.brain_root
    for cid, history in [("resumed", USER + WARM), ("new", USER + event("SYSTEM_MESSAGE"))]:
        path = brain / cid / LOG_SUFFIX
        path.parent.mkdir(parents=True)
        path.write_bytes(history)
    assert key not in str(invoke(router, tmp_path, "resumed", hook))
    assert key in str(invoke(router, tmp_path, "new", hook))
    assert key not in str(invoke(router, tmp_path, "next", hook))


@pytest.mark.parametrize("history", [
    ERROR, USER + USER, b'{"type":', b'null\n', b" " * (TAIL_BYTES + 1) + USER,
    event("CHECKPOINT"), event("GENERIC"),
], ids=["error", "second-user", "partial", "non-object", "oversize", "checkpoint", "tool"])
def test_uncertain_or_active_history_preserves_pending_handoff(log, tmp_path, history):
    log.write_bytes(history)
    assert not is_fresh_transcript(tmp_path / "brain", "source")


def test_tool_output_ends_an_error_pause_even_in_a_single_poll(log, tmp_path):
    guard = CacheGuard(tmp_path / "brain")
    memory = MnemosyneCortex(ephemeral=True)

    def poll():
        return guard.poll("source", repo=str(tmp_path), mode="guard", memory_provider=lambda: memory)

    try:
        assert not poll()
        append(log, ERROR * 3 + event("GENERIC"))
        assert not poll()
        append(log, ERROR * 3)
        assert poll()["terminate"]
        append(log, event("GENERIC"))
        assert not poll()
        append(log, ERROR)
        assert not poll()
    finally:
        memory.close()


def test_guard_pre_invocation_alone_and_post_dedup(tmp_path, log, router_env, monkeypatch):
    router, hub, memory = router_env
    monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "guard")
    invoke(router, tmp_path)
    append(log, ZERO)
    first = invoke(router, tmp_path)
    assert not first.get("terminationBehavior") and not first["injectSteps"]
    append(log, ZERO)
    blocked = invoke(router, tmp_path)
    assert blocked["terminationBehavior"] == "terminate"
    step, = blocked["injectSteps"]
    assert set(step) == {"errorMessage"} and set(step["errorMessage"]) == {"userMessage"}
    assert "cache sụt 2 lần liên tiếp" in step["errorMessage"]["userMessage"]
    n = len(memory.list_memories())
    assert invoke(router, tmp_path, hook="post_invocation") == blocked
    assert len(memory.list_memories()) == n
    append(log, ZERO)
    assert invoke(router, tmp_path)["terminationBehavior"] == "terminate"
    assert hub.status()["cache_watchdog"]["last"]["capsule_reused"]
    assert len(memory.list_memories()) == n
    append(log, WARM)
    assert not invoke(router, tmp_path).get("terminationBehavior")
    append(log, ERROR * 2)
    assert not invoke(router, tmp_path).get("terminationBehavior")
    append(log, ERROR)
    assert invoke(router, tmp_path).get("terminationBehavior") == "terminate"


def test_claim_latest_only_once_across_connections(tmp_path, log, monkeypatch):
    db = tmp_path / "isolated.sqlite"
    memories = [MnemosyneCortex(db_path=db) for _ in range(2)]
    try:
        memory = memories[0]
        guard = CacheGuard(tmp_path / "brain")

        def poll():
            return guard.poll("source", repo=str(tmp_path), mode="capsule", memory_provider=lambda: memory)

        poll()
        append(log, PARTIAL)
        old = poll()["memory_id"]
        append(log, WARM + ZERO)
        newest = poll()["memory_id"]
        assert newest != old
        assert not memory.claim_watchdog_handoff(str(tmp_path), "source")
        assert not memory.claim_watchdog_handoff(str(tmp_path / "unrelated"), "next")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda m: m.claim_watchdog_handoff(str(tmp_path), "fresh"), memories))
        assert sum(newest in text for text in results) == 1
        assert old not in str(results)
        assert not memory.claim_watchdog_handoff(str(tmp_path), "other")
        append(log, WARM + ZERO)
        poll()
        later = time.time() + 1900
        monkeypatch.setattr(time, "time", lambda: later)
        assert not memory.claim_watchdog_handoff(str(tmp_path), "late")
    finally:
        for m in memories:
            m.close()


def test_real_git_snapshot_only_on_capsule(tmp_path, log):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True, env=os.environ.copy())
    (repo / "changed.py").write_text("secret source content", encoding="utf-8")
    memory = MnemosyneCortex(ephemeral=True)
    guard = CacheGuard(tmp_path / "brain")
    try:
        guard.poll("source", repo=str(repo), mode="capsule")
        append(log, ZERO)
        alert = guard.poll("source", repo=str(repo), mode="capsule", memory_provider=lambda: memory)
        snapshot = memory.get_memory(alert["memory_id"])["rationale"]
        assert "?? changed.py" in snapshot and "secret source content" not in snapshot
    finally:
        memory.close()


def test_comparison_excludes_the_cost_already_incurred(log, tmp_path):
    append(log, ZERO + WARM + ZERO + ZERO + ZERO + response(100000, 300) + USER + WARM + ZERO)
    report = replay(tmp_path / "brain", "source", 40000, compare=True)
    metrics = report["comparison"]
    assert metrics["positive_after_drop"] == metrics["zero_after_drop"] == metrics["end_after_drop"] == 1
    assert metrics["later_planner_steps"] == 2
    assert metrics["later_input_tokens"] == 50001 + 300
    assert metrics["later_input_after_zero"] == 1200 + 3 * 50001 + 300
    assert metrics["audit_window_steps"] == 8
    assert metrics["later_steps_after_zero"] == 5
    assert metrics["audit_window_zero_input"] == 5 * 50001
    assert metrics["unique_later_zero_input"] == 3 * 50001
    assert report["sessions"]["guard_eligible"] == 1
    assert report["counts"]["guard_collapse_runs"] == 1
    assert report["counts"]["guard_collapse_steps"] == 2


def test_comparison_does_not_change_detection(log, tmp_path):
    append(log, response(65000) + USER + WARM + PARTIAL + PARTIAL)
    report = replay(tmp_path / "brain", "source", 40000, compare=True)
    comparison = report.pop("comparison")
    assert comparison["raw_partial_70"] == 2
    assert comparison["raw_partial_60"] == 1
    assert report == replay(tmp_path / "brain", "source", 40000)


def test_multiple_errors_coalesce_gits_and_capsules(log, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cache_guard, "_git_status", lambda p: calls.append(p) or "[clean]")
    memory = MnemosyneCortex(ephemeral=True)
    guard = CacheGuard(tmp_path / "brain")

    def poll():
        return guard.poll("source", repo=str(tmp_path), mode="guard", memory_provider=lambda: memory)

    try:
        assert not poll()
        append(log, ERROR * 2)
        assert not poll().get("terminate")
        for _ in range(8):
            append(log, ERROR)
            assert poll()["terminate"]
        assert len(calls) == 2 and len(memory.list_memories()) == 2
        append(log, USER + ERROR * 3)
        assert poll()["terminate"]
        assert len(calls) == 3 and len(memory.list_memories()) == 3
    finally:
        memory.close()


def test_large_tool_output_is_not_a_collapse(log, tmp_path):
    log.write_bytes(response(200000, 1000) + response(190000, 200000))
    report = replay(tmp_path / "brain", "source", 40000, compare=True)
    assert report["counts"]["partial_collapses"] == 0
    assert report["comparison"]["partial_only_lt_tokens"] == 1
    assert report["sessions"]["guard_eligible"] == 0


def test_replay_context_counts_raw_vs_ordered_and_peak(tmp_path, log):
    log.write_bytes(response(None, 200000))
    report = replay(tmp_path / "brain", None, 40000, compare=True)
    assert report["counts"]["max_context_tokens"] is None
    assert report["comparison"]["raw_max_context_tokens"] is None
    append(log, response(164999, 1, step_index=3) + response(500000, 500, step_index=2))
    other = tmp_path / "brain" / "second" / LOG_SUFFIX
    other.parent.mkdir(parents=True)
    other.write_bytes(response(194999, 1) + response(199999, 1))
    report = replay(tmp_path / "brain", None, 40000, compare=True)
    stats = report["comparison"]
    assert report["counts"]["max_context_tokens"] == 200000
    assert stats["raw_max_context_tokens"] == 500500
    for key, ordered, raw in [("165k", 3, 4), ("195k", 2, 3), ("200k", 1, 2)]:
        assert report["counts"][f"context_{key}_steps"] == ordered
        assert stats[f"raw_context_{key}_steps"] == raw
    assert stats["raw_context_200k_sessions"] == 2
    assert report["sessions"]["context_200k"] == 1
    assert report["sessions"]["context_120k"] == report["sessions"]["context_150k"] == 2


def test_strict_advice_reaches_tray_without_changing_the_turn(tmp_path, log, router_env, monkeypatch):
    import queue

    router, hub, _ = router_env
    notices = queue.Queue()

    def tray(message):
        notices.put(message)
        return True

    monkeypatch.setattr(cache_guard, "_tray_notice", tray)
    monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "shadow")
    invoke(router, tmp_path)
    append(log, response(164999, 1))
    assert invoke(router, tmp_path) == {"injectSteps": []}
    assert notices.empty() and hub.status()["cache_watchdog"]["ceiling"]
    monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "capsule")
    assert invoke(router, tmp_path) == {"injectSteps": []}
    assert "165.000" in notices.get(timeout=3)
    append(log, USER)
    invoke(router, tmp_path)
    append(log, response(170000, 1))
    invoke(router, tmp_path)
    append(log, response(194999, 1))
    assert invoke(router, tmp_path, hook="post_invocation") == {
        "injectSteps": [], "terminationBehavior": "",
    }
    assert "195.000" in notices.get(timeout=3)
    assert invoke(router, tmp_path) == {"injectSteps": []}
    assert notices.empty()
    advised, = hub.status()["cache_watchdog"]["ceiling"]
    assert "chuyển sang phiên mới" in advised["message"]
    assert "Fix preview" not in advised["message"]


def test_missing_tray_reports_status_and_never_sends_warning_as_error(tmp_path, log, router_env, monkeypatch):
    router, hub, _ = router_env

    def unavailable(_):
        raise OSError("no shell")

    monkeypatch.setattr(cache_guard, "_tray_notice", unavailable)
    monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "guard")
    invoke(router, tmp_path)
    append(log, response(200000, 1))
    assert invoke(router, tmp_path) == {"injectSteps": []}
    deadline = time.monotonic() + 3
    while not hub._cache_guard.status()["notifications"] and time.monotonic() < deadline:
        time.sleep(0.01)
    status = hub._cache_guard.status()
    assert status["notifications"] == {"status_only": 1}
    assert status["ceiling"][0]["recommendation"] == "switch_after_turn"


@pytest.mark.parametrize("client", ["antigravity", "antigravity-cli", "antigravity-ide"])
@pytest.mark.parametrize("layout", ["profile", "workspace"])
def test_hook_supplied_transcript_is_used_by_guard_and_genesis(tmp_path, router_env, client, layout):
    router, hub, memory = router_env
    profile = tmp_path / ".gemini"
    hub.sentinel.brain_root = profile / "antigravity" / "brain"
    repo = tmp_path / "project"
    repo.mkdir()

    def path_for(cid):
        if layout == "workspace":
            return repo / ".gemini" / client / "transcript.jsonl"
        return profile / client / "brain" / cid / LOG_SUFFIX

    def run(cid, hook="pre_invocation"):
        return router.handle_event(hook, {
            "conversationId": cid, "cwd": str(repo), "transcriptPath": str(path_for(cid)),
        }, strict_wire=True)

    path = path_for("first")
    path.parent.mkdir(parents=True)
    path.write_bytes(USER + WARM)
    run("first")
    append(path, PARTIAL)
    run("first", "post_invocation")
    key = hub.status()["cache_watchdog"]["last"]["memory_id"]
    assert "Fix preview" in memory.get_memory(key)["content"]
    resumed = path_for("resumed")
    if layout == "profile":
        resumed.parent.mkdir(parents=True)
        resumed.write_bytes(WARM)
    assert key not in str(run("resumed", "session_start"))
    new = path_for("new")
    new.parent.mkdir(parents=True, exist_ok=True)
    new.write_bytes(USER)
    assert key in str(run("new"))
    assert key not in str(run("new"))


def test_client_cursors_never_share_latches_for_the_same_cid(tmp_path, router_env, monkeypatch):
    router, hub, _ = router_env
    monkeypatch.setenv("CHIMERA_CACHE_WATCHDOG", "guard")
    profile = tmp_path / ".gemini"
    hub.sentinel.brain_root = profile / "antigravity" / "brain"
    paths = [profile / client / "brain" / "source" / LOG_SUFFIX
             for client in ("antigravity", "antigravity-cli")]

    def run(path):
        return router.handle_event("pre_invocation", {
            "conversationId": "source", "cwd": str(tmp_path), "transcriptPath": str(path),
        }, strict_wire=True)

    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_bytes(WARM)
        run(path)
    append(paths[1], ZERO + ZERO)
    assert run(paths[1])["terminationBehavior"] == "terminate"
    assert not run(paths[0]).get("terminationBehavior")
    assert run(paths[1])["terminationBehavior"] == "terminate"


def test_invalid_explicit_paths_never_fall_back_to_a_valid_default(tmp_path, log, router_env):
    router, hub, memory = router_env
    invoke(router, tmp_path)
    append(log, ZERO)
    bad_paths = [
        None, False, "", 23, "../transcript.jsonl", str(tmp_path / "outside" / "transcript.jsonl"),
        str(tmp_path / "brain" / "other" / LOG_SUFFIX), str(log.parent / "file.txt"),
        str(log.parent / ".." / "logs" / "transcript.jsonl"), "//server/share/transcript.jsonl",
    ]
    for supplied in bad_paths:
        assert router.handle_event("pre_invocation", {
            "conversationId": "source", "cwd": str(tmp_path), "transcriptPath": supplied,
        }, strict_wire=True) == {"injectSteps": []}
    status = hub.status()["cache_watchdog"]
    assert status["counts"]["invalid_path"] == len(bad_paths)
    assert str(tmp_path) not in str(status) and not memory.list_memories()
    invoke(router, tmp_path)
    assert len(memory.list_memories()) == 1


def test_hard_link_is_not_a_valid_hook_transcript(tmp_path, log):
    linked = tmp_path / "brain" / "other" / LOG_SUFFIX
    linked.parent.mkdir(parents=True)
    os.link(log, linked)
    with pytest.raises(ValueError):
        agy_quota_slayer.resolved_transcript_path(tmp_path / "brain", "other", str(tmp_path), str(linked))


def test_plugin_and_installer_register_both_invocations():
    path = Path(__file__).parents[1] / "plugins/chimera-cortex/hooks.json"
    for plugin in (json.loads(path.read_text(encoding="utf-8")),
                   _build_hooks_json(Path("plugin & space/bin/chimera-hook.exe"))):
        spec = plugin["chimera-omega-spine"]
        for event_name, handlers in spec.items():
            if event_name == "enabled":
                continue
            handler, = handlers
            command = handler.get("hooks", [handler])[0]["command"]
            assert command.replace(chr(92), "/").startswith("./bin/chimera-hook.exe ")
        for name, command in (("PreInvocation", "pre_invocation"), ("PostInvocation", "post_invocation")):
            hook, = spec[name]
            assert hook["command"].endswith(" " + command)
