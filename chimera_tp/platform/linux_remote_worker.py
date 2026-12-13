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
import io
import json
import os
import signal
import struct
import sys
import threading
import time
from typing import Any
import zlib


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
    # X11 Unicode keysym convention (works natively in Mutter Wayland for full Vietnamese UTF-8!)
    return 0x01000000 | code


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


def _encode_tile_packet(
    *,
    seq: int,
    flags: int,
    full_w: int,
    full_h: int,
    mon_left: int,
    mon_top: int,
    mon_w: int,
    mon_h: int,
    cur_x: int,
    cur_y: int,
    mon_count: int,
    tiles: list[tuple[int, int, int, int, bytes]],
) -> bytes:
    hdr = struct.pack(
        ">BBHHHhhHHhhBB",
        0x54,
        flags & 0xFF,
        seq & 0xFFFF,
        full_w & 0xFFFF,
        full_h & 0xFFFF,
        max(-32768, min(32767, mon_left)),
        max(-32768, min(32767, mon_top)),
        mon_w & 0xFFFF,
        mon_h & 0xFFFF,
        max(-32768, min(32767, cur_x)),
        max(-32768, min(32767, cur_y)),
        mon_count & 0xFF,
        len(tiles) & 0xFF,
    )
    parts = [hdr]
    for rx, ry, rw, rh, jpg in tiles:
        parts.append(struct.pack(">HHHHI", rx & 0xFFFF, ry & 0xFFFF, rw & 0xFFFF, rh & 0xFFFF, len(jpg)))
        parts.append(jpg)
    return b"".join(parts)


def _diff_bands(curr: bytes, prev: bytes, w: int, h: int, bands: int = 16) -> list[tuple[int, int, int, int]]:
    """Zero-numpy ~0.4ms dirty-band diff using CPython contiguous bytes memcmp."""
    row_bytes = w * 4
    bh = max(16, (h + bands - 1) // bands)
    dirty_ranges: list[list[int]] = []
    y = 0
    while y < h:
        y2 = min(h, y + bh)
        off1 = y * row_bytes
        off2 = y2 * row_bytes
        if curr[off1:off2] != prev[off1:off2]:
            if dirty_ranges and dirty_ranges[-1][1] >= y:
                dirty_ranges[-1][1] = y2
            else:
                dirty_ranges.append([y, y2])
        y = y2
    return [(0, r[0], w, r[1] - r[0]) for r in dirty_ranges]


class _MutterSession:
    def __init__(self, monitor_idx: int = 1, draw_cursor: bool = False) -> None:
        _ensure_session_env()
        import gi  # type: ignore

        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        gi.require_version("Gst", "1.0")
        from gi.repository import Gio, GLib, Gst  # type: ignore

        Gst.init(None)
        self._Gio = Gio
        self._GLib = GLib
        self._Gst = Gst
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
        self._open(monitor_idx=monitor_idx, draw_cursor=draw_cursor)

    def _open(self, *, monitor_idx: int, draw_cursor: bool) -> None:
        Gio, GLib, Gst = self._Gio, self._GLib, self._Gst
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

        pw_nodes: list[int] = []
        loop = GLib.MainLoop()

        def _on_pw(_conn: Any, _sender: Any, _path: Any, _iface: Any, _sig: Any, params: Any) -> None:
            pw_nodes.append(int(params.unpack()[0]))
            loop.quit()

        sub = self.bus.signal_subscribe(
            "org.gnome.Mutter.ScreenCast",
            "org.gnome.Mutter.ScreenCast.Stream",
            "PipeWireStreamAdded",
            self.stream_path,
            None,
            Gio.DBusSignalFlags.NONE,
            _on_pw,
        )
        GLib.timeout_add(3500, loop.quit)
        self.bus.call_sync(
            "org.gnome.Mutter.RemoteDesktop",
            self.rd_path,
            "org.gnome.Mutter.RemoteDesktop.Session",
            "Start",
            None, None, Gio.DBusCallFlags.NONE, 4000, None,
        )
        loop.run()
        self.bus.signal_unsubscribe(sub)
        if not pw_nodes:
            self.close()
            raise RuntimeError("pipewire_node_timeout")
        self.pw_node_id = pw_nodes[0]

        pipe_str = (
            f"pipewiresrc path={self.pw_node_id} do-timestamp=true keepalive-time=1000 ! "
            "videoconvert ! video/x-raw,format=BGRx ! appsink name=sink drop=true max-buffers=1 sync=false"
        )
        self.pipe = Gst.parse_launch(pipe_str)
        self.sink = self.pipe.get_by_name("sink")
        self.pipe.set_state(Gst.State.PLAYING)

    def pull_frame(self, timeout_ms: int = 40) -> tuple[int, int, bytes] | None:
        Gst = self._Gst
        sample = self.sink.emit("try-pull-sample", int(timeout_ms) * Gst.MSECOND)
        if not sample:
            return None
        caps = sample.get_caps().get_structure(0)
        w = int(caps.get_int("width")[1])
        h = int(caps.get_int("height")[1])
        buf = sample.get_buffer()
        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok:
            return None
        try:
            raw = bytes(mapinfo.data)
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
                pass

    def move(self, x: float, y: float) -> None:
        cx = max(0.0, min(float(max(1, self.mon_w - 1)), float(x) - float(self.mon_left)))
        cy = max(0.0, min(float(max(1, self.mon_h - 1)), float(y) - float(self.mon_top)))
        self.cur_x, self.cur_y = int(round(cx + self.mon_left)), int(round(cy + self.mon_top))
        self._call_rd("NotifyPointerMotionAbsolute", self._GLib.Variant("(sdd)", (self.stream_path, cx, cy)))

    def button(self, btn_idx: int, down: bool, x: float | None = None, y: float | None = None) -> None:
        if x is not None and y is not None:
            self.move(x, y)
        code = _BTN_EVDEV[btn_idx] if 0 <= btn_idx < 3 else 272
        self._call_rd("NotifyPointerButton", self._GLib.Variant("(ib)", (code, bool(down))))

    def click(self, btn_idx: int, double: bool, x: float | None = None, y: float | None = None) -> None:
        if x is not None and y is not None:
            self.move(x, y)
        code = _BTN_EVDEV[btn_idx] if 0 <= btn_idx < 3 else 272
        for _ in range(2 if double else 1):
            self._call_rd("NotifyPointerButton", self._GLib.Variant("(ib)", (code, True)))
            self._call_rd("NotifyPointerButton", self._GLib.Variant("(ib)", (code, False)))

    def scroll(self, dx: int, dy: int, x: int | None = None, y: int | None = None) -> None:
        if x is not None and y is not None and x != -32768 and y != -32768:
            self.move(x, y)
        # Windows wheel +120 = up; Wayland axis discrete -1 = up, +1 = down
        if dy != 0:
            steps = -1 if dy > 0 else 1
            reps = max(1, min(6, abs(dy) // 120 or 1))
            for _ in range(reps):
                self._call_rd("NotifyPointerAxisDiscrete", self._GLib.Variant("(ui)", (0, steps)))
        if dx != 0:
            hsteps = 1 if dx > 0 else -1
            reps = max(1, min(4, abs(dx) // 120 or 1))
            for _ in range(reps):
                self._call_rd("NotifyPointerAxisDiscrete", self._GLib.Variant("(ui)", (1, hsteps)))

    def type_text(self, text: str, press_enter: bool = False, backspaces: int = 0) -> None:
        for _ in range(max(0, min(64, int(backspaces or 0)))):
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF08, True)))
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (0xFF08, False)))
        for ch in str(text or "").replace("\r\n", "\n").replace("\r", "\n")[:1000]:
            ks = _char_to_keysym(ch)
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (ks, True)))
            self._call_rd("NotifyKeyboardKeysym", self._GLib.Variant("(ub)", (ks, False)))
        if press_enter:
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


def _write_framed(out_stream: Any, lock: threading.Lock, payload: bytes) -> bool:
    try:
        with lock:
            out_stream.write(struct.pack("!I", len(payload)))
            out_stream.write(payload)
            out_stream.flush()
        return True
    except OSError:
        return False


def _read_exact_stream(in_stream: Any, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        ch = in_stream.read(n - len(buf))
        if not ch:
            return None
        buf.extend(ch)
    return bytes(buf)


def run_stream_mode(args: argparse.Namespace) -> int:
    from PIL import Image  # type: ignore

    sess = _MutterSession(monitor_idx=args.monitor, draw_cursor=bool(args.cursor))
    stop = threading.Event()
    out_lock = threading.Lock()
    out_buf = sys.stdout.buffer
    in_buf = sys.stdin.buffer
    ack_state = {"ack_seq": 0}
    latest_frame: list[Any] = [None]
    latest_roi_hash: list[int] = [0]
    cfg = {
        "quality": max(35, min(94, int(args.quality))),
        "max_width": max(480, min(3840, int(args.width))),
        "force_full": True,
    }

    def _on_sig(_s: int, _f: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    def _stdin_loop() -> None:
        try:
            while not stop.is_set():
                hdr = _read_exact_stream(in_buf, 4)
                if not hdr:
                    break
                plen = struct.unpack("!I", hdr)[0]
                if plen == 0 or plen > 1024 * 1024:
                    break
                data = _read_exact_stream(in_buf, plen)
                if not data:
                    break
                tag = data[0]
                if tag == 0x01 and len(data) >= 5:
                    _, x, y = struct.unpack_from(">Bhh", data, 0)
                    sess.move(x, y)
                elif tag == 0x02 and len(data) >= 7:
                    _, bi, dn, x, y = struct.unpack_from(">BBBhh", data, 0)
                    sess.button(bi, bool(dn), x, y)
                elif tag == 0x03 and len(data) >= 7:
                    _, bi, dbl, x, y = struct.unpack_from(">BBBhh", data, 0)
                    sess.click(bi, bool(dbl), x, y)
                elif tag == 0x04 and len(data) >= 9:
                    _, dx, dy, x, y = struct.unpack_from(">Bhhhh", data, 0)
                    sess.scroll(dx, dy, x, y)
                elif tag == 0x14 and len(data) >= 3:
                    _, ack_seq = struct.unpack_from(">BH", data, 0)
                    ack_state["ack_seq"] = ack_seq
                elif tag == 0x12 and len(data) >= 9:
                    _write_framed(out_buf, out_lock, b"\x13" + data[1:9])
                elif tag == 0x16 and len(data) >= 10:
                    _, rx, ry, rw, rh, force_f = struct.unpack_from(">BhhHHB", data, 0)
                    lf = latest_frame[0]
                    if lf is not None:
                        try:
                            from PIL import Image, ImageFilter  # type: ignore

                            lfw, lfh, lraw = lf
                            cx = max(0, min(lfw - 32, rx - sess.mon_left))
                            cy = max(0, min(lfh - 32, ry - sess.mon_top))
                            cw = max(32, min(1152, rw, lfw - cx))
                            ch = max(32, min(1152, rh, lfh - cy))
                            im = Image.frombuffer("RGB", (lfw, lfh), lraw, "raw", "BGRX", 0, 1).crop((cx, cy, cx + cw, cy + ch))
                            hv = zlib.adler32(im.tobytes()) & 0xFFFFFFFF
                            if force_f or hv != latest_roi_hash[0]:
                                latest_roi_hash[0] = hv
                                bio_p = io.BytesIO()
                                im.save(bio_p, format="PNG", compress_level=1)
                                payload_b = bio_p.getvalue()
                                fmt_id = 2
                                if len(payload_b) > 220 * 1024:
                                    bio_j = io.BytesIO()
                                    im.save(bio_j, format="JPEG", quality=95, subsampling=0)
                                    payload_b = bio_j.getvalue()
                                    fmt_id = 1
                                pkt = struct.pack(">BhhHHB", 0x49, sess.mon_left + cx, sess.mon_top + cy, cw, ch, fmt_id) + payload_b
                                _write_framed(out_buf, out_lock, pkt)
                        except Exception:
                            pass
                elif tag == 0x10 and len(data) > 1:
                    try:
                        obj = json.loads(data[1:].decode("utf-8"))
                    except Exception:
                        continue
                    op = str(obj.get("op") or obj.get("ui_op") or "").lower()
                    if op == "type_text":
                        sess.type_text(
                            str(obj.get("text") or ""),
                            press_enter=bool(obj.get("press_enter", False)),
                            backspaces=int(obj.get("backspaces") or 0),
                        )
                    elif op == "hotkey":
                        sess.hotkey(list(obj.get("keys") or []))
                    elif op == "click":
                        btn_s = str(obj.get("button") or ("right" if obj.get("right") else "left")).lower()
                        bi = 2 if btn_s == "right" else (1 if btn_s == "middle" else 0)
                        use_cur = bool(obj.get("use_current", False))
                        sess.click(bi, bool(obj.get("double", False)), None if use_cur else obj.get("x"), None if use_cur else obj.get("y"))
                    elif op == "scroll":
                        sess.scroll(int(obj.get("hdelta") or 0), int(obj.get("delta") or -120), None, None)
                elif tag == 0x11 and len(data) > 1:
                    try:
                        obj = json.loads(data[1:].decode("utf-8"))
                        if "quality" in obj:
                            cfg["quality"] = max(35, min(94, int(obj["quality"])))
                        if "max_width" in obj:
                            cfg["max_width"] = max(480, min(3840, int(obj["max_width"])))
                        if obj.get("force_full"):
                            cfg["force_full"] = True
                    except Exception:
                        pass
        finally:
            stop.set()

    reader = threading.Thread(target=_stdin_loop, daemon=True)
    reader.start()

    prev_raw: bytes | None = None
    last_img: Any = None
    seq = 0
    last_sent_ts = 0.0
    needs_sharp = False
    last_motion_ts = 0.0

    if args.codec == "h264":
        from .h264_stream import encode_h264_packet, find_ffmpeg_exe, iter_annexb_access_units

        ff = find_ffmpeg_exe()
        if ff:
            import subprocess

            first_got = None
            for _ in range(12):
                first_got = sess.pull_frame(timeout_ms=250)
                if first_got is not None:
                    break
            if first_got is None:
                stop.set()
                sess.close()
                return 1
            fw, fh, first_raw = first_got
            out_w = max(320, min(fw, cfg["max_width"]) & ~1)
            out_h = max(240, int(round(fh * (out_w / max(1, fw)))) & ~1)
            bitrate_k = max(800, min(12000, int(args.bitrate)))
            fps_i = max(15, min(60, int(args.fps)))
            vf_s = f"scale={out_w}:{out_h}:flags=fast_bilinear,format=yuv420p" if (out_w != fw or out_h != fh) else "format=yuv420p"
            vbv_max = max(900, int(bitrate_k * 1.05))
            vbv_buf = max(260, bitrate_k // 6)
            crf_val = 24 if bitrate_k >= 4000 else 26
            cmd = [
                ff, "-hide_banner", "-loglevel", "error",
                "-fflags", "nobuffer", "-flags", "low_delay",
                "-f", "rawvideo", "-pix_fmt", "bgr0", "-s", f"{fw}x{fh}", "-r", str(fps_i),
                "-i", "pipe:0",
                "-vf", vf_s, "-fps_mode", "passthrough",
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-profile:v", "baseline", "-level", "4.2",
                "-threads", "2", "-bf", "0", "-g", str(fps_i * 4), "-crf", str(crf_val),
                "-x264-params", (
                    f"aud=1:repeat-headers=1:slices=4:sliced-threads=1:"
                    f"rc-lookahead=0:sync-lookahead=0:bframes=0:"
                    f"intra-refresh=1:scenecut=0:aq-mode=0:deblock=0:"
                    f"vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}"
                ),
                "-f", "h264", "pipe:1",
            ]
            ff_proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
            )
            t_epoch = time.monotonic()

            def _h264_out_loop() -> None:
                nonlocal seq
                wait_key = True
                try:
                    assert ff_proc.stdout is not None
                    for au, is_key in iter_annexb_access_units(ff_proc.stdout, stop):
                        if stop.is_set():
                            break
                        if wait_key and not is_key:
                            continue
                        if is_key:
                            wait_key = False
                        seq = (seq + 1) & 0xFFFF
                        pkt = encode_h264_packet(
                            seq=seq, is_key=is_key, pts_ms=int((time.monotonic() - t_epoch) * 1000.0),
                            full_w=out_w, full_h=out_h,
                            mon_left=sess.mon_left, mon_top=sess.mon_top, mon_w=sess.mon_w, mon_h=sess.mon_h,
                            cur_x=sess.cur_x, cur_y=sess.cur_y, mon_count=sess.mon_count,
                            au_bytes=au,
                        )
                        if not _write_framed(out_buf, out_lock, pkt):
                            stop.set()
                            break
                finally:
                    stop.set()

            out_thr = threading.Thread(target=_h264_out_loop, daemon=True)
            out_thr.start()
            try:
                assert ff_proc.stdin is not None
                latest_frame[0] = (fw, fh, first_raw)
                ff_proc.stdin.write(first_raw)
                ff_proc.stdin.flush()
                while not stop.is_set():
                    got = sess.pull_frame(timeout_ms=40)
                    if got is None:
                        continue
                    gw, gh, graw = got
                    if gw != fw or gh != fh:
                        continue
                    latest_frame[0] = (gw, gh, graw)
                    try:
                        ff_proc.stdin.write(graw)
                        ff_proc.stdin.flush()
                    except OSError:
                        break
            finally:
                stop.set()
                try:
                    if ff_proc.stdin:
                        ff_proc.stdin.close()
                except Exception:
                    pass
                try:
                    ff_proc.terminate()
                    ff_proc.wait(timeout=1.5)
                except Exception:
                    try:
                        ff_proc.kill()
                    except Exception:
                        pass
                sess.close()
            return 0

    try:
        while not stop.is_set():
            if seq > 0 and ((seq - ack_state["ack_seq"]) & 0xFFFF) > 2:
                if (time.monotonic() - last_sent_ts) < 0.35:
                    time.sleep(0.008)
                    continue
            got = sess.pull_frame(timeout_ms=45)
            now = time.monotonic()
            if got is None:
                if needs_sharp and last_img is not None and (now - last_motion_ts) >= 0.22:
                    needs_sharp = False
                    bio = io.BytesIO()
                    last_img.save(bio, format="JPEG", quality=min(90, max(82, cfg["quality"])), subsampling=0)
                    seq = (seq + 1) & 0xFFFF
                    last_sent_ts = now
                    pkt = _encode_tile_packet(
                        seq=seq, flags=0x03, full_w=last_img.width, full_h=last_img.height,
                        mon_left=sess.mon_left, mon_top=sess.mon_top, mon_w=sess.mon_w, mon_h=sess.mon_h,
                        cur_x=sess.cur_x, cur_y=sess.cur_y, mon_count=sess.mon_count,
                        tiles=[(0, 0, last_img.width, last_img.height, bio.getvalue())],
                    )
                    if not _write_framed(out_buf, out_lock, pkt):
                        break
                continue

            w, h, raw = got
            force = bool(cfg.pop("force_full", False))
            if force or prev_raw is None or len(prev_raw) != len(raw):
                rects = [(0, 0, w, h)]
            else:
                rects = _diff_bands(raw, prev_raw, w, h, bands=16)
            prev_raw = raw
            if not rects:
                continue

            img = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
            dirty_area = sum(rw * rh for _, _, rw, rh in rects)
            ratio = dirty_area / max(1, w * h)
            heavy = (not force) and ratio >= 0.55
            base_q = cfg["quality"]
            if heavy:
                q_use, sub_use = min(base_q, 60), 1
                needs_sharp = True
                last_motion_ts = now
            else:
                q_use = min(base_q, 80) if force else base_q
                sub_use = 0 if q_use >= 72 else 1
                if force or ratio >= 0.85:
                    needs_sharp = False
            last_img = img

            tiles: list[tuple[int, int, int, int, bytes]] = []
            for rx, ry, rw, rh in rects:
                crop = img if (rx == 0 and ry == 0 and rw == w and rh == h) else img.crop((rx, ry, rx + rw, ry + rh))
                bio = io.BytesIO()
                crop.save(bio, format="JPEG", quality=q_use, subsampling=sub_use)
                tiles.append((rx, ry, rw, rh, bio.getvalue()))

            seq = (seq + 1) & 0xFFFF
            last_sent_ts = time.monotonic()
            pkt = _encode_tile_packet(
                seq=seq, flags=(0x01 if force else 0x00) | (0x02 if not heavy else 0x00),
                full_w=w, full_h=h,
                mon_left=sess.mon_left, mon_top=sess.mon_top, mon_w=sess.mon_w, mon_h=sess.mon_h,
                cur_x=sess.cur_x, cur_y=sess.cur_y, mon_count=sess.mon_count,
                tiles=tiles,
            )
            if not _write_framed(out_buf, out_lock, pkt):
                break
    finally:
        stop.set()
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
    args = ap.parse_args(argv)
    if args.oneshot_jpeg:
        return run_oneshot_jpeg(args)
    return run_stream_mode(args)


if __name__ == "__main__":
    raise SystemExit(main())
