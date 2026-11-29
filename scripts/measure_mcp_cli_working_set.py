"""Measure the Windows service entry point under overlapping dashboard and code-reader requests."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import psutil

from measure_daemon_cli import request
from measure_windows_cuda_worker import driver_loaded, read_port, still_running
from verify_node_source_parity import inventory, windows_runtime_root


MIB = 1024 ** 2


def mcp(port, repo, name, **arguments):
    result = request(port, "/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": {"repo": str(repo), **arguments}},
    })
    payload = result.get("result", {}).get("structuredContent", {})
    if not payload.get("ok"):
        raise RuntimeError(f"{name} failed: {payload.get('error') or result.get('error')}")
    return payload


def symbol(port, repo, name):
    result = mcp(port, repo, "chimera_surgical_bundle", symbol=name, hops=1, max_bytes=2500)
    if not result.get("definitions"):
        raise RuntimeError(f"Missing definition of {name} in {repo}")


def check_source(port, repo, rel):
    with (repo / rel).open(encoding="utf-8") as source:
        first = source.readline().rstrip("\r\n")
    result = mcp(port, repo, "chimera_atomic_patch", dry_run=True,
                 edits=[{"path": rel, "old": first, "new": first}])
    if not result.get("dry_run") or result.get("written") != []:
        raise RuntimeError(f"Unexpected result from syntax check of {rel}")


def workload(port, repo, second, mark):
    routes = ("/.well-known/chimera.json", "/api/health", "/v1/apps/list",
              "/api/vsa/stats", "/v1/blackbox/status", "/v1/cosmos/status",
              "/v1/omega/status", "/api/status", "/api/pulse", "/v1/truth-matrix")
    for route in routes:
        request(port, route)
        mark(route)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(symbol, port, repo, name)
                   for name in ("activity_observer", "ChimeraClient.fetch")]
        for future in futures:
            future.result()
    mark("concurrent_symbols")
    for name in ("FlightRecorderBlackBox.freeze", "apply_soft_batch_shield"):
        symbol(port, repo, name)
    mark("four_symbols")

    rels = ("chimera_tp/platform/substrate.py", "chimera_tp/dashboard.py",
            "chimera_tp/omega_spine/streamable_mcp.py", "chimera_tp/platform/egress_membrane.py")
    for rel in rels:
        check_source(port, repo, rel)
        mark("syntax_" + Path(rel).stem)
    if second is not None:
        symbol(port, second, "dispatcher_pool")
        mark("second_repo")

    outlines = [{"op": "outline", "path": rel} for rel in rels[:2]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = [pool.submit(mcp, port, repo, "chimera_xray_batch", ops=outlines),
                   pool.submit(check_source, port, repo, rels[0]),
                   pool.submit(symbol, port, repo, "_get_repo_snapshot")]
        batch = pending[0].result()
        if len(batch.get("results", [])) != 2 or not all(row.get("ok") for row in batch["results"]):
            raise RuntimeError("Incomplete pair of module outlines")
        for future in pending[1:]:
            future.result()
    mark("overlap_outline_syntax_symbol")
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = [pool.submit(request, port, route) for route in routes[-3:]]
        pending.append(pool.submit(check_source, port, repo, rels[1]))
        for future in pending:
            future.result()
    mark("overlap_status_syntax")

    detail = request(port, "/v1/vgpu/status")["ptx_jit"]
    worker = detail.get("worker") or {}
    if detail["available"] and (
        detail.get("execution") != "windows_cuda_worker" or not worker.get("exited")
        or not worker.get("pid") or still_running(worker["pid"])
    ):
        raise RuntimeError("Could not verify termination of the CUDA discovery worker")
    mark("vgpu_status")
    request(port, "/v1/smi")
    mark("smi")
    return {"available": detail["available"], "device": detail.get("device"),
            "execution": detail.get("execution"), "worker": worker}


def measure(root, repo, second=None):
    if os.name != "nt":
        raise OSError("Windows kernel working-set counters are required")
    root = root.resolve(strict=True)
    repo = repo.resolve(strict=True)
    second = second.resolve(strict=True) if second is not None else None
    runner = Path(__file__).with_name("measure_daemon_cli.py").resolve(strict=True)
    source = inventory(root)
    digest = hashlib.sha256(json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="chimera-mcp-cli-") as scratch:
        ops = Path(scratch)
        config = dict(node_name="mcp-cli-memory", role="server", dashboard_bind="127.0.0.1:0",
                      beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, immortal_v4_port=0,
                      immortal_v6_port=-1, warp_port=-1, edge_proxy_port=-1, nat_punch_port=0,
                      phantom_enabled=False, peer_ipv4="", peer_ipv6="", search_roots=[],
                      allowed_query_roots=[scratch], edge_targets={})
        (ops / "config.json").write_text(json.dumps(config), encoding="utf-8")
        command = [sys.executable, "-I", "-B", "-S", str(runner), "--service", str(root), scratch]
        with tempfile.TemporaryFile() as stderr, subprocess.Popen(
            command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as child:
            try:
                port = read_port(child)
                proc = psutil.Process(child.pid)
                beacon = request(port, "/.well-known/chimera.json")
                if beacon["pid"] != child.pid or beacon["node_name"] != config["node_name"]:
                    raise RuntimeError("Beacon does not belong to the private service")
                if windows_runtime_root(child.pid) != root:
                    raise RuntimeError("Native module was mapped from a different package")
                stages = []
                started = time.perf_counter()

                def mark(stage):
                    mem = proc.memory_info()
                    stages.append({"stage": stage, "elapsed_ms": round(1000 * (time.perf_counter() - started), 3),
                                   "rss_bytes": mem.rss,
                                   "peak_bytes": mem.peak_wset, "private_bytes": mem.private})

                mark("ready")
                gpu = workload(port, repo, second, mark)
                mapped = driver_loaded(child.pid)
                mark("end")
            finally:
                child.stdin.close()
                try:
                    child.wait(timeout=18)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=6)
                child.stdout.close()
            if child.returncode:
                stderr.seek(0)
                raise RuntimeError(f"Private CLI exited {child.returncode}: {stderr.read(1500)!r}")
    if inventory(root) != source:
        raise RuntimeError("Measured package changed during the run")
    peak = max(row["peak_bytes"] for row in stages)
    return {"utc": datetime.now(timezone.utc).isoformat(), "root": str(root), "sha256": digest,
            "repo": str(repo), "second": str(second) if second else None, "pid": child.pid,
            "peak_bytes": peak, "peak_mib": round(peak / MIB, 3), "driver_in_parent": mapped,
            "gate_passed": peak < 80 * MIB and not mapped, "cuda": gpu, "stages": stages}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--second", type=Path)
    args = parser.parse_args()
    result = measure(args.root, args.repo, args.second)
    print(json.dumps(result, ensure_ascii=True))
    raise SystemExit(0 if result["gate_passed"] else 2)
