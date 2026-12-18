"""Preview a verified Linux standby over one pinned SSH channel.

No extra listening socket or new service is created on the remote machine.
Only the local operator selects an epoch and its manifest digest. Never
accept a file path, node, executable, release or SSH endpoint from the page.
A viewer can send flow control or a bounded video profile. The short
profile record contains no text, paths, monitor selection or input data.
"""
from __future__ import annotations

import contextlib
import json
import queue
import re
import shlex
import struct
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

from .display_transport import GATE, ssh

LIMITS = {
    "job_memory_mib": 448, "cpu_quota_pct": 100, "max_tasks": 64,
    "runtime_seconds": 140, "job_disk_mib": 16,
}

WORKER = """
import hashlib, json, os, pathlib, re, struct, sys
epoch, receipt = sys.argv[1:3]
if not re.fullmatch("[a-zA-Z0-9_-]{1,100}", epoch) or not re.fullmatch("[a-f0-9]{64}", receipt):
    raise SystemExit(2)
root = pathlib.Path.home() / ".local/share/chimera/releases" / epoch
meta = root / "RELEASE_MANIFEST.json"
if (root.is_symlink() or meta.is_symlink() or root.stat().st_uid != os.getuid()
        or hashlib.sha256(meta.read_bytes()).hexdigest() != receipt):
    raise SystemExit(3)
# Check all Python files and native objects against the operator's pinned
# manifest before importing any code from this standby.
manifest = json.loads(meta.read_bytes())
if manifest["epoch"] != epoch:
    raise SystemExit(4)
package = root / "chimera_tp"
tree = hashlib.sha256()
count = 0
if package.is_symlink():
    raise SystemExit(5)
for dirname, dirs, files in os.walk(package):
    dirs.sort()
    if any((pathlib.Path(dirname) / d).is_symlink() for d in dirs):
        raise SystemExit(5)
    for name in sorted(files):
        if not name.endswith(".py"):
            continue
        file = pathlib.Path(dirname) / name
        if file.is_symlink():
            raise SystemExit(5)
        relpath = file.relative_to(package).as_posix()
        checksum = hashlib.sha256(file.read_bytes()).hexdigest()
        tree.update((relpath + ":" + checksum + chr(10)).encode("utf8"))
        count += 1
if count != manifest["py_files"] or tree.hexdigest() != manifest["tree_sha256"]:
    raise SystemExit(5)
for rel, expected in manifest["binary_sha256"].items():
    p = root / rel
    if (p.is_symlink() or not p.resolve().is_relative_to(root.resolve())
            or hashlib.sha256(p.read_bytes()).hexdigest() != expected):
        raise SystemExit(6)
for name in ["_chimera_pipewire.so", "_chimera_x264.so"]:
    if "chimera_tp/platform/" + name not in manifest["binary_sha256"]:
        raise SystemExit(7)
os.environ["CHIMERA_EIS_KEYBOARD"] = "0"
sys.path.insert(0, str(root))
from chimera_tp.omega_spine.release_conductor import _staged_identity
if _staged_identity(root, epoch)[2] != receipt:
    raise SystemExit(8)
from chimera_tp.platform import linux_remote_worker as worker
# The real desktop is view-only. Do not subscribe to the clipboard, bind
# a keyboard seat, or forward browser-supplied JSON to the input handler.
worker._MutterClipboardBridge.enable_before_start = lambda self: None
read = worker._read_exact_stream
def video_only(stream, size):
    pending = getattr(video_only, "pending", None)
    if pending is not None:
        video_only.pending = None
        return pending if len(pending) == size else None
    payload = read(stream, size)
    if not payload:
        return None
    if size == 4:
        length = int.from_bytes(payload, "big")
        if length == 8:
            # Consume an entire private profile record here and regenerate
            # a framed 0x11 packet. No arbitrary input payload is admitted.
            raw = read(stream, length)
            if not raw or len(raw) != length:
                return None
            tag, width, rate, fps, quality, chroma = struct.unpack("!BHHBBB", raw)
            if not (tag == 0x11 and 480 <= width <= 3840 and 800 <= rate <= 24000
                    and 5 <= fps <= 60 and 35 <= quality <= 94 and chroma in (0, 1)):
                return None
            config = dict(max_width=width, bitrate_kbps=rate, fps=fps, quality=quality,
                          chroma444=bool(chroma), force_full=True)
            video_only.pending = bytes([0x11]) + json.dumps(config, separators=(",", ":")).encode()
            return len(video_only.pending).to_bytes(4, "big")
        return payload if length in (1, 2, 3, 9) else None
    if size == 2:
        return payload if payload in (bytes((0x18,0)), bytes((0x18,1))) else None
    return payload if (payload[0], len(payload)) in {(0x14,3),(0x12,9),(0x15,1)} else None
worker._read_exact_stream = video_only
raise SystemExit(worker.main(sys.argv[3:]))
"""


def video_args(url):
    parsed = urlsplit(url)
    if (parsed.scheme, parsed.netloc, parsed.path) != ("ws", "127.0.0.1:9780", "/remote/ws"):
        raise ValueError("unexpected local route")
    query = parse_qs(parsed.query, max_num_fields=24)

    def field(name, default):
        (value,) = query.get(name, [default])
        return value

    codec = field("codec", "h264")
    if codec not in {"h264", "tile"}:
        raise ValueError("unsupported codec")
    args = ["--codec", codec, "--monitor", "1", "--cursor", "0"]
    for name, option, default, lo, hi in (
        ("fps", "--fps", 30, 5, 60), ("br", "--bitrate", 8000, 800, 24000),
        ("w", "--width", 1920, 480, 3840), ("q", "--quality", 80, 35, 94),
    ):
        args.extend((option, str(max(lo, min(hi, int(field(name, str(default))))))))
    flags = {name: field(name, "0") == "1"
             for name in ("adaptive", "chroma444", "copyrect", "desktop", "lossless")}
    flags["desktop"] = codec == "h264" and all(flags[k] for k in ("adaptive", "chroma444", "copyrect", "desktop"))
    flags["switch"] = codec == "h264" and field("switch", "0") == "1"
    if (flags["switch"] and flags["adaptive"] and flags["copyrect"]
            and not flags["chroma444"] and field("tiles420", "0") == "1"):
        flags["tiles420"] = True
    surface = codec == "tile" and flags["copyrect"] and flags["lossless"] and field("surface", "0") == "1"
    if surface:
        flags["surface"] = True
    enhanced = surface or (flags["switch"] and (flags["desktop"] or flags.get("tiles420")))
    if enhanced and field("columns", "0") == "1":
        flags["columns"] = True
    if enhanced and field("repeat", "0") == "1":
        flags["repeat-rows"] = True
        if field("atlas", "0") == "1":
            flags["atlas"] = True
    for name, enabled in flags.items():
        args.extend(("--" + name, str(int(enabled))))
    return args


class PreviewDeferred(OSError):
    """Expose a bounded category to local observers. Never include SSH diagnostics."""

    ALLOWED = frozenset({
        "cpu_pressure", "io_pressure", "memory_pressure", "guest_slot_busy",
        "host_load", "ssh_timeout", "service_unhealthy", "service_unavailable",
        "temperature", "ram_reserve", "guard_stopped",
    })

    def __init__(self, reason):
        self.category = reason if isinstance(reason, str) and reason in self.ALLOWED else "capacity"
        super().__init__("preview deferred: " + self.category)


def admit_view(peer, *, pause=time.sleep):
    """Allow the previous viewer to release its lease before opening a new channel."""
    from chimera_tp.platform.work_admission import peer_assessment

    for delay in (.15, .4, 1.0, None):
        admission = peer_assessment(LIMITS, peer=peer)
        if admission.get("accepted") is True:
            return
        reason = admission.get("reason")
        if delay is None or reason not in ("guest_slot_busy", "cpu_pressure", "host_load"):
            raise PreviewDeferred(reason)
        # A fresh assessment must explicitly approve every new session.
        # Neither a delay nor a previous successful assessment grants a lease.
        pause(delay)


class Standby:
    def __init__(self, peer, epoch, receipt):
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", peer)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", epoch)
                or not re.fullmatch(r"[a-f0-9]{64}", receipt)):
            raise ValueError("pin a configured peer, epoch and SHA-256 digest")
        self.peer, self.epoch, self.receipt = peer, epoch, receipt
        self._slot = threading.Lock()

    @contextlib.contextmanager
    def open(self, url):
        from chimera_tp.platform.peer_guard import limited_command

        if not self._slot.acquire(timeout=7):
            raise PreviewDeferred("guest_slot_busy")
        try:
            admit_view(self.peer)
            child = ["/usr/bin/python3", "-I", "-B", "-u", "-c", WORKER, self.epoch, self.receipt,
                     *video_args(url)]
            command = ["python3", "-I", "-B", "-u", "-c", GATE, json.dumps(LIMITS), *child]
            argv = ssh(self.peer, shlex.join(limited_command(command, LIMITS)))
            switchable = child[child.index("--switch") + 1] == "1"
            connection = PipeConnection(
                argv, profiles=switchable or child[child.index("--desktop") + 1] == "1",
                switchable=switchable, surface='--surface' in child,
            )
            try:
                with connection:
                    yield connection
            except EOFError:
                if connection.proc is not None and connection.proc.returncode == 72:
                    raise PreviewDeferred("guard_stopped") from None
                raise
        finally:
            self._slot.release()


def video_profile(config: dict) -> bytes:
    """Pack numeric display settings for the pinned view-only pipe."""
    bounds = {"max_width": (480, 3840), "bitrate_kbps": (800, 24000),
              "fps": (5, 60), "quality": (35, 94)}
    required = set(bounds) | {"chroma444", "force_full"}
    if (not isinstance(config, dict) or not required <= config.keys() <= required | {"monitor", "cursor"}
            or config["force_full"] is not True or type(config["chroma444"]) is not bool
            or type(config.get("cursor", False)) is not bool
            or type(config.get("monitor", 1)) is not int or config.get("monitor", 1) != 1):
        raise ValueError("unsupported profile fields")
    for key, (low, high) in bounds.items():
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError("video profile out of range")
    return struct.pack("!BHHBBB", 0x11, *(config[key] for key in bounds), int(config["chroma444"]))


def mode_status(packet) -> bool:
    return (isinstance(packet, bytes) and len(packet) == 5
            and packet[:2] == b"\x56\x01" and packet[2] <= 1)


class PipeConnection:
    def __init__(self, argv, *, profiles=False, switchable=False, surface=False):
        self.switchable = switchable
        self.surface = surface
        self.argv = argv
        self.profiles = profiles
        self.output = queue.Queue(maxsize=3)
        self.closed = threading.Event()
        self.proc = None
        self.lock = threading.Lock()

    def __enter__(self):
        self.proc = subprocess.Popen(
            self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.reader = threading.Thread(target=self._receive, daemon=True)
        self.reader.start()
        return self

    def _receive(self):
        try:
            while not self.closed.is_set():
                head = self.proc.stdout.read(4)
                if len(head) != 4:
                    break
                length, = struct.unpack("!I", head)
                if not 1 <= length <= 6 * 1024 * 1024:
                    break
                data = self.proc.stdout.read(length)
                if len(data) != length:
                    break
                if (data[0] in (0x54, 0x48) or (data[0] == 0x13 and length == 9)
                        or (self.switchable and mode_status(data))
                        or (self.surface and data == bytes((0x56, 1, 1, 0, 0)))):
                    self.output.put(data, timeout=2)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            self.closed.set()

    def recv(self, timeout):
        try:
            return self.output.get(timeout=timeout)
        except queue.Empty:
            if self.closed.is_set():
                raise EOFError from None
            raise TimeoutError from None

    def send(self, data):
        if self.switchable and isinstance(data, bytes) and data in (b"\x18\x00", b"\x18\x01"):
            self._write(data)
            return
        if (not isinstance(data, (bytes, bytearray)) or not data
                or (data[0], len(data)) not in {(0x14, 3), (0x12, 9), (0x15, 1)}):
            raise ValueError("unsupported video control")
        self._write(data)

    def send_profile(self, config):
        if not self.profiles:
            raise ValueError("profile change not negotiated")
        self._write(video_profile(config))

    def _write(self, data):
        with self.lock:
            if self.closed.is_set():
                raise EOFError
            self.proc.stdin.write(struct.pack("!I", len(data)) + bytes(data))
            self.proc.stdin.flush()

    def __exit__(self, *_):
        self.closed.set()
        with self.lock, contextlib.suppress(OSError):
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        finally:
            self.reader.join(timeout=2.5)
            self.proc.stdout.close()
