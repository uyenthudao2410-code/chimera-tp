"""Replay a concurrent registry read against loopback and count actual upstream GETs."""
from __future__ import annotations

import argparse
import http.server
import json
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

CLIENTS = 12
APP = {"app": "peer-only", "online": True, "pid": 123, "port": 10321}
LOCAL = {"app": "local", "online": True}


def trial(root):
    sys.path.insert(0, str(root))
    from chimera_tp.platform import substrate as s

    assert Path(s.__file__).resolve().parents[2] == root
    host = object.__new__(s.PlatformSubstrate)
    host._peer_apps_lock = threading.Lock()
    host._peer_apps_cache = []
    host._peer_apps_refresh = None
    host._peer_apps_retry = 0.0
    host._peer_apps_ts = float("-inf")
    host.registry = SimpleNamespace(list_apps=lambda: [LOCAL.copy()])
    host.ephemeral = False
    requests = []
    unavailable = False

    class Peer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            # Leave the discovery window open across the synchronized burst.
            time.sleep(.125)
            payload = {"ok": True, "apps": [APP]} if not unavailable else {"ok": False}
            body = json.dumps(payload).encode("utf8")
            self.send_response(503 if unavailable else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    class Server(http.server.ThreadingHTTPServer):
        request_queue_size = 32

    rows = []
    with Server(("127.0.0.1", 0), Peer) as server:
        worker = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        worker.start()
        host.daemon = SimpleNamespace(
            active_edge_peer_base=lambda: f"http://127.0.0.1:{server.server_port}",
            config=SimpleNamespace(peer_name="other", peer_ipv4="127.0.0.1"),
        )
        try:
            with ThreadPoolExecutor(CLIENTS) as pool:
                def read(_):
                    start.wait(5)
                    return [item["app"] for item in host.merged_apps()]

                for phase in ("cold", "warm", "outage", "retry"):
                    if phase == "outage":
                        host._peer_apps_ts = time.monotonic() - 11
                        unavailable = True
                    start = threading.Barrier(CLIENTS)
                    offset = len(requests)
                    before = time.perf_counter()
                    views = list(pool.map(read, range(CLIENTS)))
                    elapsed = round((time.perf_counter() - before) * 1000, 3)
                    assert all(view == ["local", "peer-only"] for view in views)
                    rows.append(dict(phase=phase, paths=requests[offset:], views=views, ms=elapsed))
        finally:
            server.shutdown()
            worker.join(timeout=3)
    assert not worker.is_alive()
    return dict(epoch=root.name, rows=rows)


def verify(data, old, new):
    if data["clients"] != CLIENTS or data["pairs"] != 4 or len(data["runs"]) != 8:
        raise ValueError("invalid peer coverage")
    summary = {}
    for i, run in enumerate(data["runs"]):
        pair, turn = divmod(i, 2)
        candidate = bool((pair + turn) % 2)
        if run["pair"] != pair or run["epoch"] != (new if candidate else old) or len(run["rows"]) != 4:
            raise ValueError("unexpected peer release")
        for j, row in enumerate(run["rows"]):
            phase = ("cold", "warm", "outage", "retry")[j]
            if row["phase"] != phase or not 0 < row["ms"] < 10000:
                raise ValueError("invalid peer phase")
            if row["views"] != [["local", "peer-only"]] * CLIENTS:
                raise ValueError("incomplete peer response")
            path = "/v1/apps/list" + ("?view=registry" if candidate else "")
            count = len(row["paths"])
            if row["paths"] != [path] * count:
                raise ValueError("unexpected peer endpoint")
            if candidate or j:
                expected = ((1, 0, 1, 0) if candidate else (CLIENTS, 0, CLIENTS, CLIENTS))[j]
                if count != expected:
                    raise ValueError("incorrect peer refresh count")
            elif not 1 <= count <= CLIENTS:
                raise ValueError("invalid cold baseline")
    for arm, epoch in (("baseline", old), ("candidate", new)):
        runs = [r for r in data["runs"] if r["epoch"] == epoch]
        stats = {}
        for i, phase in enumerate(("cold", "warm", "outage", "retry")):
            samples = [r["rows"][i] for r in runs]
            stats[phase] = dict(requests=sum(len(s["paths"]) for s in samples),
                                ms=statistics.median(s["ms"] for s in samples))
        summary[arm] = stats
    if "summary" in data and data["summary"] != summary:
        raise ValueError("peer summary")
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--probe", type=Path)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--candidate", type=Path)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    if not __debug__:
        p.error("assertions required")
    if args.probe:
        print(json.dumps(trial(args.probe.resolve()), allow_nan=False))
        return
    if not args.baseline or not args.candidate or not args.out or args.out.exists():
        p.error("provide baseline, candidate and a fresh output")
    data = dict(clients=CLIENTS, pairs=4, runs=[])
    for pair in range(data["pairs"]):
        for release in (args.baseline, args.candidate)[::(-1 if pair % 2 else 1)]:
            cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--probe", str(release)]
            run = json.loads(subprocess.check_output(cmd, timeout=30))
            data["runs"].append(dict(pair=pair, **run))
    data["summary"] = verify(data, args.baseline.name, args.candidate.name)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(data, stream, allow_nan=False)
    print(json.dumps(data["summary"]))


if __name__ == "__main__":
    main()
