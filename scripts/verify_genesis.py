"""Measure GENESIS on temporary loopback nodes. Prints observed values as JSON."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.request import Request, urlopen

REPO = Path(__file__).resolve().parents[1]


def api(base, path, body=None):
    req = Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=15) as r:
        return json.load(r)


class Replica:
    def __init__(self, stack, root, name, installed):
        import psutil
        before = time.perf_counter()
        module = "chimera_genesis"
        entry = ["-m", module] if installed else [
            "-c", ("import runpy,sys;sys.path.insert(0,sys.argv.pop(1));"
                   f"runpy.run_module('{module}',run_name='__main__')"), str(REPO)]
        args = [sys.executable, "-I", "-u", *entry, "--home", str(root / name), "--node", name,
                "--mode", "federated", "--port", "0", "--ready-events"]
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, text=True,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stack.callback(self.close)
        emitted = json.loads(self.proc.stdout.readline())
        self.first_tensor_ms = (time.perf_counter() - before) * 1000
        assert emitted["event"] == "capability"
        assert emitted["tensor"]["cpu_score"] > 0 and isinstance(emitted["tensor"]["tools"], list)
        bound = json.loads(self.proc.stdout.readline())
        assert bound["event"] == "listening"
        self.base = f"http://127.0.0.1:{bound['listen'][1]}"
        self.meter = psutil.Process(bound["pid"])
        hardware = api(self.base, "/v1/genesis/capability")
        self.boot_ms = (time.perf_counter() - before) * 1000
        assert hardware["tensor"]["cpu_score"] > 0 and isinstance(hardware["tensor"]["tools"], list)
        hello = json.loads(self.proc.stdout.readline())
        self.key = hello["id"]
        self.initial = api(self.base, "/v1/genesis/status")
        self.ready_ms = (time.perf_counter() - before) * 1000
        self.rss_idle = self.rss()

    def rss(self):
        return round(self.meter.memory_info().rss / 2**20, 2)

    def pair(self, peer):
        for a, b in ((self, peer), (peer, self)):
            api(a.base, "/v1/genesis/enroll", {"key": b.key, "url": b.base, "ring": 1})

    def close(self):
        # A Windows venv launcher can have a different PID than its interpreter.
        import psutil
        target = getattr(self, "meter", None)
        if target and target.pid != self.proc.pid:
            try:
                target.terminate()
                target.wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        if self.proc.stdout:
            self.proc.stdout.close()


def until(fn, timeout_s):
    end = time.monotonic() + timeout_s
    while True:
        result = fn()
        if result:
            return result
        if time.monotonic() >= end:
            raise RuntimeError("condition_timed_out")
        time.sleep(0.05)


def run(full_window, installed=False):
    from importlib.metadata import version

    from wasmtime import wat2wasm
    if not installed:
        sys.path.insert(0, str(REPO))
    from chimera_tp import __version__
    from chimera_tp.platform.genesis.intent import contract, ranked

    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        nodes = [Replica(stack, root, f"probe-{i}", installed) for i in range(3)]
        a = nodes[0]
        for i, n in enumerate(nodes):
            for other in nodes[i + 1:]:
                n.pair(other)
        def mesh():
            status = api(a.base, "/v1/genesis/status")
            return status if sum(n["online"] for n in status["nodes"]) == 3 else None
        status = until(mesh, 5)
        top = status["topology"]
        primary = next(n for n in nodes if n.key == top["primary"])
        witness = next(n for n in nodes if n is not primary)
        start = time.perf_counter()
        primary.close()
        until(lambda: api(witness.base, "/v1/genesis/status")["topology"]["primary"] == top["standby"], 4)
        takeover_ms = round((time.perf_counter() - start) * 1000, 2)
        a = witness
        wasm = wat2wasm('(module (memory (export "memory") 1) '
                        '(func (export "run") (param i32) (result i32) local.get 0))')
        cell = api(a.base, "/v1/genesis/cells/sign", {"name": "echo", "wasm": base64.b64encode(wasm).decode()})
        payload = b"repeatable read sample " * 256
        encoded = base64.b64encode(payload).decode()
        dg = api(a.base, "/v1/genesis/cas/put", {"data": encoded})["digest"]
        spec = {"privacy": "local_only", "needs": {}, "io_cas": {"cell": cell["digest"], "inputs": [dg]},
                "disruption_budget": {"max_cpu_pct": 100, "allow_battery": True}, "verifier": {"blake2s": [dg]}}
        out = api(a.base, "/v1/intent/submit", spec)
        assert out["shards"][0]["verified"] and dg == hashlib.blake2s(payload).hexdigest()
        tensor = status["nodes"][0]["tensor"]
        rows = [{**status["nodes"][0], "id": f"{i:064x}", "local": i == 0, "rtt_ms": i / 10,
                 "tensor": {**tensor, "cpu_pct": 99 - i, "free_ram_gb": 1 + i / 10}} for i in range(100)]
        auction = contract({**spec, "privacy": "personal_mesh"})
        timings = []
        for _ in range(120):
            before = time.perf_counter_ns()
            order, _ = ranked(auction, rows)
            timings.append((time.perf_counter_ns() - before) / 1e6)
        assert len(order) == 100
        for _ in range(20):
            api(a.base, "/v1/genesis/cas/get", {"digest": dg})
        trial = api(a.base, "/v1/genesis/replay", {})
        print(json.dumps({"stage": "canary", "full_60s_window": full_window}), file=sys.stderr, flush=True)
        evidence = {"kernel_source": "installed_wheel" if installed else "checkout", "distribution": __version__, "pynacl": version("PyNaCl"), "wasmtime": version("wasmtime"),
                    "os": sys.platform, "isolated_loopback_processes": 3, "boot_to_first_tensor_ms":
                    [round(n.first_tensor_ms, 2) for n in nodes], "boot_to_http_tensor_ms":
                    [round(n.boot_ms, 2) for n in nodes], "boot_to_authenticated_status_ms":
                    [round(n.ready_ms, 2) for n in nodes], "idle_rss_mib": [n.rss_idle for n in nodes],
                    "rss_after_cell_mib": a.rss(), "sandbox_children_after_return": len(a.meter.children()),
                    "failover_ms": takeover_ms, "verified_output": dg,
                    "auction_100_synthetic_ms_p50": round(statistics.median(timings), 4),
                    "auction_100_synthetic_ms_p95": round(sorted(timings)[113], 4),
                    "replay_baseline_us": trial["baseline_us"], "replay_candidate_us": trial["candidate_us"],
                    "replay_gain_pct": round(100 * trial["gain"], 2)}
        if full_window:
            # Two real windows in parallel. One receives representative reads, the other receives no reads.
            other = next(n for n in nodes if n not in (a, primary))
            d2 = api(other.base, "/v1/genesis/cas/put", {"data": encoded})["digest"]
            for _ in range(20):
                api(other.base, "/v1/genesis/cas/get", {"digest": d2})
            p2 = api(other.base, "/v1/genesis/replay", {})
            api(other.base, "/v1/genesis/approve", {"id": p2["id"]})
            before = time.perf_counter()
            api(a.base, "/v1/genesis/approve", {"id": trial["id"]})
            for _ in range(20):
                api(a.base, "/v1/genesis/cas/get", {"digest": dg})
            def final(n, pid):
                props = api(n.base, "/v1/genesis/status")["evolution"]["proposals"]
                row = next(p for p in props if p["id"] == pid)
                return row if row["state"] in ("active", "rolled_back") else None
            evidence["live_with_reads"] = until(lambda: final(a, trial["id"]), 62)
            evidence["live_without_reads"] = until(lambda: final(other, p2["id"]), max(2, 62 - (time.perf_counter() - before)))
            assert evidence["live_with_reads"]["state"] == "active"
            assert evidence["live_without_reads"]["state"] == "rolled_back"
            evidence["canary_observed_s"] = round(time.perf_counter() - before, 2)
        return evidence


def bulk(install):
    """Exercise the complete 1 MiB JSON/CAS/cell/HTTP path while a separate process samples RSS."""
    import os
    import threading
    from urllib.error import HTTPError

    from wasmtime import wat2wasm

    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="genesis-bulk-")))
        node = Replica(stack, root, "bulk", install)
        data = os.urandom(1024**2)
        expected = hashlib.blake2s(data).hexdigest()
        module = wat2wasm('(module (memory (export "memory") 16) '
                          '(func (export "run") (param i32) (result i32) local.get 0))')
        program = api(node.base, "/v1/genesis/cells/sign", {"name": "bulk-echo",
                      "wasm": base64.b64encode(module).decode("ascii")})["digest"]
        rss = [node.meter.memory_info().rss]
        done = threading.Event()

        def sample():
            while not done.wait(0.002):
                rss.append(node.meter.memory_info().rss)

        sampler = threading.Thread(target=sample)
        sampler.start()
        try:
            encoded = base64.b64encode(data).decode("ascii")
            uploaded = api(node.base, "/v1/genesis/cas/put", {"project": "bulk-input", "data": encoded})
            assert uploaded["digest"] == expected
            try:
                api(node.base, "/v1/genesis/cas/get", {"project": "unrelated", "digest": expected})
            except HTTPError as exc:
                assert exc.code == 404
            else:
                raise AssertionError("large upload lost its project boundary")
            source = api(node.base, "/v1/genesis/cas/put", {"data": encoded})["digest"]
            assert source == expected
            for _ in range(3):
                result = api(node.base, "/v1/intent/submit", {
                    "needs": {}, "privacy": "local_only",
                    "disruption_budget": {"memory_mib": 4, "wall_ms": 10000, "allow_battery": True, "max_cpu_pct": 100},
                    "io_cas": {"cell": program, "inputs": [source]}, "verifier": {"blake2s": [expected]},
                })
                assert result["shards"][0]["output"] == expected and result["shards"][0]["verified"]
            received = api(node.base, "/v1/genesis/cas/get", {"digest": source})
            assert base64.b64decode(received["data"], validate=True) == data
        finally:
            done.set()
            sampler.join()
        rss.append(node.meter.memory_info().rss)
        children = len(node.meter.children())
        if children:
            raise AssertionError("bulk worker did not exit")
        return {"kernel_source": "installed_wheel" if install else "checkout", "bytes": len(data),
                "verified_runs": 3, "rss_samples": len(rss), "max_sampled_rss_bytes": max(rss),
                "rss_after_bytes": rss[-1], "workers_after": children}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-window", action="store_true", help="observe both real 60 s canaries")
    parser.add_argument("--installed", action="store_true", help="launch kernels from the installed wheel")
    parser.add_argument("--bulk", action="store_true", help="measure a separate 1 MiB input/output workload")
    args = parser.parse_args()
    report = bulk(args.installed) if args.bulk else run(args.full_window, args.installed)
    print(json.dumps(report, indent=2))
    if args.bulk and report["max_sampled_rss_bytes"] >= 25_000_000:
        raise SystemExit("bulk_kernel_reached_25_decimal_MB")
