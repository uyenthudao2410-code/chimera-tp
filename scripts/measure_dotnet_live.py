"""Verify a live Windows MCP daemon with an isolated xUnit fixture and measure idle exit."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def request(route, message=None):
    payload = json.dumps(message).encode() if message is not None else None
    req = urllib.request.Request("http://127.0.0.1:9780/" + route, data=payload,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=95) as response:
        return json.load(response)


def run(epoch):
    import psutil
    fixture = runpy.run_path(str(Path(__file__).with_name("measure_polyglot_verification.py")))
    sample = runpy.run_path(str(Path(__file__).with_name("measure_agent_residency.py")))
    initial = request(".well-known/chimera.json")
    assert Path(initial["runtime_source_dir"]).name == epoch
    daemon = psutil.Process(initial["pid"])
    report = dict(epoch=epoch, pid=daemon.pid, before=sample["memory"](daemon, initial), rows=[])
    worker = None
    with tempfile.TemporaryDirectory(prefix="chimera-live-graph-") as folder:
        root = Path(folder)
        source, target = fixture["dotnet_case"](root)
        original, stat = source.read_bytes(), source.stat()
        for route in ("direct", "agent"):
            previous = ""
            rows = []
            for i, value in enumerate((2, 3, 2)):
                tool = "chimera_commit_verify" if route == "direct" else "chimera_hive_cortex"
                args = dict(repo=str(root), changed_files=["Core/Calc.cs"], offload="local",
                            timeout_s=90, auto_harvest=False)
                if route == "agent":
                    args.update(action="agent_cycle", goal="verify", previous=previous)
                data = original.replace(b"2", str(value).encode())
                start = time.perf_counter()
                source.write_bytes(data)
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                msg = dict(jsonrpc="2.0", id=len(report["rows"]) + 1, method="tools/call",
                           params=dict(name=tool, arguments=args))
                result = request("mcp", msg)["result"]["structuredContent"]
                elapsed = round((time.perf_counter() - start) * 1000, 3)
                previous = result.get("context_id", "")
                proof = result.get("verify") or result
                plan = result.get("plan") or result.get("selection") or {}
                build = proof.get("build") or {}
                assert build.get("compiler_pid"), (proof.get("error"), proof.get("stage"), build)
                if worker is None:
                    worker = psutil.Process(build["compiler_pid"])
                    assert worker.ppid() == daemon.pid and worker.name().lower() == "vbcscompiler.exe"
                assert worker.is_running() and worker.pid == build["compiler_pid"]
                assert source.stat().st_mtime_ns == stat.st_mtime_ns and source.read_bytes() == data
                beacon = request(".well-known/chimera.json")
                assert daemon.is_running() and beacon["pid"] == daemon.pid
                row = dict(route=route, kind="dotnet", expected=value == 3, ok=result["ok"],
                           runner=proof["runner"], error=proof.get("error"), ms=elapsed, target=target,
                           tests=plan["tests"], passed=[s["passed"] for s in proof["suites"]],
                           cache_hit=proof["cache_hit"], build=build, value=value,
                           phase=("cold" if route == "direct" else "repeat") if not i else "edit",
                           mtime_ns=stat.st_mtime_ns, source_sha256=hashlib.sha256(data).hexdigest(),
                           worker_rss_mib=round(worker.memory_info().rss / (1 << 20), 3),
                           daemon=sample["memory"](daemon, beacon))
                rows.append(row)
                report["rows"].append(row)
                print(route, row["phase"], elapsed, build["compiled"], row["error"], flush=True)
            assert fixture["proof_matches"](rows, ["dotnet"])
        idle = time.monotonic()
        worker.wait(timeout=60)
        report["idle_exit_s"] = round(time.monotonic() - idle, 3)
        report["worker_closed"] = not worker.is_running()
        beacon = request(".well-known/chimera.json")
        assert daemon.is_running() and beacon["pid"] == daemon.pid
        report["after"] = sample["memory"](daemon, beacon)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "win32" or args.out.exists():
        parser.error("requires Windows, Python assertions and a fresh output file")
    report = run(args.epoch)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, allow_nan=False)
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}))
    if not report["worker_closed"] or any(r["ms"] >= 5000 for r in report["rows"] if r["phase"] == "edit"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
