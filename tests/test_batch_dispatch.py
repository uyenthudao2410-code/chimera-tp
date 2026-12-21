"""Exercise simultaneous callers without launching a browser or running a compiler."""
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from chimera_tp.platform.batch_policy import Limits, Pressure, configured_mode, workload
from chimera_tp.platform.batch_scheduler import BatchScheduler, Group, Task
from chimera_tp.platform.exec_batch import ExecBatchEngine

IDLE = Pressure(20, 50, 12)
HOT = Pressure(90, 94, 3)


class Recorder:
    def __init__(self, action=None):
        self.action = action
        self.lock = threading.Lock()
        self.started = []
        self.env = {}
        self.active = self.peak = 0

    def run(self, argv, **kw):
        name = argv[-1]
        with self.lock:
            self.started.append(name)
            self.env[name] = kw["env_overrides"] or {}
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.action:
                self.action(name)
            return {"ok": name != "bad", "rc": int(name == "bad"),
                    "log_path": "log-" + name, "preview": "value\0" + name}
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def pool():
    dispatcher = BatchScheduler(6, lambda: IDLE)
    yield dispatcher
    assert dispatcher.stats()["active"] == dispatcher.stats()["waiting"] == 0
    dispatcher.close()


def job(name, after=(), **kwargs):
    return {"id": name, "argv": ["tool", name], "after": after, **kwargs}


def exec_jobs(engine, jobs, **kw):
    return engine.run_batch(jobs, use_cache=False, **kw)


@pytest.mark.parametrize("mode", ["legacy", "shadow", "lab"])
def test_one_worker_and_join(mode, pool):
    rec = Recorder()
    engine = ExecBatchEngine(rec, mode=mode, scheduler=pool)
    jobs = [job("z", ["a", "b"]), job("b"), job("a"), job("c", "a", env={"OUT_a": "override"})]
    result = exec_jobs(engine, jobs, max_concurrency=1)
    assert result["jobs_ok"] == 4 and result["ok"]
    assert [j["id"] for j in result["results"]] == ["z", "b", "a", "c"]
    assert sorted(rec.started) == ["a", "b", "c", "z"] and rec.peak == 1
    assert rec.env["z"] == {"OUT_a": "valuea", "OUT_b": "valueb", "FILE_a": "log-a", "FILE_b": "log-b"}
    assert rec.env["c"]["OUT_a"] == "override"
    if mode == "shadow":
        assert pool.stats()["shadow_launches"] == 4
        assert pool.stats()["profiles"] == 4


def test_ready_child_bypasses_unrelated_blocker(pool):
    child = threading.Event()
    def launch(name):
        if name == "slow":
            assert child.wait(3), "unrelated work blocked the child"
        if name == "child":
            child.set()
    rec = Recorder(launch)
    result = exec_jobs(ExecBatchEngine(rec, mode="lab", scheduler=pool),
                       [job("slow"), job("parent"), job("child", "parent")], max_concurrency=2)
    assert result["ok"]
    assert result["waves"] == [["slow", "parent"], ["child"]]
    assert rec.started.index("child") > rec.started.index("parent")


@pytest.mark.parametrize("mode", ["legacy", "shadow", "lab"])
def test_exception_and_after_any(mode, pool):
    def launch(name):
        if name == "error":
            raise OSError("private example")
    rec = Recorder(launch)
    engine = ExecBatchEngine(rec, mode=mode, scheduler=pool)
    jobs = [job("bad"), job("error"), job("skip", "bad"), job("skip2", "skip"),
            job("finally", after_any=["skip2", "error", "bad"]), job("end", "finally")]
    result = exec_jobs(engine, jobs)
    assert result["jobs_failed"] == 2 and result["jobs_skipped"] == 2
    assert result["jobs_ok"] == 2
    assert "private example" not in str(result)
    assert rec.env["finally"]["OUT_bad"] == "valuebad"
    assert "executor_error:OSError" in rec.env["finally"]["OUT_error"]
    assert rec.started[-1] == "end"


@pytest.mark.parametrize("mode", ["legacy", "lab"])
def test_fail_fast_and_cleanup(mode, pool):
    rec = Recorder()
    result = exec_jobs(ExecBatchEngine(rec, mode=mode, scheduler=pool),
                       [job("bad"), job("never"), job("clean", after_any=["bad", "never"])],
                       max_concurrency=1, fail_fast=True)
    assert result["jobs_skipped"] == 1
    assert rec.started == ["bad", "clean"]


def test_five_distinct_projects_one_dispatcher(tmp_path, pool):
    start = threading.Barrier(5)
    rec = Recorder(lambda _: time.sleep(0.015))
    def project(n):
        root = tmp_path / str(n)
        root.mkdir()
        engine = ExecBatchEngine(rec, mode="lab", scheduler=pool)
        start.wait(timeout=4)
        return exec_jobs(engine, [job(f"p{n}_{i}") for i in range(4)], cwd=root)
    with ThreadPoolExecutor(5) as clients:
        results = list(clients.map(project, range(5)))
    assert all(result["ok"] for result in results)
    assert len(set(rec.started)) == len(rec.started) == 20
    assert 1 < rec.peak <= 6
    assert pool.stats()["profiles"] == 20
    assert all("queue_ms" in out for batch in results for out in batch["results"])


def test_real_admission_and_fairness():
    pool = BatchScheduler(1, lambda: HOT)
    first = threading.Event()
    go = threading.Event()
    order = []
    def send(project, label):
        group = Group(project, 1)
        def body():
            order.append(label)
            if label == 1:
                first.set()
                assert go.wait(4)
            return {"ok": True}
        return pool.submit(Task(group, project, "heavy", body))

    futures = [send(b"A", 1)]
    assert first.wait(3)
    futures.extend([send(b"A", 2), send(b"A", 3), send(b"B", 4), send(b"C", 5)])
    go.set()
    for future in futures:
        assert future.result(timeout=4)["ok"]
    pool.close()
    assert order == [1, 4, 5, 2, 3]


def test_read_is_not_blocked_by_second_build():
    pool = BatchScheduler(6, lambda: HOT)
    unlock = threading.Event()
    def work(name):
        if name == "first":
            assert unlock.wait(3)
        elif name == "lookup":
            unlock.set()
    rec = Recorder(work)
    engine = ExecBatchEngine(rec, mode="lab", scheduler=pool)
    jobs = [job("first", argv=["cargo", "first"]), job("next", argv=["cmake", "next"]),
            job("lookup", argv=["git", "status", "lookup"])]
    result = exec_jobs(engine, jobs)
    assert result["ok"] and pool.stats()["peak_heavy"] == 1
    assert rec.started.index("next") > rec.started.index("lookup")
    pool.close()


def test_seeded_graph_equivalence(pool):
    rng = random.Random(4891)
    for _ in range(60):
        count = rng.randrange(2, 17)
        ids = ["bad", *[f"k{i}" for i in range(1, count)]]
        jobs = []
        for i, name in enumerate(ids):
            deps = [dep for dep in ids[:i] if rng.random() < 0.3]
            jobs.append(job(name, deps[::2], after_any=deps[1::2]))
        rng.shuffle(jobs)
        observations = []
        for mode in ("legacy", "lab"):
            rec = Recorder()
            result = exec_jobs(ExecBatchEngine(rec, mode=mode, scheduler=pool), jobs,
                               max_concurrency=rng.randint(1, 4))
            assert len(result["results"]) == count
            assert len(rec.started) == len(set(rec.started))
            observations.append((result["summary"], rec.env))
        assert observations[0] == observations[1]


def test_opt_in_only(monkeypatch):
    for value in ("", "active", "new", "1"):
        monkeypatch.setenv("CHIMERA_BATCH_MODE", value)
        assert configured_mode() == "legacy"
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    engine = ExecBatchEngine(Recorder())
    assert engine.scheduler is ExecBatchEngine(Recorder()).scheduler
    assert engine.scheduler.stats()["scope"] == "daemon_process"


def test_policy():
    assert workload(["C:/App/dotnet.exe", "build"]) == "heavy"
    assert workload(["python", "-m", "pytest", "-q"]) == "heavy"
    assert workload(["python", "-m", "pytest", "tests/unit.py"]) == "compute"
    assert workload(["npx", "playwright", "test"]) == "browser"
    assert Limits.for_host(12, HOT).heavy == 1
    assert Pressure().level == "unknown"
    assert Pressure(52, 91, 12).level == "high"
    assert Pressure(52, 65, 2).level == "high"
    assert Pressure(67, 65, 6).level == "busy"


def test_skip_propagation_does_not_wait_for_slow_sibling(pool):
    permit = threading.Event()
    def run(name):
        if name == "slow":
            assert permit.wait(2), "cleanup blocked by sibling"
        if name == "clean":
            permit.set()
    rec = Recorder(run)
    engine = ExecBatchEngine(rec, mode="lab", scheduler=pool)
    jobs = [job("slow"), job("bad"), job("never", "bad"),
            job("clean", after_any="never", argv=["git", "status", "clean"])]
    result = exec_jobs(engine, jobs)
    assert result["jobs_failed"] == 1 and result["jobs_skipped"] == 1
    assert result["results"][0]["ok"] and result["results"][-1]["ok"]


def test_foreground_stream_gives_build_a_turn():
    pool = BatchScheduler(1, lambda: HOT)
    start = threading.Event()
    release = threading.Event()
    order = []
    def launch(label):
        order.append(label)
        if label == "first":
            start.set()
            assert release.wait(3)
        return {"ok": True}
    def send(label, kind):
        task = Task(Group(label.encode(), 1), b"job", kind, lambda: launch(label))
        return pool.submit(task)
    first = send("first", "compute")
    assert start.wait(timeout=4)
    jobs = [send(str(n), "light") for n in range(12)]
    build = send("build", "heavy")
    release.set()
    for future in [first, build, *jobs]:
        assert future.result(timeout=4)["ok"]
    assert order.index("build") <= 4
    pool.close()


def test_prewarm_yield_callback_can_query_scheduler():
    pool = BatchScheduler(1, lambda: HOT)
    released = threading.Event()
    def observed(future):
        assert pool.stats()["prewarm_yields"] == 1
        assert str(future.exception()) == "prewarm_yielded"
        released.set()
    task = Task(Group(b"bg", 1, True), b"warm", "heavy", lambda: pytest.fail())
    task.result.add_done_callback(observed)
    pool.submit(task)
    assert released.is_set()
    pool.close()


def test_bad_root_and_dependency_type_do_not_launch(pool, tmp_path):
    rec = Recorder()
    engine = ExecBatchEngine(rec, mode="lab", scheduler=pool)
    assert not exec_jobs(engine, [job("outside")], cwd=tmp_path, confine_root=tmp_path / "inside")["ok"]
    assert not exec_jobs(engine, [job("bad_dep", after=4)])["ok"]
    assert not rec.started


def test_invalid_graph_does_not_launch(pool):
    rec = Recorder()
    engine = ExecBatchEngine(rec, mode="lab", scheduler=pool)
    for jobs in ([job("a", "b"), job("b", "a")], [job("a"), job("A")],
                 [job("a", "missing")], [job("bad", after_any="bad")]):
        assert not exec_jobs(engine, jobs)["ok"]
    assert not rec.started


def test_nested_verifier_uses_current_slot_and_releases_on_exception(tmp_path):
    pool = BatchScheduler(1, lambda: HOT)
    try:
        def child():
            return pool.run_local(tmp_path, ["pytest"], lambda: {"ok": True}, heavy=True)
        assert pool.run_local(tmp_path, ["pytest"], child, heavy=True)["ok"]
        with pytest.raises(OSError):
            pool.run_local(tmp_path, ["pytest"], lambda: (_ for _ in ()).throw(OSError("test")))
        assert pool.stats()["active"] == 0 and pool.stats()["finished"] == 2
    finally:
        pool.close()


@pytest.mark.parametrize(("sample", "expected"), [
    (Pressure(35, 63, 11), (12, 7, 2)),
    (Pressure(83, 93, 6), (12, 5, 1)),
    (Pressure(50, 96, 9), (5, 2, 1)),
    (Pressure(50, 70, 2.5), (5, 2, 1)),
])
def test_five_project_admission_at_memory_boundaries(sample, expected):
    pool = BatchScheduler(12, lambda: sample)
    release = threading.Event()

    def work():
        assert release.wait(5)
        return {"ok": True}

    try:
        groups = [Group(bytes([i]), 4) for i in range(5)]
        kinds = ["heavy", "compute", "compute", "light", "light"]
        jobs = [(kind, pool.submit(Task(g, bytes([i]), kind, work)))
                for i, kind in enumerate(kinds) for g in groups]
        active = [kind for kind, future in jobs if future.running()]
        assert (len(active), len(active) - active.count("light"), active.count("heavy")) == expected
        release.set()
        assert all(f.result(timeout=5)["ok"] for _, f in jobs)
        stats = pool.stats()
        assert stats["submitted"] == stats["finished"] == 25
        assert stats["waiting"] == stats["active"] == 0
    finally:
        release.set()
        pool.close()


def test_capacity_rejects_only_overflow_and_bounds_estimate_history():
    pool = BatchScheduler(1, lambda: IDLE)
    release = threading.Event()
    group = Group(b"project", 1)

    def work():
        assert release.wait(7)
        return {"ok": True}

    try:
        futures = [pool.submit(Task(group, str(i).encode(), "compute", work)) for i in range(514)]
        assert pool.stats()["waiting"] == 512
        with pytest.raises(RuntimeError, match="queue_full"):
            futures[-1].result(timeout=1)
        release.set()
        assert all(f.result(timeout=5)["ok"] for f in futures[:-1])
        stats = pool.stats()
        assert stats["submitted"] == stats["finished"] == 513
        assert stats["rejected"] == 1 and stats["profiles"] == 512
        assert stats["active"] == stats["waiting"] == 0
    finally:
        release.set()
        pool.close()


def test_pressure_change_finishes_in_flight_work_and_holds_new_builds():
    pressure = [IDLE]
    pool = BatchScheduler(6, lambda: pressure[0])
    release = threading.Event()
    both = threading.Barrier(3)
    def build():
        both.wait(timeout=4)
        assert release.wait(4)
        return {"ok": True}

    try:
        first = [pool.submit(Task(Group(bytes([i]), 1), b"build", "heavy", build)) for i in range(2)]
        both.wait(timeout=4)
        pressure[0] = HOT
        queued = pool.submit(Task(Group(b"other", 1), b"test", "heavy", lambda: {"ok": True}))
        quick = pool.submit(Task(Group(b"read", 1), b"read", "light", lambda: {"ok": True}))
        assert quick.result(timeout=2)["ok"] and not queued.running()
        assert pool.stats()["active"] == 2
        release.set()
        for f in first + [queued]:
            assert f.result(timeout=3)["ok"]
        assert pool.stats()["active"] == 0
    finally:
        release.set()
        pool.close()
