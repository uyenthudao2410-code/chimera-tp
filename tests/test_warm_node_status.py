"""Compare consecutive synchronous eval results with fresh Node processes."""

import shutil
import subprocess

import pytest

from chimera_tp.platform.warm_worker_pool import WarmWorkerPool


def test_status_is_per_evaluation_and_matches_fresh_node(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("requires node")
    pool = WarmWorkerPool(enabled=True)
    cases = [
        "process.exitCode = 3",
        "console.log(process.exitCode)",
        "process.exitCode = '7'",
        "process.exitCode = 3; process.exit()",
        "process.exitCode = 3; process.exit(0)",
        "process.exit(9)",
        "process.exitCode = 2; throw Error('bad input')",
        "console.log(process.exitCode)",
        "process.exitCode = 2; process.exitCode = undefined",
        "process.exitCode = 2; process.exitCode = 8",
        "console.log('after failures')",
    ]
    try:
        for snippet in cases:
            argv = [node, "-e", snippet]
            fresh = subprocess.run(
                argv, cwd=tmp_path, capture_output=True, text=True, timeout=15, check=False
            )
            result = pool.try_run(argv, cwd=tmp_path, timeout_s=15)
            assert result and result["warm_pool_hit"], snippet
            assert result["exit_code"] == fresh.returncode, snippet
            assert result["stdout"].splitlines() == fresh.stdout.splitlines(), snippet
        assert pool.stats()["node_hits"] == len(cases)
    finally:
        pool.close()

