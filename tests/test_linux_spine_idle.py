"""Linux interoperability between the native idle listener and the Python wire encoder."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import sysconfig
import tempfile
import unittest

from chimera_tp import phantom_tunnel as ph


@unittest.skipUnless(sys.platform.startswith("linux"), "requires a connected Linux UDP descriptor")
class NativeIdleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.work = tempfile.TemporaryDirectory(prefix="chimera-phantom-idle-")
        cls.addClassCleanup(cls.work.cleanup)
        native = Path(__file__).resolve().parents[1] / "native/chimera_core/c_linux"
        cc = shutil.which("cc")
        if cc is None:
            raise unittest.SkipTest("C11 compiler unavailable")
        cls.binary = Path(cls.work.name) / "spine"
        include = Path(os.getenv("CHIMERA_OPENSSL_PREFIX", "/usr")) / "include"
        if not (include / "openssl/evp.h").is_file():
            raise unittest.SkipTest("OpenSSL 3 development headers unavailable")
        command = [cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread",
                   "-DCHIMERA_PHANTOM_IDLE", "-I", str(include)]
        arch = sysconfig.get_config_var("MULTIARCH")
        if arch and (include / arch).is_dir():
            command.extend(("-I", str(include / arch)))
        command.extend((str(native / "chimera_spine.c"), str(native / "phantom_idle.c"),
                        "-l:libcrypto.so.3", "-o", str(cls.binary)))
        subprocess.run(command, check=True, timeout=45, capture_output=False)

    def setUp(self):
        self.key = os.urandom(32)
        self.session = int.from_bytes(os.urandom(4), "big")
        self.server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.server.close)
        self.client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.client.close)
        for sock in (self.client, self.server):
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(1.5)
        self.server.connect(self.client.getsockname())
        self.client.connect(self.server.getsockname())

    def state(self, first=51, last=56, received=8):
        return struct.pack("!4sIQQQ32s", b"PHI1", self.session, first, last, received, self.key)

    @contextmanager
    def resident(self, record, *, listeners=(), streams=()):
        fd = self.server.fileno()
        inherited = tuple(sock.fileno() for sock in listeners)
        if inherited:
            launcher = Path(__file__).with_name("test_listener_activation.py")
            command = [sys.executable, str(launcher), "idle", str(self.binary), str(fd), *map(str, inherited)]
        else:
            command = [self.binary, "--idle-phantom", str(fd)]
        stream_fds = tuple(sock.fileno() for sock in streams)
        if streams:
            command.extend(("--watch-streams", *map(str, stream_fds)))
        with subprocess.Popen(command, pass_fds=tuple(sorted({fd, *inherited, *stream_fds})),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(record)
                proc.stdin.flush()
                yield proc
            finally:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    self.fail("native listener did not stop on control pipe close")

    def wire(self, counter, *, fast=False, ptype=7, seq=23, body=b"abcdefgh", key=None, sid=None, client=True):
        inner = ph._pack_inner(ptype, 0, 0, seq, 0, body)
        nonce = struct.pack("!Q", (int(client) << 63) | counter)
        encoder = ph.seal_packet_fast if fast else ph.seal_packet
        return encoder(key or self.key, self.session if sid is None else sid, nonce, inner)

    def pong(self, counter, seq=23, body=b"abcdefgh"):
        data = self.client.recv(2048)
        result = ph.open_any_packet(self.key, data)
        self.assertIsNotNone(result)
        sid, nonce, plain = result
        self.assertEqual(sid, self.session)
        self.assertEqual(int.from_bytes(nonce, "big"), counter)
        self.assertEqual(ph._unpack_inner(plain), (8, 0, 0, seq, 0, body))
        return data[:4]

    def test_wire_modes_keep_peer_alive_and_leave_first_work_datagram_queued(self):
        with self.resident(self.state()) as native:
            self.client.send(self.wire(12, seq=100))
            self.assertEqual(self.pong(51, seq=100), b"PH5E")
            self.client.send(self.wire(15, fast=True, seq=101))
            self.assertEqual(self.pong(52, seq=101), b"PH9N")
            self.assertTrue(os.path.samefile(self.binary, f"/proc/{native.pid}/exe"))
            # Data can arrive out of order after a newer keepalive.
            work = self.wire(14, fast=True, ptype=2, body=b"payload" * 40)
            self.client.send(work)
            self.assertEqual(native.wait(timeout=3), 75)
            self.assertEqual(self.server.recv(2048), work)

    def test_unknown_or_unauthenticated_packets_cannot_echo_or_wake(self):
        with self.resident(self.state()) as native:
            first = self.wire(9)
            self.client.send(first)
            self.pong(51)
            altered = bytearray(self.wire(10, fast=True))
            altered[-1] ^= 1
            for frame in (b"", b"unknown", bytes(altered), first, self.wire(8), self.wire(10, client=False),
                          self.wire(11, sid=self.session ^ 1), self.wire(12, key=os.urandom(32))):
                self.client.send(frame)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as outsider:
                outsider.sendto(self.wire(40, ptype=2), self.server.getsockname())
            self.client.send(self.wire(16, seq=800))
            self.pong(52, seq=800)
            with self.assertRaises(TimeoutError):
                self.client.settimeout(0.15)
                self.client.recv(256)
            self.assertIsNone(native.poll())

    def test_wakes_on_each_managed_listener_and_leaves_the_request_for_its_owner(self):
        endpoints = []
        with ExitStack() as stack:
            for index in range(13):
                address = "::1" if index in (7, 11) else "127.0.0.1"
                kind = socket.SOCK_STREAM if index < 5 else socket.SOCK_DGRAM
                family = socket.AF_INET6 if address == "::1" else socket.AF_INET
                sock = stack.enter_context(socket.socket(family, kind))
                sock.bind((address, 0))
                sock.settimeout(2)
                if kind == socket.SOCK_STREAM:
                    sock.listen(2)
                endpoints.append(sock)

            for index, target in enumerate(endpoints):
                first = 100 + 2 * index
                record = self.state(first=first, last=first + 1, received=index)
                with self.subTest(index=index), self.resident(record, listeners=endpoints) as native:
                    self.client.send(self.wire(index + 1, fast=bool(index % 2)))
                    self.pong(first)
                    self.assertTrue(os.path.samefile(self.binary, f"/proc/{native.pid}/exe"))
                    body = os.urandom(64)
                    with socket.socket(target.family, target.type) as peer:
                        peer.settimeout(2)
                        peer.connect(target.getsockname())
                        origin = peer.getsockname()
                        peer.sendall(body)
                        self.assertEqual(native.wait(timeout=3), 75)
                        if target.type == socket.SOCK_STREAM:
                            conn, seen = target.accept()
                            with conn:
                                conn.settimeout(2)
                                received = conn.recv(len(body), socket.MSG_WAITALL)
                        else:
                            received, seen = target.recvfrom(1024)
                        self.assertEqual((received, seen), (body, origin))

    def test_ready_service_takes_priority_and_preserves_simultaneous_ping(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as ingress:
            ingress.bind(("127.0.0.1", 0))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(b"queued job", ingress.getsockname())
            pending = self.wire(10)
            self.client.send(pending)
            with self.resident(self.state(), listeners=(ingress,)) as native:
                self.assertEqual(native.wait(timeout=3), 75)
            self.assertEqual(self.server.recv(256), pending)
            self.assertEqual(ingress.recv(128), b"queued job")

    def test_watch_requires_owned_valid_service_listeners(self):
        command = [self.binary, "--idle-phantom", str(self.server.fileno()), "--watch-listeners"]
        environment = dict(os.environ, LISTEN_PID="0", LISTEN_FDS="1")
        result = subprocess.run(command, pass_fds=(self.server.fileno(),), input=self.state(),
                                env=environment, capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 2)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unbound:
            with self.resident(self.state(), listeners=(unbound,)) as native:
                self.assertEqual(native.wait(timeout=3), 2)

    def test_two_established_loopback_streams_remain_usable_after_handoff(self):
        with ExitStack() as stack:
            endpoints = []
            for address in ("127.0.0.1", "::1"):
                family = socket.AF_INET6 if address == "::1" else socket.AF_INET
                listener = stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
                listener.bind((address, 0))
                listener.listen()
                client = stack.enter_context(socket.create_connection(listener.getsockname()[:2], timeout=2))
                owner = stack.enter_context(listener.accept()[0])
                owner.settimeout(2)
                endpoints.append((listener, owner, client))
            listeners, owners, clients = zip(*endpoints)
            for index, (owner, client) in enumerate(zip(owners, clients)):
                with self.subTest(index=index), self.resident(self.state(), listeners=listeners, streams=owners) as native:
                    self.client.send(self.wire(9, fast=bool(index)))
                    self.pong(51)
                    data = bytes(range(256)) * 16
                    client.sendall(data)
                    self.assertEqual(native.wait(timeout=3), 75)
                    self.assertEqual(owner.recv(len(data), socket.MSG_WAITALL), data)
                    owner.sendall(b"ack")
                    self.assertEqual(client.recv(3, socket.MSG_WAITALL), b"ack")

            with self.resident(self.state(), streams=owners) as native:
                self.client.send(self.wire(9))
                self.pong(51)
                clients[1].shutdown(socket.SHUT_WR)
                self.assertEqual(native.wait(timeout=3), 75)
                self.assertEqual(owners[1].recv(1), b"")
                owners[1].sendall(b"after FIN")
                self.assertEqual(clients[1].recv(9, socket.MSG_WAITALL), b"after FIN")

            with self.resident(self.state(), streams=(owners[0],)) as native:
                self.client.send(self.wire(9))
                self.pong(51)
                clients[0].setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                clients[0].close()
                self.assertEqual(native.wait(timeout=3), 75)
                with self.assertRaises(ConnectionResetError):
                    owners[0].recv(1)

    def test_invalid_stream_descriptors_do_not_enter_idle(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with socket.create_connection(listener.getsockname(), timeout=2) as peer, listener.accept()[0] as owner:
                for case, streams in (("listener", (listener,)), ("udp", (self.server,)), ("alias", (owner, owner))):
                    with self.subTest(case=case), self.resident(self.state(), streams=streams) as native:
                        self.assertEqual(native.wait(timeout=2), 2)
                peer.sendall(b"unchanged")
                self.assertEqual(owner.recv(9, socket.MSG_WAITALL), b"unchanged")

    def test_reserved_counter_range_hands_back_before_reuse(self):
        with self.resident(self.state(first=40, last=40)) as native:
            self.client.send(self.wire(9))
            self.pong(40)
            next_ping = self.wire(10, fast=True)
            self.client.send(next_ping)
            self.assertEqual(native.wait(timeout=3), 75)
            self.assertEqual(self.server.recv(2048), next_ping)

    def test_invalid_state_and_unconnected_descriptor_are_rejected(self):
        for record in (self.state(first=0), self.state(last=1), self.state(last=1 << 63),
                       self.state(received=1 << 63), self.state()[:22]):
            with self.subTest(length=len(record)):
                fd = self.server.fileno()
                result = subprocess.run([self.binary, "--idle-phantom", str(fd)], pass_fds=(fd,),
                                        input=record, capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 2)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            fd = other.fileno()
            result = subprocess.run([self.binary, "--idle-phantom", str(fd)], pass_fds=(fd,),
                                    input=self.state(), capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 2)
