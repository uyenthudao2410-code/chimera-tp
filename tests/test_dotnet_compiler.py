"""A private server is an optimization. It never owns the test result."""
import itertools
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from chimera_tp.omega_spine.dotnet_compiler import CompilerSession
from chimera_tp.omega_spine.iron_cage import IronCage


class Worker:
    pids = itertools.count(10)

    def __init__(self, cage, executable):
        self.done = threading.Event()
        self.pid = next(self.pids)
        self.pipe = "test" + str(self.pid)

    def alive(self):
        return not self.done.is_set()

    def close(self):
        self.done.set()


def test_exclusive_and_keyed_lifetime():
    session = CompilerSession(None, factory=Worker)
    try:
        with session.borrow("one", None) as first:
            assert first.pipe and not first.reused and not session.reap_idle(0)
            with session.borrow("two", None) as contender:
                assert not contender.pipe and not contender.previous
            first.verified_build = "graph"
        with session.borrow("one", None) as reused:
            assert reused.reused and reused.previous == "graph" and reused.pid == first.pid
            assert not session.reap_idle(0)
            reused.verified_build = "verified"
        original = session._worker
        with session.borrow("two", None) as other:
            assert original.done.is_set()
            assert other.pid != first.pid and other.previous is None
            other.verified_build = "verified"
        assert session.reap_idle(0)
        assert session._receipt is None
    finally:
        session.close()


def test_worker_exit_and_verification_timeout():
    session = CompilerSession(None, factory=Worker)
    with session.borrow("one", None) as first:
        first.verified_build = "graph"
    session._worker.close()
    with pytest.raises(TimeoutError):
        with session.borrow("one", None) as next_lease:
            current = session._worker
            assert next_lease.pid != first.pid and not next_lease.reused
            next_lease.verified_build = "discard"
            raise TimeoutError
    assert current.done.is_set() and session._receipt is None
    with session.borrow("one", None) as missing_build:
        assert not missing_build.reused
    assert session._worker is None
    session.close()


def test_no_job_no_shared_compiler():
    def unavailable(*args):
        raise OSError("no job")

    session = CompilerSession(None, factory=unavailable)
    with session.borrow("one", None) as lease:
        assert not lease.pipe and not lease.pid
    session.close()


def test_idle_expiry_and_close_while_in_use():
    cage = IronCage()
    assert cage._dotnet_session is None
    session = cage.dotnet_session()
    assert session is cage.dotnet_session()
    session._factory = Worker
    session._idle_s = 0.04
    with session.borrow("repo", None) as lease:
        old = session._worker
        lease.verified_build = "ok"
    assert old.done.wait(2)
    with session.borrow("repo", None) as lease:
        assert not lease.reused
        current = session._worker
        cage.close()
        lease.verified_build = "too late"
    assert current.done.is_set() and not session._receipt
    with session.borrow("repo", None) as lease:
        assert not lease.pipe
    with pytest.raises(RuntimeError, match="closed"):
        cage.dotnet_session()
    cage.close()


@pytest.mark.skipif(os.name != "nt" or not shutil.which("dotnet"), reason="Windows SDK")
@pytest.mark.parametrize("detached", [None, "0", "1"])
def test_real_job_reaps_only_its_private_worker(tmp_path, monkeypatch, detached):
    import _winapi

    dotnet = Path(shutil.which("dotnet"))
    sdk = subprocess.check_output([str(dotnet), "--version"], cwd=tmp_path, text=True).strip()
    compiler = dotnet.parent / "sdk" / sdk / "Roslyn" / "bincore" / "VBCSCompiler.exe"
    if not compiler.is_file():
        pytest.skip("Roslyn server unavailable")
    if detached is None:
        monkeypatch.delenv("CHIMERA_DOTNET_DETACHED", raising=False)
    else:
        monkeypatch.setenv("CHIMERA_DOTNET_DETACHED", detached)
    flags = []
    start = subprocess.Popen

    def track(args, **kwargs):
        if args[0] == str(compiler):
            flags.append(kwargs["creationflags"])
        return start(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", track)
    cages = [IronCage(), IronCage()]
    try:
        first, second = (cage.dotnet_session() for cage in cages)
        with first.borrow("first", compiler) as a, second.borrow("second", compiler) as b:
            assert a.pipe and b.pipe and a.pipe != b.pipe and a.pid != b.pid
            expected = subprocess.CREATE_NO_WINDOW if detached == "0" else subprocess.DETACHED_PROCESS
            assert flags == [expected, expected]
            a.verified_build = b.verified_build = "ok"
            one, other = first._worker.process, second._worker.process
        assert first.reap_idle(0) and one.poll() is not None
        # A cached Popen return code can precede actual process exit.
        assert _winapi.WaitForSingleObject(one._handle, 0) == _winapi.WAIT_OBJECT_0
        assert other.poll() is None
        cages[1].close()
        assert other.poll() is not None
        assert _winapi.WaitForSingleObject(other._handle, 0) == _winapi.WAIT_OBJECT_0
    finally:
        for cage in cages:
            cage.close()


def test_sdk_hint_requires_live_verified_idle_lease():
    session = CompilerSession(None, factory=Worker)
    try:
        assert session.verified_key() is None
        with session.borrow("one", None) as lease:
            lease.verified_build = "proof"
            assert session.verified_key() is None
        assert session.verified_key() == "one"
        with session.borrow("one", None) as lease:
            assert lease.reused and session.verified_key() is None
            lease.verified_build = "replacement"
        session._worker.close()
        assert session.verified_key() is None
        with session.borrow("one", None) as retry:
            assert not retry.reused
        assert session.verified_key() is None
    finally:
        session.close()


@pytest.mark.parametrize("name,relative,eligible", [
    ("dotnet.exe", True, True), ("vbcscompiler.exe", True, True),
    ("dotnet.exe", False, False), ("vbcscompiler.exe", False, False),
    ("other.exe", True, False), ("code.exe", True, False),
])
def test_sweep_needs_both_name_and_parent(name, relative, eligible):
    from chimera_tp.omega_spine import iron_cage as ic

    targets = set(ic._DEFAULT_WORKER_TARGETS) | {"code.exe"}
    owner = os.getpid()
    assert ic._sweep_candidate(owner + 99, owner if relative else owner + 1, name, targets) is eligible
    assert not ic._sweep_candidate(owner, owner, name, targets)
    assert not ic._sweep_candidate(owner + 99, owner, name, set())


def test_linux_children_filters_stale_and_unrelated_pids(tmp_path):
    from chimera_tp.omega_spine import iron_cage as ic

    for thread, children in [("20", "23 24 26"), ("21", "24 25"), ("22", "")]:
        task = tmp_path / "self/task" / thread
        task.mkdir(parents=True)
        (task / "children").write_text(children, encoding="ascii")
    for child, ppid in [(23, os.getpid()), (24, os.getpid() + 1), (25, "malformed")]:
        folder = tmp_path / str(child)
        folder.mkdir()
        (folder / "status").write_text(f"Name:\tDotnet\nPPid:\t{ppid}\n", encoding="ascii")
    assert ic._linux_children(tmp_path) == {23, 24, 25, 26}
    assert ic._linux_child_name(23, tmp_path) == "dotnet"
    assert all(not ic._linux_child_name(pid, tmp_path) for pid in (24, 25, 26))
    assert ic._linux_children(tmp_path / "absent") == set()


def test_linux_sweep_checks_parent_again_and_skips_other_workers(monkeypatch):
    from chimera_tp.omega_spine import iron_cage as ic

    cage = IronCage()
    names = {101: ["dotnet", "dotnet"], 102: ["dotnet", ""], 103: ["other"], 104: [""]}
    calls = []
    monkeypatch.setattr(ic, "_IS_WIN", False)
    monkeypatch.setattr(ic, "_linux_children", lambda: list(names))
    monkeypatch.setattr(ic, "_linux_child_name", lambda pid: names[pid].pop(0))
    monkeypatch.setattr(cage, "cage_worker_pid", lambda pid, **kw: calls.append(pid) or {"ok": True})
    monkeypatch.setattr(ic.os, "getpid", lambda: 50)
    try:
        result = cage.cage_sweep_agent_children()
        assert result["scanned"] == 4 and result["caged_now_count"] == 1 and calls == [101]
    finally:
        cage.close()


@pytest.mark.skipif(os.name != "nt", reason="Win32 Job Object")
def test_another_cage_cannot_reclassify_a_private_job(tmp_path):
    import sys
    import time
    import psutil
    from chimera_tp.omega_spine import iron_cage as ic

    job = ic._create_cpu_rate_job(100, kill_on_close=True)
    assert job
    cage = IronCage()
    try:
        with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], cwd=tmp_path,
                              stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as owned:
            try:
                handle = int(owned._handle)
                assert ic._KERNEL32.AssignProcessToJobObject(job, handle)
                cutoff = time.time_ns() // 100 + 116_444_736_000_000_000 + 30_000_000
                assert not ic._unmanaged_child(handle, cutoff)
                before = psutil.Process(owned.pid).nice()
                response = cage.cage_worker_pid(owned.pid, sweep_ticks=cutoff)
                assert response["fallback_noop"] and not response["ok"]
                assert psutil.Process(owned.pid).nice() == before
                assert not ic._unmanaged_child(handle, ic._creation_ticks(handle))
            finally:
                owned.stdin.close()
    finally:
        ic._KERNEL32.CloseHandle(job)
        cage.close()
