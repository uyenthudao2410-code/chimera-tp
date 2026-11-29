"""Compare an idle Python PHANTOM reader with C11 and a cold reader on a private Linux session."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import signal
import socket
import statistics
import struct
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "scripts")]


# Both records travel over a private pipe. Every trial negotiates a fresh key.
READER_RECORD = struct.Struct("!I8s32sQ?")
IDLE_RECORD = struct.Struct("!4sIQQQ32s")


def python_reader(fd, application_port):
    from chimera_tp import phantom_tunnel as wire

    udp = socket.socket(fileno=fd)
    peer = udp.getpeername()
    if peer[0] != "127.0.0.1" or not 0 < application_port < 65536:
        raise ValueError("expected a loopback fixture")
    sid, token, key, last_tx, fast = READER_RECORD.unpack(sys.stdin.buffer.read(READER_RECORD.size))
    server = wire.PhantomTunnelServer(fallback_port=-1, allowed_forward_ports=[application_port])
    session = wire._ServerSession(sid, key, token, punched=True, sock=udp, peer_udp=peer, prefer_v9=fast)
    server._sessions[sid] = session
    server._tx_counter = last_tx
    signal.signal(signal.SIGTERM, lambda *_: server._stop.set())
    udp.setblocking(False)
    print(json.dumps({"pid": os.getpid(), "inode": os.fstat(fd).st_ino}), flush=True)
    try:
        server._run_direct_session(session, peer[0], [], 0)
    finally:
        server.close()


def offer_handler(server, secret):
    from http.server import BaseHTTPRequestHandler

    class Offer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            valid = self.path == "/api/phantom/offer" and self.client_address[0] == "127.0.0.1"
            if not valid or not hmac.compare_digest(self.headers.get("X-Chimera-Peer-Auth", ""), secret):
                self.send_error(403)
                return
            size = int(self.headers["Content-Length"])
            if not 0 < size < 4096:
                self.send_error(400)
                return
            offer = json.loads(self.rfile.read(size))
            if offer.get("peer_ip") != "127.0.0.1" or offer.get("local_test_mode") is not True:
                self.send_error(400)
                return
            encoded = json.dumps(server.accept_offer(offer)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    return Offer


def retire_fixture(server):
    # The trial controls the only client. End all incumbent read loops before
    # inspecting the final TX counter or giving a second reader its descriptor.
    server._stop.set()
    for thread in server._threads:
        thread.join(timeout=2)
        if thread.is_alive():
            raise RuntimeError("original transport reader still running")
    server.close()


def start_child(stack, command, fds, record):
    proc = stack.enter_context(subprocess.Popen(
        command, pass_fds=fds, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ))

    def stop():
        proc.stdin.close()
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
            raise

    stack.callback(stop)
    proc.stdin.write(record)
    proc.stdin.flush()
    return proc


def start_reader(stack, udp, port, record):
    import select

    fd = udp.fileno()
    started = time.perf_counter()
    proc = start_child(stack, [sys.executable, "-I", "-S", "-B", __file__, "--reader", str(fd), str(port)],
                       (fd,), record)
    if not select.select([proc.stdout], [], [], 4)[0]:
        raise RuntimeError("fixture Python reader failed to start")
    ready = json.loads(proc.stdout.readline(256))
    if ready != {"pid": proc.pid, "inode": os.fstat(fd).st_ino}:
        raise RuntimeError("fixture reader received a different socket")
    return proc, round(1000 * (time.perf_counter() - started), 3)


def trial(binary, mode, fast):
    from http.server import HTTPServer
    import threading
    from unittest.mock import patch

    from chimera_tp import phantom_tunnel as wire
    import measure_linux_phantom_handoff as handoff
    import test_listener_activation as fixture

    payload = hashlib.shake_256(b"CHIMERA negotiated follow-up stream").digest(131072)
    with ExitStack() as stack:
        app = handoff.listener(stack, "application")
        port = app.getsockname()[1]
        listeners = [handoff.listener(stack, name) for name in (*fixture.TCP, *fixture.UDP)]
        server = wire.PhantomTunnelServer(fallback_port=-1, allowed_forward_ports=[port])
        stack.callback(server.close)
        secret = os.urandom(24).hex()
        stack.enter_context(patch.dict(os.environ, {"CHIMERA_PEER_SECRET": secret}))
        anchor = stack.enter_context(HTTPServer(("127.0.0.1", 0), offer_handler(server, secret)))
        offers = threading.Thread(target=anchor.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        offers.start()
        stack.callback(offers.join, 2)
        stack.callback(anchor.shutdown)
        client = wire.PhantomTunnelClient(
            f"http://127.0.0.1:{anchor.server_port}", "127.0.0.1", forwards={0: port},
            allowed_reverse_ports=[], local_test_mode=True, use_fast_wire=fast,
            keepalive_interval_s=60, auto_reconnect=False,
        ).start_listeners()
        stack.callback(client.close)
        connected = client.connect(num_sockets=8, spray_count=64, timeout_s=2)
        if not connected["connected"] or connected["mode"] != "PHANTOM_5MS_DIRECT":
            raise RuntimeError("real client failed its direct negotiation")
        anchor.shutdown()
        offers.join(2)
        sid = client._session_id
        with server._sess_lock:
            session = server._sessions[sid]
            if not session.punched or session.conns or session.peer_udp is None:
                raise RuntimeError("fixture session is not idle and directly connected")
            udp = stack.enter_context(session.sock.dup())
            address = session.peer_udp
        retire_fixture(server)
        udp.connect(address)
        inode = os.fstat(udp.fileno()).st_ino
        first = server._tx_counter + 1
        reserved_end = first + 255
        last_rx = client._tx_counter
        last_tx = reserved_end if mode == "native" else first - 1
        reader_record = READER_RECORD.pack(sid, session.token_bytes, session.key, last_tx, fast)
        if mode == "native":
            fds = (udp.fileno(), *(item.fileno() for item in listeners))
            native = start_child(
                stack, [sys.executable, str(fixture.FILE), "idle", str(binary), *map(str, fds)],
                fds, IDLE_RECORD.pack(b"PHI1", sid, first, reserved_end, last_rx, session.key),
            )
            fixture.wait_for_idle_native(native, binary)
            idle_pid = native.pid
        else:
            worker, reader_start_ms = start_reader(stack, udp, port, reader_record)
            idle_pid = worker.pid

        keepalives = client._measure_rtt(count=8)
        if len(keepalives) != 8:
            raise RuntimeError("missing authenticated round trip")
        idle_rss = fixture.rss_kib(idle_pid)
        started = time.perf_counter()
        sender = stack.enter_context(socket.create_connection(("127.0.0.1", client.bound_ports[port]), timeout=6))
        queued = None
        if mode == "native":
            if native.wait(timeout=3) != 75:
                raise RuntimeError("C11 did not hand the stream open back")
            packet = udp.recv(65535, socket.MSG_PEEK | socket.MSG_DONTWAIT)
            decoded = wire.open_any_packet(session.key, packet)
            if decoded is None or decoded[0] != sid:
                raise RuntimeError("first queued packet failed authentication")
            kind, _, _, _, target, _ = wire._unpack_inner(decoded[2])
            if kind != wire._P_OPEN or target != port:
                raise RuntimeError("wrong first queued application request")
            queued = {"bytes": len(packet), "sha256": hashlib.sha256(packet).hexdigest()}
            worker, reader_start_ms = start_reader(stack, udp, port, reader_record)

        app.settimeout(6)
        receiver = stack.enter_context(app.accept()[0])
        receiver.settimeout(6)
        first_stream_ms = round((time.perf_counter() - started) * 1000, 3)
        received = bytearray()
        handoff.transfer(sender, receiver, payload, received)
        after = client.status()
        if client._session_id != sid or after["reconnect_count"] or after["punches_ok"] != 1:
            raise RuntimeError("the client negotiated again")
        return {
            "mode": mode, "wire": "PH9N" if fast else "PH5E", "socket_inode": inode,
            "watched_listeners": len(listeners) if mode == "native" else 0,
            "idle_pid": idle_pid, "idle_rss_kib": idle_rss, "rtt_ms": keepalives,
            "median_rtt_ms": statistics.median(keepalives), "first_stream_ms": first_stream_ms,
            "queued_open": queued, "reader_pid": worker.pid, "reader_start_ms": reader_start_ms,
            "reader_rss_kib": fixture.rss_kib(worker.pid),
            "payload_bytes": len(received), "payload_sha256": hashlib.sha256(received).hexdigest(),
            "same_session": True, "client_reconnects": after["reconnect_count"],
        }


if __name__ == "__main__":
    if sys.argv[1:2] == ["--reader"] and len(sys.argv) == 4:
        python_reader(int(sys.argv[2]), int(sys.argv[3]))
    else:
        import argparse

        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--binary", type=Path, required=True)
        executable = parser.parse_args().binary.resolve(strict=True)
        rows = [trial(executable, mode, fast) for fast in (False, True)
                for mode in ("python", "native", "native", "python")]
        print(json.dumps({
            "utc": datetime.now(timezone.utc).isoformat(),
            "build_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
            "scope": "private loopback, one negotiated session, replacement after the incumbent drained",
            "production_switched": False, "trials": rows,
        }))
