"""A/B the real HTTP status handler on loopback, without starting other services.

The parent is the HTTP client. Each arm starts a separate Python process, imports
an explicit release and constructs only its dashboard socket. The synthetic
payload and the barrier are identical for both arms. No production data is read.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

BURSTS = (1, 8, 32, 48)


def payload():
    return {"state": "ready", "events": [
        {"event": i, "message": hashlib.sha256(str(i).encode()).hexdigest() + "x" * 74}
        for i in range(264)
    ]}


def send(obj):
    print(json.dumps(obj, allow_nan=False), flush=True)


def serve(release: Path):
    sys.path.insert(0, str(release))
    from chimera_tp import dashboard as d

    assert Path(d.__file__).resolve().parent.parent == release
    builds = compressions = 0
    barrier = None
    original_compress = gzip.compress

    def compress(data, **kwargs):
        nonlocal compressions
        compressions += 1
        return original_compress(data, **kwargs)

    def build():
        nonlocal builds
        builds += 1
        value = payload()
        # Hold the snapshot open until the burst has entered the handler.
        if barrier is not None:
            assert barrier.wait(8)
        return value

    class Fixture(d.ChimeraDaemon):
        def get_cached_status(self):
            if barrier is not None:
                with gate:
                    entered.append(1)
                    if len(entered) == count:
                        barrier.set()
            return super().get_cached_status()

    class Bound(Exception):
        pass

    def stop_at_http():
        raise Bound

    # The existing start path creates the nested HTTP request handler.
    # Replace its non-HTTP dependencies with inert endpoints in this child.
    class Inert:
        def __init__(self, *args, **kwargs):
            self.ctrl_addr = self.addr = ("127.0.0.1", 0)
            self.addrs = [self.addr]

        def start(self):
            return self

    gzip.compress = compress
    d.BeamServer = d.ActiveQueryServer = d.HedgedRpcServer = Inert
    daemon = object.__new__(Fixture)
    daemon._status_cache_lock = threading.Lock()
    daemon._status_gzip_lock = threading.Lock()
    daemon._status_refresh = None
    daemon.status_payload = build
    daemon.invalidate_status_cache()
    daemon.ops_dir = daemon.merkle_root = Path.cwd()
    daemon.telepathy_store = None
    daemon._allowed_roots = lambda: []
    daemon.config = d.OpsConfig(dashboard_bind="127.0.0.1:0", rpc_v6_port=-1, immortal_v4_port=-1)
    daemon.platform = SimpleNamespace(start=stop_at_http, handle_host_proxy=lambda *_: None)
    try:
        daemon.start()
    except Bound:
        pass
    else:
        raise AssertionError("Unexpected service startup")
    server = daemon._httpd
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    gate = threading.Lock()
    entered = []
    count = 0

    def sample():
        mem = d.get_zero_weight_status()
        return {
            "rss": mem["daemon_rss_bytes"],
            "peak": mem["daemon_peak_rss_bytes"],
            "private": mem["daemon_private_bytes"],
            "builds": builds,
            "compressions": compressions,
            "served": len(entered),
            "inflight": server.shield_stats()["inflight"],
            "errors": server.shield_stats()["unhandled_errors"],
        }

    send({"pid": os.getpid(), "addr": daemon.http_addr, "start": sample()})
    try:
        for line in sys.stdin:
            action = line.strip()
            if action.startswith("burst "):
                count = int(action.split()[1])
                assert count in BURSTS and server.wait_drain(5)
                daemon.invalidate_status_cache()
                builds = compressions = 0
                entered = []
                barrier = threading.Event()
            elif action == "drained":
                assert server.wait_drain(5)
                barrier = None
            elif action != "sample":
                raise ValueError(action)
            send(sample())
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def measure(release: Path, repeats: int):
    raw = json.dumps(payload(), ensure_ascii=False).encode("utf-8")
    tag = f'"{hashlib.blake2s(raw, digest_size=8).hexdigest()}"'
    with tempfile.TemporaryDirectory() as scratch:
        cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--serve", str(release)]
        env = dict(os.environ, HOME=scratch, USERPROFILE=scratch)
        with subprocess.Popen(cmd, cwd=scratch, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as proc:
            def exchange(action):
                proc.stdin.write(action + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            def read(client, status=200):
                resp = client.getresponse()
                data = resp.read()
                assert resp.status == status and resp.getheader("ETag") == tag
                assert len(data) == int(resp.getheader("Content-Length"))
                if status == 200:
                    assert resp.getheader("Content-Encoding") == "gzip"
                    assert gzip.decompress(data) == raw
                else:
                    assert not data

            headers = {"Accept-Encoding": "gzip"}
            measurements = []
            try:
                start = json.loads(proc.stdout.readline())
                assert start["addr"][0] == "127.0.0.1" and start["pid"] == proc.pid
                for count in BURSTS:
                    clients = [http.client.HTTPConnection(*start["addr"], timeout=10) for _ in range(count)]
                    before = exchange(f"burst {count}")
                    try:
                        t0 = time.perf_counter()
                        for client in clients:
                            client.request("GET", "/api/status", headers=headers)
                        for client in clients:
                            read(client)
                        elapsed = (time.perf_counter() - t0) * 1000
                        active = exchange("sample")
                        assert active["inflight"] == active["served"] == count
                        keep_ms = []
                        client = clients[0]
                        sock = client.sock
                        for _ in range(repeats):
                            start_one = time.perf_counter()
                            client.request("GET", "/api/status", headers=headers)
                            read(client)
                            assert client.sock is sock and sock is not None
                            keep_ms.append(round((time.perf_counter() - start_one) * 1000, 3))
                        client.request("GET", "/api/status", headers={"If-None-Match": tag})
                        read(client, 304)
                        assert client.sock is sock
                        idle = exchange("sample")
                    finally:
                        for client in clients:
                            client.close()
                    drained = exchange("drained")
                    assert drained["errors"] == drained["inflight"] == 0
                    measurements.append(dict(count=count, before=before, active=active,
                                             idle=idle, drained=drained, keep_ms=keep_ms,
                                             burst_ms=round(elapsed, 3)))
            finally:
                proc.stdin.close()
                if proc.poll() is None:
                    try:
                        proc.wait(12)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                        raise
            assert proc.returncode == 0
    return dict(epoch=release.name, pid=start["pid"], raw_bytes=len(raw), etag=tag,
                initial=start["start"], bursts=measurements)


def benchmark(baseline, candidate, pairs=2, repeats=12, check=None):
    assert pairs >= 1 and repeats >= 2
    rows = []
    for pair in range(pairs):
        order = ("baseline", "candidate") if pair % 2 == 0 else ("candidate", "baseline")
        for arm in order:
            if check is not None:
                check()
            path = baseline if arm == "baseline" else candidate
            row = measure(Path(path).resolve(strict=True), repeats)
            rows.append(dict(pair=pair, arm=arm, **row))
            if check is not None:
                check()
    return {"pairs": pairs, "repeats": repeats, "rows": rows, "python": sys.version.split()[0]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
        return
    if not (args.baseline and args.candidate and args.out):
        parser.error("require --baseline, --candidate and --out")
    report = benchmark(args.baseline, args.candidate, args.pairs, args.repeats)
    with args.out.open("x", encoding="utf-8") as fp:
        json.dump(report, fp, allow_nan=False)
    for row in report["rows"]:
        print(row["arm"], [(r["count"], r["active"]["builds"], r["active"]["compressions"],
                           statistics.median(r["keep_ms"])) for r in row["bursts"]])


if __name__ == "__main__":
    main()
