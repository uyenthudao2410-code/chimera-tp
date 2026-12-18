"""CHIMERA Direct P2P WebRTC UDP Bridge (`chimera-rtc` Go/Pion sidecar manager).

Lazy-spawns the standalone `chimera-rtc` binary ONLY when a browser requests `/remote/rtc/offer`,
keeping daemon RSS at 0 bytes when idle. Builds the exact zero-copy D3D11 GPU H.264 command
(`h264_nvenc` / `h264_mf` on Windows; fallback on Linux) and Opus 10ms audio command so all
real-time video, audio, and `<2ms` unordered UDP mouse input flow DIRECTLY 1-hop P2P over Tailscale!
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any

from . import h264_stream as hs
from . import remote_control as rc

_LOCK = threading.Lock()
_PROC: subprocess.Popen[str] | None = None
_PORT: int = 0
_HEVC_CACHE_LOCK = threading.Lock()
_HEVC_ENC_CACHE: dict[str, str] = {}


def pick_best_windows_hevc_encoder(ffmpeg_exe: str) -> str:
    """Probe hardware HEVC/H.265 encoder once and cache (`hevc_nvenc` on Turing+; empty string if unsupported)."""
    with _HEVC_CACHE_LOCK:
        if ffmpeg_exe in _HEVC_ENC_CACHE:
            return _HEVC_ENC_CACHE[ffmpeg_exe]
    chosen = ""
    if os.name == "nt":
        # Only test hardware encoders (software libx265 is too slow for real-time 60-120 FPS desktop)
        cflags = 0x08000000
        for cand, extra in (
            ("hevc_nvenc", ["-preset", "p3", "-tune", "ull", "-rc", "vbr", "-cq", "18"]),
            ("hevc_mf", ["-hw_encoding", "1", "-scenario", "display_remoting"]),
        ):
            try:
                r = subprocess.run(
                    [
                        ffmpeg_exe, "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.1",
                        "-pix_fmt", "nv12", "-c:v", cand, *extra,
                        "-f", "null", "-",
                    ],
                    capture_output=True, timeout=4.5, creationflags=cflags,
                )
                if r.returncode == 0:
                    chosen = cand
                    break
            except Exception:
                pass
    with _HEVC_CACHE_LOCK:
        _HEVC_ENC_CACHE[ffmpeg_exe] = chosen
    return chosen


def _persistent_rtc_bin_path() -> Path:
    exe_name = "chimera-rtc.exe" if os.name == "nt" else "chimera-rtc"
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "chimera" / "bin" / exe_name
    return Path.home() / ".local" / "share" / "chimera" / "bin" / exe_name


def _file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _persistent_nvenc_dll_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return base / "chimera" / "bin" / "chimera_nvenc.dll"


def find_nvenc_dll() -> str | None:
    """Locate `chimera_nvenc.dll` and mirror it alongside persistent `chimera-rtc.exe`."""
    if os.name != "nt":
        return None
    here = Path(__file__).resolve()
    pkg_root = here.parents[1]
    repo_root = here.parents[2]
    bundled: Path | None = None
    for c in (
        pkg_root / "_bin" / "chimera_nvenc.dll",
        repo_root / "_bin" / "chimera_nvenc.dll",
        repo_root / "native" / "chimera_nvenc" / "chimera_nvenc.dll",
    ):
        if c.is_file():
            bundled = c
            break
    stable = _persistent_nvenc_dll_path()
    if bundled is not None:
        try:
            need_sync = (not stable.is_file()) or (stable.stat().st_size != bundled.stat().st_size)
            if not need_sync and _file_sha256(stable) != _file_sha256(bundled):
                need_sync = True
            if need_sync:
                stable.parent.mkdir(parents=True, exist_ok=True)
                tmp = stable.with_name(f".{stable.name}.{os.getpid()}.tmp")
                shutil.copy2(bundled, tmp)
                try:
                    os.replace(tmp, stable)
                except OSError:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                    return str(bundled)
            if stable.is_file():
                return str(stable)
        except Exception:
            return str(bundled)
        return str(bundled)
    return str(stable) if stable.is_file() else None


def find_rtc_binary() -> str | None:
    """Locate `chimera-rtc` and mirror into a fixed OS-local bin path so Windows Firewall stays approved across releases."""
    find_nvenc_dll()
    exe_name = "chimera-rtc.exe" if os.name == "nt" else "chimera-rtc"
    here = Path(__file__).resolve()
    pkg_root = here.parents[1]  # chimera_tp/
    repo_root = here.parents[2]
    bundled_candidates = [
        pkg_root / "_bin" / exe_name,
        repo_root / "_bin" / exe_name,
        repo_root / "native" / "chimera_rtc" / exe_name,
    ]
    bundled: Path | None = None
    for c in bundled_candidates:
        if c.is_file():
            bundled = c
            break

    stable = _persistent_rtc_bin_path()
    if bundled is not None:
        try:
            need_sync = (not stable.is_file()) or (stable.stat().st_size != bundled.stat().st_size)
            if not need_sync and _file_sha256(stable) != _file_sha256(bundled):
                need_sync = True
            if need_sync:
                stable.parent.mkdir(parents=True, exist_ok=True)
                tmp = stable.with_name(f".{stable.name}.{os.getpid()}.tmp")
                shutil.copy2(bundled, tmp)
                try:
                    os.replace(tmp, stable)
                except OSError:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                    return str(bundled)
            if stable.is_file():
                return str(stable)
        except Exception:
            return str(bundled)
        return str(bundled)

    if stable.is_file():
        return str(stable)
    return None


def _get_windows_monitor_hz(monitor: int = 1) -> int:
    """Read Windows display refresh rate (Hz) via EnumDisplaySettingsW (exact DEVMODEW byte offset 184)."""
    if os.name != "nt":
        return 60
    try:
        import struct
        buf = ctypes.create_string_buffer(220)
        struct.pack_into("<H", buf, 68, 220)  # dmSize = sizeof(DEVMODEW)
        dev_name = f"\\\\.\\DISPLAY{max(1, int(monitor))}" if monitor >= 1 else None
        ok = ctypes.windll.user32.EnumDisplaySettingsW(dev_name, -1, buf)
        if not ok and dev_name is not None:
            ok = ctypes.windll.user32.EnumDisplaySettingsW(None, -1, buf)
        hz = int(struct.unpack_from("<I", buf, 184)[0]) if ok else 60
        return hz if 24 <= hz <= 240 else 60
    except Exception:
        return 60


def _ensure_sidecar() -> int:
    global _PROC, _PORT
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None and _PORT > 0:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{_PORT}/health", timeout=1.2) as r:
                    if r.status == 200:
                        return _PORT
            except Exception:
                pass
        if _PROC is not None:
            try:
                _PROC.terminate()
            except Exception:
                pass
            _PROC = None
            _PORT = 0

        bin_path = find_rtc_binary()
        if not bin_path:
            raise RuntimeError("chimera_rtc_binary_missing")
        cflags = (0x08000000 | 0x00008000) if os.name == "nt" else 0
        proc = subprocess.Popen(
            [bin_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            creationflags=cflags,
        )
        t0 = time.monotonic()
        port = 0
        assert proc.stdout is not None
        while time.monotonic() - t0 < 5.0:
            line = proc.stdout.readline()
            if not line:
                break
            if "CHIMERA_RTC_READY" in line and "port=" in line:
                try:
                    port = int(line.split("port=", 1)[1].strip().split()[0])
                    break
                except Exception:
                    pass
        if port <= 0:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError("chimera_rtc_boot_timeout")
        _PROC = proc
        _PORT = port
        return port


def _build_windows_rtc_video_cmd(
    *,
    monitor: int,
    fps: int,
    bitrate_k: int,
    max_width: int,
    draw_cursor: bool,
    prefer_hevc: bool = False,
) -> tuple[list[str], str, tuple[int, int, int, int, int]]:
    ffmpeg_exe = hs.find_ffmpeg_exe()
    if not ffmpeg_exe:
        raise RuntimeError("ffmpeg_unavailable")
    encoder = ""
    if prefer_hevc:
        encoder = pick_best_windows_hevc_encoder(ffmpeg_exe)
    if not encoder:
        encoder = hs.pick_best_windows_encoder(ffmpeg_exe)
    left, top, mon_w, mon_h, mon_count = rc._resolve_monitor_rect(monitor)
    out_w = max(320, min(mon_w, max_width) & ~1)
    out_h = max(240, int(round(mon_h * (out_w / max(1, mon_w)))) & ~1)
    draw_cur = 1 if draw_cursor else 0

    # Honor requested FPS directly (virtual/RDP displays can report 32Hz in DEVMODEW while GPU still captures 120 FPS!)
    eff_fps = max(15, min(144, int(fps))) if monitor >= 1 else max(15, min(int(fps), 30))

    is_hw = encoder in ("hevc_nvenc", "hevc_mf", "h264_nvenc", "h264_mf")
    zero_copy = (monitor >= 1) and is_hw and (out_w == mon_w and out_h == mon_h)
    scale_chain = f",scale={out_w}:{out_h}:flags=lanczos" if (out_w != mon_w or out_h != mon_h) else ""
    if monitor >= 1:
        out_idx = max(0, monitor - 1)
        if zero_copy:
            input_args = ["-filter_complex", f"ddagrab=output_idx={out_idx}:framerate={eff_fps}:draw_mouse={draw_cur}"]
        else:
            vf_base = f"ddagrab=output_idx={out_idx}:framerate={eff_fps}:draw_mouse={draw_cur},hwdownload,format=bgra{scale_chain}"
            input_args = [
                "-filter_threads", "4", "-filter_complex_threads", "4",
                "-filter_complex", f"{vf_base},format={'nv12' if is_hw else 'yuv420p'}",
            ]
    else:
        input_args = [
            "-filter_threads", "4",
            "-f", "gdigrab", "-framerate", str(min(eff_fps, 30)),
            "-draw_mouse", str(draw_cur),
            "-offset_x", str(left), "-offset_y", str(top),
            "-video_size", f"{mon_w}x{mon_h}", "-i", "desktop",
            "-vf", f"scale={out_w}:{out_h}:flags=lanczos,format={'nv12' if is_hw else 'yuv420p'}",
        ]

    # v64a PHANTOM-SURFACE: Tight 0.75-1.0s periodic hardware IDR + generous VBV (br//2) so fast scrolling NEVER starves into blocks!
    br = max(2400, min(28000, int(bitrate_k)))
    vbv_max = max(4000, int(br * 1.35))
    vbv_buf = max(1200, br // 2)
    cq_val = 14 if br >= 8000 else (16 if br >= 4500 else 19)
    gop = max(30, min(eff_fps, 60))
    if encoder == "hevc_nvenc":
        enc_args = [
            "-c:v", "hevc_nvenc", "-preset", "p3", "-tune", "ull",
            "-profile:v", "main", "-zerolatency", "1", "-delay", "0",
            "-rc-lookahead", "0", "-no-scenecut", "1",
            "-aud", "1", "-forced-idr", "1", "-spatial-aq", "1", "-aq-strength", "8",
            "-rc", "vbr", "-cq", str(cq_val), "-qmin", "10", "-qmax", "22",
            "-bf", "0", "-g", str(gop),
            "-b:v", "0", "-maxrate", f"{vbv_max}k", "-bufsize", f"{vbv_buf}k",
            "-bsf:v", "dump_extra=freq=keyframe",
        ]
    elif encoder == "hevc_mf":
        enc_args = [
            "-c:v", "hevc_mf", "-hw_encoding", "1",
            "-scenario", "display_remoting", "-rate_control", "ld_vbr",
            "-quality", "90", "-bf", "0", "-g", str(gop),
            "-b:v", f"{br}k", "-maxrate", f"{vbv_max}k",
            "-bsf:v", "dump_extra=freq=keyframe",
        ]
    elif encoder == "h264_nvenc":
        enc_args = [
            "-c:v", "h264_nvenc", "-preset", "p3", "-tune", "ull",
            "-profile:v", "high", "-zerolatency", "1", "-delay", "0",
            "-rc-lookahead", "0", "-no-scenecut", "1",
            "-aud", "1", "-forced-idr", "1", "-spatial-aq", "1", "-aq-strength", "8",
            "-rc", "vbr", "-cq", str(cq_val), "-qmin", "10", "-qmax", "22",
            "-bf", "0", "-g", str(gop),
            "-b:v", "0", "-maxrate", f"{vbv_max}k", "-bufsize", f"{vbv_buf}k",
            "-bsf:v", "dump_extra=freq=keyframe",
        ]
    elif encoder == "h264_mf":
        # MediaFoundation accepts numeric FF_PROFILE_H264_HIGH (100) -> verified 64002a CABAC + 8x8 DCT!
        enc_args = [
            "-c:v", "h264_mf", "-hw_encoding", "1",
            "-scenario", "display_remoting", "-rate_control", "ld_vbr",
            "-quality", "90", "-profile:v", "100",
            "-bf", "0", "-g", str(gop),
            "-b:v", f"{br}k", "-maxrate", f"{vbv_max}k",
            "-bsf:v", "dump_extra=freq=keyframe",
        ]
    else:
        enc_args = [
            "-c:v", "libx264", "-preset", "superfast", "-tune", "zerolatency",
            "-profile:v", "high", "-level", "4.2",
            "-threads", "4", "-bf", "0", "-g", str(gop), "-crf", str(cq_val + 2),
            "-x264-params", (
                f"aud=1:repeat-headers=1:slices=4:sliced-threads=1:"
                f"rc-lookahead=0:sync-lookahead=0:bframes=0:"
                f"scenecut=0:deblock=0,0:"
                f"vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}"
            ),
        ]

    cmd = [
        ffmpeg_exe, "-hide_banner", "-loglevel", "error",
        "-fflags", "nobuffer", "-flags", "low_delay",
        *input_args,
        *enc_args,
        "-flush_packets", "1", "-max_delay", "0",
        "-f", "rtp", "rtp://127.0.0.1:{RTP_PORT}?pkt_size=1200",
    ]
    return cmd, encoder, (left, top, mon_w, mon_h, mon_count)


def rtc_status() -> dict[str, Any]:
    bin_path = find_rtc_binary()
    return {
        "ok": bool(bin_path),
        "available": bool(bin_path),
        "binary": bin_path,
        "running": bool(_PROC is not None and _PROC.poll() is None and _PORT > 0),
        "port": _PORT if (_PROC is not None and _PROC.poll() is None) else 0,
        "platform": os.name,
    }


def handle_rtc_offer(payload: dict[str, Any]) -> dict[str, Any]:
    """Process a WebRTC SDP offer on the target node and return direct P2P UDP SDP answer."""
    if os.name != "nt":
        # Linux desktop uses Wayland Mutter worker over WebCodecs WS cleanly; return graceful fallback
        return {"ok": False, "error": "rtc_windows_primary_use_ws"}
    sdp = str(payload.get("sdp") or "")
    if not sdp:
        return {"ok": False, "error": "missing_sdp"}
    try:
        port = _ensure_sidecar()
        mon = int(payload.get("monitor") or 1)
        fps = max(15, min(144, int(round(float(payload.get("fps") or 60)))))
        br = max(2400, min(28000, int(payload.get("bitrate_kbps") or 12000)))
        max_w = max(640, min(2560, int(payload.get("max_width") or 1920)))
        audio_on = bool(payload.get("audio", False))
        draw_cur = bool(payload.get("cursor", False))
        codec_pref = str(payload.get("codec") or "auto").strip().lower()
        sdp_has_h265 = "h265/90000" in sdp.lower()
        want_hevc = (codec_pref in ("auto", "hevc", "h265")) and sdp_has_h265

        vcmd, encoder, (ml, mt, mw, mh, mc) = _build_windows_rtc_video_cmd(
            monitor=mon, fps=fps, bitrate_k=br, max_width=max_w, draw_cursor=draw_cur,
            prefer_hevc=want_hevc,
        )
        wire_codec = "hevc" if encoder.startswith("hevc_") else "h264"
        acmd = [sys.executable, "-m", "chimera_tp.platform.audio_stream", "--stdout-opus", "--bitrate", "96"]
        local_port = int(os.environ.get("CHIMERA_DASHBOARD_PORT", "9780"))
        req_body = json.dumps({
            "sdp": sdp,
            "type": str(payload.get("type") or "offer"),
            "video_cmd": vcmd,
            "audio_cmd": acmd,
            "audio": audio_on,
            "fps": fps,
            "bitrate_kbps": br,
            "codec": wire_codec,
            "monitor": mon,
            "draw_cursor": draw_cur,
            "use_native_nvenc": bool(mon >= 1 and not draw_cur and find_nvenc_dll()),
            "mon_left": ml,
            "mon_top": mt,
            "mon_w": mw,
            "mon_h": mh,
            "mon_count": mc,
            "input_url": f"http://127.0.0.1:{local_port}/remote/input?local=1",
            "encoder": encoder,
        }).encode("utf-8")

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/offer",
            data=req_body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=8.0) as r:
            ans = json.loads(r.read().decode("utf-8"))
        if isinstance(ans, dict):
            ans.setdefault("mon_rect", {"left": ml, "top": mt, "width": mw, "height": mh, "count": mc})
        return ans
    except Exception as exc:
        return {"ok": False, "error": f"rtc_offer_failed:{str(exc)[:140]}"}
