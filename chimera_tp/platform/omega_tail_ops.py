"""CHIMERA v56 OMEGA-TAIL Operations (Lazy-Loaded, 100% Stdlib + Native Win32/Linux).

Provides 4 zero-bloat remote infrastructure capabilities inspired by TailRemote & UU-ProMax:
  1. Chimera Awake (`set_awake`, `get_awake_status`): scheduled anti-sleep via Win32
     `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` (or Linux `systemd-inhibit`),
     optionally paired with physical `monitor_off` (`SC_MONITORPOWER=2`).
  2. Network & GPU Bottleneck Doctor (`run_net_doctor`): zero-bloat probe of Tailscale Direct vs
     DERP relay path, hardware HEVC/H.264 encoders, NIC Power-Saving / EEE status, Virtual
     Display Driver (VDD) presence, and Admin/SYSTEM Lock-UAC helper readiness.
  3. Host Speaker Privacy Mute (`set_host_mute`): toggles physical host speaker mute cleanly
     (Windows `WM_APPCOMMAND` / `SendInput(VK_VOLUME_MUTE)` state-aware or PowerShell CoreAudio,
     Linux `pactl`/`wpctl`) so late-night remote audio/video never blasts room speakers.
  4. Virtual Display & Client-Aspect Manager (`vdisplay_status`, `vdisplay_apply`,
     `vdisplay_restore`): detects installed Windows VDD (`MttVDD`, `VirtualDisplayDriver`,
     `SudoVDA`, `ParsecVDA`, `MuMuPlayer`) and dynamically switches active display resolution
     to match mobile/client aspect ratio via `ChangeDisplaySettingsExW` with automatic
     auto-revert watchdog so a monitor is NEVER left stuck!
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import struct
import subprocess
import threading
import time
from typing import Any

# ---------------------------------------------------------------------------
# 1) Chimera Awake — Scheduled Anti-Sleep (PowerToys Awake built into CHIMERA)
# ---------------------------------------------------------------------------
_AWAKE_LOCK = threading.RLock()
_AWAKE_STATE: dict[str, Any] = {
    "active": False,
    "mode": "off",  # off | timed | indefinite
    "expires_at": 0.0,
    "keep_display_on": False,
    "started_at": 0.0,
}
_AWAKE_STOP: threading.Event | None = None
_AWAKE_THREAD: threading.Thread | None = None
_AWAKE_LINUX_PROC: subprocess.Popen[bytes] | None = None

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002


def _awake_worker(stop_ev: threading.Event, expires_at: float, keep_display: bool) -> None:
    global _AWAKE_LINUX_PROC
    if os.name == "nt":
        flags = _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | (_ES_DISPLAY_REQUIRED if keep_display else 0)
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass
        try:
            while not stop_ev.is_set():
                if expires_at > 0 and time.time() >= expires_at:
                    break
                try:
                    ctypes.windll.kernel32.SetThreadExecutionState(flags)
                except Exception:
                    pass
                stop_ev.wait(25.0)
        finally:
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
            except Exception:
                pass
    else:
        proc = None
        if shutil.which("systemd-inhibit"):
            what = "idle:sleep" if keep_display else "sleep"
            try:
                proc = subprocess.Popen(
                    ["systemd-inhibit", f"--what={what}", "--who=CHIMERA", "--why=Remote Awake", "sleep", "86400"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                with _AWAKE_LOCK:
                    _AWAKE_LINUX_PROC = proc
            except Exception:
                proc = None
        try:
            while not stop_ev.is_set():
                if expires_at > 0 and time.time() >= expires_at:
                    break
                stop_ev.wait(5.0)
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            with _AWAKE_LOCK:
                if _AWAKE_LINUX_PROC is proc:
                    _AWAKE_LINUX_PROC = None
    with _AWAKE_LOCK:
        if _AWAKE_STOP is stop_ev:
            _AWAKE_STATE["active"] = False
            _AWAKE_STATE["mode"] = "off"
            _AWAKE_STATE["expires_at"] = 0.0


def get_awake_status() -> dict[str, Any]:
    with _AWAKE_LOCK:
        st = dict(_AWAKE_STATE)
    rem_s = 0
    if st["active"] and st["mode"] == "timed":
        rem_s = max(0, int(round(st["expires_at"] - time.time())))
        if rem_s <= 0:
            st["active"] = False
            st["mode"] = "off"
    st["remaining_s"] = rem_s
    return st


def set_awake(*, minutes: int = 0, keep_display_on: bool = False, monitor_off: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Configure Chimera Awake: minutes=0 (off), minutes>0 (timed), minutes<0 (indefinite)."""
    global _AWAKE_STOP, _AWAKE_THREAD
    mins = int(minutes)
    mode = "off" if mins == 0 else ("indefinite" if mins < 0 else "timed")
    if dry_run:
        return {"ok": True, "action": "awake", "dry_run": True, "mode": mode, "minutes": mins}

    with _AWAKE_LOCK:
        if _AWAKE_STOP is not None:
            _AWAKE_STOP.set()
            _AWAKE_STOP = None
        if mode == "off":
            _AWAKE_STATE.update({
                "active": False, "mode": "off", "expires_at": 0.0,
                "keep_display_on": False, "started_at": 0.0,
            })
            return {"ok": True, "action": "awake", **get_awake_status()}

        now = time.time()
        exp = (now + mins * 60.0) if mins > 0 else 0.0
        ev = threading.Event()
        _AWAKE_STOP = ev
        _AWAKE_STATE.update({
            "active": True,
            "mode": mode,
            "expires_at": exp,
            "keep_display_on": bool(keep_display_on),
            "started_at": round(now, 3),
        })
        th = threading.Thread(target=_awake_worker, args=(ev, exp, bool(keep_display_on)), daemon=True, name="chimera-awake")
        _AWAKE_THREAD = th
        th.start()

    if monitor_off and os.name == "nt":
        try:
            ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
        except Exception:
            pass
    return {"ok": True, "action": "awake", **get_awake_status()}


# ---------------------------------------------------------------------------
# 2) Host Speaker Privacy Mute (Windows / Linux)
# ---------------------------------------------------------------------------
def set_host_mute(*, mute: bool | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Mute/unmute (or toggle when mute is None) physical host speakers for remote privacy."""
    if dry_run:
        return {"ok": True, "op": "host_mute", "dry_run": True, "requested_mute": mute}
    if os.name != "nt":
        try:
            arg = "toggle" if mute is None else ("1" if mute else "0")
            if shutil.which("pactl"):
                p = subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", arg], capture_output=True, timeout=3.0)
                return {"ok": p.returncode == 0, "op": "host_mute", "backend": "pactl", "arg": arg}
            if shutil.which("wpctl"):
                p = subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", arg], capture_output=True, timeout=3.0)
                return {"ok": p.returncode == 0, "op": "host_mute", "backend": "wpctl", "arg": arg}
            return {"ok": False, "op": "host_mute", "error": "no_linux_audio_ctl"}
        except Exception as exc:
            return {"ok": False, "op": "host_mute", "error": str(exc)[:120]}

    # Windows zero-dependency: send VK_VOLUME_MUTE (0xAD) via keybd_event (or exact CoreAudio mute when mute is bool)
    try:
        if mute is None:
            ctypes.windll.user32.keybd_event(0xAD, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0xAD, 0, 2, 0)
            return {"ok": True, "op": "host_mute", "toggled": True, "backend": "win32_vk_mute"}
        # Exact idempotent CoreAudio IAudioEndpointVolume::SetMute via inline C# Add-Type (no extra deps)
        want = "true" if mute else "false"
        ps = (
            "Add-Type -TypeDefinition @'\n"
            "using System; using System.Runtime.InteropServices;\n"
            "[Guid(\"5CDF2C82-841E-4546-9722-0CF74078229A\"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]\n"
            "interface IAudioEndpointVolume { int _0(); int _1(); int _2(); int _3(); int _4(); int _5(); int _6(); int _7(); int _8(); int _9(); int _10(); int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, ref Guid pguidEventContext); int GetMute(out bool pbMute); }\n"
            "[Guid(\"D666063F-1587-4E43-81F1-B948E807363F\"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]\n"
            "interface IMMDevice { int Activate(ref Guid id, int clsCtx, IntPtr p, out IAudioEndpointVolume o); }\n"
            "[Guid(\"A95664D2-9614-4F35-A746-DE8DB63617E6\"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]\n"
            "interface IMMDeviceEnumerator { int _0(); int GetDefaultAudioEndpoint(int df, int r, out IMMDevice d); }\n"
            "[ComImport, Guid(\"BCDE0395-E52F-467C-8E3D-C4579291692E\")] class MMDeviceEnumerator {}\n"
            "public static class VolCtl {\n"
            "  public static bool Set(bool m) {\n"
            "    var e = (IMMDeviceEnumerator)(new MMDeviceEnumerator());\n"
            "    e.GetDefaultAudioEndpoint(0, 1, out var dev);\n"
            "    var g = typeof(IAudioEndpointVolume).GUID; var ctx = Guid.Empty;\n"
            "    dev.Activate(ref g, 23, IntPtr.Zero, out var v);\n"
            "    v.SetMute(m, ref ctx); v.GetMute(out var cur); return cur;\n"
            "  }\n"
            "}\n"
            "'@; Write-Output ([VolCtl]::Set($" + want + "))"
        )
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=6.0, creationflags=0x08000000,
        )
        if p.returncode == 0:
            is_muted = "true" in p.stdout.strip().lower()
            return {"ok": True, "op": "host_mute", "muted": is_muted, "backend": "win32_coreaudio"}
        return {"ok": False, "op": "host_mute", "error": (p.stderr or p.stdout).strip()[:160]}
    except Exception as exc:
        return {"ok": False, "op": "host_mute", "error": str(exc)[:140]}


# ---------------------------------------------------------------------------
# 3) Virtual Display & Client-Aspect Manager (with Auto-Restore Watchdog)
# ---------------------------------------------------------------------------
_VDISP_LOCK = threading.Lock()
_VDISP_SAVED: dict[str, Any] = {}  # {device_name, width, height, hz, orientation, applied_at}
_VDISP_WATCHDOG: threading.Timer | None = None

_VDD_KEYWORDS = (
    "virtual display", "iddsampledriver", "mttvdd", "sudovda", "parsec virtual",
    "mumuplayer virtual", "spacedesk", "amyuni", "luminoncore",
)


def _list_windows_display_devices() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    out: list[dict[str, Any]] = []
    try:
        p = subprocess.run(
            [
                "powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | "
                "Select-Object Status,FriendlyName,InstanceId | ConvertTo-Json -Compress",
            ],
            capture_output=True, text=True, timeout=4.5, creationflags=0x08000000,
        )
        if p.returncode == 0 and p.stdout.strip():
            raw = json.loads(p.stdout.strip())
            if isinstance(raw, dict):
                raw = [raw]
            for item in raw:
                fn = str(item.get("FriendlyName") or "")
                low = fn.lower()
                out.append({
                    "name": fn,
                    "status": str(item.get("Status") or ""),
                    "is_vdd": any(k in low for k in _VDD_KEYWORDS),
                })
    except Exception:
        pass
    return out


def _read_current_win_mode(dev_name: str | None = None) -> dict[str, Any]:
    buf = ctypes.create_string_buffer(220)
    struct.pack_into("<H", buf, 68, 220)
    ok = ctypes.windll.user32.EnumDisplaySettingsW(dev_name, -1, buf)
    if not ok:
        return {"ok": False}
    bpp, w, h, fl, hz = struct.unpack_from("<IIIII", buf, 168)
    orient = struct.unpack_from("<I", buf, 84)[0]
    return {"ok": True, "width": int(w), "height": int(h), "bpp": int(bpp), "hz": int(hz), "orientation": int(orient)}


def _list_supported_win_modes(dev_name: str | None = None) -> list[tuple[int, int, int]]:
    modes: set[tuple[int, int, int]] = set()
    if os.name != "nt":
        return []
    buf = ctypes.create_string_buffer(220)
    idx = 0
    while idx < 512:
        struct.pack_into("<H", buf, 68, 220)
        if not ctypes.windll.user32.EnumDisplaySettingsW(dev_name, idx, buf):
            break
        bpp, w, h, _, hz = struct.unpack_from("<IIIII", buf, 168)
        if bpp == 32 and w >= 720 and h >= 720:
            modes.add((int(w), int(h), int(hz)))
        idx += 1
    return sorted(modes)


def vdisplay_status() -> dict[str, Any]:
    with _VDISP_LOCK:
        saved = dict(_VDISP_SAVED)
    if os.name != "nt":
        return {
            "ok": True,
            "platform": platform.system().lower(),
            "active": bool(saved),
            "vdd_installed": False,
            "adapters": [],
            "uac_helper_ready": False,
        }
    adapters = _list_windows_display_devices()
    vdd_ok = [a for a in adapters if a.get("is_vdd") and str(a.get("status")).upper() == "OK"]
    cur = _read_current_win_mode(None)
    is_admin = False
    try:
        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        pass
    uac_task = False
    try:
        r = subprocess.run(
            ["schtasks", "/Query", "/TN", "ChimeraLockUacHelper"],
            capture_output=True, timeout=2.5, creationflags=0x08000000,
        )
        uac_task = r.returncode == 0
    except Exception:
        pass
    sd_info: dict[str, Any] = {}
    try:
        from . import win_secure_desktop as _wsd

        sd_info = _wsd.get_secure_desktop_status(force_probe=True)
    except Exception:
        sd_info = {}
    helper_live = bool(sd_info.get("helper_live"))
    helper_sys = bool(sd_info.get("helper_system"))
    return {
        "ok": True,
        "platform": "windows",
        "current_mode": cur,
        "active": bool(saved),
        "saved_mode": saved or None,
        "vdd_installed": bool(vdd_ok),
        "vdd_adapters": vdd_ok,
        "adapters": adapters,
        "is_admin": is_admin,
        "uac_helper_ready": bool(uac_task or helper_live),
        "uac_helper_task": uac_task,
        "uac_helper_live": helper_live,
        "uac_helper_system": helper_sys,
        "session_locked": bool(sd_info.get("session_locked")),
        "input_desktop": str(sd_info.get("input_desktop") or ""),
        "sas_enabled": bool(sd_info.get("sas_enabled")),
        "installer_script": "scripts/install_chimera_vdd_and_uac_helper.ps1",
    }


def vdisplay_restore() -> dict[str, Any]:
    """Restore original display mode/orientation saved before `vdisplay_apply`."""
    global _VDISP_WATCHDOG
    with _VDISP_LOCK:
        if _VDISP_WATCHDOG is not None:
            _VDISP_WATCHDOG.cancel()
            _VDISP_WATCHDOG = None
        saved = dict(_VDISP_SAVED)
        _VDISP_SAVED.clear()
    if not saved:
        return {"ok": True, "op": "vdisplay_restore", "restored": False, "note": "nothing_to_restore"}
    if os.name != "nt":
        return {"ok": True, "op": "vdisplay_restore", "restored": True}
    try:
        buf = ctypes.create_string_buffer(220)
        struct.pack_into("<H", buf, 68, 220)
        dev = saved.get("device") or None
        if not ctypes.windll.user32.EnumDisplaySettingsW(dev, -1, buf):
            return {"ok": False, "op": "vdisplay_restore", "error": "enum_failed"}
        # DM_PELSWIDTH (0x80000) | DM_PELSHEIGHT (0x100000) | DM_DISPLAYFREQUENCY (0x400000) | DM_DISPLAYORIENTATION (0x80)
        struct.pack_into("<I", buf, 72, 0x00580080)
        struct.pack_into("<I", buf, 84, int(saved.get("orientation", 0)))
        struct.pack_into("<I", buf, 172, int(saved["width"]))
        struct.pack_into("<I", buf, 176, int(saved["height"]))
        struct.pack_into("<I", buf, 184, int(saved.get("hz", 60)))
        rc = int(ctypes.windll.user32.ChangeDisplaySettingsExW(dev, buf, None, 0, None))
        return {"ok": rc == 0, "op": "vdisplay_restore", "restored": rc == 0, "cds_rc": rc, "mode": saved}
    except Exception as exc:
        return {"ok": False, "op": "vdisplay_restore", "error": str(exc)[:140]}


def vdisplay_apply(
    *,
    target_w: int = 1080,
    target_h: int = 1920,
    portrait: bool = True,
    watchdog_s: int = 900,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Match Windows display resolution/orientation to client aspect (e.g. iPhone Portrait) with auto-restore watchdog."""
    global _VDISP_WATCHDOG
    if os.name != "nt":
        return {"ok": False, "op": "vdisplay_apply", "error": "windows_only_use_fit_app"}
    cur = _read_current_win_mode(None)
    if not cur.get("ok"):
        return {"ok": False, "op": "vdisplay_apply", "error": "enum_display_failed"}

    want_w = max(720, min(2560, int(target_w)))
    want_h = max(720, min(2560, int(target_h)))
    modes = _list_supported_win_modes(None)
    if dry_run:
        return {
            "ok": True, "op": "vdisplay_apply", "dry_run": True,
            "current": cur, "requested": [want_w, want_h], "portrait": portrait,
            "supported_modes_count": len(modes),
        }

    # Save baseline once so repeated toggles always restore true desktop mode
    with _VDISP_LOCK:
        if not _VDISP_SAVED:
            _VDISP_SAVED.update({
                "device": None,
                "width": cur["width"],
                "height": cur["height"],
                "hz": cur["hz"],
                "orientation": cur["orientation"],
                "applied_at": round(time.time(), 3),
            })

    try:
        buf = ctypes.create_string_buffer(220)
        struct.pack_into("<H", buf, 68, 220)
        ctypes.windll.user32.EnumDisplaySettingsW(None, -1, buf)
        if portrait:
            # Rotate display 90 deg (DMDO_90 = 1) using current native long/short edges (e.g., 1920x1080 -> 1080x1920!)
            long_e = max(cur["width"], cur["height"])
            short_e = min(cur["width"], cur["height"])
            new_w, new_h, new_ori = short_e, long_e, 1
        else:
            # Pick closest supported landscape mode to requested aspect
            best = (cur["width"], cur["height"], cur["hz"])
            best_score = 1e9
            for mw, mh, mhz in modes:
                score = abs(mw - want_w) + abs(mh - want_h) - (mhz * 0.5)
                if score < best_score:
                    best_score = score
                    best = (mw, mh, mhz)
            new_w, new_h, new_ori = best[0], best[1], 0

        struct.pack_into("<I", buf, 72, 0x00580080)
        struct.pack_into("<I", buf, 84, new_ori)
        struct.pack_into("<I", buf, 172, int(new_w))
        struct.pack_into("<I", buf, 176, int(new_h))
        rc = int(ctypes.windll.user32.ChangeDisplaySettingsExW(None, buf, None, 0, None))
        if rc != 0:
            return {"ok": False, "op": "vdisplay_apply", "cds_rc": rc, "attempted": [new_w, new_h, new_ori]}

        with _VDISP_LOCK:
            if _VDISP_WATCHDOG is not None:
                _VDISP_WATCHDOG.cancel()
            wd = max(30, min(7200, int(watchdog_s)))
            _VDISP_WATCHDOG = threading.Timer(float(wd), vdisplay_restore)
            _VDISP_WATCHDOG.daemon = True
            _VDISP_WATCHDOG.start()
        return {
            "ok": True,
            "op": "vdisplay_apply",
            "applied": {"width": new_w, "height": new_h, "orientation": new_ori},
            "watchdog_s": wd,
        }
    except Exception as exc:
        return {"ok": False, "op": "vdisplay_apply", "error": str(exc)[:140]}


# ---------------------------------------------------------------------------
# 4) Network & GPU Bottleneck Doctor (Popcorn-UU-Toolkit + TailRemote style)
# ---------------------------------------------------------------------------
def run_net_doctor() -> dict[str, Any]:
    """Inspect real Tailscale Direct vs DERP path, HW HEVC/H.264 encoders, NIC power saving, VDD & Awake."""
    t0 = time.perf_counter()
    res: dict[str, Any] = {
        "ok": True,
        "op": "net_doctor",
        "host": platform.node(),
        "os": platform.system().lower(),
        "awake": get_awake_status(),
        "tailscale": {"available": False, "peers": []},
        "encoders": {},
        "nic_power_warnings": [],
        "vdisplay": {},
    }

    # Run probes concurrently so Bottleneck Doctor finishes in ~1-3s instead of blocking serially!
    from concurrent.futures import ThreadPoolExecutor

    def _probe_tailscale() -> dict[str, Any]:
        ts_out: dict[str, Any] = {"available": False, "peers": []}
        ts_bin = shutil.which("tailscale")
        if not ts_bin and os.name == "nt":
            cand = r"C:\Program Files\Tailscale\tailscale.exe"
            if os.path.isfile(cand):
                ts_bin = cand
        if ts_bin:
            try:
                cflags = 0x08000000 if os.name == "nt" else 0
                p = subprocess.run([ts_bin, "status", "--json"], capture_output=True, text=True, timeout=3.0, creationflags=cflags)
                if p.returncode == 0 and p.stdout.strip():
                    js = json.loads(p.stdout)
                    self_node = js.get("Self") or {}
                    ts_out["available"] = True
                    ts_out["self"] = {
                        "host": self_node.get("HostName"),
                        "ips": self_node.get("TailscaleIPs") or [],
                        "relay": self_node.get("Relay"),
                    }
                    peers_out = []
                    for pinfo in (js.get("Peer") or {}).values():
                        if not isinstance(pinfo, dict):
                            continue
                        cur_addr = str(pinfo.get("CurAddr") or "")
                        relay = str(pinfo.get("Relay") or "")
                        peers_out.append({
                            "host": pinfo.get("HostName"),
                            "online": bool(pinfo.get("Online")),
                            "path": "DIRECT" if cur_addr else (f"DERP:{relay}" if relay else "IDLE"),
                            "cur_addr": cur_addr,
                            "relay": relay,
                        })
                    ts_out["peers"] = peers_out[:12]
            except Exception as exc:
                ts_out["error"] = str(exc)[:100]
        return ts_out

    def _probe_encoders() -> tuple[dict[str, Any], dict[str, Any]]:
        enc_out: dict[str, Any] = {}
        rtc_out: dict[str, Any] = {}
        try:
            from . import h264_stream as hs
            from . import rtc_bridge as rb

            ff = hs.find_ffmpeg_exe()
            if ff:
                enc_out["ffmpeg"] = os.path.basename(ff)
                if os.name == "nt":
                    enc_out["h264"] = hs.pick_best_windows_encoder(ff)
                    hevc_enc = rb.pick_best_windows_hevc_encoder(ff)
                    enc_out["hevc"] = hevc_enc or "unsupported"
                    enc_out["hevc_ready"] = bool(hevc_enc)
                else:
                    enc_out["h264"] = "wayland_mutter"
                    enc_out["hevc_ready"] = False
            rtc_out = rb.rtc_status()
        except Exception as exc:
            enc_out["error"] = str(exc)[:100]
        return enc_out, rtc_out

    def _probe_nic() -> list[str]:
        warns: list[str] = []
        if os.name == "nt":
            try:
                ps = (
                    "Get-NetAdapterAdvancedProperty -ErrorAction SilentlyContinue | "
                    "Where-Object { $_.DisplayName -match 'Energy|EEE|Green|Power Saving|Interrupt' } | "
                    "Select-Object -First 8 Name,DisplayName,DisplayValue | ConvertTo-Json -Compress"
                )
                p = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                    capture_output=True, text=True, timeout=3.5, creationflags=0x08000000,
                )
                if p.returncode == 0 and p.stdout.strip():
                    raw = json.loads(p.stdout.strip())
                    if isinstance(raw, dict):
                        raw = [raw]
                    for item in raw:
                        val = str(item.get("DisplayValue") or "")
                        dn = str(item.get("DisplayName") or "")
                        if "enabled" in val.lower() and ("energy" in dn.lower() or "eee" in dn.lower() or "green" in dn.lower() or "power" in dn.lower()):
                            warns.append(f"{item.get('Name')}: {dn}={val}")
            except Exception:
                pass
        return warns

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_ts = ex.submit(_probe_tailscale)
        f_enc = ex.submit(_probe_encoders)
        f_nic = ex.submit(_probe_nic)
        f_vd = ex.submit(vdisplay_status)
        res["tailscale"] = f_ts.result()
        res["encoders"], res["rtc"] = f_enc.result()
        res["nic_power_warnings"] = f_nic.result()
        res["vdisplay"] = f_vd.result()
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return res
