"""Integration and race tests for the lab scheduler and the managed resources."""
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, Mock

import pytest

from chimera_tp.platform import batch_scheduler
from chimera_tp.platform.batch_policy import Pressure, workload
from chimera_tp.platform.batch_scheduler import BatchScheduler
from chimera_tp.platform.exec_batch import ExecBatchEngine

COLD = Pressure(22, 56, 12)
HOT = Pressure(89, 93, 3)
JOBS = [{"id": "one", "argv": [sys.executable, "-I", "-B", "-S", "-c", "print('probe')"]}]


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    load = [COLD]
    pool = BatchScheduler(8, lambda: load[0])
    monkeypatch.setattr(batch_scheduler, "shared_scheduler", lambda: pool)
    yield pool, load
    assert not pool.stats()["waiting"]
    assert not sum(pool.stats()["aux"].values())
    pool.close()


def wait_until(check, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def test_join_same_project_only_and_reject_changed_inputs(tmp_path, host, monkeypatch):
    same = tmp_path / "same"
    different = tmp_path / "other"
    same.mkdir()
    different.mkdir()
    started, release = threading.Event(), threading.Event()
    def run(*_, **kw):
        if kw["cwd"] == same:
            started.set()
            assert release.wait(5)
        return {"ok": True, "rc": 0, "preview": kw["cwd"].name}

    direct = Mock()
    direct.run.side_effect = run
    engine = ExecBatchEngine(direct)
    count = 0
    joined = threading.Event()
    original = engine._flights.run_or_join

    def enter(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            joined.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(engine._flights, "run_or_join", enter)
    with ThreadPoolExecutor(3) as clients:
        leader = clients.submit(engine.run_batch, JOBS, cwd=same)
        assert started.wait(3)
        follower = clients.submit(engine.run_batch, JOBS, cwd=same)
        assert joined.wait(3)
        other = engine.run_batch(JOBS, cwd=different)
        assert other["results"][0]["preview"] == "other"
        (same / "data.txt").write_text("changed", encoding="utf-8")
        release.set()
        first, second = leader.result(), follower.result()
    assert not first["ok"] and not second["ok"]
    assert first["receipt"]["reason"] == "inputs_changed"
    assert second["coalesced"] and direct.run.call_count == 2
    fresh = engine.run_batch(JOBS, cwd=same)
    assert fresh["ok"] and not fresh["cache_hit"]
    fresh["results"][0]["preview"] = "modified"
    assert engine.run_batch(JOBS, cwd=same)["results"][0]["preview"] == "same"
    monkeypatch.setenv("CHIMERA_TEST_ALT", "changed")
    assert not engine.run_batch(JOBS, cwd=same)["cache_hit"]


def test_force_epoch_blocks_older_completion(tmp_path, host):
    started, release = threading.Event(), threading.Event()
    def run(*_, **kw):
        if not started.is_set():
            started.set()
            assert release.wait(6)
            return {"ok": True, "rc": 0, "preview": "old"}
        return {"ok": True, "rc": 0, "preview": "fresh"}
    direct = Mock()
    direct.run.side_effect = run
    engine = ExecBatchEngine(direct)
    with ThreadPoolExecutor(1) as client:
        old = client.submit(engine.run_batch, JOBS, cwd=tmp_path)
        assert started.wait(4)
        assert engine.run_batch(JOBS, cwd=tmp_path, force=True)["ok"]
        release.set()
        assert old.result()["ok"]
    cached = engine.run_batch(JOBS, cwd=tmp_path)
    assert cached["cache_hit"] and cached["results"][0]["preview"] == "fresh"


def test_prewarms_do_not_run_on_busy_host_and_are_revalidated(tmp_path, host):
    pool, load = host
    direct = Mock()
    direct.run.return_value = {"ok": True, "rc": 0, "preview": "ok"}
    engine = ExecBatchEngine(direct)
    load[0] = HOT
    assert engine.prewarm_batch(JOBS, cwd=tmp_path)["reason"] == "host_busy"
    assert not direct.run.called
    load[0] = COLD
    assert not engine.prewarm_batch([{"argv": ["git", "commit"], "cacheable": True}], cwd=tmp_path)["scheduled"]
    assert engine.prewarm_batch(JOBS, cwd=tmp_path)["scheduled"]
    wait_until(lambda: not engine.stats()["inflight_prewarms"])
    assert engine.run_batch(JOBS, cwd=tmp_path)["time_travel_hit"]
    assert direct.run.call_count == 1
    (tmp_path / "source.py").write_text("x = 4\n")
    assert not engine.run_batch(JOBS, cwd=tmp_path)["cache_hit"]


@pytest.mark.parametrize("new_pressure", [COLD, HOT])
def test_serial_prewarm_siblings_do_not_compete_with_each_other(tmp_path, host, new_pressure):
    pool, load = host
    started, release = threading.Event(), threading.Event()
    direct = Mock()

    def run(*argv, **kwargs):
        started.set()
        assert release.wait(4)
        return {"ok": True, "rc": 0, "preview": "ok"}

    direct.run.side_effect = run
    engine = ExecBatchEngine(direct)
    jobs = [{**JOBS[0], "id": str(i)} for i in range(4)]
    assert engine.prewarm_batch(jobs, cwd=tmp_path)["scheduled"]
    try:
        assert started.wait(3)
        wait_until(lambda: pool.stats()["waiting"] == 3)
        load[0] = new_pressure
    finally:
        release.set()
    wait_until(lambda: not engine.stats()["inflight_prewarms"])
    if new_pressure == COLD:
        assert engine.run_batch(jobs, cwd=tmp_path)["time_travel_hit"]
        assert direct.run.call_count == 4
        assert pool.stats()["peak"] == 1
    else:
        assert engine.stats()["prewarms_aborted"] == 1
        assert direct.run.call_count == 1
        assert pool.stats()["prewarm_yields"] == 3


def test_chrono_pressure_and_idle(host, tmp_path):
    from chimera_tp.omega_spine.transcendence import ChronoPrecogEngine
    pool, load = host
    (tmp_path / "changed.py").write_text("x = 8")
    verify = Mock(return_value={"ok": True})
    engine = ChronoPrecogEngine(verify)
    load[0] = HOT
    assert engine.schedule_speculative_verify(tmp_path, ["changed.py"])["reason"] == "host_busy"
    assert not verify.called
    load[0] = COLD
    assert engine.schedule_speculative_verify(tmp_path, ["changed.py"])["scheduled"]
    wait_until(lambda: pool.stats().get("finished") == 1)
    assert verify.call_count == 1 and engine.status()["completed_green"] == 1
    assert not engine.status()["inflight"]


def test_content_shared_but_path_and_mutable_results_are_private(tmp_path, host, monkeypatch):
    from chimera_tp.omega_spine import csharp_xray as xray
    original = xray._outline_python_content
    parse = Mock(wraps=original)
    monkeypatch.setattr(xray, "_outline_python_content", parse)
    paths = [tmp_path / str(i) / "module.py" for i in range(5)]
    for path in paths:
        path.parent.mkdir()
        path.write_text("def same_content_for_batch_test():\n    return 492037\n")
    xray.trim_xray_caches(force=True)
    with ThreadPoolExecutor(5) as clients:
        results = list(clients.map(xray.outline_file, paths))
    assert parse.call_count == 1
    assert [row["path"] for row in results] == list(map(str, paths))
    results[0]["symbols"][0]["name"] = "poison"
    assert xray.outline_file(paths[1])["symbols"][0]["name"] == "same_content_for_batch_test"
    timestamp = paths[1].stat().st_mtime_ns
    paths[1].write_text("def next_content_for_batch_test():\n    return 492037\n")
    os.utime(paths[1], ns=(timestamp, timestamp))
    assert xray.outline_file(paths[1])["symbols"][0]["name"] == "next_content_for_batch_test"
    assert parse.call_count == 2
    js = paths[2].with_suffix(".js")
    js.write_bytes(paths[2].read_bytes())
    assert xray.outline_file(js)["lang"] == "javascript"


def test_local_inference_yields_and_releases_after_exception(host, monkeypatch):
    from chimera_tp.platform.autonomy_ladder import LocalGpuSlmClient
    pool, load = host
    client = LocalGpuSlmClient()
    probe = Mock(side_effect=OSError("fixture"))
    monkeypatch.setattr(client, "probe", probe)
    load[0] = HOT
    result = client.distill_trace("AssertionError: kiểm thử" * 20, max_bytes=64)
    assert result["admission"] == "host_busy" and result["distilled_bytes"] <= 64
    assert not probe.called
    load[0] = COLD
    with pytest.raises(OSError):
        client.distill_trace("test")
    assert not pool.stats()["aux"]["slm"]


def test_browser_releases_on_timeout_close_and_failure(host, monkeypatch):
    from chimera_tp.platform.browser_grid import SharedBrowserGrid
    pool, load = host
    load[0] = HOT
    grid = SharedBrowserGrid(scheduler=pool)
    monkeypatch.setattr(grid, "_ensure_browser_locked", Mock(side_effect=OSError("failure")))
    with pytest.raises(OSError):
        grid.acquire_session()
    assert not pool.stats()["aux"]["browser"]
    monkeypatch.setattr(grid, "_ensure_browser_locked", lambda: {"Browser": "test"})
    try:
        session = grid.acquire_session("one")
        with pytest.raises(RuntimeError, match="browser_grid_busy"):
            grid.acquire_session("two")
        grid._sessions[session["session_id"]]["expires_at"] = 0
        assert grid.reap_idle() == 1
        assert not grid.release_session(session["session_id"])["released"]
        grid.acquire_session("two")
    finally:
        grid.close()
    assert not pool.stats()["aux"]["browser"]


def test_sdk_does_not_replay_an_unknown_response_and_closes_failed_context(monkeypatch):
    from chimera_tp.platform.client import ChimeraClient
    client = object.__new__(ChimeraClient)
    client.app, client.available, client.anchor_url = "test", True, "http://127.0.0.1:9780"
    client._post_json = Mock(side_effect=TimeoutError())
    assert client.agent_exec_batch(JOBS)["state"] == "indeterminate"
    client._post_json = Mock(side_effect=[
        {"ok": True, "session_id": "s", "cdp_http_url": "http://127.0.0.1:9000"}, {},
    ])
    driver = MagicMock()
    driver.chromium.connect_over_cdp.side_effect = OSError("fixture")
    with pytest.raises(OSError):
        with client.browser_context(driver):
            pytest.fail("unreachable")
    client._post_json.assert_called_with("/v1/browser/close", {"session_id": "s"})


def test_git_options_do_not_mask_the_actual_action():
    flags = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", "path"]
    assert workload(flags + ["rev-parse", "HEAD"]) == "light"
    assert workload(flags + ["fetch", "show"]) == "compute"


def test_native_git_selector_only_accepts_supported_metadata_queries(tmp_path):
    from chimera_tp.platform.batch_policy import _resolve_git_probe

    root = tmp_path.resolve() / "Git"
    shim = root / "cmd" / "git.exe"
    native = root / "mingw64" / "bin" / "git.exe"
    shim.parent.mkdir(parents=True)
    shim.touch()
    prefix = [str(shim), "--no-optional-locks", "-c", "core.fsmonitor=false"]
    argv = prefix + ["rev-parse", "--show-object-format"]
    assert _resolve_git_probe(argv, root) == argv
    native.parent.mkdir(parents=True)
    native.touch()
    for query in (["rev-parse", "--show-object-format"], ["ls-files", "--", "docs/my file.md"]):
        args = prefix + query
        assert _resolve_git_probe(args, root) == [str(native), *args[1:]]
        assert args[0] == str(shim)
    for args in (["git", *argv[1:]], [str(tmp_path / "git.exe"), *argv[1:]],
                 [str(shim), "rev-parse", "--show-object-format"],
                 prefix + ["commit"], prefix + ["rev-parse", "--verify", "HEAD"],
                 prefix + ["ls-files", "--stage"], prefix + ["-C", ".", "status"]):
        assert _resolve_git_probe(args, root) == args


def test_native_git_requires_explicit_lab_opt_in_and_no_custom_environment(host, tmp_path, monkeypatch):
    from chimera_tp.platform import exec_batch

    direct = Mock()
    direct.run.return_value = {"ok": True, "rc": 0, "preview": "true"}
    replacement = Mock(return_value=["native/git.exe", "rev-parse", "--is-inside-work-tree"])
    monkeypatch.setattr(exec_batch, "native_git_probe", replacement)
    args = ["git", "rev-parse", "--is-inside-work-tree"]
    for mode, extra in [
        ("legacy", {"native_git": True}), ("shadow", {"native_git": True}),
        ("lab", {}), ("lab", {"native_git": "true"}),
        ("lab", {"native_git": True, "env": {"GIT_DIR": "custom"}}),
        ("lab", {"native_git": True, "stdin_text": "custom"}),
        ("lab", {"native_git": True}),
    ]:
        engine = ExecBatchEngine(direct, mode=mode)
        result = engine.run_batch([{"argv": args, **extra}], cwd=tmp_path)
        switched = mode == "lab" and extra == {"native_git": True}
        assert result["ok"]
        assert result["results"][0].get("native_git", False) is switched
        assert direct.run.call_args.args[0] == (replacement.return_value if switched else args)
    replacement.assert_called_once_with(args)


def test_live_mcp_path_enforces_per_batch_limit(tmp_path, host):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    root = tmp_path / "src"
    root.mkdir()
    try:
        jobs = [{"id": key, "argv": [sys.executable, "-I", "-B", "-S", "-c", f"print('{key}')"]}
                for key in ("one", "two", "three")]
        result = runtime.mcp.call_tool("chimera_commit_verify", {
            "repo": str(root), "jobs": jobs, "use_cache": False, "max_concurrency": 1,
        })
        assert result["ok"] and result["jobs_ok"] == 3 and result["batch_mode"] == "lab"
        assert host[0].stats()["peak"] == 1
        assert [r["preview"].strip() for r in result["results"]] == ["one", "two", "three"]
        local = runtime.mcp.call_tool("chimera_commit_verify", {
            "repo": str(root), "cmd": jobs[0]["argv"], "force": True,
        })
        assert local["ok"] and "queue_ms" in local
        assert host[0].stats()["finished"] == 4
        remote = runtime.mcp.call_tool("chimera_commit_verify", {
            "repo": str(root), "cmd": jobs[0]["argv"], "offload": "svhome",
        })
        assert remote["error"] == "guarded_build_required"
        assert host[0].stats()["finished"] == 4
    finally:
        runtime.close()


@pytest.mark.skipif(os.name != "nt", reason="Win32 Toolhelp ABI")
def test_parallel_windows_samplers_do_not_share_abi():
    import ctypes
    from chimera_tp.platform import hyper_desk, ssd_immortality

    original = ctypes.windll.kernel32.Process32FirstW.argtypes
    with ThreadPoolExecutor(4) as workers:
        io = [workers.submit(ssd_immortality._sample_process_io_win32) for _ in range(2)]
        snapshots = [workers.submit(hyper_desk._snapshot_processes) for _ in range(2)]
        assert all(f.result(timeout=10) for f in io)
        assert all(os.getpid() in [p["pid"] for p in f.result(timeout=10)] for f in snapshots)
    assert ctypes.windll.kernel32.Process32FirstW.argtypes is original


def test_direct_and_shadow_submit_once(tmp_path, host, monkeypatch):
    from chimera_tp.platform.agent_symbiont import DirectExecEngine

    pool, load = host
    direct = DirectExecEngine()
    out = direct.run(JOBS[0]["argv"], cwd=tmp_path)
    assert out["ok"] and pool.stats()["submitted"] == 1
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "shadow")
    out = ExecBatchEngine(direct).run_batch(JOBS, cwd=tmp_path, use_cache=False)
    assert out["ok"] and pool.stats()["shadow_launches"] == 1
    assert pool.stats()["submitted"] == 1
