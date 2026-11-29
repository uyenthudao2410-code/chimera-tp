import http.client
import http.server
from contextlib import ExitStack, closing, nullcontext
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from chimera_tp.http_handoff import HttpHandlersBusy, ManagedHttpListeners
from chimera_tp.listener_activation import ServiceReaderStartup, service_reader_thread
from chimera_tp.phantom_parking import TransportBusy, TransportReaders
from chimera_tp.platform.immortal_jobs import ImmortalJobEngine


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, *_args):
        pass


class TestServiceReaderStartup(unittest.TestCase):
    def test_independent_generations_wait_for_their_own_manager_decision(self):
        selected, rejected = ServiceReaderStartup(), ServiceReaderStartup()
        ran = []
        with selected.during_construction():
            first = service_reader_thread(ran.append, "selected")
            with rejected.during_construction():
                second = service_reader_thread(ran.append, "rejected")
            third = service_reader_thread(ran.append, "also selected")
        normal = service_reader_thread(ran.append, "normal")
        for thread in (first, second, third, normal):
            thread.start()
        try:
            normal.join(timeout=2)
            self.assertEqual(ran, ["normal"])
            rejected.decide(False)
            second.join(timeout=2)
            self.assertFalse(second.is_alive())
            self.assertEqual(ran, ["normal"])
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                rejected.decide(True)
            selected.decide(True)
        finally:
            selected.decide(False)
            rejected.decide(False)
            for thread in (first, second, third, normal):
                thread.join(timeout=2)
        self.assertCountEqual(ran, ["normal", "selected", "also selected"])


class TestManagedConnections(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.readers = TransportReaders()
        self.group = ManagedHttpListeners(self.readers)
        self.servers = {}
        for name in ("anchor", "egress", "peer-egress"):
            srv = self.group.bind(name, http.server.ThreadingHTTPServer, ("127.0.0.1", 0), _Handler)
            self.stack.callback(srv.server_close)
            self.servers[name] = srv
        self.stack.callback(self.group.close)
        self.group.set_accepting(True)

    def connect(self, name):
        address = self.servers[name].server_address
        return self.stack.enter_context(socket.create_connection(address, timeout=3))

    def wait_counts(self, expected):
        limit = time.monotonic() + 2
        while self.group.active_connections() != expected and time.monotonic() < limit:
            time.sleep(0.005)
        self.assertEqual(self.group.active_connections(), expected)

    def response(self, client):
        with http.client.HTTPResponse(client) as response:
            response.begin()
            self.assertEqual((response.status, response.read()), (200, b"OK"))

    def test_each_handler_refuses_release_then_completes_on_same_connection(self):
        for name in self.servers:
            with self.subTest(name=name):
                client = self.connect(name)
                client.sendall(b"GET / HTTP/1.0\r\n")
                self.wait_counts({name: 1})
                with self.assertRaises(HttpHandlersBusy) as busy, self.group.quiesce():
                    self.fail("busy handler accepted for release")
                self.assertEqual(busy.exception.counts, {name: 1})
                client.sendall(b"\r\n")
                self.response(client)
                client.close()
                self.wait_counts({})

    def test_new_connections_wait_across_all_listeners_and_resume_on_abort(self):
        queued = []
        with self.assertRaisesRegex(RuntimeError, "candidate unavailable"), self.group.quiesce():
            for name in self.servers:
                client = self.connect(name)
                client.sendall(b"GET / HTTP/1.0\r\n\r\n")
                client.settimeout(0.05)
                with self.assertRaises(TimeoutError):
                    client.recv(1)
                client.settimeout(3)
                queued.append(client)
            self.assertEqual(self.group.active_connections(), {})
            raise RuntimeError("candidate unavailable")
        for client in queued:
            self.response(client)

    def test_retired_generation_never_consumes_queued_client(self):
        with self.group.quiesce(), self.readers.freeze():
            client = self.connect("peer-egress")
            client.sendall(b"GET / HTTP/1.0\r\n\r\n")
            self.readers.retire()
        with self.assertRaisesRegex(RuntimeError, "retired"):
            self.group.set_accepting(True)
        client.settimeout(0.1)
        with self.assertRaises(TimeoutError):
            client.recv(1)
        self.assertEqual(self.group.active_connections(), {})


class TestDaemonMaintenanceDuringHandoff(unittest.TestCase):
    def setUp(self):
        from chimera_tp.dashboard import ChimeraDaemon

        self.readers = TransportReaders()
        self.daemon = ChimeraDaemon.__new__(ChimeraDaemon)
        self.daemon._stop = threading.Event()
        self.daemon._run_lock = threading.Lock()
        self.daemon._scheduler_lock = threading.Lock()
        self.daemon._ephemeral_mode = True
        self.daemon._http_acceptor = SimpleNamespace(quiesce=lambda: nullcontext(self.readers))
        self.daemon.platform = SimpleNamespace(jobs=SimpleNamespace(hold_if_idle=nullcontext))
        self.daemon.config = SimpleNamespace(sentinel_interval_s=300)
        self.daemon.ops_dir = None
        self.daemon.auto_seed_on_empty = True
        self.daemon.invalidate_status_cache = lambda: None
        self.entered = threading.Event()
        self.release = threading.Event()

    def hold(self, *args, **kwargs):
        self.entered.set()
        if not self.release.wait(4):
            raise TimeoutError("test worker missed release")
        return {"total_runs": 1}

    def exercise(self, target, refusal):
        thread = threading.Thread(target=target)
        thread.start()
        try:
            self.assertTrue(self.entered.wait(3))
            with self.assertRaisesRegex(TransportBusy, refusal), self.daemon.pause_for_handoff():
                self.fail("the daemon attempted to retire during maintenance")
            self.release.set()
            lock = self.daemon._scheduler_lock if target == self.daemon._scheduler_loop else self.daemon._run_lock
            self.assertTrue(lock.acquire(timeout=3))
            lock.release()
            with self.daemon.pause_for_handoff(), self.readers.freeze():
                self.readers.retire()
            self.assertTrue(self.daemon._stop.is_set())
        finally:
            self.release.set()
            self.daemon._stop.set()
            thread.join(timeout=4)
        self.assertFalse(thread.is_alive())

    def test_scheduler_pass_blocks_handoff_then_idle_wait_allows_retirement(self):
        self.daemon.store = SimpleNamespace(get_dashboard_state=self.hold)
        self.exercise(self.daemon._scheduler_loop, "scheduler")

    def test_manual_cycle_blocks_handoff_and_a_retired_daemon_rejects_next_cycle(self):
        self.daemon.store = None
        with patch("chimera_tp.dashboard.run_daily_autopilot", side_effect=self.hold):
            self.exercise(self.daemon.run_cycle, "maintenance cycle")
            with self.assertRaisesRegex(RuntimeError, "stopping"):
                self.daemon.run_cycle()


class TestJournalDuringHandoff(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.path = Path(self.home.name) / "jobs.sqlite"
        self.jobs = ImmortalJobEngine(self.path)
        self.addCleanup(self.jobs.close)

    def test_preexisting_unfinished_job_blocks_until_its_checkpoint(self):
        job = self.jobs.create_job(name="invoice", total_steps=1)
        with self.assertRaisesRegex(TransportBusy, "still running"), self.jobs.hold_if_idle():
            self.fail("running durable job was not observed")
        self.jobs.checkpoint_step(job["job_id"], "render")
        with self.jobs.hold_if_idle():
            pass
        self.assertEqual(self.jobs.stats()["completed_jobs"], 1)

    def test_competing_writer_causes_refusal_and_abort_releases_reservation(self):
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(TransportBusy, "reserve"), self.jobs.hold_if_idle():
                self.fail("another connection still owned the write transaction")
            other.rollback()
            with self.assertRaisesRegex(RuntimeError, "rollback"), self.jobs.hold_if_idle():
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    other.execute("BEGIN IMMEDIATE")
                raise RuntimeError("rollback")
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        self.assertEqual(self.jobs.create_job(name="next")["status"], "running")


if __name__ == "__main__":
    unittest.main()
