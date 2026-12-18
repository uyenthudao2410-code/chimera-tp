"""Windows video worker protocol tests with no desktop or keyboard access."""
from __future__ import annotations

import io
import json
import struct
import threading
from types import SimpleNamespace

import pytest

from chimera_tp.platform import remote_ws
from chimera_tp.platform import windows_video_worker as video
from chimera_tp.platform.remote_video import FrameWindow


class PartialStream(io.BytesIO):
    def read(self, n):
        return super().read(min(3, n))

    def write(self, data):
        return super().write(data[:3])


def make_capture(data=b""):
    instance = video.CaptureProcess.__new__(video.CaptureProcess)
    instance.proc = SimpleNamespace(stdin=PartialStream(), stdout=PartialStream(data))
    return instance


def test_only_video_control_crosses_worker_boundary():
    capture = make_capture()
    cfg = {"fps": 30}
    window = FrameWindow()
    ack = {"window": window}
    window.sent(65535)
    video.handle_control(b"\x14\x00\x00", cfg, ack)
    assert "ack_seq" not in ack and window.in_flight == 1
    for payload in (
        b"\x14\xff\xff", b"\x15", b"\x11" + json.dumps({"fps": 500, "quality": 80}).encode(),
    ):
        remote_ws._handle_binary_input(payload, cfg, {"capture": capture}, None, threading.Lock())
    for tag in (0x01, 0x02, 0x04, 0x10, 0x12, 0x16, 0x17):
        capture.control(bytes([tag]) + b"not a video control")
    capture.control(b"\x11" + bytes(video.MAX_CONTROL))
    assert cfg == {"fps": 30}
    pipe = capture.proc.stdin
    pipe.seek(0)
    for _ in range(3):
        size = int.from_bytes(video._read(pipe, 2), "big")
        video.handle_control(video._read(pipe, size), cfg, ack)
    assert not pipe.read(1)
    assert ack["ack_seq"] == 65535 and window.in_flight == 0
    assert cfg == {"fps": 60, "quality": 80, "force_full": True}


@pytest.mark.parametrize("tag", [0x43, 0x48, 0x54])
def test_framing_accepts_fragmented_reads_and_stops_at_broken_packet(tag):
    packet = bytes([tag]) + bytes(range(255))
    wire = struct.pack("!I", len(packet)) + packet
    for broken in (wire[:3], wire[:-1], bytes(4), struct.pack("!I", video.MAX_PACKET + 1), b"\0\0\0\1\x17"):
        capture = make_capture(wire + broken)
        delivered = []
        stopped = threading.Event()
        sock = SimpleNamespace(sendall=delivered.append)
        remote_ws._bridge_worker_output(
            capture.output, sock, threading.Lock(), stopped, video.VIDEO_TAGS,
        )
        assert delivered == [remote_ws._frame_header(2, len(packet)) + packet]
        assert stopped.is_set()


@pytest.mark.parametrize(("setting", "isolated"), [(None, True), ("1", True), ("", True), ("0", False)])
def test_only_host_can_enable_direct_capture(monkeypatch, setting, isolated):
    monkeypatch.delenv("CHIMERA_WS_CAPTURE_WORKER", raising=False)
    if setting is not None:
        monkeypatch.setenv("CHIMERA_WS_CAPTURE_WORKER", setting)
    assert video.isolate_capture() is isolated


@pytest.mark.parametrize("size", [1, 125, 126, 8192, 8193, 65535, 65536, video.MAX_PACKET])
def test_large_worker_image_checks_tag_and_has_one_websocket_buffer(size):
    def read(tag):
        record = struct.pack("!IB", size, tag) + bytes(size - 1)
        return remote_ws._worker_wire(io.BytesIO(record), allowed_tags=video.VIDEO_TAGS)

    assert read(0x17) is None
    image = read(0x54)
    assert isinstance(image, bytearray if size > 8192 else bytes)
    header = remote_ws._frame_header(2, size)
    assert image[:len(header)] == header
    assert image[len(header)] == 0x54
    assert len(image) == size + len(header)


def test_worker_never_sends_a_truncated_large_image_or_data_after_an_invalid_record():
    prefix = struct.pack("!I", 32768)
    record = prefix + b"\x48" + bytes(32767)
    invalid = prefix + b"\x17" + bytes(32767)
    for payload in (record[:-1], invalid + record):
        stopped = threading.Event()
        delivered = []
        remote_ws._bridge_worker_output(
            io.BytesIO(payload), SimpleNamespace(sendall=delivered.append), threading.Lock(),
            stopped, video.VIDEO_TAGS,
        )
        assert not delivered and stopped.is_set()


def test_avc_hint_needs_an_explicit_desktop_client(monkeypatch):
    monkeypatch.delenv("CHIMERA_AVC_INIT", raising=False)
    query = {k: ["1"] for k in ("avcinit", "desktop", "chroma444", "adaptive", "copyrect", "switch")}
    query["codec"] = ["h264"]
    assert remote_ws._wants_avc_config(query)
    for name in query:
        assert not remote_ws._wants_avc_config({k: v for k, v in query.items() if k != name})
        for val in (["0"], ["1", "0"], ["tile"]):
            assert not remote_ws._wants_avc_config({**query, name: val})
    monkeypatch.setenv("CHIMERA_AVC_INIT", "0")
    assert not remote_ws._wants_avc_config(query)


@pytest.mark.parametrize("delimiter", [b"\0\0\1", b"\0\0\0\1"])
def test_avc_hint_requires_bounded_parameter_sets_and_preserves_every_frame(delimiter):
    from chimera_tp.platform.remote_video import avc_decoder_config

    head = struct.pack(">BBHIHH", 0x48, 0x11, 65535, 147, 1366, 768) + bytes(13)
    sps = bytes.fromhex("67 f4 00 1f 91 02")
    pps = bytes.fromhex("68 ce 01")
    idr = b"\x65" + bytes(15000)
    picture = head + delimiter + delimiter.join((b"\x09\xf0", sps, pps, idr))
    hint = struct.pack(">BBHHHH", 0x58, 1, 1366, 768, len(sps), len(pps)) + sps + pps
    assert avc_decoder_config(picture) == hint
    for damaged in (
        picture[:24], picture[:45], picture[:8] + bytes(4) + picture[12:],
        picture[:1] + b"\x10" + picture[2:], picture.replace(sps, b"\x67\x64\0\x2a\x02"),
        picture.replace(sps, b"\x67\xf4"), picture.replace(pps, b"\x17\x03"),
        picture.replace(pps, bytes([0x68]) * 257), picture.replace(sps, sps + b"y" * 513),
        picture.replace(pps, sps), picture.replace(sps, pps), picture.replace(idr, b""),
        head + delimiter + b"\x06" * 2048 + picture[25:],
    ):
        assert avc_decoder_config(damaged) is None

    def frame(packet):
        return remote_ws._frame_header(2, len(packet)) + packet

    patch = b"\x54" + bytes(35)
    incoming = b"".join(struct.pack("!I", len(p)) + p for p in (patch, picture, picture))
    for early in (False, True):
        delivered = []
        stopped = threading.Event()
        remote_ws._bridge_worker_output(
            io.BytesIO(incoming), SimpleNamespace(sendall=delivered.append), threading.Lock(),
            stopped, video.VIDEO_TAGS, early_avc=early,
        )
        expected = [patch, hint, picture, picture] if early else [patch, picture, picture]
        assert delivered == [frame(p) for p in expected] and stopped.is_set()


def test_unavailable_encoder_switches_to_fresh_tiles_without_losing_sequence(monkeypatch):
    from chimera_tp.platform import h264_stream, dxgi_stream

    window = FrameWindow()
    stopped = threading.Event()
    ack = {"window": window}
    cfg = {}

    def h264(cfg, stop, ack):
        window.sent(8)
        ack["wire_seq"] = 8
        yield b"video"
        raise BrokenPipeError("ffmpeg exited")

    def tiles(cfg, stop, ack):
        assert not window.in_flight
        assert cfg["force_full"] and ack["wire_seq"] == 8
        yield b"full tile"

    monkeypatch.setattr(h264_stream, "stream_windows_h264", h264)
    monkeypatch.setattr(dxgi_stream, "stream_phantom_frames", tiles)
    received = video.frames("h264", cfg, stopped, ack)
    assert next(received) == b"video"
    video.handle_control(b"\x14\0\x08", cfg, ack)
    assert list(received) == [b"full tile"]
    assert not stopped.is_set()


def test_control_errors_do_not_mutate_video_state():
    cfg = {"max_width": 1280}
    for bad in (b"", b"\x11{", b"\x11\xf0", b"\x11[]", b"\x11" + bytes(5000), b"\x14", b"\x02abc"):
        video.handle_control(bad, cfg, {})
    assert cfg == {"max_width": 1280}


def test_real_capture_orders_encoders_without_opening_a_second_gpu_session(monkeypatch):
    from chimera_tp.platform import h264_stream as hs

    probed = []

    def probe(exe):
        probed.append(exe)
        return "h264_mf"

    path = SimpleNamespace(isfile=lambda p: p.endswith(".dll"), join=lambda *parts: "/".join(parts))
    env = {"SystemRoot": "windows"}
    monkeypatch.setattr(hs, "os", SimpleNamespace(name="nt", path=path, environ=env))
    monkeypatch.setattr(hs, "pick_best_windows_encoder", probe)
    assert hs._capture_encoders("test", False, False) == ("h264_nvenc", "h264_mf", "libx264")
    assert hs._capture_encoders("test", True, False) == ("h264_nvenc", "libx264")
    assert not probed

    env.clear()
    assert hs._capture_encoders("test", False, False) == ("h264_mf", "libx264")
    assert hs._capture_encoders("test", True, False) == ("libx264",)
    env["SystemRoot"] = "windows"
    assert hs._capture_encoders("test", False, True) == ("h264_mf",)
    env["CHIMERA_WIN_FAST_OPEN"] = "0"
    assert hs._capture_encoders("test", False, False) == ("h264_mf",)
    assert probed == ["test"] * 4


@pytest.mark.parametrize("mode,expected", [
    ("refused", ["h264_nvenc", "h264_mf", "libx264"]),
    ("stall", ["h264_nvenc", "h264_mf"]),
    ("reconfigure", ["h264_nvenc", "h264_nvenc"]),
    ("accepted", ["h264_nvenc"]),
])
def test_first_decodable_idr_gets_the_only_credit_during_encoder_selection(monkeypatch, mode, expected):
    import time

    from chimera_tp.platform import h264_stream as hs, remote_control as rc, win_secure_desktop

    stop = threading.Event()
    window = FrameWindow(adaptive=True)
    cfg = dict(monitor=1, fps=30, max_width=480, bitrate_kbps=4000,
               copyrect=True, adaptive=True, chroma444=False, cursor=False)
    ack = {"window": window, "isolated": True, "wire_seq": 65535}
    processes = []
    now = [0.0]

    class FakeProcess:
        def __init__(self, cmd, **kwargs):
            self.encoder = cmd[cmd.index("-c:v") + 1]
            self.stdout = io.BytesIO()
            self.ended = threading.Event()
            self.joined = False
            processes.append(self)
            assert len(processes) <= len(expected)
            assert not window.in_flight

        def terminate(self):
            self.ended.set()

        def poll(self):
            return 0 if self.ended.is_set() else None

        def wait(self, timeout):
            assert self.ended.wait(timeout)
            self.joined = True

    def read_units(stream, stopped):
        current = processes[-1]
        assert current.stdout is stream and not stopped.is_set()
        yield b"discarded P-frame", False
        if len(processes) < len(expected):
            if mode == "refused":
                current.ended.set()
            else:
                if mode == "stall":
                    now[0] += 5
                else:
                    cfg["fps"] = 24
                assert current.ended.wait(timeout=1.5)
            return
        yield b"first IDR", True

    monkeypatch.setattr(hs, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(hs, "time", SimpleNamespace(monotonic=lambda: now[0], perf_counter=time.perf_counter))
    monkeypatch.setattr(hs, "subprocess", SimpleNamespace(Popen=FakeProcess, PIPE=-1, DEVNULL=-3))
    monkeypatch.setattr(hs, "find_ffmpeg_exe", lambda: "fake-ffmpeg")
    monkeypatch.setattr(hs, "_capture_encoders", lambda *args: ("h264_nvenc", "h264_mf", "libx264"))
    monkeypatch.setattr(hs, "iter_flv_h264_access_units", read_units)
    monkeypatch.setattr(win_secure_desktop, "should_use_secure_helper", lambda op: False)
    monkeypatch.setattr(rc, "_resolve_monitor_rect", lambda m: (0, 0, 960, 540, 1), raising=False)
    monkeypatch.setattr(rc, "_win_get_cursor_pos", lambda: (42, 91), raising=False)
    monkeypatch.setattr(rc, "get_cursor_shape_flags", lambda: 0, raising=False)
    stream = hs.stream_windows_h264(cfg, stop, ack)
    try:
        image = next(stream)
        assert image[0] == 0x48 and image[1] & 1 and image.endswith(b"first IDR")
        assert image[2:4] == b"\0\0" and ack["wire_seq"] == 0
        assert window.in_flight == 1
        video.handle_control(b"\x14\0\0", cfg, ack)
        assert not window.in_flight
    finally:
        stop.set()
        stream.close()
    assert [proc.encoder for proc in processes] == expected
    assert all(proc.joined and proc.stdout.closed for proc in processes)


def test_idle_nvenc_hybrid_is_canceled_on_next_frame_and_wrapping_seq(monkeypatch):
    import ctypes

    from chimera_tp.platform import dxgi_stream as ds, h264_stream as hs, remote_control as rc
    from chimera_tp.platform import win_secure_desktop as secure
    from chimera_tp.platform.remote_tiles import FULL, MORE, PNG
    from chimera_tp.platform.remote_scroll import HYBRID

    pytest.importorskip("PIL.Image")
    stop = threading.Event()
    window = FrameWindow(adaptive=True)
    cfg = dict(monitor=1, fps=30, max_width=640, bitrate_kbps=4000,
               copyrect=True, adaptive=True, chroma444=True, cursor=False)
    ack = {"window": window, "isolated": True, "wire_seq": 65534}
    closed = []

    class Clock:
        now = 0.0

        def monotonic(self):
            self.now += 0.13
            return self.now

    class Native:
        i = 0

        def chimera_nvenc_open(self, *args):
            return object()

        def chimera_nvenc_grab_encode(self, handle, timeout, buf, size, info):
            self.i += 1
            assert self.i < 20
            if self.i not in (1, 7):
                return 0
            meta = ctypes.cast(info, ctypes.POINTER(hs._NvencFrameInfoC)).contents
            meta.flags = 16 | (self.i == 1)
            meta.mon_left = -640
            meta.mon_w, meta.mon_h = 640, 360
            buf[0] = self.i
            return 1

        def chimera_nvenc_close(self, handle):
            closed.append("native")

    class Capture:
        def __init__(self, left, top, *size):
            assert (left, top, size) == (-640, 0, (640, 360, 640, 360))

        def grab(self):
            return b"\x05\x19\x8a\x00" * (640 * 360)

        def close(self):
            closed.append("gdi")

    native = Native()
    monkeypatch.setattr(hs, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(hs, "time", Clock())
    monkeypatch.setattr(hs, "_load_native_nvenc_dll", lambda: native)
    monkeypatch.setattr(ds, "_GdiDibCapturer", Capture)
    monkeypatch.setattr(secure, "should_use_secure_helper", lambda operation: False)
    monkeypatch.setattr(rc, "_resolve_monitor_rect", lambda m: (-640, 0, 640, 360, 2), raising=False)
    monkeypatch.setattr(rc, "_win_get_cursor_pos", lambda: (-42, 91), raising=False)
    monkeypatch.setattr(rc, "get_cursor_shape_flags", lambda: 0, raising=False)
    stream = hs.stream_windows_h264(cfg, stop, ack)
    images = []
    try:
        for packet in stream:
            images.append(packet)
            seq = int.from_bytes(packet[2:4], "big")
            assert seq == (65534 + len(images)) & 0xFFFF
            assert window.acknowledge(seq)
            if packet[0] == 0x48 and len(images) > 1:
                break
    finally:
        stop.set()
        stream.close()
    assert images[0][0] == images[-1][0] == 0x48
    assert images[1][1] & FULL
    assert all(p[0] == 0x54 and p[1] & HYBRID and p[1] & MORE and p[1] & PNG for p in images[1:-1])
    assert closed == ["gdi", "native"]


@pytest.mark.parametrize("use_dxgi", [True, False])
def test_windows_tile_motion_returns_to_exact_rgb_even_when_capture_repeats(monkeypatch, use_dxgi):
    from chimera_tp.platform import dxgi_stream as ds, win_secure_desktop as secure

    image = pytest.importorskip("PIL.Image")
    w, h = 640, 360
    initial = bytes([9, 30, 16, 255]) * (w * h)
    changed = bytes([87, 200, 123, 255]) * (w * h)
    offset = ((h - 1) * w + w - 1) * 4
    final = changed[:offset] + bytes([246, 175, 1, 255])
    updates = [initial, changed, final]
    closed = []
    stop = threading.Event()
    ack = {"window": FrameWindow()}

    class Capture:
        def __init__(self, *args):
            assert args[-2:] == (w, h)

        def grab(self, **kwargs):
            raw = updates.pop(0) if updates else (None if use_dxgi else final)
            return (raw, w * 4, []) if use_dxgi else raw

        def close(self):
            closed.append(True)

    def unavailable(*args):
        raise OSError("DXGI unavailable")

    monkeypatch.setattr(ds, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(ds, "_DxgiCapturer", Capture if use_dxgi else unavailable)
    monkeypatch.setattr(ds, "_GdiDibCapturer", Capture)
    monkeypatch.setattr(ds.rc, "_resolve_monitor_rect", lambda _: (0, 0, w, h, 1), raising=False)
    monkeypatch.setattr(ds.rc, "_win_get_cursor_pos", lambda: (0, 0), raising=False)
    monkeypatch.setattr(secure, "should_use_secure_helper", lambda operation: False)
    cfg = {"fps": 60, "quality": 90, "max_width": 480, "lossless": True, "monitor": 1, "copyrect": True}
    stream = ds.stream_phantom_frames(cfg, stop, ack)
    watchdog = threading.Timer(4, stop.set)
    watchdog.start()
    packets = []
    try:
        for packet in stream:
            if packet[0] == 0x54:
                packets.append(packet)
                assert ack["window"].acknowledge(int.from_bytes(packet[2:4], "big"))
            if len(packets) >= 4:
                break
    finally:
        stop.set()
        watchdog.cancel()
        stream.close()
    assert closed == [True]
    assert [p[1] for p in packets] == [7, 0, 6, 7]
    assert struct.unpack_from(">HH", packets[-1], 4) == (w, h)
    with image.open(io.BytesIO(packets[-1][34:])) as output:
        assert output.tobytes() == image.frombytes("RGB", (w, h), final, "raw", "BGRX").tobytes()


def test_no_optional_repaint_when_secure_desktop_is_active(monkeypatch):
    from chimera_tp.platform import dxgi_stream as ds, win_secure_desktop as secure

    monkeypatch.setattr(secure, "should_use_secure_helper", lambda operation: True)
    monkeypatch.setattr(ds, "_GdiDibCapturer", lambda *args: pytest.fail("unexpected GDI read"))
    assert not list(ds.native_idle_repaint(0, 0, 640, 360, 1, 0))
    assert not list(ds.native_idle_repaint(0, 0, 3840, 2160, 1, 0))
