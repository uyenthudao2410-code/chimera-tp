"""Windows capture and H.264 framing for the remote desktop WebSocket.

Native DXGI/NVENC and FFmpeg feed the same sequence and ACK window. FFmpeg
is also used by other capture backends via the shared FLV and Annex B readers.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import struct
import subprocess
import threading
import time
from typing import Any, Iterator

from .remote_video import encode_h264_packet

_FFMPEG_CACHE: str | None = None
_BEST_WIN_ENCODER: str | None = None
_ENC_LOCK = threading.Lock()
_SESSIONS_LOCK = threading.Lock()
_ACTIVE_SESSIONS: list[dict[str, Any]] = []
_NVENC_DLL_CACHE: Any = None
_NVENC_DLL_TRIED: bool = False


class _NvencCfgC(ctypes.Structure):
    _fields_ = [
        ("monitor_idx", ctypes.c_int32),
        ("fps", ctypes.c_int32),
        ("bitrate_kbps", ctypes.c_int32),
        ("codec", ctypes.c_int32),
        ("draw_cursor", ctypes.c_int32),
        ("reserved", ctypes.c_int32),
    ]


class _NvencFrameInfoC(ctypes.Structure):
    _fields_ = [
        ("bytes_written", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("timestamp", ctypes.c_uint64),
        ("mon_left", ctypes.c_int32),
        ("mon_top", ctypes.c_int32),
        ("mon_w", ctypes.c_int32),
        ("mon_h", ctypes.c_int32),
        ("dirty_x", ctypes.c_int32),
        ("dirty_y", ctypes.c_int32),
        ("dirty_w", ctypes.c_int32),
        ("dirty_h", ctypes.c_int32),
        ("dirty_count", ctypes.c_uint32),
        ("encode_us", ctypes.c_uint32),
    ]


def _fast_windows_open() -> bool:
    """Allow an operator to restore the preflight encoder checks."""
    return os.environ.get("CHIMERA_WIN_FAST_OPEN") != "0"


def _load_native_nvenc_dll() -> Any:
    """Lazy-load `chimera_nvenc.dll` (0 B idle boot RSS) for zero-ffmpeg D3D11+NVENC + YUV 4:4:4."""
    global _NVENC_DLL_CACHE, _NVENC_DLL_TRIED
    if os.name != "nt":
        return None
    if _NVENC_DLL_TRIED:
        return _NVENC_DLL_CACHE
    with _ENC_LOCK:
        if _NVENC_DLL_TRIED:
            return _NVENC_DLL_CACHE
        try:
            from . import rtc_bridge as _rb

            p = _rb.find_nvenc_dll()
            if not p:
                return None
            dll = ctypes.WinDLL(p)
            dll.chimera_nvenc_probe.argtypes = [ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_int32)]
            dll.chimera_nvenc_probe.restype = ctypes.c_int32
            dll.chimera_nvenc_open.argtypes = [ctypes.POINTER(_NvencCfgC), ctypes.c_char_p, ctypes.c_int32]
            dll.chimera_nvenc_open.restype = ctypes.c_void_p
            dll.chimera_nvenc_grab_encode.argtypes = [
                ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_NvencFrameInfoC),
            ]
            dll.chimera_nvenc_grab_encode.restype = ctypes.c_int32
            dll.chimera_nvenc_force_idr.argtypes = [ctypes.c_void_p]
            dll.chimera_nvenc_force_idr.restype = ctypes.c_int32
            dll.chimera_nvenc_set_bitrate.argtypes = [ctypes.c_void_p, ctypes.c_int32]
            dll.chimera_nvenc_set_bitrate.restype = ctypes.c_int32
            dll.chimera_nvenc_close.argtypes = [ctypes.c_void_p]
            dll.chimera_nvenc_close.restype = None
            # Opening the requested output already creates and validates a
            # D3D11 device and an NVENC session. The optional probe does the
            # same work on output zero, which can be a different adapter.
            if not _fast_windows_open():
                ver, caps = ctypes.c_int32(0), ctypes.c_int32(0)
                if dll.chimera_nvenc_probe(ctypes.byref(ver), ctypes.byref(caps)) != 0 or not (caps.value & 1):
                    return None
            _NVENC_DLL_CACHE = dll
        except Exception:
            _NVENC_DLL_CACHE = None
        finally:
            _NVENC_DLL_TRIED = True
        return _NVENC_DLL_CACHE


def find_ffmpeg_exe() -> str | None:
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE and os.path.isfile(_FFMPEG_CACHE):
        return _FFMPEG_CACHE
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        _FFMPEG_CACHE = sys_ff
        return sys_ff
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            _FFMPEG_CACHE = exe
            return exe
    except Exception:
        pass
    return None


def pick_best_windows_encoder(ffmpeg_exe: str) -> str:
    """3-tier hardware encoder probe: h264_nvenc -> h264_mf (NVIDIA/Intel/AMD MFT GPU) -> libx264."""
    global _BEST_WIN_ENCODER
    with _ENC_LOCK:
        if _BEST_WIN_ENCODER:
            return _BEST_WIN_ENCODER
        cflags = 0x08000000 if os.name == "nt" else 0
        # Tier 1: Direct NVENC (GTX 1650 / RTX, NVENC API >= 13.1)
        try:
            p = subprocess.run(
                [
                    ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30", "-frames:v", "2",
                    "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-f", "h264", "NUL",
                ],
                capture_output=True,
                timeout=4.0,
                creationflags=cflags,
            )
            if p.returncode == 0:
                _BEST_WIN_ENCODER = "h264_nvenc"
                return _BEST_WIN_ENCODER
        except Exception:
            pass
        # Tier 2: Hardware Windows Media Foundation MFT (unlocks NVIDIA Quadro/Maxwell/Kepler & Intel/AMD GPU!)
        try:
            p2 = subprocess.run(
                [
                    ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30,format=nv12", "-frames:v", "2",
                    "-c:v", "h264_mf", "-hw_encoding", "1", "-scenario", "display_remoting",
                    "-rate_control", "ld_vbr", "-b:v", "4000k", "-f", "h264", "NUL",
                ],
                capture_output=True,
                timeout=4.0,
                creationflags=cflags,
            )
            if p2.returncode == 0:
                _BEST_WIN_ENCODER = "h264_mf"
                return _BEST_WIN_ENCODER
        except Exception:
            pass
        _BEST_WIN_ENCODER = "libx264"
        return _BEST_WIN_ENCODER


def _capture_encoders(exe: str, chroma444: bool, secure: bool) -> tuple[str, ...]:
    """Choose candidates for one capture, without changing the RTC probe cache.

    The file check is only a hint to try the real session first. A usable
    encoder must still produce a keyframe for the requested dimensions.
    """
    if secure or not _fast_windows_open():
        return (pick_best_windows_encoder(exe),)
    driver = "nvEncodeAPI64.dll" if ctypes.sizeof(ctypes.c_void_p) == 8 else "nvEncodeAPI.dll"
    root = os.environ.get("SystemRoot")
    if root and os.path.isfile(os.path.join(root, "System32", driver)):
        first = "h264_nvenc"
    else:
        first = pick_best_windows_encoder(exe)
    if first == "h264_nvenc" and not chroma444:
        return first, "h264_mf", "libx264"
    if first == "libx264" or (first == "h264_mf" and chroma444):
        return ("libx264",)
    return first, "libx264"


def iter_annexb_access_units(stream: Any, stop_event: Any) -> Iterator[tuple[bytes, bool]]:
    """Split a continuous H.264 Annex-B byte-stream into complete Access Units `(au_bytes, is_key)`.

    Bundles SPS(7)/PPS(8)/SEI(6) with the following IDR(5) slice so every keyframe chunk is
    100% self-contained for WebCodecs VideoDecoder (both Chrome and iOS Safari).
    """
    buf = bytearray()
    buf_off = 0
    pending_headers = bytearray()
    cur_au = bytearray()
    cur_has_vcl = False
    cur_is_key = False

    def _find_sc(data: bytearray, start: int) -> tuple[int, int]:
        n = len(data)
        i = start
        while i < n - 2:
            idx = data.find(b"\x00\x00", i)
            if idx < 0 or idx >= n - 2:
                return -1, 0
            if data[idx + 2] == 1:
                return idx, 3
            if idx + 3 < n and data[idx + 2] == 0 and data[idx + 3] == 1:
                return idx, 4
            i = idx + 1
        return -1, 0

    def _consume_nal(nal_with_sc: bytes, sc_len: int) -> tuple[bytes, bool] | None:
        nonlocal pending_headers, cur_au, cur_has_vcl, cur_is_key
        if len(nal_with_sc) <= sc_len:
            return None
        nal_type = nal_with_sc[sc_len] & 0x1F
        out: tuple[bytes, bool] | None = None

        if nal_type in (7, 8, 6, 9):  # SPS, PPS, SEI, AUD -> flush any previous frame, stash header
            if cur_has_vcl and cur_au:
                out = (bytes(cur_au), cur_is_key)
                cur_au.clear()
                cur_has_vcl = False
                cur_is_key = False
            if nal_type in (7, 8):
                pending_headers.extend(nal_with_sc)
            return out

        if nal_type in (1, 5):  # Non-IDR or IDR video slice
            # Check first_mb_in_slice == 0 (top bit of byte after NAL header is 1 in Exp-Golomb for 0)
            is_first_slice = (len(nal_with_sc) > sc_len + 1) and bool(nal_with_sc[sc_len + 1] & 0x80)
            if cur_has_vcl and is_first_slice:
                out = (bytes(cur_au), cur_is_key)
                cur_au.clear()
                cur_has_vcl = False
                cur_is_key = False
            if not cur_has_vcl:
                if pending_headers:
                    cur_au.extend(pending_headers)
                    pending_headers.clear()
                cur_is_key = (nal_type == 5)
            elif nal_type == 5:
                cur_is_key = True
            cur_au.extend(nal_with_sc)
            cur_has_vcl = True
            return out
        return None

    while not stop_event.is_set():
        chunk = stream.read(32768)
        if not chunk:
            break
        buf.extend(chunk)
        # Find first start code from buf_off (O(1) amortized cursor — avoids 240+ memmoves/sec)
        pos, sc_len = _find_sc(buf, buf_off)
        if pos < 0:
            if len(buf) - buf_off > 4:
                buf_off = len(buf) - 4
            if buf_off >= 65536:
                del buf[:buf_off]
                buf_off = 0
            continue
        if pos > buf_off:
            buf_off = pos
        while True:
            nxt, nxt_sc = _find_sc(buf, buf_off + sc_len)
            if nxt < 0:
                break
            nal = bytes(memoryview(buf)[buf_off:nxt])
            buf_off = nxt
            res = _consume_nal(nal, sc_len)
            sc_len = nxt_sc
            if res is not None:
                yield res
        if buf_off >= 65536:
            del buf[:buf_off]
            buf_off = 0

    if len(buf) - buf_off > 3:
        pos_e, sc_e = _find_sc(buf, buf_off)
        if pos_e == buf_off:
            res_e = _consume_nal(bytes(memoryview(buf)[buf_off:]), sc_e)
            if res_e is not None:
                yield res_e
    if cur_has_vcl and cur_au:
        yield (bytes(cur_au), cur_is_key)


def _read_exact_fd(stream: Any, n: int, stop_event: Any) -> bytes | None:
    """Read exactly `n` bytes from an unbuffered pipe stream without over-reading into the next frame."""
    out = bytearray()
    while len(out) < n:
        if stop_event.is_set():
            return None
        ch = stream.read(n - len(out))
        if not ch:
            return None
        out.extend(ch)
    return bytes(out)


def _avcc_to_annexb_headers(avcc: bytes | memoryview) -> tuple[bytes, int]:
    """Parse an AVCDecoderConfigurationRecord (avcC) into Annex-B SPS/PPS bytes and NALU length size."""
    if len(avcc) < 7:
        return b"", 4
    nal_len_size = (int(avcc[4]) & 0x03) + 1
    out = bytearray()
    num_sps = int(avcc[5]) & 0x1F
    off = 6
    n = len(avcc)
    for _ in range(num_sps):
        if off + 2 > n:
            break
        slen = (int(avcc[off]) << 8) | int(avcc[off + 1])
        off += 2
        if slen > 0 and off + slen <= n:
            out.extend(b"\x00\x00\x00\x01")
            out.extend(avcc[off : off + slen])
        off += slen
    if off < n:
        num_pps = int(avcc[off])
        off += 1
        for _ in range(num_pps):
            if off + 2 > n:
                break
            plen = (int(avcc[off]) << 8) | int(avcc[off + 1])
            off += 2
            if plen > 0 and off + plen <= n:
                out.extend(b"\x00\x00\x00\x01")
                out.extend(avcc[off : off + plen])
            off += plen
    return bytes(out), nal_len_size


def iter_flv_h264_access_units(stream: Any, stop_event: Any) -> Iterator[tuple[bytes, bool]]:
    """Zero-frame-delay H.264 Access Unit reader from FFmpeg FLV pipe (`-flush_packets 1 -f flv`).

    Unlike Annex-B (`iter_annexb_access_units`), every FLV video tag carries an exact 24-bit DataSize
    so each encoded frame is yielded the exact millisecond FFmpeg flushes it — eliminating the
    1,000 ms keepalive stall on damage-driven Wayland/PipeWire captures.
    """
    hdr = _read_exact_fd(stream, 9, stop_event)
    if not hdr or hdr[:3] != b"FLV":
        return
    data_off = struct.unpack_from(">I", hdr, 5)[0]
    if data_off > 9:
        if _read_exact_fd(stream, data_off - 9, stop_event) is None:
            return
    if _read_exact_fd(stream, 4, stop_event) is None:  # PreviousTagSize0
        return

    annexb_headers = b""
    nal_len_size = 4

    while not stop_event.is_set():
        th = _read_exact_fd(stream, 11, stop_event)
        if not th:
            break
        tag_type = th[0]
        data_size = (th[1] << 16) | (th[2] << 8) | th[3]
        if data_size > 16 * 1024 * 1024:
            break
        raw = _read_exact_fd(stream, data_size + 4, stop_event)
        if not raw:
            break
        if tag_type != 9 or data_size < 5:
            continue
        frame_type = (raw[0] >> 4) & 0x0F
        codec_id = raw[0] & 0x0F
        if codec_id != 7:  # AVC / H.264
            continue
        avc_pkt_type = raw[1]
        payload = memoryview(raw)[5:data_size]
        if avc_pkt_type == 0:
            annexb_headers, nal_len_size = _avcc_to_annexb_headers(payload)
            continue
        if avc_pkt_type == 2:
            break
        if avc_pkt_type != 1:
            continue

        is_key = (frame_type == 1)
        has_inline_hdr = False
        au = bytearray()
        off = 0
        plen = len(payload)
        while off + nal_len_size <= plen:
            if nal_len_size == 4:
                nlen = (
                    (payload[off] << 24)
                    | (payload[off + 1] << 16)
                    | (payload[off + 2] << 8)
                    | payload[off + 3]
                )
            elif nal_len_size == 2:
                nlen = (payload[off] << 8) | payload[off + 1]
            elif nal_len_size == 1:
                nlen = payload[off]
            else:
                nlen = int.from_bytes(payload[off : off + nal_len_size], "big")
            off += nal_len_size
            if nlen <= 0 or off + nlen > plen:
                break
            nal = payload[off : off + nlen]
            off += nlen
            nt = nal[0] & 0x1F
            if nt == 5:
                is_key = True
            elif nt in (7, 8):
                has_inline_hdr = True
            if nt in (1, 5, 7, 8):
                au.extend(b"\x00\x00\x00\x01")
                au.extend(nal)
        if not au:
            continue
        if is_key and annexb_headers and not has_inline_hdr:
            yield (annexb_headers + bytes(au), True)
        else:
            yield (bytes(au), is_key)


def stream_windows_h264(
    cfg_box: dict[str, Any],
    stop_event: Any,
    ack_state: dict[str, Any],
) -> Iterator[bytes]:
    """Capture Windows H.264 access units at the negotiated resolution and rate."""
    if os.name != "nt":
        return
    # The Linux FLV parser and encoder never need Windows desktop dependencies.
    from . import remote_control as rc
    from .remote_video import stream_profile, video_size
    window = ack_state.get("window")
    seq = int(ack_state.get("wire_seq", 0))
    failures = 0
    encoders: dict[tuple[bool, bool], tuple[str, ...]] = {}

    def profile():
        return stream_profile(
            {"fps": 60, "max_width": 1920, "bitrate_kbps": 12000, **cfg_box},
            window.level if window is not None else 0,
        )

    def register(is_key: bool, size: int) -> None:
        if window is not None:
            window.sent(seq, sample=not is_key, size=size)
        ack_state["wire_seq"] = seq

    t_epoch = time.monotonic()
    ack_state.setdefault("ack_ts", t_epoch)

    # Idle desktops can go minutes without frames. Only reap an old viewer
    # that actually owes an ACK, after the same grace period as FrameWindow.
    sess_rec: dict[str, Any] = {"stop": stop_event, "ack_state": ack_state, "started": t_epoch}
    with _SESSIONS_LOCK:
        now_s = time.monotonic()
        alive: list[dict[str, Any]] = []
        for rec in _ACTIVE_SESSIONS:
            if rec["stop"].is_set():
                continue
            last_ack = float(rec["ack_state"].get("ack_ts", rec["started"]))
            old_window = rec["ack_state"].get("window")
            if old_window and old_window.in_flight and (now_s - last_ack) > old_window.STALL_SECONDS:
                rec["stop"].set()
            else:
                alive.append(rec)
        alive.append(sess_rec)
        _ACTIVE_SESSIONS[:] = alive

    try:
      while not stop_event.is_set():
        if window is not None and not window.wait(stop_event):
            return
        mon_i = int(cfg_box.get("monitor", 1))
        active_profile = profile()
        fps, bitrate_k = active_profile.fps, active_profile.bitrate_kbps
        max_w = min(2560, active_profile.width)
        draw_cur = 1 if bool(cfg_box.get("cursor", False)) else 0
        chroma444 = active_profile.chroma444
        cfg_box.pop("force_full", None)
        cur_cfg_sig = (mon_i, draw_cur, active_profile)
        active_level = window.level if window is not None and cfg_box.get("adaptive") else None
        left, top, mon_w, mon_h, mon_count = rc._resolve_monitor_rect(mon_i)
        out_w, out_h = video_size(mon_w, mon_h, max_w)

        scale_chain = f",scale={out_w}:{out_h}:flags=lanczos" if (out_w != mon_w or out_h != mon_h) else ""
        use_secure_pipe = False
        try:
            from . import win_secure_desktop as _wsd

            if _wsd.should_use_secure_helper("capture"):
                if _wsd.get_client().status().get("live"):
                    use_secure_pipe = True
        except Exception:
            use_secure_pipe = False

        # The native path consumes DXGI textures directly at monitor resolution.
        nv_dll = _load_native_nvenc_dll() if ((not use_secure_pipe) and mon_i >= 1 and (not draw_cur) and out_w == mon_w and out_h == mon_h) else None
        if nv_dll is not None:
            err_b = ctypes.create_string_buffer(256)
            nv_cfg = _NvencCfgC(mon_i - 1, fps, max(2400, bitrate_k), 2 if chroma444 else 0, 0, 0)
            nv_h = nv_dll.chimera_nvenc_open(ctypes.byref(nv_cfg), err_b, 256)
            if nv_h:
                nv_buf = (ctypes.c_uint8 * (4 * 1024 * 1024))()
                nv_info = _NvencFrameInfoC()
                last_cur_flags = 0
                cur_br = max(2400, bitrate_k)
                min_iv = 1.0 / max(5.0, float(fps))
                last_emit = 0.0
                allow_refine = bool(
                    ack_state.get("isolated") and window and active_level is not None
                    and chroma444 and cfg_box.get("copyrect") and mon_w * mon_h <= 2_500_000
                )
                bands = None
                last_refine = float("-inf")
                next_refine = float("inf")
                patch_pending = False
                fails = 0
                sd_tick = 0
                try:
                    while not stop_event.is_set():
                        if window is not None and not window.wait(stop_event):
                            break
                        wanted = profile()
                        if (int(cfg_box.get("monitor", 1)) != mon_i
                                or bool(cfg_box.get("cursor", False)) != draw_cur
                                or wanted.chroma444 != chroma444
                                or min(2560, wanted.width) < mon_w or wanted.fps != fps):
                            break
                        want_br = max(2400, wanted.bitrate_kbps)
                        if abs(want_br - cur_br) >= 400:
                            if nv_dll.chimera_nvenc_set_bitrate(nv_h, want_br) == 0:
                                cur_br = want_br
                        if cfg_box.pop("force_full", None):
                            nv_dll.chimera_nvenc_force_idr(nv_h)
                        sd_tick += 1
                        if (sd_tick % 16) == 0:
                            try:
                                from . import win_secure_desktop as _wsd_n

                                if _wsd_n.should_use_secure_helper("capture") and _wsd_n.get_client().status().get("live"):
                                    break
                            except Exception:
                                pass
                        timeout = 5 if bands is not None else 25
                        n_bytes = int(nv_dll.chimera_nvenc_grab_encode(
                            nv_h, timeout, nv_buf, len(nv_buf), ctypes.byref(nv_info),
                        ))
                        if n_bytes == 0:
                            now = time.monotonic()
                            if now < next_refine or window is None or window.in_flight:
                                continue
                            if bands is None:
                                from .dxgi_stream import native_idle_repaint

                                last_refine = now
                                bands = native_idle_repaint(
                                    int(nv_info.mon_left), int(nv_info.mon_top), mon_w, mon_h, mon_count, seq,
                                )
                            packet = next(bands, None)
                            if packet is None or not packet[1] & 8:
                                bands = None
                                next_refine = float("inf")
                            if packet is not None:
                                seq = (seq + 1) & 0xFFFF
                                ack_state["wire_seq"] = seq
                                window.sent(seq, sample=False)
                                patch_pending = True
                                yield packet
                            continue
                        if n_bytes < 0:
                            fails += 1
                            if fails >= 5:
                                break
                            time.sleep(0.04)
                            continue
                        fails = 0
                        bands = None
                        if patch_pending and window is not None:
                            if not window.wait(stop_event, drain=True):
                                break
                            patch_pending = False
                        # Bit 4 reflects actual NVENC 4:4:4, not a client preference.
                        if allow_refine and nv_info.flags & 0x10:
                            next_refine = max(time.monotonic() + 0.35, last_refine + 2.0)
                        else:
                            next_refine = float("inf")
                        is_key = bool(nv_info.flags & 1)
                        seq = (seq + 1) & 0xFFFF
                        register(is_key, n_bytes + 25)
                        pts_ms = int((time.monotonic() - t_epoch) * 1000.0)
                        cur_x, cur_y = rc._win_get_cursor_pos()
                        if (seq % 2) == 1 or is_key:
                            last_cur_flags = rc.get_cursor_shape_flags()
                        yield encode_h264_packet(
                            seq=seq, is_key=is_key, pts_ms=pts_ms,
                            full_w=int(nv_info.mon_w or out_w), full_h=int(nv_info.mon_h or out_h),
                            mon_left=int(nv_info.mon_left), mon_top=int(nv_info.mon_top),
                            mon_w=int(nv_info.mon_w or mon_w), mon_h=int(nv_info.mon_h or mon_h),
                            cur_x=cur_x, cur_y=cur_y, mon_count=mon_count,
                            au_bytes=ctypes.string_at(nv_buf, n_bytes), cursor_flags=last_cur_flags,
                            adaptive_level=window.level if active_level is not None else None,
                        )
                        now_m = time.monotonic()
                        if last_emit > 0.0 and (now_m - last_emit) < min_iv:
                            time.sleep(min_iv - (now_m - last_emit))
                        last_emit = time.monotonic()
                finally:
                    nv_dll.chimera_nvenc_close(nv_h)
                if patch_pending and window is not None and not window.wait(stop_event, drain=True):
                    return
                if fails >= 5:
                    failures += 1
                    if failures >= 2:
                        return
                    stop_event.wait(0.25)
                continue

        # Only probe the FFmpeg GPU encoders if the native path cannot serve
        # this configuration. A native capture also works without ffmpeg.exe.
        ffmpeg_exe = find_ffmpeg_exe()
        if not ffmpeg_exe:
            return
        profile_key = (chroma444, use_secure_pipe)
        if profile_key not in encoders:
            encoders[profile_key] = _capture_encoders(ffmpeg_exe, chroma444, use_secure_pipe)
        candidates = encoders[profile_key]
        encoder = candidates[0]
        is_hw_enc = encoder in ("h264_nvenc", "h264_mf")
        zero_copy_d3d11 = (
            not use_secure_pipe and mon_i >= 1 and is_hw_enc and not chroma444
            and out_w == mon_w and out_h == mon_h
        )
        if use_secure_pipe:
            # Windows Lock Screen / Winlogon / UAC: pipe BGRX frames from SYSTEM Secure Desktop helper!
            sd_fps = max(10, min(fps, 25))
            input_args = [
                "-f", "rawvideo", "-pix_fmt", "bgr0",
                "-s", f"{out_w}x{out_h}", "-r", str(sd_fps),
                "-i", "pipe:0",
                "-vf", f"format={'nv12' if is_hw_enc else 'yuv420p'}",
            ]
        elif mon_i >= 1:
            out_idx = max(0, mon_i - 1)
            if zero_copy_d3d11:
                # 100% Zero-Copy GPU VRAM pipeline: D3D11 ddagrab texture -> NVENC / NVIDIA MFT silicon directly!
                # 0 MB/s PCIe download, 0 ms CPU color conversion, ~0.5% host CPU at 1080p 60 FPS!
                input_args = ["-filter_complex", f"ddagrab=output_idx={out_idx}:framerate={fps}:draw_mouse={draw_cur}"]
            else:
                if chroma444 and encoder in ("h264_nvenc", "libx264"):
                    vf_base = f"ddagrab=output_idx={out_idx}:framerate={fps}:draw_mouse={draw_cur},hwdownload,format=bgra{scale_chain}"
                    input_args = [
                        "-filter_threads", "4", "-filter_complex_threads", "4",
                        "-filter_complex", f"{vf_base},scale=out_color_matrix=bt709:out_range=pc,format=yuv444p",
                        "-color_range", "pc", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                    ]
                else:
                    vf_base = f"ddagrab=output_idx={out_idx}:framerate={fps}:draw_mouse={draw_cur},hwdownload,format=bgra{scale_chain}"
                    input_args = [
                        "-filter_threads", "4", "-filter_complex_threads", "4",
                        "-filter_complex", f"{vf_base},format={'nv12' if is_hw_enc else 'yuv420p'}",
                    ]
        else:
            # Dual/all monitor via gdigrab
            if chroma444 and encoder in ("h264_nvenc", "libx264"):
                g_vf = f"scale={out_w}:{out_h}:flags=lanczos:out_color_matrix=bt709:out_range=pc,format=yuv444p"
                g_col = ["-color_range", "pc", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
            else:
                g_vf = f"scale={out_w}:{out_h}:flags=fast_bilinear,format={'nv12' if is_hw_enc else 'yuv420p'}"
                g_col = []
            input_args = [
                "-filter_threads", "4",
                "-f", "gdigrab", "-framerate", str(min(fps, 30)),
                "-draw_mouse", str(draw_cur),
                "-offset_x", str(left), "-offset_y", str(top),
                "-video_size", f"{mon_w}x{mon_h}", "-i", "desktop",
                "-vf", g_vf, *g_col,
            ]

        vbv_max = bitrate_k
        vbv_buf = max(350, bitrate_k // 3)
        crf_val = 15 if bitrate_k >= 8000 else (17 if bitrate_k >= 4500 else 20)
        gop = max(30, min(fps, 60))
        if encoder == "h264_nvenc":
            nv_prof = ["-profile:v", "high444p"] if chroma444 else ["-profile:v", "high"]
            enc_args = [
                "-c:v", "h264_nvenc", "-preset", "p3", "-tune", "ull",
                *nv_prof, "-zerolatency", "1", "-delay", "0",
                "-rc-lookahead", "0", "-no-scenecut", "1",
                "-forced-idr", "1", "-spatial-aq", "1", "-aq-strength", "8",
                "-rc", "vbr", "-cq", str(12 if chroma444 and bitrate_k >= 8000 else crf_val), "-qmin", "10", "-qmax", ("20" if chroma444 else "22"),
                "-bf", "0", "-g", str(gop),
                "-b:v", "0", "-maxrate", f"{vbv_max}k",
                "-bufsize", f"{vbv_buf}k",
            ]
        elif encoder == "h264_mf":
            # Windows Media Foundation Hardware Silicon MFT (zero-copy D3D11 -> High Profile CABAC, 0 B-frames)
            enc_args = [
                "-c:v", "h264_mf", "-hw_encoding", "1",
                "-scenario", "display_remoting", "-rate_control", "ld_vbr",
                "-quality", "90", "-profile:v", "100",
                "-bf", "0", "-g", str(gop),
                "-b:v", f"{bitrate_k}k", "-maxrate", f"{vbv_max}k",
            ]
        else:
            if chroma444:
                xp444 = (
                    "aud=1:repeat-headers=1:slices=4:sliced-threads=1:"
                    "rc-lookahead=0:sync-lookahead=0:bframes=0:scenecut=0:deblock=-1,-1:"
                    f"fullrange=on:colormatrix=bt709:colorprim=bt709:transfer=bt709:"
                    f"vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}"
                )
                enc_args = [
                    "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                    "-profile:v", "high444",
                    "-threads", "4", "-bf", "0", "-g", str(max(60, fps * 2)),
                    "-crf", str(14 if bitrate_k >= 8000 else crf_val),
                    "-x264-params", xp444,
                ]
            else:
                enc_args = [
                    "-c:v", "libx264", "-preset", "superfast", "-tune", "zerolatency",
                    "-profile:v", "high",
                    "-threads", "4", "-bf", "0", "-g", str(gop), "-crf", str(crf_val + 2),
                    "-x264-params", (
                        f"aud=1:repeat-headers=1:slices=4:sliced-threads=1:"
                        f"rc-lookahead=0:sync-lookahead=0:bframes=0:"
                        f"scenecut=0:deblock=-1,-1:"
                        f"vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}"
                    ),
                ]

        cmd = [
            ffmpeg_exe, "-hide_banner", "-loglevel", "error",
            "-fflags", "+flush_packets", "-flags", "low_delay",
            *input_args,
            *enc_args,
            "-flush_packets", "1", "-max_delay", "0", "-muxdelay", "0", "-muxpreload", "0",
            "-f", "flv", "-flvflags", "no_duration_filesize", "pipe:1",
        ]
        # CREATE_NO_WINDOW (0x08000000) | ABOVE_NORMAL_PRIORITY_CLASS (0x00008000)
        cflags = (0x08000000 | 0x00008000) if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=(subprocess.PIPE if use_secure_pipe else subprocess.DEVNULL),
            bufsize=0,
            creationflags=cflags,
        )
        local_stop = threading.Event()
        wait_for_key = True
        last_cur_flags = 0

        if use_secure_pipe:
            def _feed_secure_pipe() -> None:
                from . import win_secure_desktop as _wsd_p

                interval = 1.0 / max(10.0, min(25.0, float(fps)))
                expected_len = out_w * out_h * 4
                try:
                    assert proc.stdin is not None
                    while not stop_event.is_set() and not local_stop.is_set():
                        tf = time.monotonic()
                        res_f = _wsd_p.get_client().capture_frame(
                            monitor=mon_i,
                            max_width=out_w,
                            out_w=out_w,
                            out_h=out_h,
                            draw_cursor=bool(draw_cur),
                            raw_bgra=True,
                        )
                        if res_f is not None and res_f[0].get("ok") and len(res_f[1]) == expected_len:
                            try:
                                proc.stdin.write(res_f[1])
                                proc.stdin.flush()
                            except OSError:
                                break
                        dt = time.monotonic() - tf
                        if dt < interval:
                            time.sleep(interval - dt)
                finally:
                    local_stop.set()
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                    except Exception:
                        pass

            threading.Thread(target=_feed_secure_pipe, name="chimera-h264-secdesk", daemon=True).start()

        startup_deadline = time.monotonic() + 4.0

        def _watch_cfg() -> None:
            tick = 0
            while not stop_event.is_set() and not local_stop.wait(0.06):
                tick += 1
                now_sig = (
                    int(cfg_box.get("monitor", 1)),
                    1 if bool(cfg_box.get("cursor", False)) else 0,
                    profile(),
                )
                sd_flip = False
                if (tick % 4) == 0:
                    try:
                        from . import win_secure_desktop as _wsd_w

                        want_sd = _wsd_w.should_use_secure_helper("capture")
                        if want_sd != use_secure_pipe:
                            if not want_sd or _wsd_w.get_client().status().get("live"):
                                sd_flip = True
                    except Exception:
                        pass
                changed = now_sig != cur_cfg_sig or cfg_box.get("force_full") or sd_flip
                stalled = len(candidates) > 1 and wait_for_key and time.monotonic() >= startup_deadline
                if changed or stalled:
                    # A requested reconfiguration keeps this encoder eligible.
                    # A first-frame timeout follows the failed-encoder path.
                    if changed:
                        local_stop.set()
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    return
            if stop_event.is_set():
                try:
                    proc.terminate()
                except Exception:
                    pass

        watcher = threading.Thread(target=_watch_cfg, daemon=True)
        watcher.start()
        try:
            assert proc.stdout is not None
            for au, is_key in iter_flv_h264_access_units(proc.stdout, stop_event):
                if stop_event.is_set() or local_stop.is_set():
                    break
                if wait_for_key and not is_key:
                    continue
                if is_key:
                    wait_for_key = False
                # Do not drop dependent slices or manufacture an ACK. If the
                # viewer was blocked, restart at a fresh IDR instead of draining
                # stale frames from the FFmpeg pipe.
                before = time.perf_counter()
                if window is not None and not window.wait(stop_event):
                    break
                if local_stop.is_set() or time.perf_counter() - before > 0.25:
                    local_stop.set()
                    break
                failures = 0
                seq = (seq + 1) & 0xFFFF
                register(is_key, len(au) + 25)
                pts_ms = int((time.monotonic() - t_epoch) * 1000.0)
                cur_x, cur_y = rc._win_get_cursor_pos()
                if (seq % 2) == 1 or is_key:
                    last_cur_flags = rc.get_cursor_shape_flags()
                yield encode_h264_packet(
                    seq=seq, is_key=is_key, pts_ms=pts_ms,
                    full_w=out_w, full_h=out_h,
                    mon_left=left, mon_top=top, mon_w=mon_w, mon_h=mon_h,
                    cur_x=cur_x, cur_y=cur_y, mon_count=mon_count,
                    au_bytes=au, cursor_flags=last_cur_flags,
                    adaptive_level=active_level,
                )
        finally:
            unexpected_eof = not stop_event.is_set() and not local_stop.is_set()
            local_stop.set()
            try:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.5)
            watcher.join(timeout=0.3)
            if proc.stdout is not None:
                proc.stdout.close()
        if unexpected_eof:
            if wait_for_key and len(candidates) > 1:
                # Nothing from this attempt has reached the viewer. Preserve
                # sequence, credits and calibration, then try the next backend.
                encoders[profile_key] = candidates[1:]
                continue
            failures += 1
            if failures >= 2:
                return
            stop_event.wait(0.25)
    finally:
        with _SESSIONS_LOCK:
            _ACTIVE_SESSIONS[:] = [r for r in _ACTIVE_SESSIONS if r is not sess_rec and not r["stop"].is_set()]
