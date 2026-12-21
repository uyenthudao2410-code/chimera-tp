"""Prove exactly which jobs may be skipped and under which input contract."""
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from chimera_tp.platform import batch_scheduler
from chimera_tp.platform.batch_policy import Pressure
from chimera_tp.platform.batch_scheduler import BatchScheduler
from chimera_tp.platform.exec_batch import ExecBatchEngine


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    scheduler = BatchScheduler(8, lambda: Pressure(40, 50, 12))
    monkeypatch.setattr(batch_scheduler, "shared_scheduler", lambda: scheduler)
    yield scheduler
    scheduler.close()


def scan(file="source.py", **kwargs):
    job = {"id": "read", "argv": [sys.executable, "-I", "-B", "-S", "-c", "print('example')"],
           "complete_inputs": [file], "cacheable": True, "toolchain_id": "v1"}
    return {**job, **kwargs}


def ok(text="value"):
    return {"ok": True, "rc": 0, "preview": text}


def test_mixed_dag_exact_inputs_force_and_disabled_cache(pool, tmp_path, monkeypatch):
    source = tmp_path / "source.py"
    source.write_text("v = 5")
    runner = Mock()
    runner.run.return_value = ok()
    engine = ExecBatchEngine(runner)
    jobs = [{"id": "always", "argv": ["git", "rev-parse", "HEAD"]}, scan(after="always")]
    def execute(**kwargs):
        response = engine.run_batch(jobs, cwd=tmp_path, **kwargs)
        assert response["ok"] and not response["cache_hit"]
        return response["results"][1].get("reuse")

    assert execute() == "executed"
    (tmp_path / "unrelated").write_text("1")
    assert execute() == "hit" and runner.run.call_count == 3
    check = source.stat().st_mtime_ns
    source.write_text("v = 6")
    os.utime(source, ns=(check, check))
    assert execute() == "executed"
    assert execute() == "hit"
    assert execute(force=True) == "executed"
    assert execute(use_cache=False) is None
    jobs[1]["toolchain_id"] = "v2"
    assert execute() == "executed"
    jobs[1]["stdin_text"] = "changed"
    assert execute() == "executed"
    jobs[1]["env"] = {"OPTION": "on"}
    assert execute() == "executed"
    monkeypatch.setenv("INHERITED_FOR_RECEIPT", "updated")
    assert execute() == "executed"
    runner.run.return_value = ok("changed")
    assert execute() == "executed"  # OUT_always changed


def test_success_is_scoped_to_cwd_and_mutable_caller_data_never_shared(pool, tmp_path):
    runner = Mock()
    runner.run.return_value = ok()
    engine = ExecBatchEngine(runner)
    for name in ["a", "b"]:
        root = tmp_path / name
        root.mkdir()
        (root / "source.py").write_text("x=42")
        row = engine.run_batch([scan()], cwd=root)["results"][0]
        assert row["reuse"] == "executed"
        row["job_receipt"].clear()
        cached = engine.run_batch([scan()], cwd=root)["results"][0]
        assert cached["reuse"] == "hit" and cached["job_receipt"]["reusable"]
    assert runner.run.call_count == 2


@pytest.mark.parametrize("file", ["missing.txt", "../outside.txt", ".", ".git", "C:relative", "dir", "x\x00y"])
def test_ambiguous_inputs_cannot_authorize_reuse(pool, tmp_path, file):
    root = tmp_path / "repo"
    root.mkdir()
    (tmp_path / "outside.txt").write_text("alpha")
    (root / "dir").mkdir()
    runner = Mock()
    runner.run.return_value = ok()
    engine = ExecBatchEngine(runner)
    for _ in range(2):
        row = engine.run_batch([scan(file)], cwd=root)["results"][0]
        assert row["reuse"] == "bypassed" and not row["job_receipt"]["reusable"]
    assert runner.run.call_count == 2


def test_bad_declarations_rejected_before_execution(pool, tmp_path):
    direct = Mock()
    engine = ExecBatchEngine(direct)
    for spec in [scan(cacheable=False), scan(complete_inputs=[]), scan(complete_inputs="source.py"),
                 scan(complete_inputs=[False]), scan(complete_inputs=["a"] * 257)]:
        assert engine.run_batch([spec], cwd=tmp_path)["error"] == "invalid_complete_inputs:read"
    assert not direct.run.called


@pytest.mark.parametrize("argv", [
    ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "status"],
    ["git.exe", "-C", ".", "commit"],
    ["git", "rev-parse", "--verify", "HEAD"],
    ["git-receive-pack", "example"],
    [sys.executable, "-I", "-B", "-S", "-c", "p.write_text('x')"],
])
def test_dynamic_state_cannot_be_covered_by_a_file_list(argv, pool, tmp_path):
    direct = Mock()
    direct.run.return_value = ok()
    engine = ExecBatchEngine(direct)
    spec = scan(argv=argv)
    assert engine.run_batch([spec], cwd=tmp_path)["error"] == "invalid_complete_inputs:read"
    spec.pop("complete_inputs")
    assert not engine.prewarm_batch([spec], cwd=tmp_path)["scheduled"]
    assert not direct.run.called
    for _ in range(2):
        assert not engine.run_batch([spec], cwd=tmp_path)["cache_hit"]
    assert direct.run.call_count == 2


def test_unstable_read_fails_and_invalidates_downstream(pool, tmp_path):
    source = tmp_path / "source.py"
    source.write_text("x=2")
    def mutate(*args, **kwargs):
        source.write_text("x=3")
        return ok()
    runner = Mock()
    runner.run.side_effect = mutate
    engine = ExecBatchEngine(runner)
    response = engine.run_batch([scan(), {"id": "next", "argv": ["build"], "after": "read"}], cwd=tmp_path)
    assert not response["ok"]
    assert response["results"][0]["error"] == "inputs_changed"
    assert response["jobs_skipped"] == 1 and not engine.stats()["declared"]["entries"]


def test_join_in_mixed_dag_avoids_duplicate_work(pool, tmp_path):
    first = threading.Event()
    go = threading.Event()
    (tmp_path / "source.py").write_text("x=1")
    def read(*args, **kw):
        first.set()
        assert go.wait(timeout=5)
        return ok("shared")

    runner = Mock()
    runner.run.side_effect = read
    engine = ExecBatchEngine(runner)
    jobs = [scan(), scan(id="again")]
    with ThreadPoolExecutor(1) as callers:
        future = callers.submit(engine.run_batch, jobs, cwd=tmp_path)
        assert first.wait(3)
        go.set()
        results = future.result(timeout=5)["results"]
    assert [r["id"] for r in results] == ["read", "again"]
    assert [r["preview"] for r in results] == ["shared", "shared"]
    assert runner.run.call_count == 1


def test_receipt_failure_timeout_oversized_and_partial_output(pool, tmp_path):
    (tmp_path / "source.py").write_text("x=3")
    direct = Mock()
    engine = ExecBatchEngine(direct)
    for extra in ({"ok": False}, {"timed_out": True}, {"pipe_detached": True},
                  {"log_path": "tmp.log"}, {"preview": "x" * 8300}):
        direct.run.return_value = {**ok(), **extra}
        assert engine.run_batch([scan()], cwd=tmp_path)["results"][0]["reuse"] == "uncached"
    assert not engine.stats()["declared"]["entries"]


def test_placement_respects_current_peer_denial_and_route(pool, tmp_path, monkeypatch):
    from chimera_tp.platform import build_placement as placement, build_snapshot, work_admission
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "source.py").write_text("x=8")
    rows = []
    for i in range(5):
        for site in (["local", "svhome"] if i % 2 == 0 else ["svhome", "local"]):
            rows.append({"site": site, "pair": i + 1, "wall_ms": 35 if site == "svhome" else 80,
                         "attempt_id": f"{site}-{i}", "ssh_route": "phantom_ssh",
                         "state": "completed", "delivery": "executed", "artifacts": {"out": ["hash", 7]}})
    path = tmp_path / "placement.json"
    path.write_text(json.dumps({
        "schema": placement.SCHEMA, "state": "measured", "profile_id": "unit-test",
        "snapshot": build_snapshot.capture(repo)["digest"], "completed_at": time.time(),
        "pairs_requested": 5, "trials": rows, "comparison": placement._choose(rows, 5),
        "spec": placement._combination(repo, "win", "linux", "svhome", "env", ["out"], 15),
        "runtime_sha256": placement._runtime(),
    }))
    submit = Mock()
    guard = Mock(return_value={"accepted": False, "reason": "disk_reserve", "transport_ok": True})
    monkeypatch.setattr(work_admission, "peer_assessment", guard)
    monkeypatch.setattr(placement, "_submit", submit)
    assert placement.use(path, "env")["state"] == "planned" and not guard.called
    refusal = placement.use(path, "env", execute=True)
    assert refusal["state"] == "deferred" and refusal["reason"] == "disk_reserve"
    guard.return_value = {"accepted": True, "transport_ok": True, "ssh_route": "ssh_alias"}
    assert placement.use(path, "env", execute=True)["error"] == "placement_ssh_route_changed"
    assert not submit.called
    guard.return_value["ssh_route"] = "phantom_ssh"
    submit.return_value = {"ok": False, "state": "deferred", "error": "guest_slot_busy"}
    assert placement.use(path, "env", execute=True)["error"] == "guest_slot_busy"
    assert submit.call_count == 1
