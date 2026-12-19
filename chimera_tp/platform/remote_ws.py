"""Pure-Stdlib RFC 6455 Full-Duplex Binary WebSocket + Zero-Copy Socket Splice Hub.

Powers `/remote/ws` for CHIMERA Phantom-Stream v22:
- On Windows targets: runs two concurrent threads (120Hz binary input receiver + 30-60 FPS DXGI dirty-tile pusher).
- On hub (`svhome`): upgrades to the target peer with `X-Chimera-Peer-Auth` and splices the two raw TCP sockets
  in both directions with TCP_NODELAY.
"""

from __future__ import annotations

import base64
from collections import deque
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from typing import Any

from .remote_video import MAX_WORKER_PAYLOAD, avc_decoder_config, read_worker_bytes, write_worker_message

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_BTN_NAMES = ("left", "middle", "right")
_TCP_QUICKACK = getattr(socket, "TCP_QUICKACK", 12 if sys.platform.startswith("linux") else 0)


def _tune_realtime_socket(sock: socket.socket, sndbuf: int = 131072) -> None:
    """Tune socket for sub-10ms real-time video: TCP_NODELAY + anti-bufferbloat SNDBUF + Linux QUICKACK."""
    for level, opt, val in (
        (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
        (socket.SOL_SOCKET, socket.SO_SNDBUF, sndbuf),
    ):
        try:
            sock.setsockopt(level, opt, val)
        except Exception:
            pass
    if _TCP_QUICKACK and sys.platform.startswith("linux"):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, _TCP_QUICKACK, 1)
        except Exception:
            pass


def ws_accept_key(sec_ws_key: str) -> str:
    digest = hashlib.sha1((sec_ws_key.strip() + _WS_MAGIC).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _recv_exact(sock: socket.socket, n: int, stop_event: threading.Event | None = None) -> bytes | None:
    chunks: list[bytes] = []
    rem = n
    while rem > 0:
        if stop_event is not None and stop_event.is_set():
            return None
        try:
            data = sock.recv(rem)
        except socket.timeout:
            continue
        except OSError:
            return None
        if not data:
            return None
        chunks.append(data)
        rem -= len(data)
    return b"".join(chunks) if len(chunks) > 1 else chunks[0]


def _sendall_resilient(sock: socket.socket, data: memoryview | bytes | bytearray, max_wait_s: float = 12.0) -> bool:
    """Send all bytes tolerating transient socket.timeout without dropping a live remote session."""
    send_fn = getattr(sock, "send", None)
    if send_fn is None:
        try:
            sock.sendall(bytes(data) if isinstance(data, memoryview) else data)
            return True
        except OSError:
            return False
    mv = memoryview(data)
    total = len(mv)
    sent = 0
    deadline = time.monotonic() + max_wait_s
    while sent < total:
        try:
            n = send_fn(mv[sent:])
            if n <= 0:
                return False
            sent += n
        except socket.timeout:
            if time.monotonic() >= deadline:
                return False
            continue
        except OSError:
            return False
    return True


def _frame_header(opcode: int, size: int) -> bytes:
    first = 0x80 | (opcode & 0x0F)
    if size < 126:
        return struct.pack("!BB", first, size)
    if size < 65536:
        return struct.pack("!BBH", first, 126, size)
    return struct.pack("!BBQ", first, 127, size)


def ws_send_frame(
    sock: socket.socket,
    opcode: int,
    payload: bytes,
    lock: threading.Lock,
    stop_event: threading.Event | None = None,
) -> bool:
    hdr = _frame_header(opcode, len(payload))
    wire = (hdr + payload) if payload else hdr
    with lock:
        if stop_event is not None and stop_event.is_set() and opcode != 0x8:
            return False
        return _sendall_resilient(sock, wire, max_wait_s=12.0)


def ws_recv_frame(
    sock: socket.socket,
    max_bytes: int = 6 * 1024 * 1024,
    stop_event: threading.Event | None = None,
) -> tuple[int, bytes] | None:
    """Read one complete RFC 6455 message (handling continuation frames & masking)."""
    msg_op = 0
    parts: list[bytes] = []
    total = 0
    while True:
        hdr = _recv_exact(sock, 2, stop_event)
        if hdr is None:
            return None
        b0, b1 = hdr[0], hdr[1]
        fin = bool(b0 & 0x80)
        op = b0 & 0x0F
        masked = bool(b1 & 0x80)
        plen = b1 & 0x7F
        if plen == 126:
            ext = _recv_exact(sock, 2, stop_event)
            if ext is None:
                return None
            plen = struct.unpack("!H", ext)[0]
        elif plen == 127:
            ext = _recv_exact(sock, 8, stop_event)
            if ext is None:
                return None
            plen = struct.unpack("!Q", ext)[0]
        if plen > max_bytes or (op < 0x8 and total + plen > max_bytes):
            return None
        mask_key = _recv_exact(sock, 4, stop_event) if masked else b""
        if masked and mask_key is None:
            return None
        data = _recv_exact(sock, plen, stop_event) if plen > 0 else b""
        if plen > 0 and data is None:
            return None
        if masked and data:
            mk = mask_key
            data = bytes(b ^ mk[i & 3] for i, b in enumerate(data))
        if op >= 0x8:
            # Control frames (Close/Ping/Pong) never fragment
            return op, data
        if op != 0:
            msg_op = op
        total += len(data)
        parts.append(data)
        if fin:
            return msg_op, (b"".join(parts) if len(parts) > 1 else parts[0])


def _send_clip_json(sock: socket.socket, send_lock: threading.Lock, obj: dict[str, Any]) -> bool:
    raw = b"\x17" + json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > 6 * 1024 * 1024:
        return False
    return ws_send_frame(sock, 0x2, raw, send_lock)


def _schedule_text_focus_probe(
    sock: socket.socket,
    send_lock: threading.Lock,
    stop_event: threading.Event | None,
) -> None:
    """After a mouse click/release, probe real Win32 caret (avoiding read-only I-beam spam) & push 2B `0x45`."""
    if os.name != "nt":
        return

    def _run() -> None:
        if stop_event is not None and stop_event.is_set():
            return
        try:
            from . import remote_control as rc

            has_caret = rc.is_text_input_cursor(caret_only=True)
            has_ibeam = (not has_caret) and rc.is_text_input_cursor(include_caret=False)
            # 2 = confirmed editable caret, 1 = soft I-beam hint, 0 = non-text
            code = b"\x45\x02" if has_caret else (b"\x45\x01" if has_ibeam else b"\x45\x00")
            ws_send_frame(sock, 0x2, code, send_lock)
        except Exception:
            pass

    t = threading.Timer(0.075, _run)
    t.daemon = True
    t.start()


def _handle_binary_input(
    payload: bytes,
    cfg_box: dict[str, Any],
    ack_state: dict[str, Any],
    sock: socket.socket,
    send_lock: threading.Lock,
    roi_state: dict[str, Any] | None = None,
    stop_event: threading.Event | None = None,
    clip_state: dict[str, Any] | None = None,
) -> None:
    if not payload:
        return
    tag = payload[0]
    if tag in (0x11, 0x14, 0x15):
        capture = ack_state.get("capture")
        if capture is not None:
            capture.control(payload)
        else:
            from .windows_video_worker import handle_control

            handle_control(payload, cfg_box, ack_state)
        return
    if tag == 0x12 and len(payload) >= 9:
        # 9-byte PING: echo back with tag 0x13 for live RTT gauge
        ws_send_frame(sock, 0x2, b"\x13" + payload[1:9], send_lock)
        return

    from . import remote_control as rc

    if tag == 0x01 and len(payload) >= 5:
        # 5-byte fire-and-forget MOVE: [0x01, x:i16, y:i16]
        _, x, y = struct.unpack_from(">Bhh", payload, 0)
        rc.ui_action(op="move", x=x, y=y)
        return
    if tag == 0x02 and len(payload) >= 7:
        # 7-byte BTN: [0x02, btn_idx, is_down, x:i16, y:i16]
        _, btn_i, is_down, x, y = struct.unpack_from(">BBBhh", payload, 0)
        btn = _BTN_NAMES[btn_i] if btn_i < 3 else "left"
        rc.ui_action(
            op=("mouse_down" if is_down else "mouse_up"),
            x=x,
            y=y,
            button=btn,
            use_current=(x == -32768 and y == -32768),
        )
        if btn == "left" and not is_down:
            _schedule_text_focus_probe(sock, send_lock, stop_event)
        return
    if tag == 0x03 and len(payload) >= 7:
        # 7-byte CLICK: [0x03, btn_idx, is_dbl, x:i16, y:i16]
        _, btn_i, is_dbl, x, y = struct.unpack_from(">BBBhh", payload, 0)
        btn = _BTN_NAMES[btn_i] if btn_i < 3 else "left"
        rc.ui_action(
            op="click",
            x=x,
            y=y,
            button=btn,
            double=bool(is_dbl),
            use_current=(x == -32768 and y == -32768),
        )
        if btn == "left":
            _schedule_text_focus_probe(sock, send_lock, stop_event)
        return
    if tag == 0x04 and len(payload) >= 9:
        # 9-byte SCROLL: [0x04, dx:i16, dy:i16, x:i16, y:i16]
        _, dx, dy, x, y = struct.unpack_from(">Bhhhh", payload, 0)
        rc.ui_action(op="scroll", delta=dy, hdelta=dx, x=x, y=y, use_current=(x == -32768 and y == -32768))
        return
    if tag == 0x16 and len(payload) >= 10:
        # 10-byte RETINA ROI SHARP request: [0x16, rx:i16, ry:i16, rw:u16, rh:u16, force:u8]
        _, rx, ry, rw, rh, force_f = struct.unpack_from(">BhhHHB", payload, 0)
        if roi_state is not None:
            with roi_state["lock"]:
                roi_state["req"] = (rx, ry, rw, rh, bool(force_f))
                roi_state["ev"].set()
        return
    if tag == 0x10 and len(payload) > 1:
        # JSON command: type_text, hotkey, etc.
        try:
            obj = json.loads(payload[1:].decode("utf-8"))
        except Exception:
            return
        if isinstance(obj, dict):
            rc.ui_action(
                op=str(obj.get("op") or obj.get("ui_op") or ""),
                x=int(obj.get("x") or 0),
                y=int(obj.get("y") or 0),
                delta=int(obj.get("delta") or 0),
                hdelta=int(obj.get("hdelta") or 0),
                text=str(obj.get("text") or ""),
                keys=list(obj.get("keys") or []),
                double=bool(obj.get("double", False)),
                right=bool(obj.get("right", False)),
                button=str(obj.get("button") or ""),
                use_current=bool(obj.get("use_current", False)),
                press_enter=bool(obj.get("press_enter", False)),
                backspaces=int(obj.get("backspaces") or 0),
            )
        return
    if tag == 0x17 and len(payload) > 1:
        if clip_state is None:
            return
        try:
            obj = json.loads(payload[1:].decode("utf-8"))
        except Exception:
            return
        if not isinstance(obj, dict):
            return
        mtype = str(obj.get("type") or "").strip().lower()
        if mtype == "enable":
            enabled = bool(obj.get("enabled", False))
            seq = int(rc.clipboard_sequence()) if enabled else -1
            with clip_state["lock"]:
                clip_state["enabled"] = enabled
                if enabled:
                    # Baseline sequence only so pre-existing clipboard is never broadcast on connect.
                    clip_state["last_seq"] = seq
                    clip_state["last_sent_hash"] = ""
            clip_state["wake"].set()
            _send_clip_json(sock, send_lock, {"type": "status", "enabled": enabled, "mode": "win32_poll"})
            return
        if mtype == "set":
            req_id = obj.get("id")
            with clip_state["lock"]:
                is_enabled = bool(clip_state.get("enabled", False))
                if is_enabled:
                    clip_state["setting"] = True
            if not is_enabled:
                _send_clip_json(
                    sock,
                    send_lock,
                    {"type": "ack", "id": req_id, "ok": False, "error": "clip_sync_disabled"},
                )
                return
            try:
                kind = str(obj.get("kind") or "text").strip().lower()
                if kind == "text":
                    res = rc.clipboard_set(str(obj.get("text") or ""), auto_paste=False)
                elif kind == "image":
                    res = rc.clipboard_set_image_png(str(obj.get("data_b64") or ""), auto_paste=False)
                else:
                    res = {"ok": False, "error": "unsupported_clipboard_kind"}
                ack: dict[str, Any] = {
                    "type": "ack",
                    "id": req_id,
                    "ok": bool(res.get("ok")),
                    "sha256": str(res.get("sha256") or ""),
                    "mode": "win32_poll",
                }
                if res.get("ok"):
                    with clip_state["lock"]:
                        clip_state["last_seq"] = int(res.get("seq", rc.clipboard_sequence()))
                        clip_state["last_hash"] = str(res.get("sha256") or "")
                        clip_state["last_set_ts"] = time.monotonic()
                        clip_state["last_sent_hash"] = ""
                else:
                    ack["error"] = str(res.get("error") or "clipboard_set_failed")
            finally:
                with clip_state["lock"]:
                    clip_state["setting"] = False
                clip_state["wake"].set()
            _send_clip_json(sock, send_lock, ack)


def _worker_wire(
    pipe: Any, *, allowed_tags: tuple[int, ...] | None = None,
) -> bytes | bytearray | None:
    """Build a complete unmasked binary frame before taking the socket lock.

    The capture worker can exit mid-record. Never send a WebSocket header
    until its entire payload is available. Read large images directly into
    their wire buffer and return small messages after a single body read.
    """
    raw_size = read_worker_bytes(pipe, 4)
    if not raw_size:
        return None
    size = struct.unpack("!I", raw_size)[0]
    if not 0 < size <= MAX_WORKER_PAYLOAD:
        return None
    header = _frame_header(2, size)
    if size <= 8192 or not hasattr(pipe, "readinto"):
        data = read_worker_bytes(pipe, size)
        if not data or (allowed_tags is not None and data[0] not in allowed_tags):
            return None
        return header + data

    wire = bytearray(len(header) + size)
    wire[:len(header)] = header
    with memoryview(wire) as target:
        offset = len(header)
        while offset < len(wire):
            n = pipe.readinto(target[offset:])
            if not n or not 0 < n <= len(wire) - offset:
                return None
            offset += n
    if allowed_tags is not None and wire[len(header)] not in allowed_tags:
        return None
    return wire


def _bridge_worker_output(
    pipe: Any,
    sock: socket.socket,
    send_lock: threading.Lock,
    stop_event: threading.Event,
    allowed_tags: tuple[int, ...] | None = None,
    *,
    early_avc: bool = False,
) -> None:
    """Relay complete frames without retaining or recopying the preceding image."""
    try:
        while not stop_event.is_set():
            wire = _worker_wire(pipe, allowed_tags=allowed_tags) if allowed_tags is not None else _worker_wire(pipe)
            if wire is None:
                break
            prefix = None
            if early_avc:
                offset = 2 if wire[1] < 126 else (4 if wire[1] == 126 else 10)
                if wire[offset] == 0x48:
                    early_avc = False
                    with memoryview(wire) as view:
                        config = avc_decoder_config(view[offset:])
                    if config:
                        prefix = _frame_header(2, len(config)) + config
            with send_lock:
                if stop_event.is_set():
                    break
                # One ordered prefix per connection. Never wait for credit
                # here: the self-contained IDR keeps the original sequence.
                if prefix and not _sendall_resilient(sock, prefix):
                    break
                if not _sendall_resilient(sock, wire):
                    break
            del wire
    except (OSError, ValueError):
        pass
    finally:
        stop_event.set()


def _wants_avc_config(qs: dict[str, list[str]]) -> bool:
    """An old viewer, mobile path or manual codec must never receive an extra record."""
    return (
        qs.get("codec") == ["h264"]
        and all(qs.get(k) == ["1"] for k in ("avcinit", "desktop", "chroma444", "switch", "adaptive", "copyrect"))
        and os.environ.get("CHIMERA_AVC_INIT") != "0"
    )


def _serve_linux_ws_worker(sock: socket.socket, qs: dict[str, list[str]], send_lock: threading.Lock) -> None:
    """Spawn lazy on-demand Linux Wayland Mutter+PipeWire+H.264 worker (0 B permanent daemon RSS)."""
    codec = (qs.get("codec") or ["h264"])[0].strip().lower()
    mon_i = int((qs.get("monitor") or ["1"])[0] or "1")
    w_i = max(480, min(3840, int((qs.get("w") or ["1920"])[0] or "1920")))
    q_i = max(35, min(94, int((qs.get("q") or ["80"])[0] or "80")))
    fps_i = max(5, min(60, int(round(float((qs.get("fps") or ["60"])[0] or "60")))))
    br_k = max(800, min(24000, int((qs.get("br") or ["4500"])[0] or "4500")))
    cur_i = 1 if (qs.get("cursor") or ["0"])[0].strip() == "1" else 0
    chroma444_i = 1 if (qs.get("chroma444") or ["0"])[0].strip() == "1" else 0
    lossless_i = 1 if (qs.get("lossless") or ["0"])[0].strip() == "1" else 0
    adaptive_i = 1 if (qs.get("adaptive") or ["0"])[0] == "1" else 0
    copyrect_i = 1 if (qs.get("copyrect") or ["0"])[0] == "1" else 0
    switch_i = int(codec == "h264" and (qs.get("switch") or ["0"])[0] == "1")
    desktop_i = int(bool(adaptive_i and chroma444_i and copyrect_i
                         and (qs.get("desktop") or ["0"])[0] == "1"))
    tiles420_i = int(bool(switch_i and adaptive_i and copyrect_i and not chroma444_i
                          and (qs.get("tiles420") or ["0"])[0] == "1"))
    surface_i = int(bool(codec == "tile" and lossless_i and copyrect_i
                         and (qs.get("surface") or ["0"])[0] == "1"))
    enhanced = surface_i or (switch_i and (desktop_i or tiles420_i))
    columns_i = int(bool(enhanced and (qs.get("columns") or ["0"])[0] == "1"))
    repeat_i = int(bool(enhanced and (qs.get("repeat") or ["0"])[0] == "1"))
    atlas_i = int(bool(enhanced and qs.get("repeat") == ["1"] and qs.get("atlas") == ["1"]))
    # Supported only by the ordered input path in the Wayland worker.
    axis_i = int(bool((switch_i or surface_i) and not chroma444_i and qs.get("axis") == ["1"]))

    env = dict(os.environ)
    uid = os.getuid()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{pkg_root}:{existing_pp}" if existing_pp else pkg_root

    proc = subprocess.Popen(
        [
            sys.executable, "-m", "chimera_tp.platform.linux_remote_worker",
            "--codec", codec, "--monitor", str(mon_i), "--width", str(w_i),
            "--quality", str(q_i), "--bitrate", str(br_k), "--fps", str(fps_i),
            "--cursor", str(cur_i), "--chroma444", str(chroma444_i), "--lossless", str(lossless_i),
            "--adaptive", str(adaptive_i), "--copyrect", str(copyrect_i),
            # All extended flags default to off. A legacy connection must
            # remain usable while the worker and daemon are updated separately.
            *(["--desktop", "1"] if desktop_i else []),
            *(["--switch", "1"] if switch_i else []),
            *(["--tiles420", "1"] if tiles420_i else []),
            *(["--columns", "1"] if columns_i else []),
            *(["--repeat-rows", "1"] if repeat_i else []),
            *(["--atlas", "1"] if atlas_i else []),
            *(["--surface", "1"] if surface_i else []),
            *(["--axis", "1"] if axis_i else []),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        bufsize=0,
    )
    stop_event = threading.Event()
    in_lock = threading.Lock()

    assert proc.stdout is not None
    t_out = threading.Thread(
        target=_bridge_worker_output, args=(proc.stdout, sock, send_lock, stop_event),
        kwargs={"early_avc": _wants_avc_config(qs)}, name="chimera-ws-linux-out", daemon=True,
    )
    t_out.start()

    try:
        assert proc.stdin is not None
        while not stop_event.is_set():
            frame = ws_recv_frame(sock, stop_event=stop_event)
            if frame is None:
                break
            op, payload = frame
            if op == 0x8:
                stop_event.set()
                ws_send_frame(sock, 0x8, b"", send_lock)
                break
            if op == 0x9:
                ws_send_frame(sock, 0xA, payload, send_lock, stop_event=stop_event)
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2) and payload:
                if not write_worker_message(proc.stdin, in_lock, payload):
                    break
    finally:
        stop_event.set()
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            # EOF lets the worker release its PipeWire/Mutter session and
            # close FFmpeg. Do not kill the worker during ordinary disconnects.
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1)
        t_out.join(timeout=1.0)
        if proc.stdout:
            proc.stdout.close()


def serve_local_ws(handler: Any, qs: dict[str, list[str]]) -> None:
    """Complete RFC 6455 handshake on Windows (DXGI/H.264) or Linux (Wayland PipeWire/H.264)."""
    ws_key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
    if not ws_key:
        handler._send_json(400, {"ok": False, "error": "missing_ws_key"})
        return

    accept = ws_accept_key(ws_key)
    sock: socket.socket = handler.connection
    _tune_realtime_socket(sock, sndbuf=65536)
    handshake = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "X-Accel-Buffering: no\r\n\r\n"
    ).encode("ascii")
    sock.sendall(handshake)
    handler.close_connection = True
    sock.settimeout(2.0)

    send_lock = threading.Lock()
    if os.name != "nt":
        _serve_linux_ws_worker(sock, qs, send_lock)
        return

    from .remote_video import FrameWindow

    codec_q = (qs.get("codec") or ["tile"])[0].strip().lower()
    cfg_box: dict[str, Any] = {
        "monitor": int((qs.get("monitor") or ["1"])[0] or "1"),
        "max_width": max(480, min(3840, int((qs.get("w") or ["1920"])[0] or "1920"))),
        "quality": max(35, min(94, int((qs.get("q") or ["80"])[0] or "80"))),
        "fps": max(5.0, min(60.0, float((qs.get("fps") or ["60"])[0] or "60"))),
        "bitrate_kbps": max(800, min(24000, int((qs.get("br") or ["12000"])[0] or "12000"))),
        "cursor": (qs.get("cursor") or ["0"])[0].strip() == "1",
        "chroma444": (qs.get("chroma444") or ["0"])[0].strip() == "1",
        "lossless": (qs.get("lossless") or ["0"])[0].strip() == "1",
        "adaptive": (qs.get("adaptive") or ["0"])[0] == "1",
        "copyrect": (qs.get("copyrect") or ["0"])[0] == "1",
        "force_full": True,
    }
    ack_state: dict[str, Any] = {
        "ack_seq": 0,
        "window": FrameWindow(adaptive=cfg_box["adaptive"]),
    }
    from .windows_video_worker import VIDEO_TAGS, CaptureProcess, frames, isolate_capture

    # Keep isolation a host decision. The client cannot opt out of the memory
    # policy or send arbitrary arguments to the capture process.
    capture = None
    if isolate_capture():
        capture = CaptureProcess(codec_q, cfg_box)
        ack_state["capture"] = capture
    stop_event = threading.Event()
    roi_state: dict[str, Any] = {"lock": threading.Lock(), "ev": threading.Event(), "req": None, "hash": 0, "box": None}
    clip_state: dict[str, Any] = {
        "lock": threading.Lock(),
        "wake": threading.Event(),
        "enabled": False,
        "setting": False,
        "last_seq": -1,
        "last_hash": "",
        "last_set_ts": 0.0,
        "last_sent_hash": "",
    }

    def _clip_watch_loop() -> None:
        while not stop_event.is_set():
            with clip_state["lock"]:
                enabled = bool(clip_state["enabled"])
                setting = bool(clip_state["setting"])
                last_seq = int(clip_state["last_seq"])
                last_hash = str(clip_state["last_hash"])
            if not enabled:
                clip_state["wake"].wait(timeout=1.0)
                clip_state["wake"].clear()
                continue
            if setting:
                clip_state["wake"].wait(timeout=0.05)
                clip_state["wake"].clear()
                continue
            from . import remote_control as rc

            try:
                res = rc.clipboard_poll(last_seq=last_seq, last_hash=last_hash, include_image=True)
            except Exception:
                res = None
            if stop_event.is_set():
                break
            if isinstance(res, dict) and res.get("ok"):
                new_seq = int(res.get("seq", last_seq))
                changed = bool(res.get("changed"))
                digest = str(res.get("sha256") or "")
                send_ev: dict[str, Any] | None = None
                with clip_state["lock"]:
                    if not clip_state["enabled"] or clip_state["setting"]:
                        continue
                    if new_seq >= 0:
                        clip_state["last_seq"] = new_seq
                    now = time.monotonic()
                    is_echo = (
                        bool(digest)
                        and digest == clip_state["last_hash"]
                        and (now - float(clip_state["last_set_ts"])) <= 3.5
                    )
                    if changed and digest and not is_echo and digest != clip_state["last_sent_hash"]:
                        kind = str(res.get("kind") or "")
                        if kind == "text":
                            txt = str(res.get("text") or "")
                            send_ev = {
                                "type": "clip",
                                "kind": "text",
                                "text": txt,
                                "chars": int(res.get("chars") or len(txt)),
                                "sha256": digest,
                                "ts": int(time.time() * 1000),
                            }
                            clip_state["last_sent_hash"] = digest
                        elif kind == "image":
                            send_ev = {
                                "type": "clip",
                                "kind": "image",
                                "mime": str(res.get("mime") or "image/png"),
                                "data_b64": str(res.get("data_b64") or ""),
                                "bytes": int(res.get("bytes") or 0),
                                "width": int(res.get("width") or 0),
                                "height": int(res.get("height") or 0),
                                "sha256": digest,
                                "ts": int(time.time() * 1000),
                            }
                            clip_state["last_sent_hash"] = digest
                if send_ev is not None:
                    if not _send_clip_json(sock, send_lock, send_ev):
                        stop_event.set()
                        break
            clip_state["wake"].wait(timeout=0.45)
            clip_state["wake"].clear()

    def _roi_sharp_loop() -> None:
        while not stop_event.is_set():
            if not roi_state["ev"].wait(timeout=0.5):
                continue
            roi_state["ev"].clear()
            if stop_event.is_set():
                break
            with roi_state["lock"]:
                req = roi_state["req"]
                roi_state["req"] = None
            if not req:
                continue
            from . import remote_control as rc

            rx, ry, rw, rh, force_f = req
            prev_h = 0 if (force_f or roi_state["box"] != (rx, ry, rw, rh)) else int(roi_state["hash"])
            try:
                res = rc.capture_sharp_roi(rx, ry, rw, rh, prev_hash=prev_h, quality=94)
            except Exception:
                res = None
            if not res:
                continue
            img_b, h_val, ax, ay, aw, ah, fmt_id = res
            roi_state["hash"] = h_val
            roi_state["box"] = (rx, ry, rw, rh)
            if not img_b:
                continue
            pkt = struct.pack(">BhhHHB", 0x49, ax, ay, aw, ah, fmt_id) + img_b
            if not ws_send_frame(sock, 0x2, pkt, send_lock, stop_event=stop_event):
                stop_event.set()
                break

    def _push_loop() -> None:
        if capture is not None:
            _bridge_worker_output(
                capture.output, sock, send_lock, stop_event, VIDEO_TAGS, early_avc=_wants_avc_config(qs),
            )
            return
        stream = frames(codec_q, cfg_box, stop_event, ack_state)
        try:
            for pkt in stream:
                if stop_event.is_set() or not ws_send_frame(sock, 0x2, pkt, send_lock, stop_event=stop_event):
                    break
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            stop_event.set()
            stream.close()

    pusher = threading.Thread(target=_push_loop, name="chimera-ws-dxgi", daemon=True)
    roi_worker = threading.Thread(target=_roi_sharp_loop, name="chimera-ws-roi", daemon=True)
    clip_worker = threading.Thread(target=_clip_watch_loop, name="chimera-ws-clip", daemon=True)
    pusher.start()
    roi_worker.start()
    clip_worker.start()

    try:
        while not stop_event.is_set():
            frame = ws_recv_frame(sock, stop_event=stop_event)
            if frame is None:
                break
            op, payload = frame
            if op == 0x8:  # Close
                stop_event.set()
                ws_send_frame(sock, 0x8, b"", send_lock)
                break
            if op == 0x9:  # Ping -> Pong
                ws_send_frame(sock, 0xA, payload, send_lock, stop_event=stop_event)
                continue
            if op == 0xA:  # Pong
                continue
            if op in (0x1, 0x2):
                _handle_binary_input(
                    payload,
                    cfg_box,
                    ack_state,
                    sock,
                    send_lock,
                    roi_state=roi_state,
                    stop_event=stop_event,
                    clip_state=clip_state,
                )
    finally:
        stop_event.set()
        roi_state["ev"].set()
        clip_state["wake"].set()
        if capture is not None:
            capture.finish()
        pusher.join(timeout=1.5)
        roi_worker.join(timeout=1.0)
        clip_worker.join(timeout=1.0)


def serve_local_audio_ws(handler: Any, qs: dict[str, list[str]]) -> None:
    """Dedicated out-of-band RFC 6455 Binary WebSocket for 10ms Opus / PCM16 system audio.

    Completely decoupled from `/remote/ws` so audio packets NEVER cause HoL stalls on 60 FPS video
    and zero audio processes run until the user clicks `🔊`.
    """
    ws_key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
    if not ws_key:
        handler._send_json(400, {"ok": False, "error": "missing_ws_key"})
        return

    accept = ws_accept_key(ws_key)
    sock: socket.socket = handler.connection
    _tune_realtime_socket(sock, sndbuf=32768)
    handshake = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "X-Accel-Buffering: no\r\n\r\n"
    ).encode("ascii")
    sock.sendall(handshake)
    handler.close_connection = True
    sock.settimeout(2.0)

    fmt_q = (qs.get("fmt") or ["opus"])[0].strip().lower()
    br_q = max(32, min(192, int((qs.get("br") or ["96"])[0] or "96")))
    send_lock = threading.Lock()
    stop_event = threading.Event()

    def _audio_push() -> None:
        from .audio_stream import stream_system_audio

        try:
            for pkt in stream_system_audio(stop_event, fmt=fmt_q, bitrate_k=br_q):
                if stop_event.is_set():
                    break
                if not ws_send_frame(sock, 0x2, pkt, send_lock, stop_event=stop_event):
                    break
        except Exception:
            pass
        finally:
            stop_event.set()

    pusher = threading.Thread(target=_audio_push, name="chimera-ws-audio", daemon=True)
    pusher.start()
    try:
        while not stop_event.is_set():
            frame = ws_recv_frame(sock, max_bytes=4096, stop_event=stop_event)
            if frame is None:
                break
            op, payload = frame
            if op == 0x8:
                stop_event.set()
                ws_send_frame(sock, 0x8, b"", send_lock)
                break
            if op == 0x9:
                ws_send_frame(sock, 0xA, payload, send_lock, stop_event=stop_event)
    finally:
        stop_event.set()
        pusher.join(timeout=1.5)


def _is_ws_tunnel(host: str) -> bool:
    return host in ("localhost", "::1") or host.startswith("127.")


def _prioritize_direct_ws_endpoints(endpoints: list[str]) -> list[str]:
    """Order WS relay targets so direct LAN/Tailscale peers precede loopback SSH tunnels.

    SSH reverse tunnels (`127.0.0.1:9789`) suffer TCP-over-TCP encapsulation and ~2 MiB SSH
    channel window bufferbloat under real-time video bursts; keep them strictly as fallback!
    """
    direct: list[str] = []
    loopback: list[str] = []
    seen: set[str] = set()
    for ep in endpoints:
        s = str(ep or "").strip().rstrip("/")
        if not s or s in seen:
            continue
        seen.add(s)
        host = (urllib.parse.urlparse(s).hostname or "").strip().lower()
        if _is_ws_tunnel(host):
            loopback.append(s)
        else:
            direct.append(s)
    return direct + loopback


def proxy_ws_to_peer(
    handler: Any,
    endpoints: list[str],
    secret: str,
    fwd_query: str,
    ws_path: str = "/remote/ws",
) -> None:
    """Zero-copy raw TCP WebSocket upgrade & bidirectional splice from hub (`svhome`) to target peer."""
    ws_key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
    if not ws_key:
        handler._send_json(400, {"ok": False, "error": "missing_ws_key"})
        return

    upstream: socket.socket | None = None
    resp_head = b""
    extra = b""
    last_err = "peer_unreachable"

    ordered_eps = _prioritize_direct_ws_endpoints(endpoints)
    # A peer behind a reverse tunnel may deliberately listen on loopback
    # only. Give direct TCP a head start, without blocking every new tab on
    # a full SYN timeout. Never open a second authenticated session to race.
    has_tunnel = any(_is_ws_tunnel(urllib.parse.urlparse(ep).hostname or "")
                     for ep in ordered_eps)
    attempts = deque((ep, has_tunnel) for ep in ordered_eps)
    while attempts:
        ep, first_pass = attempts.popleft()
        u = urllib.parse.urlparse(ep)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "https" else 80)
        is_lb = _is_ws_tunnel(host)
        full_timeout = 4.0 if is_lb else 2.5
        quick = first_pass and not is_lb
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(0.15 if quick else full_timeout)
            try:
                s.connect((host, port))
            except socket.timeout:
                # Retry a slow direct route once, only after all alternatives
                # fail and only if no WebSocket request was sent on it.
                if quick:
                    attempts.append((ep, False))
                raise
            if quick:
                s.settimeout(full_timeout)
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
            target_uri = f"{ws_path}?{fwd_query}" if fwd_query else ws_path
            req_lines = [
                f"GET {target_uri} HTTP/1.1",
                f"Host: {host}:{port}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {ws_key}",
                "Sec-WebSocket-Version: 13",
            ]
            if secret:
                req_lines.append(f"X-Chimera-Peer-Auth: {secret}")
            s.sendall(("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii"))

            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 8192:
                ch = s.recv(4096)
                if not ch:
                    break
                buf += ch
            idx = buf.find(b"\r\n\r\n")
            if idx < 0:
                raise RuntimeError("incomplete_ws_handshake")
            head = buf[: idx + 4]
            if not head.startswith(b"HTTP/1.1 101"):
                first_line = head.split(b"\r\n", 1)[0].decode("ascii", "replace")
                raise RuntimeError(f"upstream_rejected:{first_line}")
            upstream = s
            resp_head = head
            extra = buf[idx + 4 :]
            break
        except Exception as exc:
            last_err = str(exc)
            try:
                s.close()
            except Exception:
                pass

    if upstream is None:
        handler._send_json(502, {"ok": False, "error": f"ws_proxy_failed:{last_err[:120]}"})
        return

    client: socket.socket = handler.connection
    handler.close_connection = True
    _tune_realtime_socket(client, sndbuf=65536)
    _tune_realtime_socket(upstream, sndbuf=65536)

    try:
        client.sendall(resp_head)
        if extra:
            client.sendall(extra)
        # Dual-thread full-duplex zero-stall splice: video bursts NEVER block mouse/ACK/ping!
        client.settimeout(2.0)
        upstream.settimeout(2.0)
        stop = threading.Event()

        def _pump(src: socket.socket, dst: socket.socket) -> None:
            buf = bytearray(65536)
            mv = memoryview(buf)
            try:
                while not stop.is_set():
                    try:
                        n = src.recv_into(mv)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if n <= 0:
                        break
                    if _TCP_QUICKACK and sys.platform.startswith("linux"):
                        try:
                            src.setsockopt(socket.IPPROTO_TCP, _TCP_QUICKACK, 1)
                        except Exception:
                            pass
                    if not _sendall_resilient(dst, mv[:n], max_wait_s=12.0):
                        break
            finally:
                stop.set()
                try:
                    dst.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        t_up = threading.Thread(target=_pump, args=(upstream, client), name="chimera-ws-splice-dn", daemon=True)
        t_dn = threading.Thread(target=_pump, args=(client, upstream), name="chimera-ws-splice-up", daemon=True)
        t_up.start()
        t_dn.start()
        t_up.join()
        t_dn.join(timeout=1.5)
    except OSError:
        pass
    finally:
        try:
            upstream.close()
        except Exception:
            pass
