"""Explicit py_compile ignores -B. Its products belong to one verification only."""
from __future__ import annotations

import os
from pathlib import Path
import py_compile
import time

import pytest

from chimera_tp.platform.agent_probe import _WarmUnittestWorker
from chimera_tp.platform.speculative_zygote import WindowsPytestZygote

CASE = """import os, pathlib, py_compile, sys, unittest
import subject

class Bytecode(unittest.TestCase):
    def test_content(self):
        output = py_compile.compile('subject.py', doraise=True)
        assert pathlib.Path(output).is_file()
        with pathlib.Path('../observed').open('a', encoding='utf8') as stream:
            print(sys.pycache_prefix, file=stream)
        self.assertEqual(subject.VALUE, 3)
"""


def build(tmp_path):
    project = tmp_path / "fixture"
    project.mkdir()
    code = project / "subject.py"
    code.write_bytes(b"VALUE = 2\n")
    py_compile.compile(str(code), cfile=str(project / "__pycache__" / "orphan.pyc"), doraise=True)
    tests = project / "tests"
    tests.mkdir()
    (tests / "__init__.py").touch()
    (tests / "test_subject.py").write_text(CASE, encoding="utf8")
    return project, code


def replace_body(code, old, new):
    stamp = code.stat()
    assert old in code.read_bytes() and len(old) == len(new)
    code.write_bytes(code.read_bytes().replace(old, new))
    os.utime(code, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert code.stat().st_mtime_ns == stamp.st_mtime_ns and code.stat().st_size == stamp.st_size


def check_closed(tmp_path, project, count):
    prefixes = (tmp_path / "observed").read_text("utf8").splitlines()
    assert count == len(prefixes) == len(set(prefixes))
    for name in prefixes:
        path = Path(name)
        assert path.name.startswith("chimera-pyc-")
        assert not path.is_relative_to(project) and not path.exists()
    assert not list(project.glob(".chimera-pyc-*"))


@pytest.mark.parametrize("backend", ["pytest", "unittest", "mcp"])
def test_private_bytecode_cannot_contaminate_next_run(tmp_path, backend):
    project, code = build(tmp_path)
    if backend == "mcp":
        from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
        worker = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    else:
        worker = WindowsPytestZygote() if backend == "pytest" else _WarmUnittestWorker()

    def run():
        if backend == "pytest":
            row = worker.run_tests(project, ["tests/test_subject.py"], edited_files=["subject.py"])
            assert row["receipt"]["reason"] != "inputs_changed", row
            return row["ok"]
        if backend == "mcp":
            row = worker.mcp.call_tool("chimera_commit_verify", dict(
                repo=str(project), offload="local", changed_files=["subject.py"],
                auto_harvest=False, force=True))
            assert row["runner"] in ("pytest", "unittest") and row["cache_hit"] is False
            assert row["receipt"]["reason"] != "inputs_changed", row
            return row["ok"]
        result = worker.run_tests(project, ["tests/test_subject.py"], 6)
        assert result is not None and "Ran 1 test" in result[1], result
        return result[0] == 0

    try:
        assert not run()
        check_closed(tmp_path, project, 1)
        replace_body(code, b"2", b"3")
        assert run()
        check_closed(tmp_path, project, 2)
        if backend == "unittest":
            assert worker.worker_boots == 1
    finally:
        worker.close()


def test_timed_out_unittest_releases_its_cache_and_can_restart(tmp_path):
    project, _ = build(tmp_path)
    (project / "tests/test_slow.py").write_text(
        "import time, unittest, sys\n"
        "from pathlib import Path\n"
        "class Wait(unittest.TestCase):\n"
        "    def test_wait(self):\n"
        "        Path('../observed').write_text(sys.pycache_prefix, encoding='utf8')\n"
        "        time.sleep(15)\n", encoding="utf8")
    worker = _WarmUnittestWorker()
    try:
        start = time.monotonic()
        assert worker.run_tests(project, ["tests/test_slow.py"], 5) is None
        assert time.monotonic() - start < 12
        check_closed(tmp_path, project, 1)
        result = worker.run_tests(project, ["tests/test_subject.py"], 5)
        assert worker.worker_boots == 2 and result and result[0] == 1
    finally:
        worker.close()
