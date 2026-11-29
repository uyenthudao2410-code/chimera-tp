"""Ownership barriers, retry and clock continuity for server socket handoff."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from io import BytesIO
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from chimera_tp import phantom_parking as parking
from chimera_tp import phantom_tunnel as wire


class ReadersTests(unittest.TestCase):
    def test_close_waits_for_handoff_owner_to_release_sockets(self):
        gate = parking.TransportReaders()
        closing = threading.Event()

        def close():
            closing.set()
            gate.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with gate.freeze():
                shutdown = pool.submit(close)
                self.assertTrue(closing.wait(2))
                with gate._changed:
                    self.assertTrue(gate._changed.wait_for(lambda: gate._closing, 2))
                self.assertFalse(shutdown.done())
                with self.assertRaises(parking.TransportBusy):
                    gate.retire()
            shutdown.result(timeout=2)

    def test_offer_in_progress_times_out_and_future_readers_resume(self):
        gate = parking.TransportReaders()
        started, finish = threading.Event(), threading.Event()

        def offer(_):
            started.set()
            return finish.wait(3)

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = pool.submit(gate.offer, offer, {})
            self.assertTrue(started.wait(2))
            try:
                with self.assertRaises(parking.TransportBusy), gate.freeze(timeout=0.02):
                    self.fail("in-flight negotiation was admitted to handoff")
            finally:
                finish.set()
            self.assertTrue(result.result(timeout=2))
            with gate.freeze():
                new_reader = threading.Event()
                task = pool.submit(gate.run, new_reader.set)
                with self.assertRaises(parking.TransportBusy):
                    gate.offer(offer, {})
                self.assertFalse(new_reader.wait(0.02))
            task.result(timeout=2)
            self.assertTrue(new_reader.is_set())

    def test_retirement_wakes_blocked_readers_without_running_new_work(self):
        gate = parking.TransportReaders()
        started = threading.Event()
        finishing = threading.Event()

        def read_loop():
            started.set()
            while not (gate.requested and gate.at_boundary()):
                finishing.wait(0.002)

        with ThreadPoolExecutor(max_workers=2) as pool:
            task = pool.submit(gate.run, read_loop)
            self.assertTrue(started.wait(2))
            with gate.freeze():
                waiting = pool.submit(gate.run, self.fail, "late reader touched the old socket")
                gate.retire()
            task.result(timeout=2)
            waiting.result(timeout=2)
        with self.assertRaises(parking.TransportBusy):
            gate.retire()


class SessionTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        listen = stack.enter_context(socket.socket())
        listen.bind(("127.0.0.1", 0))
        listen.listen()
        self.port = listen.getsockname()[1]
        tcp = stack.enter_context(socket.create_connection(listen.getsockname(), 1))
        self.app = stack.enter_context(listen.accept()[0])
        udp = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        peer = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        udp.bind(("127.0.0.1", 0))
        peer.bind(("127.0.0.1", 0))
        udp.connect(peer.getsockname())
        self.server = self.fresh()
        self.session = wire._ServerSession(13, b"x" * 32, b"y" * 8, punched=True, sock=udp,
                                           peer_udp=peer.getsockname(), last_peer_counter=41)
        self.stream = wire._TunnelStream(71, tcp, open_acked=True, open_target_port=self.port,
                                         next_tx_seq=23, rx_next_seq=17)
        self.session.conns[71] = self.stream
        self.server._sessions[13] = self.session
        self.session.last_rx = time.monotonic() - 130

    def fresh(self):
        server = wire.PhantomTunnelServer(fallback_port=-1, allowed_forward_ports=[self.port],
                                         parking=parking.TransportReaders())
        self.addCleanup(server.close)
        return server

    def external_app(self):
        fd = self.app.fileno()
        app = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", "-c",
             "import socket,sys\nwith socket.socket(fileno=int(sys.argv[1])) as app:\n"
             " for line in sys.stdin.buffer: app.sendall(line.rstrip(b'\\n'))", str(fd)],
            pass_fds=(fd,), stdin=subprocess.PIPE,
        )
        self.addCleanup(app.wait, timeout=3)
        self.addCleanup(app.stdin.close)
        self.app.close()
        return app.stdin

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux socket inodes")
    def test_in_process_application_cannot_be_retired_with_its_tunnel(self):
        with self.server._parking.freeze():
            with self.assertRaisesRegex(parking.TransportBusy, "owns the application endpoint"):
                with parking.capture_session(self.server):
                    self.fail("retirement would close the application side of the connection")
        self.assertEqual(self.server._tx_counter, 0)

    def test_capture_declines_pending_protocol_state_before_reserving_nonces(self):
        with self.server._parking.freeze():
            for changes in ({"tx_buffer": {22: (0, b"x", 1., 0, 1.)}}, {"rx_chunks": {20: b"x"}},
                            {"open_acked": False}, {"rx_fin_seq": 17}, {"tx_fin_seq": 23},
                            {"tx_eof_local": True}, {"rx_eof_sent": True}, {"closed": True}):
                with self.subTest(changes=changes), patch.multiple(self.stream, **changes):
                    with self.assertRaises(parking.TransportBusy), parking.capture_session(self.server):
                        self.fail("unstable stream admitted")
                    self.assertEqual(self.server._tx_counter, 0)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux socket inodes")
    def test_handoff_requires_matching_descriptors_policy_and_native_report(self):
        self.external_app()
        with self.server._parking.freeze(), parking.capture_session(self.server) as held:
            new = self.fresh()
            with self.assertRaises(ValueError):
                parking.restore_session(new, BytesIO(held.reader_record), held.sockets[::-1])
            with self.assertRaisesRegex(ValueError, "missing native"):
                parking.restore_session(new, BytesIO(held.reader_record), held.sockets)
            stamp = time.monotonic_ns()
            good = parking.HANDOFF_REPORT.pack(b"PHR1", 13, 256, 44, stamp, 156, 156)
            for sid, reserved, counter, clock in ((12, 256, 44, stamp), (13, 255, 44, stamp),
                                                  (13, 256, 40, stamp), (13, 256, 44, 0),
                                                  (13, 256, 44, stamp + 10**12)):
                report = parking.HANDOFF_REPORT.pack(b"PHR1", sid, reserved, counter, clock, 156, 156)
                with self.subTest(counter=counter, clock=clock), self.assertRaises(ValueError):
                    parking.restore_session(new, BytesIO(held.reader_record + report), held.sockets)
            new.allowed_forward_ports.clear()
            with self.assertRaises(parking.TransportBusy):
                parking.restore_session(new, BytesIO(held.reader_record + good), held.sockets)
            self.assertFalse(new._sessions)
            self.assertFalse(new._threads)
            self.assertEqual(self.server._tx_counter, 256)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux socket inodes")
    def test_handoff_resumes_timers_fec_counters_and_keeps_kernel_bytes(self):
        external = self.external_app()
        self.stream.fec_tx_start = 21
        self.stream.fec_tx_group = [b"pending parity member"]
        self.stream.fec_rx_cache = {16: b"delivered"}
        with self.server._parking.freeze(), parking.capture_session(self.server) as held:
            stamp = time.monotonic_ns()
            report = parking.HANDOFF_REPORT.pack(b"PHR1", 13, 256, 44, stamp, 156, 156)
            new = self.fresh()
            # Hold these two readers outside the protocol to inspect the exact
            # state they would start with. The Linux A/B runs the real threads.
            with patch.object(new, "_start_pump"), patch.object(new, "_start_reader", return_value=threading.Thread()):
                resumed = parking.restore_session(new, BytesIO(held.reader_record + report), held.sockets)
                new._threads.clear()
            self.server._parking.retire()
            self.assertEqual(resumed.last_peer_counter, 44)
            self.assertAlmostEqual(resumed.last_rx, stamp / 1e9, places=6)
            self.assertEqual((new._tx_counter, new._bytes_tx, new._bytes_rx), (256, 156, 156))
            stream = resumed.conns[71]
            self.assertEqual((stream.next_tx_seq, stream.rx_next_seq), (23, 17))
            self.assertEqual((stream.fec_tx_start, stream.fec_tx_group, stream.fec_rx_cache),
                             (21, [b"pending parity member"], {16: b"delivered"}))
            external.write(b"queued\n")
            external.flush()
            self.assertEqual(stream.tcp_sock.recv(64), b"queued")
            with new._parking.freeze(), parking.capture_session(new) as next_park:
                _, sid, first, last, rx, _ = parking.IDLE_RECORD.unpack(next_park.idle_record)
                self.assertEqual((sid, first, last, rx), (13, 257, 512, 44))
