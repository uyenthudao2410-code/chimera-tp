"""One synthetic GNOME session, private D-Bus, private IP namespace, one viewer.

The controller starts this script as a normal user with a systemd transient
scope. It only bridges a single connection to its own loopback; it never listens
on the host network or touches the active desktop, clipboard or RDP credentials.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

BUS_XML = """<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow receive_sender="*" eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def command(*argv, timeout=4):
    res = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if res.returncode:
        raise RuntimeError(f"{argv[0]} exited with {res.returncode}: {res.stderr[-250:]!r}")
    return res.stdout


def wait_for(test, children, timeout=10):
    deadline = time.monotonic() + timeout
    while not test():
        for item in children:
            if item.poll() is not None:
                raise RuntimeError(f"early exit: {item.args[0]} {item.returncode}")
        if time.monotonic() > deadline:
            raise TimeoutError("display did not become ready")
        time.sleep(.05)


def verify_installed(archive: Path, folder: Path, receipt: str):
    """Check a local installation against the two pins, without importing it."""
    import hashlib
    import zipfile

    from chimera_tp.omega_spine.release_conductor import _staged_identity

    if (archive.is_symlink() or hashlib.sha256(archive.read_bytes()).hexdigest() != archive.stem
            or folder.is_symlink() or (folder / "RELEASE_MANIFEST.json").is_symlink()
            or (folder / "chimera_tp").is_symlink()):
        raise ValueError("bad archive or standby path")
    tree, count, manifest = _staged_identity(folder, folder.name)
    if manifest != receipt:
        raise ValueError("different installed release")
    package = folder / "chimera_tp"
    required = {"chimera_tp/platform/" + name for name in ("_chimera_pipewire.so", "_chimera_x264.so")}
    with zipfile.ZipFile(archive) as source:
        names = source.namelist()
        modules = {p for p in names if p.startswith("chimera_tp/") and p.endswith(".py")}
        if len(names) != len(set(names)) or len(modules) != count or not required.issubset(names):
            raise ValueError("incomplete display release")
        for relative in modules | required:
            target = folder / relative
            if (not target.resolve().is_relative_to(package.resolve())
                    or target.is_symlink() or target.read_bytes() != source.read(relative)):
                raise ValueError("different display sources")
    return tree


def select_installation(pin):
    """Only the disposable guest may select the pinned, precompiled worker.

    Verify in a separate process running the original benchmark archive. This
    leaves both the web bridge and the worker to import the installed package
    normally, without preloading either in the measured server. No promotion.
    """
    import re

    epoch, receipt = pin
    if (not re.fullmatch("[A-Za-z0-9_-]{1,100}", epoch)
            or not re.fullmatch("[a-f0-9]{64}", receipt)
            or os.getuid() == 0 or socket.if_nameindex() != [(1, "lo")]):
        raise ValueError("invalid private guest release")
    home = Path.home()
    archive = Path(os.environ["PYTHONPATH"])
    folder = home / ".local/share/chimera/releases" / epoch
    if (archive.parent != home / ".cache/chimera-display-bench"
            or not re.fullmatch(r"[0-9a-f]{64}\.zip", archive.name)
            or folder.resolve() != folder or folder.stat().st_uid != os.getuid()
            or folder.stat().st_mode & 0o022 or "chimera_tp" in sys.modules):
        raise ValueError("untrusted release path")
    code = ("import sys; from pathlib import Path; "
            "from benchmarks.display_session import verify_installed; "
            "print(verify_installed(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))")
    tree = subprocess.check_output(
        [sys.executable, "-B", "-P", "-c", code, str(archive), str(folder), receipt],
        stdin=subprocess.DEVNULL, timeout=12, text=True,
    ).strip()
    if not re.fullmatch("[0-9a-f]{64}", tree):
        raise ValueError("unverified installed worker")
    sys.path.insert(0, str(folder))
    os.environ["PYTHONSAFEPATH"] = "1"
    return folder, tree


def setup(children: list, root: Path, rate: int, seconds: int, *, touch=False, travel=False, gtk4=False):
    if os.getuid() == 0 or socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("isolated loopback and unprivileged runtime required")
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        raise RuntimeError("refusing ambient desktop bus")
    os.chdir(root)
    os.environ.update(
        XDG_RUNTIME_DIR=str(root), XDG_CACHE_HOME=str(root / "cache"),
        XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"),
        XDG_SESSION_TYPE="wayland", XDG_CURRENT_DESKTOP="GNOME", HOME=str(root),
        WAYLAND_DISPLAY="chimera-pair", GDK_BACKEND="wayland", GSK_RENDERER="cairo",
        LIBGL_ALWAYS_SOFTWARE="1", LP_NUM_THREADS="1", NO_AT_BRIDGE="1",
        GTK_A11Y="none", GIO_USE_VFS="local", GSETTINGS_BACKEND="keyfile",
        GTK_IM_MODULE="simple", CHIMERA_MATRIX_HZ=str(rate), CHIMERA_MATRIX_SECONDS=str(seconds),
        PYTHONDONTWRITEBYTECODE="1",
    )

    def start(log, *argv, pipe=False, env=None):
        with Path(log).open("wb") as out:
            proc = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if pipe else out, stderr=out, env=env,
            )
        children.append(proc)
        return proc

    Path("bus.conf").write_text(BUS_XML, encoding="utf8")
    bus = start("dbus.log", "dbus-daemon", "--config-file=bus.conf", "--nofork", "--print-address=1", pipe=True)
    address = bus.stdout.readline().decode().strip()
    if not address.startswith("unix:"):
        raise RuntimeError("private bus unavailable")
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
    start("pw.log", "pipewire")
    wait_for(lambda: (root / "pipewire-0").is_socket(), children, timeout=4)
    start("wp.log", "wireplumber")
    for schema, key, value in (
        ("org.gnome.desktop.interface", "enable-animations", "false"),
        ("org.gnome.desktop.session", "idle-delay", "0"),
        ("org.gnome.shell", "start-in-overview", "false"),
        ("org.gnome.shell", "disable-user-extensions", "true"),
        ("org.gnome.desktop.notifications", "show-banners", "false"),
        ("org.gnome.shell", "welcome-dialog-last-shown-version", "'99.0'"),
    ):
        with contextlib.suppress(RuntimeError):
            command("gsettings", "set", schema, key, value)
    start("shell.log", "gnome-shell", "--wayland", "--headless", "--no-x11",
          "--virtual-monitor", "1366x768@60", "--wayland-display", "chimera-pair")
    wait_for(lambda: (root / "chimera-pair").is_socket(), children)
    pattern_env = dict(os.environ, CHIMERA_MATRIX_TOUCH=str(int(touch)),
                       CHIMERA_MATRIX_GTK="4" if gtk4 else "3")
    pattern = "benchmarks.display_travel" if travel else "benchmarks.display_pattern"
    start("pattern.log", sys.executable, "-u", "-m", pattern, env=pattern_env)
    wait_for(lambda: b"frame 0 0 " in Path("pattern.log").read_bytes(), children)
    return start


def start_rdp(start, children, root: Path) -> str:
    # Secrets exist only for this private desktop. Neither is reused or logged.
    password = secrets.token_hex(18)
    cert = str(root / "test.crt")
    key = str(root / "test.key")
    command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
            "-keyout", key, "-out", cert, timeout=12)
    for name, value in (
        ("enable", "true"), ("tls-cert", repr(cert)), ("tls-key", repr(key)),
        ("view-only", "false"), ("negotiate-port", "false"), ("port", "3395"),
        ("screen-share-mode", "'mirror-primary'"),
    ):
        command("gsettings", "set", "org.gnome.desktop.remote-desktop.rdp", name, value)
    env = dict(os.environ, GNOME_REMOTE_DESKTOP_TEST_RDP_USERNAME="displaytest",
               GNOME_REMOTE_DESKTOP_TEST_RDP_PASSWORD=password)
    start("rdp.log", "/usr/libexec/gnome-remote-desktop-daemon", env=env)
    wait_for(lambda: b":3395 " in command("ss", "-H", "-ltn"), children)
    return password


def start_web(trace=False):
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from urllib.parse import urlsplit, parse_qs
    from chimera_tp.platform import remote_ws
    if trace:
        from benchmarks.display_trace import WorkerTiming, trace_bridge

        trace_bridge(remote_ws)
        remote_ws.subprocess = WorkerTiming()

    class OneStream(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != "/remote/ws" or self.headers.get("Upgrade", "").lower() != "websocket":
                self.send_error(404)
                return
            remote_ws.serve_local_ws(self, parse_qs(url.query, max_num_fields=30))

    httpd = HTTPServer(("127.0.0.1", 3395), OneStream)
    threading.Thread(target=httpd.handle_request, daemon=True).start()


def pump(sock: socket.socket):
    def receive():
        try:
            while data := os.read(0, 65536):
                sock.sendall(data)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    threading.Thread(target=receive, daemon=True).start()
    sock.settimeout(75)
    try:
        while data := sock.recv(65536):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
    except (ConnectionError, OSError):
        pass


def usage():
    cg = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::/")[-1]
    cpu = dict(line.split() for line in (cg / "cpu.stat").read_text().splitlines())
    quota, period = (cg / "cpu.max").read_text().split()
    # Raw cgroup limits are checked by the controller. An unlimited unit
    # cannot be compared with a bounded one, even when its peak was small.
    limits = {
        "memory_mib": int((cg / "memory.max").read_text()) / 1048576,
        "memory_high_mib": int((cg / "memory.high").read_text()) / 1048576,
        "swap_bytes": int((cg / "memory.swap.max").read_text()),
        "tasks": int((cg / "pids.max").read_text()),
        "cpu_quota_pct": int(quota) * 100 / int(period),
    }
    return {
        "limits": limits,
        "cpu_usec": int(cpu["usage_usec"]), "throttled_usec": int(cpu["throttled_usec"]),
        "peak_bytes": int((cg / "memory.peak").read_text()),
        "peak_tasks": int((cg / "pids.peak").read_text()), "time_ns": time.monotonic_ns(),
    }


def wait_quiet(*, measure=None, pause=None, intervals=40):
    """Require three consecutive low-CPU intervals before connecting either client."""
    measure = usage if measure is None else measure
    pause = time.sleep if pause is None else pause
    recent = []
    previous = measure()
    started = previous["time_ns"]
    for _ in range(intervals):
        pause(.25)
        current = measure()
        elapsed = current["time_ns"] - previous["time_ns"]
        cpu = current["cpu_usec"] - previous["cpu_usec"]
        if elapsed < 200_000_000 or cpu < 0:
            raise RuntimeError("invalid quiet interval counter")
        # In a one-CPU guest, 1/1000 of the elapsed ns in us would be 100%.
        permille = cpu * 1_000_000 / elapsed
        if permille < 150:
            recent.append(round(permille, 3))
            if len(recent) == 3:
                return {"elapsed_ns": current["time_ns"] - started, "cpu_permille": recent}
        else:
            recent.clear()
        previous = current
    raise TimeoutError("synthetic guest did not become quiet")


def status(initial, children, cost=None, *, snapshot=True):
    rows = []
    keys = []
    pointer = []
    travel = []
    focus = []
    for line in Path("pattern.log").read_text(errors="replace").splitlines():
        if line.startswith("frame "):
            _, mode, frame, stamp = line.split()
            rows.append((int(mode), int(frame), int(stamp)))
        elif line.startswith("test-key "):
            _, name, stamp = line.split()
            keys.append((name, int(stamp)))
        elif line.startswith("test-pointer "):
            _, kind, seq, x, y, stamp = line.split()
            pointer.append([kind, int(seq), int(x), int(y), int(stamp)])
        elif line.startswith("test-travel "):
            _, name, t, *data = line.split()
            travel.append([name, int(t), *map(float, data)])
        elif line.startswith("focus "):
            focus.append(int(line.split()[-1]))
    counts = {k: sum(m == k for m, _, _ in rows) for k in range(5)}
    times = {k: [t for m, _, t in rows if m == k] for k in range(5)}
    end = usage()
    if initial:
        end["boot_cpu_usec"] = initial["cpu_usec"]
        end["guest_start"] = initial.get("guest_start", "cold")
        if "standby" in initial:
            end["standby"] = initial["standby"]
            end["tree_sha256"] = initial["tree_sha256"]
        if "quiet" in initial:
            end["quiet"] = initial["quiet"]
        for name in ("cpu_usec", "throttled_usec", "time_ns"):
            end[name] -= initial[name]
    if cost is not None:
        end["trace"] = cost.finish()
    print("RESOURCES", json.dumps(end), file=sys.stderr, flush=True)
    inputs = {"keys": keys, "focus": focus}
    if pointer:
        inputs["pointer"] = pointer
    if travel:
        inputs["travel"] = travel
    print("INPUTS", json.dumps(inputs), file=sys.stderr, flush=True)
    patterns = ("benchmarks.display_pattern", "benchmarks.display_travel")
    pattern = next((p for p in children if p.args[-1] in patterns), None)
    final = Path("end.png")
    if snapshot and initial and pattern and pattern.poll() is None:
        pattern.send_signal(signal.SIGUSR1)
        until = time.monotonic() + 1.25
        while time.monotonic() < until and pattern.poll() is None and not final.is_file():
            time.sleep(.01)
        if final.is_file():
            print("ENDPNG", base64.b64encode(final.read_bytes()).decode("ascii"), file=sys.stderr, flush=True)
    reference = Path("reference.png")
    if reference.is_file():
        print("REFERENCE", base64.b64encode(reference.read_bytes()).decode("ascii"), file=sys.stderr, flush=True)
    print("PAINTS", json.dumps({"counts": counts, "intervals_ms": {
        k: round((v[-1] - v[0]) / 1e6, 1) for k, v in times.items() if v
    }}), file=sys.stderr, flush=True)


def health():
    while True:
        time.sleep(2)
        sensors = list(Path("/sys/devices/platform/coretemp.0/hwmon").glob("*/temp*_input"))
        free = next(int(row.split()[1]) for row in Path("/proc/meminfo").read_text().splitlines()
                    if row.startswith("MemAvailable:")) / 1024
        if not sensors or max(float(f.read_text()) for f in sensors) >= 70000 or free < 2560 or os.getloadavg()[0] > 1.8:
            print("capacity limit reached", file=sys.stderr, flush=True)
            os.kill(os.getpid(), signal.SIGTERM)
            return


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("protocol", choices=("rdp", "web"))
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--standby", nargs=2, metavar=("EPOCH", "RECEIPT"))
    parser.add_argument("--touch", action="store_true", help="Observe pointer events on the private GTK fixture")
    parser.add_argument("--travel", action="store_true", help="Observe a kinetic GtkScrolledWindow")
    parser.add_argument("--gtk4", action="store_true", help="Use the GTK 4 travel widget")
    parser.add_argument("--rdp-pointer", action="store_true", help="Use the same GTK marker for RDP mouse events")
    parser.add_argument("--guest-start", choices=("cold", "quiet"), default="cold")
    parser.add_argument("--export-page", action="store_true",
                        help="Export the synthetic text source after measurement only")
    parser.add_argument("--rate", type=int, choices=(15, 24, 30, 60), default=30)
    parser.add_argument("--seconds", type=int, choices=range(2, 16), default=5)
    args = parser.parse_args()
    installed = select_installation(args.standby) if args.standby else None
    children = []
    initial = None
    cost = None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))
    threading.Thread(target=health, daemon=True).start()
    here = Path.cwd()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="ch-pair-", dir="/tmp") as directory:
        try:
            root = Path(directory)
            if args.touch and args.protocol != "web":
                raise ValueError("touch mode only supports the isolated web client")
            if args.rdp_pointer and args.protocol != "rdp":
                raise ValueError("RDP pointer events require the isolated RDP session")
            if args.gtk4 and not args.travel:
                raise ValueError("GTK 4 requires the travel widget")
            if args.travel and not args.touch:
                raise ValueError("scroll distance requires the touch fixture")
            start = setup(children, root, args.rate, args.seconds,
                          touch=args.touch or args.rdp_pointer, travel=args.travel, gtk4=args.gtk4)
            password = ""
            if args.protocol == "rdp":
                password = start_rdp(start, children, root)
            else:
                start_web(args.trace)
                if installed:
                    from chimera_tp.platform import remote_ws
                    if Path(remote_ws.__file__).resolve().parents[2] != installed[0]:
                        raise RuntimeError("bridge did not select the installed worker")
            time.sleep(.8)
            if not Path("pattern.pid").is_file():
                raise RuntimeError("no isolated window")
            quiet = wait_quiet() if args.guest_start == "quiet" else None
            with socket.create_connection(("127.0.0.1", 3395), timeout=8) as local:
                local.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                initial = usage()
                initial["guest_start"] = args.guest_start
                if installed:
                    initial.update(standby=args.standby, tree_sha256=installed[1])
                if quiet is not None:
                    initial["quiet"] = quiet
                if args.trace:
                    from benchmarks.display_trace import GuestCost

                    cost = GuestCost(children, usage)
                print("READY", password, flush=True)
                pump(local)
        finally:
            if Path("pattern.log").is_file():
                status(initial, children, cost, snapshot=not args.gtk4)
                if args.export_page and initial and Path("end.png").is_file():
                    from io import BytesIO
                    from benchmarks.display_scene import make_surfaces

                    output = BytesIO()
                    page, _ = make_surfaces()
                    page.write_to_png(output)
                    if output.tell() <= 6 * 1024 * 1024:
                        encoded = base64.b64encode(output.getvalue()).decode("ascii")
                        print("TESTPAGE", encoded, file=sys.stderr, flush=True)
                if args.trace:
                    from benchmarks.display_trace import timing_summary
                    timing_summary()
            for item in reversed(children):
                if item.poll() is None:
                    item.terminate()
            for item in reversed(children):
                try:
                    item.wait(timeout=.35)
                except subprocess.TimeoutExpired:
                    item.kill()
                    item.wait(timeout=.6)
            for name in ["shell.log", "dbus.log", "rdp.log", "pattern.log", "pw.log", "wp.log"]:
                if not Path(name).is_file():
                    continue
                for line in Path(name).read_text(errors="ignore").splitlines()[-8:]:
                    if ("frame " not in line and "password" not in line.lower()
                            and "credentials" not in line.lower()):
                        print(name, line[:164], file=sys.stderr)
            os.chdir(here)


if __name__ == "__main__":
    main()
