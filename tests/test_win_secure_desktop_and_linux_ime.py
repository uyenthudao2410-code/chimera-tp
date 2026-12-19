"""Tests for Windows Secure Desktop SYSTEM Helper, Pre-Login Bridge, UTF-8 BOM tolerance, and Linux IME."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any
import urllib.error
import urllib.request

import pytest

from chimera_tp.platform import linux_remote_worker as lrw
from chimera_tp.platform import remote_control as rc
from chimera_tp.platform import remote_mobile_ui as rmui
from chimera_tp.platform import remote_ws as rws
from chimera_tp.platform import win_prelogin_bridge as wpb
from chimera_tp.platform import win_secure_desktop as wsd


def test_default_port_avoids_phantom_9789_and_tolerates_utf8_bom(tmp_path: Path) -> None:
    assert wsd.DEFAULT_HELPER_PORT == 9799
    assert wpb.DEFAULT_PRELOGIN_BRIDGE_PORT == 9798
    assert wsd.DEFAULT_HELPER_PORT != 9789

    # Simulate legacy PowerShell 5.1 UTF-8 BOM (EF BB BF) file
    bom_cfg = tmp_path / "secure_desktop_bom.json"
    raw = json.dumps({"port": 9799, "token": "c" * 64, "owner_home": r"C:\Users\Admin"}).encode("utf-8")
    bom_cfg.write_bytes(b"\xef\xbb\xbf" + raw)

    loaded = wsd.load_helper_config(bom_cfg)
    assert loaded["port"] == 9799
    assert loaded["token"] == "c" * 64
    assert loaded["owner_home"] == r"C:\Users\Admin"


def test_is_ctrl_alt_del_variants() -> None:
    assert wsd.is_ctrl_alt_del(["ctrl", "alt", "delete"]) is True
    assert wsd.is_ctrl_alt_del(["Control", "ALT", "del"]) is True
    assert wsd.is_ctrl_alt_del(["ctrl", "shift", "esc"]) is False
    assert wsd.is_ctrl_alt_del([]) is False


def test_secure_desktop_loopback_ipc_and_prelogin_bridge_http_ws(tmp_path: Path) -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    # Minimal valid 1x1 JPEG bytes for mock capture
    fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

    def _fake_ui_action(params: dict[str, Any]) -> dict[str, Any]:
        recorded.append(("ui_action", dict(params)))
        return {"ok": True, "op": params.get("op"), "desktop": "Winlogon", "via_system_helper": True}

    def _fake_capture(params: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        if params.get("raw_bgra"):
            w, h = 64, 48
            raw = b"\x20\x40\x60\xff" * (w * h)
            return {
                "ok": True, "desktop": "Winlogon", "locked": True,
                "left": 0, "top": 0, "mon_w": 1920, "mon_h": 1080, "monitors": 1,
                "width": w, "height": h, "cur_x": 100, "cur_y": 200,
                "hash": 777, "mime": "application/octet-stream", "fmt": 0, "bytes": len(raw),
            }, raw
        return {
            "ok": True, "desktop": "Winlogon", "locked": True,
            "rect": "0,0,1920,1080", "cursor": "100,200", "monitors": 1,
            "left": 0, "top": 0, "mon_w": 1920, "mon_h": 1080,
            "width": 320, "height": 180, "cur_x": 100, "cur_y": 200,
            "hash": 888, "mime": "image/jpeg", "fmt": 1, "bytes": len(fake_jpeg), "capture_ms": 3.2,
        }, fake_jpeg

    def _fake_cursor(_params: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "x": 100, "y": 200, "is_text": True, "desktop": "Winlogon"}

    sd_srv = wsd.SecureDesktopServer(
        host="127.0.0.1",
        port=0,
        token="a" * 64,
        handlers={
            "ui_action": _fake_ui_action,
            "capture_frame": _fake_capture,
            "cursor_info": _fake_cursor,
        },
    )
    peer_secret = "s" * 48
    bridge = wpb.PreLoginHttpServer(
        sd_server=sd_srv,
        peer_secret=peer_secret,
        node_name="win-desktop",
        host="127.0.0.1",
        port=0,
    )
    bport = bridge.start()
    base = f"http://127.0.0.1:{bport}"
    try:
        # 1) Public health beacon advertises prelogin_bridge=True
        with urllib.request.urlopen(f"{base}/.well-known/chimera.json", timeout=3) as r:
            beacon = json.loads(r.read().decode())
        assert beacon["ok"] is True and beacon["prelogin_bridge"] is True

        # 2) Unauthenticated requests to /remote/* and /v1/topology/* MUST be 401
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/remote/frame.jpg", timeout=3)
        assert exc_info.value.code == 401

        auth_hdr = {"X-Chimera-Peer-Auth": peer_secret, "Content-Type": "application/json"}

        # 3) Strict SYSTEM security boundary: run_intent MUST be 403 forbidden!
        req_deny = urllib.request.Request(
            f"{base}/v1/topology/remote-control",
            data=json.dumps({"op": "run_intent", "mode": "cmd", "prompt": "whoami"}).encode(),
            headers=auth_hdr,
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_deny:
            urllib.request.urlopen(req_deny, timeout=3)
        assert exc_deny.value.code == 403

        # 4) remote-power status returns chimera_prelogin_ready
        req_pow = urllib.request.Request(
            f"{base}/v1/topology/remote-power",
            data=json.dumps({"action": "status"}).encode(),
            headers=auth_hdr,
            method="POST",
        )
        with urllib.request.urlopen(req_pow, timeout=3) as r:
            pow_res = json.loads(r.read().decode())
        assert pow_res["ok"] is True and pow_res["stage"] == "chimera_prelogin_ready"

        # 5) /remote/rtc/offer returns 200 ok=False for immediate WS fallback without blacklisting WebRTC
        req_rtc = urllib.request.Request(
            f"{base}/remote/rtc/offer",
            data=json.dumps({"sdp": "v=0"}).encode(),
            headers=auth_hdr,
            method="POST",
        )
        with urllib.request.urlopen(req_rtc, timeout=3) as r:
            rtc_res = json.loads(r.read().decode())
        assert rtc_res["ok"] is False and rtc_res["error"] == "prelogin_bridge_ws"

        # 6) /remote/frame.jpg returns valid JPEG + X-Chimera-Rect
        req_img = urllib.request.Request(f"{base}/remote/frame.jpg?monitor=1&w=320", headers={"X-Chimera-Peer-Auth": peer_secret})
        with urllib.request.urlopen(req_img, timeout=3) as r:
            img_b = r.read()
            assert img_b == fake_jpeg
            assert r.headers.get("X-Chimera-Rect") == "0,0,1920,1080"

        # 7) /remote/input forwards password/click to SecureDesktopServer
        req_in = urllib.request.Request(
            f"{base}/remote/input",
            data=json.dumps({"op": "type_text", "text": "Secret!", "press_enter": True}).encode(),
            headers=auth_hdr,
            method="POST",
        )
        with urllib.request.urlopen(req_in, timeout=3) as r:
            in_res = json.loads(r.read().decode())
        assert in_res["ok"] is True and in_res["desktop"] == "Winlogon"

        # 8) Full RFC 6455 Binary WebSocket test (/remote/ws): handshake + 0x54 tile + 0x12/0x13 ping-pong + 0x10 JSON input
        ws_key = base64.b64encode(b"0123456789abcdef").decode("ascii")
        s = socket.create_connection(("127.0.0.1", bport), timeout=3.0)
        try:
            hs = (
                "GET /remote/ws?monitor=1&w=320&fps=10 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{bport}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"X-Chimera-Peer-Auth: {peer_secret}\r\n\r\n"
            ).encode("ascii")
            s.sendall(hs)
            resp = b""
            while b"\r\n\r\n" not in resp:
                resp += s.recv(4096)
            assert resp.startswith(b"HTTP/1.1 101")
            assert rws.ws_accept_key(ws_key).encode("ascii") in resp

            # Send masked client PING (0x12 + 8 bytes) and masked 0x10 wake_lockscreen
            def _send_masked(payload: bytes) -> None:
                mask = b"\x12\x34\x56\x78"
                masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                n = len(payload)
                hdr = struct.pack("!BB", 0x82, 0x80 | n) if n < 126 else struct.pack("!BBH", 0x82, 0x80 | 126, n)
                s.sendall(hdr + mask + masked)

            _send_masked(b"\x12" + b"12345678")
            _send_masked(b"\x10" + json.dumps({"op": "wake_lockscreen"}).encode("utf-8"))

            got_tile = False
            got_pong = False
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not (got_tile and got_pong):
                pkt = rws.ws_recv_frame(s)
                assert pkt is not None
                _op, pl = pkt
                if pl and pl[0] == 0x54:
                    got_tile = True
                elif pl and pl[0] == 0x13 and pl[1:9] == b"12345678":
                    got_pong = True
            assert got_tile is True
            assert got_pong is True
        finally:
            s.close()
    finally:
        bridge.stop()
        sd_srv.close()

    ops_seen = [p.get("op") for _, p in recorded]
    assert "type_text" in ops_seen
    assert "wake_lockscreen" in ops_seen


def test_prelogin_bridge_controller_auto_handoff() -> None:
    sd_srv = wsd.SecureDesktopServer(host="127.0.0.1", port=0, token="a" * 64)
    daemon_up = {"value": False}

    ctrl = wpb.PreLoginBridgeController(
        sd_server=sd_srv,
        settings={
            "node_name": "win-desktop",
            "peer_secret": "x" * 32,
            "bridge_port": 0,
            "daemon_port": 9780,
        },
        poll_interval_s=0.1,
        down_debounce_ticks=2,
        connect_phantom=False,
        port_probe_fn=lambda _h, _p: daemon_up["value"],
    )
    ctrl.start()
    try:
        # Activates immediately when user daemon :9780 is down
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not ctrl.status()["active"]:
            time.sleep(0.05)
        assert ctrl.status()["active"] is True

        # Immediately yields and shuts down bridge when user logs in and :9780 starts listening
        daemon_up["value"] = True
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and ctrl.status()["active"]:
            time.sleep(0.05)
        assert ctrl.status()["active"] is False
        assert ctrl.status()["phantom_mode"] == "YIELDED_TO_USER_DAEMON"
    finally:
        ctrl.stop()
        sd_srv.close()


def test_mobile_ui_and_installer_prelogin_markers() -> None:
    html = rmui.render_remote_html(
        default_peer="win-desktop",
        peers=["win-desktop", "svhome"],
    ).decode("utf-8")
    assert "LOGIN LIVE" in html
    assert "chimera_prelogin_ready" in html
    assert 'data-keys="ctrl,alt,delete"' in html
    assert 'id="btnTvWakeLock"' in html

    installer = Path(__file__).resolve().parents[1] / "scripts" / "install_chimera_vdd_and_uac_helper.ps1"
    ps_text = installer.read_text(encoding="utf-8")
    assert "UTF8Encoding($false)" in ps_text
    assert "$Port = 9799" in ps_text
    assert "$PreLoginPort = 9798" in ps_text
    assert "utf-8-sig" in ps_text


def test_linux_mutter_vietnamese_ime_helpers() -> None:
    assert lrw._segment_needs_clipboard_paste("windows", composing_ime=True) is True
    assert lrw._segment_needs_clipboard_paste("windows", composing_ime=False) is False
    assert lrw._segment_needs_clipboard_paste("đăng nhập", composing_ime=False) is True


def test_capture_cache_does_not_poison_uipi_input_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wsd.os, "name", "nt", raising=False)
    monkeypatch.setattr(wsd, "is_current_process_system", lambda: False)
    monkeypatch.setattr(wsd, "is_session_locked", lambda session_id=-1: False)
    monkeypatch.setattr(wsd, "get_input_desktop_name", lambda: ("Default", 0))
    elevated_fg = {"value": True}
    monkeypatch.setattr(wsd, "is_foreground_elevated_or_lock", lambda: elevated_fg["value"])
    monkeypatch.setattr(wsd, "is_point_elevated_or_lock", lambda x, y: (x, y) == (900, 400))

    with wsd._STATE_LOCK:
        wsd._CAPTURE_STATE_CACHE = (0.0, False)
        wsd._INPUT_STATE_CACHE = (0.0, False)

    # 60 FPS capture check must NOT poison the input UIPI cache!
    assert wsd.should_use_secure_helper("capture") is False
    assert wsd.should_use_secure_helper("click", x=300, y=300) is True
    assert wsd.should_use_secure_helper("move", x=300, y=300) is True

    # Switching away from an elevated foreground window + invalidating cache restores native path,
    # while tapping directly on a background elevated/UIAccess window at (900, 400) still delegates!
    elevated_fg["value"] = False
    wsd.invalidate_input_cache()
    assert wsd.should_use_secure_helper("click", x=100, y=100) is False
    assert wsd.should_use_secure_helper("click", x=900, y=400) is True
    assert wsd.should_use_secure_helper("mouse_down", x=900, y=400) is True
    assert wsd.should_use_secure_helper("move", x=900, y=400) is True


def test_enable_dpi_awareness_is_not_shadowed_by_noop() -> None:
    import ast

    src = Path(wsd.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    defs = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_enable_dpi_awareness"
    ]
    assert len(defs) == 1
    body_src = ast.get_source_segment(src, defs[0]) or ""
    assert "SetProcessDpiAwarenessContext" in body_src


def test_remote_ws_binary_input_passes_use_current_for_sentinel(monkeypatch: pytest.MonkeyPatch) -> None:
    import struct
    import threading
    from chimera_tp.platform import remote_control as rc
    from chimera_tp.platform import remote_ws as rws

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(rc, "ui_action", lambda **kw: calls.append(kw) or {"ok": True})
    monkeypatch.setattr(rws, "_schedule_text_focus_probe", lambda *a, **k: None)

    lock = threading.Lock()
    rws._handle_binary_input(struct.pack(">BBBhh", 0x02, 0, 1, -32768, -32768), {}, {}, None, lock)  # type: ignore[arg-type]
    rws._handle_binary_input(struct.pack(">BBBhh", 0x03, 0, 0, 640, 360), {}, {}, None, lock)  # type: ignore[arg-type]
    rws._handle_binary_input(struct.pack(">BBBhh", 0x03, 2, 0, -32768, -32768), {}, {}, None, lock)  # type: ignore[arg-type]

    assert calls[0]["op"] == "mouse_down" and calls[0]["use_current"] is True
    assert calls[1]["op"] == "click" and calls[1]["use_current"] is False and calls[1]["x"] == 640 and calls[1]["y"] == 360
    assert calls[2]["op"] == "click" and calls[2]["button"] == "right" and calls[2]["use_current"] is True


def test_ui_action_retries_via_system_helper_when_setcursorpos_silently_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chimera_tp.platform import remote_control as rc

    class _FakeUser32:
        def SetCursorPos(self, _x: int, _y: int) -> int:
            return 1  # Simulates Windows 11 returning TRUE while UIPI leaves cursor frozen

        def GetSystemMetrics(self, idx: int) -> int:
            return {0: 1920, 1: 1080, 76: 0, 77: 0, 78: 3840, 79: 1080}.get(idx, 0)

    delegated: list[dict[str, object]] = []

    class _FakeHelperClient:
        def ui_action(self, params: dict[str, object]) -> dict[str, object]:
            delegated.append(dict(params))
            return {"ok": True, "op": params.get("op"), "via_system_helper": True}

    monkeypatch.setattr(rc.os, "name", "nt", raising=False)
    monkeypatch.setattr(rc, "_user32", _FakeUser32(), raising=False)
    monkeypatch.setattr(rc, "_win_get_cursor_pos", lambda: (245, 954), raising=False)
    monkeypatch.setattr(wsd, "should_use_secure_helper", lambda *a, **k: False)
    monkeypatch.setattr(wsd, "get_client", lambda: _FakeHelperClient())

    r_move = rc.ui_action(op="move", x=500, y=500)
    r_click = rc.ui_action(op="click", x=650, y=420, button="left")
    r_down = rc.ui_action(op="mouse_down", x=650, y=420, button="left")
    r_up = rc.ui_action(op="mouse_up", x=650, y=420, button="left")

    assert r_move.get("via_system_helper") is True
    assert r_click.get("via_system_helper") is True
    assert r_down.get("via_system_helper") is True
    assert r_up.get("via_system_helper") is True
    assert [d["op"] for d in delegated] == ["move", "click", "mouse_down", "mouse_up"]
