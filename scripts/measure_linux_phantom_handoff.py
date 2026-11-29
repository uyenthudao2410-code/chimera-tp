"""Measure whether an established PHANTOM application stream survives Linux listener activation."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import test_listener_activation as fixture
from chimera_tp.phantom_tunnel import PhantomTunnelClient


def listener(stack, name):
    family = socket.AF_INET6 if name in {"rpc6", "imm6"} else socket.AF_INET
    kind = socket.SOCK_DGRAM if name in fixture.UDP else socket.SOCK_STREAM
    sock = stack.enter_context(socket.socket(family, kind))
    sock.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
    if kind == socket.SOCK_STREAM:
        sock.listen(16)
    return sock


def stop_process(proc):
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    try:
        return proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        raise


def launch(stack, binary, role, fds, env, *, log=None):
    if log is None:
        log = stack.enter_context(tempfile.TemporaryFile())
    args = ["control"] if role == "old" else ["launch", str(binary)]
    proc = stack.enter_context(subprocess.Popen(
        [sys.executable, str(fixture.FILE), *args, *map(str, fds)],
        cwd=env["HOME"], env=env, pass_fds=fds,
        stdin=subprocess.PIPE if env.get("CHIMERA_FIXTURE_ANCHOR_CONTROL") == "1" else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=log,
    ))
    stack.callback(stop_process, proc)
    try:
        if role == "old":
            readable, _, _ = select.select([proc.stdout], [], [], 12)
            if not readable or proc.stdout.readline().strip() != b"ready":
                raise RuntimeError("private incumbent failed its readiness check")
        else:
            fixture.wait_for_idle_native(proc, binary)
    except Exception:
        log.seek(0)
        print(log.read(2048).decode(errors="replace"), file=sys.stderr)
        raise
    return proc


def auth_check(anchor, secret):
    conn = http.client.HTTPConnection("127.0.0.1", anchor, timeout=4)
    try:
        conn.request("POST", "/api/phantom/offer", b"{}", {"Content-Type": "application/json"})
        denied = conn.getresponse()
        denied.read()
    finally:
        conn.close()
    allowed, _ = fixture.get(anchor, "/v1/apps/list", remote=True, credential=secret)
    untrusted, _ = fixture.get(anchor, "/v1/apps/list", remote=True)
    if (denied.status, untrusted, allowed) != (403, 403, 200):
        raise RuntimeError(f"unexpected peer authentication responses {(denied.status, untrusted, allowed)}")
    return {"anonymous_offer": denied.status, "anonymous_peer": untrusted, "authenticated_peer": allowed}


def server_sessions(anchor, secret):
    status, body = fixture.get(anchor, "/api/phantom/status", credential=secret)
    if status != 200:
        raise RuntimeError(f"private status returned {status}")
    return body["server"]["sessions"]


def open_stream(stack, ports, app, *, reverse_ports=()):
    client = PhantomTunnelClient(
        peer_http_base=f"http://127.0.0.1:{ports['anchor']}", peer_udp_ip="127.0.0.1",
        peer_fallback_port=ports["fallback"], forwards={0: app.getsockname()[1]},
        allowed_reverse_ports=list(reverse_ports), local_test_mode=True, auto_reconnect=False,
    ).start_listeners()
    stack.callback(client.close)
    status = client.connect(num_sockets=8, spray_count=64, timeout_s=2.0)
    if not status["connected"] or status["mode"] != "PHANTOM_5MS_DIRECT":
        raise RuntimeError("private client failed to establish a direct session")
    port = client.bound_ports[app.getsockname()[1]]
    sender = stack.enter_context(socket.create_connection(("127.0.0.1", port), timeout=4))
    app.settimeout(4)
    receiver = stack.enter_context(app.accept()[0])
    receiver.settimeout(4)
    return client, sender, receiver


def transfer(sender, receiver, payload, received):
    """Deliver exactly this frame and return its receipt on the same TCP connection."""
    sender.sendall(payload)
    frame = bytearray()
    while len(frame) < len(payload):
        block = receiver.recv(len(payload) - len(frame))
        if not block:
            raise EOFError("application peer closed")
        received.extend(block)
        frame.extend(block)
    if frame != payload:
        raise ValueError("payload differs at the application receiver")
    receipt = hashlib.sha256(frame).digest()
    receiver.sendall(receipt)
    answer = bytearray()
    while len(answer) < len(receipt):
        block = sender.recv(len(receipt) - len(answer))
        if not block:
            raise EOFError("client closed before receiving the receipt")
        answer.extend(block)
    if answer != receipt:
        raise ValueError("receipt differs at the application sender")


def measure(work, binary, replace):
    payload = hashlib.shake_256(b"chimera-linux-established-session-v1").digest(131072)
    half = len(payload) // 2
    with contextlib.ExitStack() as stack:
        sockets = {name: listener(stack, name) for name in (*fixture.TCP, *fixture.UDP)}
        fds = tuple(s.fileno() for s in sockets.values())
        ports = {name: s.getsockname()[1] for name, s in sockets.items()}
        app = listener(stack, "application")
        ports["application"] = app.getsockname()[1]
        secret = os.urandom(32).hex()
        home = stack.enter_context(tempfile.TemporaryDirectory(dir=work))
        env = dict(os.environ, HOME=home, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1",
                   PYTHONNOUSERSITE="1", CHIMERA_FIXTURE_PORTS=json.dumps(ports),
                   CHIMERA_REQUIRE_PEER_AUTH="1", CHIMERA_PEER_SECRET=secret)
        stack.enter_context(patch.dict(os.environ, {"CHIMERA_PEER_SECRET": secret}))
        old = launch(stack, binary, "old", fds, env)
        anchor = ports["anchor"]
        old_auth = auth_check(anchor, secret)
        client, sender, receiver = open_stream(stack, ports, app)
        received = bytearray()
        transfer(sender, receiver, payload[:half], received)
        sessions = server_sessions(anchor, secret)
        if len(sessions) != 1 or not sessions[0]["punched"] or sessions[0]["conns"] != 1:
            raise RuntimeError("the incumbent did not own precisely one active test stream")
        original_sid = sessions[0]["session_id"]
        reconnects = client.status()["reconnect_count"]
        service = old
        if replace:
            if stop_process(old) != 0:
                raise RuntimeError("incumbent did not stop cleanly")
            service = launch(stack, binary, "new", fds, env)
        code, beacon = fixture.get(anchor, "/.well-known/chimera.json", credential=secret)
        if (code, beacon["pid"], beacon["node_name"]) != (200, service.pid, "activation-fixture"):
            raise RuntimeError("the expected daemon did not claim the listener set")
        new_auth = auth_check(anchor, secret)
        observed = server_sessions(anchor, secret)
        error = None
        try:
            transfer(sender, receiver, payload[half:], received)
        except (OSError, EOFError) as exc:
            error = type(exc).__name__
        if client.status()["reconnect_count"] != reconnects:
            raise RuntimeError("the client reconnected during the continuity test")
        recovery = None
        if replace:
            _, fresh_sender, fresh_receiver = open_stream(stack, ports, app)
            fresh = bytearray()
            transfer(fresh_sender, fresh_receiver, payload, fresh)
            recovery = {"bytes": len(fresh), "sha256": hashlib.sha256(fresh).hexdigest()}
        return {
            "mode": "stop_then_activate" if replace else "uninterrupted",
            "old_pid": old.pid, "serving_pid": service.pid, "listening_descriptors": len(fds),
            "old_auth": old_auth, "serving_auth": new_auth, "sessions_on_serving_pid": len(observed),
            "has_original_session": any(s["session_id"] == original_sid for s in observed),
            "old_socket_error": error, "reconnections": client.status()["reconnect_count"] - reconnects,
            "bytes_expected": len(payload), "bytes_received": len(received),
            "expected_sha256": hashlib.sha256(payload).hexdigest(),
            "received_sha256": hashlib.sha256(received).hexdigest(),
            "same_stream_complete": error is None and received == payload, "new_stream": recovery,
        }


def command(proc, action):
    proc.stdin.write((action + "\n").encode("ascii"))
    proc.stdin.flush()
    ready, _, _ = select.select([proc.stdout], [], [], 5)
    if not ready:
        raise TimeoutError(f"private daemon {proc.pid} did not acknowledge {action}")
    return proc.stdout.readline().decode("ascii").strip()


def change_owner(anchor, old, new):
    started = time.perf_counter()
    if command(old, "pause") != "pause":
        raise RuntimeError("incumbent failed to pause")
    # Queue a real TCP request while neither process accepts this socket.
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", anchor, timeout=5)) as conn:
        conn.request("GET", "/.well-known/chimera.json", headers={"Connection": "close"})
        if command(new, "resume") != "resume":
            raise RuntimeError("successor failed to resume")
        response = conn.getresponse()
        if response.status != 200 or json.loads(response.read())["pid"] != new.pid:
            raise RuntimeError("queued request did not reach the new owner")
    return round(1000 * (time.perf_counter() - started), 3)


def finish_stream(sender, receiver):
    sender.shutdown(socket.SHUT_WR)
    receiver.shutdown(socket.SHUT_WR)
    if sender.recv(1) or receiver.recv(1):
        raise RuntimeError("application stream contained unexpected bytes after the final receipt")


def check_owner(anchor, secret, service, listener_inode):
    start = time.perf_counter()
    code, beacon = fixture.get(anchor, "/.well-known/chimera.json", credential=secret)
    elapsed = (time.perf_counter() - start) * 1000
    if (code, beacon["node_name"], beacon["pid"]) != (200, "activation-fixture", service.pid):
        raise RuntimeError("the stable beacon did not identify the expected generation")
    for entry in Path(f"/proc/{service.pid}/fd").iterdir():
        try:
            if entry.stat().st_ino == listener_inode and entry.readlink() == Path(f"socket:[{listener_inode}]"):
                break
        except FileNotFoundError:
            continue
    else:
        raise RuntimeError("expected generation does not hold the original listening socket")
    return {"pid": service.pid, "beacon_ms": round(elapsed, 3), "auth": auth_check(anchor, secret)}


def read_keepalive_beacon(conn, expected_pid):
    conn.request("GET", "/.well-known/chimera.json", headers={"Connection": "keep-alive"})
    response = conn.getresponse()
    if response.status != 200 or json.loads(response.read())["pid"] != expected_pid or conn.sock is None:
        raise RuntimeError("established HTTP connection lost its serving generation")
    return conn.sock


def measure_anchor_handoff(work, binary):
    """One shared TCP anchor, separate UDP endpoints, and a surviving direct session per generation."""
    payload = hashlib.shake_256(b"chimera-linux-established-session-v1").digest(131072)
    half = len(payload) // 2
    with contextlib.ExitStack() as stack:
        shared = listener(stack, "anchor")
        app = listener(stack, "application")
        anchor = shared.getsockname()[1]
        inode = os.fstat(shared.fileno()).st_ino
        secret = os.urandom(32).hex()
        stack.enter_context(patch.dict(os.environ, {"CHIMERA_PEER_SECRET": secret}))

        def generation(role):
            sockets = {n: shared if n == "anchor" else listener(stack, n) for n in (*fixture.TCP, *fixture.UDP)}
            ports = {n: s.getsockname()[1] for n, s in sockets.items()}
            ports["application"] = app.getsockname()[1]
            home = stack.enter_context(tempfile.TemporaryDirectory(dir=work))
            env = dict(os.environ, HOME=home, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1",
                       PYTHONNOUSERSITE="1", CHIMERA_FIXTURE_PORTS=json.dumps(ports),
                       CHIMERA_REQUIRE_PEER_AUTH="1", CHIMERA_PEER_SECRET=secret, CHIMERA_FIXTURE_ANCHOR_CONTROL="1")
            process = launch(stack, binary, role, tuple(s.fileno() for s in sockets.values()), env)
            return process, ports

        old, old_ports = generation("old")
        before = check_owner(anchor, secret, old, inode)
        keepalive = stack.enter_context(contextlib.closing(http.client.HTTPConnection("127.0.0.1", anchor, timeout=8)))
        original_http = read_keepalive_beacon(keepalive, old.pid)
        old_client, old_tx, old_rx = open_stream(stack, old_ports, app)
        old_data = bytearray()
        transfer(old_tx, old_rx, payload[:half], old_data)
        old_sessions = server_sessions(anchor, secret)
        if len(old_sessions) != 1 or old_sessions[0]["conns"] != 1:
            raise RuntimeError("incumbent stream absent before handoff")
        new, new_ports = generation("new")
        start_warm = time.perf_counter()
        # Only the successor owns this private Egress listener.
        with socket.create_connection(("127.0.0.1", new_ports["egress"]), timeout=4):
            pass
        readable, _, _ = select.select([new.stdout], [], [], 15)
        if not readable or new.stdout.readline().strip() != b"ready":
            raise RuntimeError("standby did not report readiness on the manager pipe")
        warmup_ms = round((time.perf_counter() - start_warm) * 1000, 3)
        serving_during_warmup = check_owner(anchor, secret, old, inode)
        promotion_ms = change_owner(anchor, old, new)
        promoted = check_owner(anchor, secret, new, inode)
        if read_keepalive_beacon(keepalive, old.pid) is not original_http:
            raise RuntimeError("keep-alive client reconnected during promotion")
        if server_sessions(anchor, secret):
            raise RuntimeError("successor already owns a session before its first offer")
        new_client, new_tx, new_rx = open_stream(stack, new_ports, app)
        new_data = bytearray()
        transfer(new_tx, new_rx, payload[:half], new_data)
        transfer(old_tx, old_rx, payload[half:], old_data)
        new_sessions = server_sessions(anchor, secret)
        if len(new_sessions) != 1 or new_sessions[0]["conns"] != 1:
            raise RuntimeError("new stream did not land on the successor")
        rss = {"old": fixture.rss_kib(old.pid), "new": fixture.rss_kib(new.pid)}
        rollback_ms = change_owner(anchor, new, old)
        rolled_back = check_owner(anchor, secret, old, inode)
        tail = half + half // 2
        transfer(new_tx, new_rx, payload[half:tail], new_data)
        sessions = server_sessions(anchor, secret)
        if not any(s["session_id"] == old_sessions[0]["session_id"] and s["conns"] == 1 for s in sessions):
            raise RuntimeError("original session disappeared across rollback")
        final_switch_ms = change_owner(anchor, old, new)
        if read_keepalive_beacon(keepalive, old.pid) is not original_http:
            raise RuntimeError("keep-alive client reconnected during rollback or the final switch")
        keepalive.close()
        finish_stream(old_tx, old_rx)
        deadline = time.monotonic() + 10
        while int(command(old, "streams")):
            if time.monotonic() >= deadline:
                raise RuntimeError("incumbent still owns an application stream")
            time.sleep(0.025)
        old_client.close()
        old_exit = stop_process(old)
        if old_exit != 0:
            raise RuntimeError(f"incumbent did not retire cleanly: {old_exit}")
        transfer(new_tx, new_rx, payload[tail:], new_data)
        surviving = check_owner(anchor, secret, new, inode)
        reconnects = [c.status()["reconnect_count"] for c in (old_client, new_client)]
        complete = old_data == payload and new_data == payload and reconnects == [0, 0]
        return {
            "mode": "overlap_anchor_then_rollback", "shared_listeners": ["anchor"],
            "separate_listeners_per_generation": len(fixture.TCP) + len(fixture.UDP) - 1,
            "anchor_socket_inode": inode, "before": before, "promoted": promoted, "rollback": rolled_back,
            "bytes_expected_each": len(payload), "bytes_received": [len(old_data), len(new_data)],
            "expected_sha256": hashlib.sha256(payload).hexdigest(),
            "received_sha256": [hashlib.sha256(data).hexdigest() for data in (old_data, new_data)],
            "reconnections": reconnects, "same_stream_complete": complete,
            "standby_warmup_ms": warmup_ms, "serving_during_warmup": serving_during_warmup,
            "pause_to_queued_response_ms": [promotion_ms, rollback_ms, final_switch_ms],
            "established_http_kept_original_socket": True, "rss_kib_while_both_serve": rss,
            "incumbent_retired": True, "incumbent_exit": old_exit,
            "serving_after_retirement": surviving, "surviving_rss_kib": fixture.rss_kib(new.pid),
            "surviving_image": str(Path(f"/proc/{new.pid}/exe").resolve(strict=True)),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("both", "control", "replace", "handoff", "shared"), default="handoff",
                        help="shared uses all fixed listeners, handoff shares the anchor, and both compares immediate replacement with control")
    args = parser.parse_args()
    source = ROOT / "native/chimera_core/c_linux/chimera_spine.c"
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        work = Path(tmp)
        binary = work / "spine"
        command = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread",
                   str(source), "-o", str(binary)]
        subprocess.run(command, check=True, timeout=30)
        modes = (False, True) if args.arm == "both" else (args.arm == "replace",)
        if args.arm == "shared":
            from scripts.measure_linux_shared_listeners import measure_shared

            rows = [measure_shared(work, binary)]
        elif args.arm == "handoff":
            rows = [measure_anchor_handoff(work, binary)]
        else:
            rows = [measure(work, binary, replace) for replace in modes]
        result = {
            "cwd": str(Path.cwd()), "python": sys.version.split()[0],
            "compiler": subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            "rows": rows,
        }
    print(json.dumps(result))
    return 0 if all(row["same_stream_complete"] and row.get("traffic_ok", True) for row in result["rows"]) else 1


if __name__ == "__main__":
    sys.exit(main())
