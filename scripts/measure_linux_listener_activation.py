"""Compare listener activation and a ready Python service on private Linux sockets."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_listener_activation as fixture
from linux_rss_replay import compile_private_copy


def observe_after_idle(proc, binary, anchor_port, seconds):
    """Leave the data path untouched and inspect the same PID before the next request."""
    started = time.monotonic()
    try:
        exit_code = proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        exit_code = None
    result = {"observation_s": round(time.monotonic() - started, 3), "exit": exit_code}
    if exit_code is not None:
        return result
    proc_dir = Path("/proc") / str(proc.pid)
    image = (proc_dir / "exe").resolve(strict=True)
    status = dict(line.split(":", 1) for line in (proc_dir / "status").read_text().splitlines())
    result.update(pid=proc.pid, executable=str(image), native_resident=(image == binary.resolve()),
                  python_resident=(image == Path(sys.executable).resolve()),
                  rss_kib=int(status["VmRSS"].split()[0]), hwm_kib=int(status["VmHWM"].split()[0]))
    start = time.perf_counter()
    code, beacon = fixture.get(anchor_port, "/.well-known/chimera.json?after_idle=1")
    if (code, beacon.get("node_name"), beacon.get("pid")) != (200, "activation-fixture", proc.pid):
        raise RuntimeError("the private service failed to answer after the idle observation")
    result["next_beacon_ms"] = round(1000 * (time.perf_counter() - start), 3)
    return result


def trial(work, binary, package_root, mode, idle_seconds):
    with contextlib.ExitStack() as stack:
        endpoints = {}
        for name in (*fixture.TCP, *fixture.UDP):
            family = socket.AF_INET6 if name in {"rpc6", "imm6"} else socket.AF_INET
            kind = socket.SOCK_STREAM if name in fixture.TCP else socket.SOCK_DGRAM
            sock = stack.enter_context(socket.socket(family, kind))
            sock.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
            if kind == socket.SOCK_STREAM:
                sock.listen(32)
            endpoints[name] = sock
        fds = [sock.fileno() for sock in endpoints.values()]
        ports = {name: sock.getsockname()[1] for name, sock in endpoints.items()}
        token = os.urandom(24).hex()
        # Keep per-request SQLite writes off the shared build disk when tmpfs is available.
        ramdisk = Path("/dev/shm")
        data_parent = ramdisk if ramdisk.is_dir() and os.access(ramdisk, os.W_OK) else work
        folder = stack.enter_context(tempfile.TemporaryDirectory(prefix="chimera-ab-", dir=data_parent))
        env = dict(os.environ, HOME=folder, PYTHONPATH=str(package_root), PYTHONDONTWRITEBYTECODE="1",
                   PYTHONNOUSERSITE="1", CHIMERA_FIXTURE_PACKAGE=str(package_root / "chimera_tp"),
                   CHIMERA_FIXTURE_PORTS=json.dumps(ports), CHIMERA_PEER_SECRET=token)
        if mode == "python":
            command = [sys.executable, str(fixture.FILE), "control"]
        else:
            command = [sys.executable, str(fixture.FILE), "launch", str(binary)]
        stderr = stack.enter_context(tempfile.TemporaryFile())
        spawning = time.perf_counter()
        proc = stack.enter_context(subprocess.Popen(
            [*command, *map(str, fds)], pass_fds=fds, cwd=folder, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
        ))
        try:
            if mode == "python":
                ready, _, _ = select.select([proc.stdout], [], [], 15)
                if not ready or proc.stdout.readline().strip() != b"ready":
                    raise RuntimeError("Python readiness handshake failed")
            else:
                fixture.wait_for_idle_native(proc, binary)
            readiness_ms = round(1000 * (time.perf_counter() - spawning), 3)
            idle_kib = fixture.rss_kib(proc.pid)
            first_verified_ms = None
            times = []
            rss = []
            for index in range(15):
                # A unique URL and cache-control in the fixture force a fresh beacon read.
                url = f"http://127.0.0.1:{ports['anchor']}/.well-known/chimera.json?trial={index}"
                started = time.perf_counter()
                status, beacon = fixture.get(ports["egress"], url)
                times.append(round((time.perf_counter() - started) * 1000, 3))
                if (status, beacon.get("pid"), beacon.get("node_name")) != (200, proc.pid, "activation-fixture"):
                    raise RuntimeError("Egress did not reach the private daemon")
                if index == 0:
                    first_verified_ms = round(1000 * (time.perf_counter() - spawning), 3)
                rss.append(fixture.rss_kib(proc.pid))
            denied, _ = fixture.get(ports["anchor"], "/v1/apps/list", remote=True)
            allowed, _ = fixture.get(ports["anchor"], "/v1/apps/list", remote=True, credential=token)
            if (denied, allowed) != (403, 200):
                raise RuntimeError("Peer authentication failed")
            row = {"mode": mode, "idle_kib": idle_kib, "median_serving_kib": statistics.median(rss),
                   "fixture_spawn_to_ready_ms": readiness_ms, "fixture_spawn_to_first_ms": first_verified_ms,
                   "first_ms": times[0], "warm_median_ms": round(statistics.median(times[1:]), 3),
                   "warm_max_ms": max(times[1:]), "requests": len(times), "peer_status": [denied, allowed]}
            if idle_seconds:
                row["after_idle"] = observe_after_idle(proc, binary, ports["anchor"], idle_seconds)
            return row
        except Exception:
            stderr.seek(0)
            print(stderr.read(1600).decode(errors="replace"), file=sys.stderr)
            raise
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            if proc.returncode and sys.exc_info()[0] is None:
                raise RuntimeError(f"Private service exit code {proc.returncode}")


def measure(idle_seconds=0):
    source = ROOT / "native/chimera_core/c_linux/chimera_spine.c"
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
        work = Path(folder)
        binary = work / "spine"
        build = ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", str(source), "-o", str(binary)]
        subprocess.run(build, check=True, timeout=30)
        package_root = work / "release"
        compiled = compile_private_copy(ROOT, package_root)
        package = package_root / "chimera_tp"
        manifest = {
            path.relative_to(package).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(package.rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}
        }
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        modes = ("native",) if idle_seconds else ("python", "native", "native", "python")
        return {"experiment": "native_after_idle" if idle_seconds else "listener_ab",
                "bytecode": {"mode": "checked-hash", "compiled_modules": compiled,
                             "package_files": len(manifest), "package_sha256": digest},
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                "compiler": subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
                "python": sys.version.split()[0],
                "rows": [trial(work, binary, package_root, mode, idle_seconds) for mode in modes]}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-idle", type=int, default=0, metavar="SECONDS",
                        help="Observe the activated process without sending traffic, in a separate native trial")
    args = parser.parse_args()
    if not 0 <= args.observe_idle <= 120:
        parser.error("--observe-idle must be between 0 and 120 seconds")
    print(json.dumps(measure(args.observe_idle)))
