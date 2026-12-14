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
def test_real_job_reaps_only_its_private_worker(tmp_path):
    import _winapi

    dotnet = Path(shutil.which("dotnet"))
    sdk = subprocess.check_output([str(dotnet), "--version"], cwd=tmp_path, text=True).strip()
    compiler = dotnet.parent / "sdk" / sdk / "Roslyn" / "bincore" / "VBCSCompiler.exe"
    if not compiler.is_file():
        pytest.skip("Roslyn server unavailable")
    cages = [IronCage(), IronCage()]
    try:
        first, second = (cage.dotnet_session() for cage in cages)
        with first.borrow("first", compiler) as a, second.borrow("second", compiler) as b:
            assert a.pipe and b.pipe and a.pipe != b.pipe and a.pid != b.pid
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
