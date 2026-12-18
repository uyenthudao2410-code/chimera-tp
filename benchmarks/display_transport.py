"""Controller-side, single-peer transport for the paired screen benchmark.

Windows and Linux use the same SSH pipe for each trial. No host port is
exposed. Both trial endpoints replace the physical desktop with a private
Mutter virtual monitor. All inputs are fixed test symbols sent only to it.
"""
from __future__ import annotations

from contextlib import contextmanager
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
from io import BytesIO
from pathlib import Path
import re
import secrets
import select
import shlex
import socket
import subprocess
import threading
import time
from typing import Iterator
import zipfile

ROOT = Path(__file__).resolve().parents[1]
# Both protocols use the same private desktop and the same enforced limits.
# Keep 64 MiB for the SSH supervisor in addition to the inner hard limit.
GUEST_MEMORY_MIB = 640
GUEST_TASKS = 122
BUDGET = {"job_memory_mib": GUEST_MEMORY_MIB + 64, "cpu_quota_pct": 100, "max_tasks": 128,
          "runtime_seconds": 145, "job_disk_mib": 32}
GATE = """
import sys, json, urllib.request, pathlib, subprocess, time, signal
with urllib.request.urlopen("http://127.0.0.1:9780/.well-known/chimera.json", timeout=3) as res:
    installed = pathlib.Path(json.load(res)["runtime_source_dir"])
if installed.name == "chimera_tp":
    installed = installed.parent
sys.path.insert(0, str(installed))
from chimera_tp.platform import peer_guard as guard
try:
    with guard.reserve(guard.DEFAULT_ROOT, json.loads(sys.argv[1])) as slot:
        print("admission ok", slot["health"]["load1"], file=sys.stderr, flush=True)
        proc = subprocess.Popen(sys.argv[2:])
        try:
            while proc.poll() is None:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    guard.recheck_running(guard.DEFAULT_ROOT, slot["effective_policy"])
            sys.exit(proc.returncode)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
except guard.AdmissionDeferred as exc:
    # A terminated guest can leave stderr mid-record. Start a fresh line.
    print("\\ndeferred", exc.reason, file=sys.stderr, flush=True)
    sys.exit(72)
"""
STAGE = """
from pathlib import Path
import hashlib,os,sys
os.umask(0o077)
stage=Path.home()/".cache"/"chimera-display-bench"
stage.mkdir(exist_ok=True,parents=True,mode=0o700)
assert not stage.is_symlink() and stage.stat().st_uid==os.getuid() and stage.stat().st_mode & 0o077==0
data=sys.stdin.buffer.read(10000000)
h=hashlib.sha256(data).hexdigest()
assert h==sys.argv[1]
file=stage/(h+".zip")
if not file.exists():
    with file.open('xb') as f:f.write(data)
assert hashlib.sha256(file.read_bytes()).hexdigest()==h
print(file)
"""


# On this Windows host the dynamic TCP range starts at 10000. Consecutive
# loopback allocations can cover the entire 81-port prefix through 10080.
# Keep OS selection and a finite limit even on a misconfigured host.
_PORT_ATTEMPTS = 96


@contextmanager
def browser_server(handler: type[BaseHTTPRequestHandler]) -> Iterator[ThreadingHTTPServer]:
    """Keep the OS-chosen socket bound from selection through shutdown."""
    for _ in range(_PORT_ATTEMPTS):
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            # Custom Windows dynamic ranges can assign 10080. Chrome refuses
            # that port before the request reaches our HTTP handler.
            if server.server_port <= 10080:
                continue
            server.daemon_threads = True
            yield server
            return
    raise OSError("no high loopback port available for the browser fixture")


def display_listener() -> socket.socket:
    """Return a bound loopback listener, keeping the port reserved for the trial."""
    for _ in range(_PORT_ATTEMPTS):
        listener = socket.socket()
        try:
            listener.bind(("127.0.0.1", 0))
            if listener.getsockname()[1] > 10080:
                listener.listen(6)
                listener.settimeout(20)
                return listener
        except BaseException:
            listener.close()
            raise
        listener.close()
    raise OSError("no high loopback port available for the display channel")


def ssh(peer: str, script: str):
    if not re.fullmatch("[A-Za-z0-9_-]{1,63}", peer):
        raise ValueError("expected SSH host alias")
    return ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=7", "-o", "Compression=no", peer, script]


def stage(peer: str, *, native: Path | None = None, codec: Path | None = None):
    from chimera_tp.platform.work_admission import peer_assessment

    decision = peer_assessment(BUDGET, peer=peer)
    if not decision.get("accepted"):
        raise RuntimeError("guest deferred: " + str(decision.get("reason")))
    payload = BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as f:
        f.writestr(zipfile.ZipInfo("benchmarks/__init__.py"), "")
        for script in ("display_pattern", "display_scene", "display_session", "display_trace", "display_travel"):
            f.write(ROOT / "benchmarks" / f"{script}.py", f"benchmarks/{script}.py")
        for item in ("native/chimera_pipewire/capture.c", "native/chimera_x264/encode.c", "scripts/build_pipewire.py"):
            f.write(ROOT / item, item)
        for library, name in ((native, "_chimera_pipewire.so"), (codec, "_chimera_x264.so")):
            if library is not None:
                if library.is_symlink() or library.name != name or not library.is_file():
                    raise ValueError("expected a compiled " + name)
                f.write(library, "chimera_tp/platform/" + name)
        for path in sorted((ROOT / "chimera_tp").rglob("*.py")):
            if not path.is_symlink() and "__pycache__" not in path.parts:
                f.write(path, path.relative_to(ROOT).as_posix())
    data = payload.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    remote = shlex.join(["python3", "-c", STAGE, digest])
    # A verified, content-addressed bundle can be reused across paired sessions.
    probe = shlex.join(["python3", "-c", """
from pathlib import Path
import hashlib,sys,os
file=Path.home()/".cache"/"chimera-display-bench"/(sys.argv[1]+".zip")
if (file.is_file() and not file.is_symlink() and file.stat().st_uid==os.getuid()
        and not file.stat().st_mode & 0o022 and not file.parent.is_symlink()
        and file.parent.stat().st_uid==os.getuid() and not file.parent.stat().st_mode & 0o077
        and hashlib.sha256(file.read_bytes()).hexdigest()==sys.argv[1]):
    print(file)
""", digest])
    res = subprocess.run(ssh(peer, probe), stdout=subprocess.PIPE, timeout=15, check=True)
    if not res.stdout.strip():
        res = subprocess.run(ssh(peer, remote), input=data, stdout=subprocess.PIPE, timeout=45, check=True)
    path = res.stdout.decode().strip()
    if not path.endswith(f"/.cache/chimera-display-bench/{digest}.zip"):
        raise ValueError("unexpected bundle path")
    return path


class Channel:
    startup_timeout = 36

    def __init__(self, peer: str, archive: str, protocol: str, rate: int, seconds: int, *,
                 trace=False, export_page=False, guest_start="cold", touch=False, rdp_pointer=False,
                 travel=False, gtk4=False, standby=None):
        if type(touch) is not bool or (touch and protocol != "web"):
            raise ValueError("touch measurement requires an isolated web guest")
        if type(rdp_pointer) is not bool or (rdp_pointer and protocol != "rdp"):
            raise ValueError("RDP pointer measurement needs a private RDP guest")
        if type(travel) is not bool or (travel and not touch):
            raise ValueError("scroll distance requires an isolated touch guest")
        if type(gtk4) is not bool or (gtk4 and not travel):
            raise ValueError("GTK 4 requires an isolated travel fixture")
        self.travel = travel
        self.gtk4 = gtk4
        self.touch = touch
        self.rdp_pointer = rdp_pointer
        if standby is not None and (
                not isinstance(standby, (tuple, list)) or len(standby) != 2
                or not all(isinstance(s, str) for s in standby)
                or not re.fullmatch("[A-Za-z0-9_-]{1,100}", standby[0])
                or not re.fullmatch("[a-f0-9]{64}", standby[1])):
            raise ValueError("invalid standby identity")
        if guest_start not in ("cold", "quiet"):
            raise ValueError("unexpected guest startup mode")
        if not re.fullmatch(r"/home/[a-z0-9_-]+/\.cache/chimera-display-bench/[0-9a-f]{64}\.zip", archive):
            raise ValueError("invalid benchmark bundle")
        from chimera_tp.platform.peer_guard import limited_command

        if protocol not in ("web", "rdp") or rate not in (15, 24, 30, 60) or not 2 <= seconds <= 15:
            raise ValueError("invalid protocol, rate or duration")
        account = archive.split("/")[2]
        isolated = [
            "sudo", "-n", "systemd-run", "--quiet", "--pipe", "--wait", "--collect", "--service-type=exec",
            "--uid=" + account, "--gid=" + account,
            "--property=PrivateNetwork=yes", "--property=PrivateTmp=yes",
            # GNOME 50.2 initializes its standard fusermount3 helper even when the
            # Microsoft client disables clipboard redirection. Keep its transient
            # mount in this unit's private namespace, under the disposable HOME.
            "--property=PrivateMounts=yes",
            *(["--property=NoNewPrivileges=yes"] if protocol == "web" else []),
            "--property=RuntimeMaxSec=125", "--property=TimeoutStopSec=3",
            "--property=CPUQuota=100%", "--property=CPUWeight=25", "--property=Nice=8",
            f"--property=TasksMax={GUEST_TASKS}",
            f"--property=MemoryMax={GUEST_MEMORY_MIB}M",
            f"--property=MemoryHigh={GUEST_MEMORY_MIB * 4 // 5}M",
            "--property=MemorySwapMax=0", "--property=KillMode=control-group", "--property=LimitCORE=0",
            "--property=UMask=0077", "--setenv=PYTHONPATH=" + archive,
            "--", "/usr/bin/python3", "-B", "-u", "-m", "benchmarks.display_session", protocol,
            "--rate", str(rate), "--seconds", str(seconds), "--guest-start", guest_start,
            *(["--trace"] if trace else []),
            *(["--standby", *standby] if standby else []),
            *(["--export-page"] if export_page else []),
            *(["--touch"] if touch else []),
            *(["--travel"] if travel else []),
            *(["--gtk4"] if gtk4 else []),
            *(["--rdp-pointer"] if rdp_pointer else []),
        ]
        supervisor = ["python3", "-I", "-B", "-u", "-c", GATE, json.dumps(BUDGET), *isolated]
        remote = shlex.join(limited_command(supervisor, BUDGET))
        self.argv = ssh(peer, remote)
        self.proc = None
        self.protocol = protocol
        self.nonce = secrets.token_hex(16)
        self.listener = None
        self.rx = 0
        self.tx = 0
        self.messages = []
        self.invalid_records = set()
        self.metadata = {}
        self.reference = None
        self.final_reference = None
        self.test_page = None
        self.peer = None
        self.secret = None

    _pngs = {
        b"TESTPAGE": ("test_page", 8 * 1024 * 1024 + 1),
        b"ENDPNG": ("final_reference", 5 * 1024 * 1024 - 1),
        b"REFERENCE": ("reference", 799999),
    }

    def _diagnostic_record(self, row: bytes) -> None:
        """Keep draining the channel after a guard interrupts a large record."""
        name, _, payload = row.partition(b" ")
        known_json = name in (b"INPUTS", b"RESOURCES", b"PAINTS", b"TIMING")
        if known_json or name in self._pngs:
            field = name.decode("ascii")
            try:
                if not row.endswith(b"\n"):
                    raise ValueError("truncated guest record")
                if known_json:
                    self.metadata[field.lower()] = json.loads(payload)
                else:
                    target, limit = self._pngs[name]
                    if len(payload) > limit:
                        raise ValueError("guest image exceeds budget")
                    data = base64.b64decode(payload.rstrip(b"\r\n"), validate=True)
                    # A truncated base64 stream can end at a valid quartet.
                    # Full pixel checks are still required by the scorer.
                    if not (data.startswith(b"\x89PNG\r\n\x1a\n")
                            and data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")):
                        raise ValueError("incomplete PNG")
                    setattr(self, target, data)
                return
            except (ValueError, RecursionError):
                self.invalid_records.add(field)
                message = "invalid guest record " + field
        else:
            message = row[:1024].decode("utf8", "replace").strip()[:255]
        if not message:
            return
        if len(self.messages) < 40:
            self.messages.append(message)
        elif message.startswith(("capacity ", "deferred ")):
            self.messages[-1] = message

    def start(self):
        self.listener = display_listener()
        self.port = self.listener.getsockname()[1]
        self.proc = subprocess.Popen(
            self.argv, stdout=subprocess.PIPE, stdin=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def stderr():
            from io import BufferedReader

            for row in BufferedReader(self.proc.stderr, buffer_size=65536):
                self._diagnostic_record(row)

        self.stderr_thread = threading.Thread(target=stderr, daemon=True)
        self.stderr_thread.start()
        ready = queue.Queue(1)

        def read_ready():
            try:
                ready.put(self.proc.stdout.readline(128))
            except (OSError, ValueError):
                ready.put(b"")

        threading.Thread(target=read_ready, daemon=True).start()
        try:
            hello = ready.get(timeout=self.startup_timeout)
        except queue.Empty as exc:
            raise TimeoutError("private display startup timed out") from exc
        if not hello.startswith(b"READY "):
            self.proc.wait(timeout=6)
            self.stderr_thread.join(timeout=1)
            # Keep the actual reason before traceback paths: the trial
            # journal has a fixed character budget per failed attempt.
            reason = next((line for line in reversed(self.messages)
                           if line.startswith(("TimeoutError:", "RuntimeError:", "OSError:", "ValueError:",
                                               "deferred ", "capacity limit reached"))), None)
            if reason is None:
                reason = f"guest exit {self.proc.returncode} before READY"
            raise RuntimeError("display startup: " + reason)
        self.secret = hello[6:].strip().decode("ascii")
        self.worker = threading.Thread(target=self.forward, daemon=True)
        self.worker.start()

    def _accept(self):
        # Chrome may preconnect to the HTML origin before sending the real
        # WebSocket upgrade. An idle speculative socket is never the client.
        pending = set()
        deadline = time.monotonic() + 18
        try:
            while time.monotonic() < deadline:
                readable, _, _ = select.select([self.listener, *pending], [], [], .25)
                for sock in readable:
                    if sock is self.listener:
                        conn, _ = sock.accept()
                        if len(pending) < 10:
                            pending.add(conn)
                        else:
                            conn.close()
                        continue
                    prefix = sock.recv(4096, socket.MSG_PEEK)
                    if self.protocol == "rdp":
                        valid = prefix.startswith(b"\x03")
                    else:
                        if prefix and b"\r\n" not in prefix and len(prefix) < 4096:
                            time.sleep(.002)
                            continue
                        request = prefix.split(b"\r\n", 1)[0]
                        valid = (request.startswith(b"GET /remote/ws?")
                                 and f"&trial={self.nonce} ".encode() in request)
                    pending.remove(sock)
                    if valid:
                        return sock
                    sock.close()
        finally:
            self.listener.close()
            for other in pending:
                other.close()
        return None

    def forward(self):
        try:
            sock = self._accept()
        except (OSError, ValueError):
            return
        if sock is None:
            return
        self.peer = sock

        def to_linux():
            try:
                while data := sock.recv(65536):
                    self.tx += len(data)
                    view = memoryview(data)
                    while view:
                        n = self.proc.stdin.write(view)
                        if not n:
                            return
                        view = view[n:]
            except (OSError, ValueError):
                pass
            finally:
                self.proc.stdin.close()

        with sock:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=to_linux, daemon=True).start()
            try:
                while data := self.proc.stdout.read(65536):
                    self.rx += len(data)
                    sock.sendall(data)
            except (OSError, ValueError):
                # Drain outstanding data even when the viewer closes mid-frame.
                # Both guest diagnostics and the remote exit status share SSH.
                try:
                    self.proc.stdin.close()
                    while self.proc.stdout.read(65536):
                        pass
                except (OSError, ValueError):
                    pass
            finally:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        if self.listener:
            self.listener.close()
        if self.peer:
            try:
                self.peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            self.stderr_thread.join(timeout=2)
            if hasattr(self, "worker"):
                self.worker.join(timeout=1)
            self.proc.stdout.close()
            self.proc.stderr.close()
        if self.invalid_records:
            # Never score a partially recorded trial, even if a later
            # envelope with the same name happened to decode successfully.
            self.reference = self.final_reference = self.test_page = None
        self.secret = None


@contextmanager
def display(peer: str, archive: str, protocol: str, rate: int, seconds: int):
    instance = Channel(peer, archive, protocol, rate, seconds)
    try:
        instance.start()
        yield instance
    finally:
        instance.close()
