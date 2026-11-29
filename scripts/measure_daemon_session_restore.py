"""Exercise cold PHANTOM resumption through ChimeraDaemon's inherited listener startup."""

from __future__ import annotations

from contextlib import ExitStack, closing
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

from chimera_tp.phantom_parking import HANDOFF_REPORT, TransportBusy, TransportReaders
from established_session_worker import lend, send_json, state
from check_daemon_handoff_activity import (
    QueuedDatagrams,
    assert_http_still_queued,
    collect_http_clients,
    exercise_activity,
    queue_http_clients,
)
import measure_established_native_session as flow
import measure_linux_phantom_handoff as handoff
from measure_negotiated_native_session import start_child
import test_listener_activation as fixture


def daemon_worker(role, args):
    with ExitStack() as stack:
        listeners = [int(fd) for fd in args[1].split(",")]
        sockets = []
        for fd in map(int, [args[0], *args[2:]]):
            copy = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3 + len(listeners))
            sockets.append(stack.enter_context(socket.socket(fileno=copy)))
            os.close(fd)
        fixture.install_listeners(listeners)
        control, *session = sockets
        daemon = fixture.fixture_daemon()
        # Enable production's restricted peer listener. An empty allowlist
        # exercises default denial without reaching any external origin.
        daemon.config.phantom_peer_egress_origins = {}
        gate = TransportReaders()
        stack.callback(daemon.close)
        if role == "fail":
            # Real failure after every listener has been claimed and all reader
            # threads have been created. No prior byte of the queued request may be consumed.
            import chimera_tp.dashboard as dashboard
            verify = dashboard.verify_all_claimed

            def fail_after_listeners():
                verify()
                raise RuntimeError("private candidate failed its readiness check")

            dashboard.verify_all_claimed = fail_after_listeners
        try:
            daemon.start(standby_http=True, phantom_readers=gate,
                         resume_phantom=(sys.stdin.buffer, session) if session else None)
        except RuntimeError as exc:
            if role != "fail" or str(exc) != "private candidate failed its readiness check" or not gate.retired:
                raise
            send_json(control, {"pid": os.getpid(), "rejected": True})
            return
        if role == "resume":
            send_json(control, {"pid": os.getpid(), "awaiting_selection": True})
            if control.recv(1) != b"A":
                raise RuntimeError("the private manager did not select this generation")
        daemon.set_http_accepting(True)
        send_json(control, {"pid": os.getpid(), "port": daemon.http_addr[1],
                            "beam-data": daemon._beam_srv.data_addr[1],
                            "peer-egress": daemon.platform.egress.peer_ingress[1]})
        server = daemon._phantom_srv
        last_refusal = None
        while True:
            cmd = control.recv(1)
            if cmd in (b"Q", b""):
                return
            if cmd == b"I":
                send_json(control, state(server))
            elif cmd == b"H":
                send_json(control, {"handlers": daemon._http_acceptor.active_connections(),
                                    "last_refusal": last_refusal})
            elif cmd == b"P":
                last_refusal = None
                try:
                    with daemon.pause_for_handoff():
                        lend(server, control, cmd)
                except TransportBusy as exc:
                    last_refusal = str(exc)
                    control.sendall(b"B")
                if gate.retired:
                    return
            else:
                raise ValueError("unknown private lifecycle command")


def launch(stack, role, env, listeners, handed=(), record=b"", *, before_accept=None):
    parent, child = socket.socketpair()
    stack.enter_context(parent)
    parent.settimeout(12)
    fixed = [s.fileno() for s in listeners]
    extra = [s.fileno() for s in handed]
    with child:
        args = [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()),
                role, str(child.fileno()), ",".join(map(str, fixed)), *map(str, extra)]
        proc = stack.enter_context(subprocess.Popen(
            args, cwd=env["HOME"], env=env, pass_fds=[child.fileno(), *fixed, *extra],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        ))
        stack.callback(handoff.stop_process, proc)
    proc.stdin.write(record)
    proc.stdin.close()
    if role == "resume":
        prepared = json.loads(flow.frame(parent, 4096)[4:])
        if prepared != {"pid": proc.pid, "awaiting_selection": True}:
            raise RuntimeError("unexpected prepared generation")
        if before_accept is not None:
            before_accept()
        parent.sendall(b"A")
    ack = json.loads(flow.frame(parent, 4096)[4:])
    if ack["pid"] != proc.pid or (role == "fail") != bool(ack.get("rejected")):
        raise RuntimeError("incorrect daemon readiness acknowledgement")
    ports = json.loads(env["CHIMERA_FIXTURE_PORTS"])
    if role != "fail" and any(ack[n] != ports[n] for n in ("beam-data", "peer-egress")):
        raise RuntimeError("daemon opened a different secondary listener")
    return proc, parent


def rss(pid):
    counts = Path(f"/proc/{pid}/status").read_text().splitlines()
    return {row.split(":")[0]: int(row.split()[1]) for row in counts if row.startswith(("VmRSS:", "VmHWM:"))}


def listener_inodes(pid, listeners):
    wanted = {os.fstat(s.fileno()).st_ino for s in listeners}
    found = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            found.add(fd.stat().st_ino)
        except FileNotFoundError:
            continue
    if not wanted <= found:
        raise RuntimeError(f"process {pid} lost {len(wanted - found)} listener(s)")
    return len(wanted)


def measure(binary, fail_candidate):
    with ExitStack() as stack:
        fixed = {n: handoff.listener(stack, n) for n in (*fixture.TCP, *fixture.UDP)}
        fixed["peer-egress"] = handoff.listener(stack, "egress")
        fixed["beam-data"] = handoff.listener(stack, "beam")
        listeners = list(fixed.values())
        app = handoff.listener(stack, "application")
        ports = {n: s.getsockname()[1] for n, s in fixed.items()}
        ports["application"] = app.getsockname()[1]
        secret = os.urandom(24).hex()
        home = stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd()))
        from unittest.mock import patch
        stack.enter_context(patch.dict(os.environ, {"CHIMERA_PEER_SECRET": secret}))
        env = dict(os.environ, HOME=home, CHIMERA_FIXTURE_PORTS=json.dumps(ports),
                   CHIMERA_REQUIRE_PEER_AUTH="1", CHIMERA_FIXTURE_PACKAGE=str(ROOT / "chimera_tp"),
                   LISTEN_FDNAMES=":".join(fixed))
        old, control = launch(stack, "old", env, listeners)
        anchor = ports["anchor"]
        old_auth = handoff.auth_check(anchor, secret)
        old_listeners = listener_inodes(old.pid, listeners)
        activity = exercise_activity(control, ports, secret, old.pid)
        client, left, right = handoff.open_stream(stack, ports, app)
        sid = client._session_id
        data = bytearray()
        first = flow.payload("full daemon, established", 65536)
        handoff.transfer(left, right, first, data)
        before = flow.info(control)
        old_rss = rss(old.pid)
        inherited, state_record, native_start = flow.borrow(stack, control, b"P", stream_count=1)
        ctl = json.loads(state_record[4:])
        control.sendall(b"R")
        if flow.read_bytes(control, 1) != b"R" or old.wait(timeout=12) != 0:
            raise RuntimeError("old daemon failed to release its session")
        udp, stream = inherited
        udp.connect(tuple(ctl["peer"]))
        fixed_fds = [s.fileno() for s in listeners]
        args = [sys.executable, str(fixture.FILE), "idle", str(binary), str(udp.fileno()),
                *map(str, fixed_fds), "--watch-streams", str(stream.fileno())]
        native = start_child(stack, args, (udp.fileno(), *fixed_fds, stream.fileno()), native_start)
        fixture.wait_for_idle_native(native, binary)
        if len(client._measure_rtt(count=6)) != 6:
            raise RuntimeError("native failed to answer keepalives from the established client")
        cold_rss = rss(native.pid)
        native_listeners = listener_inodes(native.pid, listeners)
        incoming = flow.payload("queued during full startup", 768)
        if fail_candidate:
            http_clients = queue_http_clients(stack, ports)
        else:
            right.sendall(incoming)
        if native.wait(timeout=4) != 75:
            raise RuntimeError("native did not wake for the first application event")
        if fail_candidate:
            right.sendall(incoming)
        else:
            http_clients = queue_http_clients(stack, ports)
        assert_http_still_queued(http_clients)
        if stream.recv(len(incoming), socket.MSG_PEEK) != incoming:
            raise RuntimeError("wake consumed the queued application bytes")
        report = native.stdout.read(HANDOFF_REPORT.size + 1)
        if len(report) != HANDOFF_REPORT.size:
            raise RuntimeError("incomplete native report")
        final_record = state_record + report
        datagrams = QueuedDatagrams(stack, fixed)
        initial_udp = datagrams.check()
        after_rejection = None
        rejected_pid = None
        if fail_candidate:
            bad, _ = launch(stack, "fail", env, listeners, inherited, final_record)
            rejected_pid = bad.pid
            if bad.wait(timeout=12) != 0 or stream.recv(len(incoming), socket.MSG_PEEK) != incoming:
                raise RuntimeError("failed startup consumed bytes before readiness")
            assert_http_still_queued(http_clients)
            after_rejection = datagrams.check()

        def check_prepared():
            assert_http_still_queued(http_clients)
            if stream.recv(len(incoming), socket.MSG_PEEK | socket.MSG_DONTWAIT) != incoming:
                raise RuntimeError("the prepared generation read unassigned stream data")
            # Take the seven synthetic markers back. The two real RPCs must still be served.
            if datagrams.check(remove_markers=True) != initial_udp:
                raise RuntimeError("the prepared generation changed a datagram queue")

        start = time.perf_counter()
        new, active = launch(stack, "resume", env, listeners, inherited, final_record,
                             before_accept=check_prepared)
        if flow.read_bytes(left, len(incoming)) != incoming:
            raise RuntimeError("resumed data differs from the queued frame")
        ready_ms = round(1000 * (time.perf_counter() - start), 3)
        queued_http = collect_http_clients(http_clients, new.pid)
        queued_rpc = datagrams.collect_rpc()
        second = flow.payload("full daemon resumed", 65536)
        handoff.transfer(left, right, second, data)
        after = flow.info(active)
        auth = handoff.auth_check(anchor, secret)
        code, beacon = fixture.get(anchor, "/.well-known/chimera.json", credential=secret)
        if (code, beacon.get("pid"), beacon.get("node_name")) != (200, new.pid, "activation-fixture"):
            raise RuntimeError("beacon was served by the wrong daemon")
        with closing(http.client.HTTPConnection("127.0.0.1", ports["peer-egress"], timeout=4)) as conn:
            conn.request("GET", "http://127.0.0.1:8766/", headers={"Connection": "close"})
            with conn.getresponse() as response:
                status = response.status
                response.read(4096)
        if status != 403:
            raise RuntimeError("secondary listener lost its peer destination restrictions")
        if flow.source_ids(after) != flow.source_ids(before) or sid != client._session_id:
            raise RuntimeError("the session or application socket was replaced")
        if client.status()["reconnect_count"] or bytes(data) != first + second:
            raise RuntimeError("client reconnected or the payload changed")
        # A new local RPC must travel over the same inherited UDP listener.
        from chimera_tp.hyper_wire import HedgedRpcClient
        rpc = HedgedRpcClient([("127.0.0.1", ports["rpc4"])], retry_after_ms=10_000)
        try:
            answer, _, _ = rpc.call(b"after-restoration", timeout_s=4)
            if answer != b"CHIMERA-PONG:after-restoration":
                raise RuntimeError("recovered daemon failed the UDP RPC")
        finally:
            rpc.close()
        new_listeners = listener_inodes(new.pid, listeners)
        new_rss = rss(new.pid)
        if not (old_listeners == native_listeners == new_listeners == len(listeners)):
            raise RuntimeError("listener identities changed")
        active.sendall(b"Q")
        if new.wait(timeout=12) != 0:
            raise RuntimeError("resumed daemon failed to stop")
        return {
            "rollback_trial": fail_candidate, "old_pid": old.pid, "native_pid": native.pid,
            "failed_candidate_pid": rejected_pid, "new_pid": new.pid,
            "captured_listeners": new_listeners, "before": before, "after": after,
            "activity_refusals": activity, "queued_http": queued_http,
            "udp_at_preparation": initial_udp, "udp_after_rejection": after_rejection,
            "queued_rpc_replies": queued_rpc,
            "first_wake_event": "http" if fail_candidate else "established_stream",
            "cold_rss_kib": cold_rss, "before_rss_kib": old_rss, "after_rss_kib": new_rss,
            "full_start_and_receive_ms": ready_ms, "bulk_bytes": len(data),
            "bulk_sha256": hashlib.sha256(data).hexdigest(), "queued_bytes": len(incoming),
            "receipt_bytes": 64, "client_reconnects": 0, "auth_before": old_auth,
            "auth_after": auth, "beacon_http": code, "rpc_verified": True,
            "reserved_application_http": status,
        }


if __name__ == "__main__":
    if sys.argv[1] in {"old", "resume", "fail"}:
        daemon_worker(sys.argv[1], sys.argv[2:])
    else:
        binary = Path(sys.argv[1]).resolve(strict=True)
        rows = [measure(binary, rollback) for rollback in (False, True)]
        Path(sys.argv[2]).write_text(json.dumps(rows, indent=2), encoding="utf-8")
