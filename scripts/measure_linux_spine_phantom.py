"""Carry a generated upload through the live PHANTOM Egress bridge while a private C11 spine drains."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = "native/chimera_core/c_linux/chimera_spine.c"
SCRIPT = "scripts/measure_linux_spine_phantom.py"
BLOCK = bytes(range(256)) * 128
COUNT = 8
SIZE = COUNT * len(BLOCK)
DIGEST = hashlib.sha256(BLOCK * COUNT).hexdigest()


def rendezvous(ticket):
    if uuid.UUID(hex=ticket).hex != ticket:
        raise ValueError("invalid fixture identity")
    return Path("/dev/shm") / ("chimera-spine-stream-" + ticket)


def wait_for(path, seconds, process=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"fixture exited {process.returncode} before {path.name}")
        time.sleep(0.04)
    raise TimeoutError(f"timed out waiting for {path.name}")


def publish(path, payload):
    tmp = path.with_suffix(".part")
    with tmp.open("x", encoding="ascii") as stream:
        json.dump(payload, stream)
    tmp.rename(path)


class Upload(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        folder = self.server.fixture
        if (self.path != "/" + self.server.ticket or self.headers.get("Content-Length") != str(SIZE)
                or self.headers.get("Transfer-Encoding") or (folder / "started.json").exists()):
            self.send_error(404)
            return
        self.connection.settimeout(15)
        first = self.rfile.read(len(BLOCK))
        if first != BLOCK:
            self.send_error(400)
            return
        publish(folder / "started.json", {"pid": os.getpid(), "first_bytes": len(first)})
        wait_for(folder / "draining.json", 9)
        self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        digest = hashlib.sha256(first)
        total = len(first)
        while total < SIZE:
            chunk = self.rfile.read(min(len(BLOCK), SIZE - total))
            if not chunk:
                raise EOFError("upload closed before the final byte")
            total += len(chunk)
            digest.update(chunk)
        result = {"bytes": total, "sha256": digest.hexdigest()}
        publish(folder / "received.json", result)
        body = json.dumps(result).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, *_):
        pass


def worker(port, ticket):
    with http.server.HTTPServer(("127.0.0.1", port), Upload) as server:
        server.ticket = ticket
        server.fixture = rendezvous(ticket)
        server.serve_forever()


def json_get(port, path):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
        conn.request("GET", path, headers={"Connection": "close"})
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError(f"{path} returned {res.status}")
        return json.loads(res.read(512 * 1024))


def rss(pid):
    rows = Path(f"/proc/{pid}/status").read_text().splitlines()
    return {line.split(":")[0]: int(line.split()[1]) for line in rows
            if line.startswith(("VmRSS:", "VmHWM:", "PPid:"))}


def serve_fixture(ticket):
    job = Path.cwd().resolve(strict=True)
    folder = rendezvous(ticket)
    if not job.is_relative_to("/mnt/chimera-dev"):
        raise RuntimeError("expected an admitted job on the build volume")
    binary = job / "spine"
    command = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", SOURCE, "-o", str(binary)]
    subprocess.run(command, check=True, timeout=25, env=dict(os.environ, TMPDIR=str(job)))
    folder.mkdir(mode=0o700)
    backend = socket.socket()
    try:
        backend.bind(("127.0.0.1", 0))
        private = backend.getsockname()[1]
        args = [str(binary), "--port", "0", "--organ-port", str(private), "--idle-secs", "1",
                "--organ-cmd", sys.executable, "-I", "-B", "-S", str(job / SCRIPT), "worker", str(private), ticket]
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as service:
            try:
                if not select.select([service.stdout], [], [], 4)[0]:
                    raise TimeoutError("native readiness")
                hello = json.loads(service.stdout.readline())
                port = hello["port"]
                if not 0 < port <= 65535 or port == private:
                    raise RuntimeError("invalid or conflicting native listener")
                backend.close()
                status = json_get(port, "/v1/spine/status")
                if (hello["pid"], status["pid"], status["python_organ_state"]) != (
                        service.pid, service.pid, "sleeping_0_bytes"):
                    raise RuntimeError("private service identity mismatch")
                source_sha = hashlib.sha256((job / SOURCE).read_bytes()).hexdigest()
                publish(folder / "ready.json", {"ticket": ticket, "port": port, "pid": service.pid,
                                               "source": source_sha})
                cold = rss(service.pid)
                wait_for(folder / "started.json", 22, service)
                started = json.loads((folder / "started.json").read_bytes())
                child = started["pid"]
                active = {"spine": rss(service.pid), "backend": rss(child)}
                status = json_get(port, "/v1/spine/status")
                if active["backend"]["PPid"] != service.pid or status["active_requests"] != 1:
                    raise RuntimeError("private upload has no matching backend")
                service.send_signal(signal.SIGTERM)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                            pass
                    except ConnectionRefusedError:
                        break
                    time.sleep(0.02)
                else:
                    raise RuntimeError("spine still accepts new connections")
                stop = time.monotonic()
                time.sleep(1.8)
                if service.poll() is not None or rss(child)["PPid"] != service.pid:
                    raise RuntimeError("maintenance interrupted the existing upload")
                publish(folder / "draining.json", {"alive_s": time.monotonic() - stop})
                wait_for(folder / "received.json", 18, service)
                received = json.loads((folder / "received.json").read_bytes())
                code = service.wait(timeout=8)
                if code or received != {"bytes": SIZE, "sha256": DIGEST}:
                    raise RuntimeError("private transfer failed its acceptance check")
                return {"source": source_sha, "binary": hashlib.sha256(binary.read_bytes()).hexdigest(),
                        "pid": service.pid, "before_kib": cold, "active_kib": active, "service_exit": code,
                        "while_draining": json.loads((folder / "draining.json").read_bytes()),
                        "new_connections_refused": True, "received": received}
            finally:
                if service.poll() is None:
                    service.terminate()
                    try:
                        service.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        service.kill()
                        service.wait(timeout=3)
    finally:
        backend.close()
        for name in ("ready", "started", "draining", "received"):
            (folder / f"{name}.json").unlink(missing_ok=True)
            (folder / f"{name}.part").unlink(missing_ok=True)
        folder.rmdir()


def run_guest(ticket, folder):
    from chimera_tp.platform.guarded_build import submit
    loader = """from pathlib import Path
import runpy, sys, zipfile
assert Path.cwd().resolve().is_relative_to('/mnt/chimera-dev')
with zipfile.ZipFile(sys.argv[0]) as bundle:
    for name in ('native/chimera_core/c_linux/chimera_spine.c', 'scripts/measure_linux_spine_phantom.py'):
        dest = Path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(bundle.read(name))
sys.argv = ['scripts/measure_linux_spine_phantom.py', 'guest', sys.argv[1]]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    with zipfile.ZipFile(Path(folder) / "proof.pyz", "x", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("__main__.py", loader)
        for name in (SOURCE, SCRIPT):
            bundle.write(ROOT / name, name)
    receipt = submit(f"python3 -I -B -S proof.pyz {ticket}", cwd=folder, expected_ssh_route="phantom_ssh",
                     reuse=False, sync=True, timeout_s=70, admission_policy={
                         "job_memory_mib": 256, "job_disk_mib": 32, "runtime_seconds": 82})
    if not receipt.get("ok"):
        raise RuntimeError(f"guest {receipt.get('attempt_id')} {receipt.get('state')}: "
                           f"{receipt.get('error') or receipt.get('stderr')}")
    return {"job": receipt["attempt_id"], "route": receipt["ssh_route"], "input": receipt["snapshot"],
            "exit": receipt["exit_code"], "worker": json.loads(receipt["stdout"])}


def read_status(reader):
    line = reader.readline(1024)
    if not line.startswith(b"HTTP/"):
        raise RuntimeError("missing HTTP status")
    return int(line.split()[1]), http.client.parse_headers(reader)


def upload(bridge, ready):
    target = f"127.0.0.1:{ready['port']}"
    with socket.create_connection(("127.0.0.1", bridge), timeout=6) as sock, sock.makefile("rb") as reader:
        sock.settimeout(15)
        sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        if read_status(reader)[0] != 200:
            raise RuntimeError("Egress did not open the private stream")
        sock.sendall(f"POST /{ready['ticket']} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {SIZE}\r\n"
                     "Connection: close\r\n\r\n".encode() + BLOCK)
        if read_status(reader)[0] != 100:
            raise RuntimeError("missing maintenance acknowledgment on original connection")
        for _ in range(COUNT - 1):
            sock.sendall(BLOCK)
        code, headers = read_status(reader)
        n = int(headers.get("Content-Length", "0"))
        if code != 200 or not 0 < n < 1024:
            raise RuntimeError("invalid final response")
        result = json.loads(reader.read(n))
        if result != {"bytes": SIZE, "sha256": DIGEST}:
            raise RuntimeError("downloaded receipt does not match the generated upload")
        return result


def measure():
    sys.path.insert(0, str(ROOT))
    from chimera_tp.platform.work_admission import peer_ssh_route
    ticket = uuid.uuid4().hex
    ph = json_get(9780, "/api/phantom/status")["client"]
    if ph["mode"] != "PHANTOM_5MS_DIRECT" or not ph["connected"] or ph.get("pong_stale"):
        raise RuntimeError("production PHANTOM is not ready")
    anchor, bridge = (int(ph["listeners"][n]) for n in ("9780", "9781"))
    before = json_get(anchor, "/.well-known/chimera.json")
    if before["node_name"] != "svhome":
        raise RuntimeError("unexpected peer")
    ssh, route = peer_ssh_route("svhome")
    if route != "phantom_ssh":
        raise RuntimeError("peer readout requires PHANTOM")
    readout = """from pathlib import Path
import os, stat, sys, time, uuid
name = sys.argv[1]
assert uuid.UUID(hex=name).hex == name
d = Path('/dev/shm/chimera-spine-stream-' + name)
end = time.monotonic() + 20
while time.monotonic() < end:
    if (d / 'ready.json').is_file():
        st = d.lstat()
        assert stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and st.st_mode & 0o077 == 0
        print((d / 'ready.json').read_text())
        sys.exit(0)
    time.sleep(.08)
sys.exit(1)
"""
    with tempfile.TemporaryDirectory(prefix="wave3-stream-") as folder, ThreadPoolExecutor(1) as pool:
        future = pool.submit(run_guest, ticket, folder)
        signal_info = subprocess.run([*ssh, "python3 -I -B -S - " + ticket], input=readout,
                                     text=True, capture_output=True, timeout=25)
        if signal_info.returncode:
            future.result()
            raise RuntimeError("private worker did not publish readiness")
        ready = json.loads(signal_info.stdout)
        if (ready["ticket"] != ticket or ready["source"] != hashlib.sha256((ROOT / SOURCE).read_bytes()).hexdigest()
                or not 1024 < ready["port"] <= 65535 or ready["pid"] == before["pid"]):
            raise RuntimeError("private worker identity mismatch")
        with closing(http.client.HTTPConnection("127.0.0.1", bridge, timeout=5)) as client:
            client.request("GET", f"http://127.0.0.1:{ready['port']}/healthz",
                           headers={"Connection": "close", "Cache-Control": "no-cache, no-store"})
            reply = client.getresponse()
            if reply.status != 200:
                raise RuntimeError(f"remote native health returned {reply.status}")
            native_health = json.loads(reply.read(4096))
        if (native_health["pid"] != ready["pid"] or native_health["port"] != ready["port"] or
                native_health["python_organ_state"] != "sleeping_0_bytes" or
                native_health["organ_wakes"] != 0 or native_health["requests_proxied"] != 0):
            raise RuntimeError("peer health did not land on the sleeping fixture")
        received = upload(bridge, ready)
        guest = future.result()
    after = json_get(anchor, "/.well-known/chimera.json")
    ph_after = json_get(9780, "/api/phantom/status")["client"]
    if after["pid"] != before["pid"] or ph_after["mode"] != ph["mode"] or ph_after.get("pong_stale"):
        raise RuntimeError("production peer or transport changed during the measurement")
    return {"peer": before["node_name"], "production_pid": after["pid"], "egress_bridge": bridge,
            "mode": ph_after["mode"], "rtt_ms": [ph["direct_rtt_ms"], ph_after["direct_rtt_ms"]],
            "native_health_from_windows": {key: native_health[key] for key in
                ("pid", "port", "rss_mib", "hwm_mib", "python_organ_state", "organ_wakes", "requests_proxied")},
            "client_received": received, **guest}


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(int(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["guest"]:
        print(json.dumps(serve_fixture(sys.argv[2])))
    else:
        print(json.dumps(measure()))
