"""Measure two established application connections across a private Linux PHANTOM handoff."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

from chimera_tp import phantom_tunnel as wire
from chimera_tp.phantom_parking import HANDOFF_REPORT, IDLE_RECORD, MAX_RECORD
import measure_linux_phantom_handoff as handoff
from measure_negotiated_native_session import start_child
import test_listener_activation as fixture


def read_bytes(sock, size):
    result = bytearray()
    while len(result) < size:
        block = sock.recv(size - len(result))
        if not block:
            raise EOFError("socket closed before all expected bytes arrived")
        result.extend(block)
    return bytes(result)


def frame(sock, limit):
    prefix = read_bytes(sock, 4)
    size, = struct.unpack("!I", prefix)
    if not 0 < size <= limit:
        raise ValueError("invalid private record length")
    return prefix + read_bytes(sock, size)


def info(control):
    control.sendall(b"I")
    return json.loads(frame(control, 16384)[4:])


def start_owner(stack, role, listener, ports, record, session_sockets=()):
    parent, child = socket.socketpair()
    stack.enter_context(parent)
    parent.settimeout(6)
    with child:
        handles = tuple(s.fileno() for s in (child, listener, *session_sockets))
        args = [sys.executable, "-I", "-B", "-S", str(ROOT / "scripts/established_session_worker.py"),
                role, *map(str, handles[:2]), *map(str, ports), *map(str, handles[2:])]
        process = start_child(stack, args, handles, record)
        process.stdin.close()
    ready = json.loads(frame(parent, 1024)[4:])
    if ready["pid"] != process.pid or ready["reverse_port"] != listener.getsockname()[1]:
        raise RuntimeError("private server did not adopt the listening socket")
    return process, parent, ready["anchor"]


def borrow(stack, control, command, stream_count=2):
    deadline = time.monotonic() + 4
    while True:
        control.sendall(command)
        marker, handles, flags, _ = socket.recv_fds(control, 1, 1 + stream_count, socket.MSG_CMSG_CLOEXEC)
        sockets = [stack.enter_context(socket.socket(fileno=fd)) for fd in handles]
        if marker == b"S" and len(sockets) == 1 + stream_count and not flags & socket.MSG_CTRUNC:
            record = frame(control, MAX_RECORD)
            native = read_bytes(control, IDLE_RECORD.size) if command == b"P" else None
            return sockets, record, native
        if marker != b"B" or handles or time.monotonic() >= deadline:
            raise RuntimeError("incumbent could not lend the expected session sockets")
        time.sleep(0.025)


def send_frame(sender, receiver, payload):
    sender.sendall(payload)
    if read_bytes(receiver, len(payload)) != payload:
        raise ValueError("application bytes changed")


def delivery_time(receiver, payload):
    if read_bytes(receiver, len(payload)) != payload:
        raise RuntimeError("wake payload changed")
    return time.perf_counter()


def payload(kind, length):
    return hashlib.shake_256(kind.encode("ascii")).digest(length)


def assert_busy(control, client, backend, frontend):
    """A real unacknowledged response must keep retransmission on the incumbent."""
    original = client._send_encrypted

    def delay_ack(sock, addr, key, sid, inner, fast=None):
        if inner[0] != wire._P_ACK:
            original(sock, addr, key, sid, inner, fast)

    with patch.object(client, "_send_encrypted", delay_ack):
        send_frame(backend, frontend, payload("awaiting acknowledgement", 327))
        control.sendall(b"C")
        if read_bytes(control, 1) != b"B":
            raise RuntimeError("handoff accepted a response still awaiting its peer ACK")


def source_ids(stats):
    session, = stats["sessions"]
    return session["udp_inode"], {s["id"]: s["inode"] for s in session["streams"]}


def trial(binary, mode, fast, wake):
    with ExitStack() as stack:
        app = handoff.listener(stack, "application")
        reverse_app = handoff.listener(stack, "application")
        listeners = {name: handoff.listener(stack, name) for name in (*fixture.TCP, *fixture.UDP)}
        listener = listeners["reverse_relay"]
        ports = (app.getsockname()[1], reverse_app.getsockname()[1])
        secret = os.urandom(24).hex()
        old, control, anchor = start_owner(stack, "incumbent", listener, ports, secret.encode() + b"\n")
        stack.enter_context(patch.dict(os.environ, {"CHIMERA_PEER_SECRET": secret}))
        client = wire.PhantomTunnelClient(
            f"http://127.0.0.1:{anchor}", "127.0.0.1", forwards={0: ports[0]},
            allowed_reverse_ports=[ports[1]], local_test_mode=True, use_fast_wire=fast,
            keepalive_interval_s=60, auto_reconnect=False,
        ).start_listeners()
        stack.callback(client.close)
        connected = client.connect(num_sockets=8, spray_count=64, timeout_s=2)
        if not connected["connected"] or connected["mode"] != "PHANTOM_5MS_DIRECT":
            raise RuntimeError("private peer did not negotiate a direct session")
        sid = client._session_id
        app.settimeout(5)
        reverse_app.settimeout(5)
        forward = stack.enter_context(socket.create_connection(("127.0.0.1", client.bound_ports[ports[0]]), 5))
        backend = stack.enter_context(app.accept()[0])
        reverse = stack.enter_context(socket.create_connection(listener.getsockname(), 5))
        reverse_backend = stack.enter_context(reverse_app.accept()[0])
        backend.settimeout(5)
        reverse_backend.settimeout(5)
        flows = [(forward, backend), (reverse, reverse_backend)]
        digests = []
        for i, (left, right) in enumerate(flows):
            for src, dst, direction in ((left, right, "out"), (right, left, "in")):
                data = payload(f"before {i} {direction}", 16384)
                send_frame(src, dst, data)
                digests.append(hashlib.sha256(data).hexdigest())
        assert_busy(control, client, backend, forward)
        # Exercise a genuine abort after descriptor transfer while bytes arrive.
        with ExitStack() as provisional:
            borrow(provisional, control, b"C")
            staged = payload("arrived during rollback", 508)
            reverse.sendall(staged)
            control.sendall(b"A")
            if read_bytes(control, 1) != b"A" or read_bytes(reverse_backend, len(staged)) != staged:
                raise RuntimeError("incumbent failed to resume after abort")
        before = info(control)
        udp_inode, tcp_ids = source_ids(before)
        if len(tcp_ids) != 2 or any(min(row["tx_next"], row["rx_next"]) <= 0
                                    for row in before["sessions"][0]["streams"]):
            raise RuntimeError("both established streams must already have carried two-way data")

        if mode == "native":
            sockets, record, idle_record = borrow(stack, control, b"P")
            state = json.loads(record[4:])
            if not state["rx_counter"] or state["sid"] != sid:
                raise RuntimeError("session counter did not come from the incumbent")
            control.sendall(b"R")
            if read_bytes(control, 1) != b"R" or old.wait(timeout=4) != 0:
                raise RuntimeError("incumbent did not exit after returning ownership")
            udp, *streams = sockets
            udp.connect(tuple(state["peer"]))
            fixed = [s.fileno() for s in listeners.values()]
            data_fds = [s.fileno() for s in streams]
            command = [sys.executable, str(fixture.FILE), "idle", str(binary), str(udp.fileno()),
                       *map(str, fixed), "--watch-streams", *map(str, data_fds)]
            native = start_child(stack, command, (udp.fileno(), *fixed, *data_fds), idle_record)
            fixture.wait_for_idle_native(native, binary)
            idle_pid = native.pid
        else:
            idle_pid = old.pid
        keepalives = client._measure_rtt(count=6)
        if len(keepalives) != 6:
            raise RuntimeError("idle reader did not answer six authenticated pings")
        idle_kib = fixture.rss_kib(idle_pid)
        src, dst = flows[0 if wake == "udp" else 1]
        wake_data = payload(f"{wake} wake", 768)
        observer = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        delivered = observer.submit(delivery_time, dst, wake_data)
        report_summary = None
        start = time.perf_counter()
        src.sendall(wake_data)
        if mode == "native":
            if native.wait(timeout=4) != 75:
                raise RuntimeError("established traffic did not wake Python")
            report = native.stdout.read(HANDOFF_REPORT.size + 1)
            magic, reported_sid, reserved, high, stamp, received, sent = HANDOFF_REPORT.unpack(report)
            if ((magic, reported_sid, reserved) != (b"PHR1", sid, state["tx_counter"])
                    or high < state["rx_counter"] + len(keepalives) or not stamp
                    or min(received, sent) < 52 * len(keepalives)):
                raise RuntimeError("native heartbeat accounting failed")
            report_summary = {"rx_counter": high, "received": received, "sent": sent}
            if wake == "tcp":
                idx = next(i for i, row in enumerate(state["streams"]) if row["conn_id"] & wire._REV_CONN_MASK)
                if streams[idx].recv(len(wake_data), socket.MSG_PEEK) != wake_data:
                    raise RuntimeError("native consumed bytes from the local TCP socket")
            else:
                packet = udp.recv(65535, socket.MSG_PEEK)
                decoded = wire.open_any_packet(bytes.fromhex(state["key"]), packet)
                if decoded is None or decoded[0] != sid or decoded[2][0] != wire._P_DATA:
                    raise RuntimeError("native consumed the first queued UDP data packet")
            owner, active_control, _ = start_owner(stack, "successor", listener, ports, record + report, sockets)
        else:
            owner, active_control = old, control
        wake_ms = round(1000 * (delivered.result(timeout=5) - start), 3)
        for i, (left, right) in enumerate(flows):
            for src, dst, direction in ((left, right, "out"), (right, left, "in")):
                data = payload(f"after {i} {direction}", 32768)
                send_frame(src, dst, data)
                digests.append(hashlib.sha256(data).hexdigest())
        after = info(active_control)
        if report_summary and after["sessions"][0]["rx_counter"] < report_summary["rx_counter"]:
            raise RuntimeError("successor lost the native receive counter")
        if source_ids(after) != (udp_inode, tcp_ids):
            raise RuntimeError("a TCP stream or the UDP session was replaced")
        before_by_id = {s["id"]: s for s in before["sessions"][0]["streams"]}
        for row in after["sessions"][0]["streams"]:
            prior = before_by_id[row["id"]]
            if row["tx_next"] <= prior["tx_next"] or row["rx_next"] <= prior["rx_next"]:
                raise RuntimeError("sequence numbers did not advance in both directions")
        for left, right in flows:
            left.shutdown(socket.SHUT_WR)
            if right.recv(1):
                raise RuntimeError("unexpected bytes before the remote FIN")
            right.shutdown(socket.SHUT_WR)
            if left.recv(1):
                raise RuntimeError("unexpected bytes before the local FIN")
        status = client.status()
        if client._session_id != sid or status["reconnect_count"] != 0 or status["punches_ok"] != 1:
            raise RuntimeError("client reconnected")
        active_control.sendall(b"Q")
        if owner.wait(timeout=4) != 0:
            raise RuntimeError("private reader failed to exit")
        return {
            "arm": mode, "wire": "PH9N" if fast else "PH5E", "wake": wake,
            "incumbent": old.pid, "idle_pid": idle_pid, "reader": owner.pid,
            "idle_rss_kib": idle_kib, "rtt_ms": keepalives, "wake_ms": wake_ms,
            "udp_inode": udp_inode, "stream_inodes": list(tcp_ids.values()),
            "before": before, "after": after,
            "native_report": report_summary,
            "verified_bytes": 4 * (16384 + 32768) + 327 + len(staged) + len(wake_data),
            "sha256_by_direction": digests, "pending_ack_refused": True,
            "aborted_handoff_resumed": True, "bidirectional_fin": True,
            "client_reconnects": status["reconnect_count"],
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    rows = []
    for fast in (False, True):
        for mode, wake in (("python", "udp"), ("native", "tcp"), ("native", "udp"), ("python", "tcp")):
            rows.append(trial(binary, mode, fast, wake))
            print(f"{rows[-1]['wire']} {mode} {wake}: {rows[-1]['wake_ms']} ms", flush=True)
    args.output.write_text(json.dumps({"scope": "private loopback", "rows": rows}, indent=2), encoding="utf-8")
