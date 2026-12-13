"""CHIMERA Zero-Latency Real-Time System Audio Streamer (WASAPI Loopback + PipeWire -> Opus 10ms / PCM).

Lazy-loaded ONLY when a remote user explicitly enables live audio (`🔊`), keeping permanent daemon RSS
at 0 bytes when idle.

Capture paths:
- Windows: Pure-stdlib `ctypes` Core Audio WASAPI Loopback (`IMMDeviceEnumerator` -> `IAudioClient`
  with `AUDCLNT_STREAMFLAGS_LOOPBACK` -> `IAudioCaptureClient`). Works out-of-the-box on every
  Windows 10/11 PC with ZERO virtual cables, ZERO Stereo Mix, ZERO pip packages, and true DTX
  (0 B/s bandwidth while remote PC is silent).
- Linux (`svhome`): PipeWire native sink monitor via `pw-record -P '{ stream.capture.sink=true }'`.

Wire packets over dedicated `/remote/audio-ws` (independent socket -> ZERO HoL interference with video):
- `0x40` (1 B): idle/silent keepalive heartbeat
- `0x41` ('A'): `[0x41, seq:u16, pts_ms:u32, raw_opus_10ms_packet...]` (48kHz stereo, ~96kbps)
- `0x42` ('B'): `[0x42, seq:u16, sample_rate:u16, channels:u8, pcm_s16le...]` (24kHz stereo fallback)
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, byref, c_int, c_long, c_longlong, c_ubyte, c_uint16, c_uint32, c_uint64, c_void_p
import os
import shutil
import struct
import subprocess
import threading
import time
from typing import Any, Iterator
import uuid

from .h264_stream import find_ffmpeg_exe


def iter_ogg_opus_packets(stream: Any, stop_event: Any) -> Iterator[bytes]:
    """Parse an Ogg Opus byte stream incrementally and yield raw Opus audio packets.

    Skips the two Ogg Opus identification/comment headers (`OpusHead` and `OpusTags`) so every
    yielded bytes object is a standalone Opus frame ready for WebCodecs `AudioDecoder`.
    """
    buf = bytearray()
    packet = bytearray()
    header_packets_skipped = 0

    def _fill(need: int) -> bool:
        while len(buf) < need and not stop_event.is_set():
            chunk = stream.read(4096)
            if not chunk:
                return False
            buf.extend(chunk)
        return len(buf) >= need

    while not stop_event.is_set():
        if not _fill(27):
            break
        idx = buf.find(b"OggS")
        if idx < 0:
            del buf[:-3]
            continue
        if idx > 0:
            del buf[:idx]
            if not _fill(27):
                break
        n_segs = buf[26]
        if not _fill(27 + n_segs):
            break
        lacing = bytes(buf[27 : 27 + n_segs])
        body_len = sum(lacing)
        if not _fill(27 + n_segs + body_len):
            break
        off = 27 + n_segs
        for seg_len in lacing:
            if seg_len:
                packet.extend(memoryview(buf)[off : off + seg_len])
                off += seg_len
            if seg_len < 255:
                if packet:
                    raw_pkt = bytes(packet)
                    packet.clear()
                    if header_packets_skipped < 2 and (
                        raw_pkt.startswith(b"OpusHead") or raw_pkt.startswith(b"OpusTags")
                    ):
                        header_packets_skipped += 1
                    else:
                        yield raw_pkt
        del buf[: 27 + n_segs + body_len]


def encode_opus_packet(seq: int, pts_ms: int, opus_bytes: bytes) -> bytes:
    """7-byte header (`0x41` 'A') + raw 10ms 48kHz stereo Opus frame."""
    return struct.pack(">BHI", 0x41, seq & 0xFFFF, pts_ms & 0xFFFFFFFF) + opus_bytes


def encode_pcm_packet(seq: int, sample_rate: int, channels: int, pcm_s16le: bytes) -> bytes:
    """6-byte header (`0x42` 'B') + interleaved signed 16-bit LE PCM samples."""
    return struct.pack(">BHHB", 0x42, seq & 0xFFFF, sample_rate & 0xFFFF, channels & 0xFF) + pcm_s16le


class _GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16), ("Data4", c_ubyte * 8)]


class _WAVEFORMATEX(Structure):
    _fields_ = [
        ("wFormatTag", c_uint16),
        ("nChannels", c_uint16),
        ("nSamplesPerSec", c_uint32),
        ("nAvgBytesPerSec", c_uint32),
        ("nBlockAlign", c_uint16),
        ("wBitsPerSample", c_uint16),
        ("cbSize", c_uint16),
    ]


def _make_guid(text: str) -> _GUID:
    u = uuid.UUID(text)
    g = _GUID()
    g.Data1 = u.fields[0]
    g.Data2 = u.fields[1]
    g.Data3 = u.fields[2]
    for i, b in enumerate(u.bytes[8:]):
        g.Data4[i] = b
    return g


def _com_call(ptr: c_void_p, idx: int, restype: Any, *argtypes: Any) -> Any:
    vtbl = ctypes.cast(ctypes.cast(ptr, POINTER(c_void_p))[0], POINTER(c_void_p))
    return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[idx])


def _com_release(ptr: c_void_p) -> None:
    if ptr and ptr.value:
        try:
            _com_call(ptr, 2, c_uint32)(ptr)
        except Exception:
            pass


def _open_windows_wasapi_loopback() -> tuple[dict[str, Any], Any]:
    """Open default Windows render endpoint in Shared Loopback mode via pure ctypes COM.

    Returns `(format_info, capture_context)` where `capture_context` provides `read_packets()`
    and `close()`.
    """
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED

    clsid_enum = _make_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
    iid_enum = _make_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
    iid_ac = _make_guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
    iid_cap = _make_guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317")

    enum_ptr = c_void_p()
    dev_ptr = c_void_p()
    ac_ptr = c_void_p()
    cap_ptr = c_void_p()
    wfx_ptr = POINTER(_WAVEFORMATEX)()

    try:
        hr = ole32.CoCreateInstance(byref(clsid_enum), None, 23, byref(iid_enum), byref(enum_ptr))
        if hr != 0:
            raise OSError(f"wasapi_enum_failed:{hr:#x}")
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender=0, eConsole=0) -> vtbl 4
        hr = _com_call(enum_ptr, 4, c_long, c_int, c_int, POINTER(c_void_p))(enum_ptr, 0, 0, byref(dev_ptr))
        if hr != 0:
            raise OSError(f"wasapi_default_endpoint_failed:{hr:#x}")
        # IMMDevice::Activate(IID_IAudioClient) -> vtbl 3
        hr = _com_call(dev_ptr, 3, c_long, POINTER(_GUID), c_uint32, c_void_p, POINTER(c_void_p))(
            dev_ptr, byref(iid_ac), 23, None, byref(ac_ptr)
        )
        if hr != 0:
            raise OSError(f"wasapi_activate_failed:{hr:#x}")
        # IAudioClient::GetMixFormat -> vtbl 8
        hr = _com_call(ac_ptr, 8, c_long, POINTER(POINTER(_WAVEFORMATEX)))(ac_ptr, byref(wfx_ptr))
        if hr != 0:
            raise OSError(f"wasapi_mix_format_failed:{hr:#x}")
        wfx = wfx_ptr.contents
        sr = int(wfx.nSamplesPerSec)
        ch = int(wfx.nChannels)
        bits = int(wfx.wBitsPerSample)
        block_align = int(wfx.nBlockAlign)
        in_fmt = "f32le" if bits == 32 else "s16le"

        # IAudioClient::Initialize(SHARED=0, LOOPBACK=0x00020000, 20ms=200000 hns) -> vtbl 3
        hr = _com_call(
            ac_ptr, 3, c_long, c_int, c_uint32, c_longlong, c_longlong, POINTER(_WAVEFORMATEX), c_void_p
        )(ac_ptr, 0, 0x00020000, 200000, 0, wfx_ptr, None)
        if hr != 0:
            raise OSError(f"wasapi_init_loopback_failed:{hr:#x}")
        # IAudioClient::GetService(IID_IAudioCaptureClient) -> vtbl 14
        hr = _com_call(ac_ptr, 14, c_long, POINTER(_GUID), POINTER(c_void_p))(ac_ptr, byref(iid_cap), byref(cap_ptr))
        if hr != 0:
            raise OSError(f"wasapi_get_capture_client_failed:{hr:#x}")
        # IAudioClient::Start -> vtbl 10
        hr = _com_call(ac_ptr, 10, c_long)(ac_ptr)
        if hr != 0:
            raise OSError(f"wasapi_start_failed:{hr:#x}")
    except Exception:
        if wfx_ptr:
            try:
                ole32.CoTaskMemFree(wfx_ptr)
            except Exception:
                pass
        _com_release(cap_ptr)
        _com_release(ac_ptr)
        _com_release(dev_ptr)
        _com_release(enum_ptr)
        try:
            ole32.CoUninitialize()
        except Exception:
            pass
        raise

    get_next = _com_call(cap_ptr, 5, c_long, POINTER(c_uint32))
    get_buf = _com_call(
        cap_ptr, 3, c_long, POINTER(c_void_p), POINTER(c_uint32), POINTER(c_uint32), POINTER(c_uint64), POINTER(c_uint64)
    )
    rel_buf = _com_call(cap_ptr, 4, c_long, c_uint32)
    stop_ac = _com_call(ac_ptr, 11, c_long)

    class _WasapiLoopbackHandle:
        def drain_pcm(self) -> tuple[bytes, bool]:
            """Drain all queued WASAPI packets; returns `(pcm_bytes, has_nonzero_audio)`."""
            out = bytearray()
            has_sound = False
            plen = c_uint32(0)
            if get_next(cap_ptr, byref(plen)) != 0:
                return b"", False
            while plen.value > 0:
                data_p = c_void_p()
                nframes = c_uint32(0)
                flags = c_uint32(0)
                devpos = c_uint64(0)
                qpc = c_uint64(0)
                if get_buf(cap_ptr, byref(data_p), byref(nframes), byref(flags), byref(devpos), byref(qpc)) != 0:
                    break
                nbytes = int(nframes.value) * block_align
                if nbytes > 0:
                    if flags.value & 0x2:  # AUDCLNT_BUFFERFLAGS_SILENT
                        out.extend(bytes(nbytes))
                    else:
                        chunk = ctypes.string_at(data_p.value, nbytes)
                        out.extend(chunk)
                        has_sound = True
                rel_buf(cap_ptr, nframes.value)
                if get_next(cap_ptr, byref(plen)) != 0:
                    break
            return bytes(out), has_sound

        def close(self) -> None:
            try:
                stop_ac(ac_ptr)
            except Exception:
                pass
            if wfx_ptr:
                try:
                    ole32.CoTaskMemFree(wfx_ptr)
                except Exception:
                    pass
            _com_release(cap_ptr)
            _com_release(ac_ptr)
            _com_release(dev_ptr)
            _com_release(enum_ptr)
            try:
                ole32.CoUninitialize()
            except Exception:
                pass

    fmt_info = {"sample_rate": sr, "channels": ch, "bits": bits, "block_align": block_align, "in_fmt": in_fmt}
    return fmt_info, _WasapiLoopbackHandle()


def _build_audio_encoder_cmd(ffmpeg_exe: str, *, in_fmt: str, in_sr: int, in_ch: int, out_fmt: str, bitrate_k: int) -> list[str]:
    base = [
        ffmpeg_exe, "-hide_banner", "-loglevel", "error",
        "-fflags", "nobuffer", "-flags", "low_delay",
        "-f", in_fmt, "-ar", str(in_sr), "-ac", str(in_ch), "-i", "pipe:0",
    ]
    if out_fmt == "pcm":
        return base + ["-ar", "24000", "-ac", "2", "-f", "s16le", "pipe:1"]
    return base + [
        "-ar", "48000", "-ac", "2",
        "-c:a", "libopus", "-application", "lowdelay", "-frame_duration", "10",
        "-b:a", f"{max(32, min(192, bitrate_k))}k", "-vbr", "on",
        "-page_duration", "10000", "-flush_packets", "1",
        "-f", "ogg", "pipe:1",
    ]


def _stream_windows_audio(out_fmt: str, bitrate_k: int, stop_event: Any) -> Iterator[bytes]:
    ffmpeg_exe = find_ffmpeg_exe()
    if not ffmpeg_exe:
        raise RuntimeError("ffmpeg_unavailable")

    fmt_info, wasapi = _open_windows_wasapi_loopback()
    cmd = _build_audio_encoder_cmd(
        ffmpeg_exe,
        in_fmt=fmt_info["in_fmt"],
        in_sr=fmt_info["sample_rate"],
        in_ch=fmt_info["channels"],
        out_fmt=out_fmt,
        bitrate_k=bitrate_k,
    )
    cflags = (0x08000000 | 0x00008000) if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        creationflags=cflags,
    )

    out_queue: list[bytes] = []
    q_cond = threading.Condition()
    local_stop = threading.Event()
    t_epoch = time.monotonic()

    def _capture_feeder() -> None:
        # True DTX: write live WASAPI PCM while audio plays; write 60ms trailing silence on pause
        # so libopus flushes immediately, then emit 0 bytes until sound resumes!
        bytes_per_10ms = max(16, int(fmt_info["sample_rate"] * 0.01) * fmt_info["block_align"])
        silence_10ms = bytes(bytes_per_10ms)
        was_active = False
        idle_ticks = 0
        try:
            assert proc.stdin is not None
            while not stop_event.is_set() and not local_stop.is_set():
                pcm, has_sound = wasapi.drain_pcm()
                if pcm:
                    proc.stdin.write(pcm)
                    proc.stdin.flush()
                    was_active = has_sound or was_active
                    idle_ticks = 0
                else:
                    if was_active:
                        idle_ticks += 1
                        if idle_ticks <= 6:
                            proc.stdin.write(silence_10ms)
                            proc.stdin.flush()
                        else:
                            was_active = False
                    time.sleep(0.005)
        except OSError:
            pass
        finally:
            local_stop.set()
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            wasapi.close()

    def _encoder_reader() -> None:
        seq = 0
        try:
            assert proc.stdout is not None
            if out_fmt == "pcm":
                # 24kHz stereo s16le: 20ms = 480 frames * 4 bytes = 1920 bytes
                chunk_sz = 1920
                buf = bytearray()
                while not stop_event.is_set() and not local_stop.is_set():
                    ch = proc.stdout.read(chunk_sz)
                    if not ch:
                        break
                    buf.extend(ch)
                    while len(buf) >= chunk_sz:
                        seq = (seq + 1) & 0xFFFF
                        pkt = encode_pcm_packet(seq, 24000, 2, bytes(buf[:chunk_sz]))
                        del buf[:chunk_sz]
                        with q_cond:
                            if len(out_queue) > 24:
                                del out_queue[:-8]
                            out_queue.append(pkt)
                            q_cond.notify()
            else:
                for raw_opus in iter_ogg_opus_packets(proc.stdout, stop_event):
                    if stop_event.is_set() or local_stop.is_set():
                        break
                    seq = (seq + 1) & 0xFFFF
                    pts_ms = int((time.monotonic() - t_epoch) * 1000.0)
                    pkt = encode_opus_packet(seq, pts_ms, raw_opus)
                    with q_cond:
                        if len(out_queue) > 32:
                            del out_queue[:-10]
                        out_queue.append(pkt)
                        q_cond.notify()
        finally:
            local_stop.set()
            with q_cond:
                q_cond.notify_all()

    t_cap = threading.Thread(target=_capture_feeder, name="chimera-wasapi-cap", daemon=True)
    t_enc = threading.Thread(target=_encoder_reader, name="chimera-opus-enc", daemon=True)
    t_cap.start()
    t_enc.start()

    try:
        while not stop_event.is_set() and not local_stop.is_set():
            batch: list[bytes] = []
            with q_cond:
                if not out_queue:
                    q_cond.wait(timeout=1.5)
                if out_queue:
                    batch = out_queue[:]
                    out_queue.clear()
            if batch:
                for pkt in batch:
                    yield pkt
            elif not stop_event.is_set() and not local_stop.is_set():
                yield b"\x40"  # silent keepalive
    finally:
        local_stop.set()
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        t_cap.join(timeout=1.0)
        t_enc.join(timeout=1.0)


def _stream_linux_audio(out_fmt: str, bitrate_k: int, stop_event: Any) -> Iterator[bytes]:
    gst = shutil.which("gst-launch-1.0")
    env = dict(os.environ)
    uid = os.getuid()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")

    if gst:
        # Native zero-hop PipeWire sink monitor -> GStreamer Opus 10ms restricted-lowdelay (<15ms latency!)
        if out_fmt == "pcm":
            cmd = [
                gst, "-q",
                "pipewiresrc", "do-timestamp=true", "stream-properties=props,stream.capture.sink=true",
                "!", "audioconvert", "!", "audioresample",
                "!", "audio/x-raw,format=S16LE,rate=24000,channels=2",
                "!", "fdsink", "fd=1",
            ]
        else:
            bps = max(32000, min(192000, int(bitrate_k) * 1000))
            cmd = [
                gst, "-q",
                "pipewiresrc", "do-timestamp=true", "stream-properties=props,stream.capture.sink=true",
                "!", "audioconvert", "!", "audioresample",
                "!", "audio/x-raw,format=S16LE,rate=48000,channels=2",
                "!", "opusenc", "frame-size=10", f"bitrate={bps}", "audio-type=restricted-lowdelay",
                "!", "oggmux", "max-delay=10000000", "max-page-delay=10000000",
                "!", "fdsink", "fd=1",
            ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env, bufsize=0)
        seq = 0
        t_epoch = time.monotonic()
        try:
            assert proc.stdout is not None
            if out_fmt == "pcm":
                chunk_sz = 1920
                buf = bytearray()
                while not stop_event.is_set():
                    ch = proc.stdout.read(chunk_sz)
                    if not ch:
                        break
                    buf.extend(ch)
                    while len(buf) >= chunk_sz:
                        seq = (seq + 1) & 0xFFFF
                        yield encode_pcm_packet(seq, 24000, 2, bytes(buf[:chunk_sz]))
                        del buf[:chunk_sz]
            else:
                for raw_opus in iter_ogg_opus_packets(proc.stdout, stop_event):
                    if stop_event.is_set():
                        break
                    seq = (seq + 1) & 0xFFFF
                    pts_ms = int((time.monotonic() - t_epoch) * 1000.0)
                    yield encode_opus_packet(seq, pts_ms, raw_opus)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return

    pw_rec = shutil.which("pw-record")
    ffmpeg_exe = find_ffmpeg_exe()
    if not pw_rec or not ffmpeg_exe:
        raise RuntimeError("linux_audio_tools_unavailable")

    cap = subprocess.Popen(
        [pw_rec, "--raw", "--latency=10ms", "-P", "{ stream.capture.sink=true }", "--rate=48000", "--channels=2", "--format=s16", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        env=env,
        bufsize=0,
    )
    cmd = _build_audio_encoder_cmd(ffmpeg_exe, in_fmt="s16le", in_sr=48000, in_ch=2, out_fmt=out_fmt, bitrate_k=bitrate_k)
    enc = subprocess.Popen(
        cmd,
        stdin=cap.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        bufsize=0,
    )
    if cap.stdout:
        cap.stdout.close()

    seq = 0
    t_epoch = time.monotonic()
    try:
        assert enc.stdout is not None
        if out_fmt == "pcm":
            chunk_sz = 1920
            buf = bytearray()
            while not stop_event.is_set():
                ch = enc.stdout.read(chunk_sz)
                if not ch:
                    break
                buf.extend(ch)
                while len(buf) >= chunk_sz:
                    seq = (seq + 1) & 0xFFFF
                    yield encode_pcm_packet(seq, 24000, 2, bytes(buf[:chunk_sz]))
                    del buf[:chunk_sz]
        else:
            for raw_opus in iter_ogg_opus_packets(enc.stdout, stop_event):
                if stop_event.is_set():
                    break
                seq = (seq + 1) & 0xFFFF
                pts_ms = int((time.monotonic() - t_epoch) * 1000.0)
                yield encode_opus_packet(seq, pts_ms, raw_opus)
    finally:
        for p in (enc, cap):
            try:
                p.terminate()
                p.wait(timeout=1.2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass


def stream_system_audio(
    stop_event: Any,
    *,
    fmt: str = "opus",
    bitrate_k: int = 96,
) -> Iterator[bytes]:
    """Stream real-time system audio packets (`0x41` Opus 10ms or `0x42` PCM16 24kHz) on Windows or Linux."""
    norm_fmt = "pcm" if str(fmt).strip().lower() == "pcm" else "opus"
    if os.name == "nt":
        yield from _stream_windows_audio(norm_fmt, bitrate_k, stop_event)
    else:
        yield from _stream_linux_audio(norm_fmt, bitrate_k, stop_event)


def _cli_stdout_opus(bitrate_k: int = 96) -> None:
    """Length-prefixed `[u16_be len][raw_opus_10ms]` stdout feeder for `chimera-rtc` WebRTC AudioTrack."""
    import sys

    stop = threading.Event()
    out = sys.stdout.buffer
    try:
        for pkt in stream_system_audio(stop, fmt="opus", bitrate_k=bitrate_k):
            if pkt and pkt[0] == 0x41 and len(pkt) > 7:
                raw = pkt[7:]
                out.write(struct.pack(">H", len(raw)))
                out.write(raw)
                out.flush()
    except (BrokenPipeError, KeyboardInterrupt, OSError):
        stop.set()


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout-opus", action="store_true")
    ap.add_argument("--bitrate", type=int, default=96)
    ns = ap.parse_args()
    if ns.stdout_opus:
        _cli_stdout_opus(bitrate_k=ns.bitrate)

