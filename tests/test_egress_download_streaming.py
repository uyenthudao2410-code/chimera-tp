"""Real loopback downloads across the private, public, and incomplete response paths."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import http.client
import http.server
from pathlib import Path
import tempfile
import threading
import time
import unittest

from chimera_tp.platform.egress_membrane import EgressMembraneProxy


BLOCK = bytes(range(256)) * 256
REPETITIONS = 24
SIZE = len(BLOCK) * REPETITIONS


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        self.got_prefix = threading.Event()
        self.observed = threading.Event()
        self.activity = []
        suite = self

        class Origin(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(SIZE))
                self.end_headers()

            def do_GET(self):
                name = self.path.strip("/")
                chunked = name in {"public", "private"}
                self.send_response(200)
                self.send_header("Cache-Control", "private, no-store" if name == "private" else "max-age=30")
                if chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.send_header("Content-Length", str(SIZE))
                self.end_headers()
                for i in range(REPETITIONS):
                    if name == "short" and i == REPETITIONS - 1:
                        self.close_connection = True
                        return
                    if chunked:
                        self.wfile.write(f"{len(BLOCK):x}\r\n".encode("ascii"))
                    self.wfile.write(BLOCK)
                    if chunked:
                        self.wfile.write(b"\r\n")
                    if name == "private" and i == 0:
                        suite.got_prefix.set()
                        if not suite.release.wait(7):
                            self.close_connection = True
                            return
                if chunked:
                    self.wfile.write(b"0\r\n\r\n")

            def log_message(self, *_):
                pass

        self.origin = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        self.addCleanup(self.origin.server_close)
        threading.Thread(target=self.origin.serve_forever, daemon=True).start()
        self.addCleanup(self.origin.shutdown)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cassettes = Path(scratch.name)

        def observed(event, ok, status):
            self.activity.append((event, ok, status))
            self.observed.set()

        self.proxy = EgressMembraneProxy(
            listen_port=0, max_cache_bytes=1024**2, max_retries=0, enable_standby_pool=False,
            cassettes_dir=self.cassettes, on_activity=observed,
        ).start()
        self.addCleanup(self.proxy.close)
        self.addCleanup(self.release.set)

    @contextmanager
    def fetch(self, name, method="GET", headers=None):
        with closing(http.client.HTTPConnection(*self.proxy.addr, timeout=6)) as conn:
            conn.request(method, f"http://127.0.0.1:{self.origin.server_port}/{name}", headers=headers or {})
            with conn.getresponse() as response:
                self.assertEqual(response.status, 200)
                yield response

    def test_private_readers_receive_first_bytes_while_origin_waits(self):
        def download(ready):
            with self.fetch("private", headers={"X-Chimera-Record": "1"}) as reply:
                self.assertIsNone(reply.getheader("X-Chimera-Cassette"))
                head = reply.read(16)
                ready.set()
                tail = reply.read()
                return hashlib.sha256(head + tail).digest(), len(head) + len(tail)

        first, second = threading.Event(), threading.Event()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(download, first)
            try:
                self.assertTrue(self.got_prefix.wait(3))
                b = pool.submit(download, second)
                self.assertTrue(first.wait(3), "the origin has not finished its first response")
                self.assertTrue(second.wait(3), "an independent reader waited for the original transfer")
            finally:
                self.release.set()
            expected = hashlib.sha256(BLOCK * REPETITIONS).digest(), SIZE
            self.assertEqual(a.result(timeout=5), expected)
            self.assertEqual(b.result(timeout=5), expected)
        self.assertEqual(list(self.cassettes.iterdir()), [])

    def test_public_chunked_keeps_prefix_and_records_only_preview(self):
        with self.fetch("public", headers={"X-Chimera-Record": "1"}) as reply:
            cassette_id = reply.getheader("X-Chimera-Cassette")
            self.assertEqual(reply.getheader("Transfer-Encoding"), "chunked")
            self.assertEqual(reply.read(), BLOCK * REPETITIONS)
        self.assertIsNotNone(cassette_id)
        deadline = time.monotonic() + 3
        while (record := self.proxy.get_cassette(cassette_id)) is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(record)
        self.assertEqual(record["body_size"], SIZE)
        self.assertEqual(record["body_preview"], BLOCK[:4096].decode("utf-8", errors="replace"))
        self.assertEqual(record["error"], "")
        self.assertEqual(self.proxy._cache_bytes, 0)

    def test_head_preserves_length_and_constant_size_download_is_complete(self):
        with self.fetch("fixed", "HEAD") as reply:
            self.assertEqual(reply.getheader("Content-Length"), str(SIZE))
            self.assertEqual(reply.read(), b"")
        with self.fetch("fixed", headers={"X-Chimera-Bypass": "1"}) as reply:
            self.assertEqual(reply.getheader("X-Chimera-Membrane"), "BYPASS")
            self.assertEqual(reply.getheader("Content-Length"), str(SIZE))
            self.assertEqual(reply.read(), BLOCK * REPETITIONS)

    def test_early_origin_close_marks_transfer_incomplete(self):
        with self.fetch("short") as reply:
            with self.assertRaises(http.client.IncompleteRead) as error:
                reply.read()
        self.assertEqual(len(error.exception.partial), SIZE - len(BLOCK))
        self.assertTrue(self.observed.wait(3))
        self.assertEqual(self.activity, [("egress.forward", False, 200)])
        self.assertEqual(self.proxy._cache_bytes, 0)


if __name__ == "__main__":
    unittest.main()
