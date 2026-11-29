"""Exercise a private native PHANTOM session from Windows with the Linux Python reader stopped."""

from __future__ import annotations

import argparse
import base64
from contextlib import closing
import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import secrets
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import zipfile


REPO = Path(__file__).resolve().parents[1]
SOURCES = ("chimera_spine.c", "phantom_idle.c", "phantom_idle.h")
SSH = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=5", "svhome"]

BUILD = """
from pathlib import Path
import hashlib, json, os, shutil, subprocess, sysconfig, tempfile, zipfile, sys
work = Path.cwd().resolve()
assert work.is_relative_to("/mnt/chimera-dev")
with zipfile.ZipFile(sys.argv[0]) as archive:
    for name in ("chimera_spine.c", "phantom_idle.c", "phantom_idle.h"):
        (work / name).write_bytes(archive.read(name))
deps = Path("/mnt/chimera-dev/.chimera-build-deps")
include = Path("/usr/include")
if not (include / "openssl/evp.h").is_file():
    version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", "libssl3t64"], text=True)
    include = deps / ("libssl-dev-" + version) / "usr/include"
command = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread",
           "-DCHIMERA_PHANTOM_IDLE", "-I", str(include), "-I", str(include / sysconfig.get_config_var("MULTIARCH")),
           "chimera_spine.c", "phantom_idle.c", "-l:libcrypto.so.3", "-o", "spine"]
subprocess.run(command, check=True, timeout=30)
binary = work / "spine"
digest = hashlib.sha256(binary.read_bytes()).hexdigest()
dest = deps / "phantom-idle-probes"
dest.mkdir(mode=0o700, exist_ok=True)
assert dest.stat().st_uid == os.getuid() and not dest.stat().st_mode & 0o022
target = dest / digest
if not target.exists():
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        stage = Path(tmp) / "spine"
        shutil.copy2(binary, stage)
        stage.chmod(0o700)
        try:
            os.link(stage, target)
        except FileExistsError:
            pass
assert not target.is_symlink() and hashlib.sha256(target.read_bytes()).hexdigest() == digest
print(json.dumps({"sha256": digest, "compile": command, "bytes": target.stat().st_size}))
"""

GUEST = r"""
from pathlib import Path
import hashlib, json, os, signal, socket, struct, subprocess, sys, time
def emit(obj):
    print(json.dumps(obj), flush=True)
def state(pid):
    keys = ("State:", "VmRSS:", "VmHWM:", "Threads:")
    return {l.split(":")[0]: l.split()[1] for l in Path(f"/proc/{pid}/status").read_text().splitlines()
            if l.startswith(keys)}
config = json.loads(sys.stdin.buffer.readline(1600))
digest = config["binary"]
assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
binary = Path("/mnt/chimera-dev/.chimera-build-deps/phantom-idle-probes") / digest
assert not binary.is_symlink() and hashlib.sha256(binary.read_bytes()).hexdigest() == digest
client, _, local, _ = os.environ["SSH_CONNECTION"].split()
record = bytes.fromhex(config["state"])
assert len(record) == 64 and 0 < config["port"] < 65536
reader = '''
import hashlib, json, os, signal, socket, struct, subprocess, sys
from pathlib import Path
udp = socket.socket(fileno=int(sys.argv[1]))
record = sys.stdin.buffer.read(64)
_, sid, first, last, _, key = struct.unpack("!4sIQQQ32s", record)
os.kill(os.getpid(), signal.SIGSTOP)
udp.settimeout(8)
body = udp.recv(65535)
directory = subprocess.check_output(["systemctl", "--user", "show", "chimera-hyper-daemon.service",
                                     "-p", "WorkingDirectory", "--value"], text=True).strip()
assert Path(directory).resolve().is_relative_to(Path.home() / ".local/share/chimera/releases")
sys.path.insert(0, directory)
from chimera_tp import phantom_tunnel as ph
server = ph.PhantomTunnelServer()
server._tx_counter = last
peer = udp.getpeername()
session = ph._ServerSession(session_id=sid, key=key, token_bytes=os.urandom(8), sock=udp)
session.peer_udp = peer
print(json.dumps({"bytes":len(body),"sha256":hashlib.sha256(body).hexdigest()}), flush=True)
for _ in range(12):
    packet = udp.recv(2048)
    verified = ph.open_any_packet(key, packet)
    assert verified and verified[0] == sid and verified[2][0] == ph._P_PING
    # Production sessions keep the fast wire after negotiation. The fixture
    # selects each representation explicitly to compare both on one socket.
    session.prefer_v9 = packet[:4] == b"PH9N"
    server._dispatch_inner_server(session, udp, peer, verified[2], prefer_v9=session.prefer_v9)
print(json.dumps({"wire_root":directory}),flush=True)
'''
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
    udp.bind((local, 0))
    udp.connect((client, config["port"]))
    fd = udp.fileno()
    def start_reader():
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", reader, str(fd)], pass_fds=(fd,),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            proc.stdin.write(record)
            proc.stdin.close()
            deadline = time.monotonic() + 4
            while state(proc.pid)["State"] != "T":
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise TimeoutError("fixture reader did not enter its startup barrier")
                time.sleep(0.01)
            return proc
        except BaseException:
            proc.kill()
            proc.wait(timeout=3)
            raise

    worker = None if config["cold_python"] else start_reader()
    native = None
    try:
        native = subprocess.Popen([binary, "--idle-phantom", str(fd)], pass_fds=(fd,), stdin=subprocess.PIPE)
        native.stdin.write(record)
        native.stdin.flush()
        assert os.path.samefile(f"/proc/{native.pid}/exe", binary)
        emit({"port": udp.getsockname()[1], "native": native.pid, "reader": worker.pid if worker else None,
              "reader_before": state(worker.pid) if worker else None})
        if sys.stdin.buffer.readline(50) != b"sample\n": raise ValueError("missing sample")
        children_path = Path(f"/proc/{os.getpid()}/task/{os.getpid()}/children")
        emit({"native": state(native.pid), "reader": state(worker.pid) if worker else None,
              "supervisor_children": [int(p) for p in children_path.read_text().split()],
              "native_children": Path(f"/proc/{native.pid}/task/{native.pid}/children").read_text().split()})
        code = native.wait(timeout=8)
        assert code == 75
        if worker is None:
            worker = start_reader()
        assert state(worker.pid)["State"] == "T"
        worker.send_signal(signal.SIGCONT)
        emit({"native_exit": code, "handed_back": json.loads(worker.stdout.readline(1024)),
              "python": state(worker.pid), "reader_pid": worker.pid})
        baseline = json.loads(worker.stdout.readline(1024))
        assert worker.wait(timeout=6) == 0
        emit({"reader_exit": worker.returncode, **baseline})
    finally:
        if native is not None:
            native.stdin.close()
            if native.poll() is None:
                native.terminate()
            native.wait(timeout=5)
        if worker is not None:
            if worker.poll() is None:
                worker.kill()
            worker.wait(timeout=3)
            worker.stdout.close()
"""


def build():
    from chimera_tp.platform.guarded_build import submit
    with tempfile.TemporaryDirectory(prefix="chimera-idle-proof-") as folder:
        with zipfile.ZipFile(Path(folder) / "proof.pyz", "x", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("__main__.py", BUILD)
            for name in SOURCES:
                archive.write(REPO / "native/chimera_core/c_linux" / name, name)
        job = submit("python3 -I -B -S proof.pyz", cwd=folder, expected_ssh_route="phantom_ssh",
                     reuse=False, sync=True, timeout_s=60,
                     admission_policy={"job_memory_mib": 256, "job_disk_mib": 32, "runtime_seconds": 72})
    if not job.get("ok") or job.get("exit_code") != 0:
        raise RuntimeError(f"native build {job.get('state')}: {job.get('stderr') or job.get('error')}")
    return {"attempt_id": job["attempt_id"], "route": job["ssh_route"], "snapshot": job["snapshot"],
            "exit_code": job["exit_code"], **json.loads(job["stdout"])}


def reply(proc):
    import queue
    import threading

    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(proc.stdout.readline(8192)), daemon=True).start()
    line = lines.get(timeout=9)
    if not line:
        raise RuntimeError("private peer fixture exited before sending its receipt")
    return json.loads(line)


def wire_trial(udp, key, sid, first_rx, first_tx):
    from chimera_tp import phantom_tunnel as wire

    timings = []
    for i in range(12):
        seq = first_rx + i
        body = struct.pack("!Q", time.perf_counter_ns() // 1000)
        encode = wire.seal_packet_fast if i % 2 else wire.seal_packet
        nonce = struct.pack("!Q", (1 << 63) | seq)
        raw = encode(key, sid, nonce, wire._pack_inner(wire._P_PING, 0, 0, seq, 0, body))
        start = time.perf_counter()
        udp.send(raw)
        response = udp.recv(512)
        timings.append(round((time.perf_counter() - start) * 1000, 3))
        assert response[:4] == raw[:4]
        assert wire.open_any_packet(key, response) == (sid, struct.pack("!Q", first_tx + i),
                                                      wire._pack_inner(wire._P_PONG, 0, 0, seq, 0, body))
    return timings


def measure(peer_address=None, *, cold_python=False):
    from chimera_tp import phantom_tunnel as wire

    binary = build()
    addresses = subprocess.check_output(["ssh", "-G", "svhome"], encoding="utf-8").splitlines()
    management_ip = str(IPv4Address(next(row.split()[1] for row in addresses if row.startswith("hostname "))))
    peer = str(IPv4Address(peer_address)) if peer_address else management_ip
    ssh = SSH
    if peer != management_ip:
        key_alias = next((row.split()[1] for row in addresses if row.startswith("hostkeyalias ")), management_ip)
        ssh = SSH[:-1] + ["-o", f"HostName={peer}", "-o", f"HostKeyAlias={key_alias}", SSH[-1]]
    encoded = base64.b64encode(GUEST.encode()).decode()
    # No session material is passed in the SSH command or written to the build directory.
    command = ssh + [f"""python3 -I -B -S -u -c 'import base64;exec(base64.b64decode("{encoded}"))'"""]
    key = secrets.token_bytes(32)
    sid = secrets.randbits(32)
    native_range = (501, 640)
    with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as udp:
        udp.connect((peer, 9))  # Route lookup only.
        local_port = udp.getsockname()[1]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as remote:
            try:
                state = struct.pack("!4sIQQQ32s", b"PHI1", sid, *native_range, 0, key)
                remote.stdin.write((json.dumps({"port": local_port, "state": state.hex(),
                                                "binary": binary["sha256"], "cold_python": cold_python})
                                    + "\n").encode())
                remote.stdin.flush()
                ready = reply(remote)
                udp.connect((peer, ready["port"]))
                udp.settimeout(2)
                ms = wire_trial(udp, key, sid, 1, native_range[0])
                remote.stdin.write(b"sample\n")
                remote.stdin.flush()
                sample = reply(remote)
                assert not sample["native_children"]
                if cold_python:
                    assert sample["reader"] is None and sample["supervisor_children"] == [ready["native"]]
                else:
                    assert sample["reader"]["State"] == "T"
                packet = wire.seal_packet(key, sid, struct.pack("!Q", (1 << 63) | 13),
                                          wire._pack_inner(wire._P_DATA, 0, 7, 1, 0, secrets.token_bytes(600)))
                udp.send(packet)
                end = reply(remote)
                assert end["handed_back"] == {"bytes": len(packet), "sha256": hashlib.sha256(packet).hexdigest()}
                python_ms = wire_trial(udp, key, sid, 14, native_range[1] + 1)
                finished = reply(remote)
                assert finished["reader_exit"] == 0 and remote.wait(timeout=6) == 0
            finally:
                remote.stdin.close()
                if remote.poll() is None:
                    try:
                        remote.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        remote.kill()
                        remote.wait()
    return {"build": binary, "fixture": ready, "sample": sample, "rtt_ms": ms, "median_ms": statistics.median(ms),
            "udp_peer": peer, "cold_python": cold_python, "python_rtt_ms": python_ms, "python_median_ms": statistics.median(python_ms),
            "keepalives_per_responder": {"PH5E": 6, "PH9N": 6}, "handoff": {**end, **finished},
            "production_switched": False}


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer-address", help="Optional address of the same SSH-verified svhome node")
    parser.add_argument("--cold-python", action="store_true", help="Start the Python transport only after handoff")
    args = parser.parse_args()
    print(json.dumps(measure(args.peer_address, cold_python=args.cold_python)))
