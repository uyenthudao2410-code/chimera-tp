"""Cache receipts must describe the actual inputs seen by a verifier."""
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.platform.agent_probe import AtomicCommitVerifyEngine, TokenDietCompactor

MODE = "CHIMERA_LOCAL_FIXTURE_MODE"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    (root / "subject.py").write_text("number = 7\n", encoding="utf-8")
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        yield root, rt
    finally:
        rt.close()


def verify(workspace, **options):
    root, rt = workspace
    args = dict(repo=str(root), changed_files=["subject.py"], offload="local", auto_harvest=False)
    args.update(options)
    return rt.mcp.call_tool("chimera_commit_verify", args)


def executable(root, code):
    (root / "check.py").write_text(code, encoding="utf-8")
    return [sys.executable, "-I", "-B", "-S", "check.py"]


def test_only_environment_changes(workspace, monkeypatch):
    root, _ = workspace
    cmd = executable(root, f"import os, sys\nsys.exit(0 if os.getenv('{MODE}') == 'green' else 1)\n")
    observed = []
    for value, force in [("green", False), ("green", False), ("red", False), ("red", True),
                         ("green", False), ("green", True)]:
        monkeypatch.setenv(MODE, value)
        r = verify(workspace, cmd=cmd, force=force, cacheable=True)
        observed.append((r["ok"], r["cache_hit"]))
    assert [x[0] for x in observed] == [True, True, False, False, True, True]
    assert observed[1][1] and not observed[2][1] and not observed[-1][1]
    assert "green" not in json.dumps(r.get("receipt"))


def test_non_deterministic_command_runs_each_time(workspace, tmp_path):
    root, _ = workspace
    flag = tmp_path / "external.txt"
    flag.write_text("1")
    cmd = executable(root, f"from pathlib import Path\nassert Path({str(flag)!r}).read_text() == '1'\n")
    assert verify(workspace, cmd=cmd)["ok"]
    flag.write_text("0")
    assert not verify(workspace, cmd=cmd)["ok"]


def test_postcheck_does_not_publish_a_racing_receipt(workspace, monkeypatch):
    root, rt = workspace
    cmd = executable(root, "print('pass')\n")
    dependency = root / "schema.conf"
    dependency.write_text("before")
    calls = []

    def run(*a, **kw):
        calls.append(kw)
        if len(calls) == 1:
            dependency.write_text("during")
        return {"ok": True, "exit_code": 0}

    monkeypatch.setattr(rt.mcp.iron_cage, "spawn_caged", run)
    options = dict(cmd=cmd, cacheable=True)
    first = verify(workspace, **options)
    dependency.write_text("before")
    again = verify(workspace, **options)
    assert not again["cache_hit"] and len(calls) == 2
    assert first["receipt"]["reason"] == "inputs_changed"
    assert not first["ok"] and first["retryable"]


def test_only_successful_stable_results_and_force_refresh(workspace, monkeypatch):
    root, rt = workspace
    cmd = executable(root, "print(7)\n")
    outcomes = iter([True, False, False, True, True])

    def run(*a, **kw):
        ok = next(outcomes)
        return {"ok": ok, "exit_code": int(not ok)}

    monkeypatch.setattr(rt.mcp.iron_cage, "spawn_caged", run)
    options = dict(cmd=cmd, cacheable=True)
    assert verify(workspace, **options)["ok"]
    assert not verify(workspace, force=True, **options)["ok"]
    assert not verify(workspace, **options)["cache_hit"]
    assert verify(workspace, **options)["ok"]
    assert verify(workspace, **options)["cache_hit"]
    assert not verify(workspace, use_cache=False, **options)["cache_hit"]


def test_deep_dependencies_test_selection_and_pytest_config(workspace):
    root, _ = workspace
    folder = root / "one/two/three/four"
    folder.mkdir(parents=True)
    dep = folder / "version.txt"
    dep.write_text("a")
    tests = root / "tests"
    tests.mkdir()
    test = tests / "test_other.py"
    test.write_text("from pathlib import Path\ndef test_deep():\n"
                    "    assert Path('one/two/three/four/version.txt').read_text() == 'a'\n")
    first = verify(workspace)
    assert first["ok"] and verify(workspace)["cache_hit"]
    before = dep.stat()
    dep.write_text("b")
    os.utime(dep, ns=(before.st_atime_ns, before.st_mtime_ns))
    changed = verify(workspace)
    assert not changed["cache_hit"] and not changed["ok"]
    dep.write_text("a")
    (root / "pytest.ini").write_text("[pytest]\naddopts = -x\n")
    config = verify(workspace)
    assert config["ok"] and not config["cache_hit"]
    (tests / "test_subject.py").write_text("def test_specific():\n    assert False\n")
    assert not verify(workspace)["ok"]


def test_batch_cannot_reuse_a_shallow_or_inherited_environment_key(workspace, monkeypatch):
    root, _ = workspace
    config = root / "one/two/three/four/value"
    config.parent.mkdir(parents=True)
    config.write_text("a")
    cmd = executable(root, "import os\nfrom pathlib import Path\n"
                     f"print(os.getenv('{MODE}'), Path('one/two/three/four/value').read_text())\n")
    jobs = [dict(id="test", argv=cmd, cacheable=True)]
    monkeypatch.setenv(MODE, "one")
    assert "one a" in verify(workspace, jobs=jobs)["summary"]
    assert verify(workspace, jobs=jobs)["cache_hit"]
    monkeypatch.setenv(MODE, "two")
    assert "two a" in verify(workspace, jobs=jobs)["summary"]
    config.write_text("b")
    assert "two b" in verify(workspace, jobs=jobs)["summary"]


def test_legacy_cache_invalidates_on_environment_and_data(workspace, monkeypatch):
    root, _ = workspace
    verifier = AtomicCommitVerifyEngine(TokenDietCompactor())
    opts = dict(repo_path=str(root), files=["subject.py"], run_tests=False)
    monkeypatch.setenv(MODE, "one")
    verifier.verify(**opts)
    assert verifier.verify(**opts)["cache_hit"]
    monkeypatch.setenv(MODE, "two")
    assert not verifier.verify(**opts)["cache_hit"]
    (root / "new.cfg").write_text("new input")
    assert not verifier.verify(**opts)["cache_hit"]


def test_changing_dependency_separates_inflight_verifies(workspace, monkeypatch):
    root, rt = workspace
    started = threading.Event()
    release = threading.Event()
    dep = root / "flag.txt"
    dep.write_text("a")
    cmd = executable(root, "print('ok')\n")
    original = rt.mcp.iron_cage.spawn_caged
    keys = []

    def observed(*args, **kwargs):
        keys.append(kwargs["fingerprint"])
        if len(keys) == 1:
            started.set()
            assert release.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(rt.mcp.iron_cage, "spawn_caged", observed)
    with ThreadPoolExecutor(max_workers=2) as ex:
        pending = ex.submit(verify, workspace, cmd=cmd, cacheable=True)
        assert started.wait(5)
        try:
            dep.write_text("b")
            assert verify(workspace, cmd=cmd, cacheable=True)["ok"]
        finally:
            release.set()
        pending.result()
    assert len(set(keys)) == 2


def test_precog_checks_source_when_same_metadata_and_respects_new_policy(workspace, monkeypatch):
    root, rt = workspace
    pc = rt.mcp.precog
    f = root / "subject.py"
    before = f.stat()
    assert pc.verify_file_now("same", root, f)["ok"]
    f.write_text("number = )\n")
    os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not pc.verify_file_now("same", root, f)["ok"]
    f.write_text("number = 7\n")
    os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not pc.has_blocking_errors("same", root)
    (root / "tests").mkdir()
    (root / "tests/test_subject.py").write_text("def test_num(): assert False\n")
    monkeypatch.setattr(pc.iron_cage, "spawn_caged", lambda *a, **k: {"ok": False, "stderr": "failure"})
    assert not pc.verify_file_now("same", root, f, enable_pytest=True)["ok"]


def test_partial_manifests_do_not_authorize_reuse(workspace):
    from chimera_tp.platform.verification_inputs import capture
    root, _ = workspace
    (root / "a").write_text("1")
    first = capture(root, [], max_entries=1)
    assert first.reason == "entry_limit"
    assert not first.reusable and first.key != capture(root, [], max_entries=1).key
    assert capture(root, [], max_bytes=1).reason == "byte_limit"
    assert not capture(root, [], executables=("no_such_chimera_tool",)).reusable


def test_opted_in_batch_rejects_unstable_result_and_failed_retry(workspace, monkeypatch):
    from chimera_tp.platform.exec_batch import ExecBatchEngine
    from unittest.mock import Mock
    engine = ExecBatchEngine(Mock())
    root, _ = workspace
    calls = []

    def simulate(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            (root / "config").write_text("changed")
        return {"ok": len(calls) != 3, "rc": 0 if len(calls) != 3 else 1, "preview": "ok"}

    monkeypatch.setattr(engine.direct_exec, "run", simulate)
    jobs = [{"argv": [sys.executable, "-c", "print(42)"], "cacheable": True}]
    raced = engine.run_batch(jobs, cwd=root)
    assert raced["receipt"]["reason"] == "inputs_changed"
    assert not raced["ok"] and raced["retryable"]
    assert not engine.run_batch(jobs, cwd=root)["cache_hit"]
    assert engine.run_batch(jobs, cwd=root)["cache_hit"]
    assert not engine.run_batch(jobs, cwd=root, force=True)["ok"]
    assert not engine.run_batch(jobs, cwd=root)["cache_hit"]


def test_untrusted_dynamic_imports_bypass_warm_interpreters():
    from chimera_tp.platform.warm_worker_pool import WarmWorkerPool
    classify = WarmWorkerPool.classify_argv
    assert classify(["python", "-c", "import local; print(local.data)"], stdin_bytes=None) is None
    assert classify(["node", "-e", "console.log(require('./local'))"], stdin_bytes=None) is None
    assert classify(["python", "-c", "print(1+1)"], stdin_bytes=None)


def test_caller_cannot_mutate_saved_success_or_cross_policy(workspace):
    root, _ = workspace
    cmd = executable(root, "print(42)\n")
    first = verify(workspace, cmd=cmd, cacheable=True)
    first["changed_files"].append("wrong.py")
    first["receipt"]["reason"] = "modified"
    second = verify(workspace, cmd=cmd, cacheable=True)
    assert second["cache_hit"] and second["receipt"]["reason"] == "stable"
    assert second["changed_files"] == ["subject.py"]
    assert not verify(workspace, cmd=cmd, cacheable=True, strict_svg_gate=True)["cache_hit"]


def test_prewarmer_joins_only_matching_workspace(workspace, monkeypatch):
    import time
    from chimera_tp.platform.batch_policy import Pressure

    root, rt = workspace
    engine = rt.mcp._get_exec_batch()
    # Exercise workspace invalidation on an idle host. The first Windows CPU
    # sample is unknown and a busy host intentionally defers speculative work.
    if engine.mode == "lab":
        monkeypatch.setattr(engine.scheduler, "_sample", lambda: Pressure(20, 50, 12))
    jobs = [dict(id="warm", argv=[sys.executable, "-c", "print('x')"])]
    assert engine.prewarm_batch(jobs, cwd=root, confine_root=root)["scheduled"]
    end = time.monotonic() + 10
    while engine.stats()["inflight_prewarms"] and time.monotonic() < end:
        time.sleep(0.01)
    assert engine.run_batch(jobs, cwd=root, confine_root=root)["time_travel_hit"]
    (root / "config").write_text("changed")
    assert not engine.run_batch(jobs, cwd=root, confine_root=root)["cache_hit"]
    dynamic = [{"argv": [sys.executable, "-c", "import time; print(time.time())"]}]
    assert not engine.prewarm_batch(dynamic, cwd=root)["scheduled"]


@pytest.mark.skipif(os.name != "nt", reason="Windows commit pressure")
def test_high_commit_without_a_matching_mirror_still_runs_locally(workspace, monkeypatch):
    from chimera_tp.omega_spine import streamable_mcp
    root, _ = workspace
    (root / "tests").mkdir()
    (root / "tests" / "test_subject.py").write_text("def test_local(): assert True\n")
    monkeypatch.setattr(streamable_mcp, "_current_win_commit_pct", lambda: 90.0)
    monkeypatch.setattr(streamable_mcp, "_resolve_svhome_mirror", lambda *args: None)
    first = verify(workspace, offload="auto")
    second = verify(workspace, offload="auto")
    assert first["runner"] == "pytest"
    assert first["execution_node"] == "local" and first["ok"] and not first["cache_hit"]
    assert second["cache_hit"], second["receipt"]


def test_zygote_ignores_stale_pyc_and_refreshes_transitive_dependencies(tmp_path, monkeypatch):
    import py_compile
    from chimera_tp.platform.speculative_zygote import WindowsPytestZygote

    leaf = tmp_path / "leaf.py"
    leaf.write_text("N = 1\n")
    (tmp_path / "subject.py").write_text("import leaf\nvalue = leaf.N\n")
    (tmp_path / "test_local.py").write_text(
        f"import os, subject\ndef test_local(): assert subject.value == int(os.getenv('{MODE}'))\n")
    timestamp = leaf.stat().st_mtime_ns
    py_compile.compile(str(leaf), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    monkeypatch.setenv(MODE, "1")
    worker = WindowsPytestZygote()

    def run():
        return worker.run_tests(tmp_path, ["test_local.py"], edited_files=["subject.py"])

    try:
        assert run()["ok"] and run()["proof_cache_hit"]
        leaf.write_text("N = 2\n")
        os.utime(leaf, ns=(timestamp, timestamp))
        failed = run()
        assert not failed["ok"] and not failed["proof_cache_hit"]
        monkeypatch.setenv(MODE, "2")
        assert run()["ok"] and run()["proof_cache_hit"]
        monkeypatch.setenv(MODE, "3")
        assert not run()["ok"]
    finally:
        worker.close()


def test_zygote_does_not_issue_proof_when_tests_move_inputs(tmp_path):
    from chimera_tp.platform.speculative_zygote import WindowsPytestZygote

    (tmp_path / "test_move.py").write_text(
        "from pathlib import Path\ndef test_mutate(): Path('config').write_text('new')\n")
    worker = WindowsPytestZygote()
    try:
        result = worker.run_tests(tmp_path, ["test_move.py"])
        assert not result["ok"] and result["retryable"]
        assert result["receipt"]["reason"] == "inputs_changed"
        assert worker.status()["proof_cache_entries"] == 0
    finally:
        worker.close()


def test_speculative_poll_requires_fresh_inputs_and_unambiguous_repo(tmp_path):
    from chimera_tp.platform.speculative_zygote import ThinkTimeSpeculativeExecutor

    executor = ThinkTimeSpeculativeExecutor()
    a, b = tmp_path / "one", tmp_path / "two"
    for project, code in ((a, "OK = 1"), (b, "return 2")):
        project.mkdir()
        (project / "lib.py").write_text(code)
        executor.trigger_after_edit(project, "lib.py", run_pytest=False)
    assert executor.poll_result("lib.py") is None
    assert executor.poll_result("lib.py", repo=a)["ok"]
    assert not executor.poll_result("lib.py", repo=b)["ok"]
    (a / "lib.py").write_text("OK = ")
    assert executor.poll_result("lib.py", repo=a) is None


def test_unittest_fallback_does_not_certify_zero_tests(workspace, monkeypatch):
    import importlib.util
    root, _ = workspace
    tests = root / "tests"
    tests.mkdir()
    (tests / "__init__.py").touch()
    (tests / "test_subject.py").write_text("def test_undiscovered(): assert False\n")
    original = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n: None if n == "pytest" else original(n))
    result = verify(workspace)
    assert result["runner"] == "unittest"
    assert not result["ok"] and not result["cache_hit"], result
    assert result["error"] == "no_tests_run"
    assert not result["receipt"]["reusable"]
    (tests / "test_subject.py").write_text(
        "import unittest\nclass Subject(unittest.TestCase):\n    def test_real(self): pass\n")
    assert verify(workspace)["ok"]
