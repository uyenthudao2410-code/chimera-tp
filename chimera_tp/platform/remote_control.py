"""CHIMERA Comprehensive Remote Control Engine (Lazy-Loaded, Zero-Bloat).

Implements all 5 remote-control organs using pure Python stdlib + Win32 ctypes:
1. Semantic UI-Tree & Input Puppet (`ui_tree`, `ui_action`, `wm_click`)
2. Ghost-Desktop / Virtual Display Probe (`display_status`, `wm_click`, `window_peek`)
3. Zero-Cloud Clipboard & Drop-Teleport (`clipboard_get`, `clipboard_set`, `drop_file`, `list_inbox`, `download_inbox`)
4. Voice-to-Swarm / Intent & Quick Console (`run_intent`)
5. Surgical Window & Process Triage (`windows`, `window_focus`, `window_peek`, `process_stasis`, `process_kill`)

Zero third-party requirements (uses Pillow fast-path if present, pure-stdlib PNG otherwise).
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import struct
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.error
import urllib.request
import zlib

_PROTECTED_PROCS = frozenset(
    {
        "system",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "winlogon.exe",
        "dwm.exe",
        "svchost.exe",
        "explorer.exe",
        "sshd.exe",
        "tailscaled.exe",
        "tailscale-ipn.exe",
        "fontdrvhost.exe",
        "memory compression",
    }
)

_MAX_DROP_BYTES = 15 * 1024 * 1024  # 15 MiB per file
_MAX_INBOX_DOWNLOAD_BYTES = 12 * 1024 * 1024

_VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    " ": 0x20,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdn": 0x22,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "arrowleft": 0x25,
    "up": 0x26,
    "arrowup": 0x26,
    "right": 0x27,
    "arrowright": 0x27,
    "down": 0x28,
    "arrowdown": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "del": 0x2E,
    "delete": 0x2E,
    "capslock": 0x14,
    "win": 0x5B,
    "lwin": 0x5B,
    "meta": 0x5B,
    "-": 0xBD,
    "_": 0xBD,
    "=": 0xBB,
    "+": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
}


def _inbox_dir() -> Path:
    desk = Path.home() / "Desktop"
    base = (desk / "ChimeraInbox") if desk.is_dir() else (Path.home() / ".chimera" / "inbox")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _safe_filename(raw: str) -> str:
    name = Path(str(raw or "").strip().replace("\\", "/")).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")
    if not name or name in (".", ".."):
        raise ValueError("invalid_filename")
    return name[:180]


def _encode_png_rgba(rgba: bytes, width: int, height: int, level: int = 4) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    stride = width * 4
    rows = bytearray((stride + 1) * height)
    dst_pos = 0
    for y in range(height):
        rows[dst_pos] = 0
        src_pos = y * stride
        rows[dst_pos + 1 : dst_pos + 1 + stride] = rgba[src_pos : src_pos + stride]
        dst_pos += stride + 1
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=level)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _bgra_to_encoded_image(
    bgra: bytes,
    src_w: int,
    src_h: int,
    *,
    max_width: int = 900,
    prefer_jpeg: bool = True,
) -> tuple[str, bytes, int, int]:
    """Convert top-down 32-bit BGRA buffer to resized JPEG (if Pillow present) or stdlib PNG."""
    out_w = min(src_w, max(160, int(max_width)))
    out_h = max(1, int(round(src_h * (out_w / max(1, src_w)))))

    # Fast-path with Pillow if available (~5-12 ms, ~35 KB JPEG)
    try:
        from PIL import Image  # type: ignore
        import io

        img = Image.frombuffer("RGBA", (src_w, src_h), bgra, "raw", "BGRA", 0, 1)
        if out_w != src_w or out_h != src_h:
            img = img.resize((out_w, out_h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        if prefer_jpeg:
            img.convert("RGB").save(buf, format="JPEG", quality=72, optimize=True)
            return "image/jpeg", buf.getvalue(), out_w, out_h
        img.save(buf, format="PNG", optimize=False, compress_level=4)
        return "image/png", buf.getvalue(), out_w, out_h
    except Exception:
        pass

    # Pure-stdlib nearest-neighbor downscale + BGRA->RGBA swap + PNG
    step_x = [int(x * src_w / out_w) * 4 for x in range(out_w)]
    src_stride = src_w * 4
    out = bytearray(out_w * out_h * 4)
    dst = 0
    mv = memoryview(bgra)
    for y in range(out_h):
        sy = int(y * src_h / out_h) * src_stride
        for sx in step_x:
            idx = sy + sx
            out[dst] = mv[idx + 2]
            out[dst + 1] = mv[idx + 1]
            out[dst + 2] = mv[idx]
            out[dst + 3] = 255
            dst += 4
    return "image/png", _encode_png_rgba(bytes(out), out_w, out_h, level=4), out_w, out_h


# --- Win32 ctypes helpers (loaded only when called on Windows) ---

if os.name == "nt":
    import ctypes.wintypes as _wt

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _kernel32 = ctypes.windll.kernel32
    _psapi = ctypes.windll.psapi
    _ntdll = ctypes.windll.ntdll

    _kernel32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _kernel32.OpenProcess.restype = _wt.HANDLE
    _kernel32.CloseHandle.argtypes = [_wt.HANDLE]
    _kernel32.CloseHandle.restype = _wt.BOOL
    _kernel32.GlobalAlloc.argtypes = [_wt.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = _wt.HGLOBAL
    _kernel32.GlobalLock.argtypes = [_wt.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [_wt.HGLOBAL]
    _kernel32.GlobalUnlock.restype = _wt.BOOL
    _kernel32.GlobalFree.argtypes = [_wt.HGLOBAL]
    _kernel32.GlobalFree.restype = _wt.HGLOBAL
    _kernel32.GlobalSize.argtypes = [_wt.HGLOBAL]
    _kernel32.GlobalSize.restype = ctypes.c_size_t
    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = _wt.DWORD
    _user32.IsClipboardFormatAvailable.argtypes = [_wt.UINT]
    _user32.IsClipboardFormatAvailable.restype = _wt.BOOL

    _user32.OpenClipboard.argtypes = [_wt.HWND]
    _user32.OpenClipboard.restype = _wt.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = _wt.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = _wt.BOOL
    _user32.GetClipboardData.argtypes = [_wt.UINT]
    _user32.GetClipboardData.restype = _wt.HANDLE
    _user32.SetClipboardData.argtypes = [_wt.UINT, _wt.HANDLE]
    _user32.SetClipboardData.restype = _wt.HANDLE
    _user32.GetDC.argtypes = [_wt.HWND]
    _user32.GetDC.restype = _wt.HDC
    _user32.ReleaseDC.argtypes = [_wt.HWND, _wt.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [_wt.HWND, _wt.HDC, _wt.UINT]
    _user32.PrintWindow.restype = _wt.BOOL
    _user32.PostMessageW.argtypes = [_wt.HWND, _wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    _user32.PostMessageW.restype = _wt.BOOL
    _user32.SendInput.argtypes = [_wt.UINT, ctypes.c_void_p, ctypes.c_int]
    _user32.SendInput.restype = _wt.UINT
    _user32.LoadCursorW.argtypes = [_wt.HINSTANCE, ctypes.c_void_p]
    _user32.LoadCursorW.restype = _wt.HANDLE
    _user32.GetCursorInfo.argtypes = [ctypes.c_void_p]
    _user32.GetCursorInfo.restype = _wt.BOOL
    _user32.GetGUIThreadInfo.argtypes = [_wt.DWORD, ctypes.c_void_p]
    _user32.GetGUIThreadInfo.restype = _wt.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [_wt.HDC]
    _gdi32.CreateCompatibleDC.restype = _wt.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [_wt.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = _wt.HBITMAP
    _gdi32.SelectObject.argtypes = [_wt.HDC, _wt.HGDIOBJ]
    _gdi32.SelectObject.restype = _wt.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [_wt.HGDIOBJ]
    _gdi32.DeleteObject.restype = _wt.BOOL
    _gdi32.DeleteDC.argtypes = [_wt.HDC]
    _gdi32.DeleteDC.restype = _wt.BOOL
    _gdi32.BitBlt.argtypes = [
        _wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        _wt.HDC, ctypes.c_int, ctypes.c_int, _wt.DWORD,
    ]
    _gdi32.BitBlt.restype = _wt.BOOL
    _gdi32.SetStretchBltMode.argtypes = [_wt.HDC, ctypes.c_int]
    _gdi32.SetStretchBltMode.restype = ctypes.c_int
    _gdi32.SetBrushOrgEx.argtypes = [_wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    _gdi32.SetBrushOrgEx.restype = _wt.BOOL
    _gdi32.StretchBlt.argtypes = [
        _wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        _wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, _wt.DWORD,
    ]
    _gdi32.StretchBlt.restype = _wt.BOOL
    _gdi32.GetDIBits.argtypes = [
        _wt.HDC, _wt.HBITMAP, _wt.UINT, _wt.UINT, ctypes.c_void_p, ctypes.c_void_p, _wt.UINT,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = _wt.HWND
    _user32.IsWindow.argtypes = [_wt.HWND]
    _user32.IsWindow.restype = _wt.BOOL
    _user32.IsWindowVisible.argtypes = [_wt.HWND]
    _user32.IsWindowVisible.restype = _wt.BOOL
    _user32.IsWindowEnabled.argtypes = [_wt.HWND]
    _user32.IsWindowEnabled.restype = _wt.BOOL
    _user32.IsIconic.argtypes = [_wt.HWND]
    _user32.IsIconic.restype = _wt.BOOL
    _user32.ShowWindow.argtypes = [_wt.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = _wt.BOOL
    _user32.SetForegroundWindow.argtypes = [_wt.HWND]
    _user32.SetForegroundWindow.restype = _wt.BOOL
    _user32.GetWindowRect.argtypes = [_wt.HWND, ctypes.c_void_p]
    _user32.GetWindowRect.restype = _wt.BOOL
    _user32.GetWindowTextLengthW.argtypes = [_wt.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [_wt.HWND, ctypes.c_void_p]
    _user32.GetWindowThreadProcessId.restype = _wt.DWORD
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = _wt.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.c_void_p]
    _user32.GetCursorPos.restype = _wt.BOOL
    _user32.GetMonitorInfoW.argtypes = [_wt.HMONITOR, ctypes.c_void_p]
    _user32.GetMonitorInfoW.restype = _wt.BOOL
    _ntdll.NtSuspendProcess.argtypes = [_wt.HANDLE]
    _ntdll.NtSuspendProcess.restype = ctypes.c_long
    _ntdll.NtResumeProcess.argtypes = [_wt.HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long
    _psapi.EmptyWorkingSet.argtypes = [_wt.HANDLE]
    _psapi.EmptyWorkingSet.restype = _wt.BOOL
    _kernel32.TerminateProcess.argtypes = [_wt.HANDLE, _wt.UINT]
    _kernel32.TerminateProcess.restype = _wt.BOOL

    class _PMC(ctypes.Structure):
        _fields_ = [
            ("cb", _wt.DWORD),
            ("PageFaultCount", _wt.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", _wt.DWORD),
            ("biWidth", _wt.LONG),
            ("biHeight", _wt.LONG),
            ("biPlanes", _wt.WORD),
            ("biBitCount", _wt.WORD),
            ("biCompression", _wt.DWORD),
            ("biSizeImage", _wt.DWORD),
            ("biXPelsPerMeter", _wt.LONG),
            ("biYPelsPerMeter", _wt.LONG),
            ("biClrUsed", _wt.DWORD),
            ("biClrImportant", _wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", _wt.DWORD * 3)]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", _wt.LONG),
            ("dy", _wt.LONG),
            ("mouseData", _wt.DWORD),
            ("dwFlags", _wt.DWORD),
            ("time", _wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", _wt.WORD),
            ("wScan", _wt.WORD),
            ("dwFlags", _wt.DWORD),
            ("time", _wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", _wt.DWORD), ("wParamL", _wt.WORD), ("wParamH", _wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", _wt.DWORD), ("u", _INPUT_UNION)]

    class _DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", _wt.DWORD),
            ("DeviceName", _wt.WCHAR * 32),
            ("DeviceString", _wt.WCHAR * 128),
            ("StateFlags", _wt.DWORD),
            ("DeviceID", _wt.WCHAR * 128),
            ("DeviceKey", _wt.WCHAR * 128),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", _wt.DWORD),
            ("rcMonitor", _wt.RECT),
            ("rcWork", _wt.RECT),
            ("dwFlags", _wt.DWORD),
        ]

    class _CURSORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", _wt.DWORD),
            ("flags", _wt.DWORD),
            ("hCursor", _wt.HANDLE),
            ("ptScreenPos", _wt.POINT),
        ]

    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", _wt.DWORD),
            ("flags", _wt.DWORD),
            ("hwndActive", _wt.HWND),
            ("hwndFocus", _wt.HWND),
            ("hwndCapture", _wt.HWND),
            ("hwndMenuOwner", _wt.HWND),
            ("hwndMoveSize", _wt.HWND),
            ("hwndCaret", _wt.HWND),
            ("rcCaret", _wt.RECT),
        ]

    _IDC_IBEAM_HANDLE = _user32.LoadCursorW(None, ctypes.c_void_p(32513))
    _IDC_HAND_HANDLE = _user32.LoadCursorW(None, ctypes.c_void_p(32649))
    _IDC_RESIZE_HANDLES = {
        h for h in (
            _user32.LoadCursorW(None, ctypes.c_void_p(cid))
            for cid in (32642, 32643, 32644, 32645, 32646, 32514, 32650)
        )
        if h
    }

    def _win_get_cursor_pos() -> tuple[int, int]:
        pt = _wt.POINT()
        if _user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
        return 0, 0

    def get_cursor_shape_flags() -> int:
        """~0.01ms Win32 live cursor shape flags: 0x02=I-Beam, 0x04=Hand(clickable), 0x08=Resize/Busy."""
        try:
            ci = _CURSORINFO(cbSize=ctypes.sizeof(_CURSORINFO))
            if _user32.GetCursorInfo(ctypes.byref(ci)) and ci.hCursor:
                hc = ci.hCursor
                if _IDC_IBEAM_HANDLE and hc == _IDC_IBEAM_HANDLE:
                    return 0x02
                if _IDC_HAND_HANDLE and hc == _IDC_HAND_HANDLE:
                    return 0x04
                if hc in _IDC_RESIZE_HANDLES:
                    return 0x08
        except Exception:
            pass
        return 0

    def is_text_input_cursor(*, include_caret: bool = False, caret_only: bool = False) -> bool:
        """Ultra-fast (~0.01ms) Windows text-field detector via Win32 caret and optional IDC_IBEAM cursor."""
        try:
            from . import win_secure_desktop as _wsd

            if _wsd.should_use_secure_helper("cursor"):
                ci_sd = _wsd.get_client().cursor_info()
                if ci_sd and ci_sd.get("ok"):
                    return bool(ci_sd.get("is_text"))
        except Exception:
            pass
        try:
            if include_caret or caret_only:
                gti = _GUITHREADINFO(cbSize=ctypes.sizeof(_GUITHREADINFO))
                if _user32.GetGUIThreadInfo(0, ctypes.byref(gti)):
                    if gti.hwndCaret or (gti.rcCaret.right > gti.rcCaret.left and gti.rcCaret.bottom > gti.rcCaret.top):
                        return True
                if caret_only:
                    return False
            ci = _CURSORINFO(cbSize=ctypes.sizeof(_CURSORINFO))
            if _user32.GetCursorInfo(ctypes.byref(ci)) and ci.hCursor and _IDC_IBEAM_HANDLE:
                if ci.hCursor == _IDC_IBEAM_HANDLE:
                    return True
        except Exception:
            pass
        return False

    def capture_sharp_roi(
        left: int,
        top: int,
        width: int,
        height: int,
        *,
        prev_hash: int = 0,
        quality: int = 95,
        allow_full: bool = False,
    ) -> tuple[bytes, int, int, int, int, int, int] | None:
        """Capture exact 1:1 native desktop ROI (or full 1080p/2K monitor when allow_full=True) as bit-exact
        Lossless PNG (for crisp ClearType UI text) or Chroma 4:4:4 JPEG (for video/photo frames).

        Returns `(payload_bytes, adler32_hash, rx, ry, rw, rh, fmt)` where `fmt=2` is PNG and `fmt=1` is JPEG 4:4:4.
        """
        try:
            from . import win_secure_desktop as _wsd

            if _wsd.should_use_secure_helper("capture"):
                res_sd = _wsd.get_client().capture_frame(
                    roi=[int(left), int(top), int(width), int(height)],
                    quality=int(quality),
                    prev_hash=int(prev_hash),
                    draw_cursor=False,
                )
                if res_sd is not None:
                    hdr_sd, body_sd = res_sd
                    if hdr_sd.get("ok"):
                        return (
                            body_sd,
                            int(hdr_sd.get("hash") or 0),
                            int(hdr_sd.get("left", left)),
                            int(hdr_sd.get("top", top)),
                            int(hdr_sd.get("width", width)),
                            int(hdr_sd.get("height", height)),
                            int(hdr_sd.get("fmt") or 2),
                        )
        except Exception:
            pass
        vx = int(_user32.GetSystemMetrics(76))
        vy = int(_user32.GetSystemMetrics(77))
        vw = max(1, int(_user32.GetSystemMetrics(78)) or int(_user32.GetSystemMetrics(0)))
        vh = max(1, int(_user32.GetSystemMetrics(79)) or int(_user32.GetSystemMetrics(1)))
        max_w_cap = 2560 if allow_full else 1200
        max_h_cap = 1600 if allow_full else 1200
        rx = max(vx, min(vx + vw - 32, int(left)))
        ry = max(vy, min(vy + vh - 32, int(top)))
        rw = max(32, min(max_w_cap, int(width), (vx + vw) - rx))
        rh = max(32, min(max_h_cap, int(height), (vy + vh) - ry))

        scr_dc = _user32.GetDC(0)
        if not scr_dc:
            return None
        mem_dc = _gdi32.CreateCompatibleDC(scr_dc)
        hbmp = _gdi32.CreateCompatibleBitmap(scr_dc, rw, rh) if mem_dc else None
        if not mem_dc or not hbmp:
            if mem_dc:
                _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(0, scr_dc)
            return None
        old_obj = _gdi32.SelectObject(mem_dc, hbmp)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = rw
        bmi.bmiHeader.biHeight = -rh
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(rw * rh * 4)
        try:
            if not _gdi32.BitBlt(mem_dc, 0, 0, rw, rh, scr_dc, rx, ry, 0x00CC0020):
                return None
            if not _gdi32.GetDIBits(mem_dc, hbmp, 0, rh, buf, ctypes.byref(bmi), 0):
                return None
            raw = buf.raw
        finally:
            _gdi32.SelectObject(mem_dc, old_obj)
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(0, scr_dc)

        h_val = zlib.adler32(raw) & 0xFFFFFFFF
        if prev_hash and h_val == prev_hash:
            return b"", h_val, rx, ry, rw, rh, 2

        try:
            from PIL import Image  # type: ignore
            import io

            img = Image.frombuffer("RGB", (rw, rh), raw, "raw", "BGRX", 0, 1)
            # Fast Lossless PNG (compress_level=1, ~8-12ms) gives 100% bit-exact ClearType text with ZERO JPEG ringing!
            bio_png = io.BytesIO()
            img.save(bio_png, format="PNG", compress_level=1)
            png_bytes = bio_png.getvalue()
            png_cap = (540 * 1024) if allow_full else (220 * 1024)
            if len(png_bytes) <= png_cap:
                return png_bytes, h_val, rx, ry, rw, rh, 2
            # Dense photo/video frame: fall back to Chroma 4:4:4 Q=95 JPEG (~3ms)
            bio_jpg = io.BytesIO()
            img.save(bio_jpg, format="JPEG", quality=max(88, min(97, int(quality))), subsampling=0)
            return bio_jpg.getvalue(), h_val, rx, ry, rw, rh, 1
        except Exception:
            return None

    def _win_proc_info(pid: int) -> tuple[str, float]:
        h = _kernel32.OpenProcess(0x1000 | 0x0010, False, int(pid))
        if not h:
            h = _kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return "", 0.0
        try:
            name = ""
            buf = ctypes.create_unicode_buffer(512)
            sz = _wt.DWORD(512)
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                name = Path(buf.value).name
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            rss_mb = 0.0
            if _psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                rss_mb = round(pmc.WorkingSetSize / (1024.0 * 1024.0), 1)
            return name, rss_mb
        finally:
            _kernel32.CloseHandle(h)

    def _send_inputs(items: list[_INPUT]) -> int:
        if not items:
            return 0
        arr = (_INPUT * len(items))(*items)
        return int(_user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT)))


# --- 1) Surgical Window & Process Triage ---

_LINUX_PROTECTED_PROCS = frozenset(
    {
        "systemd", "init", "sshd", "tailscaled", "dbus-daemon", "gnome-shell",
        "Xwayland", "Xorg", "pipewire", "wireplumber", "pulseaudio",
        "chimera_tp", "gnome-session-binary", "gdm3", "lightdm",
    }
)


def _linux_session_env() -> dict[str, str]:
    env = dict(os.environ)
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    return env


def _linux_oneshot_frame(*, monitor: int = 1, max_width: int = 1366, quality: int = 80, draw_cursor: bool = False) -> tuple[str, bytes, dict[str, Any]]:
    env = _linux_session_env()
    pkg_root = str(Path(__file__).resolve().parents[2])
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{pkg_root}:{existing}" if existing else pkg_root
    p = subprocess.run(
        [
            sys.executable, "-m", "chimera_tp.platform.linux_remote_worker",
            "--oneshot-jpeg", "--monitor", str(int(monitor or 1)),
            "--width", str(int(max_width)), "--quality", str(int(quality)),
            "--cursor", "1" if draw_cursor else "0",
        ],
        capture_output=True,
        env=env,
        timeout=8.0,
        check=False,
    )
    if p.returncode != 0 or b"\n" not in p.stdout:
        raise RuntimeError(f"linux_capture_failed:{(p.stderr or b'').decode('utf-8','replace')[:120]}")
    meta_b, jpg_b = p.stdout.split(b"\n", 1)
    meta = json.loads(meta_b.decode("utf-8"))
    return "image/jpeg", jpg_b, meta


def list_windows(*, limit: int = 30) -> dict[str, Any]:
    t0 = time.perf_counter()
    if os.name != "nt":
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        p = subprocess.run(
            ["ps", "-u", str(uid), "-o", "pid=,rss=,comm=,args="],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4.0, check=False,
        )
        rows: list[dict[str, Any]] = []
        my_pid = os.getpid()
        for ln in (p.stdout or "").splitlines():
            parts = ln.strip().split(None, 3)
            if len(parts) < 3:
                continue
            try:
                pid_i = int(parts[0])
                rss_mb = round(int(parts[1]) / 1024.0, 1)
            except ValueError:
                continue
            comm = parts[2]
            args_s = parts[3] if len(parts) > 3 else comm
            prot = pid_i == my_pid or comm in _LINUX_PROTECTED_PROCS or "chimera_tp" in args_s
            rows.append(
                {
                    "hwnd": 0,
                    "pid": pid_i,
                    "process": comm,
                    "title": f"{comm} — {args_s[:90]}",
                    "rss_mb": rss_mb,
                    "focused": False,
                    "minimized": False,
                    "protected": prot,
                    "rect": [0, 0, 1366, 768],
                }
            )
        rows.sort(key=lambda r: -float(r["rss_mb"]))
        cap = max(1, min(100, int(limit)))
        return {
            "ok": True,
            "os": "linux",
            "count": min(len(rows), cap),
            "total": len(rows),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "windows": rows[:cap],
        }

    fg_hwnd = int(_user32.GetForegroundWindow() or 0)
    results: list[dict[str, Any]] = []
    seen_proc_cache: dict[int, tuple[str, float]] = {}

    EnumProc = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)

    def _cb(hwnd: int, _lp: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = _wt.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_i = int(pid.value)
        if pid_i not in seen_proc_cache:
            seen_proc_cache[pid_i] = _win_proc_info(pid_i)
        pname, rss_mb = seen_proc_cache[pid_i]
        rect = _wt.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = max(0, int(rect.right - rect.left))
        h = max(0, int(rect.bottom - rect.top))
        if w < 40 or h < 30:
            return True
        minimized = bool(_user32.IsIconic(hwnd))
        results.append(
            {
                "hwnd": int(hwnd),
                "pid": pid_i,
                "process": pname,
                "title": title[:140],
                "rss_mb": rss_mb,
                "rect": {"left": int(rect.left), "top": int(rect.top), "width": w, "height": h},
                "minimized": minimized,
                "focused": int(hwnd) == fg_hwnd,
                "protected": pname.lower() in _PROTECTED_PROCS or pid_i == os.getpid(),
            }
        )
        return True

    _user32.EnumWindows(EnumProc(_cb), 0)
    results.sort(key=lambda x: (0 if x["focused"] else 1, -float(x["rss_mb"])))
    cap = max(1, min(100, int(limit)))
    return {
        "ok": True,
        "os": "windows",
        "foreground_hwnd": fg_hwnd,
        "total": len(results),
        "windows": results[:cap],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def focus_window(hwnd: int) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "windows_only"}
    h = int(hwnd)
    if not _user32.IsWindow(h):
        return {"ok": False, "error": f"invalid_hwnd:{h}"}
    if _user32.IsIconic(h):
        _user32.ShowWindow(h, 9)  # SW_RESTORE
    ok = bool(_user32.SetForegroundWindow(h))
    return {"ok": True, "hwnd": h, "foreground_set": ok}


def peek_window(hwnd: int = 0, *, max_width: int = 860, prefer_jpeg: bool = True) -> dict[str, Any]:
    """Capture a single window via PrintWindow(PW_RENDERFULLCONTENT) — even when occluded — or full screen if hwnd==0."""
    t0 = time.perf_counter()
    if os.name != "nt":
        try:
            mime, img_b, meta = _linux_oneshot_frame(monitor=1, max_width=max_width, quality=80, draw_cursor=True)
            r_parts = [int(x) for x in str(meta.get("rect", "0,0,1366,768")).split(",")]
            return {
                "ok": True,
                "hwnd": 0,
                "mime": mime,
                "width": int(meta.get("width") or 860),
                "height": int(meta.get("height") or 484),
                "bytes": len(img_b),
                "source_rect": {"left": r_parts[0], "top": r_parts[1], "width": r_parts[2], "height": r_parts[3]},
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "image_b64": base64.b64encode(img_b).decode("ascii"),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    h = int(hwnd or 0)
    if h != 0 and not _user32.IsWindow(h):
        return {"ok": False, "error": f"invalid_hwnd:{h}"}

    if h == 0:
        left = int(_user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        top = int(_user32.GetSystemMetrics(77))   # SM_YVIRTUALSCREEN
        w = int(_user32.GetSystemMetrics(78))     # SM_CXVIRTUALSCREEN
        ht = int(_user32.GetSystemMetrics(79))    # SM_CYVIRTUALSCREEN
        if w <= 0 or ht <= 0:
            left, top = 0, 0
            w = int(_user32.GetSystemMetrics(0))
            ht = int(_user32.GetSystemMetrics(1))
        mode = "desktop_bitblt"
    else:
        rect = _wt.RECT()
        _user32.GetWindowRect(h, ctypes.byref(rect))
        left, top = int(rect.left), int(rect.top)
        w = max(1, int(rect.right - rect.left))
        ht = max(1, int(rect.bottom - rect.top))
        mode = "print_window_full"

    out_w = min(w, max(160, int(max_width)))
    out_h = max(1, int(round(ht * (out_w / max(1, w)))))

    scr_dc = _user32.GetDC(0)
    if not scr_dc:
        return {"ok": False, "error": "get_dc_failed"}
    small_dc = None
    small_bmp = None
    small_old = None
    full_dc = None
    full_bmp = None
    full_old = None
    try:
        small_dc = _gdi32.CreateCompatibleDC(scr_dc)
        small_bmp = _gdi32.CreateCompatibleBitmap(scr_dc, out_w, out_h)
        if not small_dc or not small_bmp:
            return {"ok": False, "error": "gdi_alloc_failed"}
        small_old = _gdi32.SelectObject(small_dc, small_bmp)
        _gdi32.SetStretchBltMode(small_dc, 4)  # HALFTONE

        captured = False
        if h != 0:
            full_dc = _gdi32.CreateCompatibleDC(scr_dc)
            full_bmp = _gdi32.CreateCompatibleBitmap(scr_dc, w, ht)
            if full_dc and full_bmp:
                full_old = _gdi32.SelectObject(full_dc, full_bmp)
                captured = bool(_user32.PrintWindow(h, full_dc, 2)) or bool(_user32.PrintWindow(h, full_dc, 0))
                if captured:
                    _gdi32.StretchBlt(small_dc, 0, 0, out_w, out_h, full_dc, 0, 0, w, ht, 0x00CC0020)
                _gdi32.SelectObject(full_dc, full_old)
                full_old = None
                _gdi32.DeleteObject(full_bmp)
                full_bmp = None
                _gdi32.DeleteDC(full_dc)
                full_dc = None
        if not captured:
            mode = "desktop_stretchblt"
            captured = bool(_gdi32.StretchBlt(small_dc, 0, 0, out_w, out_h, scr_dc, left, top, w, ht, 0x00CC0020))

        if not captured:
            return {"ok": False, "error": "capture_failed"}

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = out_w
        bmi.bmiHeader.biHeight = -out_h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        buf = ctypes.create_string_buffer(out_w * out_h * 4)
        lines = _gdi32.GetDIBits(small_dc, small_bmp, 0, out_h, buf, ctypes.byref(bmi), 0)
        if lines == 0:
            return {"ok": False, "error": "get_dibits_failed"}

        mime, img_bytes, enc_w, enc_h = _bgra_to_encoded_image(
            buf.raw, out_w, out_h, max_width=out_w, prefer_jpeg=prefer_jpeg
        )
        return {
            "ok": True,
            "hwnd": h,
            "mode": mode,
            "mime": mime,
            "source_rect": {"left": left, "top": top, "width": w, "height": ht},
            "image_width": enc_w,
            "image_height": enc_h,
            "bytes": len(img_bytes),
            "image_b64": base64.b64encode(img_bytes).decode("ascii"),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    finally:
        if full_dc and full_old:
            _gdi32.SelectObject(full_dc, full_old)
        if full_bmp:
            _gdi32.DeleteObject(full_bmp)
        if full_dc:
            _gdi32.DeleteDC(full_dc)
        if small_dc and small_old:
            _gdi32.SelectObject(small_dc, small_old)
        if small_bmp:
            _gdi32.DeleteObject(small_bmp)
        if small_dc:
            _gdi32.DeleteDC(small_dc)
        _user32.ReleaseDC(0, scr_dc)


def process_stasis(pid: int, *, state: str = "suspend") -> dict[str, Any]:
    """Freeze (NtSuspendProcess / SIGSTOP) or Thaw (NtResumeProcess / SIGCONT) a non-system PID."""
    pid_i = int(pid)
    act = str(state or "suspend").strip().lower()
    if act not in ("suspend", "resume"):
        return {"ok": False, "error": f"invalid_stasis_state:{act}"}
    if os.name != "nt":
        if pid_i <= 100 or pid_i == os.getpid():
            return {"ok": False, "error": f"protected_pid:{pid_i}"}
        comm = ""
        try:
            comm = Path(f"/proc/{pid_i}/comm").read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            pass
        if comm in _LINUX_PROTECTED_PROCS:
            return {"ok": False, "error": f"protected_process:{comm}"}
        try:
            os.kill(pid_i, signal.SIGSTOP if act == "suspend" else signal.SIGCONT)
            return {"ok": True, "pid": pid_i, "process": comm, "state": act, "rss_before_mb": 0, "rss_after_mb": 0}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    if pid_i <= 100 or pid_i == os.getpid():
        return {"ok": False, "error": f"protected_pid:{pid_i}"}
    pname, rss_before = _win_proc_info(pid_i)
    if pname.lower() in _PROTECTED_PROCS:
        return {"ok": False, "error": f"protected_process:{pname}"}

    # PROCESS_SUSPEND_RESUME (0x0800) | PROCESS_SET_QUOTA (0x0100) | PROCESS_QUERY_INFORMATION (0x0400)
    h = _kernel32.OpenProcess(0x0800 | 0x0100 | 0x0400, False, pid_i)
    if not h:
        return {"ok": False, "error": f"open_process_failed:{pid_i}"}
    try:
        if act == "suspend":
            st = int(_ntdll.NtSuspendProcess(h))
            trimmed = bool(_psapi.EmptyWorkingSet(h))
        else:
            st = int(_ntdll.NtResumeProcess(h))
            trimmed = False
        _, rss_after = _win_proc_info(pid_i)
        return {
            "ok": st == 0,
            "pid": pid_i,
            "process": pname,
            "state": act,
            "ntstatus": st,
            "trimmed": trimmed,
            "rss_before_mb": rss_before,
            "rss_after_mb": rss_after,
        }
    finally:
        _kernel32.CloseHandle(h)


def process_kill(pid: int, *, confirm: bool = False) -> dict[str, Any]:
    if not confirm:
        return {"ok": False, "error": "confirm_required"}
    pid_i = int(pid)
    if pid_i <= 100 or pid_i == os.getpid():
        return {"ok": False, "error": f"protected_pid:{pid_i}"}
    if os.name != "nt":
        comm = ""
        try:
            comm = Path(f"/proc/{pid_i}/comm").read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            pass
        if comm in _LINUX_PROTECTED_PROCS:
            return {"ok": False, "error": f"protected_process:{comm}"}
        try:
            os.kill(pid_i, signal.SIGTERM)
            return {"ok": True, "pid": pid_i, "process": comm, "terminated": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
    pname, _ = _win_proc_info(pid_i)
    if pname.lower() in _PROTECTED_PROCS:
        return {"ok": False, "error": f"protected_process:{pname}"}
    h = _kernel32.OpenProcess(0x0001, False, pid_i)  # PROCESS_TERMINATE
    if not h:
        return {"ok": False, "error": f"open_process_failed:{pid_i}"}
    try:
        ok = bool(_kernel32.TerminateProcess(h, 1))
        return {"ok": ok, "pid": pid_i, "process": pname, "terminated": ok}
    finally:
        _kernel32.CloseHandle(h)


# --- 2) Semantic UI-Tree & Input Puppet ---

def get_ui_tree(hwnd: int = 0, *, max_nodes: int = 45, deep_uia: bool = False) -> dict[str, Any]:
    """Return compact semantic UI controls JSON (<6 KB) for zero-video remote control."""
    t0 = time.perf_counter()
    if os.name != "nt":
        return {"ok": True, "os": platform.system().lower(), "nodes": [], "elapsed_ms": 0.0}

    target_hwnd = int(hwnd or 0) or int(_user32.GetForegroundWindow() or 0)
    if not target_hwnd or not _user32.IsWindow(target_hwnd):
        return {"ok": False, "error": "no_target_window"}

    tbuf = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(target_hwnd, tbuf, 256)
    win_title = tbuf.value.strip()

    nodes: list[dict[str, Any]] = []
    cap = max(5, min(120, int(max_nodes)))

    # 1) Zero-spawn Win32 child controls (<2 ms)
    EnumChild = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)

    def _child_cb(ch: int, _lp: int) -> bool:
        if len(nodes) >= cap:
            return False
        if not _user32.IsWindowVisible(ch):
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        _user32.GetClassNameW(ch, cls_buf, 128)
        txt_len = _user32.GetWindowTextLengthW(ch)
        txt = ""
        if txt_len > 0:
            tb = ctypes.create_unicode_buffer(min(256, txt_len + 1))
            _user32.GetWindowTextW(ch, tb, len(tb))
            txt = tb.value.strip()
        r = _wt.RECT()
        _user32.GetWindowRect(ch, ctypes.byref(r))
        w = max(0, int(r.right - r.left))
        h = max(0, int(r.bottom - r.top))
        if w <= 2 or h <= 2:
            return True
        if not txt and cls_buf.value.lower() not in ("edit", "button", "combobox", "richedit20w"):
            return True
        nodes.append(
            {
                "source": "win32",
                "hwnd": int(ch),
                "control": cls_buf.value,
                "name": txt[:100],
                "cx": int(r.left + w // 2),
                "cy": int(r.top + h // 2),
                "enabled": bool(_user32.IsWindowEnabled(ch)),
            }
        )
        return True

    _user32.EnumChildWindows(target_hwnd, EnumChild(_child_cb), 0)

    # 2) Deep UI Automation (for Electron / Chrome / Modern UWP windows when requested or classic tree empty)
    if deep_uia or len(nodes) < 3:
        ps = (
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "$OutputEncoding = [Console]::OutputEncoding; "
            "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes; "
            f"$el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{target_hwnd}); "
            "if ($null -eq $el) { '[]'; exit 0 }; "
            "$cond = [System.Windows.Automation.Condition]::TrueCondition; "
            "$all = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond); "
            f"$out = New-Object System.Collections.ArrayList; $cap = {cap}; "
            "for ($i = 0; $i -lt $all.Count -and $out.Count -lt $cap; $i++) { "
            "  $n = $all.Item($i); $ct = $n.Current.ControlType.ProgrammaticName -replace '^ControlType\\.',''; "
            "  if ($ct -notin @('Button','TabItem','MenuItem','Edit','Hyperlink','CheckBox','ListItem','ComboBox')) { continue }; "
            "  $nm = [string]$n.Current.Name; if ([string]::IsNullOrWhiteSpace($nm)) { continue }; "
            "  $r = $n.Current.BoundingRectangle; if ($r.IsEmpty -or $r.Width -lt 4 -or $r.Height -lt 4) { continue }; "
            "  [void]$out.Add(@{ source='uia'; control=$ct; name=$nm.Substring(0,[Math]::Min(90,$nm.Length)); "
            "    cx=[int]($r.Left + $r.Width/2); cy=[int]($r.Top + $r.Height/2); enabled=[bool]$n.Current.IsEnabled }); "
            "}; ConvertTo-Json -InputObject @($out) -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoLogo", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4.5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                uia_items = json.loads(proc.stdout.strip())
                if isinstance(uia_items, dict):
                    uia_items = [uia_items]
                if isinstance(uia_items, list):
                    for it in uia_items:
                        if len(nodes) >= cap:
                            break
                        if isinstance(it, dict):
                            nodes.append(it)
        except Exception:
            pass

    return {
        "ok": True,
        "hwnd": target_hwnd,
        "title": win_title,
        "count": len(nodes),
        "nodes": nodes,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def list_monitors() -> list[dict[str, Any]]:
    """Return physical monitor rects sorted primary-first (1-indexed in API; 0 = combined virtual desktop)."""
    if os.name != "nt":
        return []
    mons: list[dict[str, Any]] = []
    MonEnum = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HMONITOR, _wt.HDC, ctypes.POINTER(_wt.RECT), _wt.LPARAM)

    def _cb(hmon: int, _hdc: int, _lprect: Any, _lp: int) -> bool:
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            w = max(1, int(r.right - r.left))
            h = max(1, int(r.bottom - r.top))
            mons.append(
                {
                    "left": int(r.left),
                    "top": int(r.top),
                    "width": w,
                    "height": h,
                    "primary": bool(mi.dwFlags & 1),
                }
            )
        return True

    _user32.EnumDisplayMonitors(0, None, MonEnum(_cb), 0)
    mons.sort(key=lambda m: (0 if m["primary"] else 1, m["left"], m["top"]))
    for idx, m in enumerate(mons, 1):
        m["index"] = idx
    return mons


_MON_CACHE_LOCK = threading.Lock()
_MON_CACHE_TS = 0.0
_MON_CACHE_VAL: list[dict[str, Any]] = []


def _cached_monitors() -> list[dict[str, Any]]:
    global _MON_CACHE_TS, _MON_CACHE_VAL
    now = time.monotonic()
    with _MON_CACHE_LOCK:
        if _MON_CACHE_VAL and (now - _MON_CACHE_TS) < 2.0:
            return _MON_CACHE_VAL
    mons = list_monitors()
    with _MON_CACHE_LOCK:
        _MON_CACHE_VAL = mons
        _MON_CACHE_TS = now
    return mons


def _resolve_monitor_rect(monitor: int = 1) -> tuple[int, int, int, int, int]:
    """Return (left, top, width, height, monitor_count). monitor=0 -> all monitors; 1..N -> specific monitor."""
    mons = _cached_monitors()
    mon_count = len(mons)
    m_idx = int(monitor or 0)
    if 1 <= m_idx <= mon_count:
        m = mons[m_idx - 1]
        return m["left"], m["top"], m["width"], m["height"], mon_count
    left = int(_user32.GetSystemMetrics(76))
    top = int(_user32.GetSystemMetrics(77))
    w = int(_user32.GetSystemMetrics(78))
    ht = int(_user32.GetSystemMetrics(79))
    if w <= 0 or ht <= 0:
        left, top = 0, 0
        w = max(1, int(_user32.GetSystemMetrics(0)))
        ht = max(1, int(_user32.GetSystemMetrics(1)))
    return left, top, w, ht, max(1, mon_count)


def _draw_cursor_on_pil(img: Any, cx: int, cy: int) -> None:
    """Draw a high-contrast TeamViewer-style pointer arrow at (cx, cy) on a PIL Image."""
    try:
        from PIL import ImageDraw  # type: ignore

        draw = ImageDraw.Draw(img)
        poly = [
            (cx, cy),
            (cx, cy + 16),
            (cx + 4, cy + 12),
            (cx + 8, cy + 19),
            (cx + 11, cy + 17),
            (cx + 7, cy + 11),
            (cx + 13, cy + 11),
        ]
        draw.polygon(poly, fill=(255, 255, 255), outline=(0, 0, 0))
    except Exception:
        pass


_CAP_LOCK = threading.Lock()
_CAP_CTX: dict[str, Any] = {}


def _release_cap_ctx_locked() -> None:
    mem_dc = _CAP_CTX.get("mem_dc")
    hbmp = _CAP_CTX.get("hbmp")
    old_obj = _CAP_CTX.get("old_obj")
    if mem_dc and old_obj:
        try:
            _gdi32.SelectObject(mem_dc, old_obj)
        except Exception:
            pass
    if hbmp:
        try:
            _gdi32.DeleteObject(hbmp)
        except Exception:
            pass
    if mem_dc:
        try:
            _gdi32.DeleteDC(mem_dc)
        except Exception:
            pass
    _CAP_CTX.clear()


def _jpeg_subsampling(quality: int, subsampling: int | None) -> int:
    if subsampling is not None:
        return max(0, min(2, int(subsampling)))
    # 4:4:4 full chroma for crisp RDP/TeamViewer-grade text at q >= 74
    if quality >= 74:
        return 0
    if quality >= 58:
        return 1
    return 2


def capture_frame_jpeg(
    *,
    monitor: int = 1,
    max_width: int = 1920,
    quality: int = 84,
    draw_cursor: bool = True,
    subsampling: int | None = None,
    prev_sig: str = "",
) -> tuple[str, bytes, dict[str, Any]]:
    """Ultra-fast razor-sharp desktop frame capture (1:1 BitBlt or HALFTONE + 4:4:4 JPEG + delta-skip)."""
    t0 = time.perf_counter()
    if os.name != "nt":
        return _linux_oneshot_frame(monitor=monitor, max_width=max_width, quality=quality, draw_cursor=draw_cursor)

    # Seamless SYSTEM Secure Desktop capture when Windows is locked / on Winlogon / UAC
    try:
        from . import win_secure_desktop as _wsd

        if _wsd.should_use_secure_helper("capture"):
            res_sd = _wsd.get_client().capture_frame(
                monitor=int(monitor),
                max_width=int(max_width),
                quality=int(quality),
                draw_cursor=bool(draw_cursor),
                raw_bgra=False,
            )
            if res_sd is not None:
                hdr_sd, body_sd = res_sd
                if hdr_sd.get("ok") and body_sd:
                    out_w_sd = int(hdr_sd.get("width") or max_width)
                    out_h_sd = int(hdr_sd.get("height") or 1)
                    sig_hex = f"{int(hdr_sd.get('hash') or 0):08x}-{out_w_sd}x{out_h_sd}-sd"
                    if prev_sig and prev_sig == sig_hex:
                        return (
                            str(hdr_sd.get("mime") or "image/jpeg"),
                            b"",
                            {
                                "monitor": int(monitor),
                                "monitors": int(hdr_sd.get("monitors") or 1),
                                "rect": str(hdr_sd.get("rect") or f"0,0,{out_w_sd},{out_h_sd}"),
                                "cursor": str(hdr_sd.get("cursor") or "0,0"),
                                "sig": sig_hex,
                                "unchanged": True,
                                "width": out_w_sd,
                                "height": out_h_sd,
                                "bytes": 0,
                                "desktop": str(hdr_sd.get("desktop") or ""),
                                "via_system_helper": True,
                                "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                            },
                        )
                    return (
                        str(hdr_sd.get("mime") or "image/jpeg"),
                        body_sd,
                        {
                            "monitor": int(monitor),
                            "monitors": int(hdr_sd.get("monitors") or 1),
                            "rect": str(hdr_sd.get("rect") or f"0,0,{out_w_sd},{out_h_sd}"),
                            "cursor": str(hdr_sd.get("cursor") or "0,0"),
                            "sig": sig_hex,
                            "unchanged": False,
                            "width": out_w_sd,
                            "height": out_h_sd,
                            "bytes": len(body_sd),
                            "desktop": str(hdr_sd.get("desktop") or ""),
                            "via_system_helper": True,
                            "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        },
                    )
    except Exception:
        pass

    left, top, w, ht, mon_count = _resolve_monitor_rect(monitor)
    out_w = min(w, max(320, int(max_width)))
    out_h = max(1, int(round(ht * (out_w / max(1, w)))))
    q = max(25, min(95, int(quality)))
    sub = _jpeg_subsampling(q, subsampling)
    exact_1to1 = (out_w == w and out_h == ht)

    with _CAP_LOCK:
        scr_dc = _user32.GetDC(0)
        if not scr_dc:
            raise RuntimeError("get_dc_failed")
        try:
            if _CAP_CTX.get("w") != out_w or _CAP_CTX.get("h") != out_h or not _CAP_CTX.get("mem_dc"):
                _release_cap_ctx_locked()
                mem_dc = _gdi32.CreateCompatibleDC(scr_dc)
                hbmp = _gdi32.CreateCompatibleBitmap(scr_dc, out_w, out_h) if mem_dc else None
                if not mem_dc or not hbmp:
                    if mem_dc:
                        _gdi32.DeleteDC(mem_dc)
                    raise RuntimeError("gdi_alloc_failed")
                old_obj = _gdi32.SelectObject(mem_dc, hbmp)
                bmi = _BITMAPINFO()
                bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.bmiHeader.biWidth = out_w
                bmi.bmiHeader.biHeight = -out_h
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                bmi.bmiHeader.biCompression = 0
                buf = ctypes.create_string_buffer(out_w * out_h * 4)
                _CAP_CTX.update(
                    {
                        "w": out_w,
                        "h": out_h,
                        "mem_dc": mem_dc,
                        "hbmp": hbmp,
                        "old_obj": old_obj,
                        "bmi": bmi,
                        "buf": buf,
                    }
                )

            mem_dc = _CAP_CTX["mem_dc"]
            hbmp = _CAP_CTX["hbmp"]
            bmi = _CAP_CTX["bmi"]
            buf = _CAP_CTX["buf"]

            if exact_1to1:
                ok_blt = bool(_gdi32.BitBlt(mem_dc, 0, 0, out_w, out_h, scr_dc, left, top, 0x00CC0020))
            else:
                _gdi32.SetStretchBltMode(mem_dc, 4)  # HALFTONE: crisp anti-aliased text downscaling
                _gdi32.SetBrushOrgEx(mem_dc, 0, 0, None)
                ok_blt = bool(_gdi32.StretchBlt(mem_dc, 0, 0, out_w, out_h, scr_dc, left, top, w, ht, 0x00CC0020))
            if not ok_blt:
                _release_cap_ctx_locked()
                raise RuntimeError("blt_failed")

            if _gdi32.GetDIBits(mem_dc, hbmp, 0, out_h, buf, ctypes.byref(bmi), 0) == 0:
                _release_cap_ctx_locked()
                raise RuntimeError("get_dibits_failed")

            cur_x, cur_y = _win_get_cursor_pos()
            in_mon = (left <= cur_x < left + w) and (top <= cur_y < top + ht)
            rel_cx = int((cur_x - left) * out_w / max(1, w))
            rel_cy = int((cur_y - top) * out_h / max(1, ht))

            pix_crc = zlib.adler32(buf) & 0xFFFFFFFF
            sig_hex = f"{pix_crc:08x}-{out_w}x{out_h}-q{q}s{sub}" + (f"-c{rel_cx}_{rel_cy}" if (draw_cursor and in_mon) else "-nc")
            if prev_sig and prev_sig == sig_hex:
                return (
                    "image/jpeg",
                    b"",
                    {
                        "monitor": int(monitor),
                        "monitors": mon_count,
                        "rect": f"{left},{top},{w},{ht}",
                        "cursor": f"{cur_x},{cur_y}",
                        "sig": sig_hex,
                        "unchanged": True,
                        "width": out_w,
                        "height": out_h,
                        "bytes": 0,
                        "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    },
                )

            mime = "image/jpeg"
            img_bytes: bytes
            try:
                from PIL import Image  # type: ignore
                import io

                img = Image.frombuffer("RGB", (out_w, out_h), buf, "raw", "BGRX", 0, 1)
                if draw_cursor and in_mon:
                    img = img.copy()
                    _draw_cursor_on_pil(img, rel_cx, rel_cy)
                bio = io.BytesIO()
                img.save(bio, format="JPEG", quality=q, subsampling=sub)
                img_bytes = bio.getvalue()
            except Exception:
                mime, img_bytes, out_w, out_h = _bgra_to_encoded_image(
                    buf.raw, out_w, out_h, max_width=out_w, prefer_jpeg=True
                )
        finally:
            _user32.ReleaseDC(0, scr_dc)

    meta = {
        "monitor": int(monitor),
        "monitors": mon_count,
        "rect": f"{left},{top},{w},{ht}",
        "cursor": f"{cur_x},{cur_y}",
        "sig": sig_hex,
        "unchanged": False,
        "width": out_w,
        "height": out_h,
        "bytes": len(img_bytes),
        "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
    return mime, img_bytes, meta


def iter_mjpeg_frames(
    *,
    monitor: int = 1,
    max_width: int = 1920,
    quality: int = 80,
    fps: float = 15.0,
    draw_cursor: bool = True,
    max_duration_s: float = 1800.0,
) -> Any:
    """Yield sharp JPEG frames for multipart/x-mixed-replace live streaming with delta-skip on idle."""
    if os.name != "nt":
        return
    interval = 1.0 / max(1.0, min(30.0, float(fps or 15.0)))
    left, top, w, ht, _ = _resolve_monitor_rect(monitor)
    out_w = min(w, max(320, int(max_width)))
    out_h = max(1, int(round(ht * (out_w / max(1, w)))))
    q = max(25, min(95, int(quality)))
    sub = _jpeg_subsampling(q, None)
    exact_1to1 = (out_w == w and out_h == ht)

    scr_dc = _user32.GetDC(0)
    if not scr_dc:
        return
    mem_dc = _gdi32.CreateCompatibleDC(scr_dc)
    hbmp = _gdi32.CreateCompatibleBitmap(scr_dc, out_w, out_h) if mem_dc else None
    if not mem_dc or not hbmp:
        if mem_dc:
            _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(0, scr_dc)
        return
    old_obj = _gdi32.SelectObject(mem_dc, hbmp)
    if not exact_1to1:
        _gdi32.SetStretchBltMode(mem_dc, 4)  # HALFTONE
        _gdi32.SetBrushOrgEx(mem_dc, 0, 0, None)

    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = out_w
    bmi.bmiHeader.biHeight = -out_h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0
    buf = ctypes.create_string_buffer(out_w * out_h * 4)

    last_sig = None
    last_sent = 0.0
    t_start = time.monotonic()
    try:
        from PIL import Image  # type: ignore
        import io

        has_pil = True
    except Exception:
        has_pil = False

    try:
        while (time.monotonic() - t_start) < max_duration_s:
            t_frame = time.monotonic()
            sd_yielded = False
            try:
                from . import win_secure_desktop as _wsd_mj

                if _wsd_mj.should_use_secure_helper("capture"):
                    res_mj = _wsd_mj.get_client().capture_frame(
                        monitor=int(monitor),
                        max_width=out_w,
                        quality=q,
                        draw_cursor=bool(draw_cursor),
                        raw_bgra=False,
                    )
                    if res_mj is not None and res_mj[0].get("ok") and res_mj[1]:
                        yield res_mj[1]
                        sd_yielded = True
            except Exception:
                pass
            if not sd_yielded:
                ok_blt = (
                    _gdi32.BitBlt(mem_dc, 0, 0, out_w, out_h, scr_dc, left, top, 0x00CC0020)
                    if exact_1to1
                    else _gdi32.StretchBlt(mem_dc, 0, 0, out_w, out_h, scr_dc, left, top, w, ht, 0x00CC0020)
                )
                if ok_blt and _gdi32.GetDIBits(mem_dc, hbmp, 0, out_h, buf, ctypes.byref(bmi), 0):
                    raw = buf.raw
                    cur_x, cur_y = _win_get_cursor_pos()
                    sig = (zlib.adler32(raw[::64]), cur_x if draw_cursor else 0, cur_y if draw_cursor else 0)
                    now = time.monotonic()
                    if sig != last_sig or (now - last_sent) >= 1.5:
                        last_sig = sig
                        last_sent = now
                        in_mon = (left <= cur_x < left + w) and (top <= cur_y < top + ht)
                        rel_cx = int((cur_x - left) * out_w / max(1, w))
                        rel_cy = int((cur_y - top) * out_h / max(1, ht))
                        if has_pil:
                            img = Image.frombuffer("RGB", (out_w, out_h), raw, "raw", "BGRX", 0, 1)
                            if draw_cursor and in_mon:
                                img = img.copy()
                                _draw_cursor_on_pil(img, rel_cx, rel_cy)
                            bio = io.BytesIO()
                            img.save(bio, format="JPEG", quality=q, subsampling=sub)
                            yield bio.getvalue()
                        else:
                            _, frame_b, _, _ = _bgra_to_encoded_image(raw, out_w, out_h, max_width=out_w, prefer_jpeg=True)
                            yield frame_b
            elapsed = time.monotonic() - t_frame
            if elapsed < interval:
                time.sleep(interval - elapsed)
    finally:
        _gdi32.SelectObject(mem_dc, old_obj)
        _gdi32.DeleteObject(hbmp)
        _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(0, scr_dc)


def _mouse_btn_flags(button: str, right: bool) -> tuple[int, int]:
    b = str(button or "").strip().lower()
    if b == "right" or (not b and right):
        return 0x0008, 0x0010
    if b == "middle":
        return 0x0020, 0x0040
    return 0x0002, 0x0004


def ui_action(
    *,
    op: str,
    x: int = 0,
    y: int = 0,
    x2: int = 0,
    y2: int = 0,
    dx: int = 0,
    dy: int = 0,
    delta: int = 0,
    hdelta: int = 0,
    hwnd: int = 0,
    text: str = "",
    keys: list[str] | None = None,
    double: bool = False,
    right: bool = False,
    button: str = "",
    use_current: bool = False,
    press_enter: bool = False,
    backspaces: int = 0,
) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "windows_only"}

    act = str(op or "").strip().lower()

    # Delegate transparently to ChimeraLockUacHelper (SYSTEM in active session) when on Lock/Winlogon/UAC/SAS
    _sd_params = {
        "op": act,
        "x": int(x),
        "y": int(y),
        "x2": int(x2),
        "y2": int(y2),
        "dx": int(dx),
        "dy": int(dy),
        "delta": int(delta),
        "hdelta": int(hdelta),
        "hwnd": int(hwnd),
        "text": str(text or ""),
        "keys": list(keys or []),
        "double": bool(double),
        "right": bool(right),
        "button": str(button or ""),
        "use_current": bool(use_current),
        "press_enter": bool(press_enter),
        "backspaces": int(backspaces or 0),
    }
    if act in ("click", "mouse_down", "mouse_up", "move", "drag", "scroll") and not use_current:
        _pt_x: int | None = int(x)
        _pt_y: int | None = int(y)
    else:
        _pt_x, _pt_y = None, None
    _sd_needed = False
    try:
        from . import win_secure_desktop as _wsd

        try:
            _sd_needed = _wsd.should_use_secure_helper(act, keys=keys, x=_pt_x, y=_pt_y)
        except TypeError:
            _sd_needed = _wsd.should_use_secure_helper(act, keys=keys)
        if _sd_needed:
            _sd_res = _wsd.get_client().ui_action(_sd_params)
            if _sd_res is not None:
                if act in ("click", "mouse_down", "mouse_up", "hotkey"):
                    _wsd.invalidate_input_cache()
                return _sd_res
            if act == "send_sas" or (act == "hotkey" and _wsd.is_ctrl_alt_del(keys)):
                return {
                    "ok": False,
                    "op": "send_sas",
                    "error": "system_helper_not_running",
                    "secure_desktop_blocked": True,
                    "installer_script": "scripts/install_chimera_vdd_and_uac_helper.ps1",
                }
            if act == "wake_lockscreen":
                return {
                    "ok": False,
                    "op": "wake_lockscreen",
                    "error": "system_helper_not_running",
                    "secure_desktop_blocked": True,
                    "installer_script": "scripts/install_chimera_vdd_and_uac_helper.ps1",
                }
    except Exception:
        pass

    if act == "send_sas":
        return {"ok": False, "op": "send_sas", "error": "system_helper_unavailable", "secure_desktop_blocked": True}
    if act == "wake_lockscreen":
        return {"ok": False, "op": "wake_lockscreen", "error": "system_helper_unavailable", "secure_desktop_blocked": True}

    def _invalidate_sd_cache() -> None:
        try:
            from . import win_secure_desktop as _wsd_inv

            _wsd_inv.invalidate_input_cache()
        except Exception:
            pass

    def _set_cursor_pos_verified(ix: int, iy: int) -> bool:
        """Move cursor and verify Windows UIPI did not silently ignore SetCursorPos."""
        if not _user32.SetCursorPos(int(ix), int(iy)):
            return False
        vx = int(_user32.GetSystemMetrics(76))
        vy = int(_user32.GetSystemMetrics(77))
        vw = max(1, int(_user32.GetSystemMetrics(78)) or int(_user32.GetSystemMetrics(0)))
        vh = max(1, int(_user32.GetSystemMetrics(79)) or int(_user32.GetSystemMetrics(1)))
        exp_x = max(vx, min(vx + vw - 1, int(ix)))
        exp_y = max(vy, min(vy + vh - 1, int(iy)))
        ax, ay = _win_get_cursor_pos()
        return abs(ax - exp_x) <= 4 and abs(ay - exp_y) <= 4

    def _uipi_retry_if_blocked(local_res: dict[str, Any]) -> dict[str, Any]:
        if local_res.get("ok"):
            if _sd_needed:
                local_res["secure_desktop_warning"] = "session_locked_or_uipi_helper_offline"
            return local_res
        _invalidate_sd_cache()
        try:
            from . import win_secure_desktop as _wsd2

            retry = _wsd2.get_client().ui_action(_sd_params)
            if retry is not None:
                return retry
        except Exception:
            pass
        if _sd_needed:
            local_res["secure_desktop_blocked"] = True
            local_res["installer_script"] = "scripts/install_chimera_vdd_and_uac_helper.ps1"
        return local_res

    if act == "move":
        ix, iy = int(x), int(y)
        moved = _set_cursor_pos_verified(ix, iy)
        return _uipi_retry_if_blocked({"ok": moved, "op": "move", "x": ix, "y": iy})

    if act == "move_rel":
        cx, cy = _win_get_cursor_pos()
        vx = int(_user32.GetSystemMetrics(76))
        vy = int(_user32.GetSystemMetrics(77))
        vw = max(1, int(_user32.GetSystemMetrics(78)) or int(_user32.GetSystemMetrics(0)))
        vh = max(1, int(_user32.GetSystemMetrics(79)) or int(_user32.GetSystemMetrics(1)))
        nx = max(vx, min(vx + vw - 1, cx + int(dx)))
        ny = max(vy, min(vy + vh - 1, cy + int(dy)))
        moved = _set_cursor_pos_verified(nx, ny)
        return _uipi_retry_if_blocked({"ok": moved, "op": "move_rel", "x": nx, "y": ny})

    if act == "click":
        if not use_current:
            if not _set_cursor_pos_verified(int(x), int(y)):
                return _uipi_retry_if_blocked({"ok": False, "op": "click", "x": int(x), "y": int(y), "events": 0})
        else:
            x, y = _win_get_cursor_pos()
        down_flag, up_flag = _mouse_btn_flags(button, right)
        seq: list[_INPUT] = []
        reps = 2 if double else 1
        for _ in range(reps):
            seq.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=down_flag))))
            seq.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=up_flag))))
        sent = _send_inputs(seq)
        _invalidate_sd_cache()
        return _uipi_retry_if_blocked({"ok": sent > 0, "op": "click", "x": int(x), "y": int(y), "events": sent})

    if act == "mouse_down":
        if not use_current:
            if not _set_cursor_pos_verified(int(x), int(y)):
                return _uipi_retry_if_blocked({"ok": False, "op": "mouse_down", "x": int(x), "y": int(y)})
        else:
            x, y = _win_get_cursor_pos()
        down_flag, _ = _mouse_btn_flags(button, right)
        sent = _send_inputs([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=down_flag)))])
        _invalidate_sd_cache()
        return _uipi_retry_if_blocked({"ok": sent > 0, "op": "mouse_down", "x": int(x), "y": int(y)})

    if act == "mouse_up":
        if not use_current:
            if not _set_cursor_pos_verified(int(x), int(y)):
                return _uipi_retry_if_blocked({"ok": False, "op": "mouse_up", "x": int(x), "y": int(y)})
        else:
            x, y = _win_get_cursor_pos()
        _, up_flag = _mouse_btn_flags(button, right)
        sent = _send_inputs([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=up_flag)))])
        _invalidate_sd_cache()
        return _uipi_retry_if_blocked({"ok": sent > 0, "op": "mouse_up", "x": int(x), "y": int(y)})

    if act == "drag":
        sx, sy, ex, ey = int(x), int(y), int(x2), int(y2)
        if not _set_cursor_pos_verified(sx, sy):
            return _uipi_retry_if_blocked({"ok": False, "op": "drag", "from": [sx, sy], "to": [ex, ey]})
        _send_inputs([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=0x0002)))])
        steps = 8
        for i in range(1, steps + 1):
            ix = int(round(sx + (ex - sx) * (i / steps)))
            iy = int(round(sy + (ey - sy) * (i / steps)))
            _user32.SetCursorPos(ix, iy)
            time.sleep(0.012)
        _send_inputs([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=0x0004)))])
        _invalidate_sd_cache()
        return {"ok": True, "op": "drag", "from": [sx, sy], "to": [ex, ey]}

    if act == "scroll":
        if not use_current and (x != 0 or y != 0):
            if not _set_cursor_pos_verified(int(x), int(y)):
                return _uipi_retry_if_blocked({"ok": False, "op": "scroll", "delta": int(delta or 0), "hdelta": int(hdelta or 0)})
        seq_s: list[_INPUT] = []
        v_amt = int(delta or 0)
        h_amt = int(hdelta or 0)
        if v_amt == 0 and h_amt == 0:
            v_amt = -120
        if v_amt != 0:
            seq_s.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(mouseData=(v_amt & 0xFFFFFFFF), dwFlags=0x0800))))
        if h_amt != 0:
            seq_s.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(mouseData=(h_amt & 0xFFFFFFFF), dwFlags=0x1000))))
        sent = _send_inputs(seq_s)
        return _uipi_retry_if_blocked({"ok": sent > 0, "op": "scroll", "delta": v_amt, "hdelta": h_amt})

    if act == "wm_click":
        h = int(hwnd)
        if not h or not _user32.IsWindow(h):
            return {"ok": False, "error": f"invalid_hwnd:{h}"}
        # Ghost background click: PostMessage without moving physical cursor
        _user32.PostMessageW(h, 0x0201, 1, 0)  # WM_LBUTTONDOWN
        _user32.PostMessageW(h, 0x0202, 0, 0)  # WM_LBUTTONUP
        return {"ok": True, "op": "wm_click", "hwnd": h, "ghost_background": True}

    if act == "type_text":
        raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        bs_n = max(0, min(64, int(backspaces or 0)))
        if not raw and bs_n <= 0 and not press_enter:
            return {"ok": False, "error": "empty_text"}
        seq = []
        for _ in range(bs_n):
            seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x08, dwFlags=0))))
            seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x08, dwFlags=0x0002))))
        for ch in raw[:2000]:
            if ch == "\n":
                seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, dwFlags=0))))
                seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, dwFlags=0x0002))))
            elif ch == "\t":
                seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x09, dwFlags=0))))
                seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x09, dwFlags=0x0002))))
            else:
                # UTF-16LE code units safely handle both full Vietnamese Unicode & surrogate-pair emoji
                u16 = ch.encode("utf-16-le")
                for idx in range(0, len(u16), 2):
                    code = int.from_bytes(u16[idx : idx + 2], "little")
                    seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004))))
                    seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004 | 0x0002))))
        if press_enter:
            seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, dwFlags=0))))
            seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, dwFlags=0x0002))))
        sent = _send_inputs(seq)
        return _uipi_retry_if_blocked({"ok": sent > 0, "op": "type_text", "chars": len(raw[:2000]), "backspaces": bs_n, "events": sent})

    if act == "hotkey":
        klist = [str(k).strip().lower() for k in (keys or []) if str(k).strip()]
        if not klist or len(klist) > 4:
            return {"ok": False, "error": "invalid_hotkey_list"}
        vks: list[int] = []
        for k in klist:
            if k not in _VK_MAP:
                return {"ok": False, "error": f"unknown_key:{k}"}
            vks.append(_VK_MAP[k])
        seq = [_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, dwFlags=0))) for vk in vks]
        seq += [_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, dwFlags=0x0002))) for vk in reversed(vks)]
        sent = _send_inputs(seq)
        _invalidate_sd_cache()
        return _uipi_retry_if_blocked({"ok": sent > 0, "op": "hotkey", "keys": klist, "events": sent})

    return {"ok": False, "error": f"unknown_ui_op:{act}"}


def ui_action_batch(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Execute up to 32 coalesced pointer/keyboard actions in one round-trip."""
    if os.name != "nt":
        return {"ok": False, "error": "windows_only"}
    if not isinstance(events, list) or not events:
        return {"ok": False, "error": "empty_batch"}
    try:
        from . import win_secure_desktop as _wsd

        need_sd = _wsd.should_use_secure_helper("batch")
        if not need_sd:
            for ev in events[:32]:
                if isinstance(ev, dict) and not ev.get("use_current") and ("x" in ev and "y" in ev):
                    if _wsd.is_point_elevated_or_lock(int(ev.get("x") or 0), int(ev.get("y") or 0)):
                        need_sd = True
                        break
        if need_sd:
            res_sd = _wsd.get_client().ui_action_batch(events)
            if res_sd is not None:
                _wsd.invalidate_input_cache()
                return res_sd
    except Exception:
        pass
    done = 0
    last_res: dict[str, Any] = {"ok": True}
    for ev in events[:32]:
        if not isinstance(ev, dict):
            continue
        last_res = ui_action(
            op=str(ev.get("ui_op") or ev.get("op") or ""),
            x=int(ev.get("x") or 0),
            y=int(ev.get("y") or 0),
            x2=int(ev.get("x2") or 0),
            y2=int(ev.get("y2") or 0),
            dx=int(ev.get("dx") or 0),
            dy=int(ev.get("dy") or 0),
            delta=int(ev.get("delta") or 0),
            hdelta=int(ev.get("hdelta") or 0),
            hwnd=int(ev.get("hwnd") or 0),
            text=str(ev.get("text") or ""),
            keys=list(ev.get("keys") or []),
            double=bool(ev.get("double", False)),
            right=bool(ev.get("right", False)),
            button=str(ev.get("button") or ""),
            use_current=bool(ev.get("use_current", False)),
            press_enter=bool(ev.get("press_enter", False)),
        )
        done += 1
    cx, cy = _win_get_cursor_pos()
    return {"ok": bool(last_res.get("ok", True)), "count": done, "cursor": [cx, cy]}


# --- 3) Zero-Cloud Clipboard & Drop-Teleport ---

_CLIP_MAX_CHARS = 524_288
_CLIP_MAX_IMAGE_BYTES = 3_500_000
_CLIP_MAX_IMAGE_DIM = 8192
_CLIP_MAX_RAW_DIB_BYTES = 64 * 1024 * 1024


def clipboard_sequence() -> int:
    return int(_user32.GetClipboardSequenceNumber()) if os.name == 'nt' else 0


def _clip_sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _clip_sha256_text(text: str) -> str:
    return _clip_sha256_bytes(text.encode('utf-8'))


def _clip_dimensions(w, h):
    if min(w, h) < 1 or max(w, h) > _CLIP_MAX_IMAGE_DIM or w * h * 4 > _CLIP_MAX_RAW_DIB_BYTES:
        raise ValueError('clipboard_image_too_large')


def _dib_to_png_bytes(dib: bytes, *, max_bytes: int = _CLIP_MAX_IMAGE_BYTES) -> tuple[bytes, int, int]:
    import io
    from PIL import Image
    if not 40 <= len(dib) <= _CLIP_MAX_RAW_DIB_BYTES:
        raise ValueError('invalid_dib')
    size = struct.unpack_from('<I', dib)[0]
    if 40 <= size <= len(dib):
        bits, compression = struct.unpack_from('<HI', dib, 14)
        used = struct.unpack_from('<I', dib, 32)[0]
        palette = 4 * (used or (1 << bits if bits <= 8 else 0))
        if size == 40 and compression == 3:
            palette += 12
    elif size == 12:
        bits = struct.unpack_from('<H', dib, 10)[0]
        palette = (1 << bits) * 3 if bits <= 8 else 0
    else:
        raise ValueError('invalid_dib')
    if size + palette >= len(dib):
        raise ValueError('invalid_dib')
    header = b'BM' + struct.pack('<IHHI', len(dib) + 14, 0, 0, 14 + size + palette)
    with Image.open(io.BytesIO(header + dib), formats=['BMP']) as source:
        _clip_dimensions(*source.size)
        im = source
        for attempt in range(4):
            buf = io.BytesIO()
            im.save(buf, 'PNG', compress_level=1)
            raw = buf.getvalue()
            if len(raw) <= max_bytes:
                return raw, im.width, im.height
            if attempt < 3:
                scale = min(.85, (max(0, max_bytes) / len(raw)) ** .5)
                im = im.resize(tuple(max(1, int(n * scale)) for n in im.size))
    raise ValueError('clipboard_image_too_large')


def _clip_command(cmd, timeout, data=None):
    try:
        proc = subprocess.run(cmd, input=data, env=_linux_session_env(), timeout=timeout,
                              stdout=subprocess.PIPE if data is None else subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)
        if proc.returncode == 0:
            return proc.stdout or b''
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _clip_open():
    for _ in range(5):
        if _user32.OpenClipboard(0):
            return True
        time.sleep(.02)
    return False


def _clip_read_win(fmt):
    if not _clip_open():
        raise ValueError('clipboard_locked')
    try:
        handle = _user32.GetClipboardData(fmt)
        if not handle:
            return '' if fmt == 13 else b''
        if fmt == 8:
            size = int(_kernel32.GlobalSize(handle))
            if not 40 <= size <= _CLIP_MAX_RAW_DIB_BYTES:
                raise ValueError('clipboard_image_too_large')
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            raise ValueError('clipboard_locked')
        try:
            return ctypes.wstring_at(ptr) if fmt == 13 else ctypes.string_at(ptr, size)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def clipboard_get(*, max_chars: int = _CLIP_MAX_CHARS) -> dict[str, Any]:
    limit = max(0, min(max_chars, _CLIP_MAX_CHARS))
    txt = ''
    try:
        if os.name == 'nt':
            txt = _clip_read_win(13)
        else:
            for cmd in (['wl-paste', '--no-newline', '--type', 'text/plain;charset=utf-8'],
                        ['wl-paste', '--no-newline'], ['xclip', '-o', '-selection', 'clipboard']):
                raw = _clip_command(cmd, 2.5)
                if raw is not None:
                    txt = raw.decode('utf-8', 'replace')
                    break
        return dict(ok=True, text=txt[:limit], chars=len(txt), truncated=len(txt) > limit,
                    seq=clipboard_sequence(), sha256=_clip_sha256_text(txt) if txt and len(txt) <= limit else '')
    except UnicodeError:
        return dict(ok=False, error='invalid_clipboard_text')
    except ValueError as exc:
        return dict(ok=False, error=str(exc))


def _clip_write(fmt, data, auto_paste):
    if os.name != 'nt':
        mime = 'image/png' if fmt == 8 else 'text/plain;charset=utf-8'
        for cmd in (['wl-copy', '--type', mime], ['xclip', '-i', '-selection', 'clipboard', '-t', mime if fmt == 8 else 'UTF8_STRING']):
            if _clip_command(cmd, 3, data) is not None:
                break
        else:
            return dict(ok=False, error='clipboard_tool_not_found')
    else:
        if not _clip_open():
            return dict(ok=False, error='clipboard_locked')
        handle = None
        transferred = False
        try:
            handle = _kernel32.GlobalAlloc(2, len(data))
            if not handle:
                return dict(ok=False, error='global_alloc_failed')
            ptr = _kernel32.GlobalLock(handle)
            if not ptr:
                return dict(ok=False, error='global_lock_failed')
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                _kernel32.GlobalUnlock(handle)
            if not _user32.EmptyClipboard() or not _user32.SetClipboardData(fmt, handle):
                return dict(ok=False, error='set_clipboard_failed')
            transferred = True
        finally:
            if handle and not transferred:
                _kernel32.GlobalFree(handle)
            _user32.CloseClipboard()
    seq = clipboard_sequence()
    pasted = False
    if auto_paste:
        time.sleep(.05)
        pasted = bool(ui_action(op='hotkey', keys=['ctrl', 'v']).get('ok'))
    return dict(ok=True, seq=seq, pasted=pasted)


def clipboard_set(text: str, *, auto_paste: bool = False) -> dict[str, Any]:
    val = str(text or '')
    if len(val) > _CLIP_MAX_CHARS or '\x00' in val:
        return dict(ok=False, error='invalid_clipboard_text')
    try:
        data = (val + '\x00').encode('utf-16le') if os.name == 'nt' else val.encode('utf-8')
    except UnicodeError:
        return dict(ok=False, error='invalid_clipboard_text')
    result = _clip_write(13, data, auto_paste)
    if result['ok']:
        result.update(chars=len(val), sha256=_clip_sha256_text(val) if val else '')
    return result


def _clip_types():
    return (_clip_command(['wl-paste', '--list-types'], 2) or b'').decode('ascii', 'ignore').splitlines()


def clipboard_get_image_png(*, max_bytes: int = _CLIP_MAX_IMAGE_BYTES) -> dict[str, Any]:
    limit = min(max_bytes, _CLIP_MAX_IMAGE_BYTES)
    result = dict(ok=True, kind='empty', bytes=0, sha256='', seq=clipboard_sequence())
    try:
        if os.name == 'nt':
            if not _user32.IsClipboardFormatAvailable(8):
                return result
            raw, w, h = _dib_to_png_bytes(_clip_read_win(8), max_bytes=limit)
        else:
            if 'image/png' not in _clip_types():
                return result
            raw = _clip_command(['wl-paste', '--type', 'image/png'], 3)
            if not raw or not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw) < 24:
                return dict(ok=False, error='invalid_png')
            w, h = struct.unpack_from('>II', raw, 16)
            _clip_dimensions(w, h)
            if len(raw) > limit:
                raise ValueError('clipboard_image_too_large')
        result.update(kind='image', mime='image/png', data_b64=base64.b64encode(raw).decode('ascii'),
                      bytes=len(raw), width=w, height=h, sha256=_clip_sha256_bytes(raw))
        return result
    except (ImportError, ValueError, OSError, OverflowError) as exc:
        return dict(ok=False, error=str(exc) if isinstance(exc, ValueError) else 'clipboard_image_read_failed')


def clipboard_set_image_png(data_b64: str, *, auto_paste: bool = False) -> dict[str, Any]:
    import io
    if not data_b64 or len(data_b64) > 4 * ((_CLIP_MAX_IMAGE_BYTES + 2) // 3):
        return dict(ok=False, error='invalid_png_size')
    try:
        from PIL import Image
        raw = base64.b64decode(data_b64, validate=True)
        if len(raw) > _CLIP_MAX_IMAGE_BYTES:
            return dict(ok=False, error='clipboard_image_too_large')
        with Image.open(io.BytesIO(raw), formats=['PNG']) as im:
            w, h = im.size
            _clip_dimensions(w, h)
            im.load()
            data = raw
            if os.name == 'nt':
                buf = io.BytesIO()
                im.convert('RGB').save(buf, 'BMP')
                data = buf.getvalue()[14:]
    except Exception:
        return dict(ok=False, error='invalid_clipboard_image')
    result = _clip_write(8, data, auto_paste)
    if result['ok']:
        result.update(kind='image', bytes=len(raw), width=w, height=h, sha256=_clip_sha256_bytes(raw))
    return result


def clipboard_poll(*, last_seq: int = -1, last_hash: str = '', include_image: bool = True,
                   max_chars: int = _CLIP_MAX_CHARS, max_image_bytes: int = _CLIP_MAX_IMAGE_BYTES,
                   baseline_only: bool = False) -> dict[str, Any]:
    seq = clipboard_sequence()
    meta = dict(ok=True, changed=False, seq=seq, kind='empty', sha256='')
    if os.name == 'nt':
        if last_seq >= 0 and seq == last_seq and not baseline_only:
            return dict(ok=True, changed=False, seq=seq, kind='unchanged')
        text = _user32.IsClipboardFormatAvailable(13)
        image = include_image and _user32.IsClipboardFormatAvailable(8)
    else:
        meta['mode'] = 'mutter_push'
        types = _clip_types()
        text = any(m in types for m in ('text/plain', 'text/plain;charset=utf-8', 'UTF8_STRING'))
        image = include_image and 'image/png' in types
    for kind, present in [('text', text), ('image', image)]:
        if not present:
            continue
        item = clipboard_get(max_chars=max_chars) if kind == 'text' else clipboard_get_image_png(max_bytes=max_image_bytes)
        if item.get('truncated') or item.get('error') == 'clipboard_image_too_large':
            return dict(meta, kind='too_large', chars=item.get('chars', 0))
        if not item.get('ok'):
            return dict(ok=False, changed=False, error=item.get('error'))
        if seq != clipboard_sequence():
            return dict(ok=False, changed=False, error='clipboard_changed_during_read')
        digest = item.get('sha256')
        if digest:
            meta.update(kind=kind, sha256=digest)
            if not baseline_only and digest != last_hash:
                meta.update(item, changed=True)
            break
    return meta


def paste_image(
    filename: str,
    data_b64: str,
    *,
    caption: str = "",
    auto_paste: bool = True,
    press_enter: bool = False,
) -> dict[str, Any]:
    """Copy a mobile/camera photo into OS image clipboard (CF_DIB / wl-copy image/png) and paste into active chat."""
    import io

    safe_name = _safe_filename(filename or f"photo_{int(time.time())}.jpg")
    raw = base64.b64decode(str(data_b64 or "").encode("ascii"), validate=False)
    if not raw:
        return {"ok": False, "error": "empty_image"}
    if len(raw) > _MAX_DROP_BYTES:
        return {"ok": False, "error": f"image_too_large:{len(raw)}>{_MAX_DROP_BYTES}"}

    # Save archival copy to Desktop\ChimeraInbox
    inbox = _inbox_dir()
    dst = inbox / safe_name
    tmp = inbox / f".{safe_name}.{os.getpid()}.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, dst)

    img_w = 0
    img_h = 0
    cap_txt = str(caption or "")

    if os.name != "nt":
        # Linux Wayland (`svhome`): convert to PNG if needed & feed `wl-copy --type image/png`
        png_bytes = raw
        try:
            from PIL import Image  # type: ignore

            im = Image.open(io.BytesIO(raw))
            img_w, img_h = im.size
            if (im.format or "").upper() != "PNG":
                out_bio = io.BytesIO()
                im.convert("RGBA").save(out_bio, format="PNG")
                png_bytes = out_bio.getvalue()
        except Exception:
            pass
        env = _linux_session_env()
        copied = False
        for cmd in (["wl-copy", "--type", "image/png"], ["xclip", "-i", "-selection", "clipboard", "-t", "image/png"]):
            try:
                p = subprocess.run(cmd, input=png_bytes, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, timeout=4.0, check=False)
                if p.returncode == 0:
                    copied = True
                    break
            except FileNotFoundError:
                continue
        return {
            "ok": copied,
            "os": "linux",
            "clipboard_image": copied,
            "path": str(dst),
            "bytes": len(raw),
            "width": img_w,
            "height": img_h,
            "pasted": False,
            "client_paste_needed": True,
            "error": "" if copied else "linux_image_clipboard_failed",
        }

    # Windows: decode any image format -> 24-bit RGB BMP -> strip 14B file header -> CF_DIB (format 8)
    try:
        from PIL import Image  # type: ignore

        im = Image.open(io.BytesIO(raw)).convert("RGB")
        img_w, img_h = im.size
        bio = io.BytesIO()
        im.save(bio, format="BMP")
        dib = bio.getvalue()[14:]
    except Exception as exc:
        return {"ok": False, "error": f"image_decode_failed:{exc}", "path": str(dst)}

    opened = False
    for _ in range(6):
        if _user32.OpenClipboard(0):
            opened = True
            break
        time.sleep(0.025)
    if not opened:
        return {"ok": False, "error": "clipboard_locked", "path": str(dst)}

    hmem = None
    transferred = False
    try:
        _user32.EmptyClipboard()
        hmem = _kernel32.GlobalAlloc(0x0002, len(dib))  # GMEM_MOVEABLE
        if not hmem:
            return {"ok": False, "error": "global_alloc_failed", "path": str(dst)}
        ptr = _kernel32.GlobalLock(hmem)
        if not ptr:
            return {"ok": False, "error": "global_lock_failed", "path": str(dst)}
        try:
            ctypes.memmove(ptr, dib, len(dib))
        finally:
            _kernel32.GlobalUnlock(hmem)
        if not _user32.SetClipboardData(8, hmem):  # CF_DIB = 8
            return {"ok": False, "error": "set_clipboard_dib_failed", "path": str(dst)}
        transferred = True
    finally:
        if hmem and not transferred:
            _kernel32.GlobalFree(hmem)
        _user32.CloseClipboard()

    pasted = False
    typed_caption = False
    if auto_paste:
        time.sleep(0.06)
        res_v = ui_action(op="hotkey", keys=["ctrl", "v"])
        pasted = bool(res_v.get("ok"))
        if cap_txt:
            time.sleep(0.24)
            res_t = ui_action(op="type_text", text=cap_txt, press_enter=press_enter)
            typed_caption = bool(res_t.get("ok"))
        elif press_enter:
            time.sleep(0.28)
            ui_action(op="hotkey", keys=["enter"])

    return {
        "ok": True,
        "os": "windows",
        "clipboard_image": True,
        "path": str(dst),
        "bytes": len(raw),
        "width": img_w,
        "height": img_h,
        "pasted": pasted,
        "typed_caption": typed_caption,
    }


def drop_file(filename: str, data_b64: str, *, copy_path_to_clipboard: bool = True) -> dict[str, Any]:
    safe_name = _safe_filename(filename)
    raw = base64.b64decode(str(data_b64 or "").encode("ascii"), validate=False)
    if len(raw) > _MAX_DROP_BYTES:
        return {"ok": False, "error": f"file_too_large:{len(raw)}>{_MAX_DROP_BYTES}"}
    inbox = _inbox_dir()
    dst = inbox / safe_name
    tmp = inbox / f".{safe_name}.{os.getpid()}.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, dst)
    sha = hashlib.sha256(raw).hexdigest()
    copied = False
    if copy_path_to_clipboard:
        copied = bool(clipboard_set(str(dst)).get("ok"))
    return {
        "ok": True,
        "filename": safe_name,
        "path": str(dst),
        "bytes": len(raw),
        "sha256": sha,
        "path_copied": copied,
    }


def list_inbox(*, limit: int = 25) -> dict[str, Any]:
    inbox = _inbox_dir()
    items = []
    for p in sorted(inbox.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file() and not p.name.startswith("."):
            st = p.stat()
            items.append(
                {
                    "filename": p.name,
                    "bytes": st.st_size,
                    "mtime": round(st.st_mtime, 1),
                    "path": str(p),
                }
            )
            if len(items) >= max(1, min(100, int(limit))):
                break
    return {"ok": True, "inbox_dir": str(inbox), "count": len(items), "files": items}


def download_inbox(filename: str) -> dict[str, Any]:
    safe_name = _safe_filename(filename)
    fp = _inbox_dir() / safe_name
    if not fp.is_file():
        return {"ok": False, "error": f"inbox_file_not_found:{safe_name}"}
    size = fp.stat().st_size
    if size > _MAX_INBOX_DOWNLOAD_BYTES:
        return {"ok": False, "error": f"inbox_file_too_large:{size}>{_MAX_INBOX_DOWNLOAD_BYTES}"}
    raw = fp.read_bytes()
    return {
        "ok": True,
        "filename": safe_name,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "data_b64": base64.b64encode(raw).decode("ascii"),
    }


# --- 4) Ghost-Desktop / Display Probe ---

def display_status() -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": True, "os": platform.system().lower(), "displays": [], "virtual_display_detected": False}
    displays = []
    idx = 0
    while idx < 16:
        dd = _DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
        if not _user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
            break
        active = bool(dd.StateFlags & 0x00000001)
        primary = bool(dd.StateFlags & 0x00000004)
        if active or dd.DeviceString:
            displays.append(
                {
                    "device": dd.DeviceName,
                    "adapter": dd.DeviceString,
                    "active": active,
                    "primary": primary,
                }
            )
        idx += 1
    active_displays = [d for d in displays if d["active"]]
    vdd = any(
        any(tok in (d["adapter"] or "").lower() for tok in ("virtual", "parsec", "idd", "indirect"))
        for d in active_displays
    )
    return {
        "ok": True,
        "os": "windows",
        "monitor_count": int(_user32.GetSystemMetrics(80)),  # SM_CMONITORS
        "virtual_width": int(_user32.GetSystemMetrics(78)),
        "virtual_height": int(_user32.GetSystemMetrics(79)),
        "virtual_display_detected": vdd,
        "displays": active_displays,
    }


# --- 5) Voice-to-Swarm / Intent & Quick Console ---

def _resolve_local_tquota_token() -> str:
    for env_k in ("TQOUTA_PROXY_API_KEY", "TQUOTA_PROXY_API_KEY"):
        val = str(os.environ.get(env_k) or "").strip()
        if val:
            return val
    try:
        cl_path = Path.home() / ".claude" / "settings.json"
        if cl_path.is_file():
            d = json.loads(cl_path.read_text(encoding="utf-8", errors="ignore"))
            env_map = d.get("env") if isinstance(d, dict) else None
            if isinstance(env_map, dict) and "12500" in str(env_map.get("ANTHROPIC_BASE_URL") or ""):
                tok = str(env_map.get("ANTHROPIC_AUTH_TOKEN") or env_map.get("ANTHROPIC_API_KEY") or "").strip()
                if tok:
                    return tok
    except Exception:
        pass
    return "tqouta-local"


def _local_ram_summary() -> str:
    if os.name == "nt":
        try:
            class _MSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            m = _MSEX()
            m.dwLength = ctypes.sizeof(_MSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                tot = m.ullTotalPhys / (1024.0 ** 3)
                free = m.ullAvailPhys / (1024.0 ** 3)
                return f"{free:.2f}/{tot:.2f} GB free ({m.dwMemoryLoad}% used)"
        except Exception:
            pass
    if os.name != "nt":
        try:
            mem: dict[str, int] = {}
            for ln in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    mem[k.strip()] = int(v.strip().split()[0])
            tot = mem.get("MemTotal", 0) / (1024.0 * 1024.0)
            avail = mem.get("MemAvailable", 0) / (1024.0 * 1024.0)
            if tot > 0:
                used_pct = int(round((1.0 - avail / tot) * 100.0))
                return f"{avail:.2f}/{tot:.2f} GB free ({used_pct}% used)"
        except Exception:
            pass
    return "unknown"


def run_intent(
    prompt: str,
    *,
    mode: str = "agent",
    timeout_s: float = 15.0,
    tquota_url: str = "http://127.0.0.1:12500",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    text = str(prompt or "").strip()
    if not text:
        return {"ok": False, "error": "empty_prompt"}

    m = str(mode or "agent").strip().lower()
    cap_timeout = max(2.0, min(25.0, float(timeout_s or 15.0)))

    if m == "cmd":
        try:
            if os.name == "nt":
                wrapped = (
                    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                    "$OutputEncoding = [Console]::OutputEncoding; "
                    + text
                )
                argv = ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", wrapped]
            else:
                argv = ["bash", "-lc", text]
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=cap_timeout,
                check=False,
            )
            return {
                "ok": proc.returncode == 0,
                "mode": "cmd",
                "exit_code": proc.returncode,
                "stdout": (proc.stdout or "")[:8192],
                "stderr": (proc.stderr or "")[:4096],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "mode": "cmd", "error": f"cmd_timeout_{cap_timeout}s"}
        except Exception as exc:
            return {"ok": False, "mode": "cmd", "error": str(exc)}

    # Mode "agent": build compact live context and query local Tqouta relay (fallback local summary)
    win_snap = list_windows(limit=10)
    disp_snap = display_status()
    inbox_snap = list_inbox(limit=5)
    ctx_lines = [
        f"Host: {platform.node()} ({platform.system()}, {os.cpu_count() or 0} threads)",
        f"RAM: {_local_ram_summary()}",
        f"Monitors: {disp_snap.get('monitor_count', 0)} ({disp_snap.get('virtual_width', 0)}x{disp_snap.get('virtual_height', 0)})",
        "Top Windows: " + ", ".join(f"{w['process']}({w['rss_mb']}MB): {w['title'][:45]}" for w in (win_snap.get("windows") or [])[:6]),
        "Inbox files: " + ", ".join(f["filename"] for f in (inbox_snap.get("files") or [])[:5]),
    ]
    system_prompt = (
        "You are CHIMERA Remote Copilot on the user's own PC. Answer concisely in Vietnamese "
        "based on the live telemetry below. If the user asks to run a command or click something, "
        "give the exact 1-line command or step clearly.\n" + "\n".join(ctx_lines)
    )

    reply = ""
    model_used = ""
    relay_err = ""
    token = _resolve_local_tquota_token()
    base = tquota_url.rstrip("/")
    candidates = ["gpt-6-luna", "gpt-5.6-luna", "gpt-6-sol", "gpt-6.2-sol"]
    try:
        with urllib.request.urlopen(f"{base}/v1/models", timeout=2.0) as mr:
            mbody = json.loads(mr.read().decode("utf-8", "replace"))
        mids = [str(x.get("id") or "") for x in (mbody.get("data") or []) if isinstance(x, dict) and x.get("id")]
        # Prefer fast OpenAI-chat compatible models on /v1/chat/completions (skip agy/ native routes)
        ordered: list[str] = []
        for pref in ("gpt-6-luna", "gpt-5.6-luna", "gpt-6-sol", "gpt-6.2-sol"):
            if pref in mids and pref not in ordered:
                ordered.append(pref)
        for mid in mids:
            if not mid.startswith("agy/") and mid not in ordered:
                ordered.append(mid)
        if ordered:
            candidates = ordered[:3]
    except Exception:
        pass

    for chosen_model in candidates[:2]:
        try:
            payload = json.dumps(
                {
                    "model": chosen_model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": text},
                    ],
                    "max_tokens": 320,
                    "stream": False,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{base}/v1/chat/completions",
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req, timeout=min(cap_timeout, 18.0)) as r:
                body = json.loads(r.read().decode("utf-8", "replace"))
            choices = body.get("choices") or []
            if choices:
                reply = str(((choices[0].get("message") or {}).get("content")) or "").strip()
                model_used = str(body.get("model") or chosen_model)
                if reply:
                    break
        except Exception as exc:
            relay_err = f"{chosen_model}: {exc}"

    if not reply:
        reply = (
            "[CHIMERA Local Snapshot — Tqouta relay không trả lời nhanh]\n"
            + "\n".join(ctx_lines)
            + (f"\n(relay note: {relay_err[:120]})" if relay_err else "")
        )
        model_used = "local-telemetry-fallback"

    return {
        "ok": True,
        "mode": "agent",
        "model": model_used,
        "reply": reply,
        "windows_count": win_snap.get("total", 0),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


_MOBILE_FIT_SAVED: dict[int, tuple[int, int, int, int]] = {}


def _classify_app_profile(proc_name: str, title: str) -> str:
    p = (proc_name or "").lower()
    t = (title or "").lower()
    if any(k in p for k in ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi")):
        return "browser"
    if (
        any(k in p for k in ("antigravity", "code", "cursor", "windsurf", "devenv", "pycharm"))
        or any(k in t for k in ("antigravity", "visual studio code", "cursor", "chimera-tp"))
    ):
        return "ide"
    if (
        any(k in p for k in ("zalo", "telegram", "teams", "discord", "slack", "messenger", "whatsapp"))
        or any(k in t for k in ("zalo", "telegram", "discord", "messenger", "whatsapp"))
    ):
        return "chat"
    if any(k in p for k in ("windowsterminal", "powershell", "pwsh", "cmd", "wt", "alacritty", "wezterm")):
        return "terminal"
    if "explorer" in p:
        return "explorer"
    return "desktop"


def get_smart_context(*, max_elements: int = 24) -> dict[str, Any]:
    """Return active foreground app profile + interactive UI element bounds (<2ms zero-spawn)."""
    t0 = time.perf_counter()
    if os.name != "nt":
        return {
            "ok": True,
            "hwnd": 0,
            "process": "gnome-shell",
            "title": "Desktop",
            "profile": "desktop",
            "rect": {"left": 0, "top": 0, "width": 1366, "height": 768},
            "elements": [],
            "mobile_fit_active": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    try:
        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            return {"ok": True, "hwnd": 0, "process": "", "title": "", "profile": "desktop", "elements": [], "mobile_fit_active": False}
        pid = _wt.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name, _ = _win_proc_info(int(pid.value))
        tlen = _user32.GetWindowTextLengthW(hwnd)
        title = ""
        if tlen > 0:
            tb = ctypes.create_unicode_buffer(min(256, tlen + 1))
            _user32.GetWindowTextW(hwnd, tb, len(tb))
            title = tb.value
        wr = _wt.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(wr))
        rect = {
            "left": int(wr.left),
            "top": int(wr.top),
            "width": max(1, int(wr.right - wr.left)),
            "height": max(1, int(wr.bottom - wr.top)),
        }
        profile = _classify_app_profile(proc_name, title)
        cap = max(8, min(32, int(max_elements)))
        elements: list[dict[str, Any]] = []
        # Fast O(1) geometric window caption targets (Close / Max / Min) for zero-miss mobile taps
        if rect["width"] >= 260 and rect["height"] >= 140:
            top_y = max(0, rect["top"])
            right_x = rect["left"] + rect["width"]
            for idx, lbl in enumerate(("Close", "Maximize", "Minimize")):
                bx = right_x - 46 * (idx + 1)
                if bx > rect["left"] + 40:
                    elements.append({
                        "name": lbl,
                        "role": "Button",
                        "x": int(bx),
                        "y": int(top_y),
                        "w": 46,
                        "h": 32,
                        "cx": int(bx + 23),
                        "cy": int(top_y + 16),
                    })
        # Pure-ctypes zero-spawn EnumChildWindows (<1.5ms, never spawns PowerShell!)
        try:
            EnumChild = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)

            def _cb(ch: int, _lp: int) -> bool:
                if len(elements) >= cap:
                    return False
                if not _user32.IsWindowVisible(ch):
                    return True
                r = _wt.RECT()
                _user32.GetWindowRect(ch, ctypes.byref(r))
                w_n = int(r.right - r.left)
                h_n = int(r.bottom - r.top)
                if w_n < 12 or h_n < 12 or w_n > 900 or h_n > 220:
                    return True
                cbuf = ctypes.create_unicode_buffer(64)
                _user32.GetClassNameW(ch, cbuf, 64)
                cls_l = cbuf.value.lower()
                t_l = _user32.GetWindowTextLengthW(ch)
                nm = ""
                if t_l > 0:
                    nb = ctypes.create_unicode_buffer(min(64, t_l + 1))
                    _user32.GetWindowTextW(ch, nb, len(nb))
                    nm = nb.value.strip()
                if not nm and cls_l not in ("edit", "button", "combobox", "richedit20w"):
                    return True
                elements.append({
                    "name": (nm or cbuf.value)[:36],
                    "role": cbuf.value[:24],
                    "x": int(r.left),
                    "y": int(r.top),
                    "w": w_n,
                    "h": h_n,
                    "cx": int(r.left + w_n // 2),
                    "cy": int(r.top + h_n // 2),
                })
                return True

            _user32.EnumChildWindows(hwnd, EnumChild(_cb), 0)
        except Exception:
            pass
        return {
            "ok": True,
            "hwnd": hwnd,
            "pid": int(pid.value),
            "process": proc_name,
            "title": title[:80],
            "profile": profile,
            "rect": rect,
            "elements": elements[:cap],
            "mobile_fit_active": hwnd in _MOBILE_FIT_SAVED,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}


def fit_window_mobile(*, enable: bool = True, target_w: int = 540, target_h: int = 940, hwnd: int = 0) -> dict[str, Any]:
    """Temporarily resize the active Windows app window to a crisp mobile-portrait aspect ratio (and restore cleanly)."""
    if os.name != "nt":
        return {"ok": False, "error": "windows_only"}
    try:
        if not enable:
            restored = 0
            for h_saved, (lx, ty, ww, hh) in list(_MOBILE_FIT_SAVED.items()):
                try:
                    if _user32.IsWindow(h_saved):
                        _user32.ShowWindow(h_saved, 9)  # SW_RESTORE
                        _user32.MoveWindow(h_saved, lx, ty, ww, hh, True)
                        restored += 1
                except Exception:
                    pass
                _MOBILE_FIT_SAVED.pop(h_saved, None)
            return {"ok": True, "active": False, "restored": restored}

        target = int(hwnd or _user32.GetForegroundWindow() or 0)
        if not target:
            return {"ok": False, "error": "no_foreground_window"}
        cls_buf = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(target, cls_buf, 64)
        if cls_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return {"ok": False, "error": "cannot_fit_desktop_shell"}

        wr = _wt.RECT()
        if not _user32.GetWindowRect(target, ctypes.byref(wr)):
            return {"ok": False, "error": "get_rect_failed"}
        if target not in _MOBILE_FIT_SAVED:
            _MOBILE_FIT_SAVED[target] = (
                int(wr.left), int(wr.top), max(200, int(wr.right - wr.left)), max(200, int(wr.bottom - wr.top))
            )

        # Pick monitor containing window center
        cx = (wr.left + wr.right) // 2
        cy = (wr.top + wr.bottom) // 2
        mons = list_monitors()
        mon = mons[0] if mons else {"left": 0, "top": 0, "width": 1920, "height": 1080}
        for m in mons:
            if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                mon = m
                break
        nw = max(420, min(int(target_w), mon["width"] - 24))
        nh = max(640, min(int(target_h), mon["height"] - 56))
        nx = int(mon["left"] + 12)
        ny = int(mon["top"] + 12)
        _user32.ShowWindow(target, 9)  # SW_RESTORE (unmaximize cleanly)
        _user32.MoveWindow(target, nx, ny, nw, nh, True)
        time.sleep(0.05)
        wr2 = _wt.RECT()
        _user32.GetWindowRect(target, ctypes.byref(wr2))
        return {
            "ok": True,
            "active": True,
            "hwnd": target,
            "rect": {
                "left": int(wr2.left),
                "top": int(wr2.top),
                "width": max(1, int(wr2.right - wr2.left)),
                "height": max(1, int(wr2.bottom - wr2.top)),
            },
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}


def dispatch_remote_control(op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Unified router for `/v1/topology/remote-control`."""
    p = payload if isinstance(payload, dict) else {}
    act = str(op or p.get("op") or "windows").strip().lower()

    if act == "windows":
        return list_windows(limit=int(p.get("limit") or 25))
    if act == "window_focus":
        return focus_window(int(p.get("hwnd") or 0))
    if act == "window_peek":
        return peek_window(
            int(p.get("hwnd") or 0),
            max_width=int(p.get("max_width") or 860),
            prefer_jpeg=bool(p.get("prefer_jpeg", True)),
        )
    if act == "process_stasis":
        return process_stasis(int(p.get("pid") or 0), state=str(p.get("state") or "suspend"))
    if act == "process_kill":
        return process_kill(int(p.get("pid") or 0), confirm=bool(p.get("confirm", False)))
    if act == "ui_tree":
        return get_ui_tree(
            int(p.get("hwnd") or 0),
            max_nodes=int(p.get("max_nodes") or 45),
            deep_uia=bool(p.get("deep_uia", False)),
        )
    if act == "ui_action":
        if isinstance(p.get("batch"), list):
            return ui_action_batch(p["batch"])
        return ui_action(
            op=str(p.get("ui_op") or p.get("action_op") or ""),
            x=int(p.get("x") or 0),
            y=int(p.get("y") or 0),
            x2=int(p.get("x2") or 0),
            y2=int(p.get("y2") or 0),
            dx=int(p.get("dx") or 0),
            dy=int(p.get("dy") or 0),
            delta=int(p.get("delta") or 0),
            hdelta=int(p.get("hdelta") or 0),
            hwnd=int(p.get("hwnd") or 0),
            text=str(p.get("text") or ""),
            keys=list(p.get("keys") or []),
            double=bool(p.get("double", False)),
            right=bool(p.get("right", False)),
            button=str(p.get("button") or ""),
            use_current=bool(p.get("use_current", False)),
            press_enter=bool(p.get("press_enter", False)),
        )
    if act == "monitors":
        return {"ok": True, "monitors": list_monitors()}
    if act == "clipboard_get":
        return clipboard_get(max_chars=int(p.get('max_chars') or _CLIP_MAX_CHARS))
    if act == 'clipboard_get_image':
        return clipboard_get_image_png(max_bytes=int(p.get('max_bytes') or _CLIP_MAX_IMAGE_BYTES))
    if act == 'clipboard_set_image':
        return clipboard_set_image_png(str(p.get('data_b64') or ''), auto_paste=bool(p.get('auto_paste')))
    if act == 'clipboard_poll':
        return clipboard_poll(last_seq=int(p.get('last_seq', -1)), last_hash=str(p.get('last_hash') or ''),
                              include_image=bool(p.get('include_image', True)), baseline_only=bool(p.get('baseline_only')),
                              max_chars=int(p.get('max_chars') or _CLIP_MAX_CHARS),
                              max_image_bytes=int(p.get('max_image_bytes') or _CLIP_MAX_IMAGE_BYTES))
    if act == "clipboard_set":
        return clipboard_set(str(p.get("text") or ""), auto_paste=bool(p.get("auto_paste", False)))
    if act == "paste_image":
        return paste_image(
            str(p.get("filename") or ""),
            str(p.get("data_b64") or ""),
            caption=str(p.get("caption") or ""),
            auto_paste=bool(p.get("auto_paste", True)),
            press_enter=bool(p.get("press_enter", False)),
        )
    if act == "drop_file":
        return drop_file(
            str(p.get("filename") or ""),
            str(p.get("data_b64") or ""),
            copy_path_to_clipboard=bool(p.get("copy_path_to_clipboard", True)),
        )
    if act == "list_inbox":
        return list_inbox(limit=int(p.get("limit") or 25))
    if act == "download_inbox":
        return download_inbox(str(p.get("filename") or ""))
    if act == "fs_list":
        from . import file_beam as _fb

        return _fb.fs_list(str(p.get("path") or ""), limit=int(p.get("limit") or 240))
    if act == "fs_mkdir":
        from . import file_beam as _fb

        return _fb.fs_mkdir(str(p.get("parent") or ""), str(p.get("name") or ""))
    if act == "fs_open":
        from . import file_beam as _fb

        return _fb.fs_open(str(p.get("path") or ""))
    if act == "display_status":
        return display_status()
    if act == "smart_context":
        return get_smart_context(max_elements=int(p.get("max_elements") or 24))
    if act == "fit_window_mobile":
        return fit_window_mobile(
            enable=bool(p.get("enable", True)),
            target_w=int(p.get("target_w") or 540),
            target_h=int(p.get("target_h") or 940),
            hwnd=int(p.get("hwnd") or 0),
        )
    if act == "net_doctor":
        from . import omega_tail_ops as _ot

        return _ot.run_net_doctor()
    if act == "host_mute":
        from . import omega_tail_ops as _ot

        mute_val = p.get("mute")
        return _ot.set_host_mute(
            mute=(None if mute_val is None else bool(mute_val)),
            dry_run=bool(p.get("dry_run", False)),
        )
    if act == "vdisplay_status":
        from . import omega_tail_ops as _ot

        return _ot.vdisplay_status()
    if act == "vdisplay_apply":
        from . import omega_tail_ops as _ot

        return _ot.vdisplay_apply(
            target_w=int(p.get("target_w") or 1080),
            target_h=int(p.get("target_h") or 1920),
            portrait=bool(p.get("portrait", True)),
            watchdog_s=int(p.get("watchdog_s") or 900),
            dry_run=bool(p.get("dry_run", False)),
        )
    if act == "vdisplay_restore":
        from . import omega_tail_ops as _ot

        return _ot.vdisplay_restore()
    if act == "secure_desktop_status":
        from . import win_secure_desktop as _wsd

        return _wsd.get_secure_desktop_status(force_probe=bool(p.get("force_probe", True)))
    if act == "send_sas":
        return ui_action(op="send_sas")
    if act == "wake_lockscreen":
        return ui_action(op="wake_lockscreen")
    if act == "run_intent":
        return run_intent(
            str(p.get("prompt") or ""),
            mode=str(p.get("mode") or "agent"),
            timeout_s=float(p.get("timeout_s") or 15.0),
        )
    return {"ok": False, "error": f"unknown_remote_control_op:{act}"}
