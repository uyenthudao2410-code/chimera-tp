"""CHIMERA Windows Secure Desktop (Lock Screen / Winlogon / UAC) SYSTEM Helper & Client.

Zero-bloat, pure-stdlib + Win32 ctypes architecture enabling CHIMERA Remote Control to
view and interact seamlessly with:
  - Windows 10/11 Lock Screen (`LockApp.exe` / `LockScreenBackstopFrame`)
  - Windows Login / Password / PIN screen (`LogonUI.exe` on `WinSta0\\Winlogon`)
  - UAC Elevation dialogs & High-IL Administrator windows (UIPI bypass via SYSTEM token)
  - Secure Attention Sequence (`Ctrl+Alt+Del` via `sas.dll!SendSAS`)

Architecture (same proven Session 0 -> Active Session pattern as RustDesk / Sunshine):
  1. Supervisor (`--supervisor`): runs as `NT AUTHORITY\\SYSTEM` in Session 0 (launched at
     boot via Scheduled Task `ChimeraLockUacHelper`). Watches `WTSGetActiveConsoleSessionId()`
     and spawns the Session Worker into the active console session via
     `DuplicateTokenEx` + `SetTokenInformation(TokenSessionId)` + `CreateProcessAsUserW`.
  2. Session Worker (`--session-worker`): runs as `NT AUTHORITY\\SYSTEM` inside the active
     interactive session (`WinSta0`). Serves authenticated loopback-only IPC (`127.0.0.1:9789`)
     strictly scoped to desktop capture, mouse/keyboard injection, cursor info, and `SendSAS`
     (NO shell/command execution surface!). Uses dedicated windowless worker threads that call
     `OpenInputDesktop` + `SetThreadDesktop` on every desktop transition (`Default` <-> `Winlogon`).
  3. Client (`SecureDesktopClient`): used lazily by the regular user-session `chimera-tp`
     daemon ONLY when the session is locked, on `Winlogon`, hitting UIPI, or sending `Ctrl+Alt+Del`.
     Zero overhead when unlocked or when the helper is not installed.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import queue
import secrets
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any
import zlib

DEFAULT_HELPER_HOST = "127.0.0.1"
DEFAULT_HELPER_PORT = 9799
_MAX_IPC_HEADER = 64 * 1024
_MAX_IPC_PAYLOAD = 32 * 1024 * 1024

_EXTENDED_VKS = frozenset({
    0x21, 0x22, 0x23, 0x24,  # PgUp, PgDn, End, Home
    0x25, 0x26, 0x27, 0x28,  # Left, Up, Right, Down
    0x2C, 0x2D, 0x2E,        # PrintScreen, Insert, Delete
    0x5B, 0x5C, 0x5D,        # LWin, RWin, Apps
})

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


def config_path() -> Path:
    override = str(os.environ.get("CHIMERA_SECURE_DESKTOP_CONFIG") or "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        prog_data = os.environ.get("ProgramData") or r"C:\ProgramData"
        return Path(prog_data) / "Chimera" / "secure_desktop.json"
    return Path.home() / ".chimera" / "secure_desktop.json"


def load_helper_config(path: Path | None = None) -> dict[str, Any]:
    p = path or config_path()
    try:
        if p.is_file():
            # utf-8-sig handles both clean UTF-8 and legacy PowerShell 5.1 UTF-8 BOM files!
            data = json.loads(p.read_text(encoding="utf-8-sig", errors="ignore"))
            if isinstance(data, dict):
                return {
                    "host": DEFAULT_HELPER_HOST,
                    "port": int(data.get("port") or DEFAULT_HELPER_PORT),
                    "token": str(data.get("token") or "").strip(),
                    "prelogin_port": int(data.get("prelogin_port") or 9798),
                    "daemon_port": int(data.get("daemon_port") or 9780),
                    "owner_user": str(data.get("owner_user") or "").strip(),
                    "owner_home": str(data.get("owner_home") or "").strip(),
                    "owner_chimera_dir": str(data.get("owner_chimera_dir") or "").strip(),
                    "owner_ops_dir": str(data.get("owner_ops_dir") or "").strip(),
                    "peer_http_base": str(data.get("peer_http_base") or "").strip(),
                    "peer_udp_ip": str(data.get("peer_udp_ip") or "").strip(),
                    "peer_fallback_port": int(data.get("peer_fallback_port") or 9710),
                    "node_name": str(data.get("node_name") or "").strip(),
                    "prelogin_bridge": bool(data.get("prelogin_bridge", True)),
                    "path": str(p),
                }
    except Exception:
        pass
    return {
        "host": DEFAULT_HELPER_HOST,
        "port": DEFAULT_HELPER_PORT,
        "token": "",
        "prelogin_port": 9798,
        "daemon_port": 9780,
        "prelogin_bridge": True,
        "path": str(p),
    }


def write_helper_config(
    *,
    port: int = DEFAULT_HELPER_PORT,
    token: str | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    p = path or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tok = (token or "").strip() or secrets.token_hex(32)
    payload = {
        "schema": "chimera.secure_desktop.v1",
        "host": DEFAULT_HELPER_HOST,
        "port": int(port),
        "token": tok,
        "updated_at": round(time.time(), 3),
    }
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return payload


def is_ctrl_alt_del(keys: list[str] | tuple[str, ...] | None) -> bool:
    if not keys:
        return False
    norm: set[str] = set()
    for raw in keys:
        k = str(raw or "").strip().lower()
        if k in ("ctrl", "control"):
            norm.add("ctrl")
        elif k == "alt":
            norm.add("alt")
        elif k in ("del", "delete"):
            norm.add("del")
        elif k:
            norm.add(k)
    return norm == {"ctrl", "alt", "del"}


# ---------------------------------------------------------------------------
# Binary length-prefixed framing: [u32 header_len][u32 body_len][header_json][body_bytes]
# ---------------------------------------------------------------------------

def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    if n <= 0:
        return b""
    out = bytearray()
    rem = n
    while rem > 0:
        chunk = sock.recv(rem)
        if not chunk:
            return None
        out.extend(chunk)
        rem -= len(chunk)
    return bytes(out)


def _send_packet(sock: socket.socket, header: dict[str, Any], payload: bytes = b"") -> None:
    hdr_b = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(hdr_b) > _MAX_IPC_HEADER:
        raise ValueError("ipc_header_too_large")
    if len(payload) > _MAX_IPC_PAYLOAD:
        raise ValueError("ipc_payload_too_large")
    sock.sendall(struct.pack("!II", len(hdr_b), len(payload)) + hdr_b + payload)


def _recv_packet(sock: socket.socket) -> tuple[dict[str, Any], bytes] | None:
    prefix = _recv_exact(sock, 8)
    if not prefix:
        return None
    hdr_len, body_len = struct.unpack("!II", prefix)
    if hdr_len == 0 or hdr_len > _MAX_IPC_HEADER or body_len > _MAX_IPC_PAYLOAD:
        return None
    hdr_b = _recv_exact(sock, hdr_len)
    if hdr_b is None:
        return None
    body = _recv_exact(sock, body_len) if body_len > 0 else b""
    if body is None:
        return None
    obj = json.loads(hdr_b.decode("utf-8", "replace"))
    if not isinstance(obj, dict):
        return None
    return obj, body


# ---------------------------------------------------------------------------
# Win32 low-level bindings (loaded only on Windows)
# ---------------------------------------------------------------------------

if os.name == "nt":
    import ctypes.wintypes as _wt
    import winreg

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = _wt.HANDLE
    _kernel32.GetCurrentProcessId.argtypes = []
    _kernel32.GetCurrentProcessId.restype = _wt.DWORD
    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = _wt.DWORD
    _kernel32.ProcessIdToSessionId.argtypes = [_wt.DWORD, ctypes.POINTER(_wt.DWORD)]
    _kernel32.ProcessIdToSessionId.restype = _wt.BOOL
    _kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    _kernel32.WTSGetActiveConsoleSessionId.restype = _wt.DWORD
    _kernel32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _kernel32.OpenProcess.restype = _wt.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [_wt.HANDLE, _wt.DWORD, _wt.LPWSTR, ctypes.POINTER(_wt.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = _wt.BOOL
    _kernel32.CloseHandle.argtypes = [_wt.HANDLE]
    _kernel32.CloseHandle.restype = _wt.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _kernel32.TerminateProcess.argtypes = [_wt.HANDLE, _wt.UINT]
    _kernel32.TerminateProcess.restype = _wt.BOOL
    _kernel32.WaitForSingleObject.argtypes = [_wt.HANDLE, _wt.DWORD]
    _kernel32.WaitForSingleObject.restype = _wt.DWORD
    _kernel32.GetExitCodeProcess.argtypes = [_wt.HANDLE, ctypes.POINTER(_wt.DWORD)]
    _kernel32.GetExitCodeProcess.restype = _wt.BOOL

    _advapi32.OpenProcessToken.argtypes = [_wt.HANDLE, _wt.DWORD, ctypes.POINTER(_wt.HANDLE)]
    _advapi32.OpenProcessToken.restype = _wt.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        _wt.HANDLE, _wt.DWORD, ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(_wt.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = _wt.BOOL
    _advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    _advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    _advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, _wt.DWORD]
    _advapi32.GetSidSubAuthority.restype = ctypes.POINTER(_wt.DWORD)
    _advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_wt.LPWSTR)]
    _advapi32.ConvertSidToStringSidW.restype = _wt.BOOL
    _advapi32.DuplicateTokenEx.argtypes = [
        _wt.HANDLE, _wt.DWORD, ctypes.c_void_p, _wt.DWORD, _wt.DWORD, ctypes.POINTER(_wt.HANDLE),
    ]
    _advapi32.DuplicateTokenEx.restype = _wt.BOOL
    _advapi32.SetTokenInformation.argtypes = [_wt.HANDLE, _wt.DWORD, ctypes.c_void_p, _wt.DWORD]
    _advapi32.SetTokenInformation.restype = _wt.BOOL
    _advapi32.CreateProcessAsUserW.argtypes = [
        _wt.HANDLE, _wt.LPCWSTR, _wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        _wt.BOOL, _wt.DWORD, ctypes.c_void_p, _wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p,
    ]
    _advapi32.CreateProcessAsUserW.restype = _wt.BOOL

    _wtsapi32.WTSQuerySessionInformationW.argtypes = [
        _wt.HANDLE, _wt.DWORD, _wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(_wt.DWORD),
    ]
    _wtsapi32.WTSQuerySessionInformationW.restype = _wt.BOOL
    _wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    _wtsapi32.WTSFreeMemory.restype = None

    _user32.OpenInputDesktop.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _user32.OpenInputDesktop.restype = _wt.HANDLE
    _user32.GetThreadDesktop.argtypes = [_wt.DWORD]
    _user32.GetThreadDesktop.restype = _wt.HANDLE
    _user32.SetThreadDesktop.argtypes = [_wt.HANDLE]
    _user32.SetThreadDesktop.restype = _wt.BOOL
    _user32.CloseDesktop.argtypes = [_wt.HANDLE]
    _user32.CloseDesktop.restype = _wt.BOOL
    _user32.GetUserObjectInformationW.argtypes = [
        _wt.HANDLE, ctypes.c_int, ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(_wt.DWORD),
    ]
    _user32.GetUserObjectInformationW.restype = _wt.BOOL
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = _wt.HWND
    _user32.WindowFromPoint.argtypes = [_wt.POINT]
    _user32.WindowFromPoint.restype = _wt.HWND
    _user32.GetAncestor.argtypes = [_wt.HWND, _wt.UINT]
    _user32.GetAncestor.restype = _wt.HWND
    _user32.GetWindowThreadProcessId.argtypes = [_wt.HWND, ctypes.POINTER(_wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = _wt.DWORD
    _user32.GetClassNameW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = _wt.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.c_void_p]
    _user32.GetCursorPos.restype = _wt.BOOL
    _user32.GetCursorInfo.argtypes = [ctypes.c_void_p]
    _user32.GetCursorInfo.restype = _wt.BOOL
    _user32.GetGUIThreadInfo.argtypes = [_wt.DWORD, ctypes.c_void_p]
    _user32.GetGUIThreadInfo.restype = _wt.BOOL
    _user32.LoadCursorW.argtypes = [_wt.HINSTANCE, ctypes.c_void_p]
    _user32.LoadCursorW.restype = _wt.HANDLE
    _user32.SendInput.argtypes = [_wt.UINT, ctypes.c_void_p, ctypes.c_int]
    _user32.SendInput.restype = _wt.UINT
    _user32.VkKeyScanW.argtypes = [_wt.WCHAR]
    _user32.VkKeyScanW.restype = ctypes.c_short
    _user32.MapVirtualKeyW.argtypes = [_wt.UINT, _wt.UINT]
    _user32.MapVirtualKeyW.restype = _wt.UINT
    _user32.GetDC.argtypes = [_wt.HWND]
    _user32.GetDC.restype = _wt.HDC
    _user32.ReleaseDC.argtypes = [_wt.HWND, _wt.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.GetMonitorInfoW.argtypes = [_wt.HMONITOR, ctypes.c_void_p]
    _user32.GetMonitorInfoW.restype = _wt.BOOL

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

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", _wt.DWORD),
            ("lpReserved", _wt.LPWSTR),
            ("lpDesktop", _wt.LPWSTR),
            ("lpTitle", _wt.LPWSTR),
            ("dwX", _wt.DWORD),
            ("dwY", _wt.DWORD),
            ("dwXSize", _wt.DWORD),
            ("dwYSize", _wt.DWORD),
            ("dwXCountChars", _wt.DWORD),
            ("dwYCountChars", _wt.DWORD),
            ("dwFillAttribute", _wt.DWORD),
            ("dwFlags", _wt.DWORD),
            ("wShowWindow", _wt.WORD),
            ("cbReserved2", _wt.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", _wt.HANDLE),
            ("hStdOutput", _wt.HANDLE),
            ("hStdError", _wt.HANDLE),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", _wt.HANDLE),
            ("hThread", _wt.HANDLE),
            ("dwProcessId", _wt.DWORD),
            ("dwThreadId", _wt.DWORD),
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

    class _SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", _wt.DWORD)]

    class _TOKEN_USER(ctypes.Structure):
        _fields_ = [("User", _SID_AND_ATTRIBUTES)]

    _IDC_IBEAM = _user32.LoadCursorW(None, ctypes.c_void_p(32513))
    _IDC_HAND = _user32.LoadCursorW(None, ctypes.c_void_p(32649))

    def _enable_dpi_awareness() -> None:
        """Ensure 1:1 native physical coordinates on LockApp/LogonUI regardless of Windows display scaling."""
        try:
            _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            _user32.SetProcessDpiAwarenessContext.restype = _wt.BOOL
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
            if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4 & 0xFFFFFFFFFFFFFFFF)):
                return
        except Exception:
            pass
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass

    def _desktop_name_from_handle(h_desk: Any) -> str:
        if not h_desk:
            return ""
        buf = ctypes.create_unicode_buffer(256)
        needed = _wt.DWORD(0)
        if _user32.GetUserObjectInformationW(h_desk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value
        return ""

    def is_current_process_system() -> bool:
        h_tok = _wt.HANDLE()
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(h_tok)):  # TOKEN_QUERY
            return False
        try:
            needed = _wt.DWORD(0)
            _advapi32.GetTokenInformation(h_tok, 1, None, 0, ctypes.byref(needed))  # TokenUser=1
            if needed.value <= 0:
                return False
            buf = ctypes.create_string_buffer(needed.value)
            if not _advapi32.GetTokenInformation(h_tok, 1, buf, needed.value, ctypes.byref(needed)):
                return False
            tu = ctypes.cast(buf, ctypes.POINTER(_TOKEN_USER)).contents
            sid_str = _wt.LPWSTR()
            if not _advapi32.ConvertSidToStringSidW(tu.User.Sid, ctypes.byref(sid_str)):
                return False
            try:
                return str(sid_str.value or "").upper() == "S-1-5-18"
            finally:
                _kernel32.LocalFree(sid_str)
        finally:
            _kernel32.CloseHandle(h_tok)

    def get_current_session_id() -> int:
        sid = _wt.DWORD(0)
        if _kernel32.ProcessIdToSessionId(_kernel32.GetCurrentProcessId(), ctypes.byref(sid)):
            return int(sid.value)
        return -1

    def get_active_console_session_id() -> int:
        sid = int(_kernel32.WTSGetActiveConsoleSessionId())
        if sid == 0xFFFFFFFF:
            return -1
        return sid

    def get_input_desktop_name() -> tuple[str, int]:
        h_inp = _user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not h_inp:
            err = ctypes.get_last_error()
            return ("<access_denied>" if err == 5 else f"<err:{err}>"), int(err)
        try:
            return _desktop_name_from_handle(h_inp), 0
        finally:
            _user32.CloseDesktop(h_inp)

    def is_session_locked(session_id: int = -1) -> bool:
        buf = ctypes.c_void_p()
        n_bytes = _wt.DWORD(0)
        target_sid = 0xFFFFFFFF if session_id < 0 else int(session_id)
        try:
            if _wtsapi32.WTSQuerySessionInformationW(None, target_sid, 25, ctypes.byref(buf), ctypes.byref(n_bytes)):
                try:
                    if n_bytes.value >= 20 and buf.value:
                        flags = ctypes.c_int32.from_address(buf.value + 16).value
                        if flags == 0:  # WTS_SESSIONSTATE_LOCK (Win8/10/11)
                            return True
                        if flags == 1:  # WTS_SESSIONSTATE_UNLOCK
                            return False
                finally:
                    _wtsapi32.WTSFreeMemory(buf)
        except Exception:
            pass
        desk_name, err = get_input_desktop_name()
        return err == 5 or desk_name.lower() == "winlogon"

    def is_sas_policy_enabled() -> bool:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
            ) as k:
                val, _ = winreg.QueryValueEx(k, "SoftwareSASGeneration")
                return int(val) in (1, 3)
        except Exception:
            return False

    _SELF_PRIV_CACHE: tuple[int, int] | None = None

    def _query_token_privilege(h_tok: Any) -> tuple[int, int]:
        """Return (integrity_rid, ui_access) for an open process token handle."""
        rid = -1
        uia_val = 0
        need = _wt.DWORD(0)
        _advapi32.GetTokenInformation(h_tok, 25, None, 0, ctypes.byref(need))  # TokenIntegrityLevel
        if need.value > 0:
            buf = ctypes.create_string_buffer(need.value)
            if _advapi32.GetTokenInformation(h_tok, 25, buf, need.value, ctypes.byref(need)):
                sid_ptr = ctypes.c_void_p.from_buffer(buf).value
                if sid_ptr:
                    cnt_p = _advapi32.GetSidSubAuthorityCount(ctypes.c_void_p(sid_ptr))
                    if cnt_p and cnt_p.contents.value > 0:
                        rid_p = _advapi32.GetSidSubAuthority(
                            ctypes.c_void_p(sid_ptr),
                            int(cnt_p.contents.value) - 1,
                        )
                        if rid_p:
                            rid = int(rid_p.contents.value)
        uia = _wt.DWORD(0)
        need2 = _wt.DWORD(0)
        if _advapi32.GetTokenInformation(h_tok, 26, ctypes.byref(uia), ctypes.sizeof(uia), ctypes.byref(need2)):  # TokenUIAccess
            uia_val = int(uia.value)
        return rid, uia_val

    def _get_current_process_privilege() -> tuple[int, int]:
        nonlocal_cache = globals().get("_SELF_PRIV_CACHE")
        if nonlocal_cache is not None:
            return nonlocal_cache
        h_tok = _wt.HANDLE()
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(h_tok)):
            return (8192, 0)
        try:
            priv = _query_token_privilege(h_tok)
        finally:
            _kernel32.CloseHandle(h_tok)
        if priv[0] > 0:
            globals()["_SELF_PRIV_CACHE"] = priv
            return priv
        return (8192, 0)

    def _is_hwnd_elevated_or_lock(hwnd: int) -> bool:
        if not hwnd:
            return False
        cls_b = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(hwnd, cls_b, 64)
        cls_low = cls_b.value.lower()
        if "lockscreen" in cls_low or "credential" in cls_low:
            return True
        pid = _wt.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        if int(pid.value) == int(_kernel32.GetCurrentProcessId()):
            return False
        h = _kernel32.OpenProcess(0x1000, False, int(pid.value))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5  # ACCESS_DENIED -> elevated/SYSTEM/PPL process
        try:
            nb = ctypes.create_unicode_buffer(512)
            sz = _wt.DWORD(512)
            if _kernel32.QueryFullProcessImageNameW(h, 0, nb, ctypes.byref(sz)):
                exe = Path(nb.value).name.lower()
                if exe in ("lockapp.exe", "logonui.exe", "consent.exe", "credentialuibroker.exe"):
                    return True
            # Medium IL can OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) on same-user High IL / UIAccess
            # apps (e.g. OpenAI Codex/Skydive, Admin Terminal, Task Manager), yet UIPI still silently drops
            # SetCursorPos/SendInput! Inspect the target token's Integrity Level RID and TokenUIAccess.
            h_tok = _wt.HANDLE()
            if not _advapi32.OpenProcessToken(h, 0x0008, ctypes.byref(h_tok)):
                return ctypes.get_last_error() == 5
            try:
                target_rid, target_uia = _query_token_privilege(h_tok)
            finally:
                _kernel32.CloseHandle(h_tok)
            self_rid, self_uia = _get_current_process_privilege()
            if target_rid > self_rid:
                return True
            if target_rid == self_rid and target_uia > self_uia:
                return True
        finally:
            _kernel32.CloseHandle(h)
        return False

    def is_foreground_elevated_or_lock() -> bool:
        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            desk, err = get_input_desktop_name()
            return err == 5 or desk.lower() == "winlogon"
        return _is_hwnd_elevated_or_lock(hwnd)

    def is_point_elevated_or_lock(x: int, y: int) -> bool:
        """Check whether the window (or its top-level root) at desktop point (x, y) blocks UIPI."""
        try:
            hwnd = int(_user32.WindowFromPoint(_wt.POINT(int(x), int(y))) or 0)
        except Exception:
            return False
        if not hwnd:
            return False
        if _is_hwnd_elevated_or_lock(hwnd):
            return True
        root = int(_user32.GetAncestor(hwnd, 2) or 0)  # GA_ROOT = 2
        if root and root != hwnd and _is_hwnd_elevated_or_lock(root):
            return True
        return False

    def attach_thread_to_input_desktop() -> tuple[bool, str, int]:
        """Switch the current windowless worker thread to whichever desktop is currently receiving input."""
        access_all = 0x000F01FF
        h_inp = _user32.OpenInputDesktop(0, False, access_all)
        if not h_inp:
            h_inp = _user32.OpenInputDesktop(0, False, 0x01FF)
        if not h_inp:
            err = ctypes.get_last_error()
            return False, "", int(err)
        inp_name = _desktop_name_from_handle(h_inp)
        cur_desk = _user32.GetThreadDesktop(_kernel32.GetCurrentThreadId())
        cur_name = _desktop_name_from_handle(cur_desk)
        if inp_name and cur_name and inp_name.lower() == cur_name.lower():
            _user32.CloseDesktop(h_inp)
            return True, inp_name, 0
        if not _user32.SetThreadDesktop(h_inp):
            err = ctypes.get_last_error()
            _user32.CloseDesktop(h_inp)
            return False, inp_name or cur_name, int(err)
        _user32.CloseDesktop(h_inp)
        return True, inp_name, 0

    def _send_inputs_win(items: list[_INPUT]) -> int:
        if not items:
            return 0
        arr = (_INPUT * len(items))(*items)
        return int(_user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT)))

    def _move_cursor_abs(x: int, y: int) -> None:
        vx = int(_user32.GetSystemMetrics(76))
        vy = int(_user32.GetSystemMetrics(77))
        vw = max(1, int(_user32.GetSystemMetrics(78)) or int(_user32.GetSystemMetrics(0)))
        vh = max(1, int(_user32.GetSystemMetrics(79)) or int(_user32.GetSystemMetrics(1)))
        nx = max(0, min(65535, int(round((int(x) - vx) * 65535.0 / max(1, vw - 1)))))
        ny = max(0, min(65535, int(round((int(y) - vy) * 65535.0 / max(1, vh - 1)))))
        # MOUSEEVENTF_MOVE (0x0001) | MOUSEEVENTF_VIRTUALDESK (0x4000) | MOUSEEVENTF_ABSOLUTE (0x8000)
        _send_inputs_win([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dx=nx, dy=ny, dwFlags=0xC001)))])
        _user32.SetCursorPos(int(x), int(y))

    def _get_cursor_pos_win() -> tuple[int, int]:
        pt = _wt.POINT()
        if _user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
        return 0, 0

    def _key_event(vk: int, *, down: bool) -> _INPUT:
        scan = int(_user32.MapVirtualKeyW(vk, 0)) & 0xFF
        flags = 0x0000 if down else 0x0002
        if vk in _EXTENDED_VKS:
            flags |= 0x0001
        return _INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))

    def _encode_text_events(text: str, *, prefer_vk_ascii: bool = True) -> list[_INPUT]:
        seq: list[_INPUT] = []
        for ch in text:
            if ch == "\n":
                seq.append(_key_event(0x0D, down=True))
                seq.append(_key_event(0x0D, down=False))
                continue
            if ch == "\t":
                seq.append(_key_event(0x09, down=True))
                seq.append(_key_event(0x09, down=False))
                continue
            # Hardware-style VK + scan code for ASCII ensures LockApp & LogonUI PIN/Password always accept it!
            if prefer_vk_ascii and 0x20 <= ord(ch) <= 0x7E:
                vk_res = int(_user32.VkKeyScanW(ch))
                if vk_res != -1:
                    vk = vk_res & 0xFF
                    mods = (vk_res >> 8) & 0xFF
                    mod_vks: list[int] = []
                    if mods & 1:
                        mod_vks.append(0x10)  # VK_SHIFT
                    if mods & 2:
                        mod_vks.append(0x11)  # VK_CONTROL
                    if mods & 4:
                        mod_vks.append(0x12)  # VK_MENU
                    for mv in mod_vks:
                        seq.append(_key_event(mv, down=True))
                    seq.append(_key_event(vk, down=True))
                    seq.append(_key_event(vk, down=False))
                    for mv in reversed(mod_vks):
                        seq.append(_key_event(mv, down=False))
                    continue
            u16 = ch.encode("utf-16-le")
            for idx in range(0, len(u16), 2):
                code = int.from_bytes(u16[idx : idx + 2], "little")
                seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004))))
                seq.append(_INPUT(type=1, u=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0006))))
        return seq

    def _mouse_btn_flags(button: str, right: bool) -> tuple[int, int]:
        b = str(button or "").strip().lower()
        if b == "right" or (not b and right):
            return 0x0008, 0x0010
        if b == "middle":
            return 0x0020, 0x0040
        return 0x0002, 0x0004

    def _exec_send_sas() -> dict[str, Any]:
        sas_pol = is_sas_policy_enabled()
        is_sys = is_current_process_system()
        try:
            sas_dll = ctypes.WinDLL("sas", use_last_error=True)
            sas_dll.SendSAS.argtypes = [_wt.BOOL]
            sas_dll.SendSAS.restype = None
            sas_dll.SendSAS(not is_sys)
            return {
                "ok": True,
                "op": "send_sas",
                "is_system": is_sys,
                "sas_policy_enabled": sas_pol,
            }
        except Exception as exc:
            return {
                "ok": False,
                "op": "send_sas",
                "error": str(exc)[:160],
                "is_system": is_sys,
                "sas_policy_enabled": sas_pol,
            }

    def _exec_secure_ui_action(params: dict[str, Any]) -> dict[str, Any]:
        attached, desk_name, attach_err = attach_thread_to_input_desktop()
        act = str(params.get("op") or params.get("ui_op") or "").strip().lower()

        if act == "send_sas":
            res = _exec_send_sas()
            res["desktop"] = desk_name
            res["via_system_helper"] = True
            return res

        if act == "hotkey":
            raw_keys = list(params.get("keys") or [])
            if is_ctrl_alt_del(raw_keys):
                res = _exec_send_sas()
                res["desktop"] = desk_name
                res["via_system_helper"] = True
                return res

        if act == "wake_lockscreen":
            # Gently nudge cursor + tap Space to dismiss Windows 10/11 LockApp curtain & focus LogonUI
            cx, cy = _get_cursor_pos_win()
            _move_cursor_abs(max(10, cx + 2), max(10, cy + 2))
            sent = _send_inputs_win([_key_event(0x20, down=True), _key_event(0x20, down=False)])
            return {
                "ok": sent > 0,
                "op": "wake_lockscreen",
                "desktop": desk_name,
                "attached": attached,
                "attach_err": attach_err,
                "events": sent,
                "via_system_helper": True,
            }

        x = int(params.get("x") or 0)
        y = int(params.get("y") or 0)
        x2 = int(params.get("x2") or 0)
        y2 = int(params.get("y2") or 0)
        dx = int(params.get("dx") or 0)
        dy = int(params.get("dy") or 0)
        delta = int(params.get("delta") or 0)
        hdelta = int(params.get("hdelta") or 0)
        double = bool(params.get("double", False))
        right = bool(params.get("right", False))
        button = str(params.get("button") or "")
        use_current = bool(params.get("use_current", False))
        press_enter = bool(params.get("press_enter", False))
        backspaces = max(0, min(64, int(params.get("backspaces") or 0)))

        if act == "move":
            _move_cursor_abs(x, y)
            return {"ok": True, "op": "move", "x": x, "y": y, "desktop": desk_name, "via_system_helper": True}

        if act == "move_rel":
            cx, cy = _get_cursor_pos_win()
            vx = int(_user32.GetSystemMetrics(76))
            vy = int(_user32.GetSystemMetrics(77))
            vw = max(1, int(_user32.GetSystemMetrics(78)) or int(_user32.GetSystemMetrics(0)))
            vh = max(1, int(_user32.GetSystemMetrics(79)) or int(_user32.GetSystemMetrics(1)))
            nx = max(vx, min(vx + vw - 1, cx + dx))
            ny = max(vy, min(vy + vh - 1, cy + dy))
            _move_cursor_abs(nx, ny)
            return {"ok": True, "op": "move_rel", "x": nx, "y": ny, "desktop": desk_name, "via_system_helper": True}

        if act == "click":
            if not use_current:
                _move_cursor_abs(x, y)
            else:
                x, y = _get_cursor_pos_win()
            down_flag, up_flag = _mouse_btn_flags(button, right)
            seq: list[_INPUT] = []
            for _ in range(2 if double else 1):
                seq.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=down_flag))))
                seq.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=up_flag))))
            sent = _send_inputs_win(seq)
            return {
                "ok": sent > 0, "op": "click", "x": x, "y": y, "events": sent,
                "desktop": desk_name, "attached": attached, "via_system_helper": True,
            }

        if act == "mouse_down":
            if not use_current:
                _move_cursor_abs(x, y)
            else:
                x, y = _get_cursor_pos_win()
            down_flag, _ = _mouse_btn_flags(button, right)
            sent = _send_inputs_win([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=down_flag)))])
            return {"ok": sent > 0, "op": "mouse_down", "x": x, "y": y, "desktop": desk_name, "via_system_helper": True}

        if act == "mouse_up":
            if not use_current:
                _move_cursor_abs(x, y)
            else:
                x, y = _get_cursor_pos_win()
            _, up_flag = _mouse_btn_flags(button, right)
            sent = _send_inputs_win([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=up_flag)))])
            return {"ok": sent > 0, "op": "mouse_up", "x": x, "y": y, "desktop": desk_name, "via_system_helper": True}

        if act == "drag":
            _move_cursor_abs(x, y)
            _send_inputs_win([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=0x0002)))])
            steps = 8
            for i in range(1, steps + 1):
                ix = int(round(x + (x2 - x) * (i / steps)))
                iy = int(round(y + (y2 - y) * (i / steps)))
                _move_cursor_abs(ix, iy)
                time.sleep(0.012)
            _send_inputs_win([_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=0x0004)))])
            return {"ok": True, "op": "drag", "from": [x, y], "to": [x2, y2], "desktop": desk_name, "via_system_helper": True}

        if act == "scroll":
            if not use_current and (x != 0 or y != 0):
                _move_cursor_abs(x, y)
            seq_s: list[_INPUT] = []
            v_amt = delta
            h_amt = hdelta
            if v_amt == 0 and h_amt == 0:
                v_amt = -120
            if v_amt != 0:
                seq_s.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(mouseData=(v_amt & 0xFFFFFFFF), dwFlags=0x0800))))
            if h_amt != 0:
                seq_s.append(_INPUT(type=0, u=_INPUT_UNION(mi=_MOUSEINPUT(mouseData=(h_amt & 0xFFFFFFFF), dwFlags=0x1000))))
            sent = _send_inputs_win(seq_s)
            return {"ok": sent > 0, "op": "scroll", "delta": v_amt, "hdelta": h_amt, "desktop": desk_name, "via_system_helper": True}

        if act == "type_text":
            raw = str(params.get("text") or "").replace("\r\n", "\n").replace("\r", "\n")[:2000]
            if not raw and backspaces <= 0 and not press_enter:
                return {"ok": False, "error": "empty_text", "desktop": desk_name, "via_system_helper": True}
            seq = []
            for _ in range(backspaces):
                seq.append(_key_event(0x08, down=True))
                seq.append(_key_event(0x08, down=False))
            seq.extend(_encode_text_events(raw, prefer_vk_ascii=True))
            if press_enter:
                seq.append(_key_event(0x0D, down=True))
                seq.append(_key_event(0x0D, down=False))
            sent = _send_inputs_win(seq)
            return {
                "ok": sent > 0, "op": "type_text", "chars": len(raw), "backspaces": backspaces,
                "events": sent, "desktop": desk_name, "via_system_helper": True,
            }

        if act == "hotkey":
            klist = [str(k).strip().lower() for k in (params.get("keys") or []) if str(k).strip()]
            if not klist or len(klist) > 4:
                return {"ok": False, "error": "invalid_hotkey_list", "desktop": desk_name, "via_system_helper": True}
            vks: list[int] = []
            for k in klist:
                if k not in _VK_MAP:
                    return {"ok": False, "error": f"unknown_key:{k}", "desktop": desk_name, "via_system_helper": True}
                vks.append(_VK_MAP[k])
            seq = [_key_event(vk, down=True) for vk in vks]
            seq += [_key_event(vk, down=False) for vk in reversed(vks)]
            sent = _send_inputs_win(seq)
            return {"ok": sent > 0, "op": "hotkey", "keys": klist, "events": sent, "desktop": desk_name, "via_system_helper": True}

        return {"ok": False, "error": f"unknown_ui_op:{act}", "desktop": desk_name, "via_system_helper": True}

    def _resolve_monitor_rect_win(monitor: int) -> tuple[int, int, int, int, int]:
        mons: list[tuple[int, int, int, int, bool]] = []
        MonProc = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HMONITOR, _wt.HDC, ctypes.POINTER(_wt.RECT), _wt.LPARAM)

        def _cb(hmon: int, _hdc: int, _lprc: Any, _lp: int) -> bool:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                mons.append((int(r.left), int(r.top), max(1, int(r.right - r.left)), max(1, int(r.bottom - r.top)), bool(mi.dwFlags & 1)))
            return True

        try:
            _user32.EnumDisplayMonitors(0, 0, MonProc(_cb), 0)
        except Exception:
            pass
        mons.sort(key=lambda m: (not m[4], m[0], m[1]))
        mon_count = max(1, len(mons))
        if monitor <= 0 or not mons:
            vx = int(_user32.GetSystemMetrics(76))
            vy = int(_user32.GetSystemMetrics(77))
            vw = max(1, int(_user32.GetSystemMetrics(78)) or int(_user32.GetSystemMetrics(0)))
            vh = max(1, int(_user32.GetSystemMetrics(79)) or int(_user32.GetSystemMetrics(1)))
            return vx, vy, vw, vh, mon_count
        pick = mons[min(max(0, int(monitor) - 1), len(mons) - 1)]
        return pick[0], pick[1], pick[2], pick[3], mon_count

    def _exec_secure_capture(params: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        t0 = time.perf_counter()
        attached, desk_name, attach_err = attach_thread_to_input_desktop()
        monitor = int(params.get("monitor") or 1)
        max_width = int(params.get("max_width") or 1920)
        quality = max(25, min(95, int(params.get("quality") or 82)))
        draw_cursor = bool(params.get("draw_cursor", True))
        raw_bgra = bool(params.get("raw_bgra", False))
        roi_box = params.get("roi")

        if isinstance(roi_box, list) and len(roi_box) == 4:
            left, top, w, ht = [int(v) for v in roi_box]
            out_w = max(32, min(2560, w))
            out_h = max(32, min(1600, ht))
            mon_count = max(1, int(_user32.GetSystemMetrics(80) or 1))
        else:
            left, top, w, ht, mon_count = _resolve_monitor_rect_win(monitor)
            req_w = int(params.get("out_w") or 0)
            req_h = int(params.get("out_h") or 0)
            if req_w >= 160 and req_h >= 120:
                out_w = min(w, req_w)
                out_h = min(ht, req_h)
            else:
                out_w = min(w, max(320, max_width))
                out_h = max(1, int(round(ht * (out_w / max(1, w)))))

        exact_1to1 = (out_w == w and out_h == ht)
        scr_dc = _user32.GetDC(0)
        if not scr_dc:
            return {"ok": False, "error": "get_dc_failed", "desktop": desk_name, "attach_err": attach_err}, b""
        mem_dc = _gdi32.CreateCompatibleDC(scr_dc)
        hbmp = _gdi32.CreateCompatibleBitmap(scr_dc, out_w, out_h) if mem_dc else None
        if not mem_dc or not hbmp:
            if mem_dc:
                _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(0, scr_dc)
            return {"ok": False, "error": "gdi_alloc_failed", "desktop": desk_name}, b""
        old_obj = _gdi32.SelectObject(mem_dc, hbmp)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = out_w
        bmi.bmiHeader.biHeight = -out_h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(out_w * out_h * 4)
        # SRCCOPY | CAPTUREBLT captures layered XAML LockApp / LogonUI surfaces cleanly
        rop = 0x40CC0020
        try:
            if exact_1to1:
                ok_blt = bool(_gdi32.BitBlt(mem_dc, 0, 0, out_w, out_h, scr_dc, left, top, rop))
            else:
                _gdi32.SetStretchBltMode(mem_dc, 4)
                _gdi32.SetBrushOrgEx(mem_dc, 0, 0, None)
                ok_blt = bool(_gdi32.StretchBlt(mem_dc, 0, 0, out_w, out_h, scr_dc, left, top, w, ht, rop))
            if not ok_blt:
                return {"ok": False, "error": "blt_failed", "desktop": desk_name, "attached": attached}, b""
            if _gdi32.GetDIBits(mem_dc, hbmp, 0, out_h, buf, ctypes.byref(bmi), 0) == 0:
                return {"ok": False, "error": "get_dibits_failed", "desktop": desk_name}, b""
            raw = buf.raw
        finally:
            _gdi32.SelectObject(mem_dc, old_obj)
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(0, scr_dc)

        cur_x, cur_y = _get_cursor_pos_win()
        pix_hash = zlib.adler32(raw) & 0xFFFFFFFF
        meta = {
            "ok": True,
            "desktop": desk_name,
            "attached": attached,
            "locked": is_session_locked(),
            "monitor": monitor,
            "monitors": mon_count,
            "rect": f"{left},{top},{w},{ht}",
            "left": left,
            "top": top,
            "mon_w": w,
            "mon_h": ht,
            "width": out_w,
            "height": out_h,
            "cursor": f"{cur_x},{cur_y}",
            "cur_x": cur_x,
            "cur_y": cur_y,
            "hash": pix_hash,
            "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "via_system_helper": True,
        }
        if raw_bgra:
            meta["mime"] = "application/octet-stream"
            meta["fmt"] = 0
            meta["bytes"] = len(raw)
            return meta, raw

        prev_hash = int(params.get("prev_hash") or 0)
        if prev_hash and prev_hash == pix_hash:
            meta["unchanged"] = True
            meta["mime"] = "image/png" if roi_box else "image/jpeg"
            meta["fmt"] = 2 if roi_box else 1
            meta["bytes"] = 0
            return meta, b""

        try:
            from PIL import Image  # type: ignore

            img = Image.frombuffer("RGB", (out_w, out_h), raw, "raw", "BGRX", 0, 1)
            if draw_cursor and not roi_box and (left <= cur_x < left + w) and (top <= cur_y < top + ht):
                from . import remote_control as rc

                rel_cx = int((cur_x - left) * out_w / max(1, w))
                rel_cy = int((cur_y - top) * out_h / max(1, ht))
                img = img.copy()
                rc._draw_cursor_on_pil(img, rel_cx, rel_cy)
            bio = io.BytesIO()
            if roi_box:
                img.save(bio, format="PNG", compress_level=1)
                png_b = bio.getvalue()
                if len(png_b) <= 320 * 1024:
                    meta["mime"] = "image/png"
                    meta["fmt"] = 2
                    meta["bytes"] = len(png_b)
                    return meta, png_b
                bio = io.BytesIO()
                img.save(bio, format="JPEG", quality=max(88, min(96, quality)), subsampling=0)
                jpg_b = bio.getvalue()
                meta["mime"] = "image/jpeg"
                meta["fmt"] = 1
                meta["bytes"] = len(jpg_b)
                return meta, jpg_b
            sub = 0 if quality >= 82 else 1
            img.save(bio, format="JPEG", quality=quality, subsampling=sub)
            jpg_b = bio.getvalue()
            meta["mime"] = "image/jpeg"
            meta["fmt"] = 1
            meta["bytes"] = len(jpg_b)
            return meta, jpg_b
        except Exception:
            from . import remote_control as rc

            mime, enc_b, ew, eh = rc._bgra_to_encoded_image(raw, out_w, out_h, max_width=out_w, prefer_jpeg=True)
            meta["mime"] = mime
            meta["width"] = ew
            meta["height"] = eh
            meta["fmt"] = 1 if mime == "image/jpeg" else 2
            meta["bytes"] = len(enc_b)
            return meta, enc_b

    def _exec_cursor_info() -> dict[str, Any]:
        attached, desk_name, _ = attach_thread_to_input_desktop()
        cx, cy = _get_cursor_pos_win()
        shape = 0
        is_text = False
        try:
            ci = _CURSORINFO(cbSize=ctypes.sizeof(_CURSORINFO))
            if _user32.GetCursorInfo(ctypes.byref(ci)) and ci.hCursor:
                if _IDC_IBEAM and ci.hCursor == _IDC_IBEAM:
                    shape = 0x02
                    is_text = True
                elif _IDC_HAND and ci.hCursor == _IDC_HAND:
                    shape = 0x04
            if not is_text:
                gti = _GUITHREADINFO(cbSize=ctypes.sizeof(_GUITHREADINFO))
                if _user32.GetGUIThreadInfo(0, ctypes.byref(gti)):
                    if gti.hwndCaret or (gti.rcCaret.right > gti.rcCaret.left and gti.rcCaret.bottom > gti.rcCaret.top):
                        is_text = True
        except Exception:
            pass
        return {
            "ok": True,
            "x": cx,
            "y": cy,
            "shape_flags": shape,
            "is_text": is_text,
            "desktop": desk_name,
            "attached": attached,
            "locked": is_session_locked(),
            "via_system_helper": True,
        }

    def _spawn_system_worker_in_session(session_id: int, python_exe: str, extra_args: list[str]) -> tuple[Any, int]:
        """Duplicate current SYSTEM primary token into `session_id` and launch worker on `WinSta0\\Default`."""
        h_tok = _wt.HANDLE()
        # TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY | TOKEN_QUERY | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), 0x000F01FF, ctypes.byref(h_tok)):
            raise OSError(f"OpenProcessToken failed: {ctypes.get_last_error()}")
        h_dup = _wt.HANDLE()
        try:
            if not _advapi32.DuplicateTokenEx(h_tok, 0x02000000, None, 2, 1, ctypes.byref(h_dup)):
                raise OSError(f"DuplicateTokenEx failed: {ctypes.get_last_error()}")
        finally:
            _kernel32.CloseHandle(h_tok)
        try:
            sid_dw = _wt.DWORD(int(session_id))
            if not _advapi32.SetTokenInformation(h_dup, 12, ctypes.byref(sid_dw), ctypes.sizeof(sid_dw)):
                raise OSError(f"SetTokenInformation(TokenSessionId={session_id}) failed: {ctypes.get_last_error()}")

            cmdline_str = subprocess.list2cmdline([python_exe, *extra_args])
            cflags = 0x08000000 | 0x00000400  # CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT
            last_err = 0
            for desk_target in ("WinSta0\\Default", "WinSta0\\Winlogon"):
                cmd_buf = ctypes.create_unicode_buffer(cmdline_str)
                si = _STARTUPINFOW()
                si.cb = ctypes.sizeof(_STARTUPINFOW)
                si.lpDesktop = desk_target
                si.dwFlags = 0x00000001  # STARTF_USESHOWWINDOW
                si.wShowWindow = 0       # SW_HIDE
                pi = _PROCESS_INFORMATION()
                ok = _advapi32.CreateProcessAsUserW(
                    h_dup,
                    python_exe,
                    cmd_buf,
                    None,
                    None,
                    False,
                    cflags,
                    None,
                    None,
                    ctypes.byref(si),
                    ctypes.byref(pi),
                )
                if ok:
                    _kernel32.CloseHandle(pi.hThread)
                    return pi.hProcess, int(pi.dwProcessId)
                last_err = ctypes.get_last_error()
            raise OSError(f"CreateProcessAsUserW failed: {last_err}")
        finally:
            _kernel32.CloseHandle(h_dup)

else:
    def is_current_process_system() -> bool:
        return False

    def get_current_session_id() -> int:
        return -1

    def get_active_console_session_id() -> int:
        return -1

    def get_input_desktop_name() -> tuple[str, int]:
        return "", 0

    def is_session_locked(session_id: int = -1) -> bool:
        return False

    def is_sas_policy_enabled() -> bool:
        return False

    def is_foreground_elevated_or_lock() -> bool:
        return False

    def is_point_elevated_or_lock(x: int, y: int) -> bool:
        return False

    def attach_thread_to_input_desktop() -> tuple[bool, str, int]:
        return False, "", 0


# ---------------------------------------------------------------------------
# Dedicated single-thread executor (windowless thread so SetThreadDesktop works)
# ---------------------------------------------------------------------------

class _DesktopLane:
    """Serializes Win32 desktop-switching calls on a single clean thread with zero HWNDs."""

    def __init__(self, name: str) -> None:
        self._q: queue.Queue[tuple[Any, tuple[Any, ...], dict[str, Any], threading.Event, list[Any]] | None] = queue.Queue()
        self._closed = threading.Event()
        self._thr = threading.Thread(target=self._loop, name=name, daemon=True)
        self._thr.start()

    def _loop(self) -> None:
        while not self._closed.is_set():
            try:
                item = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                return
            fn, args, kwargs, done_ev, box = item
            try:
                box[0] = fn(*args, **kwargs)
            except BaseException as exc:
                box[1] = exc
            finally:
                done_ev.set()

    def submit(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        if self._closed.is_set():
            raise RuntimeError("desktop_lane_stopped")
        done_ev = threading.Event()
        box: list[Any] = [None, None]
        self._q.put((fn, args, kwargs, done_ev, box))
        while not done_ev.wait(timeout=0.5):
            if self._closed.is_set():
                raise RuntimeError("desktop_lane_stopped")
        if box[1] is not None:
            raise box[1]
        return box[0]

    def close(self) -> None:
        self._closed.set()
        try:
            self._q.put_nowait(None)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Authenticated Loopback IPC Server (Session Worker)
# ---------------------------------------------------------------------------

class SecureDesktopServer:
    """Loopback-only authenticated IPC server running inside the active Windows session."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_HELPER_HOST,
        port: int = DEFAULT_HELPER_PORT,
        token: str = "",
        handlers: dict[str, Any] | None = None,
    ) -> None:
        self.host = DEFAULT_HELPER_HOST if host in ("", "0.0.0.0", "::") else host
        self.port = int(port)
        self.token = str(token or "").strip()
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._input_lane = _DesktopLane("chimera-secdesk-input")
        self._cap_lane = _DesktopLane("chimera-secdesk-cap")
        self._custom_handlers = handlers or {}
        self._prelogin_ctrl: Any = None
        self.started_at = time.time()

    def _auth_ok(self, provided: str) -> bool:
        if not self.token:
            return False
        return hmac.compare_digest(str(provided or "").encode("utf-8"), self.token.encode("utf-8"))

    def handle_request(self, req: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        if not self._auth_ok(str(req.get("token") or "")):
            return {"ok": False, "error": "unauthorized"}, b""
        cmd = str(req.get("cmd") or "").strip().lower()
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if cmd in self._custom_handlers:
            out = self._custom_handlers[cmd](params)
            if isinstance(out, tuple) and len(out) == 2:
                return out[0], out[1]
            return out, b""

        if cmd == "ping" or cmd == "status":
            desk, err = get_input_desktop_name()
            pl_st = self._prelogin_ctrl.status() if self._prelogin_ctrl is not None else None
            return {
                "ok": True,
                "cmd": cmd,
                "pid": os.getpid(),
                "is_system": is_current_process_system(),
                "session_id": get_current_session_id(),
                "active_console_session_id": get_active_console_session_id(),
                "input_desktop": desk,
                "input_desktop_err": err,
                "session_locked": is_session_locked(),
                "sas_enabled": is_sas_policy_enabled(),
                "prelogin_bridge": pl_st,
                "uptime_s": round(time.time() - self.started_at, 1),
            }, b""

        if os.name != "nt":
            return {"ok": False, "error": "windows_only"}, b""

        if cmd == "ui_action":
            return self._input_lane.submit(_exec_secure_ui_action, params), b""

        if cmd == "ui_action_batch":
            events = params.get("events") if isinstance(params.get("events"), list) else []
            last_res: dict[str, Any] = {"ok": True, "via_system_helper": True}
            done = 0
            for ev in events[:32]:
                if isinstance(ev, dict):
                    last_res = self._input_lane.submit(_exec_secure_ui_action, ev)
                    done += 1
            cur = self._input_lane.submit(_exec_cursor_info)
            return {
                "ok": bool(last_res.get("ok", True)),
                "count": done,
                "cursor": [cur.get("x", 0), cur.get("y", 0)],
                "desktop": cur.get("desktop", ""),
                "via_system_helper": True,
            }, b""

        if cmd == "send_sas":
            return self._input_lane.submit(_exec_secure_ui_action, {"op": "send_sas"}), b""

        if cmd == "wake_lockscreen":
            return self._input_lane.submit(_exec_secure_ui_action, {"op": "wake_lockscreen"}), b""

        if cmd == "capture_frame":
            return self._cap_lane.submit(_exec_secure_capture, params)

        if cmd == "cursor_info":
            return self._input_lane.submit(_exec_cursor_info), b""

        return {"ok": False, "error": f"unknown_cmd:{cmd}"}, b""

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        conn.settimeout(15.0)
        try:
            while not self._stop.is_set():
                try:
                    pkt = _recv_packet(conn)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if pkt is None:
                    break
                req, _ = pkt
                try:
                    resp, payload = self.handle_request(req)
                except Exception as exc:
                    resp, payload = {"ok": False, "error": str(exc)[:180]}, b""
                try:
                    _send_packet(conn, resp, payload)
                except OSError:
                    break
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def bind(self) -> int:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(16)
        srv.settimeout(0.5)
        self._sock = srv
        self.port = int(srv.getsockname()[1])
        return self.port

    def serve_forever(self) -> None:
        if self._sock is None:
            self.bind()
        assert self._sock is not None
        try:
            while not self._stop.is_set():
                try:
                    conn, _addr = self._sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                t = threading.Thread(target=self._serve_client, args=(conn,), daemon=True)
                t.start()
        finally:
            self.close()

    def close(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        self._input_lane.close()
        self._cap_lane.close()


# ---------------------------------------------------------------------------
# Pooled Loopback Client (zero overhead when offline or unlocked)
# ---------------------------------------------------------------------------

class SecureDesktopClient:
    """Fast persistent loopback IPC client for the user-session `chimera-tp` daemon."""

    def __init__(self, cfg_path: Path | None = None) -> None:
        self._cfg_path = cfg_path
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._cfg_cache: dict[str, Any] = {}
        self._cfg_ts = 0.0
        self._down_until = 0.0

    def _get_cfg(self, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if force or not self._cfg_cache or (now - self._cfg_ts) > 5.0:
            self._cfg_cache = load_helper_config(self._cfg_path)
            self._cfg_ts = now
        return self._cfg_cache

    def _close_sock_locked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _ensure_sock_locked(self, timeout_s: float) -> tuple[socket.socket, str] | None:
        cfg = self._get_cfg()
        tok = cfg.get("token") or ""
        if not tok:
            return None
        if self._sock is not None:
            return self._sock, tok
        now = time.monotonic()
        if now < self._down_until:
            return None
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(min(0.35, max(0.1, timeout_s)))
        try:
            s.connect((cfg["host"], int(cfg["port"])))
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
            self._sock = s
            return s, tok
        except OSError:
            try:
                s.close()
            except Exception:
                pass
            self._down_until = now + 2.0
            return None

    def call(
        self,
        cmd: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float = 2.0,
        allow_retry: bool = True,
    ) -> tuple[dict[str, Any], bytes] | None:
        with self._lock:
            for attempt in range(2 if allow_retry else 1):
                pair = self._ensure_sock_locked(timeout_s)
                if pair is None:
                    if attempt == 0:
                        self._get_cfg(force=True)
                    return None
                s, tok = pair
                s.settimeout(timeout_s)
                try:
                    _send_packet(s, {"cmd": cmd, "token": tok, "params": params or {}})
                    pkt = _recv_packet(s)
                    if pkt is None:
                        raise OSError("eof")
                    return pkt
                except OSError:
                    self._close_sock_locked()
                    if attempt == 1:
                        self._down_until = time.monotonic() + 2.0
                        return None
            return None

    def status(self, *, force_probe: bool = False) -> dict[str, Any]:
        if force_probe:
            with self._lock:
                self._down_until = 0.0
                self._cfg_ts = 0.0
        res = self.call("status", timeout_s=0.6)
        if res is None:
            cfg = self._get_cfg()
            return {
                "ok": False,
                "live": False,
                "configured": bool(cfg.get("token")),
                "port": int(cfg.get("port") or DEFAULT_HELPER_PORT),
            }
        hdr, _ = res
        return {**hdr, "live": bool(hdr.get("ok")), "configured": True}

    def ui_action(self, params: dict[str, Any]) -> dict[str, Any] | None:
        res = self.call("ui_action", params, timeout_s=1.5)
        return res[0] if res is not None else None

    def ui_action_batch(self, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        res = self.call("ui_action_batch", {"events": events}, timeout_s=2.5)
        return res[0] if res is not None else None

    def send_sas(self) -> dict[str, Any] | None:
        res = self.call("send_sas", {}, timeout_s=2.0)
        return res[0] if res is not None else None

    def wake_lockscreen(self) -> dict[str, Any] | None:
        res = self.call("wake_lockscreen", {}, timeout_s=1.5)
        return res[0] if res is not None else None

    def capture_frame(
        self,
        *,
        monitor: int = 1,
        max_width: int = 1920,
        out_w: int = 0,
        out_h: int = 0,
        quality: int = 82,
        draw_cursor: bool = True,
        raw_bgra: bool = False,
        roi: list[int] | None = None,
        prev_hash: int = 0,
    ) -> tuple[dict[str, Any], bytes] | None:
        params: dict[str, Any] = {
            "monitor": int(monitor),
            "max_width": int(max_width),
            "quality": int(quality),
            "draw_cursor": bool(draw_cursor),
            "raw_bgra": bool(raw_bgra),
            "prev_hash": int(prev_hash),
        }
        if out_w > 0 and out_h > 0:
            params["out_w"] = int(out_w)
            params["out_h"] = int(out_h)
        if roi is not None:
            params["roi"] = [int(v) for v in roi]
        return self.call("capture_frame", params, timeout_s=2.5)

    def cursor_info(self) -> dict[str, Any] | None:
        res = self.call("cursor_info", {}, timeout_s=0.6)
        return res[0] if res is not None else None

    def close(self) -> None:
        with self._lock:
            self._close_sock_locked()


_GLOBAL_CLIENT: SecureDesktopClient | None = None
_STATE_LOCK = threading.Lock()
_CAPTURE_STATE_CACHE: tuple[float, bool] = (0.0, False)
_INPUT_STATE_CACHE: tuple[float, bool] = (0.0, False)


def get_client() -> SecureDesktopClient:
    global _GLOBAL_CLIENT
    if _GLOBAL_CLIENT is None:
        _GLOBAL_CLIENT = SecureDesktopClient()
    return _GLOBAL_CLIENT


def invalidate_input_cache() -> None:
    """Clear the short-TTL UIPI/foreground cache after focus changes or blocked input."""
    with _STATE_LOCK:
        globals()["_INPUT_STATE_CACHE"] = (0.0, False)


def should_use_secure_helper(
    op: str = "",
    *,
    keys: list[str] | None = None,
    x: int | None = None,
    y: int | None = None,
) -> bool:
    """Fast (<0.15ms cached) check deciding whether Windows input/capture needs the SYSTEM helper.

    Capture and input maintain separate caches so 60 FPS `capture` checks (which only need
    the SYSTEM helper on Winlogon/Lock/UAC desktops) never poison input UIPI detection when
    an elevated or UIAccess window is open on the unlocked Default desktop.
    """
    if os.name != "nt":
        return False
    act = str(op or "").strip().lower()
    if act in ("send_sas", "wake_lockscreen"):
        return True
    if act == "hotkey" and is_ctrl_alt_del(keys):
        return True
    if is_current_process_system():
        return False
    now = time.monotonic()
    if act == "capture":
        with _STATE_LOCK:
            ts, cached = _CAPTURE_STATE_CACHE
            if (now - ts) < 0.25:
                return cached
        need = False
        try:
            if is_session_locked():
                need = True
            else:
                desk, err = get_input_desktop_name()
                if err == 5 or (desk and desk.lower() != "default"):
                    need = True
        except Exception:
            need = False
        with _STATE_LOCK:
            globals()["_CAPTURE_STATE_CACHE"] = (now, need)
        return need

    need_fg: bool | None = None
    with _STATE_LOCK:
        ts, cached = _INPUT_STATE_CACHE
        if (now - ts) < 0.12:
            need_fg = cached
    if need_fg is None:
        need_fg = False
        try:
            if is_session_locked():
                need_fg = True
            else:
                desk, err = get_input_desktop_name()
                if err == 5 or (desk and desk.lower() != "default"):
                    need_fg = True
                elif is_foreground_elevated_or_lock():
                    need_fg = True
        except Exception:
            need_fg = False
        with _STATE_LOCK:
            globals()["_INPUT_STATE_CACHE"] = (now, need_fg)
    if need_fg:
        return True
    if x is not None and y is not None and act in ("click", "mouse_down", "mouse_up", "move", "drag", "scroll"):
        try:
            if is_point_elevated_or_lock(int(x), int(y)):
                return True
        except Exception:
            pass
    return False


def get_secure_desktop_status(*, force_probe: bool = False) -> dict[str, Any]:
    """Unified diagnostic status used by `remote_control`, `omega_tail_ops`, and Mobile UI."""
    if os.name != "nt":
        return {
            "ok": True,
            "os": "linux",
            "session_locked": False,
            "input_desktop": "wayland",
            "foreground_elevated": False,
            "helper_live": False,
            "helper_system": False,
            "sas_enabled": False,
        }
    desk, err = get_input_desktop_name()
    locked = is_session_locked()
    fg_elev = is_foreground_elevated_or_lock()
    sas_pol = is_sas_policy_enabled()
    cli = get_client()
    hst = cli.status(force_probe=force_probe)
    return {
        "ok": True,
        "os": "windows",
        "daemon_is_system": is_current_process_system(),
        "session_id": get_current_session_id(),
        "active_console_session_id": get_active_console_session_id(),
        "session_locked": bool(locked or hst.get("session_locked")),
        "input_desktop": str(hst.get("input_desktop") or desk),
        "input_desktop_err": int(err),
        "foreground_elevated": bool(fg_elev),
        "sas_enabled": bool(sas_pol or hst.get("sas_enabled")),
        "helper_configured": bool(hst.get("configured")),
        "helper_live": bool(hst.get("live")),
        "helper_system": bool(hst.get("is_system")),
        "helper_session_id": hst.get("session_id"),
        "helper_pid": hst.get("pid"),
        "helper_port": int(hst.get("port") or load_helper_config().get("port") or DEFAULT_HELPER_PORT),
        "installer_script": "scripts/install_chimera_vdd_and_uac_helper.ps1",
    }


# ---------------------------------------------------------------------------
# CLI Entrypoint (`--supervisor` in Session 0 / `--session-worker` in Session N)
# ---------------------------------------------------------------------------

def _run_supervisor(args: argparse.Namespace) -> int:
    if os.name != "nt":
        sys.stderr.write("win_secure_desktop supervisor is Windows-only\n")
        return 2
    stop = threading.Event()

    def _on_sig(_s: int, _f: Any) -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_sig)
        except Exception:
            pass

    cfg_p = Path(args.config) if args.config else config_path()
    cfg = load_helper_config(cfg_p)
    if not cfg.get("token"):
        cfg = write_helper_config(port=int(args.port or DEFAULT_HELPER_PORT), path=cfg_p)

    # If already running inside an interactive session (>0), serve directly without re-spawning!
    cur_sid = get_current_session_id()
    if cur_sid > 0:
        return _run_session_worker(args)

    worker_handle: Any = None
    worker_sid = -1
    py_exe = args.python or sys.executable
    launcher = str(args.launcher or "").strip()

    def _kill_worker() -> None:
        nonlocal worker_handle, worker_sid
        if worker_handle:
            try:
                _kernel32.TerminateProcess(worker_handle, 0)
                _kernel32.WaitForSingleObject(worker_handle, 1500)
            except Exception:
                pass
            try:
                _kernel32.CloseHandle(worker_handle)
            except Exception:
                pass
            worker_handle = None
            worker_sid = -1

    try:
        while not stop.is_set():
            active_sid = get_active_console_session_id()
            alive = False
            if worker_handle:
                code = _wt.DWORD(0)
                if _kernel32.GetExitCodeProcess(worker_handle, ctypes.byref(code)) and code.value == 259:  # STILL_ACTIVE
                    alive = True
                else:
                    _kill_worker()

            if active_sid > 0 and (not alive or worker_sid != active_sid):
                _kill_worker()
                if launcher and Path(launcher).is_file():
                    extra = [launcher, "--session-worker", "--config", str(cfg_p)]
                else:
                    extra = ["-m", "chimera_tp.platform.win_secure_desktop", "--session-worker", "--config", str(cfg_p)]
                try:
                    worker_handle, _wpid = _spawn_system_worker_in_session(active_sid, py_exe, extra)
                    worker_sid = active_sid
                except Exception:
                    stop.wait(2.0)
                    continue
            stop.wait(1.0)
    finally:
        _kill_worker()
    return 0


def _run_session_worker(args: argparse.Namespace) -> int:
    _enable_dpi_awareness()
    cfg_p = Path(args.config) if args.config else config_path()
    cfg = load_helper_config(cfg_p)
    tok = str(args.token or cfg.get("token") or "").strip()
    port = int(args.port or cfg.get("port") or DEFAULT_HELPER_PORT)
    if not tok:
        sys.stderr.write(f"missing secure_desktop token in {cfg_p}\n")
        return 2
    srv = SecureDesktopServer(host=DEFAULT_HELPER_HOST, port=port, token=tok)

    prelogin_ctrl = None
    want_prelogin = (not bool(getattr(args, "no_prelogin_bridge", False))) and bool(cfg.get("prelogin_bridge", True))
    if want_prelogin:
        try:
            from .win_prelogin_bridge import PreLoginBridgeController, discover_owner_bridge_settings

            b_cfg = discover_owner_bridge_settings(cfg)
            if b_cfg.get("peer_secret") and b_cfg.get("peer_http_base") and b_cfg.get("peer_udp_ip"):
                prelogin_ctrl = PreLoginBridgeController(sd_server=srv, settings=b_cfg)
                srv._prelogin_ctrl = prelogin_ctrl
                prelogin_ctrl.start()
        except Exception:
            prelogin_ctrl = None

    def _on_sig(_s: int, _f: Any) -> None:
        if prelogin_ctrl is not None:
            prelogin_ctrl.stop()
        srv.close()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_sig)
        except Exception:
            pass
    try:
        srv.serve_forever()
    finally:
        if prelogin_ctrl is not None:
            prelogin_ctrl.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CHIMERA Windows Secure Desktop SYSTEM Helper")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--supervisor", action="store_true", help="Session 0 SYSTEM supervisor spawning active-session worker")
    mode.add_argument("--session-worker", action="store_true", help="Active interactive session SYSTEM IPC worker")
    mode.add_argument("--status", action="store_true", help="Probe live Secure Desktop helper status as JSON")
    ap.add_argument("--config", type=str, default="", help="Override secure_desktop.json path")
    ap.add_argument("--port", type=int, default=0, help="Override loopback port (default 9799)")
    ap.add_argument("--token", type=str, default="", help="Override auth token")
    ap.add_argument("--python", type=str, default="", help="Python executable path for spawned session worker")
    ap.add_argument("--launcher", type=str, default="", help="Optional launcher .py script for dynamic release resolution")
    ap.add_argument("--no-prelogin-bridge", action="store_true", help="Disable boot-to-logon PHANTOM pre-login bridge")
    args = ap.parse_args(argv)

    if args.config:
        os.environ["CHIMERA_SECURE_DESKTOP_CONFIG"] = args.config
    if args.status:
        print(json.dumps(get_secure_desktop_status(force_probe=True), indent=2))
        return 0
    if args.supervisor:
        return _run_supervisor(args)
    return _run_session_worker(args)


if __name__ == "__main__":
    raise SystemExit(main())
