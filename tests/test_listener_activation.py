"""Linux cold activation with the real daemon and loopback-only TCP/UDP listeners."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


FILE = Path(__file__).resolve()
ROOT = FILE.parents[1]
TCP = ("anchor", "egress", "reverse_http", "reverse_egress", "reverse_relay")
UDP = ("beam", "rpc4", "rpc6", "query", "warp", "imm4", "imm6", "fallback")


def install_listeners(fds):
    import fcntl

    # Move out of the destination range before installing the systemd ABI fds.
    copies = [fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3 + len(fds)) for fd in fds]
    for fd in fds:
        os.close(fd)
    for position, fd in enumerate(copies, 3):
        os.dup2(fd, position, inheritable=True)
        os.close(fd)
    os.environ.update(LISTEN_PID=str(os.getpid()), LISTEN_FDS=str(len(fds)))


def launch_native(binary, fds):
    install_listeners(fds)
    os.execv(binary, [binary, "--activate-listeners", "--", sys.executable, str(FILE), "service"])


def launch_idle(binary, session_fd, fds, streams=()):
    import fcntl

    # Move every preserved socket above the range install_listeners will overwrite.
    saved = [fcntl.fcntl(fd, fcntl.F_DUPFD, 3 + len(fds)) for fd in (session_fd, *streams)]
    for fd in {session_fd, *streams}:
        os.close(fd)
    install_listeners(fds)
    command = [binary, "--idle-phantom", str(saved[0]), "--watch-listeners"]
    if streams:
        command.extend(("--watch-streams", *map(str, saved[1:])))
    os.execv(binary, command)


def handle_anchor_commands(daemon):
    """Only the fixture's parent holds this pipe."""
    for line in sys.stdin:
        command = line.strip()
        if command == "streams":
            sessions = daemon.phantom_status()["server"]["sessions"]
            print(sum(s["conns"] for s in sessions), flush=True)
            continue
        if command not in {"pause", "resume"}:
            raise ValueError(f"invalid fixture anchor command {command!r}")
        daemon.set_http_accepting(command == "resume")
        print(command, flush=True)


def fixture_daemon():
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon

    expected = os.environ.get("CHIMERA_FIXTURE_PACKAGE")
    if expected:
        import chimera_tp
        from importlib.util import source_hash

        origin = Path(chimera_tp.__file__).resolve()
        if origin.parent != Path(expected).resolve():
            raise RuntimeError(f"fixture imported a different release: {origin}")
        with Path(chimera_tp.__spec__.cached).open("rb") as cache:
            header = cache.read(16)
        if int.from_bytes(header[4:8], "little") != 3 or header[8:16] != source_hash(origin.read_bytes()):
            raise RuntimeError("fixture interpreter did not resolve the checked-hash package cache")

    ports = json.loads(os.environ["CHIMERA_FIXTURE_PORTS"])
    cfg = OpsConfig(
        node_name="activation-fixture", role="server", dashboard_bind=f"127.0.0.1:{ports['anchor']}",
        beam_port=ports["beam"], rpc_v4_port=ports["rpc4"], rpc_v6_port=ports["rpc6"],
        query_port=ports["query"], warp_port=ports["warp"], immortal_v4_port=ports["imm4"],
        immortal_v6_port=ports["imm6"], phantom_fallback_port=ports["fallback"],
        phantom_reverse_http_port=ports["reverse_http"], phantom_reverse_egress_port=ports["reverse_egress"],
        phantom_reverse_tquota_port=ports["reverse_relay"], daily_time="", phantom_enabled=False,
    )
    if "application" in ports:
        cfg.phantom_allowed_ports = [ports["application"]]
    daemon = ChimeraDaemon(config=cfg, ops_dir=Path.home(), auto_seed_on_empty=False)
    # Keep discovery and telemetry in the fixture. The transport still starts all
    # server-mode listeners, including the three reverse forwards.
    daemon.platform.ephemeral = True
    daemon.platform.egress.requested_port = ports["egress"]
    return daemon


def run_service(*, notify_ready=False):
    daemon = fixture_daemon()
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    managed = os.environ.get("CHIMERA_FIXTURE_ANCHOR_CONTROL") == "1"
    daemon.start(standby_http=managed)
    try:
        if "LISTEN_PID" in os.environ:
            raise RuntimeError("activation was not fully claimed at service readiness")
        if managed:
            if notify_ready:
                daemon.set_http_accepting(True)
            threading.Thread(target=handle_anchor_commands, args=(daemon,), daemon=True).start()
        if notify_ready or managed:
            print("ready", flush=True)
        done.wait()
    finally:
        if os.environ.get("CHIMERA_FIXTURE_SHUTDOWN_TRACE") == "1":
            import faulthandler

            faulthandler.dump_traceback_later(4, file=sys.stderr)
            try:
                daemon.close()
            finally:
                faulthandler.cancel_dump_traceback_later()
        else:
            daemon.close()


def get(port, path, *, remote=False, credential=""):
    conn = http.client.HTTPConnection(
        "127.0.0.1", port, timeout=10, source_address=("127.0.0.2" if remote else "127.0.0.1", 0)
    )
    try:
        headers = {"Connection": "close", "Cache-Control": "no-store"}
        if credential:
            headers["X-Chimera-Peer-Auth"] = credential
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read(512 * 1024))
    finally:
        conn.close()


def rss_kib(pid):
    rows = Path(f"/proc/{pid}/status").read_text().splitlines()
    return int(next(x.split()[1] for x in rows if x.startswith("VmRSS:")))


def wait_for_idle_native(proc, binary):
    target_signals = (1 << (signal.SIGTERM - 1)) | (1 << (signal.SIGINT - 1))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Native activation exited early with {proc.returncode}")
        process_dir = Path("/proc", str(proc.pid))
        if (process_dir / "exe").resolve() == binary:
            fields = dict(line.split(":", 1) for line in (process_dir / "status").read_text().splitlines())
            if (fields["State"].strip().startswith("S")
                    and int(fields["SigCgt"], 16) & target_signals == target_signals):
                return
        time.sleep(.005)
    raise TimeoutError("Native launcher did not enter its idle state")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "requires Linux and cc")
class ListenerActivationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(build.cleanup)
        cls.binary = Path(build.name) / "spine"
        source = ROOT / "native/chimera_core/c_linux/chimera_spine.c"
        subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-pthread", str(source), "-o", str(cls.binary)], check=True, timeout=30)

    def test_named_peer_egress_rejects_a_wider_bind_and_wrong_socket_type(self):
        from chimera_tp import listener_activation as activation

        env = {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "1"}
        for host, kind in (("0.0.0.0", socket.SOCK_STREAM), ("127.0.0.1", socket.SOCK_DGRAM)):
            with self.subTest(host=host, kind=kind), contextlib.ExitStack() as stack:
                sock = stack.enter_context(socket.socket(type=kind))
                sock.bind((host, 0))
                if kind == socket.SOCK_STREAM:
                    sock.listen()
                key = activation._endpoint(socket.AF_INET, kind, sock.getsockname())
                stack.enter_context(patch.dict(os.environ, env))
                stack.enter_context(patch.object(activation, "_sockets", {key: sock}))
                stack.enter_context(patch.object(activation, "_named_endpoints", {"peer-egress": key}))
                with self.assertRaisesRegex(ValueError, "bind policy"):
                    activation._take(("127.0.0.1", 0), socket.SOCK_STREAM, "peer-egress")
                self.assertIs(activation._sockets[key], sock)

    def test_invalid_inherited_udp_endpoints_fail_before_waiting_for_traffic(self):
        for case in ("unbound", "connected", "duplicate", "reuseport"):
            with self.subTest(case=case), contextlib.ExitStack() as stack:
                sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                if case == "reuseport":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                if case != "unbound":
                    sock.bind(("127.0.0.1", 0))
                if case == "connected":
                    peer = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                    peer.bind(("127.0.0.1", 0))
                    sock.connect(peer.getsockname())
                fds = [sock.fileno()]
                if case == "duplicate":
                    fds.append(stack.enter_context(sock.dup()).fileno())
                elif case == "reuseport":
                    other = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    other.bind(sock.getsockname())
                    fds.append(other.fileno())
                proc = subprocess.Popen([sys.executable, str(FILE), "launch", str(self.binary),
                                         *map(str, fds)], pass_fds=fds, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
                try:
                    self.assertEqual(proc.wait(timeout=2), 2)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=3)

    def test_idle_native_process_exits_on_maintenance_signal(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind(("127.0.0.1", 0))
                fd = sock.fileno()
                proc = subprocess.Popen([sys.executable, str(FILE), "launch", str(self.binary), str(fd)],
                                        pass_fds=(fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    wait_for_idle_native(proc, self.binary)
                    proc.send_signal(sig)
                    self.assertEqual(proc.wait(timeout=2), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=3)

    def test_tcp_and_udp_cold_start_preserve_peers_and_queued_data(self):
        from chimera_tp.hyper_wire import HedgedRpcClient

        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            work = Path(tmp)
            binary = self.binary
            endpoints = {}
            for name in (*TCP, *UDP):
                ipv6 = name in {"rpc6", "imm6"}
                kind = socket.SOCK_STREAM if name in TCP else socket.SOCK_DGRAM
                sock = stack.enter_context(socket.socket(socket.AF_INET6 if ipv6 else socket.AF_INET, kind))
                sock.bind(("::1" if ipv6 else "127.0.0.1", 0))
                if kind == socket.SOCK_STREAM:
                    sock.listen(32)
                endpoints[name] = sock
            fds = tuple(sock.fileno() for sock in endpoints.values())
            ports = {name: sock.getsockname()[1] for name, sock in endpoints.items()}
            inodes = {os.fstat(fd).st_ino for fd in fds}
            secret = os.urandom(24).hex()
            env = dict(os.environ, HOME=tmp, CHIMERA_FIXTURE_PORTS=json.dumps(ports),
                       CHIMERA_PEER_SECRET=secret, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
            for first in ("udp", "egress"):
                with self.subTest(first=first), tempfile.TemporaryFile() as log:
                    proc = subprocess.Popen([sys.executable, str(FILE), "launch", str(binary),
                                             *(str(fd) for fd in fds)], cwd=work, pass_fds=fds, env=env,
                                            stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                    try:
                        wait_for_idle_native(proc, binary)
                        cold = rss_kib(proc.pid)
                        self.assertLess(cold, 8 * 1024)
                        start = time.monotonic()
                        if first == "udp":
                            # No retransmission before the deadline. The first datagram must survive exec.
                            rpc = HedgedRpcClient([("127.0.0.1", ports["rpc4"])], retry_after_ms=30_000)
                            try:
                                reply, _, _ = rpc.call(b"queued-before-start", timeout_s=10)
                                self.assertEqual(reply, b"CHIMERA-PONG:queued-before-start")
                            finally:
                                rpc.close()
                        else:
                            path = f"http://127.0.0.1:{ports['anchor']}/.well-known/chimera.json"
                            code, beacon = get(ports["egress"], path)
                            self.assertEqual((code, beacon["node_name"]), (200, "activation-fixture"))
                        cold_ms = round((time.monotonic() - start) * 1000, 1)
                        self.assertEqual(get(ports["anchor"], "/v1/apps/list", remote=True)[0], 403)
                        self.assertEqual(get(ports["anchor"], "/v1/apps/list", remote=True, credential=secret)[0], 200)
                        live = Path(f"/proc/{proc.pid}/fd")
                        owned = set()
                        for f in live.iterdir():
                            try:
                                owned.add(f.stat().st_ino)
                            except FileNotFoundError:
                                continue
                        self.assertTrue(inodes <= owned, "a listening socket was lost in exec")
                        hot = rss_kib(proc.pid)
                        self.assertLess(hot, 80 * 1024)
                        print(json.dumps(dict(first=first, captured=len(inodes), cold_kib=cold,
                                              active_kib=hot, first_response_ms=cold_ms)), flush=True)
                    except BaseException:
                        log.seek(0)
                        print(log.read(4096).decode(errors="replace"), file=sys.stderr)
                        raise
                    finally:
                        if proc.poll() is None:
                            proc.terminate()
                        try:
                            proc.wait(timeout=12)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                    self.assertEqual(proc.returncode, 0)


if __name__ == "__main__":
    if sys.argv[1:2] == ["launch"]:
        launch_native(sys.argv[2], [int(arg) for arg in sys.argv[3:]])
    elif sys.argv[1:2] == ["idle"]:
        arguments = sys.argv[4:]
        boundary = arguments.index("--watch-streams") if "--watch-streams" in arguments else len(arguments)
        launch_idle(sys.argv[2], int(sys.argv[3]), list(map(int, arguments[:boundary])),
                    list(map(int, arguments[boundary + 1:])))
    elif sys.argv[1:2] == ["control"]:
        install_listeners([int(arg) for arg in sys.argv[2:]])
        os.execv(sys.executable, [sys.executable, str(FILE), "service-ready"])
    elif sys.argv[1:2] in (["service"], ["service-ready"]):
        run_service(notify_ready=sys.argv[1] == "service-ready")
    else:
        unittest.main()
