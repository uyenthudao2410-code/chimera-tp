"""Linux child process for the private established-session handoff measurement."""

from __future__ import annotations

from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import socket
import struct
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

from chimera_tp.listener_activation import verify_all_claimed
from chimera_tp.phantom_parking import TransportBusy, TransportReaders, capture_session, restore_session
from chimera_tp.phantom_tunnel import PhantomTunnelServer


def state(server):
    with server._sess_lock, server._mux_lock:
        return {
            "pid": os.getpid(),
            "sessions": [{
                "udp_inode": os.fstat(sess.sock.fileno()).st_ino,
                "rx_counter": sess.last_peer_counter,
                "streams": [{
                    "id": stream.conn_id, "inode": os.fstat(stream.tcp_sock.fileno()).st_ino,
                    "tx_next": stream.next_tx_seq, "rx_next": stream.rx_next_seq,
                    "pending_tx": len(stream.tx_buffer), "pending_rx": len(stream.rx_chunks),
                } for stream in sess.conns.values()],
            } for sess in server._sessions.values()],
            "tx_counter": server._tx_counter,
        }


def send_json(control, obj):
    raw = json.dumps(obj).encode()
    control.sendall(struct.pack("!I", len(raw)) + raw)


def lend(server, control, command):
    try:
        with server._parking.freeze(), capture_session(server, native_nonces=256 if command == b"P" else 0) as lent:
            socket.send_fds(control, [b"S"], [sock.fileno() for sock in lent.sockets])
            control.sendall(lent.reader_record)
            control.sendall(lent.idle_record)
            decision = control.recv(1)
            if decision == b"R":
                server._parking.retire()
            elif decision != b"A":
                raise ConnectionError("supervisor did not acknowledge the socket transfer")
    except TransportBusy:
        control.sendall(b"B")
        return
    control.sendall(decision)


def main(args):
    role, control_arg, listener_arg, forward_port, reverse_port, *inherited = args
    if role not in {"incumbent", "successor"}:
        raise ValueError("unknown fixture role")
    # The service-manager ABI installs the reverse listening socket at fd 3.
    with ExitStack() as stack:
        moved = []
        for arg in (control_arg, *inherited):
            fd = int(arg)
            duplicate = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 4)
            moved.append(stack.enter_context(socket.socket(fileno=duplicate)))
            os.close(fd)
        control, *session_sockets = moved
        with socket.socket(fileno=os.dup(int(listener_arg))) as listener:
            reverse_bind = listener.getsockname()[1]
        listen_fd = int(listener_arg)
        if listen_fd != 3:
            os.dup2(listen_fd, 3, inheritable=False)
            os.close(listen_fd)
        os.environ.update(LISTEN_PID=str(os.getpid()), LISTEN_FDS="1")
        server = PhantomTunnelServer(fallback_port=-1, allowed_forward_ports=[int(forward_port)],
                                     reverse_forwards={reverse_bind: int(reverse_port)},
                                     shared_reverse_listeners=True, parking=TransportReaders())
        stack.callback(server.close)
        if role == "incumbent":
            from http.server import HTTPServer
            from measure_negotiated_native_session import offer_handler

            secret = sys.stdin.buffer.readline(128).strip().decode("ascii")
            if len(secret) != 48:
                raise ValueError("invalid fixture credential")
            anchor = stack.enter_context(HTTPServer(("127.0.0.1", 0), offer_handler(server, secret)))
            offers = threading.Thread(target=anchor.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            offers.start()
            stack.callback(offers.join, 2)
            stack.callback(anchor.shutdown)
            anchor_port = anchor.server_port
        else:
            restore_session(server, sys.stdin.buffer, session_sockets)
            anchor_port = None
        server.start()
        verify_all_claimed()
        send_json(control, {"pid": os.getpid(), "anchor": anchor_port, "reverse_port": reverse_bind})
        while True:
            command = control.recv(1)
            if command in (b"", b"Q"):
                return
            if command == b"I":
                send_json(control, state(server))
            elif command in (b"P", b"C"):
                lend(server, control, command)
                if server._parking.retired:
                    return
            else:
                raise ValueError("unknown fixture command")


if __name__ == "__main__":
    main(sys.argv[1:])
