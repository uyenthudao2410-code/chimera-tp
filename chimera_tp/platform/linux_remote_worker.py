"""On-Demand Linux GNOME Wayland Remote Desktop Worker (Mutter + PipeWire + GStreamer).

Spawned lazily by `remote_ws.py` / `remote_control.py` ONLY while a remote client is viewing or
controlling a Linux desktop (`svhome`), and exits cleanly on disconnect so the persistent
`chimera-hyper-daemon` keeps 0 bytes of permanent GLib/GStreamer/PipeWire RSS overhead!

Wire protocol over stdin/stdout (`--stream`):
  Length-prefixed `[u32_be len][payload]` using the exact same CHIMERA Phantom-Stream binary
  opcodes as Windows DXGI (`0x54` tile frames, `0x13` pong, `0x01` move, `0x02` btn, `0x03` click,
  `0x04` scroll, `0x10` JSON cmd, `0x11` JSON cfg, `0x12` ping, `0x14` ack).
"""

from __future__ import annotations

import argparse
from collections import deque
import io
import json
import os
import re
import select
import signal
import struct
import sys
import threading
import time
from typing import Any, Callable

from .remote_tiles import encode_tile_packet as _encode_tile_packet
from .remote_video import (
    MAX_WORKER_PAYLOAD,
    read_worker_bytes as _read_exact_stream,
    write_worker_message as _write_framed,
)


_BTN_EVDEV = (272, 274, 273)  # BTN_LEFT, BTN_MIDDLE, BTN_RIGHT

_X11_KEYSYM: dict[str, int] = {
    "backspace": 0xFF08,
    "tab": 0xFF09,
    "enter": 0xFF0D,
    "return": 0xFF0D,
    "esc": 0xFF1B,
    "escape": 0xFF1B,
    "space": 0x0020,
    " ": 0x0020,
    "home": 0xFF50,
    "left": 0xFF51,
    "arrowleft": 0xFF51,
    "up": 0xFF52,
    "arrowup": 0xFF52,
    "right": 0xFF53,
    "arrowright": 0xFF53,
    "down": 0xFF54,
    "arrowdown": 0xFF54,
    "pgup": 0xFF55,
    "pageup": 0xFF55,
    "pgdn": 0xFF56,
    "pagedown": 0xFF56,
    "end": 0xFF57,
    "insert": 0xFF63,
    "del": 0xFFFF,
    "delete": 0xFFFF,
    "printscreen": 0xFF61,
    "capslock": 0xFFE5,
    "shift": 0xFFE1,
    "ctrl": 0xFFE3,
    "control": 0xFFE3,
    "alt": 0xFFE9,
    "win": 0xFFEB,
    "lwin": 0xFFEB,
    "super": 0xFFEB,
    "meta": 0xFFEB,
    **{f"f{i}": 0xFFBD + i for i in range(1, 13)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): ord(chr(c).lower()) for c in range(ord("A"), ord("Z") + 1)},
}


def _char_to_keysym(ch: str) -> int:
    code = ord(ch)
    if code == 0x0A or code == 0x0D:
        return 0xFF0D
    if code == 0x09:
        return 0xFF09
    if 0x20 <= code <= 0x7E:
        return code
    # X11 Unicode keysym convention (fallback when clipboard paste tool is unavailable)
    return 0x01000000 | code


_COMPOSING_IME_TOKENS = (
    "unikey", "bamboo", "telex", "vni", "m17n",
    "pinyin", "mozc", "anthy", "hangul", "bopomofo", "chewing", "rime",
)
_IME_CACHE_LOCK = threading.Lock()
_IME_CACHE: tuple[float, bool] = (0.0, False)
_GIO_INPUT_SETTINGS: Any = None
_GIO_INPUT_SETTINGS_TRIED = False


def _read_gnome_mru_in_process() -> str | None:
    """Return the GNOME MRU source, an empty MRU (''), or a read failure (None)."""
    global _GIO_INPUT_SETTINGS, _GIO_INPUT_SETTINGS_TRIED
    if not _GIO_INPUT_SETTINGS_TRIED:
        _GIO_INPUT_SETTINGS_TRIED = True
        try:
            import gi  # type: ignore

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio  # type: ignore

            _GIO_INPUT_SETTINGS = Gio.Settings.new("org.gnome.desktop.input-sources")
        except Exception:
            _GIO_INPUT_SETTINGS = None
    if _GIO_INPUT_SETTINGS is None:
        return None
    try:
        mru = _GIO_INPUT_SETTINGS.get_value("mru-sources").unpack()
        if isinstance(mru, (list, tuple)) and not mru:
            return ""
        if mru and isinstance(mru, (list, tuple)) and len(mru[0]) >= 2:
            return f"{mru[0][0]}:{mru[0][1]}"
    except Exception:
        return None
    return None


def _composes(source_type: str, source_id: str) -> bool:
    return source_type == "ibus" and any(token in source_id for token in _COMPOSING_IME_TOKENS)


def _probe_composing_ime() -> bool:
    source = _read_gnome_mru_in_process()
    if source:
        kind, _, name = source.lower().partition(":")
        return _composes(kind, name)

    import shutil

    def read_tool(name: str, *args: str) -> str:
        executable = shutil.which(name)
        if not executable:
            return ""
        import subprocess

        try:
            result = subprocess.run(
                [executable, *args], capture_output=True, text=True, timeout=0.4, check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return ""
        return (result.stdout or "").strip().lower()

    # An empty MRU and a failed read are different. Only retry the latter
    # with gsettings. IBus and Fcitx can also be used independently of GNOME.
    if source is None:
        mru = read_tool("gsettings", "get", "org.gnome.desktop.input-sources", "mru-sources")
        first = re.search(r"\(\s*'([^']+)'\s*,\s*'([^']+)'\s*\)", mru)
        if first:
            return _composes(first.group(1), first.group(2))
    return _composes("ibus", read_tool("ibus", "engine")) or read_tool("fcitx5-remote") == "2"


def _is_composing_ime_active(cache_ttl_s: float = 5.0) -> bool:
    """Check the active desktop source before translating text into key events."""
    global _IME_CACHE
    now = time.monotonic()
    with _IME_CACHE_LOCK:
        ts, cached = _IME_CACHE
        if now - ts < cache_ttl_s:
            return cached
    try:
        active = _probe_composing_ime()
    except Exception:
        active = False
    with _IME_CACHE_LOCK:
        _IME_CACHE = (now, active)
    return active


def _segment_needs_clipboard_paste(segment: str, *, composing_ime: bool = False) -> bool:
    """True when Mutter NotifyKeyboardKeysym would drop Unicode (Wayland Electron/Chromium) or collide with IBus Unikey."""
    if not segment:
        return False
    for ch in segment:
        code = ord(ch)
        if code > 0x7E:
            return True
        if composing_ime and (("a" <= ch <= "z") or ("A" <= ch <= "Z")):
            return True
    return False


def _ensure_session_env() -> None:
    uid = os.getuid()
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    os.environ.setdefault("WAYLAND_DISPLAY", "wayland-0")


def _list_mutter_monitors(bus: Any) -> list[dict[str, Any]]:
    from gi.repository import Gio  # type: ignore

    try:
        res = bus.call_sync(
            "org.gnome.Mutter.DisplayConfig",
            "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig",
            "GetCurrentState",
            None, None, Gio.DBusCallFlags.NONE, 3000, None,
        )
        _, monitors, logical_monitors, _ = res.unpack()
        pos_map: dict[str, tuple[int, int]] = {}
        for lm in logical_monitors:
            lx, ly = int(lm[0]), int(lm[1])
            for c_info in lm[5]:
                pos_map[str(c_info[0])] = (lx, ly)
        out: list[dict[str, Any]] = []
        for idx, m in enumerate(monitors, start=1):
            conn = str(m[0][0])
            w, h = 1366, 768
            for mode in m[1]:
                # mode = (id, w, h, refresh, pref_scale, supported_scales, props)
                props = mode[6] if len(mode) > 6 and isinstance(mode[6], dict) else {}
                if props.get("is-current"):
                    w, h = int(mode[1]), int(mode[2])
                    break
            lx, ly = pos_map.get(conn, (0, 0))
            out.append({"index": idx, "connector": conn, "left": lx, "top": ly, "width": w, "height": h})
        return out
    except Exception:
        return []


def _diff_bands(curr: bytes, prev: bytes, w: int, h: int, bands: int = 16) -> list[tuple[int, int, int, int]]:
    """Group adjacent changed scanline bands using native bytes comparisons."""
    row_bytes = w * 4
    bh = max(16, (h + bands - 1) // bands)
    dirty_ranges: list[list[int]] = []
    reference = memoryview(prev)
    y = 0
    while y < h:
        y2 = min(h, y + bh)
        off1 = y * row_bytes
        off2 = y2 * row_bytes
        if not curr.startswith(reference[off1:off2], off1):
            if dirty_ranges and dirty_ranges[-1][1] >= y:
                dirty_ranges[-1][1] = y2
            else:
                dirty_ranges.append([y, y2])
        y = y2
    return [(0, r[0], w, r[1] - r[0]) for r in dirty_ranges]


def _diff_dirty_rects(
    curr: bytes,
    prev: bytes,
    w: int,
    h: int,
    *,
    cols: int = 8,
    rows: int = 12,
) -> list[tuple[int, int, int, int]]:
    """Find changed regions using native bytes comparisons on every affected row.

    First narrows to changed horizontal bands, then refines horizontally into tight 2D
    bounding boxes so typing/cursor/AI-streaming only transmits tiny ~2-8 KB lossless patches.
    """
    bands = _diff_bands(curr, prev, w, h, bands=rows)
    if not bands:
        return []
    total_band_h = sum(bh for _, _, _, bh in bands)
    if total_band_h >= int(h * 0.72):
        return [(0, 0, w, h)]

    row_bytes = w * 4
    cw = max(32, (w + cols - 1) // cols)
    out: list[tuple[int, int, int, int]] = []
    reference = memoryview(prev)
    for _, by, _, bh in bands:
        # A single one-pixel stroke on an odd row is a real change.
        min_col = cols
        max_col = -1
        for c in range(cols):
            x0 = c * cw
            if x0 >= w:
                break
            x1 = min(w, x0 + cw)
            b0 = x0 * 4
            b1 = x1 * 4
            dirty_col = False
            for yy in range(by, by + bh):
                base = yy * row_bytes
                if not curr.startswith(reference[base + b0:base + b1], base + b0):
                    dirty_col = True
                    break
            if dirty_col:
                if c < min_col:
                    min_col = c
                if c > max_col:
                    max_col = c
        if max_col >= min_col:
            rx = max(0, min_col * cw)
            rx2 = min(w, (max_col + 1) * cw)
            out.append((rx, by, max(1, rx2 - rx), bh))
    return out


_CLIP_TEXT_MIMES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain")
_CLIP_IMAGE_MIMES = ("image/png",)
_CLIP_ALL_MIMES = _CLIP_TEXT_MIMES + _CLIP_IMAGE_MIMES
_CLIP_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_CLIP_MAX_CHARS = 524_288
_CLIP_MAX_IMAGE_BYTES = 3_500_000
_CLIP_MAX_IMAGE_DIM = 8192
_CLIP_MAX_RAW_DIB_BYTES = 64 * 1024 * 1024
_CLIP_ECHO_WINDOW_S = 3.5


def _clip_digest(payload: bytes) -> str:
    if not payload:
        return ""
    import hashlib

    return hashlib.sha256(payload).hexdigest()


def _clip_unwrap(val: Any) -> Any:
    return val.unpack() if hasattr(val, "unpack") else val


def _clip_set_nonblocking(fd: int) -> bool:
    if os.name == "nt":
        return False
    try:
        os.set_blocking(fd, False)
        return True
    except Exception:
        return False


def _clip_take_fd(fd_list: Any, fd_idx: int) -> int:
    if hasattr(fd_list, "steal_fds"):
        fds = list(fd_list.steal_fds())
        chosen = int(fds[fd_idx])
        for idx, other in enumerate(fds):
            if idx != fd_idx:
                try:
                    os.close(int(other))
                except OSError:
                    pass
        return chosen
    return int(fd_list.get(fd_idx))


def _clip_read_fd(fd: int, max_bytes: int, timeout_s: float = 3.0) -> tuple[bytes | None, str]:
    deadline = time.monotonic() + max(0.05, float(timeout_s))
    nonblock = _clip_set_nonblocking(fd)
    buf = bytearray()
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return None, "timeout"
        if nonblock:
            try:
                ready, _, _ = select.select([fd], [], [], rem)
            except (OSError, ValueError):
                return None, "io_error"
            if not ready:
                return None, "timeout"
        want = min(65536, max_bytes - len(buf) + 1)
        try:
            chunk = os.read(fd, max(1, want))
        except BlockingIOError:
            continue
        except OSError:
            return None, "io_error"
        if not chunk:
            return bytes(buf), ""
        buf.extend(chunk)
        if len(buf) > max_bytes:
            return None, "too_large"


def _clip_write_fd(fd: int, payload: bytes, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + max(0.05, float(timeout_s))
    nonblock = _clip_set_nonblocking(fd)
    mv = memoryview(payload)
    off = 0
    while off < len(mv):
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        if nonblock:
            try:
                _, ready, _ = select.select([], [fd], [], rem)
            except (OSError, ValueError):
                return False
            if not ready:
                return False
        try:
            n = os.write(fd, mv[off : off + 65536])
        except BlockingIOError:
            continue
        except OSError:
            return False
        if n <= 0:
            return False
        off += n
    return True


def _validate_png_bytes(raw: bytes, max_bytes: int) -> tuple[int, int] | None:
    if not raw or len(raw) < 24 or len(raw) > max_bytes or not raw.startswith(_CLIP_PNG_MAGIC):
        return None
    w, h = struct.unpack_from(">II", raw, 16)
    if min(w, h) < 1 or max(w, h) > _CLIP_MAX_IMAGE_DIM or w * h * 4 > _CLIP_MAX_RAW_DIB_BYTES:
        return None
    return int(w), int(h)


class _MutterClipboardBridge:
    """Unified bidirectional Mutter RemoteDesktop clipboard bridge (UTF-8 text + PNG)."""

    def __init__(
        self,
        bus: Any,
        rd_path: str,
        bus_lock: threading.Lock,
        Gio: Any,
        GLib: Any,
        on_remote_clip: Callable[[dict[str, Any]], None] | None = None,
        *,
        max_chars: int = _CLIP_MAX_CHARS,
        max_image_bytes: int = _CLIP_MAX_IMAGE_BYTES,
    ) -> None:
        self._bus = bus
        self._rd_path = rd_path
        self._bus_lock = bus_lock
        self._Gio = Gio
        self._GLib = GLib
        self._on_remote_clip = on_remote_clip
        self._max_chars = max(1, min(int(max_chars), _CLIP_MAX_CHARS))
        self._max_image_bytes = max(1, min(int(max_image_bytes), _CLIP_MAX_IMAGE_BYTES))

        self._lock = threading.Lock()
        self.available = False
        self.enabled = False
        self._closed = False
        self._sub_ids: list[int] = []
        self._offer_bytes: bytes = b""
        self._offer_mimes: tuple[str, ...] = ()
        self._saved_sync_bytes: bytes | None = None
        self._saved_sync_mimes: tuple[str, ...] = ()
        self.consumed_ev = threading.Event()
        self._last_in_hash: str = ""
        self._last_in_ts: float = 0.0
        self._last_out_hash: str = ""
        self._read_gen: int = 0
        self._restore_timer: threading.Timer | None = None
        self._paste_gen: int = 0

    def enable_before_start(self) -> bool:
        """Subscribe clipboard signals and call EnableClipboard prior to Session.Start()."""
        if not self._rd_path:
            return False
        sub_ids: list[int] = []
        try:
            sub_ids.append(
                self._bus.signal_subscribe(
                    "org.gnome.Mutter.RemoteDesktop",
                    "org.gnome.Mutter.RemoteDesktop.Session",
                    "SelectionTransfer",
                    self._rd_path,
                    None,
                    self._Gio.DBusSignalFlags.NONE,
                    self._on_selection_transfer,
                )
            )
            sub_ids.append(
                self._bus.signal_subscribe(
                    "org.gnome.Mutter.RemoteDesktop",
                    "org.gnome.Mutter.RemoteDesktop.Session",
                    "SelectionOwnerChanged",
                    self._rd_path,
                    None,
                    self._Gio.DBusSignalFlags.NONE,
                    self._on_selection_owner_changed,
                )
            )
            enabled_ok = False
            for opts in (
                {"mime-types": self._GLib.Variant("as", list(_CLIP_ALL_MIMES))},
                {},
            ):
                try:
                    with self._bus_lock:
                        self._bus.call_sync(
                            "org.gnome.Mutter.RemoteDesktop",
                            self._rd_path,
                            "org.gnome.Mutter.RemoteDesktop.Session",
                            "EnableClipboard",
                            self._GLib.Variant("(a{sv})", (opts,)),
                            None,
                            self._Gio.DBusCallFlags.NONE,
                            3000,
                            None,
                        )
                    enabled_ok = True
                    break
                except Exception:
                    continue
            if not enabled_ok:
                raise RuntimeError("enable_clipboard_failed")
            with self._lock:
                self._sub_ids = sub_ids
                self.available = True
            return True
        except Exception:
            for sid in sub_ids:
                try:
                    self._bus.signal_unsubscribe(sid)
                except Exception:
                    pass
            with self._lock:
                self._sub_ids = []
                self.available = False
            return False

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self.enabled = bool(enabled) and not self._closed
            self._read_gen += 1
            en = self.enabled
            mode = "mutter" if self.available else "wl_copy"
        return {"type": "status", "enabled": en, "mode": mode}

    def is_enabled(self) -> bool:
        with self._lock:
            return self.enabled and not self._closed

    def _set_selection(self, mimes: tuple[str, ...]) -> bool:
        if not self._rd_path:
            return False
        with self._bus_lock:
            try:
                self._bus.call_sync(
                    "org.gnome.Mutter.RemoteDesktop",
                    self._rd_path,
                    "org.gnome.Mutter.RemoteDesktop.Session",
                    "SetSelection",
                    self._GLib.Variant("(a{sv})", ({"mime-types": self._GLib.Variant("as", list(mimes))},)),
                    None,
                    self._Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
                return True
            except Exception:
                return False

    def _cancel_restore_timer_locked(self) -> None:
        tmr = self._restore_timer
        self._restore_timer = None
        if tmr is not None:
            try:
                tmr.cancel()
            except Exception:
                pass

    def offer_for_paste(self, data: bytes) -> bool:
        """Temporarily claim Mutter selection for UTF-8 typing without overwriting saved sync offer."""
        with self._lock:
            if not self.available or self._closed or not self._rd_path:
                return False
            self._cancel_restore_timer_locked()
            self._paste_gen += 1
            self._offer_bytes = data
            self._offer_mimes = _CLIP_TEXT_MIMES
            self._last_in_hash = _clip_digest(data)
            self._last_in_ts = time.monotonic()
        ok = self._set_selection(_CLIP_TEXT_MIMES)
        if ok:
            # Clear AFTER SetSelection so any immediate compositor sync probe does not satisfy paste.
            self.consumed_ev.clear()
        return ok

    def schedule_restore_sync_offer(self, delay_s: float = 0.75) -> None:
        """Debounced restore so rapid Vietnamese Ctrl+V typing never races with image/text sync offer."""
        with self._lock:
            self._cancel_restore_timer_locked()
            if (
                self._closed
                or not self.available
                or not self._rd_path
                or self._saved_sync_bytes is None
                or not self._saved_sync_mimes
            ):
                return
            expected_gen = self._paste_gen

            def _fire() -> None:
                with self._lock:
                    if self._closed or self._paste_gen != expected_gen:
                        return
                    self._restore_timer = None
                self.restore_sync_offer()

            tmr = threading.Timer(max(0.05, float(delay_s)), _fire)
            tmr.daemon = True
            self._restore_timer = tmr
            tmr.start()

    def restore_sync_offer(self) -> None:
        """Restore the last synchronized remote clipboard offer after temporary IME paste."""
        with self._lock:
            self._cancel_restore_timer_locked()
            if (
                self._closed
                or not self.available
                or not self._rd_path
                or self._saved_sync_bytes is None
                or not self._saved_sync_mimes
            ):
                return
            self._offer_bytes = self._saved_sync_bytes
            self._offer_mimes = self._saved_sync_mimes
            mimes = self._saved_sync_mimes
            self._last_in_hash = _clip_digest(self._saved_sync_bytes)
            self._last_in_ts = time.monotonic()
        self._set_selection(mimes)

    def set_clipboard(
        self,
        kind: str,
        *,
        text: str = "",
        data_b64: str = "",
        sha256: str = "",
    ) -> dict[str, Any]:
        del sha256  # Always derive digest locally from validated payload bytes.
        k = str(kind or "text").strip().lower()
        if k == "text":
            val = str(text or "")
            if len(val) > self._max_chars or "\x00" in val:
                return {"ok": False, "error": "invalid_clipboard_text"}
            try:
                raw = val.encode("utf-8")
            except UnicodeError:
                return {"ok": False, "error": "invalid_clipboard_text"}
            mimes = _CLIP_TEXT_MIMES
            digest = _clip_digest(raw)
        elif k == "image":
            import base64

            b64_s = str(data_b64 or "").strip()
            if not b64_s or len(b64_s) > 4 * ((self._max_image_bytes + 2) // 3):
                return {"ok": False, "error": "invalid_png_size"}
            try:
                raw = base64.b64decode(b64_s, validate=True)
            except Exception:
                return {"ok": False, "error": "invalid_clipboard_image"}
            if _validate_png_bytes(raw, self._max_image_bytes) is None:
                return {"ok": False, "error": "invalid_clipboard_image"}
            mimes = _CLIP_IMAGE_MIMES
            digest = _clip_digest(raw)
        else:
            return {"ok": False, "error": "unsupported_clipboard_kind"}

        with self._lock:
            self._cancel_restore_timer_locked()
            self._paste_gen += 1
            self._offer_bytes = raw
            self._offer_mimes = mimes
            self._saved_sync_bytes = raw
            self._saved_sync_mimes = mimes
            self._last_in_hash = digest
            self._last_in_ts = time.monotonic()
            self._last_out_hash = ""
            use_mutter = self.available and not self._closed and bool(self._rd_path)

        if use_mutter:
            if self._set_selection(mimes):
                return {"ok": True, "kind": k, "sha256": digest, "mode": "mutter"}
            return {"ok": False, "kind": k, "sha256": digest, "mode": "mutter", "error": "set_selection_failed"}

        # Fallback when Mutter EnableClipboard is unavailable.
        try:
            from . import remote_control as rc

            if k == "text":
                res = rc.clipboard_set(val, auto_paste=False)
            else:
                res = rc.clipboard_set_image_png(b64_s, auto_paste=False)
            out: dict[str, Any] = {
                "ok": bool(res.get("ok")),
                "kind": k,
                "sha256": digest,
                "mode": "wl_copy",
            }
            if not out["ok"]:
                out["error"] = str(res.get("error") or "clipboard_set_failed")
            return out
        except Exception as exc:
            return {"ok": False, "kind": k, "sha256": digest, "mode": "wl_copy", "error": str(exc)}

    def _on_selection_owner_changed(
        self,
        _conn: Any,
        _sender: Any,
        _path: Any,
        _iface: Any,
        _sig: Any,
        params: Any,
    ) -> None:
        try:
            unpacked = params.unpack()
            opts = unpacked[0] if isinstance(unpacked, tuple) and unpacked else unpacked
            if not isinstance(opts, dict):
                return
            if bool(_clip_unwrap(opts.get("session-is-owner", False))):
                return
            raw_mimes = _clip_unwrap(opts.get("mime-types", [])) or []
            mime_list = [str(_clip_unwrap(m)) for m in raw_mimes]
        except Exception:
            return

        chosen_mime = ""
        chosen_kind = ""
        for m in _CLIP_TEXT_MIMES:
            if m in mime_list:
                chosen_mime = m
                chosen_kind = "text"
                break
        if not chosen_mime:
            for m in _CLIP_IMAGE_MIMES:
                if m in mime_list:
                    chosen_mime = m
                    chosen_kind = "image"
                    break
        if not chosen_mime:
            return

        with self._lock:
            if self._closed or not self.enabled or self._on_remote_clip is None:
                return
            self._read_gen += 1
            gen = self._read_gen

        t = threading.Thread(
            target=self._read_selection_worker,
            args=(chosen_mime, chosen_kind, gen),
            name="chimera-mutter-clip-read",
            daemon=True,
        )
        t.start()

    def _read_selection_worker(self, mime: str, kind: str, gen: int) -> None:
        fd: int | None = None
        try:
            with self._bus_lock:
                res, fd_list = self._bus.call_with_unix_fd_list_sync(
                    "org.gnome.Mutter.RemoteDesktop",
                    self._rd_path,
                    "org.gnome.Mutter.RemoteDesktop.Session",
                    "SelectionRead",
                    self._GLib.Variant("(s)", (mime,)),
                    self._GLib.VariantType("(h)"),
                    self._Gio.DBusCallFlags.NONE,
                    2000,
                    None,
                    None,
                )
            fd_idx = int(res.unpack()[0])
            fd = _clip_take_fd(fd_list, fd_idx)
            max_bytes = (self._max_chars * 4 + 16) if kind == "text" else self._max_image_bytes
            raw, err = _clip_read_fd(fd, max_bytes=max_bytes, timeout_s=3.0)
        except Exception:
            return
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

        if err or not raw:
            return

        if kind == "text":
            try:
                text = raw.decode("utf-8", "replace")
            except Exception:
                return
            if not text or len(text) > self._max_chars or "\x00" in text:
                return
            digest = _clip_digest(text.encode("utf-8"))
            ev: dict[str, Any] = {
                "type": "clip",
                "kind": "text",
                "text": text,
                "chars": len(text),
                "sha256": digest,
                "ts": int(time.time() * 1000),
            }
        else:
            dims = _validate_png_bytes(raw, self._max_image_bytes)
            if dims is None:
                return
            import base64

            w, h = dims
            digest = _clip_digest(raw)
            ev = {
                "type": "clip",
                "kind": "image",
                "mime": "image/png",
                "data_b64": base64.b64encode(raw).decode("ascii"),
                "bytes": len(raw),
                "width": w,
                "height": h,
                "sha256": digest,
                "ts": int(time.time() * 1000),
            }

        now = time.monotonic()
        with self._lock:
            if self._closed or not self.enabled or gen != self._read_gen:
                return
            if digest == self._last_in_hash and (now - self._last_in_ts) <= _CLIP_ECHO_WINDOW_S:
                return
            if digest == self._last_out_hash:
                return
            self._last_out_hash = digest
            cb = self._on_remote_clip
        if cb is not None:
            try:
                cb(ev)
            except Exception:
                pass

    def _on_selection_transfer(
        self,
        _conn: Any,
        _sender: Any,
        _path: Any,
        _iface: Any,
        _sig: Any,
        params: Any,
    ) -> None:
        """Spawn non-blocking writer for Mutter SelectionTransfer so GLib loop never stalls."""
        try:
            mime, serial = params.unpack()
        except Exception:
            return
        with self._lock:
            if self._closed:
                return
            payload = self._offer_bytes
            mimes = self._offer_mimes
        t = threading.Thread(
            target=self._write_selection_worker,
            args=(str(mime), int(serial), payload, mimes),
            name="chimera-mutter-clip-write",
            daemon=True,
        )
        t.start()

    def _write_selection_worker(
        self,
        mime: str,
        serial: int,
        payload: bytes,
        offered_mimes: tuple[str, ...],
    ) -> None:
        ok = False
        if self._rd_path and mime in offered_mimes:
            fd: int | None = None
            try:
                with self._bus_lock:
                    res, fd_list = self._bus.call_with_unix_fd_list_sync(
                        "org.gnome.Mutter.RemoteDesktop",
                        self._rd_path,
                        "org.gnome.Mutter.RemoteDesktop.Session",
                        "SelectionWrite",
                        self._GLib.Variant("(u)", (int(serial),)),
                        self._GLib.VariantType("(h)"),
                        self._Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                        None,
                    )
                fd_idx = int(res.unpack()[0])
                fd = _clip_take_fd(fd_list, fd_idx)
                ok = _clip_write_fd(fd, payload, timeout_s=3.0)
            except Exception:
                ok = False
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        if self._rd_path:
            try:
                with self._bus_lock:
                    self._bus.call_sync(
                        "org.gnome.Mutter.RemoteDesktop",
                        self._rd_path,
                        "org.gnome.Mutter.RemoteDesktop.Session",
                        "SelectionWriteDone",
                        self._GLib.Variant("(ub)", (int(serial), bool(ok))),
                        None,
                        self._Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                    )
            except Exception:
                pass
        if ok:
            self.consumed_ev.set()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.enabled = False
            self._cancel_restore_timer_locked()
            self._read_gen += 1
            subs = list(self._sub_ids)
            self._sub_ids.clear()
            was_avail = self.available
            self.available = False
            rd_path = self._rd_path
        for sid in subs:
            try:
                self._bus.signal_unsubscribe(sid)
            except Exception:
                pass
        if was_avail and rd_path:
            try:
                with self._bus_lock:
                    self._bus.call_sync(
                        "org.gnome.Mutter.RemoteDesktop",
                        rd_path,
                        "org.gnome.Mutter.RemoteDesktop.Session",
                        "DisableClipboard",
                        None,
                        None,
                        self._Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                    )
            except Exception:
                pass


class _MutterSession:
    def __init__(
        self,
        monitor_idx: int = 1,
        draw_cursor: bool = False,
        on_clip: Callable[[dict[str, Any]], None] | None = None,
        native_capture: bool = False,
    ) -> None:
        _ensure_session_env()
        import gi  # type: ignore

        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib  # type: ignore

        self._Gio = Gio
        self._GLib = GLib
        self._Gst = None
        self._native = None
        self._use_native = native_capture
        self._keyboard_seat = None
        self._native_deadline = 0.0
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._bus_lock = threading.Lock()
        self.rd_path: str | None = None
        self.sc_path: str | None = None
        self.stream_path: str = ""
        self.pw_node_id: int = 0
        self.pipe: Any = None
        self.sink: Any = None
        self.mon_left = 0
        self.mon_top = 0
        self.mon_w = 1366
        self.mon_h = 768
        self.mon_count = 1
        self.cur_x = 683
        self.cur_y = 384
        self._positioned = False
        self._rd_errors = 0
        self._pointer_slots = (
            threading.BoundedSemaphore(4) if native_capture and os.getenv("CHIMERA_POINTER_PIPELINE") != "0"
            else None
        )
        self._on_clip = on_clip
        self._clip_bridge: _MutterClipboardBridge | None = None
        self._glib_loop: Any = None
        self._glib_thr: threading.Thread | None = None
        self._open(monitor_idx=monitor_idx, draw_cursor=draw_cursor)

    def _open(self, *, monitor_idx: int, draw_cursor: bool) -> None:
        Gio, GLib = self._Gio, self._GLib
        mons = _list_mutter_monitors(self.bus)
        self.mon_count = max(1, len(mons))

        rd_ret = self.bus.call_sync(
            "org.gnome.Mutter.RemoteDesktop",
            "/org/gnome/Mutter/RemoteDesktop",
            "org.gnome.Mutter.RemoteDesktop",
            "CreateSession",
            None, None, Gio.DBusCallFlags.NONE, 4000, None,
        )
        self.rd_path = rd_ret.unpack()[0]
        rd_id = self.bus.call_sync(
            "org.gnome.Mutter.RemoteDesktop",
            self.rd_path,
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.gnome.Mutter.RemoteDesktop.Session", "SessionId")),
            None, Gio.DBusCallFlags.NONE, 4000, None,
        ).unpack()[0]

        sc_ret = self.bus.call_sync(
            "org.gnome.Mutter.ScreenCast",
            "/org/gnome/Mutter/ScreenCast",
            "org.gnome.Mutter.ScreenCast",
            "CreateSession",
            GLib.Variant("(a{sv})", ({"remote-desktop-session-id": GLib.Variant("s", rd_id)},)),
            None, Gio.DBusCallFlags.NONE, 4000, None,
        )
        self.sc_path = sc_ret.unpack()[0]

        cursor_mode = 1 if draw_cursor else 0  # 0=hidden, 1=embedded
        if mons:
            pick = mons[min(max(0, monitor_idx - 1), len(mons) - 1)]
            self.mon_left = pick["left"]
            self.mon_top = pick["top"]
            self.mon_w = pick["width"]
            self.mon_h = pick["height"]
            st_ret = self.bus.call_sync(
                "org.gnome.Mutter.ScreenCast",
                self.sc_path,
                "org.gnome.Mutter.ScreenCast.Session",
                "RecordMonitor",
                GLib.Variant("(sa{sv})", (pick["connector"], {"cursor-mode": GLib.Variant("u", cursor_mode)})),
                None, Gio.DBusCallFlags.NONE, 4000, None,
            )
        else:
            st_ret = self.bus.call_sync(
                "org.gnome.Mutter.ScreenCast",
                self.sc_path,
                "org.gnome.Mutter.ScreenCast.Session",
                "RecordVirtual",
                GLib.Variant("(a{sv})", ({"cursor-mode": GLib.Variant("u", cursor_mode), "is-platform": GLib.Variant("b", False)},)),
                None, Gio.DBusCallFlags.NONE, 4000, None,
            )
        self.stream_path = st_ret.unpack()[0]

        # Enable unified bidirectional Mutter RemoteDesktop Clipboard before Session.Start().
        self._clip_bridge = _MutterClipboardBridge(
            self.bus,
            str(self.rd_path or ""),
            self._bus_lock,
            Gio,
            GLib,
            on_remote_clip=self._on_clip,
        )
        self._clip_bridge.enable_before_start()

        pw_nodes: list[int] = []
        pw_ready = threading.Event()

        def _on_pw(_conn: Any, _sender: Any, _path: Any, _iface: Any, _sig: Any, params: Any) -> None:
            pw_nodes.append(int(params.unpack()[0]))
            pw_ready.set()

        sub = self.bus.signal_subscribe(
            "org.gnome.Mutter.ScreenCast",
            "org.gnome.Mutter.ScreenCast.Stream",
            "PipeWireStreamAdded",
            self.stream_path,
            None,
            Gio.DBusSignalFlags.NONE,
            _on_pw,
        )
        self._glib_loop = GLib.MainLoop()
        self._glib_thr = threading.Thread(
            target=self._glib_loop.run,
            name="chimera-mutter-glib",
            daemon=True,
        )
        self._glib_thr.start()
        try:
            self.bus.call_sync(
                "org.gnome.Mutter.RemoteDesktop",
                self.rd_path,
                "org.gnome.Mutter.RemoteDesktop.Session",
                "Start",
                None, None, Gio.DBusCallFlags.NONE, 4000, None,
            )
            if self._use_native:
                from .linux_keyboard import attach_keyboard

                self._keyboard_seat = attach_keyboard(self.bus, self.rd_path, Gio, GLib, pointer=True)
            pw_ready.wait(timeout=3.5)
        finally:
            try:
                self.bus.signal_unsubscribe(sub)
            except Exception:
                pass
        if not pw_nodes:
            self.close()
            raise RuntimeError("pipewire_node_timeout")
        self.pw_node_id = pw_nodes[0]
        if self._use_native:
            try:
                from .linux_pipewire import PipeWireCapture

                self._native = PipeWireCapture(self.pw_node_id)
                self._native_deadline = time.monotonic() + .65
                return
            except (OSError, ValueError, ImportError):
                self._native = None
        self._open_gstreamer()

    def _open_gstreamer(self) -> None:
        import gi  # type: ignore

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst  # type: ignore

        Gst.init(None)
        self._Gst = Gst
        try:
            gi.require_version("GstVideo", "1.0")
            from gi.repository import GstVideo  # type: ignore
        except (ImportError, ValueError):
            # Minimal installations may have only the core GStreamer typelib.
            self._GstVideo = None
        else:
            self._GstVideo = GstVideo
        pipe_str = (
            f"pipewiresrc path={self.pw_node_id} do-timestamp=true keepalive-time=1000 ! "
            "videoconvert ! video/x-raw,format=BGRx ! appsink name=sink drop=true max-buffers=1 sync=false"
        )
        self.pipe = Gst.parse_launch(pipe_str)
        self.sink = self.pipe.get_by_name("sink")
        self.pipe.set_state(Gst.State.PLAYING)

    def clip_set_enabled(self, enabled: bool) -> dict[str, Any]:
        if self._clip_bridge is None:
            return {"type": "status", "enabled": False, "mode": "wl_copy"}
        return self._clip_bridge.set_enabled(enabled)

    def clip_is_enabled(self) -> bool:
        return bool(self._clip_bridge and self._clip_bridge.is_enabled())

    def clip_set(self, kind: str, *, text: str = "", data_b64: str = "", sha256: str = "") -> dict[str, Any]:
        if self._clip_bridge is None:
            return {"ok": False, "error": "clipboard_bridge_unavailable"}
        return self._clip_bridge.set_clipboard(kind, text=text, data_b64=data_b64, sha256=sha256)

    def pull_frame(self, timeout_ms: int = 40) -> tuple[int, int, bytes] | None:
        return self._pull(timeout_ms, None)

    def pull_update(self, timeout_ms: int, previous: tuple[int, int, Any]):
        """Allow compact owned edits only when the stream has an exact desktop."""
        return self._pull(timeout_ms, previous)

    def _pull(self, timeout_ms: int, previous):
        if getattr(self, "_native", None) is not None:
            try:
                if previous is None:
                    sample = self._native.pull(timeout_ms)
                else:
                    sample = self._native.pull(timeout_ms, previous=previous)
                if sample is not None:
                    self.mon_w, self.mon_h = sample[:2]
                    self._native_deadline = 0.0
                    return sample
                if not self._native_deadline or time.monotonic() < self._native_deadline:
                    return None
            except OSError:
                pass
            self._native.close()
            self._native = None
            self._open_gstreamer()
        Gst = self._Gst
        sample = self.sink.emit("try-pull-sample", int(timeout_ms) * Gst.MSECOND)
        if not sample:
            return None
        caps = sample.get_caps().get_structure(0)
        w = int(caps.get_int("width")[1])
        h = int(caps.get_int("height")[1])
        if w <= 0 or h <= 0:
            return None
        buf = sample.get_buffer()
        if buf is None:
            return None
        video = self._GstVideo
        meta = video.buffer_get_video_meta(buf) if video is not None else None
        row = w * 4
        offset, pitch = 0, row
        if meta is not None:
            if (meta.n_planes != 1 or meta.format != video.VideoFormat.BGRX
                    or meta.width != w or meta.height != h):
                return None
            offset, pitch = meta.offset[0], meta.stride[0]
        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok:
            return None
        try:
            data = mapinfo.data
            # A prefix or a trailer is indistinguishable from row padding by size alone.
            if meta is None and len(data) != row * h:
                return None
            last = offset + (h - 1) * pitch
            if abs(pitch) < row or min(offset, last) < 0 or max(offset, last) + row > len(data):
                return None
            if offset == 0 and pitch == row and len(data) == row * h:
                raw = bytes(data)
            else:
                # Copy in display order while the mapping is valid, including bottom-up buffers.
                with memoryview(data) as rows:
                    raw = b"".join(rows[i:i + row] for i in range(offset, last + pitch, pitch))
        finally:
            buf.unmap(mapinfo)
        self.mon_w, self.mon_h = w, h
        return w, h, raw

    def _call_rd(self, method: str, variant: Any) -> None:
        if not self.rd_path:
            return
        with self._bus_lock:
            try:
                self.bus.call_sync(
                    "org.gnome.Mutter.RemoteDesktop",
                    self.rd_path,
                    "org.gnome.Mutter.RemoteDesktop.Session",
                    method,
                    variant,
                    None,
                    self._Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                )
            except Exception:
                self._rd_errors += 1

    def _pointer_prefix(self, method: str, variant: Any) -> None:
        """Submit a position or press directly before an ordered synchronous action.

        Do not spend a compositor cycle waiting for each of three D-Bus
        replies to a tap. All three calls share the same connection. The
        final release (or individual drag edge) still uses call_sync. Limit
        outstanding callbacks even if the GLib loop is late or stopping.
        """
        slots = getattr(self, "_pointer_slots", None)
        if slots is None or not self.rd_path or not slots.acquire(blocking=False):
            self._call_rd(method, variant)
            return

        def complete(connection, result, *_):
            try:
                connection.call_finish(result)
            except Exception:
                # A failed call may have reached Mutter. Never replay a press.
                self._rd_errors += 1
                self._positioned = False
            finally:
                slots.release()

        try:
            with self._bus_lock:
                self.bus.call(
                    "org.gnome.Mutter.RemoteDesktop", self.rd_path,
                    "org.gnome.Mutter.RemoteDesktop.Session", method, variant,
                    None, self._Gio.DBusCallFlags.NONE, 1500, None, complete, None,
                )
        except (AttributeError, TypeError):
            # A missing or incompatible PyGObject method did not submit.
            slots.release()
            self._pointer_slots = None
            self._call_rd(method, variant)
        except Exception:
            slots.release()
            self._rd_errors += 1
            self._positioned = False

    def move(self, x: float, y: float, *, followed: bool = False) -> None:
        cx = max(0.0, min(float(max(1, self.mon_w - 1)), float(x) - float(self.mon_left)))
        cy = max(0.0, min(float(max(1, self.mon_h - 1)), float(y) - float(self.mon_top)))
        self.cur_x, self.cur_y = int(round(cx + self.mon_left)), int(round(cy + self.mon_top))
        coords = self._GLib.Variant("(sdd)", (self.stream_path, cx, cy))
        errors = self._rd_errors
        if followed and self._positioned:
            self._pointer_prefix("NotifyPointerMotionAbsolute", coords)
            return
        self._call_rd("NotifyPointerMotionAbsolute", coords)
        if not self._positioned and self._use_native:
            # Mutter creates its Notify* pointer lazily. On a new headless
            # seat the first absolute motion can be consumed by the initial
            # warp. Only reassert the actual target, never a button or axis.
            self._call_rd("NotifyPointerMotionAbsolute", coords)
        self._positioned = errors == self._rd_errors

    def button(self, btn_idx: int, down: bool, x: float | None = None, y: float | None = None) -> None:
        if x is not None and y is not None:
            self.move(x, y, followed=True)
        code = _BTN_EVDEV[btn_idx] if 0 <= btn_idx < 3 else 272
        self._call_rd("NotifyPointerButton", self._GLib.Variant("(ib)", (code, bool(down))))

    def click(self, btn_idx: int, double: bool, x: float | None = None, y: float | None = None) -> None:
        if x is not None and y is not None:
            self.move(x, y, followed=True)
        code = _BTN_EVDEV[btn_idx] if 0 <= btn_idx < 3 else 272
        count = 2 if double else 1
        for i in range(count):
            self._pointer_prefix("NotifyPointerButton", self._GLib.Variant("(ib)", (code, True)))
            # Retain the older press interval outside the native path.
            if not self._use_native:
                time.sleep(0.012)
            self._call_rd("NotifyPointerButton", self._GLib.Variant("(ib)", (code, False)))
            if i + 1 < count:
                time.sleep(0.045)

    def scroll(self, dx: int, dy: int, x: int | None = None, y: int | None = None) -> None:
        if x is not None and y is not None and x != -32768 and y != -32768:
            tx = int(round(x))
            ty = int(round(y))
            if not self._positioned or tx != self.cur_x or ty != self.cur_y:
                self.move(tx, ty, followed=bool(dx or dy))
        # Windows wheel +120 = up; Wayland axis negative = up, positive = down.
        # Exact multiples of 120 (>=120) come from discrete physical mouse wheel / step buttons -> NotifyPointerAxisDiscrete.
        # Non-multiples of 120 (smooth touch/iPhone flick/trackpad/wheel-drag) -> continuous 60 FPS pixel NotifyPointerAxis!
        smooth_dx = 0.0
        smooth_dy = 0.0
        if dy != 0:
            if abs(dy) >= 120 and (abs(dy) % 120 == 0):
                steps = -1 if dy > 0 else 1
                reps = max(1, min(6, abs(dy) // 120))
                for _ in range(reps):
                    self._call_rd("NotifyPointerAxisDiscrete", self._GLib.Variant("(ui)", (0, steps)))
            else:
                smooth_dy = max(-180.0, min(180.0, -float(dy) * 0.65))
        if dx != 0:
            if abs(dx) >= 120 and (abs(dx) % 120 == 0):
                hsteps = 1 if dx > 0 else -1
                reps = max(1, min(4, abs(dx) // 120))
                for _ in range(reps):
                    self._call_rd("NotifyPointerAxisDiscrete", self._GLib.Variant("(ui)", (1, hsteps)))
            else:
                smooth_dx = max(-180.0, min(180.0, float(dx) * 0.65))
        if abs(smooth_dx) >= 0.35 or abs(smooth_dy) >= 0.35:
            self._call_rd("NotifyPointerAxis", self._GLib.Variant("(ddu)", (smooth_dx, smooth_dy, 0)))

    def scroll_pixels(self, dx16: int, dy16: int, x: int, y: int, surface: bool) -> None:
        """Send continuous deltas. Never reinterpret an exact 120 as a wheel step.

        On Wayland, surface-aware widgets consume the pixel distances directly.
        Some widgets instead interpret ten axis units as one page-dependent
        wheel step. Estimate their page size with the visible monitor, without
        reading window titles, widget contents or the user's accessibility tree.
        """
        if not (dx16 or dy16) or max(abs(dx16), abs(dy16)) > 180 * 16:
            return
        if (x == -32768) != (y == -32768):
            return
        if x != -32768:
            if not (self.mon_left <= x < self.mon_left + self.mon_w
                    and self.mon_top <= y < self.mon_top + self.mon_h):
                return
            if not self._positioned or x != self.cur_x or y != self.cur_y:
                self.move(x, y, followed=True)

        def axis(delta: int, extent: int) -> float:
            if not delta:
                return 0.0
            value = delta / 16
            if not surface:
                value *= 10 / max(10, extent ** (2 / 3))
            return value

        axes = axis(dx16, self.mon_w), axis(-dy16, self.mon_h), 0
        self._call_rd("NotifyPointerAxis", self._GLib.Variant("(ddu)", axes))

    def _paste_utf8_text(self, text: str) -> bool:
        """Inject exact UTF-8 (Vietnamese/Unicode) via native 3ms Mutter RemoteDesktop Clipboard + Ctrl+V.

        Zero wl-copy focus-stealing popup windows, zero race conditions, zero doubled characters!
        """
        if not text:
            return True
        data = text.encode("utf-8")
        combo_pref = str(os.environ.get("CHIMERA_LINUX_PASTE_COMBO") or "ctrl+v").strip().lower()
        if combo_pref == "shift+insert":
            paste_syms = (0xFFE1, 0xFF63)  # Shift_L + Insert
        else:
            paste_syms = (0xFFE3, 0x0076)  # Control_L + v (CLIPBOARD in Electron/Antigravity, Chrome, Firefox, GTK, Qt)

        bridge = self._clip_bridge
        if bridge is not None and bridge.available and self.rd_path:
            try:
                if bridge.offer_for_paste(data):
                    for s in paste_syms:
                        self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (s, True)))
                    for s in reversed(paste_syms):
                        self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (s, False)))
                    t_sent = time.monotonic()
                    # Wait for target app to finish reading SelectionTransfer, plus Electron DOM commit cushion.
                    # Never flip selection back to synced clipboard immediately (races async Electron paste!).
                    if bridge.consumed_ev.wait(timeout=0.14):
                        time.sleep(0.018)
                    elapsed = time.monotonic() - t_sent
                    if elapsed < 0.032:
                        time.sleep(0.032 - elapsed)
                    bridge.schedule_restore_sync_offer(0.75)
                    return True
            except Exception:
                try:
                    bridge.schedule_restore_sync_offer(0.75)
                except Exception:
                    pass

        # Fallback for older compositors without Mutter EnableClipboard: blocking wl-copy (exits ONLY once claimed!)
        import shutil
        import subprocess

        wl_copy = shutil.which("wl-copy")
        xclip = None if wl_copy else shutil.which("xclip")
        if not wl_copy and not xclip:
            return False
        try:
            if wl_copy:
                p = subprocess.run(
                    [wl_copy, "--paste-once", "--type", "text/plain;charset=utf-8"],
                    input=data,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                    check=False,
                )
                if p.returncode != 0:
                    return False
            else:
                assert xclip is not None
                subprocess.run(
                    [xclip, "-i", "-selection", "clipboard"],
                    input=data,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.0,
                    check=False,
                )
        except Exception:
            return False

        time.sleep(0.015)
        for s in paste_syms:
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (s, True)))
        for s in reversed(paste_syms):
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (s, False)))
        time.sleep(0.025)
        return True

    def type_text(self, text: str, press_enter: bool = False, backspaces: int = 0) -> None:
        bs_n = max(0, min(64, int(backspaces or 0)))
        for _ in range(bs_n):
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF08, True)))
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF08, False)))
        norm = str(text or "").replace("\r\n", "\n").replace("\r", "\n")[:1000]
        composing_ime = _is_composing_ime_active() if norm else False
        did_paste = False
        if norm:
            segments = re.split(r"([\n\t])", norm)
            if bs_n > 0 and any(_segment_needs_clipboard_paste(s, composing_ime=composing_ime) for s in segments if s not in ("\n", "\t")):
                # Let target app commit preceding backspaces before clipboard paste arrives
                time.sleep(0.016)
            for seg in segments:
                if not seg:
                    continue
                if seg == "\n":
                    self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF0D, True)))
                    self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF0D, False)))
                    continue
                if seg == "\t":
                    self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF09, True)))
                    self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF09, False)))
                    continue
                if _segment_needs_clipboard_paste(seg, composing_ime=composing_ime):
                    if self._paste_utf8_text(seg):
                        did_paste = True
                        continue
                for ch in seg:
                    ks = _char_to_keysym(ch)
                    self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (ks, True)))
                    self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (ks, False)))
        if press_enter:
            if did_paste:
                time.sleep(0.012)
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF0D, True)))
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF0D, False)))

    def hotkey(self, keys: list[str]) -> None:
        syms: list[int] = []
        for k in keys[:4]:
            kl = str(k or "").strip().lower()
            if kl in _X11_KEYSYM:
                syms.append(_X11_KEYSYM[kl])
            elif len(kl) == 1:
                syms.append(_char_to_keysym(kl))
        if not syms:
            return
        for s in syms:
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (s, True)))
        for s in reversed(syms):
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (s, False)))

    def close(self) -> None:
        if self._clip_bridge is not None:
            try:
                self._clip_bridge.close()
            except Exception:
                pass
            self._clip_bridge = None
        if getattr(self, "_keyboard_seat", None) is not None:
            self._keyboard_seat.close()
            self._keyboard_seat = None
        if self._glib_loop is not None:
            try:
                self._glib_loop.quit()
            except Exception:
                pass
            self._glib_loop = None
        if self._glib_thr is not None:
            try:
                self._glib_thr.join(timeout=0.5)
            except Exception:
                pass
            self._glib_thr = None
        if getattr(self, "_native", None) is not None:
            self._native.close()
            self._native = None
        if self.pipe is not None:
            try:
                self.pipe.set_state(self._Gst.State.NULL)
            except Exception:
                pass
            self.pipe = None
        if self.rd_path:
            try:
                self.bus.call_sync(
                    "org.gnome.Mutter.RemoteDesktop",
                    self.rd_path,
                    "org.gnome.Mutter.RemoteDesktop.Session",
                    "Stop",
                    None, None, self._Gio.DBusCallFlags.NONE, 1500, None,
                )
            except Exception:
                pass
            self.rd_path = None


_MAX_ROI_W = 2560
_MAX_ROI_H = 1600
_MAX_ROI_PNG_BYTES = 1400 * 1024


class _InputDispatcher:
    """Coalesce high-rate 0x01 pointer moves (latest-wins) so Mutter D-Bus never stalls clicks/scrolls."""

    def __init__(self, on_move: Callable[[int, int], None], stop_event: threading.Event) -> None:
        self._on_move = on_move
        self._stop = stop_event
        self._cond = threading.Condition()
        self._pending_move: tuple[int, int] | None = None
        self._actions: deque[tuple[Callable[[], None], tuple[int, int] | None]] = deque()
        self._closed = False
        self._thr = threading.Thread(target=self._run, name="chimera-linux-input", daemon=True)
        self._thr.start()

    def submit_move(self, x: int, y: int) -> None:
        with self._cond:
            if self._closed:
                return
            self._pending_move = (int(x), int(y))
            self._cond.notify()

    def submit_action(
        self,
        fn: Callable[[], None],
        *,
        clear_pending_move: bool = False,
        flush_move_before: bool = False,
    ) -> None:
        with self._cond:
            if self._closed:
                return
            mv_before: tuple[int, int] | None = None
            if flush_move_before and self._pending_move is not None:
                mv_before = self._pending_move
                self._pending_move = None
            elif clear_pending_move:
                self._pending_move = None
            self._actions.append((fn, mv_before))
            self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _run(self) -> None:
        while not self._stop.is_set():
            action: Callable[[], None] | None = None
            move_before: tuple[int, int] | None = None
            solo_move: tuple[int, int] | None = None
            with self._cond:
                while not self._closed and not self._stop.is_set() and not self._actions and self._pending_move is None:
                    self._cond.wait(timeout=0.25)
                if self._closed or self._stop.is_set():
                    break
                if self._actions:
                    action, move_before = self._actions.popleft()
                elif self._pending_move is not None:
                    solo_move = self._pending_move
                    self._pending_move = None
            if move_before is not None:
                try:
                    self._on_move(move_before[0], move_before[1])
                except Exception:
                    pass
            if action is not None:
                try:
                    action()
                except Exception:
                    pass
            elif solo_move is not None:
                try:
                    self._on_move(solo_move[0], solo_move[1])
                except Exception:
                    pass


def _encode_roi_packet(
    lfw: int,
    lfh: int,
    lraw: Any,
    *,
    mon_left: int,
    mon_top: int,
    rx: int,
    ry: int,
    rw: int,
    rh: int,
    force_f: int,
    prev_hash: int,
) -> tuple[bytes | None, int]:
    from .remote_damage import packed_crop, zoom_png
    from .remote_tiles import MAX_PACKET

    cx = max(0, min(max(0, lfw - 32), int(rx) - int(mon_left)))
    cy = max(0, min(max(0, lfh - 32), int(ry) - int(mon_top)))
    cw = min(_MAX_ROI_W, lfw - cx, max(32, int(rw)))
    ch = min(_MAX_ROI_H, lfh - cy, max(32, int(rh)))
    rect = cx, cy, cw, ch
    geometry = struct.pack(">hhHH", int(mon_left) + cx, int(mon_top) + cy, cw, ch)
    payload, hv = zoom_png(
        lraw, lfw * 4, rect, geometry, None if force_f else prev_hash,
        max_bytes=min(_MAX_ROI_PNG_BYTES, MAX_PACKET - 10),
    )
    if payload is None:
        return None, hv
    if payload:
        return b"\x49" + geometry + b"\x02" + payload, hv

    # Very detailed photo regions may overflow even a 4:4:4 JPEG at Q96.
    # Keep the original geometry and never let one zoom sever the video pipe.
    del payload
    from PIL import Image  # type: ignore

    im = Image.frombytes("RGB", (cw, ch), packed_crop(lraw, lfw * 4, rect), "raw", "BGRX")
    for quality in (96, 88, 78, 65):
        with io.BytesIO() as buffer:
            im.save(buffer, format="JPEG", quality=quality, subsampling=0)
            if buffer.tell() <= MAX_PACKET - 10:
                return b"\x49" + geometry + b"\x01" + buffer.getvalue(), hv
    return None, prev_hash


def _build_h264_ffmpeg_cmd(
    ff: str,
    fw: int,
    fh: int,
    out_w: int,
    out_h: int,
    bitrate_k: int,
    fps_i: int,
    *,
    chroma444: bool = False,
) -> list[str]:
    threads = max(2, min(4, int(os.cpu_count() or 2)))
    need_scale = (out_w != fw or out_h != fh)
    if chroma444:
        # BT.709 full range. rawvideo's first sample must survive demuxer probing.
        # With +nobuffer that sample can be discarded instead of being encoded.
        scale_part = f"scale={out_w}:{out_h}:flags=lanczos:out_color_matrix=bt709:out_range=pc" if need_scale else "scale=out_color_matrix=bt709:out_range=pc"
        vf_s = f"{scale_part},format=yuv444p"
        color_args = [
            "-color_range", "pc", "-colorspace", "bt709",
            "-color_primaries", "bt709", "-color_trc", "bt709",
        ]
        x264_base = (
            "repeat-headers=1:slices=4:sliced-threads=1:"
            "rc-lookahead=0:sync-lookahead=0:bframes=0:"
            "scenecut=0:deblock=-1,-1:"
            "fullrange=on:colormatrix=bt709:colorprim=bt709:transfer=bt709"
        )
        if bitrate_k >= 5000:
            # VBV bounds the encoder's rate over a window, not individual keyframe sizes.
            crf_444 = 14 if bitrate_k >= 8000 else 16
            vbv_max = min(bitrate_k, max(4500, int(bitrate_k * 0.75)), 9000)
            vbv_buf = max(900, min(2400, vbv_max // 4))
            rc_args = [
                "-crf", str(crf_444),
                "-x264-params", f"{x264_base}:vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}",
            ]
        else:
            vbv_max = bitrate_k
            vbv_buf = max(280, vbv_max // 5)
            rc_args = [
                "-crf", "17" if bitrate_k >= 3000 else "21",
                "-x264-params", f"{x264_base}:vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}:vbv-init=0.55",
            ]
        return [
            ff, "-hide_banner", "-loglevel", "error",
            "-fflags", "+flush_packets", "-flags", "low_delay",
            "-f", "rawvideo", "-pix_fmt", "bgr0", "-s", f"{fw}x{fh}", "-r", str(fps_i),
            "-i", "pipe:0",
            "-vf", vf_s, "-fps_mode", "passthrough",
            *color_args,
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            # x264 signals a level compatible with the actual frame size
            # and frame rate, including UHD and portrait monitors.
            "-profile:v", "high444",
            "-threads", str(threads), "-bf", "0", "-g", str(max(90, fps_i * 2)),
            *rc_args,
            "-flush_packets", "1", "-max_delay", "0", "-max_interleave_delta", "0",
            "-muxdelay", "0", "-muxpreload", "0",
            "-f", "flv", "-flvflags", "no_duration_filesize", "pipe:1",
        ]

    # Compatibility path: limited-range BT.709 and a bounded VBV for constrained links.
    scale_part = f"scale={out_w}:{out_h}:flags=lanczos:out_color_matrix=bt709:out_range=tv" if need_scale else "scale=out_color_matrix=bt709:out_range=tv"
    vf_s = f"{scale_part},format=yuv420p"
    vbv_max = bitrate_k
    vbv_buf = max(350, bitrate_k // 3)
    crf_val = 18 if bitrate_k >= 6000 else (20 if bitrate_k >= 3000 else 23)
    return [
        ff, "-hide_banner", "-loglevel", "error",
        "-fflags", "+flush_packets", "-flags", "low_delay",
        "-f", "rawvideo", "-pix_fmt", "bgr0", "-s", f"{fw}x{fh}", "-r", str(fps_i),
        "-i", "pipe:0",
        "-vf", vf_s, "-fps_mode", "passthrough",
        "-color_range", "tv", "-colorspace", "bt709",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libx264", "-preset", "superfast", "-tune", "zerolatency",
        "-profile:v", "high",
        "-threads", str(threads), "-bf", "0", "-g", str(max(60, fps_i * 2)), "-crf", str(crf_val),
        "-x264-params", (
            f"repeat-headers=1:slices=4:sliced-threads=1:"
            f"rc-lookahead=0:sync-lookahead=0:bframes=0:"
            f"scenecut=0:aq-mode=1:deblock=-1,-1:"
            f"colormatrix=bt709:colorprim=bt709:transfer=bt709:"
            f"vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}"
        ),
        "-flush_packets", "1", "-max_delay", "0", "-max_interleave_delta", "0",
        "-muxdelay", "0", "-muxpreload", "0",
        "-f", "flv", "-flvflags", "no_duration_filesize", "pipe:1",
    ]


def run_stream_mode(args: argparse.Namespace) -> int:
    stop = threading.Event()
    out_lock = threading.Lock()
    out_buf = sys.stdout.buffer
    in_buf = sys.stdin.buffer

    def _emit_clip(ev: dict[str, Any]) -> None:
        if stop.is_set():
            return
        try:
            raw = b"\x17" + json.dumps(ev, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(raw) <= 6 * 1024 * 1024:
                _write_framed(out_buf, out_lock, raw)
        except Exception:
            pass

    code_mode = args.codec != "h264"
    switch_enabled = not code_mode and bool(getattr(args, "switch", 0))
    # A tile-only viewer (e.g. WebKit without VideoDecoder) may use the
    # native screen path. It never acquires permission to request H.264.
    surface = bool(args.codec == "tile" and getattr(args, "surface", 0)
                   and getattr(args, "copyrect", 0) and getattr(args, "lossless", 0))
    enhanced = switch_enabled or surface
    axis_enabled = bool(enhanced and getattr(args, "axis", 0) and not getattr(args, "chroma444", 0)
                        and os.getenv("CHIMERA_PIXEL_SCROLL") != "0")
    sess = _MutterSession(
        monitor_idx=args.monitor, draw_cursor=bool(args.cursor), on_clip=_emit_clip,
        native_capture=bool(getattr(args, "desktop", 0) or enhanced),
    )
    from .remote_video import CapturePacer, FrameWindow, update_video_config

    window = FrameWindow(adaptive=bool(getattr(args, "adaptive", 0)))
    pli_ev = threading.Event()
    latest_frame: list[Any] = [None]
    latest_roi_hash: list[int] = [0]
    cfg = {
        "quality": max(35, min(94, int(args.quality))),
        "max_width": max(480, min(3840, int(args.width))),
        "fps": max(5, min(60, int(args.fps))),
        "bitrate_kbps": max(800, min(24000, int(args.bitrate))),
        "chroma444": bool(getattr(args, "chroma444", 0)),
        "lossless": bool(getattr(args, "lossless", 0)),
        "adaptive": bool(getattr(args, "adaptive", 0)),
        "copyrect": bool(getattr(args, "copyrect", 0)),
        "desktop": bool(getattr(args, "desktop", 0)),
        "columns": bool(enhanced and getattr(args, "columns", 0)),
        "repeat_rows": bool(enhanced and getattr(args, "repeat_rows", 0)),
        "atlas": bool(enhanced and getattr(args, "repeat_rows", 0) and getattr(args, "atlas", 0)
                      and os.getenv("CHIMERA_REPAIR_ATLAS") != "0"),
        # A 4:2:0 mobile viewer can build its own exact desktop, but may
        # never accept a partial overlay on a lossy WebGL surface.
        "tiles420": bool(
            switch_enabled and getattr(args, "tiles420", 0)
            and getattr(args, "copyrect", 0) and getattr(args, "adaptive", 0)
            and not getattr(args, "chroma444", 0)
        ),
        "_video_epoch": 0,
        "force_full": True,
    }
    mode_change = threading.Event()
    input_disp = _InputDispatcher(sess.move, stop)

    roi_cond = threading.Condition()
    roi_pending: list[tuple[int, int, int, int, int] | None] = [None]

    def _roi_worker() -> None:
        while not stop.is_set():
            req: tuple[int, int, int, int, int] | None = None
            with roi_cond:
                while not stop.is_set() and roi_pending[0] is None:
                    roi_cond.wait(timeout=0.25)
                if stop.is_set():
                    break
                req = roi_pending[0]
                roi_pending[0] = None
            if req is None:
                continue
            # Keep request-local image references off the waiting thread's
            # stack. Holding the last zoom here pins an old screen indefinitely.
            try:
                _send_roi(req, latest_frame[0])
            except Exception:
                pass

    def _send_roi(request, image) -> None:
        if image is None:
            return
        width, height, raw = image
        rx, ry, rw, rh, force = request
        pkt, hv = _encode_roi_packet(
            width, height, raw, mon_left=sess.mon_left, mon_top=sess.mon_top,
            rx=rx, ry=ry, rw=rw, rh=rh, force_f=force, prev_hash=latest_roi_hash[0],
        )
        if pkt is not None and not stop.is_set() and _write_framed(out_buf, out_lock, pkt):
            latest_roi_hash[0] = hv

    roi_thr = threading.Thread(target=_roi_worker, name="chimera-linux-roi", daemon=True)
    roi_thr.start()

    def _on_sig(_s: int, _f: Any) -> None:
        stop.set()
        input_disp.close()
        with roi_cond:
            roi_cond.notify_all()

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    def _stdin_loop() -> None:
        try:
            while not stop.is_set():
                hdr = _read_exact_stream(in_buf, 4)
                if not hdr:
                    break
                plen = struct.unpack("!I", hdr)[0]
                if plen == 0 or plen > MAX_WORKER_PAYLOAD:
                    break
                data = _read_exact_stream(in_buf, plen)
                if not data:
                    break
                tag = data[0]
                if tag == 0x01 and len(data) >= 5:
                    _, x, y = struct.unpack_from(">Bhh", data, 0)
                    input_disp.submit_move(x, y)
                elif tag == 0x02 and len(data) >= 7:
                    _, bi, dn, x, y = struct.unpack_from(">BBBhh", data, 0)
                    input_disp.submit_action(
                        lambda _bi=bi, _dn=bool(dn), _x=x, _y=y: sess.button(_bi, _dn, _x, _y),
                        clear_pending_move=True,
                    )
                elif tag == 0x03 and len(data) >= 7:
                    _, bi, dbl, x, y = struct.unpack_from(">BBBhh", data, 0)
                    input_disp.submit_action(
                        lambda _bi=bi, _dbl=bool(dbl), _x=x, _y=y: sess.click(_bi, _dbl, _x, _y),
                        clear_pending_move=True,
                    )
                elif tag == 0x04 and len(data) >= 9:
                    _, dx, dy, x, y = struct.unpack_from(">Bhhhh", data, 0)
                    has_pt = (x != -32768 and y != -32768)
                    input_disp.submit_action(
                        lambda _dx=dx, _dy=dy, _x=x, _y=y: sess.scroll(_dx, _dy, _x, _y),
                        clear_pending_move=has_pt,
                        flush_move_before=not has_pt,
                    )
                elif tag == 0x05 and axis_enabled and len(data) == 10:
                    # Version 1: device units (0) or surface pixels (1),
                    # signed motion in sixteenths of a pixel and a hit point.
                    _, unit, dx, dy, x, y = struct.unpack(">BBhhhh", data)
                    if (unit not in (0, 1) or not (dx or dy) or max(abs(dx), abs(dy)) > 2880
                            or (x == -32768) != (y == -32768)):
                        continue
                    input_disp.submit_action(
                        lambda vx=dx, vy=dy, px=x, py=y, unit=unit: sess.scroll_pixels(
                            vx, vy, px, py, bool(unit),
                        ),
                        clear_pending_move=x != -32768,
                        flush_move_before=x == -32768,
                    )
                elif tag == 0x14 and len(data) >= 3:
                    _, ack_seq = struct.unpack_from(">BH", data, 0)
                    window.acknowledge(ack_seq)
                elif tag == 0x15:
                    cfg["force_full"] = True
                    pli_ev.set()
                elif tag == 0x12 and len(data) >= 9:
                    _write_framed(out_buf, out_lock, b"\x13" + data[1:9])
                elif tag == 0x16 and len(data) >= 10:
                    _, rx, ry, rw, rh, force_f = struct.unpack_from(">BhhHHB", data, 0)
                    with roi_cond:
                        roi_pending[0] = (rx, ry, rw, rh, force_f)
                        roi_cond.notify()
                elif tag == 0x10 and len(data) > 1:
                    try:
                        obj = json.loads(data[1:].decode("utf-8"))
                    except Exception:
                        continue
                    op = str(obj.get("op") or obj.get("ui_op") or "").lower()
                    if op == "type_text":
                        txt_s = str(obj.get("text") or "")
                        pe = bool(obj.get("press_enter", False))
                        bs_i = int(obj.get("backspaces") or 0)
                        input_disp.submit_action(
                            lambda _t=txt_s, _pe=pe, _bs=bs_i: sess.type_text(_t, press_enter=_pe, backspaces=_bs),
                            flush_move_before=False,
                        )
                    elif op == "hotkey":
                        ks = list(obj.get("keys") or [])
                        input_disp.submit_action(lambda _ks=ks: sess.hotkey(_ks), flush_move_before=False)
                    elif op == "click":
                        btn_s = str(obj.get("button") or ("right" if obj.get("right") else "left")).lower()
                        bi = 2 if btn_s == "right" else (1 if btn_s == "middle" else 0)
                        use_cur = bool(obj.get("use_current", False))
                        dbl_b = bool(obj.get("double", False))
                        ox = None if use_cur else obj.get("x")
                        oy = None if use_cur else obj.get("y")
                        input_disp.submit_action(
                            lambda _bi=bi, _dbl=dbl_b, _ox=ox, _oy=oy: sess.click(_bi, _dbl, _ox, _oy),
                            clear_pending_move=(not use_cur and ox is not None and oy is not None),
                            flush_move_before=use_cur,
                        )
                    elif op == "scroll":
                        hdel = int(obj.get("hdelta") or 0)
                        vdel = int(obj.get("delta") or -120)
                        input_disp.submit_action(
                            lambda _hd=hdel, _vd=vdel: sess.scroll(_hd, _vd, None, None),
                            flush_move_before=True,
                        )
                elif tag == 0x18:
                    # At most one mode change may wait for a drain. Repeated
                    # requests for the current mode have no effect.
                    if (switch_enabled and len(data) == 2 and data[1] in (0, 1)
                            and bool(data[1]) != code_mode and not mode_change.is_set()):
                        mode_change.set()
                elif tag == 0x11 and len(data) > 1:
                    try:
                        obj = json.loads(data[1:].decode("utf-8"))
                        # Only 0x15 reports a missing prediction chain. A
                        # profile change must not blacklist a working codec.
                        update_video_config(cfg, obj)
                    except Exception:
                        pass
                elif tag == 0x17 and len(data) > 1:
                    try:
                        obj = json.loads(data[1:].decode("utf-8"))
                        if not isinstance(obj, dict):
                            continue
                        mtype = str(obj.get("type") or "").strip().lower()
                        if mtype == "enable":
                            en_b = bool(obj.get("enabled", False))
                            input_disp.submit_action(lambda _e=en_b: _emit_clip(sess.clip_set_enabled(_e)))
                        elif mtype == "set":
                            req_id = obj.get("id")
                            kind_s = str(obj.get("kind") or "text").strip().lower()
                            txt_c = str(obj.get("text") or "")
                            b64_c = str(obj.get("data_b64") or "")
                            sha_c = str(obj.get("sha256") or "")

                            def _do_clip_set(
                                _rid: Any = req_id,
                                _kind: str = kind_s,
                                _txt: str = txt_c,
                                _b64: str = b64_c,
                                _sha: str = sha_c,
                            ) -> None:
                                if not sess.clip_is_enabled():
                                    _emit_clip({"type": "ack", "id": _rid, "ok": False, "error": "clip_sync_disabled"})
                                    return
                                res = sess.clip_set(_kind, text=_txt, data_b64=_b64, sha256=_sha)
                                ack: dict[str, Any] = {
                                    "type": "ack",
                                    "id": _rid,
                                    "ok": bool(res.get("ok")),
                                    "sha256": str(res.get("sha256") or ""),
                                    "mode": str(res.get("mode") or ""),
                                }
                                if not res.get("ok"):
                                    ack["error"] = str(res.get("error") or "clipboard_set_failed")
                                _emit_clip(ack)

                            input_disp.submit_action(_do_clip_set)
                    except Exception:
                        pass
        finally:
            stop.set()
            input_disp.close()
            with roi_cond:
                roi_cond.notify_all()

    reader = threading.Thread(target=_stdin_loop, daemon=True)
    reader.start()

    from .remote_tiles import FULL, PNG, SHARP, tile_batches
    from .remote_scroll import COPY, MotionHistory, scroll_tiles

    def emit(payload: bytes) -> bool:
        return _write_framed(out_buf, out_lock, payload)

    seq = 0

    def send_parts(w: int, h: int, bits: int, tiles: list) -> bool:
        nonlocal seq
        if not window.wait(stop):
            return False
        seq = (seq + 1) & 0xFFFF
        pkt = _encode_tile_packet(
            seq=seq, flags=bits, full_w=w, full_h=h,
            mon_left=sess.mon_left, mon_top=sess.mon_top, mon_w=sess.mon_w, mon_h=sess.mon_h,
            cur_x=sess.cur_x, cur_y=sess.cur_y, mon_count=sess.mon_count, tiles=tiles,
        )
        window.sent(seq, sample=False)
        return emit(pkt)

    def send_tiles(img: Any, rects: list[tuple[int, int, int, int]], flags: int, q: int, sub: int) -> bool:
        for bits, tiles in tile_batches(img, rects, flags=flags, quality=q, subsampling=sub):
            if not send_parts(img.width, img.height, bits, tiles):
                return False
        return True

    def stream_tiles() -> None:
        from .remote_damage import FrameBand, desktop_png, sparse_tiles

        enhanced_tiles = surface or switch_enabled
        columns = enhanced_tiles and cfg["columns"]
        pull_update = getattr(sess, "pull_update", None) if enhanced_tiles else None
        prev_raw: bytes | FrameBand | None = None
        prev_size = (0, 0)
        refine_due = 0.0
        # Keep only the last packed image until a lossy preview needs
        # repair. Native previews and their idle PNG need no Pillow surface.
        motion = MotionHistory()
        next_scene = float("-inf")
        pacer = CapturePacer()
        while window.wait(stop):
            if switch_enabled and mode_change.is_set():
                return
            # Like video, sample only after pacing. Both backends expose
            # the newest available image and discard earlier unconsumed ones.
            reuse = latest_frame[0] is not None and (prev_raw is None or cfg.get("force_full"))
            if not reuse:
                wait = pacer.delay(time.perf_counter(), cfg["fps"])
                wake = mode_change if switch_enabled else stop
                if wait > 0 and (wake.wait(wait) or stop.is_set()):
                    return
            # In negotiated Code mode every committed pixel is exact except
            # during a pending JPEG repair. Never compact against that base.
            if pull_update and not reuse and not refine_due and prev_raw is not None:
                got = pull_update(40, (*prev_size, prev_raw))
            else:
                got = sess.pull_frame(timeout_ms=0 if reuse else (16 if refine_due else 40))
            if got is not None:
                latest_frame[0] = got
            if latest_frame[0] is None:
                continue
            w, h, raw = latest_frame[0]
            if switch_enabled and mode_change.is_set():
                return
            force = bool(cfg.pop("force_full", False)) or prev_size != (w, h)
            now = time.perf_counter()
            lossless = bool(switch_enabled or cfg["lossless"] or cfg["quality"] >= 84)
            if not force and (got is None or raw == prev_raw):
                if refine_due and now >= refine_due:
                    flags = FULL | SHARP | (PNG if lossless else 0)
                    # Use the same encoder for a quiet repaint and a later
                    # key request, so the exact base is byte reproducible.
                    parts = desktop_png(raw, w, h, cfg["bitrate_kbps"], columns=columns) if lossless else None
                    if parts:
                        if not send_parts(w, h, flags, parts):
                            break
                    else:
                        from PIL import Image  # type: ignore

                        image = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
                        if not send_tiles(image, [(0, 0, w, h)], flags, max(86, cfg["quality"]), 0):
                            break
                        del image
                    refine_due = 0.0
                continue

            pacer.commit(now)
            if isinstance(raw, FrameBand):
                # Localize and encode only the changed rows after returning the
                # PipeWire buffer. Keep an immutable snapshot for zoom and PLI.
                if not force and not refine_due and prev_raw is not None:
                    changes = raw.patches(prev_raw, w)
                    if changes:
                        if not send_parts(w, h, PNG | SHARP, changes):
                            break
                        prev_raw = raw
                        continue
                raw = bytes(raw)
                latest_frame[0] = (w, h, raw)
            if isinstance(prev_raw, FrameBand):
                # A new geometry, scroll or uncompressible edit left the band.
                # All generic encoders and copy searches require packed bytes.
                prev_raw = None if force else bytes(prev_raw)
            if lossless:
                parts = None
                flags = SHARP | PNG
                if force or prev_raw is None:
                    motion = MotionHistory()
                    parts = desktop_png(raw, w, h, cfg["bitrate_kbps"], columns=columns)
                    flags |= FULL
                elif not refine_due:
                    # The CopyRect source must be exact. Try a bounded glyph
                    # edit before doing a scroll search or importing Pillow.
                    parts = sparse_tiles(raw, prev_raw, w, h)
                    if not parts and cfg["copyrect"]:
                        if enhanced_tiles:
                            from .linux_video_stream import motion_tiles

                            # A negotiated Code session has a verified PNG
                            # base and supports two disjoint copy commands.
                            budget = min(65536, max(4096, cfg["bitrate_kbps"] * 150 // cfg["fps"]))
                            parts = motion_tiles(
                                raw, prev_raw, w, h, desktop=True, history=motion, budget=budget,
                                repeat_rows=cfg["repeat_rows"], atlas=cfg["atlas"],
                            )
                        else:
                            parts = scroll_tiles(raw, prev_raw, w, h, w * 4)
                        flags |= COPY
                if parts:
                    if not send_parts(w, h, flags, parts):
                        break
                    prev_raw, prev_size = raw, (w, h)
                    refine_due = 0.0
                    continue
            if force or prev_raw is None:
                rects = [(0, 0, w, h)]
            else:
                rects = _diff_dirty_rects(raw, prev_raw, w, h, cols=8, rows=12)
            prev_raw = raw
            prev_size = (w, h)
            if not rects:
                continue
            dirty = sum(rw * rh for _, _, rw, rh in rects)
            heavy = not force and dirty >= 0.48 * w * h
            if heavy:
                # A tab switch can replace the entire screen yet cost less
                # than the JPEG preview alone. Probe once per burst in
                # negotiated Code mode. A pending repair keeps its deadline
                # and never supplies a base for a partial lossless change.
                if (enhanced_tiles and lossless and not refine_due and not window.level
                        and now >= next_scene and cfg["bitrate_kbps"] >= 4000):
                    next_scene = now + .6
                    exact_scene = desktop_png(
                        raw, w, h, cfg["bitrate_kbps"], scene=True, idle=True, columns=columns,
                    )
                    if exact_scene:
                        if not send_parts(w, h, FULL | SHARP | PNG, exact_scene):
                            break
                        motion = MotionHistory()
                        continue
                refine_due = now + 0.12
                if enhanced_tiles and lossless and rects == [(0, 0, w, h)]:
                    # Use the same 4:4:4 JPEG settings as the strip path.
                    # The next exact repaint always reads the newest raw
                    # pixels, including edits received during this deadline.
                    from .linux_pipewire import jpeg_preview

                    preview = jpeg_preview(raw, w, h, 86)
                    if preview is not None:
                        if not send_parts(w, h, 0, [(0, 0, w, h, preview)]):
                            break
                        del preview
                        continue
            elif force:
                refine_due = 0.0
            from PIL import Image  # type: ignore

            img = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
            flags = (FULL if force else 0) | (0 if heavy else SHARP)
            if lossless and not heavy:
                flags |= PNG
            q = (86 if lossless else min(cfg["quality"], 66)) if heavy else cfg["quality"]
            if not send_tiles(img, rects, flags, q, 0 if lossless or q >= 72 else 1):
                break
            del img

    def resolve_ffmpeg() -> str | None:
        from .h264_stream import find_ffmpeg_exe

        return find_ffmpeg_exe()

    try:
        # Advertise the ordered pixel scroll format only to a matching client.
        # Do not send a synthetic move, press or axis event during negotiation.
        if axis_enabled and not emit(bytes((0x57, 1, 1))):
            return 1
        # V1 mode records never use a frame credit. They follow the final
        # acknowledged packet of the previous mode and identify its sequence.
        # Only an explicitly negotiated video session can return from Code.
        while window.wait(stop, drain=True):
            if switch_enabled or surface:
                if not emit(struct.pack("!BBBH", 0x56, 1, int(code_mode), seq)):
                    break
            if code_mode:
                cfg["force_full"] = True
                pli_ev.clear()
                stream_tiles()
            else:
                from .linux_video_stream import stream_h264

                ff = resolve_ffmpeg if cfg["desktop"] or cfg["tiles420"] else resolve_ffmpeg()
                if ff:
                    seq = stream_h264(
                        sess, stop, window, cfg, pli_ev, latest_frame, emit, ff, _build_h264_ffmpeg_cmd,
                        start_seq=seq, switch_requested=mode_change if switch_enabled else None,
                    )

            if not window.wait(stop, drain=True):
                break
            if switch_enabled and mode_change.is_set():
                code_mode = not code_mode
                mode_change.clear()
                continue
            if code_mode:
                break
            # A failed codec still falls back permanently on this connection.
            # The viewer can then request a new connection to retry video.
            switch_enabled = False
            code_mode = True
    finally:
        stop.set()
        input_disp.close()
        with roi_cond:
            roi_cond.notify_all()
        sess.close()
    return 0


def run_oneshot_jpeg(args: argparse.Namespace) -> int:
    from PIL import Image  # type: ignore

    t0 = time.perf_counter()
    sess = _MutterSession(monitor_idx=args.monitor, draw_cursor=bool(args.cursor))
    try:
        got = None
        for _ in range(8):
            got = sess.pull_frame(timeout_ms=350)
            if got is not None:
                break
        if got is None:
            sys.stderr.write("no_frame_from_pipewire\n")
            return 2
        w, h, raw = got
        img = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
        out_w = min(w, max(320, int(args.width)))
        if out_w < w:
            out_h = max(1, int(round(h * (out_w / w))))
            img = img.resize((out_w, out_h), Image.Resampling.LANCZOS)
        else:
            out_w, out_h = w, h
        q = max(25, min(94, int(args.quality)))
        sub = 0 if q >= 74 else 1
        bio = io.BytesIO()
        img.save(bio, format="JPEG", quality=q, subsampling=sub)
        jpg = bio.getvalue()
        meta = {
            "monitor": int(args.monitor),
            "monitors": sess.mon_count,
            "rect": f"{sess.mon_left},{sess.mon_top},{w},{h}",
            "cursor": f"{sess.cur_x},{sess.cur_y}",
            "width": out_w,
            "height": out_h,
            "bytes": len(jpg),
            "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        meta_b = (json.dumps(meta) + "\n").encode("utf-8")
        sys.stdout.buffer.write(meta_b)
        sys.stdout.buffer.write(jpg)
        sys.stdout.buffer.flush()
        return 0
    finally:
        sess.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--oneshot-jpeg", action="store_true")
    ap.add_argument("--codec", type=str, default="h264")
    ap.add_argument("--bitrate", type=int, default=4500)
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--cursor", type=int, default=0)
    ap.add_argument("--chroma444", type=int, default=0)
    ap.add_argument("--lossless", type=int, default=0)
    ap.add_argument("--adaptive", type=int, default=0)
    ap.add_argument("--copyrect", type=int, default=0)
    ap.add_argument("--desktop", type=int, choices=(0, 1), default=0)
    ap.add_argument("--tiles420", type=int, choices=(0, 1), default=0)
    ap.add_argument("--columns", type=int, choices=(0, 1), default=0)
    ap.add_argument("--repeat-rows", type=int, choices=(0, 1), default=0)
    ap.add_argument("--atlas", type=int, choices=(0, 1), default=0)
    ap.add_argument("--axis", type=int, choices=(0, 1), default=0)
    ap.add_argument("--surface", type=int, choices=(0, 1), default=0)
    ap.add_argument("--switch", type=int, choices=(0, 1), default=0)
    args = ap.parse_args(argv)
    if args.oneshot_jpeg:
        return run_oneshot_jpeg(args)
    return run_stream_mode(args)


if __name__ == "__main__":
    raise SystemExit(main())
