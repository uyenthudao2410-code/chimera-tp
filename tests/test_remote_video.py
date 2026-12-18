"""Deterministic transport, pixel and encoder checks. No input goes to a desktop."""
from __future__ import annotations

import io
import json
import random
import struct
import subprocess
import sys
import threading
import time

import pytest

from chimera_tp.platform import dxgi_stream, h264_stream, linux_remote_worker as worker, remote_ws
from chimera_tp.platform import linux_video_stream as linux_video
from chimera_tp.platform.remote_tiles import FULL, SHARP, PNG, MORE, CONTINUATION, MAX_PACKET, tile_batches
from chimera_tp.platform.remote_video import FrameWindow, stream_profile, update_video_config, video_size


@pytest.mark.parametrize("size", [
    1, 125, 126, 4092, 4093, 8192, 8193, 16380, 16381, 65535, 65536, 6 * 1024 * 1024,
])
def test_worker_pipe_and_websocket_match_across_short_reads(size):
    from chimera_tp.platform.remote_video import read_worker_bytes, write_worker_message

    assert worker._read_exact_stream is read_worker_bytes
    assert worker._write_framed is write_worker_message
    lock = threading.Lock()

    class Pipe(io.BytesIO):
        flushes = 0
        reads_into = 0

        def write(self, data):
            assert lock.locked()
            return super().write(data[:2551])

        def flush(self):
            assert lock.locked()
            self.flushes += 1
            super().flush()

        def read(self, n=-1):
            return super().read(min(n, 2 if n <= 4 else 109))

        def readinto(self, data):
            self.reads_into += 1
            return super().readinto(data[:1307])

    class Socket(io.BytesIO):
        def send(self, data):
            assert lock.locked()
            return self.write(data[:749])

    payload = (bytes(range(251)) * (size // 251 + 1))[:size]
    pipe = Pipe()
    assert write_worker_message(pipe, lock, payload)
    assert write_worker_message(pipe, lock, b"\x13")
    assert not lock.locked() and pipe.flushes == 2
    assert pipe.getvalue() == struct.pack("!I", size) + payload + b"\0\0\0\1\x13"
    pipe.seek(0)
    wire = remote_ws._worker_wire(pipe)
    if size < 126:
        expected = bytes((0x82, size))
    elif size < 65536:
        expected = b"\x82\x7e" + size.to_bytes(2, "big")
    else:
        expected = b"\x82\x7f" + size.to_bytes(8, "big")
    assert wire == expected + payload
    assert bool(pipe.reads_into) == (size > 8192)
    assert remote_ws._worker_wire(pipe) == b"\x82\x01\x13"
    assert remote_ws._worker_wire(pipe) is None
    sock = Socket()
    assert remote_ws.ws_send_frame(sock, 2, payload, lock)
    assert sock.getvalue() == wire


def test_worker_record_boundary_writes_and_read_only_fallback():
    class Pipe:
        def __init__(self):
            self.parts = []
            self.flushed = 0

        def write(self, data):
            self.parts.append(data)
            return len(data)

        def flush(self):
            self.flushed += 1

    for size in (0, 3, 4092, 4093, 8192, 8193, 16380, 16381, 65536, 6 * 1024 * 1024 + 1):
        payload = b"x" * size
        pipe = Pipe()
        sent = worker._write_framed(pipe, threading.Lock(), payload)
        if size == 0 or size > 6 * 1024 * 1024:
            assert not sent and not pipe.parts and not pipe.flushed
            continue
        assert sent and pipe.flushed == 1
        assert len(pipe.parts) == (1 if size <= 16380 else 2)
        if size > 16380:
            assert pipe.parts[1] is payload
        reader = io.BytesIO(b"".join(pipe.parts))
        pipe.read = reader.read
        wire = remote_ws._worker_wire(pipe)
        assert wire == remote_ws._frame_header(2, size) + payload


@pytest.mark.parametrize("size,actual", [
    (0, 0), (1, 0), (126, 125), (4092, 4091), (4093, 1024),
    (8192, 8191), (8193, 8192), (65536, 65535), (6 * 1024 * 1024 + 1, 1), (0xFFFFFFFF, 0),
])
def test_worker_never_forwards_an_incomplete_or_invalid_message(size, actual):
    stream = io.BytesIO(size.to_bytes(4, "big") + b"x" * actual)
    assert remote_ws._worker_wire(stream) is None
    if size > 6 * 1024 * 1024:
        assert stream.tell() == 4
    assert remote_ws._worker_wire(io.BytesIO(b"\0\1\2")) is None
    assert worker._read_exact_stream(stream, -1) is None
    assert worker._read_exact_stream(stream, 6 * 1024 * 1024 + 1) is None


@pytest.mark.parametrize("bad_count", [0, None, -1, 100000, BrokenPipeError(), ValueError()])
def test_worker_pipe_failure_does_not_flush_or_leave_lock_held(bad_count):
    class Broken:
        calls = 0

        def write(self, data):
            self.calls += 1
            if self.calls == 1:
                return 1
            if isinstance(bad_count, Exception):
                raise bad_count
            return bad_count

        def flush(self):
            pytest.fail("a partial record must not be flushed")

        def read(self, size):
            assert size == 4
            return (8193).to_bytes(4, "big")

        def readinto(self, data):
            return bad_count

    lock = threading.Lock()
    assert not worker._write_framed(Broken(), lock, b"message")
    assert not lock.locked()
    if not isinstance(bad_count, Exception):
        assert remote_ws._worker_wire(Broken()) is None


def test_close_is_the_only_frame_sent_after_stop():
    class Socket(io.BytesIO):
        send = io.BytesIO.write

    sock = Socket()
    lock = threading.Lock()
    stop = threading.Event()
    stop.set()
    assert not remote_ws.ws_send_frame(sock, 2, b"late frame", lock, stop)
    assert remote_ws.ws_send_frame(sock, 8, b"", lock, stop)
    assert sock.getvalue() == b"\x88\0"


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_ack_is_cumulative_bounded_and_wrap_safe():
    window = FrameWindow()
    state = {"ack_seq": 65533, "window": window}

    def ack(n):
        remote_ws._handle_binary_input(struct.pack(">BH", 0x14, n), {}, state, None, threading.Lock())

    for n in range(65534, 65538):
        window.sent(n)
        ack((n + 1) & 65535)
        assert window.in_flight == 1
        ack((n - 1) & 65535)
        assert window.in_flight == 1
        ack(n & 65535)
        assert window.in_flight == 0 and state["ack_seq"] == n & 65535
    window.sent(2)
    window.sent(3)
    with pytest.raises(RuntimeError):
        window.sent(4)
    ack(3)
    assert not window.in_flight
    assert not window.acknowledge(3)
    assert not window.acknowledge(2)


def test_ack_wakes_producer_and_dead_peer_does_not_create_fake_credit():
    clock = Clock()
    window = FrameWindow(clock=clock)
    stop = threading.Event()
    window.sent(1)
    window.sent(2)
    ready = threading.Event()

    def wait():
        if window.wait(stop):
            ready.set()

    producer = threading.Thread(target=wait, daemon=True)
    producer.start()
    try:
        assert not ready.wait(0.075)
        clock.now += 0.35
        assert not ready.wait(0.07)
        window.acknowledge(1)
        assert ready.wait(0.5)
        window.sent(3)
        clock.now += 12.01
        assert not window.wait(stop) and stop.is_set()
        assert window.in_flight == 2
    finally:
        stop.set()
        producer.join(1)


def test_single_unacknowledged_static_frame_cannot_strand_viewer():
    clock = Clock()
    window = FrameWindow(clock=clock)
    stop = threading.Event()
    window.sent(1)
    clock.now = window.STALL_SECONDS + 0.001
    assert not window.wait(stop)
    assert stop.is_set() and window.in_flight == 1


def test_quality_hysteresis_recovery_and_explicit_caps():
    clock = Clock()
    win = FrameWindow(adaptive=True, clock=clock)
    number = 0

    def send(delay, *, sample=True):
        nonlocal number
        number += 1
        win.sent(number, sample=sample)
        clock.now += delay
        assert win.acknowledge(number)

    for _ in range(12):
        send(0.3, sample=False)
    for _ in range(4):
        send(0.12)
    assert win.level == 0
    send(0.02)
    for _ in range(5):
        send(0.13)
    assert win.level == 1
    for _ in range(100):
        send(0.14)
    assert win.level == 3
    for _ in range(90):
        send(0.025)
    assert win.level == 3
    for _ in range(800):
        send(0.025)
    assert win.level == 0
    cfg = dict(max_width=1366, bitrate_kbps=3200, fps=60, chroma444=True)
    base = stream_profile(cfg, weak_cpu=True)
    assert base.fps == 30 and base.width == 1366
    slow = stream_profile(cfg, 3)
    assert slow.width == 1280 and slow.bitrate_kbps == 800 and slow.fps == 24
    assert stream_profile(dict(cfg, fps=5), 3).fps == 5
    for request in (12000, 16000, 24000):
        assert stream_profile(dict(cfg, bitrate_kbps=request), 3).bitrate_kbps == 2200
    assert stream_profile(cfg, 1).width <= base.width
    assert video_size(3840, 1080, 640) == (640, 180)
    assert video_size(1080, 1920, 720) == (720, 1280)


def test_repeated_slow_large_updates_skip_two_costly_restarts():
    clock = Clock()
    window = FrameWindow(adaptive=True, clock=clock)
    for seq, size in enumerate([20_000, 18_000, 29_000, 300]):
        window.sent(seq, size=size)
        clock.now += 0.2
        window.acknowledge(seq)
    assert window.level == 0
    window.sent(4, size=640)
    clock.now += 0.03
    window.acknowledge(4)
    for seq in range(5, 9):
        window.sent(seq, size=30_000)
        clock.now += 0.18
        window.acknowledge(seq)
    assert window.level == 3
    for seq in range(10, 250):
        window.sent(seq, size=2000)
        clock.now += 0.03
        window.acknowledge(seq)
    assert window.level == 2


def test_high_pressure_does_not_require_every_frame_to_be_large():
    clock = Clock()
    window = FrameWindow(adaptive=True, clock=clock)
    for seq, size in enumerate((32000, 9200, 49000, 21200, 8700)):
        window.sent(seq, size=size)
        clock.now += 0.18
        window.acknowledge(seq)
    assert window.level == 3


def test_configuration_is_atomic_and_rejects_malformed_values():
    cfg = {"quality": 88}
    for obj in [None, [], "bad", {"quality": 50, "fps": None}, {"quality": [], "fps": 33}]:
        assert not update_video_config(cfg, obj)
        assert cfg == {"quality": 88}
    obj = dict(fps=120, max_width=-10, bitrate_kbps=99999, chroma444=True, force_full=True)
    remote_ws._handle_binary_input(b"\x11" + json.dumps(obj).encode(), cfg, {}, None, threading.Lock())
    assert cfg == dict(quality=88, fps=60, max_width=480, bitrate_kbps=24000, chroma444=True, force_full=True)


@pytest.mark.parametrize("width,height", [(1366, 768), (1920, 1080), (225, 1301), (81, 45)])
def test_one_pixel_change_cannot_disappear_even_on_odd_scanlines(width, height):
    previous = bytes(width * height * 4)
    rng = random.Random(41)
    samples = [(0, 1), (width - 1, height - 1), (1, height // 2)]
    samples.extend((rng.randrange(width), rng.randrange(height)) for _ in range(9))
    for x, y in samples:
        current = bytearray(previous)
        current[4 * (y * width + x) + 1] = 255
        rects = worker._diff_dirty_rects(bytes(current), previous, width, height)
        assert any(rx <= x < rx + w and ry <= y < ry + h for rx, ry, w, h in rects)
        assert all(rx + w <= width and ry + h <= height for rx, ry, w, h in rects)


def test_split_png_reconstructs_exact_pixels_and_fits_worker_pipe():
    image = pytest.importorskip("PIL.Image")
    w, h = 2136, 1080
    raw = random.Random(123).randbytes(w * h * 3)
    assert len(raw) > MAX_PACKET
    src = image.frombytes("RGB", (w, h), raw)
    dst = image.new("RGB", (w, h))
    batches = list(tile_batches(src, [(0, 0, w, h)], flags=FULL | SHARP | PNG))
    assert len(batches) > 1
    for n, (flags, tiles) in enumerate(batches):
        assert bool(flags & FULL) == (n == 0)
        assert bool(flags & MORE) == (n < len(batches) - 1)
        assert bool(flags & CONTINUATION) == (n > 0)
        meta = dict(
            seq=n, flags=flags, full_w=w, full_h=h, mon_left=-20, mon_top=10,
            mon_w=w, mon_h=h, cur_x=7, cur_y=31, mon_count=2, tiles=tiles,
        )
        pkt = worker._encode_tile_packet(**meta)
        assert pkt == dxgi_stream.encode_tile_packet(**meta)
        assert len(pkt) <= MAX_PACKET and flags & PNG
        for x, y, _, _, payload in tiles:
            with image.open(io.BytesIO(payload)) as tile:
                dst.paste(tile, (x, y))
    assert dst.tobytes() == raw


@pytest.mark.parametrize("chroma", [True, False])
def test_real_encoder_one_access_unit_per_input_including_first(chroma):
    ffmpeg = h264_stream.find_ffmpeg_exe()
    if not ffmpeg:
        pytest.skip("needs FFmpeg with libx264")
    width, height = 640, 360
    cmd = worker._build_h264_ffmpeg_cmd(ffmpeg, width, height, width, height, 3200, 30, chroma444=chroma)
    encoder = linux_video.RawVideoEncoder(cmd)
    levels = [16, 60, 129, 211, 80, 31, 227]
    stream = []
    try:
        for level in levels:
            unit, key = encoder.encode(bytes([level, level, level, 0]) * (width * height))
            assert key or stream
            stream.append(unit)
    finally:
        encoder.close()
    assert encoder._proc.poll() is not None and not encoder._reader.is_alive()
    output = subprocess.run(
        [ffmpeg, "-loglevel", "error", "-f", "h264", "-i", "pipe:0",
         "-vf", "format=rgb24", "-f", "rawvideo", "pipe:1"],
        input=b"".join(stream), capture_output=True, check=True, timeout=8,
    ).stdout
    # Sample native RGB pixels. Reducing the entire picture to 4x4 with
    # swscale adds rounding that is independent of the encoded picture.
    stride = width * height * 3
    assert len(output) == stride * len(levels)
    decoded = output[(height // 2 * width + width // 2) * 3::stride]
    assert len(decoded) == len(levels)
    assert max(abs(a - b) for a, b in zip(decoded, levels)) <= 4


def test_stream_uses_latest_image_and_reconfigures_on_resize_even_when_idle(monkeypatch):
    stop = threading.Event()
    pli = threading.Event()
    window = FrameWindow()
    records, closed, output = [], [], []
    cfg = dict(max_width=1920, bitrate_kbps=12000, fps=60, chroma444=True, adaptive=True)
    a = bytes(800 * 450 * 4)
    b = b"\xff" * (800 * 450 * 4)
    changed = [None, (800, 450, a), (800, 450, a), (800, 450, b), None, (640, 360, bytes(640 * 360 * 4))]

    class Capture:
        mon_left, mon_top, cur_x, cur_y, mon_count = 0, -1, 60, 16, 2

        def pull_frame(self, timeout_ms):
            if not timeout_ms:
                return None
            if not changed:
                stop.set()
                return None
            return changed.pop(0)

    class Encoder:
        def __init__(self, command):
            records.append(command)
            self.first = True

        def encode(self, raw):
            key, self.first = self.first, False
            return bytes([raw[0]]), key

        def close(self):
            closed.append(True)

    def emit(packet):
        output.append(packet)
        seq = int.from_bytes(packet[2:4], "big")
        assert window.acknowledge(seq)
        if seq == 2:
            update_video_config(cfg, {"max_width": 640, "fps": 24, "bitrate_kbps": 2400})
        return True

    monkeypatch.setattr(linux_video, "RawVideoEncoder", Encoder)
    seq = linux_video.stream_h264(
        Capture(), stop, window, cfg, pli, [None], emit, "ffmpeg", worker._build_h264_ffmpeg_cmd,
    )
    assert len(records) == len(closed) == 3
    assert seq == 4 and [p[-1] for p in output] == [0, 255, 255, 0]
    assert [p[1] & 1 for p in output] == [1, 0, 1, 1]
    assert all(p[1] & 0x10 for p in output)
    assert struct.unpack_from(">HH", output[2], 8) == (640, 360)
    assert struct.unpack_from(">HH", output[3], 16) == (640, 360)
    assert "vbv-maxrate=2400:" in " ".join(records[1])
    assert records[1][records[1].index("-r") + 1] == "24"


def test_independent_motion_backs_off_search_without_missing_a_text_edit(monkeypatch):
    w, h = 320, 180
    stop, pli = threading.Event(), threading.Event()
    window = FrameWindow(adaptive=False)
    cfg = dict(max_width=640, fps=60, bitrate_kbps=2400, chroma444=True, copyrect=True)
    buffers = [bytes([i, 57, 29, 0]) * (w * h) for i in range(7)]
    buffers.append(buffers[-1][:-4] + b"\x77\x20\x80\x00")
    probes, packets = [], []

    class Capture:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1

        def pull_frame(self, timeout_ms):
            if timeout_ms == 0:
                return None
            if not buffers:
                stop.set()
                return None
            return w, h, buffers.pop(0)

    class Encoder:
        def __init__(self, command):
            pass

        def encode(self, raw):
            return b"frame", raw[0] == 0

        def close(self):
            pass

    def send(packet):
        packets.append(packet)
        return window.acknowledge(int.from_bytes(packet[2:4], "big"))

    def probe(*args, **kwargs):
        probes.append(len(packets))

    monkeypatch.setattr(linux_video, "RawVideoEncoder", Encoder)
    monkeypatch.setattr(linux_video, "scroll_tiles", probe)
    linux_video.stream_h264(Capture(), stop, window, cfg, pli, [None], send, "ffmpeg", worker._build_h264_ffmpeg_cmd)
    assert probes == [1, 2, 3]
    assert len(packets) == 8 and packets[-1][:2] == b"\x54\x46"
    assert all(p[0] == 0x48 for p in packets[:-1])


def test_stalled_child_that_never_reads_stdin_cannot_block_capture():
    encoder = linux_video.RawVideoEncoder([sys.executable, "-c", "import time; time.sleep(6)"])
    try:
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            encoder.encode(bytes(2 * 1024 * 1024), timeout=0.16)
        assert time.monotonic() - start < 2
        with pytest.raises(BrokenPipeError):
            encoder.encode(b"next")
    finally:
        encoder.close()
    assert encoder._proc.poll() is not None
    assert not encoder._writer.is_alive() and not encoder._reader.is_alive()


def test_switching_from_video_to_patch_waits_for_committed_surface():
    stop, finished = threading.Event(), threading.Event()
    window = FrameWindow()
    window.sent(7)
    assert window.wait(stop)

    def drain():
        if window.wait(stop, drain=True):
            finished.set()

    t = threading.Thread(target=drain)
    t.start()
    try:
        assert not finished.wait(0.07)
        assert not window.acknowledge(6)
        assert window.acknowledge(7)
        assert finished.wait(1)
    finally:
        stop.set()
        t.join(timeout=1)
    assert not t.is_alive()


def test_native_idle_releases_codec_and_next_motion_starts_with_idr(monkeypatch):
    from types import SimpleNamespace
    from chimera_tp.platform import linux_x264

    clock = Clock()
    stop, pli = threading.Event(), threading.Event()
    window = FrameWindow(clock=clock)
    cfg = dict(max_width=640, fps=30, bitrate_kbps=8000, chroma444=True,
               desktop=True, adaptive=True, copyrect=True)
    frames = [bytes([i, 7, 21, 0]) * (320 * 180) if i else None for i in (1, 2, 0, 3, 4)]
    life, packets = [], []

    class Capture:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1

        def pull_frame(self, timeout_ms):
            if not timeout_ms:
                return None
            if not frames:
                stop.set()
                return None
            data = frames.pop(0)
            clock.now += 0.51 if data is None else 0.04
            return None if data is None else (320, 180, data)

    class Encoder:
        def __init__(self, *args, **kwargs):
            self.first = True
            life.append("open")

        def encode(self, raw):
            key, self.first = self.first, False
            return bytes([raw[0]]), key

        def close(self):
            life.append("close")

    def png(raw, w, h, kbps, **kwargs):
        if raw[0] != 2 or kwargs.get("scene"):
            return None
        life.append("repaint")
        return [(0, 0, w, h, b"png")]

    def send(packet):
        packets.append(packet)
        return window.acknowledge(int.from_bytes(packet[2:4], "big"))

    monkeypatch.setattr(linux_video, "time", SimpleNamespace(perf_counter=clock))
    monkeypatch.setattr(linux_x264, "NativeEncoder", Encoder)
    monkeypatch.setattr(linux_video, "desktop_png", png)
    linux_video.stream_h264(Capture(), stop, window, cfg, pli, [None], send, None, worker._build_h264_ffmpeg_cmd)
    assert life == ["open", "close", "repaint", "open", "close"]
    assert [p[0] for p in packets] == [0x48, 0x48, 0x54, 0x48, 0x48]
    assert [p[1] & 1 for p in packets] == [1, 0, 1, 1, 0]
    assert [int.from_bytes(p[2:4], "big") for p in packets] == [1, 2, 3, 4, 5]


def test_idle_desktop_profile_switch_reuses_capture_without_disabling_native(monkeypatch):
    import random
    from chimera_tp.platform import linux_x264

    width, height = 640, 360
    initial = bytes(width * height * 4)
    stop, pli = threading.Event(), threading.Event()
    window = FrameWindow(adaptive=True)
    cfg = dict(max_width=1920, bitrate_kbps=12000, fps=60, chroma444=True, adaptive=True,
               copyrect=True, desktop=True, _video_epoch=0)
    events = []
    attempts = 0

    class Capture:
        mon_left, mon_top, cur_x, cur_y, mon_count = 0, 0, 0, 0, 1

        def pull_frame(self, timeout_ms):
            nonlocal attempts
            if not timeout_ms:
                return None
            attempts += 1
            if attempts > 12:
                stop.set()
            if attempts == 1:
                return width, height, initial
            if len(events) == 4:
                return width, height, random.Random(14).randbytes(len(initial))
            return None

    class TestEncoder:
        def __init__(self, command):
            self.name = b"scaled"

        def encode(self, raw):
            return self.name, True

        def close(self):
            pass

    class Native(TestEncoder):
        def __init__(self, *args, **kwargs):
            self.name = b"native"

    def emit(packet):
        seq = int.from_bytes(packet[2:4], "big")
        events.append(packet)
        assert seq == len(events) and window.acknowledge(seq)
        if seq == 1:
            update_video_config(cfg, dict(max_width=480, chroma444=False,
                                          bitrate_kbps=3200, force_full=True))
        if seq == 2:
            update_video_config(cfg, dict(max_width=1920, chroma444=True,
                                          bitrate_kbps=12000, force_full=True))
        if seq == 3:
            update_video_config(cfg, dict(force_full=True))
        if seq == 5:
            stop.set()
        return True

    monkeypatch.setattr(linux_video, "RawVideoEncoder", TestEncoder)
    monkeypatch.setattr(linux_x264, "NativeEncoder", Native)
    probes = []

    def resolve():
        probes.append(len(events))
        return "ffmpeg"

    seq = linux_video.stream_h264(
        Capture(), stop, window, cfg, pli, [None], emit, resolve, worker._build_h264_ffmpeg_cmd,
    )
    assert probes == [1]
    assert seq == len(events) == 5
    assert [packet[0] for packet in events] == [0x54, 0x48, 0x54, 0x54, 0x48]
    assert all(events[i][1] == 0xc7 for i in (0, 2, 3))
    assert events[1].endswith(b"scaled") and events[4].endswith(b"native")
    assert struct.unpack_from(">HH", events[1], 8) == (480, 270)
    assert cfg["_video_epoch"] == 3 and not pli.is_set()


@pytest.mark.parametrize(("platform", "outcome", "expected"), [
    ("nt", "idle", .25),
    ("nt", "complete", 1.0),
    ("posix", "complete", .25),
    ("nt", "second_timeout", .25),
    ("nt", "second_eof", .25),
])
def test_raw_encoder_shutdown_grace_requires_a_completed_windows_frame(monkeypatch, platform, outcome, expected):
    from types import SimpleNamespace
    from unittest.mock import Mock, call

    # Drive the real queues without a scheduler or wall-clock race. Model
    # a child that ignores EOF and terminate so all deadlines are observable.
    proc = Mock()
    proc.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 0) for _ in range(2)] + [0]
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(linux_video, "os", SimpleNamespace(name=platform))
    monkeypatch.setattr(linux_video, "threading", SimpleNamespace(Event=threading.Event, Thread=Mock()))
    encoder = linux_video.RawVideoEncoder(["ffmpeg"])
    if outcome != "idle":
        encoder._output.put_nowait((b"encoded", True))
        assert encoder.encode(b"first") == (b"encoded", True)
        assert encoder._input.get_nowait() == b"first"
    if outcome == "second_timeout":
        with pytest.raises(TimeoutError):
            encoder.encode(b"second", timeout=0)
    if outcome == "second_eof":
        encoder._output.put_nowait(None)
        with pytest.raises(BrokenPipeError):
            encoder.encode(b"second", timeout=0)
    encoder.close()
    assert proc.wait.call_args_list == [call(timeout=expected), call(timeout=.25), call(timeout=1)]
    proc.terminate.assert_called_once_with()
    proc.kill.assert_called_once_with()


@pytest.mark.parametrize("chroma", [False, True])
def test_normal_profile_change_ends_own_ffmpeg_by_eof(chroma):
    ffmpeg = h264_stream.find_ffmpeg_exe()
    if not ffmpeg:
        pytest.skip("FFmpeg required")
    encoder = linux_video.RawVideoEncoder(
        worker._build_h264_ffmpeg_cmd(ffmpeg, 640, 360, 480, 270, 3200, 30, chroma444=chroma),
    )
    try:
        unit, key = encoder.encode(bytes(640 * 360 * 4))
        assert key and unit
    finally:
        encoder.close()
    assert encoder._proc.returncode == 0
    assert encoder._proc.stdin.closed and encoder._proc.stdout.closed
    assert not encoder._reader.is_alive() and not encoder._writer.is_alive()
    encoder.close()


@pytest.mark.parametrize("acquisition_ms", [0, .85, 2.2])
def test_pacing_copies_only_the_latest_sample_at_each_credit(monkeypatch, acquisition_ms):
    """A latest-only producer should never be copied just before a scheduled wait."""
    from types import SimpleNamespace

    clock = Clock()
    stop, pli = threading.Event(), threading.Event()
    window = FrameWindow(clock=clock)
    cfg = dict(max_width=1920, bitrate_kbps=6000, fps=30, chroma444=False)
    pulled, encoded = [], []

    def advance(delta):
        assert delta >= 0
        clock.now += delta
        return stop.is_set()

    class Capture:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1

        def pull_frame(self, timeout_ms):
            # Model a 60 Hz producer whose only retained buffer is the latest.
            if len(encoded) >= 61:
                stop.set()
                return None
            i = int(clock.now * 60 + 1e-6)
            if pulled and pulled[-1] == i:
                target = (i + 1) / 60
                if target - clock.now > timeout_ms / 1000:
                    advance(timeout_ms / 1000)
                    return None
                advance(target - clock.now)
                i += 1
            pulled.append(i)
            # The 4 MiB image becomes owned only after the copy. Re-adding
            # that cost to every period loses real frames at both 30 and 60 Hz.
            advance(acquisition_ms / 1000)
            return 64, 48, bytes([i]) * (64 * 48 * 4)

    class Encoder:
        def __init__(self, command):
            pass

        def encode(self, raw):
            encoded.append(raw[0])
            advance(0.005)
            return raw[:1], len(encoded) == 1

        def close(self):
            pass

    def emit(packet):
        return window.acknowledge(int.from_bytes(packet[2:4], "big"))

    clock.now = 0
    monkeypatch.setattr(stop, "wait", advance)
    monkeypatch.setattr(linux_video, "time", SimpleNamespace(perf_counter=clock))
    monkeypatch.setattr(linux_video, "RawVideoEncoder", Encoder)
    seq = linux_video.stream_h264(
        Capture(), stop, window, cfg, pli, [None], emit, "ffmpeg", worker._build_h264_ffmpeg_cmd,
    )
    assert seq == 61
    assert encoded == list(range(0, 121, 2))
    assert pulled == encoded


@pytest.mark.parametrize("fps", [5, 15, 24, 30, 60])
def test_pacer_corrects_only_small_capture_slips_and_never_bursts(fps):
    from chimera_tp.platform.remote_video import CapturePacer

    tick = CapturePacer()
    period = 1 / fps
    assert tick.delay(0, fps) == 0
    tick.commit(0)
    now = 0
    for i in range(1, 201):
        wait = tick.delay(now, fps)
        assert 0 < wait <= period + 1e-12
        now += wait + (i % 3) * .0006
        assert i * period - 1e-10 <= now <= i * period + .00121
        tick.commit(now)

    # A slow ACK, producer pause or real frame gap must reset the cadence.
    now += .5
    assert tick.delay(now, fps) == 0
    tick.commit(now)
    assert tick.delay(now, fps) == pytest.approx(period)
    tick.commit(now + period + .012)
    assert tick.delay(now + period + .012, fps) == pytest.approx(period)
    # The last target cannot be carried through an unscheduled refresh.
    now += period + .0123
    tick.commit(now)
    assert tick.delay(now, 12) == pytest.approx(1 / 12)


def test_uncompensated_pacing_remains_available(monkeypatch):
    from chimera_tp.platform.remote_video import CapturePacer

    monkeypatch.setenv("CHIMERA_CAPTURE_PACING", "0")
    pacer = CapturePacer()
    pacer.commit(0)
    assert pacer.delay(0, 30) == pytest.approx(1 / 30)
    now = 1 / 30 + .001
    pacer.commit(now)
    assert pacer.delay(now, 30) == pytest.approx(1 / 30)
