"""CHIMERA Direct P2P WebRTC UDP Bridge (`chimera-rtc` Go/Pion sidecar manager).

Lazy-spawns the standalone `chimera-rtc` binary ONLY when a browser requests `/remote/rtc/offer`,
keeping daemon RSS at 0 bytes when idle. Builds the exact zero-copy D3D11 GPU H.264 command
(`h264_nvenc` / `h264_mf` on Windows; fallback on Linux) and Opus 10ms audio command so all
real-time video, audio, and `<2ms` unordered UDP mouse input flow DIRECTLY 1-hop P2P over Tailscale!
"""

from __future__ import annotations

import json
import os
from pathlib import Path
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


def find_rtc_binary() -> str | None:
    exe_name = "chimera-rtc.exe" if os.name == "nt" else "chimera-rtc"
    here = Path(__file__).resolve()
    pkg_root = here.parents[1]  # chimera_tp/
    repo_root = here.parents[2]
    candidates = [
        pkg_root / "_bin" / exe_name,
        repo_root / "_bin" / exe_name,
        repo_root / "native" / "chimera_rtc" / exe_name,
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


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
) -> tuple[list[str], str, tuple[int, int, int, int, int]]:
    ffmpeg_exe = hs.find_ffmpeg_exe()
    if not ffmpeg_exe:
        raise RuntimeError("ffmpeg_unavailable")
    encoder = hs.pick_best_windows_encoder(ffmpeg_exe)
    left, top, mon_w, mon_h, mon_count = rc._resolve_monitor_rect(monitor)
    out_w = max(320, min(mon_w, max_width) & ~1)
    out_h = max(240, int(round(mon_h * (out_w / max(1, mon_w)))) & ~1)
    draw_cur = 1 if draw_cursor else 0

    is_hw = encoder in ("h264_nvenc", "h264_mf")
    zero_copy = (monitor >= 1) and is_hw and (out_w == mon_w and out_h == mon_h)
    scale_chain = f",scale={out_w}:{out_h}:flags=fast_bilinear" if (out_w != mon_w or out_h != mon_h) else ""
    if monitor >= 1:
        out_idx = max(0, monitor - 1)
        if zero_copy:
            input_args = ["-filter_complex", f"ddagrab=output_idx={out_idx}:framerate={fps}:draw_mouse={draw_cur}"]
        else:
            vf_base = f"ddagrab=output_idx={out_idx}:framerate={fps}:draw_mouse={draw_cur},hwdownload,format=bgra{scale_chain}"
            input_args = [
                "-filter_threads", "4", "-filter_complex_threads", "4",
                "-filter_complex", f"{vf_base},format={'nv12' if is_hw else 'yuv420p'}",
            ]
    else:
        input_args = [
            "-filter_threads", "4",
            "-f", "gdigrab", "-framerate", str(min(fps, 30)),
            "-draw_mouse", str(draw_cur),
            "-offset_x", str(left), "-offset_y", str(top),
            "-video_size", f"{mon_w}x{mon_h}", "-i", "desktop",
            "-vf", f"scale={out_w}:{out_h}:flags=fast_bilinear,format={'nv12' if is_hw else 'yuv420p'}",
        ]

    # Direct 1-hop UDP handles up to 24 Mbps @ 120-144 FPS with zero TCP bufferbloat!
    br = max(1200, min(24000, int(bitrate_k)))
    vbv_max = max(1500, int(br * 1.15))
    vbv_buf = max(320, br // 6)
    crf_val = 20 if br >= 8000 else (22 if br >= 4500 else 25)
    if encoder == "h264_nvenc":
        enc_args = [
            "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull",
            "-profile:v", "baseline", "-zerolatency", "1", "-delay", "0",
            "-rc-lookahead", "0", "-no-scenecut", "1",
            "-aud", "1", "-forced-idr", "1", "-spatial-aq", "0",
            "-rc", "vbr", "-cq", str(crf_val), "-bf", "0", "-intra-refresh", "1", "-g", str(fps * 3),
            "-b:v", "0", "-maxrate", f"{vbv_max}k", "-bufsize", f"{vbv_buf}k",
            "-bsf:v", "dump_extra=freq=keyframe",
        ]
    elif encoder == "h264_mf":
        enc_args = [
            "-c:v", "h264_mf", "-hw_encoding", "1",
            "-scenario", "display_remoting", "-rate_control", "ld_vbr",
            "-bf", "0", "-g", str(fps * 3),
            "-b:v", f"{br}k", "-maxrate", f"{vbv_max}k",
            "-bsf:v", "dump_extra=freq=keyframe",
        ]
    else:
        enc_args = [
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-profile:v", "baseline", "-level", "4.2",
            "-threads", "4", "-bf", "0", "-g", str(fps * 3), "-crf", str(crf_val),
            "-x264-params", (
                f"aud=1:repeat-headers=1:slices=4:sliced-threads=1:"
                f"rc-lookahead=0:sync-lookahead=0:bframes=0:"
                f"intra-refresh=1:scenecut=0:aq-mode=0:deblock=0:"
                f"vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}"
            ),
        ]

    cmd = [
        ffmpeg_exe, "-hide_banner", "-loglevel", "error",
        "-fflags", "nobuffer", "-flags", "low_delay",
        *input_args,
        *enc_args,
        "-flush_packets", "1", "-avioflags", "direct", "-max_delay", "0",
        "-f", "h264", "pipe:1",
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
        br = max(1200, min(24000, int(payload.get("bitrate_kbps") or 8000)))
        max_w = max(640, min(2560, int(payload.get("max_width") or 1920)))
        audio_on = bool(payload.get("audio", False))
        draw_cur = bool(payload.get("cursor", False))

        vcmd, encoder, (ml, mt, mw, mh, mc) = _build_windows_rtc_video_cmd(
            monitor=mon, fps=fps, bitrate_k=br, max_width=max_w, draw_cursor=draw_cur,
        )
        acmd = [sys.executable, "-m", "chimera_tp.platform.audio_stream", "--stdout-opus", "--bitrate", "96"]
        local_port = int(os.environ.get("CHIMERA_DASHBOARD_PORT", "9780"))
        req_body = json.dumps({
            "sdp": sdp,
            "type": str(payload.get("type") or "offer"),
            "video_cmd": vcmd,
            "audio_cmd": acmd,
            "audio": audio_on,
            "fps": fps,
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
