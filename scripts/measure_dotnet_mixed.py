"""Exercise one transaction containing C# and CommonJS tests on real fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import sys
import tempfile
import time
from pathlib import Path


SEQUENCE = ((2, 2), (3, 2), (3, 3), (2, 3), (3, 3), (2, 2))


def measure(release):
    import psutil
    sys.path.insert(0, str(release))
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    from chimera_tp.omega_spine import polyglot_verify
    assert Path(polyglot_verify.__file__).resolve().parents[2] == release
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    api = runpy.run_path(str(fixture))
    rows = []
    worker_pids = {}
    with tempfile.TemporaryDirectory(prefix="chimera-mixed-graph-") as folder:
        tmp = Path(folder)
        root = tmp / "src"
        root.mkdir()
        source, targets = api["dotnet_case"](root)
        node, js = api["node_batch_case"](root, "interpolation")
        files = {p: (p.read_bytes(), p.stat()) for p in (source, node)}
        runtime = OmegaSpineRuntime(ops_dir=tmp / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            for route in ("direct", "agent"):
                prior = ""
                for value, module in SEQUENCE:
                    args = dict(repo=str(root), changed_files=["Core/Calc.cs", "core.cjs"], offload="local",
                                timeout_s=75, auto_harvest=False)
                    tool = "chimera_commit_verify"
                    if route == "agent":
                        tool = "chimera_hive_cortex"
                        args.update(action="agent_cycle", goal="verify", previous=prior)
                    start = time.perf_counter()
                    for path, number in ((source, value), (node, module)):
                        original, stamp = files[path]
                        path.write_bytes(original.replace(b"2", str(number).encode()))
                        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    raw = runtime.mcp.call_tool(tool, args)
                    elapsed = round((time.perf_counter() - start) * 1000, 3)
                    prior = raw.get("context_id", "")
                    proof = raw.get("verify") or raw
                    info = proof.get("build") or {}
                    suites = {s["tests"][0]: s["passed"] for s in proof["suites"]}
                    expected = value == module == 3
                    assert raw["ok"] is expected and proof.get("error") == (None if expected else "tests_failed")
                    assert proof.get("cache_hit") is False and proof["runner"] == "polyglot"
                    assert proof["build_mode"] == "content_graph" and len(proof["suites"]) == 4
                    assert suites == {targets[0]: 1, targets[1]: int(value == 3), js[0]: 1, js[1]: int(module == 3)}
                    stamps, hashes = [], []
                    for path, (original, stamp) in files.items():
                        after = path.stat()
                        assert after.st_size == stamp.st_size and after.st_mtime_ns == stamp.st_mtime_ns
                        stamps.append(after.st_mtime_ns)
                        hashes.append(hashlib.sha256(path.read_bytes()).hexdigest())
                    worker_pids[info["compiler_pid"]] = psutil.Process(info["compiler_pid"])
                    rows.append(dict(route=route, value=value, module=module, ok=raw["ok"], runner=proof["runner"],
                                     error=proof.get("error"), suites=suites, ms=elapsed, mode=proof["build_mode"],
                                     build=info, mtime_ns=stamps, source_sha256=hashes, cache_hit=proof["cache_hit"]))
                    print(route, value, module, elapsed, info["compiled"], suites, flush=True)
        finally:
            runtime.close()
        assert all(not process.is_running() for process in worker_pids.values())
    return dict(epoch=release.name, rows=rows, workers_closed=True, workers=len(worker_pids),
                fixture_sha256=hashlib.sha256(fixture.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt" or args.out.exists():
        parser.error("requires Windows, Python assertions and a fresh output file")
    result = measure(args.release.resolve())
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, allow_nan=False)


if __name__ == "__main__":
    main()
