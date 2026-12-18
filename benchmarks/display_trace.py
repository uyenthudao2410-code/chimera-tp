"""Opt-in timing instrumentation for a private, synthetic display.

Report durations and frame sizes only. No keystroke content, pixels, directory
paths or clipboard data are captured here. No instrumented trials are scored.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import time


def check_guest():
    if (os.name != "posix" or os.getuid() == 0 or socket.if_nameindex() != [(1, "lo")]
            or os.getenv("WAYLAND_DISPLAY") != "chimera-pair"
            or not str(Path.cwd()).startswith("/tmp/ch-pair-")
            or str(Path.cwd()) != os.getenv("XDG_RUNTIME_DIR")):
        raise RuntimeError("not a benchmark guest")


def memory_sample(label):
    """Record only aggregate process counters within the synthetic guest."""
    with open("/proc/self/status", encoding="ascii", errors="ignore") as status:
        for row in status:
            if row.startswith(("VmRSS:", "VmHWM:")):
                mark(label + "-" + row.partition(":")[0], int(row.split()[1]))
    # The fd may be mapped twice by PipeWire. Keep distinct objects by
    # device and inode, excluding ring buffers and short control segments.
    shared = {}
    with open("/proc/self/maps", encoding="ascii", errors="ignore") as maps:
        for line in maps:
            info = line.split(maxsplit=5)
            if len(info) < 6 or not info[1].endswith("s") or "memfd:" not in info[5]:
                continue
            start, end = (int(x, 16) for x in info[0].split("-"))
            if end - start >= 1024 * 1024:
                key = info[3:5]
                shared[tuple(key)] = max(shared.get(tuple(key), 0), end - start)
    mark(label + "-shared-kib", sum(shared.values()) // 1024)
    mark(label + "-objects", len(shared))


def mark(name, value=0):
    with open("times.log", "a", encoding="ascii") as f:
        f.write(f"{time.monotonic_ns()} {name} {value}\n")


def trace_bridge(transport):
    """Instrument only the private WebSocket guest, never the real daemon.

    Record the inbound command boundary and the final kernel write, not
    payload bytes. Match one bridge read with its send on the same thread.
    The socket can also carry control frames from a different thread.
    """
    import threading

    check_guest()
    local = threading.local()
    put = transport.write_worker_message
    get = transport._worker_wire
    send = transport._sendall_resilient

    def command(stream, lock, body):
        if body and body[0] in (3, 4, 5, 0x10):
            mark("ingress")
        elif body and body[0] == 0x12 and len(body) >= 9:
            mark("ping", len(body))
        return put(stream, lock, body)

    def message(stream):
        wire = get(stream)
        local.pending = None
        if wire is None or len(wire) < 3 or wire[0] != 0x82:
            return wire
        start = 2 if wire[1] < 126 else (4 if wire[1] == 126 else 10)
        if start < len(wire) and wire[start] in (0x48, 0x54):
            # Keep only the identity. Do not extend the image's lifetime
            # while the bridge waits for the next worker message.
            local.pending = id(wire)
            mark("bridge", len(wire) - start)
        elif len(wire) == start + 9 and wire[start] == 0x13:
            mark("pong", 9)
        return wire

    def transmitted(sock, wire, *args, **kwargs):
        tracked = getattr(local, "pending", None) == id(wire)
        if tracked:
            local.pending = None
        ok = send(sock, wire, *args, **kwargs)
        if tracked:
            mark("sent" if ok else "send-error", len(wire))
        return ok

    transport.write_worker_message = command
    transport._worker_wire = message
    transport._sendall_resilient = transmitted


class WorkerTiming:
    worker = None

    def __getattr__(self, name):
        return getattr(subprocess, name)

    @staticmethod
    def Popen(command, **kwargs):
        check_guest()
        if command[1:3] != ["-m", "chimera_tp.platform.linux_remote_worker"]:
            raise RuntimeError("unexpected worker")
        mark("launch")
        proc = subprocess.Popen([*command[:2], "benchmarks.display_trace", *command[3:]], **kwargs)
        WorkerTiming.worker = proc
        return proc


def _child_cpu(proc, ticks):
    """Return CPU time of one known guest child, or None after it exits."""
    if proc is None or proc.poll() is not None:
        return None
    try:
        # The second field is a parenthesized name. It can contain spaces
        # and parentheses. Never record the name or command line.
        suffix = Path(f"/proc/{proc.pid}/stat").read_text().rpartition(") ")[2].split()
        return (int(suffix[11]) + int(suffix[12])) * 1_000_000 // ticks
    except (OSError, ValueError, IndexError):
        return None


class GuestCost:
    """Attribute CPU within one synthetic guest. Disabled for scored runs."""

    def __init__(self, children, usage):
        import threading

        check_guest()
        self._read = usage
        self._ticks = os.sysconf("SC_CLK_TCK")
        self._app = next((p for p in children if p.args[-1] == "benchmarks.display_pattern"), None)
        self._shell = next((p for p in children if p.args[0] == "gnome-shell"), None)
        self._rdp = next((p for p in children if p.args[0].endswith("/gnome-remote-desktop-daemon")), None)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="display-cost")
        self._rows = []
        self._capture()
        self._thread.start()

    def _capture(self):
        stats = self._read()
        self._rows.append([
            time.monotonic_ns(), stats.get("cpu_usec"), stats.get("throttled_usec"),
            time.process_time_ns() // 1000,
            _child_cpu(self._app, self._ticks), _child_cpu(self._shell, self._ticks),
            _child_cpu(self._rdp or WorkerTiming.worker, self._ticks),
        ])

    def _run(self):
        while len(self._rows) < 1500 and not self._stop.wait(.1):
            self._capture()

    def finish(self):
        self._stop.set()
        self._thread.join(timeout=1)
        if not self._thread.is_alive():
            self._capture()
        return {
            "columns": ["monotonic_ns", "group_us", "throttled_us", "supervisor_us",
                        "pattern_us", "shell_us", "server_us"],
            "child_resolution_us": 1_000_000 // self._ticks,
            "rows": list(self._rows),
        }


def compact_timings(rows):
    """Bound the diagnostic message and retain both startup and teardown."""
    if not rows:
        return []
    start = rows[0][0]
    if len(rows) > 850:
        # Preserve the last worker memory counters even on a busy scroll.
        # Never imply that adjacent retained samples were consecutive.
        gap = (rows[817][0], "omitted", len(rows) - 849)
        rows = [*rows[:817], gap, *rows[-32:]]
    return [[round((t - start) / 1e6, 2), kind, value] for t, kind, value in rows]


def timing_summary():
    check_guest()
    if not Path("times.log").exists():
        return
    rows = []
    for line in Path("times.log").read_text().splitlines():
        stamp, label, value = line.split()
        rows.append((int(stamp), label, int(value)))
    for line in Path("pattern.log").read_text().splitlines():
        if line.startswith(("test-key ", "test-pointer ")):
            rows.append((int(line.split()[-1]), "app", 0))
        elif line.startswith("frame "):
            rows.append((int(line.split()[-1]), "paint", 0))
    rows.sort()
    short = compact_timings(rows)
    import sys

    print("TIMING", json.dumps(short, separators=(",", ":")), file=sys.stderr, flush=True)


def main():
    check_guest()
    mark("entry")
    from chimera_tp.platform import linux_remote_worker as worker
    from chimera_tp.platform import linux_video_stream as encoder

    mark("imports")
    from chimera_tp.platform import linux_pipewire, linux_x264
    copy = linux_pipewire._copy
    session = worker._MutterSession
    read = worker._read_exact_stream
    send = worker._write_framed
    text = encoder.sparse_tiles
    scroll = encoder.scroll_tiles

    seen = set()

    def measure_copy(frame, previous=None):
        start = time.thread_time_ns()
        result = copy(frame, previous)
        used = time.thread_time_ns() - start
        if "pitch" not in seen:
            mark("pitch", frame.stride)
            seen.add("pitch")
        if isinstance(result[2], linux_pipewire.FrameBand):
            mark("band-us", used // 1000)
        else:
            mark("copy-us", used // 1000)
        return result

    class ProfiledSession(session):
        def _open(self, **kwargs):
            mark("open")
            super()._open(**kwargs)
            mark("opened", int(self._native is not None))

        def _open_gstreamer(self):
            mark("gst")
            return super()._open_gstreamer()

        def _pull(self, timeout_ms, previous):
            result = super()._pull(timeout_ms, previous)
            if result is not None:
                mark("sample", int(self._native is not None))
                if "capture" not in seen:
                    seen.add("capture")
                    memory_sample("capture")
            return result

        def click(self, *args, **kwargs):
            mark("dispatch")
            super().click(*args, **kwargs)
            mark("dispatched", self._rd_errors)

        def scroll(self, *args, **kwargs):
            mark("dispatch")
            super().scroll(*args, **kwargs)
            mark("dispatched", self._rd_errors)

        def scroll_pixels(self, *args, **kwargs):
            mark("dispatch")
            super().scroll_pixels(*args, **kwargs)
            mark("dispatched", self._rd_errors)

        def type_text(self, text, **kwargs):
            mark("dispatch")
            super().type_text(text, **kwargs)
            mark("dispatched", self._rd_errors)

        def hotkey(self, keys):
            mark("dispatch")
            super().hotkey(keys)
            mark("dispatched", self._rd_errors)

    class ProfiledEncoder(linux_x264.NativeEncoder):
        def __init__(self, *args, **kwargs):
            mark("codec-open")
            super().__init__(*args, **kwargs)
            mark("codec-ready")
            memory_sample("codec")

        def encode(self, image):
            mark("encode")
            return super().encode(image)

    def read_framed(stream, n):
        data = read(stream, n)
        if data and n > 4 and data[0] in (3, 4, 5, 0x10):
            mark("input")
        return data

    def write_framed(stream, lock, data):
        if data[0] in (0x48, 0x54):
            mark("video" if data[0] == 0x48 else "patch", len(data))
            label = "avc" if data[0] == 0x48 else ("repair" if "avc" in seen else "png")
            if label not in seen:
                seen.add(label)
                memory_sample(label)
        return send(stream, lock, data)

    def text_timed(*args, **kwargs):
        mark("scan-text")
        return text(*args, **kwargs)

    def scroll_timed(*args, **kwargs):
        mark("scan-scroll")
        return scroll(*args, **kwargs)

    linux_pipewire._copy = measure_copy
    worker._MutterSession = ProfiledSession
    worker._read_exact_stream = read_framed
    worker._write_framed = write_framed
    encoder.sparse_tiles = text_timed
    encoder.scroll_tiles = scroll_timed
    linux_x264.NativeEncoder = ProfiledEncoder
    try:
        return worker.main()
    finally:
        memory_sample("exit")


if __name__ == "__main__":
    raise SystemExit(main())
