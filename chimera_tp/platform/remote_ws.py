"""Pure-Stdlib RFC 6455 Full-Duplex Binary WebSocket + Zero-Copy Socket Splice Hub.

Powers `/remote/ws` for CHIMERA Phantom-Stream v22:
- On Windows targets: runs two concurrent threads (120Hz binary input receiver + 30-60 FPS DXGI dirty-tile pusher).
- On hub (`svhome`): upgrades to the target peer with `X-Chimera-Peer-Auth` and splices the two raw TCP sockets
  directly via `selectors` with `TCP_NODELAY = 1` (< 0.5 ms overhead, ~0% CPU).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import selectors
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from typing import Any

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


def ws_send_frame(sock: socket.socket, opcode: int, payload: bytes, lock: threading.Lock) -> bool:
    n = len(payload)
    b0 = 0x80 | (opcode & 0x0F)
    if n < 126:
        hdr = struct.pack("!BB", b0, n)
    elif n < 65536:
        hdr = struct.pack("!BBH", b0, 126, n)
    else:
        hdr = struct.pack("!BBQ", b0, 127, n)
    wire = (hdr + payload) if payload else hdr
    try:
        with lock:
            sock.sendall(wire)
        return True
    except OSError:
        return False


def ws_recv_frame(
    sock: socket.socket,
    max_bytes: int = 2 * 1024 * 1024,
    stop_event: threading.Event | None = None,
) -> tuple[int, bytes] | None:
    """Read one complete RFC 6455 message (handling continuation frames & masking)."""
    msg_op = 0
    parts: list[bytes] = []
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
        if plen > max_bytes:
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
        parts.append(data)
        if fin:
            return msg_op, (b"".join(parts) if len(parts) > 1 else parts[0])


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
    ack_state: dict[str, int],
    sock: socket.socket,
    send_lock: threading.Lock,
    roi_state: dict[str, Any] | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    if not payload:
        return
    from . import remote_control as rc

    tag = payload[0]
    if tag == 0x01 and len(payload) >= 5:
        # 5-byte fire-and-forget MOVE: [0x01, x:i16, y:i16]
        _, x, y = struct.unpack_from(">Bhh", payload, 0)
        rc.ui_action(op="move", x=x, y=y)
        return
    if tag == 0x02 and len(payload) >= 7:
        # 7-byte BTN: [0x02, btn_idx, is_down, x:i16, y:i16]
        _, btn_i, is_down, x, y = struct.unpack_from(">BBBhh", payload, 0)
        btn = _BTN_NAMES[btn_i] if btn_i < 3 else "left"
        rc.ui_action(op=("mouse_down" if is_down else "mouse_up"), x=x, y=y, button=btn)
        if btn == "left" and not is_down:
            _schedule_text_focus_probe(sock, send_lock, stop_event)
        return
    if tag == 0x03 and len(payload) >= 7:
        # 7-byte CLICK: [0x03, btn_idx, is_dbl, x:i16, y:i16]
        _, btn_i, is_dbl, x, y = struct.unpack_from(">BBBhh", payload, 0)
        btn = _BTN_NAMES[btn_i] if btn_i < 3 else "left"
        rc.ui_action(op="click", x=x, y=y, button=btn, double=bool(is_dbl))
        if btn == "left":
            _schedule_text_focus_probe(sock, send_lock, stop_event)
        return
    if tag == 0x04 and len(payload) >= 9:
        # 9-byte SCROLL: [0x04, dx:i16, dy:i16, x:i16, y:i16]
        _, dx, dy, x, y = struct.unpack_from(">Bhhhh", payload, 0)
        rc.ui_action(op="scroll", delta=dy, hdelta=dx, x=x, y=y, use_current=(x == -32768 and y == -32768))
        return
    if tag == 0x14 and len(payload) >= 3:
        # 3-byte frame ACK: [0x14, seq:u16]
        _, ack_seq = struct.unpack_from(">BH", payload, 0)
        ack_state["ack_seq"] = ack_seq
        ack_state["ack_ts"] = time.monotonic()
        return
    if tag == 0x15:
        # 1-byte PLI (Picture Loss Indication): request immediate fresh IDR keyframe
        cfg_box["force_full"] = True
        ack_state["ack_ts"] = time.monotonic()
        return
    if tag == 0x16 and len(payload) >= 10:
        # 10-byte RETINA ROI SHARP request: [0x16, rx:i16, ry:i16, rw:u16, rh:u16, force:u8]
        _, rx, ry, rw, rh, force_f = struct.unpack_from(">BhhHHB", payload, 0)
        if roi_state is not None:
            with roi_state["lock"]:
                roi_state["req"] = (rx, ry, rw, rh, bool(force_f))
                roi_state["ev"].set()
        return
    if tag == 0x12 and len(payload) >= 9:
        # 9-byte PING: echo back with tag 0x13 for live RTT gauge
        ws_send_frame(sock, 0x2, b"\x13" + payload[1:9], send_lock)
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
    if tag == 0x11 and len(payload) > 1:
        # Dynamic stream config update without reconnecting WS
        try:
            obj = json.loads(payload[1:].decode("utf-8"))
        except Exception:
            return
        if isinstance(obj, dict):
            if "monitor" in obj:
                cfg_box["monitor"] = int(obj["monitor"])
            if "max_width" in obj:
                cfg_box["max_width"] = int(obj["max_width"])
            if "quality" in obj:
                cfg_box["quality"] = int(obj["quality"])
            if "fps" in obj:
                cfg_box["fps"] = float(obj["fps"])
            if "bitrate_kbps" in obj:
                cfg_box["bitrate_kbps"] = int(obj["bitrate_kbps"])
            if "cursor" in obj:
                cfg_box["cursor"] = bool(obj["cursor"])
            if obj.get("force_full"):
                cfg_box["force_full"] = True


def _serve_linux_ws_worker(sock: socket.socket, qs: dict[str, list[str]], send_lock: threading.Lock) -> None:
    """Spawn lazy on-demand Linux Wayland Mutter+PipeWire+H.264 worker (0 B permanent daemon RSS)."""
    codec = (qs.get("codec") or ["h264"])[0].strip().lower()
    mon_i = int((qs.get("monitor") or ["1"])[0] or "1")
    w_i = max(480, min(3840, int((qs.get("w") or ["1920"])[0] or "1920")))
    q_i = max(35, min(94, int((qs.get("q") or ["80"])[0] or "80")))
    fps_i = max(15, min(60, int(round(float((qs.get("fps") or ["60"])[0] or "60")))))
    br_k = max(800, min(14000, int((qs.get("br") or ["4500"])[0] or "4500")))
    cur_i = 1 if (qs.get("cursor") or ["0"])[0].strip() == "1" else 0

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
            "--cursor", str(cur_i),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        bufsize=0,
    )
    stop_event = threading.Event()
    in_lock = threading.Lock()

    def _read_exact_pipe(pipe: Any, n: int) -> bytes | None:
        out = bytearray()
        while len(out) < n:
            ch = pipe.read(n - len(out))
            if not ch:
                return None
            out.extend(ch)
        return bytes(out)

    def _out_bridge() -> None:
        try:
            assert proc.stdout is not None
            while not stop_event.is_set():
                hdr = _read_exact_pipe(proc.stdout, 4)
                if not hdr:
                    break
                plen = struct.unpack("!I", hdr)[0]
                if plen == 0 or plen > 4 * 1024 * 1024:
                    break
                pkt = _read_exact_pipe(proc.stdout, plen)
                if not pkt:
                    break
                if not ws_send_frame(sock, 0x2, pkt, send_lock):
                    break
        finally:
            stop_event.set()

    t_out = threading.Thread(target=_out_bridge, name="chimera-ws-linux-out", daemon=True)
    t_out.start()

    try:
        assert proc.stdin is not None
        while not stop_event.is_set():
            frame = ws_recv_frame(sock, stop_event=stop_event)
            if frame is None:
                break
            op, payload = frame
            if op == 0x8:
                ws_send_frame(sock, 0x8, b"", send_lock)
                break
            if op == 0x9:
                ws_send_frame(sock, 0xA, payload, send_lock)
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2) and payload:
                try:
                    with in_lock:
                        proc.stdin.write(struct.pack("!I", len(payload)))
                        proc.stdin.write(payload)
                        proc.stdin.flush()
                except OSError:
                    break
    finally:
        stop_event.set()
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        t_out.join(timeout=1.0)


def serve_local_ws(handler: Any, qs: dict[str, list[str]]) -> None:
    """Complete RFC 6455 handshake on Windows (DXGI/H.264) or Linux (Wayland PipeWire/H.264)."""
    ws_key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
    if not ws_key:
        handler._send_json(400, {"ok": False, "error": "missing_ws_key"})
        return

    accept = ws_accept_key(ws_key)
    sock: socket.socket = handler.connection
    _tune_realtime_socket(sock, sndbuf=262144)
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

    codec_q = (qs.get("codec") or ["tile"])[0].strip().lower()
    cfg_box: dict[str, Any] = {
        "monitor": int((qs.get("monitor") or ["1"])[0] or "1"),
        "max_width": max(480, min(3840, int((qs.get("w") or ["1920"])[0] or "1920"))),
        "quality": max(35, min(94, int((qs.get("q") or ["80"])[0] or "80"))),
        "fps": max(5.0, min(60.0, float((qs.get("fps") or ["60"])[0] or "60"))),
        "bitrate_kbps": max(800, min(14000, int((qs.get("br") or ["5000"])[0] or "5000"))),
        "cursor": (qs.get("cursor") or ["0"])[0].strip() == "1",
        "force_full": True,
    }
    ack_state: dict[str, int] = {"ack_seq": 0}
    stop_event = threading.Event()
    roi_state: dict[str, Any] = {"lock": threading.Lock(), "ev": threading.Event(), "req": None, "hash": 0, "box": None}

    def _roi_sharp_loop() -> None:
        from . import remote_control as rc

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
            if not ws_send_frame(sock, 0x2, pkt, send_lock):
                stop_event.set()
                break

    def _push_loop() -> None:
        from .dxgi_stream import stream_phantom_frames

        try:
            if codec_q == "h264":
                from .h264_stream import find_ffmpeg_exe, stream_windows_h264

                if find_ffmpeg_exe():
                    for pkt in stream_windows_h264(cfg_box, stop_event, ack_state):
                        if stop_event.is_set():
                            break
                        if not ws_send_frame(sock, 0x2, pkt, send_lock):
                            break
                    return
            for pkt in stream_phantom_frames(cfg_box, stop_event, ack_state):
                if stop_event.is_set():
                    break
                if not ws_send_frame(sock, 0x2, pkt, send_lock):
                    break
        except Exception:
            pass
        finally:
            stop_event.set()

    pusher = threading.Thread(target=_push_loop, name="chimera-ws-dxgi", daemon=True)
    roi_worker = threading.Thread(target=_roi_sharp_loop, name="chimera-ws-roi", daemon=True)
    pusher.start()
    roi_worker.start()

    try:
        while not stop_event.is_set():
            frame = ws_recv_frame(sock, stop_event=stop_event)
            if frame is None:
                break
            op, payload = frame
            if op == 0x8:  # Close
                ws_send_frame(sock, 0x8, b"", send_lock)
                break
            if op == 0x9:  # Ping -> Pong
                ws_send_frame(sock, 0xA, payload, send_lock)
                continue
            if op == 0xA:  # Pong
                continue
            if op in (0x1, 0x2):
                _handle_binary_input(payload, cfg_box, ack_state, sock, send_lock, roi_state=roi_state, stop_event=stop_event)
    finally:
        stop_event.set()
        roi_state["ev"].set()
        pusher.join(timeout=1.5)
        roi_worker.join(timeout=1.0)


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
                if not ws_send_frame(sock, 0x2, pkt, send_lock):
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
                ws_send_frame(sock, 0x8, b"", send_lock)
                break
            if op == 0x9:
                ws_send_frame(sock, 0xA, payload, send_lock)
    finally:
        stop_event.set()
        pusher.join(timeout=1.5)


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

    for ep in endpoints:
        u = urllib.parse.urlparse(str(ep).rstrip("/"))
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "https" else 80)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(6.0)
        try:
            s.connect((host, port))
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
    _tune_realtime_socket(client, sndbuf=262144)
    _tune_realtime_socket(upstream, sndbuf=262144)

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
                    try:
                        dst.sendall(mv[:n])
                    except OSError:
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
