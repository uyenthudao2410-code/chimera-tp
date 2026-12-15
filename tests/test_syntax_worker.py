"""The compiler may be reused. Results and workspace state may not."""
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from chimera_tp.omega_spine import contract_gate
from chimera_tp.platform import syntax_worker as workers


@pytest.fixture
def compiler(monkeypatch):
    from chimera_tp.platform import peer_guard

    if sys.platform.startswith("linux") and peer_guard.in_verified_slot():
        # Inspect the real lease-owned compiler and preserve isolation between
        # probes sharing this lease. The process-global worker must stay idle.
        with peer_guard.slot_resource(workers.SyntaxWorker) as worker:
            assert worker is not workers._worker
            worker.close()
            for key in ("max_jobs", "retire_mib", "idle_s", "timeout_s"):
                monkeypatch.setattr(worker, key, getattr(worker, key))
            worker.idle_s = 4
    else:
        worker = workers.SyntaxWorker(idle_s=4)
        monkeypatch.setattr(workers, "_worker", worker)
    try:
        yield worker
    finally:
        worker.close()


def syntax(line):
    return contract_gate.python_syntax("# coding test\n" * 3000 + line + "\n", "lớn.py")


def test_burst_rechecks_each_edit_without_executing_source(compiler, tmp_path):
    marker = tmp_path / "not-created"
    one = syntax(f"open({str(marker)!r}, 'w').close()")
    assert one["ok"] and one["isolated"] and not marker.exists()
    two = syntax("return 1")
    three = syntax("x = 1234")
    assert not two["ok"] and three["ok"]
    assert two["diagnostics"][0]["line"] == 3001
    assert two["diagnostics"][0]["file"] == "lớn.py"
    assert len({v["worker"]["pid"] for v in (one, two, three)}) == 1
    assert [v["worker"]["reused"] for v in (one, two, three)] == [False, True, True]
    assert contract_gate.python_syntax("x = 1", "short.py")["ok"]


def test_dead_worker_is_replaced_and_worker_is_reaped_at_limit(compiler):
    compiler.max_jobs = 2
    assert syntax("x = 1")["ok"]
    old = compiler._proc
    old.kill()
    old.wait(timeout=4)
    assert not syntax("def !")["ok"]
    new = compiler._proc
    assert new is not old
    assert syntax("x = 2")["ok"]
    assert new.poll() is not None and compiler._proc is None


def test_memory_retirement_and_idle_shutdown(compiler):
    compiler.retire_mib = 0
    assert syntax("x = 1")["ok"] and compiler._proc is None
    compiler.retire_mib = 128
    compiler.idle_s = 0.15
    assert syntax("v = 0")["ok"]
    proc = compiler._proc
    end = time.monotonic() + 4
    while compiler._proc is not None and time.monotonic() < end:
        time.sleep(.03)
    assert compiler._proc is None
    assert proc.wait(timeout=2) is not None


def test_concurrent_requests_cannot_receive_another_reply(compiler):
    samples = ["value = 0", "value = +", "value = 1", "value = !"] * 3
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(syntax, samples))
    assert [r["ok"] for r in results] == [True, False, True, False] * 3
    assert sorted(r["worker"]["serial"] for r in results) == list(range(1, 13))


def test_timeout_fails_closed_then_next_request_recovers(compiler, monkeypatch):
    compiler.timeout_s = .15
    def unresponsive():
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", "import time; time.sleep(10)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    with monkeypatch.context() as patch:
        patch.setattr(compiler, "_open", unresponsive)
        result = syntax("value = 3")
        assert not result["ok"] and result["diagnostics"][0]["code"] == "PY_WORKER"
        assert compiler._proc is None
    compiler.timeout_s = 5
    assert syntax("value = 5")["ok"]


def test_contract_worker_never_overlaps_the_idle_compiler(compiler, tmp_path, monkeypatch):
    content = "# comment\n" * 3100 + "x = 1\n"
    assert contract_gate.python_syntax(content, "sample.py")["ok"]
    proc = compiler._proc
    assert proc is not None
    original = subprocess.run
    launched = []

    def run(*args, **kwargs):
        assert proc.poll() is not None and compiler._proc is None
        launched.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    result = contract_gate.check_python_contracts(tmp_path, {"sample.py": content})
    assert launched and result["ok"] and result["isolated"]


def test_child_exit_after_parent_closes_stdin(tmp_path: Path):
    with subprocess.Popen([sys.executable, "-I", "-S", "-B", workers.__file__],
                          cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        proc.communicate(timeout=5)
        assert proc.returncode == 0


def test_worker_never_outlives_the_receiver_lease(monkeypatch, tmp_path):
    import contextlib
    import contextvars
    from chimera_tp.platform import peer_guard as guard

    monkeypatch.setattr(guard, "_slot", lambda root: contextlib.nullcontext(None))
    monkeypatch.setattr(guard, "_receiver_policy", lambda directory, request: {})
    monkeypatch.setattr(guard, "_snapshot", lambda cfg, root: {"limits": {"cpu_quota_pct": 75.0}})
    monkeypatch.setattr(guard, "_decision", lambda cfg, health, require_limits: None)
    with guard.reserve(tmp_path):
        assert guard.verified_cpu_quota_pct() == 75.0
        stale = contextvars.copy_context()
        with guard.slot_resource(workers.SyntaxWorker) as worker:
            response = worker.request("x=1", "sample.py")
            proc = worker._proc
        with guard.slot_resource(workers.SyntaxWorker) as again:
            assert again is worker and response["worker"]["pid"] == proc.pid
    assert proc.poll() is not None
    assert not stale.run(guard.in_verified_slot)
    assert stale.run(guard.verified_cpu_quota_pct) is None
    with pytest.raises(guard.AdmissionDeferred):
        stale.run(guard.slot_resource(workers.SyntaxWorker).__enter__)


@pytest.mark.parametrize("large", [False, True])
def test_contract_walk_preserves_scopes_returns_and_overrides(tmp_path, large):
    code = """
import urllib.request

class Parent:
    def update(self, old): pass

class Session(Parent):
    def update(self, fresh):
        def nested():
            return self
        return fresh

    def configure(self):
        try:
            return self
        finally:
            pass

    def result(self, flag):
        try:
            match flag:
                case 1:
                    return {"value": 1}
                case _:
                    return {"other": 2}
        except Exception:
            return {"error": True}

def items():
    rows = []
    rows.append({"count": 7})
    return rows[:4]

s = Session().configure()
s.update(fresh=1)
s.update(old=1)
x = Session().update(1)
x.arbitrary()
s.unknown()
payload = s.result(1)
payload.get("other")
payload.get("error")
payload.get("valu")
entries = items()
for row in entries:
    row.get("coun")
urllib.parse.quote("test")
"""
    if large:
        code += "#" * 26000
    result = contract_gate.check_python_contracts(tmp_path, {"main.py": code})
    assert bool(result.get("isolated")) == large
    codes = sorted(item["code"] for item in result["diagnostics"])
    assert codes == ["INVALID_KWARG", "MISSING_METHOD", "MISSING_SUBMODULE_IMPORT",
                     "SUSPECT_DICT_KEY", "SUSPECT_DICT_KEY"]
    corrected = (code.replace("update(old=", "update(fresh=").replace("s.unknown()", "s.configure()")
                 .replace('"valu"', '"value"').replace('"coun"', '"count"')
                 .replace("import urllib.request", "import urllib.parse"))
    good = contract_gate.check_python_contracts(tmp_path, {"main.py": corrected})
    assert good["ok"] and not good["diagnostics"]


def test_mismatched_reply_is_rejected_and_reaped(compiler, monkeypatch):
    def broken():
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-c",
             'import sys;sys.stdin.readline();print(\'{"ok":true,"worker":{"serial":0,"pid":0}}\')'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    monkeypatch.setattr(compiler, "_open", broken)
    result = syntax("return 1")
    assert not result["ok"] and result["diagnostics"][0]["code"] == "PY_WORKER"
    assert compiler._proc is None
