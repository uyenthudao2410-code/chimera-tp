"""CHIMERA Windows Pre-Login Remote Bridge (Boot-to-Logon Live Screen & Input via SYSTEM Helper).

Solves the Windows S5 cold-boot / post-reboot Pre-Login gap:
  When Windows boots or restarts, no interactive user is logged in yet, so the user-session
  `ChimeraHyperDashboard` daemon (`127.0.0.1:9780`) has not started (`AtLogon`).
  This lightweight, strictly scoped bridge runs inside `ChimeraLockUacHelper` (`NT AUTHORITY\\SYSTEM`
  in active console Session 1) ONLY while `127.0.0.1:9780` is NOT listening:

  1. Binds loopback HTTP/WS server on `127.0.0.1:9798` (NEVER binds `9780`, so zero race when
     `ChimeraHyperDashboard` launches immediately after user login!).
  2. Connects a reverse-only `PhantomTunnelClient` (`forwards={}`, `allowed_reverse_ports=[9780]`,
     mapping reverse port `9780 -> 127.0.0.1:9798`) to the configured hub (`svhome:9780` / UDP `9710`)
     using the owner's `peer.secret`.
  3. Streams real-time `WinSta0\\Winlogon` frames (`0x54` binary WebSocket tiles + `/remote/frame.jpg`
     + `/remote/roi` + `/remote/stream`) and injects mouse/keyboard/Ctrl+Alt+Del/Unlock directly into
     `LogonUI.exe` via `SecureDesktopServer` (SYSTEM thread attached to `OpenInputDesktop`).
  4. Strict security boundary: runs as SYSTEM, therefore REQUIRES `X-Chimera-Peer-Auth` matching
     `peer.secret` on every endpoint (except read-only `/.well-known/chimera.json`) and strictly
     FORBIDS shell commands (`run_intent`), process kill, file access, or clipboard exfiltration.
  5. Automatic handoff: polls `127.0.0.1:9780` every 1.0s; the instant the user logs in and
     `ChimeraHyperDashboard` listens on `9780`, this bridge immediately closes its PHANTOM client
     and port `9798` server so the full user daemon takes over `svhome:9790` cleanly.
"""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any
import urllib.parse
import zlib

from .remote_ws import _tune_realtime_socket, ws_accept_key, ws_recv_frame, ws_send_frame

DEFAULT_PRELOGIN_BRIDGE_PORT = 9798
DEFAULT_USER_DAEMON_PORT = 9780
_BTN_NAMES = ("left", "middle", "right")

_ALLOWED_PRELOGIN_RC_OPS = frozenset({
    "display_status",
    "monitors",
    "smart_context",
    "windows",
    "secure_desktop_status",
    "vdisplay_status",
    "net_doctor",
    "ui_action",
    "ui_action_batch",
    "send_sas",
    "wake_lockscreen",
})


def _read_json_bom_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="ignore")
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def is_tcp_port_open(host: str, port: int, timeout_s: float = 0.25) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout_s)
    try:
        return s.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def discover_owner_bridge_settings(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve owner's peer.secret and hub (`svhome`) PHANTOM endpoint from user config dirs."""
    c = dict(cfg or {})
    candidates_home: list[Path] = []
    for k in ("owner_home",):
        v = str(c.get(k) or "").strip()
        if v:
            candidates_home.append(Path(v))
    owner_user = str(c.get("owner_user") or "").strip()
    if owner_user and os.name == "nt":
        uname = owner_user.split("\\")[-1].strip()
        if uname:
            candidates_home.append(Path(f"C:\\Users\\{uname}"))
    if os.name == "nt":
        candidates_home.append(Path(r"C:\Users\Admin"))
    else:
        candidates_home.append(Path.home())

    chimera_dir: Path | None = None
    explicit_cdir = str(c.get("owner_chimera_dir") or "").strip()
    if explicit_cdir and Path(explicit_cdir).is_dir():
        chimera_dir = Path(explicit_cdir)
    else:
        for h in candidates_home:
            d = h / ".chimera"
            if (d / "peer.secret").is_file() or (d / "topology.json").is_file():
                chimera_dir = d
                break

    ops_dir: Path | None = None
    explicit_odir = str(c.get("owner_ops_dir") or "").strip()
    if explicit_odir and Path(explicit_odir).is_dir():
        ops_dir = Path(explicit_odir)
    elif chimera_dir is not None and (chimera_dir.parent / ".chimera_ops").is_dir():
        ops_dir = chimera_dir.parent / ".chimera_ops"
    else:
        for h in candidates_home:
            d = h / ".chimera_ops"
            if (d / "config.json").is_file():
                ops_dir = d
                break

    peer_secret = str(c.get("peer_secret") or "").strip()
    if not peer_secret and chimera_dir is not None:
        sec_p = chimera_dir / "peer.secret"
        if sec_p.is_file():
            try:
                peer_secret = sec_p.read_text(encoding="utf-8-sig", errors="ignore").strip()
            except Exception:
                pass

    ops_cfg = _read_json_bom_safe(ops_dir / "config.json") if ops_dir is not None else {}
    topo_cfg = _read_json_bom_safe(chimera_dir / "topology.json") if chimera_dir is not None else {}

    node_name = str(
        c.get("node_name")
        or ops_cfg.get("node_name")
        or topo_cfg.get("node_name")
        or "win-desktop"
    ).strip()

    peer_udp_ip = str(c.get("peer_udp_ip") or ops_cfg.get("peer_ipv4") or "").strip()
    peer_dash_port = int(ops_cfg.get("peer_dashboard_port") or 9780)
    peer_fallback_port = int(c.get("peer_fallback_port") or ops_cfg.get("phantom_fallback_port") or 9710)
    peer_http_base = str(c.get("peer_http_base") or "").strip().rstrip("/")

    if not peer_udp_ip or not peer_http_base:
        peers_map = topo_cfg.get("peers")
        if isinstance(peers_map, dict):
            for pinfo in peers_map.values():
                if not isinstance(pinfo, dict):
                    continue
                if str(pinfo.get("role") or "").lower() == "hub" or str(pinfo.get("name") or "").lower() == "svhome":
                    ts_ip = str(pinfo.get("tailscale_ip") or "").strip()
                    if not peer_udp_ip and ts_ip:
                        peer_udp_ip = ts_ip
                    if not peer_http_base:
                        for ep in (pinfo.get("endpoints") or []):
                            ep_s = str(ep or "").strip().rstrip("/")
                            if ep_s.startswith("http://") and "127.0.0.1" not in ep_s and "localhost" not in ep_s:
                                peer_http_base = ep_s
                                break
                    break

    if not peer_http_base and peer_udp_ip:
        peer_http_base = f"http://{peer_udp_ip}:{peer_dash_port}"

    bridge_port = int(c.get("prelogin_port") or DEFAULT_PRELOGIN_BRIDGE_PORT)
    daemon_port = int(c.get("daemon_port") or DEFAULT_USER_DAEMON_PORT)
    return {
        "node_name": node_name,
        "peer_secret": peer_secret,
        "peer_http_base": peer_http_base,
        "peer_udp_ip": peer_udp_ip,
        "peer_fallback_port": peer_fallback_port,
        "bridge_port": bridge_port,
        "daemon_port": daemon_port,
        "owner_chimera_dir": str(chimera_dir) if chimera_dir else "",
        "owner_ops_dir": str(ops_dir) if ops_dir else "",
    }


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
        max(-32768, min(32767, int(mon_left))),
        max(-32768, min(32767, int(mon_top))),
        mon_w & 0xFFFF,
        mon_h & 0xFFFF,
        max(-32768, min(32767, int(cur_x))),
        max(-32768, min(32767, int(cur_y))),
        max(1, min(255, int(mon_count))),
        len(tiles) & 0xFF,
    )
    parts = [hdr]
    for rx, ry, rw, rh, jpg in tiles:
        parts.append(struct.pack(">HHHHI", rx & 0xFFFF, ry & 0xFFFF, rw & 0xFFFF, rh & 0xFFFF, len(jpg)))
        parts.append(jpg)
    return b"".join(parts)


def _encode_cursor_packet(cur_x: int, cur_y: int, mon_count: int, shape_flags: int = 0) -> bytes:
    return struct.pack(
        ">BhhBB",
        0x43,
        max(-32768, min(32767, int(cur_x))),
        max(-32768, min(32767, int(cur_y))),
        max(1, min(255, int(mon_count))),
        shape_flags & 0xFF,
    )


def _diff_bands(curr: bytes, prev: bytes, w: int, h: int, bands: int = 12) -> list[tuple[int, int, int, int]]:
    row_bytes = w * 4
    bh = max(16, (h + bands - 1) // bands)
    dirty: list[list[int]] = []
    y = 0
    while y < h:
        y2 = min(h, y + bh)
        off1 = y * row_bytes
        off2 = y2 * row_bytes
        if curr[off1:off2] != prev[off1:off2]:
            if dirty and dirty[-1][1] >= y:
                dirty[-1][1] = y2
            else:
                dirty.append([y, y2])
        y = y2
    return [(0, r[0], w, r[1] - r[0]) for r in dirty]


class PreLoginHttpServer:
    """Loopback-only authenticated HTTP + RFC 6455 Binary WS server backed by SecureDesktopServer."""

    def __init__(
        self,
        *,
        sd_server: Any,
        peer_secret: str,
        node_name: str = "win-desktop",
        host: str = "127.0.0.1",
        port: int = DEFAULT_PRELOGIN_BRIDGE_PORT,
    ) -> None:
        self.sd_server = sd_server
        self.peer_secret = str(peer_secret or "").strip()
        self.node_name = str(node_name or "win-desktop").strip()
        self.host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
        self.port = int(port)
        self.started_at = time.time()
        self._httpd: ThreadingHTTPServer | None = None
        self._thr: threading.Thread | None = None
        self._stop = threading.Event()

    def _call_sd(self, cmd: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any], bytes]:
        return self.sd_server.handle_request(
            {"cmd": cmd, "token": self.sd_server.token, "params": params or {}}
        )

    def _auth_ok(self, headers: Any) -> bool:
        if not self.peer_secret:
            return False
        presented = str(headers.get("X-Chimera-Peer-Auth") or "").strip()
        if not presented:
            return False
        return hmac.compare_digest(presented.encode("utf-8"), self.peer_secret.encode("utf-8"))

    def _handle_remote_control(self, op: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        act = str(op or body.get("op") or "").strip().lower()
        if act not in _ALLOWED_PRELOGIN_RC_OPS:
            return 403, {
                "ok": False,
                "error": f"prelogin_bridge_op_restricted:{act}",
                "prelogin_bridge": True,
            }
        if act in ("ui_action", "send_sas", "wake_lockscreen"):
            if act == "ui_action" and isinstance(body.get("batch"), list):
                hdr, _ = self._call_sd("ui_action_batch", {"events": body["batch"]})
                return 200, hdr
            params = dict(body)
            params["op"] = act if act != "ui_action" else str(body.get("ui_op") or body.get("action_op") or "")
            hdr, _ = self._call_sd("ui_action", params)
            return 200, hdr
        if act == "ui_action_batch":
            hdr, _ = self._call_sd("ui_action_batch", {"events": list(body.get("events") or body.get("batch") or [])})
            return 200, hdr
        if act == "secure_desktop_status":
            st, _ = self._call_sd("status")
            return 200, {
                "ok": True,
                "os": "windows",
                "prelogin_bridge": True,
                "daemon_is_system": bool(st.get("is_system")),
                "session_id": st.get("session_id"),
                "active_console_session_id": st.get("active_console_session_id"),
                "session_locked": True,
                "input_desktop": str(st.get("input_desktop") or "Winlogon"),
                "sas_enabled": bool(st.get("sas_enabled")),
                "helper_configured": True,
                "helper_live": True,
                "helper_system": bool(st.get("is_system")),
                "helper_pid": st.get("pid"),
            }
        if act in ("display_status", "monitors"):
            hdr, _ = self._call_sd("capture_frame", {"monitor": 1, "max_width": 320, "quality": 40, "draw_cursor": False})
            mon_w = int(hdr.get("mon_w") or 1920)
            mon_h = int(hdr.get("mon_h") or 1080)
            mon_l = int(hdr.get("left") or 0)
            mon_t = int(hdr.get("top") or 0)
            mon_cnt = max(1, int(hdr.get("monitors") or 1))
            if act == "monitors":
                mons = [{"index": i + 1, "left": mon_l, "top": mon_t, "width": mon_w, "height": mon_h, "primary": i == 0} for i in range(mon_cnt)]
                return 200, {"ok": True, "monitors": mons, "prelogin_bridge": True}
            return 200, {
                "ok": True,
                "os": "windows",
                "monitor_count": mon_cnt,
                "virtual_width": mon_w,
                "virtual_height": mon_h,
                "virtual_display_detected": False,
                "displays": [{"device": r"\\.\DISPLAY1", "adapter": "Winlogon Secure Desktop", "active": True, "primary": True}],
                "prelogin_bridge": True,
            }
        if act == "smart_context":
            return 200, {
                "ok": True,
                "hwnd": 0,
                "process": "LogonUI.exe",
                "title": "Windows Login (Pre-Login Bridge)",
                "profile": "desktop",
                "rect": {"left": 0, "top": 0, "width": 1920, "height": 1080},
                "elements": [],
                "mobile_fit_active": False,
                "prelogin_bridge": True,
            }
        if act == "windows":
            return 200, {
                "ok": True,
                "os": "windows",
                "foreground_hwnd": 0,
                "total": 1,
                "windows": [{
                    "hwnd": 0,
                    "pid": 0,
                    "process": "LogonUI.exe",
                    "title": "Windows Sign-in Screen (Pre-Login Bridge)",
                    "rss_mb": 0.0,
                    "rect": {"left": 0, "top": 0, "width": 1920, "height": 1080},
                    "minimized": False,
                    "focused": True,
                    "protected": True,
                }],
                "prelogin_bridge": True,
            }
        if act == "vdisplay_status":
            st, _ = self._call_sd("status")
            return 200, {
                "ok": True,
                "platform": "windows",
                "active": False,
                "vdd_installed": False,
                "uac_helper_ready": True,
                "uac_helper_task": True,
                "uac_helper_live": True,
                "uac_helper_system": bool(st.get("is_system")),
                "session_locked": True,
                "input_desktop": str(st.get("input_desktop") or "Winlogon"),
                "sas_enabled": bool(st.get("sas_enabled")),
                "prelogin_bridge": True,
            }
        if act == "net_doctor":
            st, _ = self._call_sd("status")
            return 200, {
                "ok": True,
                "op": "net_doctor",
                "host": self.node_name,
                "os": "windows",
                "prelogin_bridge": True,
                "encoders": {"h264": "prelogin_tile_ws", "hevc": "prelogin_bridge"},
                "tailscale": {"available": True, "peers": []},
                "nic_power_warnings": [],
                "vdisplay": {
                    "vdd_installed": False,
                    "uac_helper_ready": True,
                    "uac_helper_live": True,
                    "uac_helper_system": bool(st.get("is_system")),
                    "session_locked": True,
                    "input_desktop": str(st.get("input_desktop") or "Winlogon"),
                    "sas_enabled": bool(st.get("sas_enabled")),
                },
                "elapsed_ms": 1.0,
            }
        return 403, {"ok": False, "error": f"prelogin_bridge_op_restricted:{act}"}

    def _serve_ws(self, handler: BaseHTTPRequestHandler, qs: dict[str, list[str]]) -> None:
        ws_key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
        if not ws_key:
            self._send_json(handler, 400, {"ok": False, "error": "missing_ws_key"})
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
        stop_ev = threading.Event()
        cfg_box: dict[str, Any] = {
            "monitor": int((qs.get("monitor") or ["1"])[0] or "1"),
            "max_width": max(480, min(1920, int((qs.get("w") or ["1280"])[0] or "1280"))),
            "quality": max(35, min(92, int((qs.get("q") or ["78"])[0] or "78"))),
            "fps": max(5.0, min(25.0, float((qs.get("fps") or ["16"])[0] or "16"))),
            "cursor": (qs.get("cursor") or ["0"])[0].strip() == "1",
            "force_full": True,
        }
        ack_state: dict[str, int] = {"ack_seq": 0}

        def _schedule_caret_probe() -> None:
            def _probe() -> None:
                if stop_ev.is_set() or self._stop.is_set():
                    return
                try:
                    ci, _ = self._call_sd("cursor_info")
                    code = b"\x45\x02" if ci.get("is_text") else b"\x45\x00"
                    ws_send_frame(sock, 0x2, code, send_lock)
                except Exception:
                    pass

            t = threading.Timer(0.08, _probe)
            t.daemon = True
            t.start()

        def _push_loop() -> None:
            seq = 0
            prev_raw: bytes | None = None
            prev_dims: tuple[int, int] = (0, 0)
            last_sent_ts = 0.0
            last_cur = (-99999, -99999)
            try:
                from PIL import Image  # type: ignore

                has_pil = True
            except Exception:
                has_pil = False
            try:
                while not stop_ev.is_set() and not self._stop.is_set():
                    t0 = time.monotonic()
                    if seq > 0 and ((seq - int(ack_state.get("ack_seq", 0))) & 0xFFFF) > 3:
                        if (t0 - last_sent_ts) < 0.45:
                            time.sleep(0.015)
                            continue
                    mon_i = int(cfg_box.get("monitor", 1))
                    max_w = max(480, min(1920, int(cfg_box.get("max_width", 1280))))
                    q = max(35, min(92, int(cfg_box.get("quality", 78))))
                    fps = max(5.0, min(20.0, float(cfg_box.get("fps", 15.0))))
                    force_full = bool(cfg_box.pop("force_full", False))

                    if has_pil:
                        hdr, raw = self._call_sd(
                            "capture_frame",
                            {"monitor": mon_i, "max_width": max_w, "draw_cursor": False, "raw_bgra": True},
                        )
                        if not hdr.get("ok") or not raw:
                            time.sleep(0.15)
                            continue
                        fw = int(hdr.get("width") or max_w)
                        fh = int(hdr.get("height") or 1)
                        ml = int(hdr.get("left") or 0)
                        mt = int(hdr.get("top") or 0)
                        mw = int(hdr.get("mon_w") or fw)
                        mh = int(hdr.get("mon_h") or fh)
                        mc = int(hdr.get("monitors") or 1)
                        cx = int(hdr.get("cur_x") or 0)
                        cy = int(hdr.get("cur_y") or 0)

                        if force_full or prev_raw is None or prev_dims != (fw, fh) or len(raw) != len(prev_raw):
                            rects = [(0, 0, fw, fh)]
                            force_full = True
                        else:
                            rects = _diff_bands(raw, prev_raw, fw, fh, bands=12)
                        prev_raw = raw
                        prev_dims = (fw, fh)

                        now = time.monotonic()
                        if not rects:
                            if (now - last_sent_ts) >= 2.0:
                                rects = [(0, 0, fw, fh)]
                                force_full = True
                            else:
                                if (cx, cy) != last_cur:
                                    last_cur = (cx, cy)
                                    ws_send_frame(sock, 0x2, _encode_cursor_packet(cx, cy, mc), send_lock)
                                dt = time.monotonic() - t0
                                inv = 1.0 / fps
                                if dt < inv:
                                    time.sleep(inv - dt)
                                continue

                        img = Image.frombuffer("RGB", (fw, fh), raw, "raw", "BGRX", 0, 1)
                        tiles: list[tuple[int, int, int, int, bytes]] = []
                        sub = 0 if q >= 84 else 1
                        for rx, ry, rw, rh in rects:
                            crop = img if (rx == 0 and ry == 0 and rw == fw and rh == fh) else img.crop((rx, ry, rx + rw, ry + rh))
                            bio = io.BytesIO()
                            crop.save(bio, format="JPEG", quality=q, subsampling=sub)
                            tiles.append((rx, ry, rw, rh, bio.getvalue()))
                        seq = (seq + 1) & 0xFFFF
                        last_sent_ts = now
                        last_cur = (cx, cy)
                        pkt = _encode_tile_packet(
                            seq=seq,
                            flags=0x03 if force_full else 0x02,
                            full_w=fw,
                            full_h=fh,
                            mon_left=ml,
                            mon_top=mt,
                            mon_w=mw,
                            mon_h=mh,
                            cur_x=cx,
                            cur_y=cy,
                            mon_count=mc,
                            tiles=tiles,
                        )
                        if not ws_send_frame(sock, 0x2, pkt, send_lock):
                            break
                    else:
                        hdr, jpg = self._call_sd(
                            "capture_frame",
                            {"monitor": mon_i, "max_width": max_w, "quality": q, "draw_cursor": False, "raw_bgra": False},
                        )
                        if not hdr.get("ok") or not jpg:
                            time.sleep(0.15)
                            continue
                        fw = int(hdr.get("width") or max_w)
                        fh = int(hdr.get("height") or 1)
                        seq = (seq + 1) & 0xFFFF
                        last_sent_ts = time.monotonic()
                        pkt = _encode_tile_packet(
                            seq=seq,
                            flags=0x03,
                            full_w=fw,
                            full_h=fh,
                            mon_left=int(hdr.get("left") or 0),
                            mon_top=int(hdr.get("top") or 0),
                            mon_w=int(hdr.get("mon_w") or fw),
                            mon_h=int(hdr.get("mon_h") or fh),
                            cur_x=int(hdr.get("cur_x") or 0),
                            cur_y=int(hdr.get("cur_y") or 0),
                            mon_count=int(hdr.get("monitors") or 1),
                            tiles=[(0, 0, fw, fh, jpg)],
                        )
                        if not ws_send_frame(sock, 0x2, pkt, send_lock):
                            break

                    dt = time.monotonic() - t0
                    inv = 1.0 / fps
                    if dt < inv:
                        time.sleep(inv - dt)
            finally:
                stop_ev.set()

        pusher = threading.Thread(target=_push_loop, name="chimera-prelogin-ws-push", daemon=True)
        pusher.start()
        try:
            while not stop_ev.is_set() and not self._stop.is_set():
                frame = ws_recv_frame(sock, stop_event=stop_ev)
                if frame is None:
                    break
                op, payload = frame
                if op == 0x8:
                    ws_send_frame(sock, 0x8, b"", send_lock)
                    break
                if op == 0x9:
                    ws_send_frame(sock, 0xA, payload, send_lock)
                    continue
                if op == 0xA or not payload:
                    continue
                if op not in (0x1, 0x2):
                    continue
                tag = payload[0]
                if tag == 0x01 and len(payload) >= 5:
                    _, x, y = struct.unpack_from(">Bhh", payload, 0)
                    self._call_sd("ui_action", {"op": "move", "x": x, "y": y})
                elif tag == 0x02 and len(payload) >= 7:
                    _, bi, dn, x, y = struct.unpack_from(">BBBhh", payload, 0)
                    bn = _BTN_NAMES[bi] if bi < 3 else "left"
                    self._call_sd("ui_action", {"op": "mouse_down" if dn else "mouse_up", "x": x, "y": y, "button": bn})
                    if bn == "left" and not dn:
                        _schedule_caret_probe()
                elif tag == 0x03 and len(payload) >= 7:
                    _, bi, dbl, x, y = struct.unpack_from(">BBBhh", payload, 0)
                    bn = _BTN_NAMES[bi] if bi < 3 else "left"
                    self._call_sd("ui_action", {"op": "click", "x": x, "y": y, "button": bn, "double": bool(dbl)})
                    if bn == "left":
                        _schedule_caret_probe()
                elif tag == 0x04 and len(payload) >= 9:
                    _, dx, dy, x, y = struct.unpack_from(">Bhhhh", payload, 0)
                    self._call_sd(
                        "ui_action",
                        {"op": "scroll", "delta": dy, "hdelta": dx, "x": x, "y": y, "use_current": (x == -32768 and y == -32768)},
                    )
                elif tag == 0x12 and len(payload) >= 9:
                    ws_send_frame(sock, 0x2, b"\x13" + payload[1:9], send_lock)
                elif tag == 0x14 and len(payload) >= 3:
                    _, ack_seq = struct.unpack_from(">BH", payload, 0)
                    ack_state["ack_seq"] = ack_seq
                elif tag == 0x15:
                    cfg_box["force_full"] = True
                elif tag == 0x16 and len(payload) >= 10:
                    _, rx, ry, rw, rh, _ff = struct.unpack_from(">BhhHHB", payload, 0)
                    hdr_r, body_r = self._call_sd("capture_frame", {"roi": [rx, ry, rw, rh], "quality": 92, "draw_cursor": False})
                    if hdr_r.get("ok") and body_r:
                        pkt_r = struct.pack(
                            ">BhhHHB",
                            0x49,
                            int(hdr_r.get("left", rx)),
                            int(hdr_r.get("top", ry)),
                            int(hdr_r.get("width", rw)),
                            int(hdr_r.get("height", rh)),
                            int(hdr_r.get("fmt") or 2),
                        ) + body_r
                        ws_send_frame(sock, 0x2, pkt_r, send_lock)
                elif tag == 0x10 and len(payload) > 1:
                    try:
                        obj = json.loads(payload[1:].decode("utf-8"))
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        self._call_sd("ui_action", obj)
                elif tag == 0x11 and len(payload) > 1:
                    try:
                        obj = json.loads(payload[1:].decode("utf-8"))
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        for k in ("monitor", "max_width", "quality", "fps", "cursor"):
                            if k in obj:
                                cfg_box[k] = obj[k]
                        if obj.get("force_full"):
                            cfg_box["force_full"] = True
        finally:
            stop_ev.set()
            pusher.join(timeout=1.5)

    @staticmethod
    def _send_json(handler: BaseHTTPRequestHandler, code: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    @staticmethod
    def _send_bytes(
        handler: BaseHTTPRequestHandler,
        code: int,
        ctype: str,
        body: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        handler.send_response(code)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            handler.send_header(k, v)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def _make_handler_cls(self) -> type[BaseHTTPRequestHandler]:
        bridge = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def _read_json_body(self) -> dict[str, Any]:
                clen = int(self.headers.get("Content-Length") or "0")
                if clen <= 0 or clen > 2 * 1024 * 1024:
                    return {}
                raw = self.rfile.read(clen)
                if not raw.strip():
                    return {}
                obj = json.loads(raw.decode("utf-8", "replace"))
                return obj if isinstance(obj, dict) else {}

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/.well-known/chimera.json":
                    st, _ = bridge._call_sd("status")
                    bridge._send_json(
                        self,
                        200,
                        {
                            "ok": True,
                            "schema": "chimera.capabilities.v1",
                            "version": "18.0.0",
                            "node_name": bridge.node_name,
                            "role": "prelogin_bridge",
                            "os": "windows",
                            "pid": os.getpid(),
                            "prelogin_bridge": True,
                            "session_locked": True,
                            "input_desktop": str(st.get("input_desktop") or "Winlogon"),
                            "helper_system": bool(st.get("is_system")),
                            "sas_enabled": bool(st.get("sas_enabled")),
                        },
                    )
                    return

                if not bridge._auth_ok(self.headers):
                    bridge._send_json(self, 401, {"ok": False, "error": "unauthorized_prelogin_bridge"})
                    return

                if path == "/remote/rtc/status":
                    bridge._send_json(self, 200, {"ok": True, "available": False, "prelogin_bridge": True})
                    return

                if path == "/remote/ws":
                    bridge._serve_ws(self, qs)
                    return

                if path == "/remote/audio-ws":
                    bridge._send_json(self, 503, {"ok": False, "error": "audio_unavailable_in_prelogin"})
                    return

                if path == "/remote/frame.jpg":
                    mon_i = int((qs.get("monitor") or ["1"])[0] or "1")
                    w_i = max(320, min(1920, int((qs.get("w") or ["1280"])[0] or "1280")))
                    q_i = max(25, min(95, int((qs.get("q") or ["80"])[0] or "80")))
                    draw_cur = (qs.get("cursor") or ["1"])[0].strip() != "0"
                    prev_sig = (qs.get("prev") or [""])[0].strip()
                    hdr, body = bridge._call_sd(
                        "capture_frame",
                        {"monitor": mon_i, "max_width": w_i, "quality": q_i, "draw_cursor": draw_cur, "raw_bgra": False},
                    )
                    if not hdr.get("ok"):
                        bridge._send_json(self, 500, hdr)
                        return
                    sig = f"{int(hdr.get('hash') or 0):08x}-{hdr.get('width', w_i)}x{hdr.get('height', 1)}-pl"
                    xh = {
                        "X-Chimera-Rect": str(hdr.get("rect") or "0,0,1920,1080"),
                        "X-Chimera-Cursor": str(hdr.get("cursor") or "0,0"),
                        "X-Chimera-Monitors": str(hdr.get("monitors") or 1),
                        "X-Chimera-Capture-Ms": str(hdr.get("capture_ms") or 0),
                        "X-Chimera-Sig": sig,
                    }
                    if prev_sig and prev_sig == sig:
                        self.send_response(204)
                        for k, v in xh.items():
                            self.send_header(k, v)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    bridge._send_bytes(self, 200, str(hdr.get("mime") or "image/jpeg"), body, extra_headers=xh)
                    return

                if path == "/remote/roi":
                    rx = int((qs.get("x") or ["0"])[0] or "0")
                    ry = int((qs.get("y") or ["0"])[0] or "0")
                    rw = max(32, min(2560, int((qs.get("w") or ["640"])[0] or "640")))
                    rh = max(32, min(1600, int((qs.get("h") or ["480"])[0] or "480")))
                    prev_h = int((qs.get("prev") or ["0"])[0] or "0") & 0xFFFFFFFF
                    hdr, body = bridge._call_sd(
                        "capture_frame",
                        {"roi": [rx, ry, rw, rh], "quality": 92, "prev_hash": prev_h, "draw_cursor": False},
                    )
                    if not hdr.get("ok"):
                        bridge._send_json(self, 500, hdr)
                        return
                    xh = {
                        "X-Chimera-Roi-Box": f"{hdr.get('left', rx)},{hdr.get('top', ry)},{hdr.get('width', rw)},{hdr.get('height', rh)}",
                        "X-Chimera-Roi-Hash": str(hdr.get("hash") or 0),
                        "X-Chimera-Roi-Fmt": str(hdr.get("fmt") or 2),
                    }
                    if hdr.get("unchanged") or not body:
                        self.send_response(204)
                        for k, v in xh.items():
                            self.send_header(k, v)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    bridge._send_bytes(self, 200, str(hdr.get("mime") or "image/png"), body, extra_headers=xh)
                    return

                if path == "/remote/stream":
                    mon_i = int((qs.get("monitor") or ["1"])[0] or "1")
                    w_i = max(320, min(1920, int((qs.get("w") or ["1280"])[0] or "1280")))
                    q_i = max(25, min(92, int((qs.get("q") or ["76"])[0] or "76")))
                    fps_f = max(2.0, min(15.0, float((qs.get("fps") or ["10"])[0] or "10")))
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=chimeraframe")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.send_header("X-Accel-Buffering", "no")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    interval = 1.0 / fps_f
                    try:
                        while not bridge._stop.is_set():
                            t0 = time.monotonic()
                            hdr, jpg = bridge._call_sd(
                                "capture_frame",
                                {"monitor": mon_i, "max_width": w_i, "quality": q_i, "draw_cursor": True, "raw_bgra": False},
                            )
                            if hdr.get("ok") and jpg:
                                part = (
                                    b"--chimeraframe\r\n"
                                    b"Content-Type: image/jpeg\r\n"
                                    + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                                    + jpg
                                    + b"\r\n"
                                )
                                self.wfile.write(part)
                                self.wfile.flush()
                            dt = time.monotonic() - t0
                            if dt < interval:
                                time.sleep(interval - dt)
                    except OSError:
                        pass
                    return

                bridge._send_json(self, 404, {"ok": False, "error": f"not_found:{path}"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path

                if not bridge._auth_ok(self.headers):
                    bridge._send_json(self, 401, {"ok": False, "error": "unauthorized_prelogin_bridge"})
                    return

                try:
                    body = self._read_json_body()
                except Exception:
                    bridge._send_json(self, 400, {"ok": False, "error": "invalid_json"})
                    return

                if path == "/remote/rtc/offer":
                    # Return 200 with ok=False so mobile UI immediately falls back to /remote/ws
                    # without permanently blacklisting WebRTC once the user logs in!
                    bridge._send_json(
                        self,
                        200,
                        {"ok": False, "error": "prelogin_bridge_ws", "prelogin_bridge": True},
                    )
                    return

                if path == "/remote/input":
                    if isinstance(body.get("batch"), list):
                        hdr, _ = bridge._call_sd("ui_action_batch", {"events": body["batch"]})
                    else:
                        params = dict(body)
                        params["op"] = str(body.get("ui_op") or body.get("op") or "")
                        hdr, _ = bridge._call_sd("ui_action", params)
                    bridge._send_json(self, 200, hdr)
                    return

                if path == "/v1/topology/remote-power":
                    act = str(body.get("action") or "status").strip().lower()
                    if act != "status":
                        bridge._send_json(
                            self,
                            403,
                            {"ok": False, "error": f"prelogin_bridge_power_restricted:{act}", "prelogin_bridge": True},
                        )
                        return
                    st, _ = bridge._call_sd("status")
                    bridge._send_json(
                        self,
                        200,
                        {
                            "ok": True,
                            "action": "status",
                            "node_name": bridge.node_name,
                            "stage": "chimera_prelogin_ready",
                            "prelogin_bridge": True,
                            "session_locked": True,
                            "input_desktop": str(st.get("input_desktop") or "Winlogon"),
                            "helper_system": bool(st.get("is_system")),
                            "sas_enabled": bool(st.get("sas_enabled")),
                            "active_sessions": {"22": 0, "3389": 0},
                            "elastic_auto_sleep": False,
                            "user_idle_s": 0,
                        },
                    )
                    return

                if path == "/v1/topology/remote-control":
                    code, resp = bridge._handle_remote_control(str(body.get("op") or ""), body)
                    bridge._send_json(self, code, resp)
                    return

                bridge._send_json(self, 404, {"ok": False, "error": f"not_found:{path}"})

        return _Handler

    def start(self) -> int:
        if self._httpd is not None:
            return self.port
        self._stop.clear()
        ThreadingHTTPServer.allow_reuse_address = True
        srv = ThreadingHTTPServer((self.host, self.port), self._make_handler_cls())
        srv.daemon_threads = True
        self._httpd = srv
        self.port = int(srv.server_address[1])
        self._thr = threading.Thread(target=srv.serve_forever, name="chimera-prelogin-http", daemon=True)
        self._thr.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        srv = self._httpd
        self._httpd = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        thr = self._thr
        self._thr = None
        if thr is not None:
            try:
                thr.join(timeout=1.5)
            except Exception:
                pass


class PreLoginBridgeController:
    """Watchdog that activates PreLoginHttpServer + reverse PHANTOM ONLY when user daemon :9780 is down."""

    def __init__(
        self,
        *,
        sd_server: Any,
        settings: dict[str, Any],
        poll_interval_s: float = 1.0,
        down_debounce_ticks: int = 3,
        connect_phantom: bool = True,
        port_probe_fn: Any = None,
    ) -> None:
        self.sd_server = sd_server
        self.settings = dict(settings)
        self.poll_interval_s = max(0.1, float(poll_interval_s))
        self.down_debounce_ticks = max(1, int(down_debounce_ticks))
        self.connect_phantom = bool(connect_phantom)
        self._probe_fn = port_probe_fn or is_tcp_port_open
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._http: PreLoginHttpServer | None = None
        self._phantom: Any = None
        self._active = False
        self._thr: threading.Thread | None = None
        self._last_err = ""
        self._phantom_mode = "IDLE"

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "bridge_port": self._http.port if self._http is not None else int(self.settings.get("bridge_port") or DEFAULT_PRELOGIN_BRIDGE_PORT),
                "daemon_port": int(self.settings.get("daemon_port") or DEFAULT_USER_DAEMON_PORT),
                "phantom_mode": self._phantom_mode,
                "last_error": self._last_err,
            }

    def _activate_locked(self) -> None:
        if self._active:
            return
        secret = str(self.settings.get("peer_secret") or "").strip()
        if not secret:
            self._last_err = "missing_peer_secret"
            return
        bridge_port = int(self.settings.get("bridge_port") or DEFAULT_PRELOGIN_BRIDGE_PORT)
        node_name = str(self.settings.get("node_name") or "win-desktop")
        srv = PreLoginHttpServer(
            sd_server=self.sd_server,
            peer_secret=secret,
            node_name=node_name,
            host="127.0.0.1",
            port=bridge_port,
        )
        actual_port = srv.start()
        self._http = srv
        self._active = True
        self._last_err = ""

        if self.connect_phantom:
            peer_http = str(self.settings.get("peer_http_base") or "").strip()
            peer_udp = str(self.settings.get("peer_udp_ip") or "").strip()
            fb_port = int(self.settings.get("peer_fallback_port") or 9710)
            if peer_http and peer_udp:
                try:
                    os.environ["CHIMERA_PEER_SECRET"] = secret
                    from ..phantom_tunnel import PhantomTunnelClient

                    daemon_port = int(self.settings.get("daemon_port") or DEFAULT_USER_DAEMON_PORT)

                    class _PreLoginPhantomClient(PhantomTunnelClient):
                        def _local_destination(self, advertised_port: int) -> tuple[str, int]:
                            if int(advertised_port) == daemon_port:
                                return "127.0.0.1", actual_port
                            return super()._local_destination(advertised_port)

                    cli = _PreLoginPhantomClient(
                        peer_http_base=peer_http,
                        peer_udp_ip=peer_udp,
                        peer_fallback_port=fb_port,
                        forwards={},
                        local_test_mode=False,
                        allowed_reverse_ports=[daemon_port],
                        auto_reconnect=True,
                    ).start_listeners()
                    self._phantom = cli
                    self._phantom_mode = "CONNECTING"
                    threading.Thread(
                        target=self._connect_phantom_async,
                        args=(cli,),
                        name="chimera-prelogin-phantom",
                        daemon=True,
                    ).start()
                except Exception as exc:
                    self._last_err = f"phantom_init:{exc}"
                    self._phantom_mode = "ERROR"

    def _connect_phantom_async(self, cli: Any) -> None:
        while not self._stop.is_set():
            with self._lock:
                if self._phantom is not cli or not self._active:
                    return
            try:
                res = cli.connect()
                with self._lock:
                    if self._phantom is cli:
                        self._phantom_mode = str(res.get("mode") or "CONNECTED")
                        self._last_err = ""
                if res.get("connected"):
                    return
            except Exception as exc:
                with self._lock:
                    if self._phantom is cli:
                        self._last_err = f"phantom_connect:{exc}"
                        self._phantom_mode = "RETRYING"
            self._stop.wait(4.0)

    def _deactivate_locked(self) -> None:
        cli = self._phantom
        self._phantom = None
        srv = self._http
        self._http = None
        self._active = False
        self._phantom_mode = "YIELDED_TO_USER_DAEMON"
        if cli is not None:
            try:
                cli.close()
            except Exception:
                pass
        if srv is not None:
            try:
                srv.stop()
            except Exception:
                pass

    def _loop(self) -> None:
        daemon_port = int(self.settings.get("daemon_port") or DEFAULT_USER_DAEMON_PORT)
        # Immediate first check: if daemon is down right at boot, engage on tick 1 without waiting!
        down_streak = self.down_debounce_ticks - 1
        while not self._stop.is_set():
            daemon_up = bool(self._probe_fn("127.0.0.1", daemon_port))
            with self._lock:
                if daemon_up:
                    down_streak = 0
                    if self._active:
                        self._deactivate_locked()
                else:
                    down_streak += 1
                    if not self._active and down_streak >= self.down_debounce_ticks:
                        self._activate_locked()
            self._stop.wait(self.poll_interval_s)
        with self._lock:
            self._deactivate_locked()

    def start(self) -> "PreLoginBridgeController":
        if self._thr is not None:
            return self
        self._stop.clear()
        self._thr = threading.Thread(target=self._loop, name="chimera-prelogin-watchdog", daemon=True)
        self._thr.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        thr = self._thr
        self._thr = None
        if thr is not None:
            try:
                thr.join(timeout=2.5)
            except Exception:
                pass
        with self._lock:
            self._deactivate_locked()
