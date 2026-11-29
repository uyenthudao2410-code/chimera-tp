"""Measure two ordinary 32 MiB downloads through a private instance of the daemon CLI."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from measure_daemon_cli import request
from measure_windows_cuda_worker import read_port


BLOCK = bytes(range(256)) * 256
BLOCKS = 512
SIZE = len(BLOCK) * BLOCKS


class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.path not in {"/fixed", "/chunked"}:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "private, no-store")
        chunked = self.path == "/chunked"
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(SIZE))
        self.end_headers()
        frame = f"{len(BLOCK):x}\r\n".encode("ascii") + BLOCK + b"\r\n" if chunked else BLOCK
        for _ in range(BLOCKS):
            self.wfile.write(frame)
        if chunked:
            self.wfile.write(b"0\r\n\r\n")

    def log_message(self, *_):
        pass


def download(proxy, origin_port, name, expected):
    digest = hashlib.sha256()
    count = 0
    started = time.perf_counter()
    with closing(http.client.HTTPConnection("127.0.0.1", proxy, timeout=20)) as conn:
        conn.request("GET", f"http://127.0.0.1:{origin_port}/{name}",
                     headers={"X-Chimera-App": "capacity-download"})
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError(f"fixture proxy returned {reply.status}")
        first = reply.read(1)
        if not first:
            raise RuntimeError("fixture sent no body")
        first_ms = 1000 * (time.perf_counter() - started)
        digest.update(first)
        count = len(first)
        while block := reply.read(len(BLOCK)):
            digest.update(block)
            count += len(block)
    if count != SIZE or digest.hexdigest() != expected:
        raise RuntimeError("fixture download changed in transit")
    return {"framing": name, "bytes": count, "sha256": digest.hexdigest(),
            "first_body_ms": round(first_ms, 3), "elapsed_ms": round(1000 * (time.perf_counter() - started), 3)}


def kernel_peak(pid):
    if sys.platform.startswith("linux"):
        for row in Path(f"/proc/{pid}/status").read_text().splitlines():
            if row.startswith("VmHWM:"):
                return int(row.split()[1]) * 1024
        raise RuntimeError("kernel peak RSS unavailable")
    import psutil
    return psutil.Process(pid).memory_info().peak_wset


def native_hash(pid):
    if sys.platform.startswith("linux"):
        paths = {row.split(None, 5)[5] for row in Path(f"/proc/{pid}/maps").read_text().splitlines()
                 if row.endswith("/_chimera_core.so")}
        if not paths:
            return None
        if len(paths) != 1:
            raise RuntimeError("ambiguous mapped native library")
        library = Path(paths.pop())
    else:
        from verify_node_source_parity import windows_runtime_root
        library = windows_runtime_root(pid) / "chimera_tp/_chimera_core.dll"
    return hashlib.sha256(library.read_bytes()).hexdigest()


def measure(root, repeats=1):
    if not 1 <= repeats <= 8:
        raise ValueError("repeats must be from one to eight")
    root = Path(root).resolve(strict=True)
    runner = Path(__file__).with_name("measure_daemon_cli.py").resolve()
    proxy_source = root / "chimera_tp/platform/egress_membrane.py"
    code_sha = hashlib.sha256(proxy_source.read_bytes()).hexdigest()
    began = datetime.now(timezone.utc).isoformat()
    expected = hashlib.sha256()
    for _ in range(BLOCKS):
        expected.update(BLOCK)
    with tempfile.TemporaryDirectory(prefix="chimera-download-") as folder, \
            http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin) as origin:
        home = Path(folder)
        cfg = dict(node_name="egress-download-fixture", role="server", dashboard_bind="127.0.0.1:0",
                   beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1,
                   edge_proxy_port=-1, immortal_v4_port=0, immortal_v6_port=-1, nat_punch_port=0,
                   phantom_enabled=False, peer_ipv4="", peer_ipv6="", allowed_query_roots=[folder],
                   search_roots=[], edge_targets={})
        (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        env = dict(os.environ, HOME=folder, USERPROFILE=folder, LOCALAPPDATA=folder, APPDATA=folder)
        # Both arms compile the same cold imports regardless of pre-existing release bytecode.
        command = [sys.executable, "-I", "-B", "-S", "-X", f"pycache_prefix={home / 'bytecode'}",
                   str(runner), "--service", str(root), folder]
        thread = threading.Thread(target=origin.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryFile() as errors, subprocess.Popen(
                command, env=env, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as child:
                try:
                    port = read_port(child)

                    def beacon():
                        state = request(port, "/.well-known/chimera.json")
                        if state["pid"] != child.pid or state["node_name"] != cfg["node_name"]:
                            raise RuntimeError("unexpected daemon identity")
                        return state

                    state = beacon()
                    proxy = int(state["egress_proxy_port"])
                    if proxy < 1 or proxy in {9781, 9791}:
                        raise RuntimeError("expected an isolated Egress listener")
                    ready_peak = kernel_peak(child.pid)
                    mapped = native_hash(child.pid)
                    rows = []
                    for trial in range(1, repeats + 1):
                        for name in ("fixed", "chunked"):
                            row = download(proxy, origin.server_port, name, expected.hexdigest())
                            row["trial"] = trial
                            row["beacon_peak_bytes"] = beacon()["zero_weight"]["daemon_peak_rss_bytes"]
                            row["peak_bytes"] = kernel_peak(child.pid)
                            rows.append(row)
                finally:
                    child.stdin.close()
                    try:
                        child.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        child.terminate()
                        child.wait(timeout=5)
                if child.returncode:
                    raise RuntimeError(f"private daemon exit {child.returncode}")
        finally:
            origin.shutdown()
            thread.join(timeout=3)
        if hashlib.sha256(proxy_source.read_bytes()).hexdigest() != code_sha:
            raise RuntimeError("Egress source changed during the trial")
        return {"utc": began, "root": str(root), "source_sha256": code_sha,
                "version": state["package_version"], "native_sha256": mapped,
                "ready_peak_bytes": ready_peak, "rows": rows, "child_exit": child.returncode}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--repeats", type=int, choices=range(1, 9), default=1)
    args = parser.parse_args()
    print(json.dumps(measure(args.root, args.repeats), ensure_ascii=True))
