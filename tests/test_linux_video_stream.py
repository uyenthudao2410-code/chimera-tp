"""Deterministic Linux video-to-PNG handoff tests, with no live desktop."""
from __future__ import annotations

import io
import struct
import threading
from types import SimpleNamespace

import pytest

from chimera_tp.platform import linux_video_stream as stream, linux_x264
from chimera_tp.platform.remote_scroll import COPY, EXACT
from chimera_tp.platform.remote_tiles import CONTINUATION, FULL, MORE
from chimera_tp.platform.remote_video import FrameWindow

Image = pytest.importorskip("PIL.Image")

W, H = 320, 252
PITCH = W * 4


def screen(shift=0, caret=False):
    image = bytearray().join(bytes((y % 256, y // 256, (y * 7) % 253, 0)) * W
                             for y in range(shift, H + shift))
    if caret:
        for y in range(8, 21):
            start = y * PITCH + 12
            image[start:start + 4] = b"\xff\xff\xff\x00"
    return bytes(image)


def run_stream(monkeypatch, frames, *, strips=False, switch_on=None, delayed_ack=False,
               hold_caret=False):
    """Run one capture per 100 ms tick. Keep real PNG, damage, copy and ACK code."""
    switch, stop = threading.Event(), threading.Event()
    tick = 0
    window = FrameWindow(clock=lambda: tick / 10)
    packets, attempts, compact = [], [], []
    latest = [None]
    original_png = stream.desktop_png

    class Capture:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1

        def pull_frame(self, timeout_ms):
            nonlocal tick
            if not timeout_ms:
                return None
            tick += 1
            if tick > len(frames):
                stop.set()
                return None
            if delayed_ack and tick == 8:
                assert window.in_flight == 1 and window.acknowledge(0)
            data = frames[tick - 1]
            return None if data is None else (W, H, data)

        def pull_update(self, timeout_ms, base):
            assert base == latest[0]
            compact.append(tick)
            return self.pull_frame(timeout_ms)

    class Encoder:
        def __init__(self, *args, **kwargs):
            self.first = True

        def encode(self, raw):
            key, self.first = self.first, False
            if switch_on == "avc":
                switch.set()
            return b"video", key

        def close(self):
            pass

    def png(*args, **kwargs):
        # Exercise recovery after AVC even though our synthetic scene is tiny.
        if not kwargs.get("idle"):
            return None
        attempts.append(tick)
        if switch_on == "png":
            switch.set()
        if not strips:
            return original_png(*args, **kwargs)
        return None

    def send(packet):
        seq = int.from_bytes(packet[2:4], "big")
        assert seq == (65535 + len(packets)) & 65535
        packets.append((tick, packet))
        if delayed_ack and tick == 2:
            return True
        if hold_caret and tick == 6:
            if not packet[1] & FULL:
                assert window.in_flight == 1
                return True
            assert window.in_flight == 2
        return window.acknowledge(seq)

    monkeypatch.setattr(stream, "time", SimpleNamespace(perf_counter=lambda: tick / 10))
    monkeypatch.setattr(stream, "CapturePacer", lambda: SimpleNamespace(
        commit=lambda now: None, delay=lambda now, fps: 0.0))
    monkeypatch.setattr(stream, "desktop_png", png)
    monkeypatch.setattr(linux_x264, "NativeEncoder", Encoder)
    cfg = dict(max_width=640, fps=30, bitrate_kbps=8000, chroma444=True,
               desktop=True, adaptive=True, copyrect=True)
    seq = stream.stream_h264(Capture(), stop, window, cfg, threading.Event(), latest, send,
                             None, lambda *args: [], start_seq=65534, switch_requested=switch)
    assert seq == (65534 + len(packets)) & 65535
    assert window.in_flight == 0
    return packets, attempts, compact


def replay_png(packets):
    """Rebuild the final image from the full refresh and interleaved caret edits."""
    output = Image.new("RGB", (W, H))
    for _, packet in packets:
        assert packet[0] == 0x54 and not packet[1] & COPY
        pos = 22
        for _ in range(packet[21]):
            x, y, w, h, size = struct.unpack_from(">HHHHI", packet, pos)
            pos += 12
            with Image.open(io.BytesIO(packet[pos:pos + size])) as png:
                assert png.size == (w, h)
                output.paste(png, (x, y))
            pos += size
        assert pos == len(packet)
    return output.tobytes()


@pytest.mark.parametrize("continuous", [False, True])
@pytest.mark.parametrize("strips", [False, True])
def test_caret_after_scroll_cannot_starve_the_native_repaint(monkeypatch, continuous, strips):
    frames = [screen(), screen(20)]
    for i in range(12):
        if continuous:
            frames.append(screen(20, i % 2 == 0))
        else:
            frames.extend((screen(20, i % 2 == 0), None))
    packets, attempts, compact = run_stream(monkeypatch, frames, strips=strips)
    assert packets[0][1][0] == 0x48 and packets[1][1][1] & COPY
    # 350 ms after the last scroll, rounded up to the next 100 ms tick.
    assert attempts == [6]
    first = next(i for i, (_, p) in enumerate(packets) if p[0] == 0x54 and p[1] & FULL)
    assert packets[first][0] == 6
    assert bool(packets[first][1][1] & MORE) is strips
    assert sum(bool(p[1] & CONTINUATION) for _, p in packets[first:]) == (2 if strips else 0)
    assert compact and packets[-1][1][1] & EXACT
    assert replay_png(packets[first:]) == Image.frombytes("RGB", (W, H), screen(20), "raw", "BGRX").tobytes()


def test_scrolling_defers_repaint_until_motion_stops(monkeypatch):
    frames = [screen(i * 12) for i in range(11)] + [None] * 6
    packets, attempts, _ = run_stream(monkeypatch, frames)
    assert attempts == [15]
    assert all(p[1] & COPY for _, p in packets[1:-1])
    assert packets[-1][1][1] & EXACT


def test_idle_repaint_waits_for_the_prior_patch_ack_across_wrap(monkeypatch):
    frames = [screen(), screen(15)] + [None] * 9
    packets, attempts, _ = run_stream(monkeypatch, frames, delayed_ack=True)
    assert attempts == [8]
    assert [tick for tick, _ in packets] == [1, 2, 8]


def test_switch_during_png_does_not_enqueue_an_old_mode_repaint(monkeypatch):
    packets, attempts, _ = run_stream(monkeypatch, [screen()] + [None] * 6, switch_on="png")
    assert attempts == [5]
    assert len(packets) == 1 and packets[0][1][0] == 0x48


def test_switch_during_video_encode_keeps_the_last_committed_sequence(monkeypatch):
    packets, attempts, _ = run_stream(monkeypatch, [screen()], switch_on="avc")
    assert not packets and not attempts


def test_cumulative_ack_can_cover_a_caret_and_the_ordered_repair(monkeypatch):
    frames = [screen(), screen(20), None, None, None, screen(20, True)]
    packets, attempts, _ = run_stream(monkeypatch, frames, hold_caret=True)
    assert attempts == [6]
    assert [tick for tick, _ in packets] == [1, 2, 6, 6]
    assert not packets[-2][1][1] & FULL and packets[-1][1][1] & FULL
    assert replay_png(packets[-1:]) == Image.frombytes("RGB", (W, H), frames[-1], "raw", "BGRX").tobytes()
