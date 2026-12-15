"""Measure an isolated Windows daemon's lifetime peak during agent traffic.

The driver owns both the client and a synthetic upstream. The daemon never
resolves a real model, reads a project or inherits an application registry.
Only hashes, timings and process metrics go in the report. Run from the same
checkout for both arms, alternating their order across pairs.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HOST = "127.0.0.1"
CHAT = "/v1/openai/v1/chat/completions"
REPLY = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'


def run_child(root, folder, address, packages):
    # -I excludes per-user site packages. Carry only the driver's dependency
    # directory, leaving the fixture home and the import root independent.
    sys.path.append(str(packages))
    import psutil

    origin = f"http://{HOST}:{address}"
    process = psutil.Process()
    start = time.monotonic_ns()
    sys.path.insert(0, str(root))

    def mark(label, **extra):
        info = process.memory_info()
        doc = dict(label=label, ns=time.monotonic_ns() - start, rss=info.rss, peak=info.peak_wset,
                   private=info.private, threads=process.num_threads(), children=len(process.children()),
                   pid=process.pid, birth=process.create_time(), **extra)
        print("SAMPLE " + json.dumps(doc), flush=True)

    mark("interpreter")
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp import dashboard

    assert Path(dashboard.__file__).resolve().parents[1] == root
    mark("imports")
    config = OpsConfig(
        node_name="pressure-fixture", role="controller", dashboard_bind=HOST + ":0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(folder)], search_roots=[str(folder)], edge_targets={},
        peer_ipv4="", phantom_enabled=False, tquota_relay_url=origin,
    )
    daemon = dashboard.ChimeraDaemon(config=config, ops_dir=folder / "ops", auto_seed_on_empty=False)
    assert daemon._ephemeral_mode
    mark("constructed")
    daemon.platform._discover_openai_gateways = lambda *args, **kwargs: [(origin, {})]
    try:
        daemon.start()
        mark("listening", port=daemon.http_addr[1])
        for line in sys.stdin:
            key = line.strip()
            if key == "close":
                break
            if key == "status":
                daemon.get_cached_status()
            mark(key)
    finally:
        daemon.close()


def payload(size, count):
    # One non-BMP character forces a four-byte CPython text representation.
    # The exact bytes must reach the origin even for duplicate-prefix messages.
    messages = [{"role": "system", "content": "fixture"}]
    for index in range(count):
        messages.append({"role": "user", "content": f"{index} \U0001f3af " + "x" * (size // count)})
    body = dict(model="fixture", messages=messages, stream=True)
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def origin_server(received):
    import http.server

    class Origin(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(hashlib.sha256(raw).hexdigest())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(REPLY)))
            self.end_headers()
            self.wfile.write(REPLY)

    return http.server.HTTPServer((HOST, 0), Origin)


def request(port, path, body=None):
    headers = {"Connection": "close"}
    if body:
        headers["Content-Type"] = "application/json"
    client = http.client.HTTPConnection(HOST, port, timeout=20)
    try:
        client.request("POST" if body else "GET", path, body, headers)
        with client.getresponse() as response:
            raw = response.read()
            assert response.status == 200, (path, response.status)
            return raw
    finally:
        client.close()


def trial(root, upstream, received, raw, repeat):
    import psutil
    import threading

    begin = time.monotonic_ns()
    done = threading.Event()
    info = []
    timeline = []
    seen = len(received)
    with tempfile.TemporaryDirectory(prefix="chimera-rss-test-") as directory:
        args = [sys.executable, "-B", "-I", str(Path(__file__).resolve()), "--child", str(root),
                directory, str(upstream.server_port), str(Path(psutil.__file__).resolve().parents[1])]
        env = dict(os.environ, USERPROFILE=directory, HOME=directory, LOCALAPPDATA=directory, APPDATA=directory)
        with subprocess.Popen(args, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf8") as child:
            process = psutil.Process(child.pid)

            def sample():
                try:
                    while not done.is_set():
                        m = process.memory_info()
                        t = time.monotonic_ns() - begin
                        timeline.append([t, m.rss, m.peak_wset, m.private, process.num_threads()])
                        done.wait(.005)
                except psutil.NoSuchProcess:
                    pass

            def read(until):
                while True:
                    line = child.stdout.readline()
                    if not line:
                        raise RuntimeError(f"child stopped before {until}")
                    if line.startswith("SAMPLE "):
                        row = json.loads(line[7:])
                        assert row["pid"] == child.pid and row["birth"] == process.create_time()
                        row["observed_ns"] = time.monotonic_ns() - begin
                        info.append(row)
                        if row["label"] == until:
                            return row

            def mark(label):
                print(label, file=child.stdin, flush=True)
                return read(label)

            watcher = threading.Thread(target=sample, daemon=True)
            watcher.start()
            try:
                port = read("listening")["port"]
                beacon = json.loads(request(port, "/.well-known/chimera.json"))
                assert beacon["pid"] == child.pid
                mark("beacon")
                mark("status")
                for i in range(repeat):
                    started = time.monotonic_ns()
                    result = request(port, CHAT, raw)
                    elapsed = time.monotonic_ns() - started
                    assert result == REPLY and len(received) == seen + i + 1
                    assert received[-1] == hashlib.sha256(raw).hexdigest()
                    mark(f"chat{i}")["request_ns"] = elapsed
                mark("idle")
                print("close", file=child.stdin, flush=True)
            except BaseException:
                child.kill()
                raise
            finally:
                done.set()
                watcher.join(2)
            try:
                assert child.wait(12) == 0
            except subprocess.TimeoutExpired:
                child.kill()
                raise
    assert timeline and info[-1]["label"] == "idle"
    return dict(root=root.name, samples=info, trace=timeline, upstream_calls=len(received) - seen)


def main():
    import threading

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--kib", type=int, default=2048)
    parser.add_argument("--items", type=int, default=1)
    parser.add_argument("--repeat", type=int, default=2)
    args = parser.parse_args()
    if (not __debug__ or os.name != "nt" or not 1 <= len(args.roots) <= 2 or args.out.exists()
            or not 1 <= args.pairs <= 32 or not 1 <= args.repeat <= 16
            or not 1 <= args.items <= 512 or not args.items <= args.kib <= 8192):
        parser.error("requires Windows, assertions, bounded workload and a fresh output")
    rows = []
    received = []
    raw = payload(args.kib * 1024, args.items)
    with origin_server(received) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            for pair in range(args.pairs):
                for root in args.roots[::(-1 if pair % 2 else 1)]:
                    row = trial(root.resolve(), server, received, raw, args.repeat)
                    row["pair"] = pair
                    rows.append(row)
                    print(pair, row["root"], [(r["label"], round(r["peak"] / 1048576, 2))
                                             for r in row["samples"]], flush=True)
        finally:
            server.shutdown()
            thread.join(2)
    result = dict(rows=rows, items=args.items, pairs=args.pairs, repeat=args.repeat, size=len(raw),
                  sha256=hashlib.sha256(raw).hexdigest(), reply_sha256=hashlib.sha256(REPLY).hexdigest(),
                  harness=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    with args.out.open("x", encoding="utf8") as output:
        json.dump(result, output, allow_nan=False, separators=(",", ":"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        run_child(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), Path(sys.argv[5]))
    else:
        main()
