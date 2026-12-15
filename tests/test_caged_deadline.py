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
def test_timeout_owns_descendants_and_reaps_leader(tmp_path, mode):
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
        )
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
    finally:
        cage.close()
