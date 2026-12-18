"""Exercise actual worker stdio and FFmpeg with a memory-only substitute for Mutter."""
from __future__ import annotations

from contextlib import contextmanager
import io
import json
import queue
import struct
import subprocess
import sys
import threading
import time

import pytest

from chimera_tp.platform import h264_stream, linux_remote_worker as worker

Image = pytest.importorskip("PIL.Image")


class Desktop:
    mon_left, mon_top, mon_w, mon_h = -640, -30, 640, 360
    mon_count = 2
    cur_x, cur_y = -5, 10

    def __init__(self, **kwargs):
        self.pending = queue.Queue()
        self.surface = Image.new("RGB", (self.mon_w, self.mon_h), (13, 79, 142))
        self.pending.put(self.surface.copy())

    def move(self, x, y):
        raise AssertionError("no system input")

    def scroll_pixels(self, dx16, dy16, x, y, surface):
        print("pixel", dx16, dy16, x, y, int(surface), file=sys.stderr, flush=True)

    def type_text(self, text, **kwargs):
        if text == "small":
            self.surface.putpixel((639, 51), (234, 1, 65))
        elif text == "split":
            for y in range(self.mon_h):
                self.surface.paste((y % 251, 2 + y // 251, 59), (0, y, 320, y + 1))
                self.surface.paste((61, y % 239, 3 + y // 239), (320, y, 640, y + 1))
        elif text == "panes":
            self.surface.paste(self.surface.crop((0, 12, 320, 360)), (0, 0))
            self.surface.paste(self.surface.crop((320, 0, 640, 351)), (320, 9))
            self.surface.putpixel((639, 51), (234, 1, 65))
        elif text == "noise":
            import random

            data = random.Random(87).randbytes(3 * self.mon_w * self.mon_h)
            self.surface = Image.frombytes("RGB", self.surface.size, data)
        elif text == "motion":
            self.surface.paste((172, 93, 10), (0, 0, self.mon_w, self.mon_h))
        self.pending.put(self.surface.copy())

    def pull_frame(self, timeout_ms):
        try:
            image = self.pending.get(timeout=timeout_ms / 1000)
        except queue.Empty:
            return None
        return image.width, image.height, image.tobytes("raw", "BGRX")

    def close(self):
        pass


class BandDesktop(Desktop):
    """Use the real borrowed-buffer detector with an in-memory camera."""

    def type_text(self, text, **kwargs):
        if text == "next":
            self.surface.putpixel((608, 52), (77, 188, 199))
        if text == "edge":
            self.surface.putpixel((0, self.mon_h - 1), (89, 132, 52))
        super().type_text(text, **kwargs)

    def pull_update(self, timeout_ms, previous):
        from chimera_tp.platform.remote_damage import FrameBand, capture_band

        sample = self.pull_frame(timeout_ms)
        if sample is None:
            return None
        w, h, current = sample
        with memoryview(current) as pixels:
            small = capture_band(pixels, previous[2], w, h)
        if not isinstance(small, FrameBand):
            return sample
        if small is not previous[2]:
            print("owned edit", file=sys.stderr, flush=True)
        return w, h, small


def run_child(mode):
    if mode == "tile-preview":
        from chimera_tp.platform import linux_pipewire

        def preview(data, w, h, quality):
            assert (w, h, quality) == (640, 360, 86)
            source = Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", 0, 1)
            out = io.BytesIO()
            source.save(out, format="JPEG", quality=quality, subsampling=0)
            print("preview encoded", file=sys.stderr, flush=True)
            return out.getvalue()

        linux_pipewire.jpeg_preview = preview
    if mode == "switch-bands":
        worker._MutterSession = BandDesktop
        mode = "switch-desktop"
    else:
        worker._MutterSession = Desktop
    if mode in ("nofile", "desktop-noff", "switch-desktop"):
        h264_stream.find_ffmpeg_exe = lambda: None
    if mode == "broken":
        h264_stream.find_ffmpeg_exe = lambda: sys.executable
        worker._build_h264_ffmpeg_cmd = lambda *a, **k: [sys.executable, "-c", "raise SystemExit(1)"]
    return worker.main([
        "--codec", "tile" if mode.startswith("tile") else "h264", "--fps", "30", "--chroma444", "1",
        "--copyrect", "1", "--lossless", "1", "--bitrate", "6000", "--width", "640",
        *(["--adaptive", "1", "--desktop", "1"] if mode in ("desktop-noff", "switch-desktop") else []),
        *(["--surface", "1", "--repeat-rows", "1", "--columns", "1", "--chroma444", "0"]
          if mode.startswith("tile-") else []),
        *(["--axis", "1"] if mode in ("tile-axis", "tile-lossy", "tile-no-copy", "switch-desktop") else []),
        *(["--lossless", "0"] if mode == "tile-lossy" else []),
        *(["--copyrect", "0"] if mode == "tile-no-copy" else []),
        *(["--switch", "1", "--lossless", "0"] if mode.startswith("switch-") else []),
        *(["--chroma444", "0", "--copyrect", "0"] if mode == "switch-mobile" else []),
        *(["--chroma444", "0", "--adaptive", "1", "--tiles420", "1"] if mode == "switch-touch" else []),
    ])


@contextmanager
def capture(mode, *, pixel_log=None):
    proc = subprocess.Popen(
        [sys.executable, "-c", (
            "import runpy,sys; test = runpy.run_path(sys.argv[1]); "
            "raise SystemExit(test['run_child'](sys.argv[2]))"
        ), __file__, mode],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    expired = threading.Event()

    def abort():
        expired.set()
        if proc.poll() is None:
            proc.kill()

    timer = threading.Timer(18, abort)
    timer.start()

    def send(data):
        proc.stdin.write(struct.pack("!I", len(data)) + data)
        proc.stdin.flush()

    def read(seq, *, mode=None):
        header = proc.stdout.read(4)
        assert len(header) == 4, (proc.poll(), proc.stderr.read()[-512:])
        size = int.from_bytes(header, "big")
        if mode == "axis":
            assert size == 3
            assert proc.stdout.read(3) == b"\x57\x01\x01"
            return
        if mode is not None:
            assert size == 5
            status = proc.stdout.read(5)
            assert status == struct.pack("!BBBH", 0x56, 1, mode, seq)
            return status
        assert 22 <= size <= 6 * 1024 * 1024
        pkt = proc.stdout.read(size)
        assert len(pkt) == size and int.from_bytes(pkt[2:4], "big") == seq
        send(b"\x14" + pkt[2:4])
        return pkt

    try:
        yield send, read
    finally:
        try:
            proc.stdin.close()
            status = proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            abort()
            status = proc.wait(timeout=3)
        finally:
            timer.cancel()
            proc.stdout.close()
        message = proc.stderr.read()[-512:]
        proc.stderr.close()
        assert status == 0 and not expired.is_set(), (status, message)
        if pixel_log is not None:
            pixel_log.extend(line for line in message.splitlines() if line.startswith(b"pixel "))
        if mode == "switch-bands":
            assert message.count(b"owned edit") == 2, message
        if mode == "tile-preview":
            assert message.count(b"preview encoded") == 1, message


def command(text):
    return b"\x10" + json.dumps({"op": "type_text", "text": text}).encode()


@pytest.mark.parametrize("mode", ["tile", "nofile", "broken"])
def test_tiles_repair_last_small_change_after_motion_and_respond_to_pli(mode):
    with capture(mode) as (send, read):
        first = read(1)
        assert first[:2] == b"\x54\x07"
        assert struct.unpack_from(">hhHH", first, 8) == (-640, -30, 640, 360)
        send(command("motion"))
        fast = read(2)
        assert fast[0] == 0x54 and not fast[1] & 4
        send(command("small"))
        patch = read(3)
        assert patch[0] == 0x54 and patch[1] & 4 and not patch[1] & 1
        exact = read(4)
        assert exact[:2] == b"\x54\x07" and exact[21] == 1
        with Image.open(io.BytesIO(exact[34:])) as png:
            assert png.size == (640, 360)
            assert png.getpixel((639, 51)) == (234, 1, 65)
            assert png.getpixel((638, 51)) == (172, 93, 10)
        send(b"\x15")
        assert read(5)[4:] == exact[4:]


def test_desktop_can_start_and_patch_without_ffmpeg_then_repair_on_resize():
    with capture("desktop-noff") as (send, read):
        assert read(1)[:2] == b"\x54\xc7"
        send(command("small"))
        patch = read(2)
        assert patch[:2] == b"\x54\xc6"
        assert len(patch) < 1024
        send(b'\x11{"max_width":480,"fps":24,"bitrate_kbps":2100,"force_full":true}')
        fallback = read(3)
        assert fallback[0] == 0x54 and fallback[1] & 1 and not fallback[1] & 0x40
        with Image.open(io.BytesIO(fallback[34:])) as image:
            assert image.getpixel((639, 51)) == (234, 1, 65)


def test_touch_420_uses_exact_base_then_motion_then_safe_return_to_png():
    if not h264_stream.find_ffmpeg_exe():
        pytest.skip("requires FFmpeg")
    with capture("switch-touch") as (send, read):
        read(0, mode=0)
        first = read(1)
        assert first[:2] == b"\x54\xc7"
        with Image.open(io.BytesIO(first[34:])) as png:
            assert png.size == (640, 360)
        send(command("small"))
        assert read(2)[:2] == b"\x54\xc6"
        send(command("noise"))
        key = read(3)
        assert key[0] == 0x48 and key[1] & 1
        # Do not apply sparse desktop edits directly to a 4:2:0 WebGL video.
        send(command("small"))
        assert read(4)[0] == 0x48
        send(command("motion"))
        assert read(5)[0] == 0x48
        restored = read(6)
        assert restored[:2] == b"\x54\xc7"
        with Image.open(io.BytesIO(restored[34:])) as png:
            assert png.getpixel((20, 30)) == (172, 93, 10)
        send(command("small"))
        assert read(7)[:2] == b"\x54\xc6"
        send(command("noise"))
        restart = read(8)
        assert restart[0] == 0x48 and restart[1] & 1


def test_touch_420_eco_and_scale_honor_the_user_width_before_native_return():
    if not h264_stream.find_ffmpeg_exe():
        pytest.skip("requires FFmpeg")
    with capture("switch-touch") as (send, read):
        read(0, mode=0)
        assert read(1)[:2] == b"\x54\xc7"
        send(b'\x11{"max_width":480,"bitrate_kbps":3200,"force_full":true}')
        reduced = read(2)
        assert reduced[0] == 0x48 and reduced[1] & 1
        assert struct.unpack_from(">HH", reduced, 8) == (480, 270)
        send(b'\x11{"max_width":640,"bitrate_kbps":3200,"force_full":true}')
        eco = read(3)
        assert eco[0] == 0x48 and eco[1] & 1
        send(b'\x11{"max_width":640,"bitrate_kbps":5500,"force_full":true}')
        assert read(4)[:2] == b"\x54\xc7"
        send(b"\x18\x01")
        read(4, mode=1)
        assert read(5)[:2] == b"\x54\x07"
        send(b"\x18\x00")
        read(5, mode=0)
        assert read(6)[:2] == b"\x54\xc7"


def test_worker_h264_hybrid_and_hot_resize_with_no_new_source_frame():
    if not h264_stream.find_ffmpeg_exe():
        pytest.skip("requires libx264")
    with capture("h264") as (send, read):
        key = read(1)
        assert key[0] == 0x48 and key[1] & 1
        assert struct.unpack_from(">HH", key, 8) == (640, 360)
        send(command("small"))
        patch = read(2)
        assert patch[:2] == b"\x54\x46"
        assert len(patch) < 1024
        send(b'\x11{"max_width":480,"fps":24,"bitrate_kbps":2100,"force_full":true}')
        changed = read(3)
        assert changed[0] == 0x48 and changed[1] & 1
        assert struct.unpack_from(">HHhhHH", changed, 8) == (480, 270, -640, -30, 640, 360)
        send(b"\x15")
        fresh = read(4)
        assert fresh[0] == 0x48 and fresh[1] & 1
        assert struct.unpack_from(">HH", fresh, 8) == (480, 270)


@pytest.mark.parametrize("mode", ["switch-desktop", "switch-mobile"])
def test_code_video_swap_keeps_capture_sequences_and_current_image(mode):
    if mode == "switch-mobile" and not h264_stream.find_ffmpeg_exe():
        pytest.skip("mobile video needs FFmpeg")
    with capture(mode) as (send, read):
        assert read(0, mode=0) == b"\x56\x01\x00\x00\x00"
        first = read(1)
        if mode == "switch-desktop":
            assert first[:2] == b"\x54\xc7"
        else:
            assert first[0] == 0x48 and first[1] & 1
        # Malformed, redundant or extended controls must not change modes.
        for bad in (b"\x18", b"\x18\x00", b"\x18\x02", b"\x18\x01\x00"):
            send(bad)
        send(b"\x18\x01")
        read(1, mode=1)
        code = read(2)
        assert code[:2] == b"\x54\x07"
        with Image.open(io.BytesIO(code[34:])) as png:
            assert png.size == (640, 360)
        send(command("small"))
        update = read(3)
        assert update[:2] == b"\x54\x06"
        assert struct.unpack_from(">HHHH", update, 22) == (639, 51, 1, 1)
        with Image.open(io.BytesIO(update[34:])) as png:
            assert png.size == (1, 1) and png.getpixel((0, 0)) == (234, 1, 65)
        send(b"\x18\x00")
        read(3, mode=0)
        back = read(4)
        if mode == "switch-desktop":
            assert back[:2] == b"\x54\xc7"
            with Image.open(io.BytesIO(back[34:])) as png:
                assert png.getpixel((639, 51)) == (234, 1, 65)
        else:
            assert back[0] == 0x48 and back[1] & 1
        send(b"\x18\x01")
        read(4, mode=1)
        with Image.open(io.BytesIO(read(5)[34:])) as png:
            assert png.getpixel((639, 51)) == (234, 1, 65)


@pytest.mark.parametrize("finish", ["video", "refresh", "outside"])
def test_code_uses_owned_bands_and_restores_a_complete_image(finish):
    with capture("switch-bands") as (send, read):
        read(0, mode=0)
        read(1)
        send(b"\x18\x01")
        read(1, mode=1)
        assert read(2)[:2] == b"\x54\x07"
        send(command("small"))
        first = read(3)
        assert first[:2] == b"\x54\x06"
        assert struct.unpack_from(">HHHH", first, 22) == (639, 51, 1, 1)
        send(command("small"))  # identical capture must produce no packet
        send(command("next"))
        second = read(4)
        assert second[:2] == b"\x54\x06"
        assert struct.unpack_from(">HHHH", second, 22) == (608, 52, 1, 1)
        with Image.open(io.BytesIO(second[34:])) as png:
            assert png.getpixel((0, 0)) == (77, 188, 199)
        if finish == "video":
            send(b"\x18\x00")
            read(4, mode=0)
            restored = read(5)
            assert restored[:2] == b"\x54\xc7"
        else:
            seq = 5
            if finish == "outside":
                send(command("edge"))
                edge = read(seq)
                assert struct.unpack_from(">HHHH", edge, 22) == (0, 359, 1, 1)
                seq += 1
            send(b"\x15")
            restored = read(seq)
            assert restored[:2] == b"\x54\x07"
        expected = BandDesktop()
        expected.type_text("small")
        expected.type_text("next")
        if finish == "outside":
            expected.type_text("edge")
        with Image.open(io.BytesIO(restored[34:])) as png:
            assert png.size == expected.surface.size
            assert png.convert("RGB").tobytes() == expected.surface.tobytes()


@pytest.mark.parametrize("mode", ["tile-lossy", "tile-no-copy"])
def test_tile_surface_requires_lossless_and_copyrect(mode):
    with capture(mode) as (send, read):
        assert read(1)[0] == 0x54
        send(command("small"))
        assert read(2)[0] == 0x54


@pytest.mark.parametrize("mode", ["switch-desktop", "tile-surface"])
def test_negotiated_code_replays_two_panes_without_lossy_fallback(mode):
    with capture(mode) as (send, read):
        surface = mode == "tile-surface"
        read(0, mode=int(surface))
        read(1)
        send(command("split"))
        if surface:
            # The tile viewer cannot request a decoder or switch to video.
            assert read(2)[0] == 0x54
            send(b"\x18\x00")
            send(b"\x15")
            base = read(3)
        else:
            assert read(2)[:2] == b"\x54\xc7"
            send(b"\x18\x01")
            read(2, mode=1)
            base = read(3)
        assert base[:2] == b"\x54\x07"
        with Image.open(io.BytesIO(base[34:])) as image:
            shown = image.convert("RGB")
        send(command("panes"))
        packet = read(4)
        assert packet[:2] == b"\x54\x26"
        assert len(packet) < 4096
        offset = 22
        for i in range(packet[21]):
            x, y, w, h, size = struct.unpack_from("!HHHHI", packet, offset)
            data = packet[offset + 12:offset + 12 + size]
            if i < 2:
                sx, sy = struct.unpack("!HH", data)
                shown.paste(shown.crop((sx, sy, sx + w, sy + h)), (x, y))
            else:
                with Image.open(io.BytesIO(data)) as image:
                    assert image.size == (w, h) and image.format == "PNG"
                    shown.paste(image, (x, y))
            offset += size + 12
        expected = Desktop()
        expected.type_text("split")
        expected.type_text("panes")
        assert offset == len(packet) and shown.tobytes() == expected.surface.tobytes()


@pytest.mark.parametrize("mode", ["tile-surface", "switch-desktop"])
def test_negotiated_code_preserves_flat_scene_and_rejects_dense_motion(mode):
    """A flat tab switch has a cheap exact image. High entropy still needs repair."""
    with capture(mode) as (send, read):
        surface = mode == "tile-surface"
        read(0, mode=int(surface))
        read(1)
        seq = 2
        if not surface:
            send(b"\x18\x01")
            read(1, mode=1)
            assert read(seq)[:2] == b"\x54\x07"
            seq += 1
        send(command("motion"))
        immediate = read(seq)
        assert immediate[:2] == b"\x54\x07"
        assert len(immediate) < 12_288 and immediate[21] == 1
        with Image.open(io.BytesIO(immediate[34:])) as png:
            assert png.size == (640, 360) and png.format == "PNG"
            assert png.convert("RGB").tobytes() == bytes((172, 93, 10)) * 640 * 360

        # No full-size repair is queued behind an exact change.
        send(command("small"))
        patch = read(seq + 1)
        assert patch[:2] == b"\x54\x06"
        assert struct.unpack_from(">HHHH", patch, 22) == (639, 51, 1, 1)
        time.sleep(.65)
        send(command("noise"))
        fast = read(seq + 2)
        assert fast[0] == 0x54 and not fast[1] & 4
        repair = read(seq + 3)
        assert repair[:2] == b"\x54\x07"
        expected = Desktop()
        expected.type_text("noise")
        with Image.open(io.BytesIO(repair[34:])) as png:
            assert png.convert("RGB").tobytes() == expected.surface.tobytes()


def test_preview_repair_includes_a_glyph_drawn_after_the_jpeg():
    with capture("tile-preview") as (send, read):
        read(0, mode=1)
        read(1)
        send(command("noise"))
        preview = read(2)
        assert preview[:2] == b"\x54\x00" and preview[21] == 1
        # Queue the next contact before the 120 ms repair, including on
        # a slow test host. Decode and inspect the records afterwards.
        send(command("small"))
        patch = read(3)
        repair = read(4)
        assert patch[:2] == b"\x54\x06"
        assert repair[:2] == b"\x54\x07"
        expected = Desktop()
        expected.type_text("noise")
        reference = io.BytesIO()
        expected.surface.save(reference, format="JPEG", quality=86, subsampling=0)
        assert preview[34:] == reference.getvalue()
        expected.type_text("small")
        with Image.open(io.BytesIO(repair[34:])) as png:
            assert png.convert("RGB").tobytes() == expected.surface.tobytes()
        send(b"\x15")
        assert read(5)[4:] == repair[4:]


def test_switch_control_is_ignored_on_legacy_socket():
    with capture("desktop-noff") as (send, read):
        assert read(1)[:2] == b"\x54\xc7"
        send(b"\x18\x01")
        send(command("small"))
        assert read(2)[:2] == b"\x54\xc6"


def test_worker_writes_complete_prefix_and_payload_with_short_pipes():
    class ShortPipe(io.BytesIO):
        def write(self, data):
            return super().write(data[:3])

    class Closed:
        def write(self, data):
            return 0

    pipe = ShortPipe()
    payload = bytes(range(97))
    lock = threading.Lock()
    assert worker._write_framed(pipe, lock, payload)
    assert pipe.getvalue() == len(payload).to_bytes(4, "big") + payload
    assert not worker._write_framed(Closed(), lock, payload)
    pipe.seek(0)
    assert worker._read_exact_stream(pipe, 4) == len(payload).to_bytes(4, "big")
    assert worker._read_exact_stream(pipe, len(payload)) == payload
    assert worker._read_exact_stream(pipe, 4) is None


@pytest.mark.parametrize("end", ["stop", "motion", "resize"])
def test_compact_glyphs_have_an_owned_full_screen_on_exit(end, monkeypatch):
    from chimera_tp.platform import linux_video_stream as enc
    from chimera_tp.platform.remote_damage import capture_band, FrameBand
    from chimera_tp.platform.remote_video import FrameWindow

    monkeypatch.setenv("CHIMERA_X264_NATIVE", "0")
    window = FrameWindow(adaptive=True)
    stop = threading.Event()
    latest, packets = [None], []
    w, h = 640, 360
    cfg = dict(max_width=1920, bitrate_kbps=12000, fps=60, chroma444=True,
               desktop=True, adaptive=True, copyrect=True)
    source = bytearray([1, 59, 122, 0] * w * h)

    class Session:
        mon_left = mon_top = cur_x = cur_y = 0
        mon_count = 1
        step = 0

        def pull_frame(self, timeout_ms):
            if not timeout_ms:
                return None
            assert not packets, "expected a verified compact-capture request"
            return w, h, bytes(source)

        def pull_update(self, timeout_ms, previous):
            if not timeout_ms:
                return None
            self.step += 1
            assert bytes(previous[2]) == source
            if self.step == 4:
                if end == "stop":
                    stop.set()
                    return None
                if end == "resize":
                    return w // 2, h, bytes(source[:len(source) // 2])
                source[:] = bytes([161]) * len(source)
                return w, h, bytes(source)
            assert self.step <= 4
            # Send one duplicate, then a replacement with the same bounds.
            if self.step != 2:
                source[(48 * w + 89) * 4] ^= 0xaa
            compact = capture_band(memoryview(source), previous[2], w, h)
            assert isinstance(compact, FrameBand)
            return w, h, compact

    def emit(packet):
        packets.append(packet)
        assert window.acknowledge(int.from_bytes(packet[2:4], "big"))
        if len(packets) == 4:
            stop.set()
        return True

    session = Session()
    count = enc.stream_h264(session, stop, window, cfg, threading.Event(), latest, emit, None, None)
    assert count == len(packets) and count >= 3
    for packet in packets[1:3]:
        assert packet[1] == 0xc6
        assert struct.unpack_from(">HHHH", packet, 22) == (89, 48, 1, 1)
    assert isinstance(latest[0][2], bytes)
    assert latest[0][2] == bytes(source[:len(source) // 2] if end == "resize" else source)


@pytest.mark.parametrize("engine,expected", [
    ("Bamboo", True), ("Unikey", True), ("mozc-jp", True), ("xkb:us::eng", False),
])
def test_empty_gio_mru_keeps_external_ime_probes_but_does_not_fork_gsettings(monkeypatch, engine, expected):
    import shutil
    from types import SimpleNamespace

    settings = SimpleNamespace(get_value=lambda key: SimpleNamespace(unpack=lambda: []))
    monkeypatch.setattr(worker, "_GIO_INPUT_SETTINGS", settings)
    monkeypatch.setattr(worker, "_GIO_INPUT_SETTINGS_TRIED", True)
    monkeypatch.setattr(worker, "_IME_CACHE", (0, False))
    invoked = []

    def run(cmd, **kwargs):
        invoked.append(cmd)
        return SimpleNamespace(stdout=engine if cmd[0] == "ibus" else "")

    monkeypatch.setattr(shutil, "which", lambda name: name if name in ("gsettings", "ibus") else None)
    monkeypatch.setattr(subprocess, "run", run)
    assert worker._is_composing_ime_active(cache_ttl_s=0) is expected
    assert worker._is_composing_ime_active() is expected
    assert invoked == [["ibus", "engine"]]


@pytest.mark.parametrize("source,expected", [
    (("ibus", "Bamboo"), True), (("ibus", "Unikey"), True), (("xkb", "us"), False),
])
def test_gio_source_is_preferred_and_failure_still_retries_gsettings(monkeypatch, source, expected):
    import shutil
    from types import SimpleNamespace

    invoked = []
    settings = SimpleNamespace(get_value=lambda key: SimpleNamespace(unpack=lambda: [source]))
    monkeypatch.setattr(worker, "_GIO_INPUT_SETTINGS", settings)
    monkeypatch.setattr(worker, "_GIO_INPUT_SETTINGS_TRIED", True)
    monkeypatch.setattr(worker, "_IME_CACHE", (0, False))

    def run(cmd, **kwargs):
        invoked.append(cmd)
        return SimpleNamespace(stdout=str([source]))

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    assert worker._is_composing_ime_active(cache_ttl_s=0) is expected
    assert not invoked
    monkeypatch.setattr(worker, "_GIO_INPUT_SETTINGS", None)
    assert worker._is_composing_ime_active(cache_ttl_s=0) is expected
    assert invoked == [["gsettings", "get", "org.gnome.desktop.input-sources", "mru-sources"]]


def test_zoom_same_pixels_at_a_different_position_are_a_new_response():
    pixels = b"\x1f\x06\xed\x00" * (320 * 180)
    options = dict(mon_left=-320, mon_top=26, ry=27, rw=63, rh=48, force_f=0)
    first, hv = worker._encode_roi_packet(320, 180, pixels, rx=-314, prev_hash=0, **options)
    moved, new = worker._encode_roi_packet(320, 180, pixels, rx=-160, prev_hash=hv, **options)
    assert first and moved and new != hv
    assert struct.unpack(">BhhHHB", moved[:10]) == (0x49, -160, 27, 63, 48, 2)
    other_alpha = b"\x1f\x06\xed\xff" * (320 * 180)
    assert worker._encode_roi_packet(
        320, 180, other_alpha, rx=-160, prev_hash=new, **options,
    ) == (None, new)


@pytest.mark.parametrize("y", [0, 50, 70, 89, 145])
def test_zoom_crops_compact_snapshot_without_building_full_desktop(y, monkeypatch):
    from chimera_tp.platform.remote_damage import FrameBand

    width, height = 640, 360
    base = b"\x07\x09\x11\x00" * (width * height)
    rows = b"\x10\xfe\xe2\x00" * (width * 30)
    band = FrameBand(base, 67 * width * 4, rows)
    expected = Image.frombytes("RGB", (width, height), bytes(band), "raw", "BGRX")
    monkeypatch.setattr(FrameBand, "__bytes__", lambda _: pytest.fail("full screen allocation"))
    pkt, _ = worker._encode_roi_packet(
        width, height, band, mon_left=-84, mon_top=0, rx=-53, ry=y, rw=63, rh=37,
        force_f=0, prev_hash=0,
    )
    assert struct.unpack(">BhhHHB", pkt[:10]) == (0x49, -53, y, 63, 37, 2)
    with Image.open(io.BytesIO(pkt[10:])) as result:
        assert result.tobytes() == expected.crop((31, y, 94, y + 37)).tobytes()


def test_zoom_never_creates_pixels_beyond_an_unusually_small_screen():
    pixels = b"\x0a\x14\x1e\x00" * (19 * 20)
    pkt, _ = worker._encode_roi_packet(19, 20, pixels, mon_left=0, mon_top=0, rx=12, ry=13,
                                       rw=400, rh=300, force_f=1, prev_hash=0)
    assert struct.unpack(">BhhHHB", pkt[:10]) == (0x49, 0, 0, 19, 20, 2)
    with Image.open(io.BytesIO(pkt[10:])) as result:
        assert result.tobytes() == b"\x1e\x14\x0a" * (19 * 20)


def test_zoom_photo_fallback_keeps_frame_limit_and_has_a_valid_crop(monkeypatch):
    import random
    from chimera_tp.platform import remote_tiles

    # Test a transport limit below the first Q96 JPEG. Preserve the location
    # and resolution when stepping down to a JPEG that the pipe can deliver.
    width, height = 640, 360
    raw = random.Random(9317).randbytes(width * height * 4)
    monkeypatch.setattr(worker, "_MAX_ROI_PNG_BYTES", 15360)
    monkeypatch.setattr(remote_tiles, "MAX_PACKET", 400000)
    opts = dict(mon_left=-11, mon_top=2, rx=-11, ry=2, rw=width, rh=height, force_f=0)
    pkt, value = worker._encode_roi_packet(width, height, raw, prev_hash=0, **opts)
    assert 10 < len(pkt) <= remote_tiles.MAX_PACKET
    assert struct.unpack(">BhhHHB", pkt[:10]) == (0x49, -11, 2, width, height, 1)
    with Image.open(io.BytesIO(pkt[10:])) as image:
        assert image.size == (width, height) and image.format == "JPEG"
        image.load()
    assert worker._encode_roi_packet(width, height, raw, prev_hash=value, **opts) == (None, value)
    monkeypatch.setattr(remote_tiles, "MAX_PACKET", 256)
    assert worker._encode_roi_packet(width, height, raw, prev_hash=0, **opts) == (None, 0)


@pytest.mark.parametrize("first", ["click", "scroll", "drag"])
def test_cold_wayland_pointer_sets_only_the_requested_position(monkeypatch, first):
    from types import SimpleNamespace

    commands = []
    sess = object.__new__(worker._MutterSession)
    sess._GLib = SimpleNamespace(Variant=lambda _, values: values)
    sess._use_native = True
    sess._positioned = False
    sess._rd_errors = 0
    sess.stream_path = "/desktop"
    sess.mon_w, sess.mon_h = 1366, 768
    sess.mon_left, sess.mon_top = -120, 0
    sess.cur_x, sess.cur_y = 683, 384
    sess._call_rd = lambda method, args: commands.append((method, args))
    monkeypatch.setattr(worker.time, "sleep", lambda *_: None)
    if first == "click":
        sess.click(0, False, 683, 384)
    elif first == "scroll":
        sess.scroll(0, -34, 683, 384)
    else:
        sess.button(0, True, 683, 384)
        sess.button(0, False, 690, 394)
    assert commands[:2] == [("NotifyPointerMotionAbsolute", ("/desktop", 803., 384.))] * 2
    if first == "scroll":
        assert len(commands) == 3 and commands[2][0] == "NotifyPointerAxis"
    else:
        assert [arg for method, arg in commands if method == "NotifyPointerButton"] == [
            (272, True), (272, False),
        ]
        assert len(commands) == (4 if first == "click" else 5)
    commands.clear()
    sess.move(-600, 2000)
    assert commands == [("NotifyPointerMotionAbsolute", ("/desktop", 0., 767.))]


def pointer_pipe():
    from types import SimpleNamespace

    commands = []
    callbacks = []
    sess = object.__new__(worker._MutterSession)
    sess._GLib = SimpleNamespace(Variant=lambda _, values: values)
    sess._Gio = SimpleNamespace(DBusCallFlags=SimpleNamespace(NONE=0))
    sess._use_native = True
    sess._positioned = True
    sess._rd_errors = 0
    sess._pointer_slots = threading.BoundedSemaphore(4)
    sess._bus_lock = threading.Lock()
    sess.rd_path = "/session"
    sess.stream_path = "/desktop"
    sess.mon_w, sess.mon_h = 1366, 768
    sess.mon_left = sess.mon_top = 0
    sess.cur_x, sess.cur_y = 683, 384

    class Bus:
        def call_sync(self, *args):
            commands.append(("sync", args[3], args[4]))

        def call(self, *args):
            commands.append(("queued", args[3], args[4]))
            callbacks.append(lambda failure=False: args[-2](self, failure, None))

        def call_finish(self, failure):
            if failure:
                raise OSError("the input service is unavailable")

    sess.bus = Bus()
    return sess, commands, callbacks


def test_ordered_tap_keeps_release_synchronous_and_limits_unfinished_calls():
    sess, cmds, callbacks = pointer_pipe()
    sess.click(0, False, 555, 222)
    assert cmds == [
        ("queued", "NotifyPointerMotionAbsolute", ("/desktop", 555., 222.)),
        ("queued", "NotifyPointerButton", (272, True)),
        ("sync", "NotifyPointerButton", (272, False)),
    ]
    sess.click(2, False, 123, 333)
    assert cmds[-1] == ("sync", "NotifyPointerButton", (273, False))
    assert len(callbacks) == 4
    sess.click(0, False, 4, 9)
    assert all(kind == "sync" for kind, *_ in cmds[-3:])
    callbacks[1](True)
    assert not sess._positioned and sess._rd_errors == 1
    assert len(cmds) == 9
    for index in (0, 2, 3):
        callbacks[index]()
    sess.button(0, True, 244, 17)
    assert [kind for kind, *_ in cmds[-3:]] == ["sync"] * 3
    sess.button(0, False, 245, 18)
    assert [kind for kind, *_ in cmds[-2:]] == ["queued", "sync"]
    assert cmds[-1][-1] == (272, False)


def test_standalone_move_does_not_fill_async_queue_and_scroll_is_not_replayed():
    sess, cmds, callbacks = pointer_pipe()
    sess.move(34, 46)
    assert cmds[0][0] == "sync"
    sess.scroll(0, -20, 34, 46)
    sess.scroll(0, -50, 77, 123)
    assert [kind for kind, *_ in cmds] == ["sync", "sync", "queued", "sync"]
    assert cmds[-1][1:] == ("NotifyPointerAxis", (0., 32.5, 0))
    assert len(callbacks) == 1
    callbacks[0](True)
    assert len(cmds) == 4


def test_missing_gio_call_uses_synchronous_transport():
    sess, cmds, callbacks = pointer_pipe()
    sess.bus.call = None
    sess.click(0, False, 555, 222)
    assert [kind for kind, *_ in cmds] == ["sync"] * 3
    assert sess._pointer_slots is None and not callbacks
    assert not sess._rd_errors


@pytest.mark.parametrize(("query", "enabled"), [
    ("codec=tile", set()),
    ("codec=h264", set()),
    ("codec=tile&axis=1", set()),
    ("codec=tile&atlas=1&repeat=1", set()),
    ("codec=tile&atlas=1&surface=1&lossless=1&copyrect=1", {"--surface"}),
    ("codec=tile&atlas=1&surface=1&lossless=1&copyrect=1&repeat=1",
     {"--surface", "--repeat-rows", "--atlas"}),
    ("codec=h264&atlas=1&adaptive=1&switch=1&copyrect=1&tiles420=1&repeat=1",
     {"--switch", "--tiles420", "--repeat-rows", "--atlas"}),
    ("codec=h264&atlas=1&adaptive=1&switch=1&copyrect=1&chroma444=1&desktop=1&repeat=1",
     {"--switch", "--desktop", "--repeat-rows", "--atlas"}),
    ("codec=h264&atlas=1&atlas=1&adaptive=1&switch=1&copyrect=1&tiles420=1&repeat=1",
     {"--switch", "--tiles420", "--repeat-rows"}),
    ("codec=h264&atlas=1&adaptive=1&switch=1&copyrect=1&tiles420=1&repeat=1&repeat=0",
     {"--switch", "--tiles420", "--repeat-rows"}),
    ("codec=h264&axis=1", set()),
    ("codec=h264&switch=1&axis=1&axis=1", {"--switch"}),
    ("codec=h264&switch=1&chroma444=1&axis=1", {"--switch"}),
    ("codec=h264&switch=1&axis=1", {"--switch", "--axis"}),
    ("codec=tile&axis=1&surface=1&copyrect=1&lossless=1", {"--surface", "--axis"}),
    ("codec=h264&surface=1&lossless=1&copyrect=1&columns=1&repeat=1", set()),
    ("codec=tile&switch=1&surface=1&copyrect=1&columns=1&repeat=1", set()),
    ("codec=tile&switch=1&surface=1&lossless=1&copyrect=1&columns=1&repeat=1",
     {"--surface", "--columns", "--repeat-rows"}),
    ("codec=h264&adaptive=1&switch=1&copyrect=1&tiles420=1&columns=1&repeat=1",
     {"--switch", "--tiles420", "--columns", "--repeat-rows"}),
    ("codec=h264&adaptive=1&switch=1&copyrect=1&chroma444=1&desktop=1&columns=1&repeat=1",
     {"--switch", "--desktop", "--columns", "--repeat-rows"}),
])
def test_linux_bridge_omits_unnegotiated_worker_arguments(monkeypatch, query, enabled):
    from urllib.parse import parse_qs

    from chimera_tp.platform import remote_ws

    seen = []

    class CaptureArgs:
        def __init__(self, args, **kwargs):
            seen.extend(args)
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO()

        def wait(self, timeout):
            return 0

    monkeypatch.setattr(remote_ws.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(remote_ws.subprocess, "Popen", CaptureArgs)
    monkeypatch.setattr(remote_ws, "ws_recv_frame", lambda *a, **k: None)
    remote_ws._serve_linux_ws_worker(None, parse_qs(query), threading.Lock())
    optional = {"--switch", "--desktop", "--tiles420", "--columns", "--repeat-rows", "--surface", "--axis", "--atlas"}
    assert set(seen) & optional == enabled
    for flag in enabled:
        assert seen.count(flag) == 1 and seen[seen.index(flag) + 1] == "1"


@pytest.mark.parametrize("surface", [False, True])
def test_axis_scroll_precise_distances_never_turn_into_a_wheel_step(surface):
    session, calls, _ = pointer_pipe()
    session.mon_left, session.mon_top = -1366, -30
    session.scroll_pixels(120, -1920, -1346, -20, surface)
    assert calls[0] == ("queued", "NotifyPointerMotionAbsolute", ("/desktop", 20., 10.))
    assert calls[1][:2] == ("sync", "NotifyPointerAxis")
    sx = 1 if surface else 10 / 1366 ** (2 / 3)
    sy = 1 if surface else 10 / 768 ** (2 / 3)
    assert calls[1][-1] == pytest.approx((7.5 * sx, 120 * sy, 0))
    session.scroll_pixels(-1, 1, -32768, -32768, surface)
    assert len(calls) == 3 and calls[-1][-1] == pytest.approx((-sx / 16, -sy / 16, 0))
    session.scroll_pixels(2880, -2880, -1346, -20, surface)
    assert len(calls) == 4 and calls[-1][-1] == pytest.approx((180 * sx, 180 * sy, 0))


@pytest.mark.parametrize("args", [
    (0, 0, 0, 0), (1, 0, -1, 10), (0, 1, 1366, 767), (1, 1, 0, 768),
    (1, 1, 0, -1), (1, 1, -32768, 1), (1, 1, 0, -32768),
    (2881, 0, 0, 0), (1, -2881, 0, 0),
])
def test_bad_pixel_scroll_never_warps_the_pointer(args):
    session, calls, _ = pointer_pipe()
    session.scroll_pixels(*args, True)
    assert not calls


@pytest.mark.parametrize("mode,enabled", [("tile-axis", True), ("tile-axis", False),
                                          ("tile-surface", False)])
def test_axis_negotiation_and_framing_are_bound_to_worker_session(monkeypatch, mode, enabled):
    monkeypatch.setenv("CHIMERA_PIXEL_SCROLL", "0" if mode == "tile-axis" and not enabled else "1")

    def packet(unit=0, dx=0, dy=120, x=-54, y=3):
        return struct.pack(">BBhhhh", 5, unit, dx, dy, x, y)

    log = []
    with capture(mode, pixel_log=log) as (send, read):
        if enabled:
            read(0, mode="axis")
        read(0, mode=1)
        assert read(1)[0] == 0x54
        for bad in (packet()[:-1], packet() + b"\x00", packet(2), packet(dy=0), packet(dx=2881),
                    packet(dy=-2881), packet(y=-32768), packet(x=-32768)):
            send(bad)
        send(packet())
        send(packet(1, -54, -1, -32768, -32768))
        # The ordered text operation is a barrier for all preceding commands.
        send(command("small"))
        assert read(2)[0] == 0x54
    expected = [b"pixel 0 120 -54 3 0", b"pixel -54 -1 -32768 -32768 1"]
    assert log == (expected if enabled else [])
