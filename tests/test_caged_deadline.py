"""A timeout is complete only when the launched command has stopped."""
from __future__ import annotations

import os
import sys
import time

import pytest

from chimera_tp.omega_spine.iron_cage import IronCage

_CHILD = """
import os, pathlib, time
pathlib.Path('child').write_text(str(os.getpid()), encoding='ascii')
time.sleep(3)
pathlib.Path('late').write_text('still running', encoding='ascii')
"""
_PARENT = """
import pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-B', '-S', '-c', sys.argv[1]])
while not pathlib.Path('child').is_file():
    time.sleep(.01)
print(child.pid, flush=True)
if sys.argv[2] == 'wait':
    child.wait()
"""


@pytest.mark.parametrize("mode", ["wait", "exit"])
@pytest.mark.parametrize("detached", [False, True] if os.name == "nt" else [False])
def test_timeout_owns_descendants_and_reaps_leader(tmp_path, mode, detached):
    psutil = pytest.importorskip("psutil")
    if sys.platform.startswith("linux"):
        from chimera_tp.platform.peer_guard import in_verified_slot
        if not in_verified_slot():
            pytest.skip("requires receiver admission")
    cage = IronCage()
    try:
        result = cage.spawn_caged(
            [sys.executable, "-B", "-S", "-c", _PARENT, _CHILD, mode],
            cwd=tmp_path, timeout_s=.9, use_singleflight=False,
            bypass_cache=True, retain_result=False, work_conserving=True,
            detached_stdio=detached,
        )
        assert result["detached_stdio"] is detached
        assert result["timed_out"] and not result["ok"] and result["exit_code"] == 124, result
        pid = result["pid"]
        assert pid > 0 and not psutil.pid_exists(pid)
        if os.name == "nt":
            assert result["caged"]["job_attached"]
        child = int((tmp_path / "child").read_text(encoding="ascii"))
        assert child != pid and str(child) in result["stdout"]
        # Grandchildren are reaped by the OS. The group signal may take
        # a scheduling quantum to reach them after the leader has exited.
        end = time.monotonic() + .4
        while psutil.pid_exists(child):
            try:
                if psutil.Process(child).status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            assert time.monotonic() < end, result
            time.sleep(.01)
        assert not (tmp_path / "late").exists()
        recovered = cage.spawn_caged([sys.executable, "-B", "-S", "-c", "print(42)"],
                                      cwd=tmp_path, timeout_s=3, bypass_cache=True,
                                      use_singleflight=False, retain_result=False)
        assert recovered["ok"] and recovered["stdout"].strip() == "42"
        assert recovered["detached_stdio"] is False
    finally:
        cage.close()


@pytest.mark.parametrize("cmd,shared", [("echo unsupported", False), (["unreachable"], True)])
def test_no_shell_or_cached_command_for_pipes_only_workers(cmd, shared):
    cage = IronCage()
    try:
        with pytest.raises(ValueError, match="direct, uncached"):
            cage.spawn_caged(cmd, detached_stdio=True, use_singleflight=shared)
    finally:
        cage.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows DETACHED_PROCESS and Job Objects")
@pytest.mark.parametrize("status", [0, 7])
def test_detached_output_and_process_identity(tmp_path, status):
    script = (
        "import ctypes,os,sys\n"
        "assert not ctypes.windll.kernel32.GetConsoleWindow()\n"
        "print(os.getpid(), flush=True)\n"
        "os.write(1, sys.argv[1].encode('utf8'))\n"
        "os.write(2, sys.argv[2].encode('utf8'))\n"
        "sys.exit(int(sys.argv[3]))"
    )
    cage = IronCage()
    try:
        run = cage.spawn_caged([sys.executable, "-I", "-B", "-S", "-c", script,
                                "kiểm thử", "lỗi định dạng", str(status)],
                               cwd=tmp_path, timeout_s=5, use_singleflight=False,
                               detached_stdio=True, work_conserving=True)
        assert run["exit_code"] == status and run["ok"] == (status == 0), run
        assert run["detached_stdio"] and not run["singleflight_hit"] and not run["timed_out"]
        assert run["caged"]["job_attached"] and run["caged"]["pid"] == run["pid"]
        assert run["stdout"].splitlines() == [str(run["pid"]), "kiểm thử"]
        assert run["stderr"] == "lỗi định dạng"
    finally:
        cage.close()
