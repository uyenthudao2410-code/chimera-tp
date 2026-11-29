"""Native Wave 3 maintenance with real half-closed and backpressured loopback streams."""

from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest


HERE = Path(__file__).resolve()
SOURCE = HERE.parents[1] / "native/chimera_core/c_linux/chimera_spine.c"
BLOCK = bytes(range(256)) * 256
SIZE = len(BLOCK) * 48
EXPECTED = hashlib.sha256(BLOCK * 48).hexdigest()


def body_digest(reader, length):
    digest = hashlib.sha256()
    remaining = length
    while remaining:
        block = reader.read(min(remaining, len(BLOCK)))
        if not block:
            break
        digest.update(block)
        remaining -= len(block)
    return {"bytes": length - remaining, "sha256": digest.hexdigest()}


class Backend(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline()
        if not line:
            return
        path = line.split()[1]
        headers = http.client.parse_headers(self.rfile)
        size = int(headers.get("Content-Length", "0"))
        if path == b"/identity":
            self.finish_http(str(os.getpid()).encode())
            return
        if path == b"/early":
            self.finish_http(b"ready")
            self.request.shutdown(socket.SHUT_WR)
        elif path == b"/duplex":
            self.wfile.write(f"HTTP/1.1 200 OK\r\nContent-Length: {SIZE}\r\nConnection: close\r\n\r\n".encode())

            def send_response():
                for _ in range(SIZE // len(BLOCK)):
                    self.wfile.write(BLOCK)

            writer = threading.Thread(target=send_response)
            writer.start()
        elif path == b"/hold":
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        result = body_digest(self.rfile, size)
        if path == b"/duplex":
            writer.join(timeout=7)
        if path == b"/hold":
            self.finish_http(result["sha256"].encode("ascii"))
        folder = self.server.result_dir
        tmp = folder / "digest.tmp"
        tmp.write_text(json.dumps(result), encoding="ascii")
        tmp.replace(folder / "digest.json")

    def finish_http(self, data):
        self.wfile.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def unused_port():
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port, path, method="GET"):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
        conn.request(method, path, headers={"Connection": "close"})
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError(f"{path} returned {res.status}")
        return res.read()


def local_start(sock, port, path):
    sock.settimeout(7)
    sock.connect(("127.0.0.1", port))
    sock.sendall(f"POST /{path} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {SIZE}\r\nConnection: close\r\n\r\n".encode())


def finish_upload(sock):
    for _ in range(SIZE // len(BLOCK)):
        sock.sendall(BLOCK)
    sock.shutdown(socket.SHUT_WR)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "requires Linux and cc")
class NativeStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="spine-build-")
        cls.addClassCleanup(directory.cleanup)
        cls.binary = Path(directory.name) / "spine"
        subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread",
                        str(SOURCE), "-o", str(cls.binary)], check=True, timeout=30)

    def test_independent_health_listeners_report_actual_ports_and_keep_python_asleep(self):
        from contextlib import ExitStack

        with ExitStack() as stack:
            services = []
            for _ in range(2):
                proc = stack.enter_context(subprocess.Popen(
                    [str(self.binary), "--port", "0", "--organ-port", "0"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True))
                stack.callback(proc.terminate)
                self.assertTrue(select.select([proc.stdout], [], [], 3)[0], "native readiness timed out")
                ready = json.loads(proc.stdout.readline())
                self.assertEqual(ready["pid"], proc.pid)
                self.assertIn(ready["port"], range(1, 65536))
                services.append((proc, ready["port"]))
            self.assertNotEqual(services[0][1], services[1][1])
            for _ in range(4):
                for proc, port in services:
                    state = json.loads(request(port, "/healthz"))
                    self.assertEqual((state["pid"], state["port"]), (proc.pid, port))
                    self.assertEqual(state["organ_wakes"], 0)
                    self.assertEqual(state["requests_proxied"], 0)
                    self.assertEqual(Path(f"/proc/{proc.pid}/exe").resolve(), self.binary)
                    self.assertFalse(Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().strip())

    def test_invalid_listen_port_fails_before_opening_any_listener(self):
        for args in ([], ["-1"], ["65536"], ["42x"], ["0.0"], [""]):
            with self.subTest(args=args):
                result = subprocess.run([str(self.binary), "--port", *args], capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")

    @contextmanager
    def spine(self):
        port, backend = unused_port(), unused_port()
        while backend == port:
            backend = unused_port()
        with tempfile.TemporaryDirectory(prefix="spine-stream-") as work:
            folder = Path(work)
            args = [str(self.binary), "--port", str(port), "--organ-port", str(backend), "--idle-secs", "1",
                    "--organ-cmd", sys.executable, "-I", "-B", "-S", str(HERE), "backend", str(backend), work]
            with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as service:
                try:
                    if not select.select([service.stdout], [], [], 3)[0]:
                        self.fail("native readiness timeout")
                    self.assertEqual(json.loads(service.stdout.readline())["pid"], service.pid)
                    yield service, port, folder
                finally:
                    if service.poll() is None:
                        service.terminate()
                    try:
                        service.wait(timeout=7)
                    except subprocess.TimeoutExpired:
                        service.kill()
                        service.wait(timeout=3)
                        self.fail("native service failed to finish after its clients closed")

    def assert_received(self, directory):
        path = directory / "digest.json"
        deadline = time.monotonic() + 3
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(path.is_file(), "upstream did not complete the request")
        self.assertEqual(json.loads(path.read_text()), {"bytes": SIZE, "sha256": EXPECTED})

    def test_peer_fin_keeps_the_upload_half_open(self):
        with self.spine() as (_, port, folder), closing(socket.socket()) as client:
            local_start(client, port, "early")
            with closing(client.makefile("rb")) as reader:
                self.assertTrue(reader.read().endswith(b"\r\n\r\nready"))
            finish_upload(client)
            self.assert_received(folder)

    def test_duplex_with_a_slow_response_reader(self):
        with self.spine() as (_, port, folder), closing(socket.socket()) as client:
            client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
            local_start(client, port, "duplex")
            with closing(client.makefile("rb")) as reader:
                self.assertIn(b"200 OK", reader.readline())
                headers = http.client.parse_headers(reader)
                self.assertEqual(int(headers["Content-Length"]), SIZE)
                finish_upload(client)
                self.assertEqual(body_digest(reader, SIZE), {"bytes": SIZE, "sha256": EXPECTED})
            self.assert_received(folder)

    def test_busy_sleep_reports_the_actual_worker_state(self):
        with self.spine() as (_, port, folder), closing(socket.socket()) as client:
            local_start(client, port, "hold")
            with closing(client.makefile("rb")) as reader:
                self.assertEqual(reader.readline(), b"HTTP/1.1 100 Continue\r\n")
                self.assertEqual(reader.readline(), b"\r\n")
                status = json.loads(request(port, "/v1/spine/sleep-organ", "POST"))
                self.assertFalse(status["slept"])
                self.assertEqual(status["python_organ_state"], "awake")
                self.assertEqual(json.loads(request(port, "/v1/spine/status"))["active_requests"], 1)
                finish_upload(client)
                self.assertTrue(reader.read().endswith(EXPECTED.encode()))
            self.assert_received(folder)

    def test_maintenance_drains_open_requests_for_http_and_sigterm(self):
        for action in ("http", "signal"):
            with self.subTest(action=action), self.spine() as (proc, port, folder), closing(socket.socket()) as client:
                local_start(client, port, "hold")
                with closing(client.makefile("rb")) as reader:
                    self.assertEqual(reader.readline(), b"HTTP/1.1 100 Continue\r\n")
                    self.assertEqual(reader.readline(), b"\r\n")
                    if action == "http":
                        self.assertTrue(json.loads(request(port, "/v1/spine/shutdown", "POST"))["shutting_down"])
                    else:
                        proc.send_signal(signal.SIGTERM)
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                                pass
                        except ConnectionRefusedError:
                            break
                        time.sleep(0.02)
                    else:
                        self.fail("new clients still admitted during shutdown")
                    self.assertIsNone(proc.poll(), "service exited with an open request")
                    # An active upload can legitimately be quieter than the organ idle threshold.
                    if action == "signal":
                        time.sleep(1.8)
                        self.assertIsNone(proc.poll(), "idle timer interrupted maintenance drain")
                    finish_upload(client)
                    self.assertTrue(reader.read().endswith(EXPECTED.encode()))
                self.assert_received(folder)
                self.assertEqual(proc.wait(timeout=4), 0)

    def test_maintenance_ignores_an_unfinished_request_header(self):
        with self.spine() as (proc, port, _), closing(socket.socket()) as client:
            client.connect(("127.0.0.1", port))
            client.sendall(b"GET /identity HTTP/1.1\r\n")
            # A second completed request establishes that the listener has accepted both.
            self.assertEqual(json.loads(request(port, "/healthz"))["pid"], proc.pid)
            proc.send_signal(signal.SIGTERM)
            try:
                result = proc.wait(timeout=2.5)
            finally:
                client.close()
            self.assertEqual(result, 0)

    def test_spawned_backend_does_not_inherit_the_front_listener(self):
        with self.spine() as (proc, port, _):
            child = int(request(port, "/identity"))
            self.assertNotEqual(proc.pid, child)
            entities = Path(f"/proc/{proc.pid}/net/tcp").read_text().splitlines()[1:]
            inode = next(row.split()[9] for row in entities if row.split()[3] == "0A"
                         and int(row.split()[1].split(":")[1], 16) == port)
            targets = []
            for fd in Path(f"/proc/{child}/fd").iterdir():
                try:
                    targets.append(os.readlink(fd))
                except FileNotFoundError:
                    continue
            self.assertNotIn(f"socket:[{inode}]", targets)


if __name__ == "__main__":
    if sys.argv[1:2] == ["backend"]:
        with Server(("127.0.0.1", int(sys.argv[2])), Backend) as server:
            server.result_dir = Path(sys.argv[3])
            server.serve_forever()
    else:
        unittest.main()
