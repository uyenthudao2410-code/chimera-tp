"""Isolated regression suite for bidirectional clipboard sync, WS 0x17, ROI fallback, and HTTP keep-alive."""

from __future__ import annotations

import base64
import hashlib
import http.client
import http.server
import io
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from chimera_tp import dashboard
from chimera_tp.http_transport import KeepAliveHttpPool, PEER_KEEPALIVE_POOL
from chimera_tp.platform import linux_remote_worker as lrw
from chimera_tp.platform import mycelium_mesh as mm_mod
from chimera_tp.platform import remote_control as rc
from chimera_tp.platform import remote_mobile_ui as ui
from chimera_tp.platform import remote_ws as rws


# ---------------------------------------------------------------------------
# 1. HTTP/1.1 Keep-Alive Pool & mycelium_mesh._http_json
# ---------------------------------------------------------------------------


class _CountingKeepAliveServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass):
        super().__init__(server_address, RequestHandlerClass)
        self.accept_count = 0
        self.get_count = 0
        self.post_count = 0
        self.drop_next_post_without_reply = False
        self.close_after_first_reply = False
        self._lock = threading.Lock()

    def get_request(self):
        conn, addr = super().get_request()
        with self._lock:
            self.accept_count += 1
        return conn, addr


def _make_keepalive_server() -> tuple[_CountingKeepAliveServer, threading.Thread, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            with self.server._lock:
                self.server.get_count += 1
                cnt = self.server.get_count
                close_idle = self.server.close_after_first_reply and cnt == 1
            body = json.dumps({"ok": True, "method": "GET", "n": cnt}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            if close_idle:
                # Close socket server-side WITHOUT advertising Connection: close
                # so the client caches a soon-to-be-stale keep-alive socket.
                self.close_connection = True

        def do_POST(self) -> None:
            clen = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(clen) if clen > 0 else b""
            with self.server._lock:
                self.server.post_count += 1
                cnt = self.server.post_count
                drop = self.server.drop_next_post_without_reply
                if drop:
                    self.server.drop_next_post_without_reply = False
            if drop:
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
            body = json.dumps({"ok": True, "method": "POST", "n": cnt, "echo": raw.decode("utf-8", "replace")}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

    srv = _CountingKeepAliveServer(("127.0.0.1", 0), Handler)
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    return srv, thr, f"http://127.0.0.1:{srv.server_port}"


def test_keepalive_pool_reuse_stale_recovery_ttl_fresh_post_and_cap() -> None:
    srv, thr, base = _make_keepalive_server()
    pool = KeepAliveHttpPool(max_per_host=2, idle_ttl_s=10.0)
    try:
        # 5 sequential GET/POST requests must reuse ONE accepted TCP socket.
        for i in range(5):
            if i % 2 == 0:
                st, _hdrs, body = pool.request(f"{base}/ping", method="GET")
            else:
                st, _hdrs, body = pool.request(f"{base}/echo", method="POST", body=f"msg-{i}".encode("utf-8"))
            assert st == 200
            assert json.loads(body.decode("utf-8"))["ok"] is True
        assert srv.accept_count == 1
        assert srv.get_count == 3
        assert srv.post_count == 2

        # Verify mycelium_mesh._http_json also reuses sockets via PEER_KEEPALIVE_POOL.
        PEER_KEEPALIVE_POOL.close_all()
        before_acc = srv.accept_count
        for i in range(3):
            st, data, _ms = mm_mod._http_json(f"{base}/mesh", method="POST", payload={"k": i}, timeout_s=3.0)
            assert st == 200
            assert data["ok"] is True
        assert srv.accept_count == before_acc + 1
        PEER_KEEPALIVE_POOL.close_all()

        # Stale reused socket recovery: server silently closes idle socket after GET #1.
        pool.close_all()
        srv.close_after_first_reply = True
        srv.get_count = 0
        acc_before_stale = srv.accept_count
        st1, _, _ = pool.request(f"{base}/stale1", method="GET")
        assert st1 == 200
        time.sleep(0.05)  # Give server thread time to close the idle socket.
        srv.close_after_first_reply = False
        st2, _, _ = pool.request(f"{base}/stale2", method="GET")
        assert st2 == 200
        assert srv.accept_count == acc_before_stale + 2

        # Fresh POST failure MUST NOT be replayed (no duplicate side effect).
        pool.close_all()
        srv.post_count = 0
        srv.drop_next_post_without_reply = True
        with pytest.raises((http.client.HTTPException, OSError)):
            pool.request(f"{base}/non-idempotent", method="POST", body=b'{"op":"charge"}')
        assert srv.post_count == 1

        # Idle TTL expiration closes stale connections and opens a new socket.
        short_pool = KeepAliveHttpPool(max_per_host=2, idle_ttl_s=0.05)
        try:
            acc_ttl = srv.accept_count
            st_a, _, _ = short_pool.request(f"{base}/ttl1", method="GET")
            assert st_a == 200
            time.sleep(0.09)
            st_b, _, _ = short_pool.request(f"{base}/ttl2", method="GET")
            assert st_b == 200
            assert srv.accept_count == acc_ttl + 2
        finally:
            short_pool.close_all()

        # max_per_host cap enforcement across concurrent check-ins.
        cap_pool = KeepAliveHttpPool(max_per_host=2, idle_ttl_s=30.0)
        try:
            conns = []
            for _ in range(4):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=3.0)
                c.connect()
                conns.append(c)
            for c in conns:
                cap_pool._checkin("http", "127.0.0.1", srv.server_port, c)
            assert cap_pool.idle_count("127.0.0.1") == 2
        finally:
            cap_pool.close_all()
    finally:
        pool.close_all()
        srv.shutdown()
        srv.server_close()
        thr.join(timeout=3.0)


# ---------------------------------------------------------------------------
# 2. Dashboard route discovery & /remote/roi 204 X-Chimera-Roi-Fallback proxy
# ---------------------------------------------------------------------------


def test_dashboard_control_routes_and_roi_fallback_header(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # End-to-end /remote/roi 204 proxy & real _control_routes test via isolated ChimeraDaemon.
    class _UpstreamRoi(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(204)
            self.send_header("X-Chimera-Roi-Fallback", "ws")
            self.send_header("Content-Length", "0")
            self.end_headers()

    up_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamRoi)
    up_thr = threading.Thread(target=up_srv.serve_forever, daemon=True)
    up_thr.start()
    up_ep = f"http://127.0.0.1:{up_srv.server_port}"

    cfg = dashboard.OpsConfig(
        node_name="win-test-hub",
        role="controller",
        dashboard_bind="127.0.0.1:0",
        beam_port=0,
        rpc_v4_port=0,
        rpc_v6_port=0,
        query_port=0,
        warp_port=0,
        immortal_v4_port=0,
        immortal_v6_port=0,
        nat_punch_port=0,
        edge_proxy_port=-1,
        phantom_enabled=False,
    )
    daemon = dashboard.ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops")
    try:
        daemon.start()
        assert daemon._httpd is not None
        routes = dashboard._control_routes(daemon._httpd.RequestHandlerClass)
        for expected in ("/remote/frame.jpg", "/remote/stream", "/remote/ws", "/remote/audio-ws", "/remote/roi"):
            assert expected in routes
        monkeypatch.setattr(
            dashboard._REMOTE_KEEPALIVE_POOL,
            "resolve_peer_route",
            lambda _mm, peer, force=False: ([up_ep], "", False) if peer == "svhome" else None,
        )
        conn = http.client.HTTPConnection("127.0.0.1", daemon.http_addr[1], timeout=4.0)
        try:
            conn.request("GET", "/remote/roi?peer=svhome&x=0&y=0&w=320&h=240&full=0")
            resp = conn.getresponse()
            _ = resp.read()
            assert resp.status == 204
            assert resp.getheader("X-Chimera-Roi-Fallback") == "ws"
        finally:
            conn.close()
    finally:
        daemon.close()
        up_srv.shutdown()
        up_srv.server_close()
        up_thr.join(timeout=3.0)


# ---------------------------------------------------------------------------
# 3. Mocked Win32 Clipboard Primitives (NEVER touches real OS clipboard)
# ---------------------------------------------------------------------------


class _FakeWinClipboard:
    """In-memory mock of Win32 user32/kernel32 clipboard APIs."""

    def __init__(self) -> None:
        self.seq = 10
        self.open_count = 0
        self.opened = False
        self.formats: dict[int, bytes] = {}
        self.allocs: dict[int, bytearray] = {}
        self._next_handle = 100

    # user32
    def GetClipboardSequenceNumber(self) -> int:
        return self.seq

    def IsClipboardFormatAvailable(self, fmt: int) -> int:
        return 1 if fmt in self.formats else 0

    def OpenClipboard(self, _hwnd: int) -> int:
        self.open_count += 1
        self.opened = True
        return 1

    def CloseClipboard(self) -> int:
        self.opened = False
        return 1

    def EmptyClipboard(self) -> int:
        assert self.opened
        self.formats.clear()
        return 1

    def GetClipboardData(self, fmt: int) -> int:
        assert self.opened
        raw = self.formats.get(fmt)
        if raw is None:
            return 0
        h = self._next_handle
        self._next_handle += 1
        self.allocs[h] = bytearray(raw)
        return h

    def SetClipboardData(self, fmt: int, handle: int) -> int:
        assert self.opened
        if handle not in self.allocs:
            return 0
        self.formats[fmt] = bytes(self.allocs[handle])
        self.seq += 1
        return handle

    # kernel32
    def GlobalAlloc(self, _flags: int, size: int) -> int:
        h = self._next_handle
        self._next_handle += 1
        self.allocs[h] = bytearray(size)
        return h

    def GlobalLock(self, handle: int) -> int:
        return handle if handle in self.allocs else 0

    def GlobalUnlock(self, _handle: int) -> int:
        return 1

    def GlobalFree(self, handle: int) -> int:
        self.allocs.pop(handle, None)
        return 0

    def GlobalSize(self, handle: int) -> int:
        return len(self.allocs.get(handle, b""))

    # ctypes helpers
    def memmove(self, dst_ptr: int, src: bytes, size: int) -> None:
        buf = self.allocs[dst_ptr]
        buf[:size] = src[:size]

    def wstring_at(self, ptr: int) -> str:
        raw = bytes(self.allocs[ptr])
        text = raw.decode("utf-16le")
        nul = text.find("\x00")
        return text[:nul] if nul >= 0 else text

    def string_at(self, ptr: int, size: int) -> bytes:
        return bytes(self.allocs[ptr][:size])


def _make_sample_png(w: int = 4, h: int = 4, color: tuple[int, int, int] = (40, 180, 90)) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (w, h), color)
    bio = io.BytesIO()
    im.save(bio, format="PNG")
    return bio.getvalue()


def test_win32_clipboard_mocked_text_image_poll_and_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeWinClipboard()
    monkeypatch.setattr(rc.os, "name", "nt")
    monkeypatch.setattr(rc, "_user32", fake, raising=False)
    monkeypatch.setattr(rc, "_kernel32", fake, raising=False)
    monkeypatch.setattr(rc.ctypes, "memmove", fake.memmove)
    monkeypatch.setattr(rc.ctypes, "wstring_at", fake.wstring_at)
    monkeypatch.setattr(rc.ctypes, "string_at", fake.string_at)
    # Prove clipboard_set_image_png NEVER writes to ChimeraInbox!
    monkeypatch.setattr(rc, "_inbox_dir", lambda: (_ for _ in ()).throw(AssertionError("must_not_write_inbox")))

    # Vietnamese Unicode roundtrip
    sample = "Xin chào Việt Nam — đồng bộ clipboard 2 chiều 🚀"
    r_set = rc.clipboard_set(sample, auto_paste=False)
    assert r_set["ok"] is True
    assert r_set["chars"] == len(sample)
    assert r_set["sha256"] == hashlib.sha256(sample.encode("utf-8")).hexdigest()
    seq1 = r_set["seq"]

    r_get = rc.clipboard_get()
    assert r_get["ok"] is True
    assert r_get["text"] == sample
    assert r_get["sha256"] == r_set["sha256"]
    assert r_get["truncated"] is False

    # Unchanged sequence fast path MUST NOT open clipboard!
    opens_before = fake.open_count
    r_unch = rc.clipboard_poll(last_seq=seq1)
    assert r_unch == {"ok": True, "changed": False, "seq": seq1, "kind": "unchanged"}
    assert fake.open_count == opens_before

    # Baseline only returns metadata without payload!
    r_base = rc.clipboard_poll(last_seq=-1, baseline_only=True)
    assert r_base["ok"] is True
    assert r_base["changed"] is False
    assert r_base["kind"] == "text"
    assert r_base["sha256"] == r_set["sha256"]
    assert "text" not in r_base and "data_b64" not in r_base

    # Truncation guard
    r_trunc = rc.clipboard_get(max_chars=5)
    assert r_trunc["ok"] is True
    assert r_trunc["truncated"] is True
    assert r_trunc["sha256"] == ""
    r_poll_big = rc.clipboard_poll(last_seq=-1, max_chars=5)
    assert r_poll_big["ok"] is True
    assert r_poll_big["kind"] == "too_large"
    assert r_poll_big["changed"] is False

    # PNG <-> DIB roundtrip without writing ChimeraInbox
    png_raw = _make_sample_png(6, 5)
    png_b64 = base64.b64encode(png_raw).decode("ascii")
    r_iset = rc.dispatch_remote_control("clipboard_set_image", {"data_b64": png_b64, "auto_paste": False})
    assert r_iset["ok"] is True
    assert r_iset["kind"] == "image"
    assert r_iset["width"] == 6 and r_iset["height"] == 5

    r_iget = rc.dispatch_remote_control("clipboard_get_image", {})
    assert r_iget["ok"] is True
    assert r_iget["kind"] == "image"
    assert r_iget["mime"] == "image/png"
    assert r_iget["width"] == 6 and r_iget["height"] == 5
    decoded_png = base64.b64decode(r_iget["data_b64"])
    assert decoded_png.startswith(b"\x89PNG\r\n\x1a\n")

    # Poll returns image change via dispatch
    r_ipoll = rc.dispatch_remote_control("clipboard_poll", {"last_seq": -1, "include_image": True})
    assert r_ipoll["ok"] is True
    assert r_ipoll["changed"] is True
    assert r_ipoll["kind"] == "image"
    assert r_ipoll["sha256"] == r_iget["sha256"]

    # Bounds & invalid image checks
    assert rc.clipboard_set_image_png("not_valid_base64!!!")["ok"] is False
    with pytest.raises(ValueError):
        rc._dib_to_png_bytes(b"short")
    with pytest.raises(ValueError):
        rc._clip_dimensions(9000, 100)


# ---------------------------------------------------------------------------
# 4. Mock D-Bus + real os.pipe() Mutter Clipboard Bridge
# ---------------------------------------------------------------------------


class _FakeVariant:
    def __init__(self, sig: str, val: Any) -> None:
        self.sig = sig
        self.val = val

    def unpack(self) -> Any:
        return self.val


class _FakeGLib:
    Variant = _FakeVariant

    @staticmethod
    def VariantType(sig: str) -> str:
        return sig


class _FakeGio:
    class DBusSignalFlags:
        NONE = 0

    class DBusCallFlags:
        NONE = 0


class _FakeUnixFDList:
    def __init__(self, fds: list[int]) -> None:
        self._fds = list(fds)

    def steal_fds(self) -> list[int]:
        out = list(self._fds)
        self._fds.clear()
        return out

    def get(self, idx: int) -> int:
        return self._fds[idx]


class _FakeDBus:
    def __init__(self, *, fail_enable_first: bool = False, fail_enable_all: bool = False) -> None:
        self.fail_enable_first = fail_enable_first
        self.fail_enable_all = fail_enable_all
        self.enable_attempts = 0
        self.subs: dict[int, tuple[str, Any]] = {}
        self._next_sub = 1
        self.calls: list[tuple[str, Any]] = []
        self.next_read_fd: int | None = None
        self.next_write_fd: int | None = None
        self.write_done_ev = threading.Event()
        self.write_done_records: list[tuple[int, bool]] = []

    def signal_subscribe(self, _bus, _iface, member, _path, _arg0, _flags, cb):
        sid = self._next_sub
        self._next_sub += 1
        self.subs[sid] = (member, cb)
        return sid

    def signal_unsubscribe(self, sid: int) -> None:
        self.subs.pop(sid, None)

    def emit(self, member: str, payload: Any) -> None:
        for m, cb in list(self.subs.values()):
            if m == member:
                cb(self, "mutter", "/rd/1", "org.gnome.Mutter.RemoteDesktop.Session", member, _FakeVariant("?", payload))

    def call_sync(self, _bus, _path, _iface, method, variant, _rtype, _flags, _timeout, _cancellable):
        unpacked = variant.unpack() if variant is not None else None
        self.calls.append((method, unpacked))
        if method == "EnableClipboard":
            self.enable_attempts += 1
            if self.fail_enable_all:
                raise RuntimeError("no_clipboard")
            if self.fail_enable_first and self.enable_attempts == 1:
                raise RuntimeError("mime_opts_rejected")
        if method == "SelectionWriteDone" and unpacked is not None:
            serial, ok = unpacked
            self.write_done_records.append((int(serial), bool(ok)))
            self.write_done_ev.set()
        return _FakeVariant("()", ())

    def call_with_unix_fd_list_sync(
        self, _bus, _path, _iface, method, variant, _rtype, _flags, _timeout, _fd_in, _cancellable
    ):
        unpacked = variant.unpack() if variant is not None else None
        self.calls.append((method, unpacked))
        if method == "SelectionRead":
            assert self.next_read_fd is not None
            fd = self.next_read_fd
            self.next_read_fd = None
            return _FakeVariant("(h)", (0,)), _FakeUnixFDList([fd])
        if method == "SelectionWrite":
            assert self.next_write_fd is not None
            fd = self.next_write_fd
            self.next_write_fd = None
            return _FakeVariant("(h)", (0,)), _FakeUnixFDList([fd])
        raise RuntimeError(f"unexpected fd call: {method}")


def test_mutter_clipboard_bridge_enable_read_write_echo_and_restore() -> None:
    # 1) Graceful failure leaves available=False and cleans up subscriptions
    bus_fail = _FakeDBus(fail_enable_all=True)
    br_fail = lrw._MutterClipboardBridge(bus_fail, "/rd/fail", threading.Lock(), _FakeGio, _FakeGLib)
    assert br_fail.enable_before_start() is False
    assert br_fail.available is False
    assert len(bus_fail.subs) == 0

    # 2) Retry with empty options succeeds
    bus_retry = _FakeDBus(fail_enable_first=True)
    br_retry = lrw._MutterClipboardBridge(bus_retry, "/rd/retry", threading.Lock(), _FakeGio, _FakeGLib)
    assert br_retry.enable_before_start() is True
    assert bus_retry.enable_attempts == 2
    br_retry.close()

    # 3) Full bidirectional flow with real os.pipe()
    received: list[dict[str, Any]] = []
    got_ev = threading.Event()

    def _on_clip(ev: dict[str, Any]) -> None:
        received.append(ev)
        got_ev.set()

    bus = _FakeDBus()
    br = lrw._MutterClipboardBridge(bus, "/rd/1", threading.Lock(), _FakeGio, _FakeGLib, on_remote_clip=_on_clip)
    assert br.enable_before_start() is True

    # Disabled bridge ignores SelectionOwnerChanged
    bus.emit("SelectionOwnerChanged", ({"session-is-owner": False, "mime-types": ["text/plain;charset=utf-8"]},))
    time.sleep(0.05)
    assert received == []

    # Enable sync
    st = br.set_enabled(True)
    assert st == {"type": "status", "enabled": True, "mode": "mutter"}

    # session-is-owner=True is ignored
    bus.emit("SelectionOwnerChanged", ({"session-is-owner": True, "mime-types": ["text/plain;charset=utf-8"]},))
    time.sleep(0.05)
    assert received == []

    # UTF-8 read via real os.pipe()
    r_fd, w_fd = os.pipe()
    bus.next_read_fd = r_fd
    txt_vn = "Tiếng Việt từ Linux GNOME Wayland 🐧"
    os.write(w_fd, txt_vn.encode("utf-8"))
    os.close(w_fd)
    got_ev.clear()
    bus.emit("SelectionOwnerChanged", ({"session-is-owner": False, "mime-types": ["text/plain;charset=utf-8"]},))
    assert got_ev.wait(timeout=2.0)
    assert received[-1]["kind"] == "text"
    assert received[-1]["text"] == txt_vn
    assert received[-1]["sha256"] == hashlib.sha256(txt_vn.encode("utf-8")).hexdigest()

    # PNG image read via real os.pipe()
    png_bytes = _make_sample_png(8, 6)
    r_fd, w_fd = os.pipe()
    bus.next_read_fd = r_fd
    os.write(w_fd, png_bytes)
    os.close(w_fd)
    got_ev.clear()
    bus.emit("SelectionOwnerChanged", ({"session-is-owner": False, "mime-types": ["image/png"]},))
    assert got_ev.wait(timeout=2.0)
    assert received[-1]["kind"] == "image"
    assert received[-1]["mime"] == "image/png"
    assert received[-1]["width"] == 8 and received[-1]["height"] == 6
    assert base64.b64decode(received[-1]["data_b64"]) == png_bytes

    # set_clipboard + echo suppression
    pushed_text = "Đồng bộ từ Windows sang Linux"
    res_set = br.set_clipboard("text", text=pushed_text)
    assert res_set["ok"] is True and res_set["mode"] == "mutter"

    # Echo with same hash within 3.5s is suppressed!
    count_before = len(received)
    r_fd, w_fd = os.pipe()
    bus.next_read_fd = r_fd
    os.write(w_fd, pushed_text.encode("utf-8"))
    os.close(w_fd)
    bus.emit("SelectionOwnerChanged", ({"session-is-owner": False, "mime-types": ["text/plain;charset=utf-8"]},))
    time.sleep(0.12)
    assert len(received) == count_before

    # SelectionTransfer writes exact bytes to pipe & calls SelectionWriteDone(serial, True)
    r_fd, w_fd = os.pipe()
    bus.next_write_fd = w_fd
    bus.write_done_ev.clear()
    br.consumed_ev.clear()
    bus.emit("SelectionTransfer", ("text/plain;charset=utf-8", 42))
    assert bus.write_done_ev.wait(timeout=2.0)
    got_bytes = os.read(r_fd, 4096)
    os.close(r_fd)
    assert got_bytes.decode("utf-8") == pushed_text
    assert (42, True) in bus.write_done_records
    assert br.consumed_ev.is_set()

    # Temporary Vietnamese typing offer + debounced restore never overwrites mid-typing
    png_sync = _make_sample_png(4, 4)
    assert br.set_clipboard("image", data_b64=base64.b64encode(png_sync).decode("ascii"))["ok"] is True
    assert br.offer_for_paste("ơi".encode("utf-8")) is True
    br.schedule_restore_sync_offer(0.12)
    # Immediately mid-typing: offer MUST stay UTF-8 text (NOT flipped back to image/png!)
    r_fd, w_fd = os.pipe()
    bus.next_write_fd = w_fd
    bus.write_done_ev.clear()
    bus.emit("SelectionTransfer", ("text/plain;charset=utf-8", 97))
    assert bus.write_done_ev.wait(timeout=2.0)
    assert os.read(r_fd, 4096).decode("utf-8") == "ơi"
    os.close(r_fd)
    # Rapid second transform cancels first restore timer and keeps UTF-8 offer alive
    time.sleep(0.05)
    assert br.offer_for_paste("ời".encode("utf-8")) is True
    time.sleep(0.09)
    r_fd, w_fd = os.pipe()
    bus.next_write_fd = w_fd
    bus.write_done_ev.clear()
    bus.emit("SelectionTransfer", ("text/plain;charset=utf-8", 98))
    assert bus.write_done_ev.wait(timeout=2.0)
    assert os.read(r_fd, 4096).decode("utf-8") == "ời"
    os.close(r_fd)
    # After typing stops, debounced restore puts synced image/png back!
    br.schedule_restore_sync_offer(0.06)
    time.sleep(0.14)
    r_fd, w_fd = os.pipe()
    bus.next_write_fd = w_fd
    bus.write_done_ev.clear()
    bus.emit("SelectionTransfer", ("image/png", 99))
    assert bus.write_done_ev.wait(timeout=2.0)
    assert os.read(r_fd, 65536) == png_sync
    os.close(r_fd)
    assert (99, True) in bus.write_done_records

    # Explicit restore_sync_offer restores synced text immediately
    assert br.set_clipboard("text", text=pushed_text)["ok"] is True
    assert br.offer_for_paste("tạm thời".encode("utf-8")) is True
    br.restore_sync_offer()
    r_fd, w_fd = os.pipe()
    bus.next_write_fd = w_fd
    bus.write_done_ev.clear()
    bus.emit("SelectionTransfer", ("text/plain;charset=utf-8", 100))
    assert bus.write_done_ev.wait(timeout=2.0)
    restored = os.read(r_fd, 4096)
    os.close(r_fd)
    assert restored.decode("utf-8") == pushed_text
    assert (100, True) in bus.write_done_records

    # Mismatched MIME calls SelectionWriteDone(serial, False)
    bus.write_done_ev.clear()
    bus.emit("SelectionTransfer", ("image/png", 101))
    assert bus.write_done_ev.wait(timeout=2.0)
    assert (101, False) in bus.write_done_records

    br.close()
    assert any(m == "DisableClipboard" for m, _ in bus.calls)


# ---------------------------------------------------------------------------
# 5. WebSocket 0x17 clipboard protocol & 6 MiB aggregate framing
# ---------------------------------------------------------------------------


def _build_ws_client_frame(opcode: int, payload: bytes, *, fin: bool = True, mask: bytes = b"\x12\x34\x56\x78") -> bytes:
    b0 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    n = len(payload)
    if n < 126:
        hdr = struct.pack("!BB", b0, 0x80 | n)
    elif n < 65536:
        hdr = struct.pack("!BBH", b0, 0x80 | 126, n)
    else:
        hdr = struct.pack("!BBQ", b0, 0x80 | 127, n)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return hdr + mask + masked


def _decode_single_server_frame(wire: bytes) -> tuple[int, bytes]:
    op = wire[0] & 0x0F
    plen = wire[1] & 0x7F
    off = 2
    if plen == 126:
        plen = struct.unpack_from("!H", wire, 2)[0]
        off = 4
    elif plen == 127:
        plen = struct.unpack_from("!Q", wire, 2)[0]
        off = 10
    return op, wire[off : off + plen]


class _MockWsSock:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendall(self, data: bytes) -> None:
        self.sent.append(bytes(data))


def test_ws_clipboard_protocol_and_aggregate_frame_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeWinClipboard()
    monkeypatch.setattr(rc.os, "name", "nt")
    monkeypatch.setattr(rc, "_user32", fake, raising=False)
    monkeypatch.setattr(rc, "_kernel32", fake, raising=False)
    monkeypatch.setattr(rc.ctypes, "memmove", fake.memmove)
    monkeypatch.setattr(rc.ctypes, "wstring_at", fake.wstring_at)
    monkeypatch.setattr(rc.ctypes, "string_at", fake.string_at)

    sock = _MockWsSock()
    send_lock = threading.Lock()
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

    # Pre-existing clipboard must NOT be broadcast on enable
    rc.clipboard_set("preexisting", auto_paste=False)
    seq_pre = fake.seq

    # Set while disabled -> clip_sync_disabled
    rws._handle_binary_input(
        b"\x17" + json.dumps({"type": "set", "id": 1, "kind": "text", "text": "blocked"}).encode("utf-8"),
        {}, {}, sock, send_lock, clip_state=clip_state,
    )
    _op, raw_ack1 = _decode_single_server_frame(sock.sent[-1])
    assert raw_ack1[0] == 0x17
    ack1 = json.loads(raw_ack1[1:].decode("utf-8"))
    assert ack1 == {"type": "ack", "id": 1, "ok": False, "error": "clip_sync_disabled"}
    assert rc.clipboard_get()["text"] == "preexisting"

    # Enable -> baseline seq only, replies status
    rws._handle_binary_input(
        b"\x17" + json.dumps({"type": "enable", "enabled": True}).encode("utf-8"),
        {}, {}, sock, send_lock, clip_state=clip_state,
    )
    _op, raw_st = _decode_single_server_frame(sock.sent[-1])
    st = json.loads(raw_st[1:].decode("utf-8"))
    assert st == {"type": "status", "enabled": True, "mode": "win32_poll"}
    assert clip_state["last_seq"] == seq_pre

    # Set text while enabled -> writes clipboard, updates seq/hash/ts, ACKs
    rws._handle_binary_input(
        b"\x17" + json.dumps({"type": "set", "id": 2, "kind": "text", "text": "Từ Linux -> Win"}).encode("utf-8"),
        {}, {}, sock, send_lock, clip_state=clip_state,
    )
    _op, raw_ack2 = _decode_single_server_frame(sock.sent[-1])
    ack2 = json.loads(raw_ack2[1:].decode("utf-8"))
    assert ack2["type"] == "ack" and ack2["id"] == 2 and ack2["ok"] is True
    assert ack2["mode"] == "win32_poll"
    assert clip_state["last_hash"] == ack2["sha256"]
    assert clip_state["last_seq"] == fake.seq
    assert rc.clipboard_get()["text"] == "Từ Linux -> Win"

    # ws_recv_frame: accept > 2 MiB (2.5 MiB) within 6 MiB default cap
    s_srv, s_cli = socket.socketpair()
    try:
        big = b"A" * (2_500_000)
        wire = _build_ws_client_frame(0x2, big, fin=True)
        t = threading.Thread(target=s_cli.sendall, args=(wire,), daemon=True)
        t.start()
        res = rws.ws_recv_frame(s_srv)
        t.join(timeout=5.0)
        assert res is not None
        assert res[0] == 0x2 and len(res[1]) == len(big)
    finally:
        s_srv.close()
        s_cli.close()

    # ws_recv_frame: reject fragmented aggregate overflow (each fragment < max_bytes, sum > max_bytes)
    s_srv, s_cli = socket.socketpair()
    try:
        f1 = _build_ws_client_frame(0x2, b"X" * 400, fin=False)
        f2 = _build_ws_client_frame(0x0, b"Y" * 400, fin=True)
        t = threading.Thread(target=s_cli.sendall, args=(f1 + f2,), daemon=True)
        t.start()
        res = rws.ws_recv_frame(s_srv, max_bytes=512)
        t.join(timeout=2.0)
        assert res is None
    finally:
        s_srv.close()
        s_cli.close()


# ---------------------------------------------------------------------------
# 6. Rendered /remote HTML identifiers & inline JS syntax check (node --check)
# ---------------------------------------------------------------------------


def test_remote_mobile_ui_clipboard_sync_and_node_check(tmp_path: Path) -> None:
    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    for token in (
        '"hostOs":',
        'id="btnClipSyncToggle"',
        'id="btnPopClipSync"',
        'id="btnClipCopyChip"',
        "ch_tv_clipsync",
        "wsSendClipJson",
        "syncAndCopyRemote",
        "syncLocalThenPaste",
        "isLocalController",
        "rcCallLocal",
        "roiUseWsForPeer",
        "X-Chimera-Roi-Fallback",
        "0x17",
        "queuePcBackspace",
        "queuePcText",
        "flushPcTypeBuffer",
        "clearPcTypeBuffer",
        "imeCompActive",
    ):
        assert token in html, f"missing UI token: {token}"

    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S | re.I)
    assert scripts, "no inline <script> found in rendered /remote HTML"
    js_path = tmp_path / "remote_ui.js"
    js_path.write_text("\n;\n".join(scripts), encoding="utf-8")
    proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}\n{proc.stdout}"


def test_peer_route_keeps_loopback_phantom_before_lan_ip() -> None:
    class _FakeMesh:
        def status(self) -> dict[str, Any]:
            return {
                "role": "workstation",
                "peers": [
                    {
                        "name": "svhome",
                        "endpoints": ["http://127.0.0.1:9789", "http://100.116.112.22:9780"],
                        "lan_ip": "192.168.1.2",
                        "tailscale_ip": "100.116.112.22",
                    },
                    {
                        "name": "DaoChienThang",
                        "endpoints": ["http://100.87.148.30:9780"],
                        "lan_ip": "192.168.1.14",
                        "tailscale_ip": "100.87.148.30",
                    },
                ],
            }

        def get_peer_secret(self) -> str:
            return "sec"

    pool = dashboard._PeerKeepAlivePool()
    res_sv = pool.resolve_peer_route(_FakeMesh(), "svhome", force=True)
    assert res_sv is not None
    assert res_sv[0][0] == "http://127.0.0.1:9789"
    assert "http://192.168.1.2:9780" in res_sv[0]

    res_dct = pool.resolve_peer_route(_FakeMesh(), "DaoChienThang", force=True)
    assert res_dct is not None
    assert res_dct[0][0] == "http://192.168.1.14:9780"


# ---------------------------------------------------------------------------
# 7. v63j: Mouse move coalescing, full-frame Crystal 1x ROI, High H.264 & UI
# ---------------------------------------------------------------------------


def test_linux_input_dispatcher_coalesces_moves_and_preserves_order() -> None:
    stop = threading.Event()
    gate = threading.Event()
    first_entered = threading.Event()
    done_ev = threading.Event()
    trace: list[tuple[str, Any]] = []

    def _on_move(x: int, y: int) -> None:
        trace.append(("move", (x, y)))
        if (x, y) == (10, 10):
            first_entered.set()
            gate.wait(timeout=2.0)

    disp = lrw._InputDispatcher(_on_move, stop)
    try:
        disp.submit_move(10, 10)
        assert first_entered.wait(timeout=1.5)
        # Blast 20 rapid moves while the first D-Bus call is running -> must coalesce to latest!
        for i in range(20):
            disp.submit_move(100 + i, 200 + i)
        # Scroll without explicit coords flushes latest move BEFORE scrolling
        disp.submit_action(lambda: trace.append(("scroll", -120)), flush_move_before=True)
        # Superseded move before explicit-coord click must be discarded
        disp.submit_move(999, 999)
        disp.submit_action(
            lambda: (trace.append(("click", (500, 300))), done_ev.set()),
            clear_pending_move=True,
        )
        gate.set()
        assert done_ev.wait(timeout=2.0)
        # Give worker a moment to settle
        time.sleep(0.03)
    finally:
        stop.set()
        disp.close()

    assert trace[0] == ("move", (10, 10))
    assert ("move", (119, 219)) in trace
    assert ("move", (999, 999)) not in trace
    # Coalesced: far fewer than 20 moves executed
    move_events = [t for t in trace if t[0] == "move"]
    assert len(move_events) == 2
    assert trace.index(("move", (119, 219))) < trace.index(("scroll", -120)) < trace.index(("click", (500, 300)))


def test_linux_encode_roi_packet_full_1366x768_crystal_png() -> None:
    w, h = 1366, 768
    # Synthetic dark-mode BGRX desktop buffer (fast uniform + horizontal band)
    row_a = bytes([24, 20, 18, 255]) * w
    row_b = bytes([60, 180, 220, 255]) * w
    raw = (row_a * (h - 20)) + (row_b * 20)

    pkt1, hv1 = lrw._encode_roi_packet(
        w, h, raw,
        mon_left=0, mon_top=0,
        rx=0, ry=0, rw=1366, rh=768,
        force_f=0, prev_hash=0,
    )
    assert pkt1 is not None
    magic, rx, ry, cw, ch, fmt_id = struct.unpack_from(">BhhHHB", pkt1, 0)
    assert magic == 0x49
    assert (rx, ry, cw, ch) == (0, 0, 1366, 768)
    assert fmt_id == 2  # lossless PNG
    assert pkt1[10:18] == b"\x89PNG\r\n\x1a\n"

    # Unchanged frame with force_f=0 -> None (zero redundant bandwidth)
    pkt_dup, hv2 = lrw._encode_roi_packet(
        w, h, raw,
        mon_left=0, mon_top=0,
        rx=0, ry=0, rw=1366, rh=768,
        force_f=0, prev_hash=hv1,
    )
    assert pkt_dup is None and hv2 == hv1

    # Forced refresh re-emits full-frame lossless PNG
    pkt_force, _ = lrw._encode_roi_packet(
        w, h, raw,
        mon_left=0, mon_top=0,
        rx=0, ry=0, rw=1366, rh=768,
        force_f=1, prev_hash=hv1,
    )
    assert pkt_force is not None and pkt_force[0] == 0x49


def test_linux_h264_ffmpeg_cmd_high_profile_sharp_text() -> None:
    cmd_native = lrw._build_h264_ffmpeg_cmd("/usr/bin/ffmpeg", 1366, 768, 1366, 768, 12000, 60)
    assert "-profile:v" in cmd_native and cmd_native[cmd_native.index("-profile:v") + 1] == "high"
    assert "-preset" in cmd_native and cmd_native[cmd_native.index("-preset") + 1] == "superfast"
    assert "-crf" in cmd_native and cmd_native[cmd_native.index("-crf") + 1] == "18"
    assert "-flush_packets" in cmd_native and cmd_native[cmd_native.index("-flush_packets") + 1] == "1"
    assert "-f" in cmd_native and cmd_native[-3] == "-flvflags" and cmd_native[-4] == "flv"
    x264_params = cmd_native[cmd_native.index("-x264-params") + 1]
    assert "aq-mode=1" in x264_params
    assert "deblock=-1,-1" in x264_params
    assert "deblock=1:-1:-1" not in x264_params
    assert "repeat-headers=1" in x264_params

    cmd_scaled = lrw._build_h264_ffmpeg_cmd("/usr/bin/ffmpeg", 1920, 1080, 1280, 720, 4000, 60)
    vf = cmd_scaled[cmd_scaled.index("-vf") + 1]
    assert "flags=lanczos" in vf
    assert cmd_scaled[cmd_scaled.index("-crf") + 1] == "20"


def test_iter_flv_h264_access_units_yields_single_frame_immediately_without_waiting_next_frame() -> None:
    from chimera_tp.platform.h264_stream import iter_flv_h264_access_units

    def _flv_tag(tag_type: int, body: bytes) -> bytes:
        n = len(body)
        hdr = bytes([tag_type, (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF, 0, 0, 0, 0, 0, 0, 0])
        return hdr + body + struct.pack(">I", 11 + n)

    sps = bytes([0x67, 0x64, 0x00, 0x2A, 0xAC])
    pps = bytes([0x68, 0xEE, 0x3C, 0x80])
    avcc = (
        bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1])
        + struct.pack(">H", len(sps)) + sps
        + bytes([1]) + struct.pack(">H", len(pps)) + pps
    )
    idr_nal = bytes([0x65, 0x88, 0x84, 0x01, 0x02])
    p_nal = bytes([0x41, 0x9A, 0x22, 0x33])

    seq_tag = _flv_tag(9, bytes([0x17, 0x00, 0, 0, 0]) + avcc)
    idr_tag = _flv_tag(9, bytes([0x17, 0x01, 0, 0, 0]) + struct.pack(">I", len(idr_nal)) + idr_nal)
    p_tag = _flv_tag(9, bytes([0x27, 0x01, 0, 0, 0]) + struct.pack(">I", len(p_nal)) + p_nal)

    r_fd, w_fd = os.pipe()
    stop = threading.Event()
    got: list[tuple[bytes, bool]] = []
    ev1 = threading.Event()
    ev2 = threading.Event()

    def _reader() -> None:
        with os.fdopen(r_fd, "rb", buffering=0) as rf:
            for item in iter_flv_h264_access_units(rf, stop):
                got.append(item)
                if len(got) == 1:
                    ev1.set()
                elif len(got) == 2:
                    ev2.set()

    thr = threading.Thread(target=_reader, daemon=True)
    thr.start()
    try:
        # Write FLV header + avcC + ONLY Frame 1 (NO Frame 2 yet!) -> MUST yield Frame 1 immediately!
        os.write(w_fd, b"FLV\x01\x01\x00\x00\x00\x09\x00\x00\x00\x00" + seq_tag + idr_tag)
        assert ev1.wait(timeout=1.0), "FLV reader stalled waiting for next frame!"
        assert got[0][1] is True
        assert got[0][0] == b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps + b"\x00\x00\x00\x01" + idr_nal

        # Now write ONLY Frame 2 (delta P-frame, NO Frame 3!) -> MUST yield Frame 2 immediately!
        os.write(w_fd, p_tag)
        assert ev2.wait(timeout=1.0), "FLV reader stalled on single delta frame!"
        assert got[1][1] is False
        assert got[1][0] == b"\x00\x00\x00\x01" + p_nal
    finally:
        stop.set()
        try:
            os.close(w_fd)
        except OSError:
            pass
        thr.join(timeout=1.5)


def test_remote_mobile_ui_v63j_viewport_crystal_and_mouse_invariants() -> None:
    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    # Full-viewport zero-clipping desktop layout
    assert "body.tab-live:not(.live-full) .tv-stage {" in html
    assert "flex: 1 1 auto; min-height: 0; height: auto;" in html
    assert "body.tab-live #tvHint { display: none; }" in html
    # WebGL2 fragment shader precision parity (tasks/lessons.md Lesson 2)
    assert "precision highp float;" in html
    assert "precision mediump float;" not in html
    # Crystal 1x over WS allowed up to 2560x1600 (including full frame) and accepted by 0x49
    assert "roi.w <= 2560 && roi.h <= 1600 && _liveWsOpen()" in html
    assert "const allow1x = crystal1xEnabled && !videoHighMotion;" in html
    assert "sampleMotionFromSource(vf);" in html
    # WS error never permanently traps Linux in input-dead HTTP turbo mode
    onerror_idx = html.index("ws.onerror = () => {")
    onclose_idx = html.index("ws.onclose = (event) => {", onerror_idx)
    after_close = html.index("async function runTurboLoop()", onclose_idx)
    assert "liveMode = 'turbo'" not in html[onerror_idx:after_close]
    assert "event.code === 1013" in html[onclose_idx:after_close]
    assert "startWsStream();" in html[onclose_idx:after_close]
    # Coordinate sync & reliable mouse/scroll handlers
    assert "function syncStageBoxFast()" in html
    assert "window.addEventListener('scroll', () => { if (activeTab === 'live') syncStageBoxFast(); }" in html
    assert "if (!isDesktopPointer(ev) || !_rtcInReady()) return;" in html
    assert "const dmScale = ev.deltaMode === 1 ? 40 : (ev.deltaMode === 2 ? 480 : 1);" in html
    # No TDZ: pcTypeTimer declared before stopLive()
    assert html.index("let pcTypeTimer = null;") < html.index("function stopLive()")


def test_linux_mutter_dual_mode_smooth_scroll_and_click_timing() -> None:
    calls: list[tuple[str, Any]] = []

    class _FakeGLib:
        @staticmethod
        def Variant(sig: str, val: Any) -> tuple[str, Any]:
            return (sig, val)

    sess = object.__new__(lrw._MutterSession)
    sess._GLib = _FakeGLib
    sess.mon_left = 0
    sess.mon_top = 0
    sess.mon_w = 1366
    sess.mon_h = 768
    sess.cur_x = 100
    sess.cur_y = 100
    # Simulate a settled non-native session without touching D-Bus.
    sess._positioned = True
    sess._rd_errors = 0
    sess._use_native = False
    sess._pointer_slots = None
    sess.stream_path = "/org/gnome/Mutter/ScreenCast/Stream/u1"
    sess._call_rd = lambda method, variant: calls.append((method, variant))

    # 1) Smooth continuous touch/iPhone scroll (non-multiple of 120, even >120!) -> NotifyPointerAxis
    sess.scroll(0, -40, 100, 100)
    sess.scroll(0, -145, 100, 100)
    assert calls[0][0] == "NotifyPointerAxis"
    assert calls[0][1][0] == "(ddu)"
    assert calls[0][1][1][0] == 0.0 and abs(calls[0][1][1][1] - 26.0) < 0.01
    assert calls[1][0] == "NotifyPointerAxis"
    assert abs(calls[1][1][1][1] - 94.25) < 0.01

    # 2) Discrete physical wheel / step button (exact multiple of 120) -> NotifyPointerAxisDiscrete
    calls.clear()
    sess.scroll(0, -240, 100, 100)
    assert len(calls) == 2
    assert all(m == "NotifyPointerAxisDiscrete" and v == ("(ui)", (0, 1)) for m, v in calls)

    # 3) Physical click emits down then up with non-zero hold (use perf_counter — Windows monotonic has 15.6ms granularity)
    calls.clear()
    t0 = time.perf_counter()
    sess.click(0, False, 100, 100)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms >= 8.0
    btn_calls = [(m, v) for m, v in calls if m == "NotifyPointerButton"]
    assert btn_calls == [
        ("NotifyPointerButton", ("(ib)", (272, True))),
        ("NotifyPointerButton", ("(ib)", (272, False))),
    ]


def test_remote_mobile_ui_v63m_teamviewer_mouse_and_ios_scroll_invariants() -> None:
    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    for token in (
        'id="btnFloatCapsule"',
        'id="btnCapHold"',
        'id="btnCapScrUp"',
        'id="btnCapScrDn"',
        'id="btnCapScrollMode"',
        "queueCursorMoveDelta",
        "_toSmoothScrollUnits",
        "queueSmoothScroll",
        "setDragLock",
        "touchScrollMode",
        "lastInputWasTouch",
        "let duration = dtFactor;",
        "Math.pow(.935, duration)",
        "Math.pow(.92, duration)",
        "touchLab ? (1 - dampV) / .065 : dtFactor",
        "localStorage.getItem('ch_tv_snap') === '1'",
    ):
        assert token in html, f"missing v63m TeamViewer/scroll token: {token}"


def test_linux_mutter_scroll_dual_mode_smooth_vs_discrete_and_click_timing() -> None:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    class _FakeGLib:
        @staticmethod
        def Variant(sig: str, val: tuple[Any, ...]) -> tuple[str, tuple[Any, ...]]:
            return (sig, val)

    sess = object.__new__(lrw._MutterSession)
    sess._GLib = _FakeGLib
    sess.cur_x = 400
    sess.cur_y = 300
    # Simulate a settled non-native session without touching D-Bus.
    sess._positioned = True
    sess._rd_errors = 0
    sess._use_native = False
    sess._pointer_slots = None
    sess.mon_left = 0
    sess.mon_top = 0
    sess.mon_w = 1366
    sess.mon_h = 768
    sess.stream_path = "/org/gnome/Mutter/ScreenCast/Stream/u1"
    sess._call_rd = lambda meth, var: calls.append((meth, var))

    # 1) Smooth iPhone/touchpad scroll (non-multiple of 120) -> continuous pixel NotifyPointerAxis!
    sess.scroll(0, -24, 400, 300)  # already at (400, 300) -> no redundant move!
    assert len(calls) == 1
    assert calls[0][0] == "NotifyPointerAxis"
    assert calls[0][1][0] == "(ddu)"
    assert calls[0][1][1][0] == 0.0 and calls[0][1][1][1] > 14.0 and calls[0][1][1][2] == 0

    # 2) Fast smooth flick (still non-multiple of 120, e.g. -145) -> stays smooth NotifyPointerAxis (never jumps to discrete!)
    calls.clear()
    sess.scroll(18, -145, None, None)
    assert len(calls) == 1
    assert calls[0][0] == "NotifyPointerAxis"
    assert calls[0][1][1][0] > 10.0 and calls[0][1][1][1] > 90.0

    # 3) Discrete mouse wheel / TeamViewer ▲▼ step (exact multiple of 120) -> NotifyPointerAxisDiscrete
    calls.clear()
    sess.scroll(0, -240, None, None)
    assert [c[0] for c in calls] == ["NotifyPointerAxisDiscrete", "NotifyPointerAxisDiscrete"]
    assert all(c[1] == ("(ui)", (0, 1)) for c in calls)

    # 4) Click & double-click emit balanced True/False pairs
    calls.clear()
    sess.click(0, True, 400, 300)
    btn_calls = [c for c in calls if c[0] == "NotifyPointerButton"]
    assert btn_calls == [
        ("NotifyPointerButton", ("(ib)", (272, True))),
        ("NotifyPointerButton", ("(ib)", (272, False))),
        ("NotifyPointerButton", ("(ib)", (272, True))),
        ("NotifyPointerButton", ("(ib)", (272, False))),
    ]


def test_remote_mobile_ui_v63m_teamviewer_mouse_and_ios_smooth_scroll() -> None:
    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    for token in (
        'id="btnFloatCapsule"',
        'id="btnCapHold"',
        'id="btnCapScrUp"',
        'id="btnCapScrDn"',
        'id="btnCapScrollMode"',
        "function queueCursorMoveDelta(",
        "function queueSmoothScroll(",
        "function _toSmoothScrollUnits(",
        "function setDragLock(",
        "function bindCapScrollButton(",
        "let duration = dtFactor;",
        "Math.pow(.935, duration)",
        "Math.pow(.92, duration)",
        "touchLab ? (1 - dampH) / .08 : dtFactor",
        "let snapEnabled = (localStorage.getItem('ch_tv_snap') === '1');",
        "if (dist > 4.5) {",
        "if (tStart.scrollOnly && trackPrev) {",
    ):
        assert token in html, f"missing v63m TeamViewer/iOS token: {token}"


def test_remote_mobile_ui_v63n_zero_lag_iphone_scroll_telex_and_streamlined_ui() -> None:
    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    for token in (
        "const _scrollBuf = new ArrayBuffer(9)",
        "function wsSendScrollBin(dx, dy, pt, unordered = false)",
        "function _scrollGain()",
        "function _flushSmoothScrollNow()",
        "wsSendScrollBin(sendH, sendV, usePt, true);",
        "function flushMobileLiveDiff()",
        "if (ev.isComposing || kbComposing) return;",
        "if (kbDiffTimer === null && Math.abs(raw.length - kbPrevRaw.length) <= 4) {",
        "applyMobileLiveDiff(raw);",
        "if (session === kbSession) flushMobileLiveDiff();",
        "let dockEnabled = (localStorage.getItem('ch_tv_dock') === '1');",
        "let edgeRailEnabled = (localStorage.getItem('ch_tv_edge_rail') === '1');",
        "let radialOrbEnabled = (localStorage.getItem('ch_tv_radial') === '1');",
        'id="btnCapKey"',
        'id="btnPopRadial"',
        'class="tv-pop-adv"',
        "body.tab-live:not(.touch-ui) #btnFitApp",
    ):
        assert token in html, f"missing v63n scroll/typing/UI token: {token}"

    # Verify old slow WebRTC backspace split workaround is removed (handled atomically in chimera-rtc.exe)
    assert "if (bs > 0 && _rtcCtrlReady() && !_liveWsOpen())" not in html


def test_phantom_surface_v64a_48_tile_crystal_nack_gcc_and_high_flv() -> None:
    from chimera_tp.platform import rtc_bridge as rb

    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    # 1) 48-Tile Zero-Blink Persistent Crystal 4:4:4 Compositor + 0x47 Telemetry + 120Hz Scroll Prediction + Valid Mobile Preset
    for token in (
        "const CRYSTAL_COLS = 8, CRYSTAL_ROWS = 6, CRYSTAL_N = 48;",
        "function invalidateCrystalTile(",
        "function invalidateCrystalAroundPoint(",
        "function markCrystalTilesForBox(",
        "function hasDirtyCrystalTiles(",
        "if (keepExisting) {",
        "else if (tag === 0x47 && ab.byteLength >= 12)",
        "scrollPredY",
        "crystalTiles: crystalCrispCount + '/' + CRYSTAL_N",
        "isTouchDevice ? '1920:60:5500' : '1920:60:12000'",
        "if (wsRttMs > 210)",
    ):
        assert token in html, f"missing v64a PHANTOM-SURFACE UI token: {token}"
    assert "'1280:60:2400'" not in html

    # 2) High Profile and a bounded VBV in the Windows WS path.
    src_h264 = Path("chimera_tp/platform/h264_stream.py").read_text(encoding="utf-8")
    for token in (
        '"-profile:v", "high"',
        '"-preset", "p3"',
        '"-f", "flv", "-flvflags", "no_duration_filesize"',
        "iter_flv_h264_access_units(proc.stdout, stop_event)",
        "vbv_max = bitrate_k",
        "vbv_buf = max(350, bitrate_k // 3)",
        "vbv-maxrate={vbv_max}:vbv-bufsize={vbv_buf}",
        "window.wait(stop_event)",
    ):
        assert token in src_h264, f"missing v64a Windows WS High/FLV token: {token}"

    # 3) WebRTC bridge tight 0.75-1.0s periodic IDR + generous VBV br//2
    src_rtc = Path("chimera_tp/platform/rtc_bridge.py").read_text(encoding="utf-8")
    assert "vbv_buf = max(1200, br // 2)" in src_rtc
    assert "gop = max(30, min(eff_fps, 60))" in src_rtc
    assert rb.find_rtc_binary() is not None


def test_phantom_surface_v64b_native_nvenc_autopilot_and_spotlight() -> None:
    import ctypes
    from chimera_tp.platform import rtc_bridge as rb
    from chimera_tp.omega_spine import release_conductor as rcond

    html = ui.render_remote_html(
        hub_name="win-desktop",
        default_peer="svhome",
        peers=["svhome", "win-desktop"],
    ).decode("utf-8")

    # 1) 1-Tap Autopilot UI, hidden manual pickers & windowed desktop floatbar, CHIMERA Spotlight, 0x4A GPU dirty rects, 4:4:4 probe
    for token in (
        "#liveQuality, #btnLiveStreamMode { display: none !important; }",
        "body.tab-live:not(.live-full):not(.touch-ui) #tvFloatBar { display: none !important; }",
        'id="btnAutoPilot"',
        'id="btnSpotlight"',
        'id="tvSpotlight"',
        'id="tvSpotHealth"',
        'id="btnPopAutoPilot"',
        'id="btnPopChroma444"',
        "function toggleAutoPilotMode(",
        "function invalidateCrystalRect(",
        "function downloadLiveScreenshot(",
        "else if (tag === 0x4A && ab.byteLength >= 10)",
        "codec: 'avc1.F4002A'",
        "&chroma444=1",
    ):
        assert token in html, f"missing v64b Autopilot/Spotlight/Silicon token: {token}"

    # 2) ReleaseConductor tracks chimera_nvenc.dll on Windows & rtc_bridge finds/mirrors it
    if os.name == "nt":
        assert "chimera_tp/_bin/chimera_nvenc.dll" in rcond._host_native_relpaths()
        dll_path = rb.find_nvenc_dll()
        assert dll_path is not None and Path(dll_path).is_file()
        dll = ctypes.WinDLL(dll_path)
        ver, caps = ctypes.c_int32(0), ctypes.c_int32(0)
        dll.chimera_nvenc_probe.argtypes = [ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_int32)]
        dll.chimera_nvenc_probe.restype = ctypes.c_int32
        rc = dll.chimera_nvenc_probe(ctypes.byref(ver), ctypes.byref(caps))
        assert rc == 0 and (caps.value & 1) == 1 and (caps.value & (1 << 4)) != 0


def test_mobile_remote_entry_and_auto_online_peer_v64d() -> None:
    """Guard against mobile Dashboard Remote-button clipping, offline-peer hangs, and WS races."""
    from chimera_tp.platform import remote_mobile_ui as ui
    from chimera_tp.universe_ui import UNIVERSE_DASHBOARD_HTML

    # 1) Main Dashboard '/' must stack #top cleanly on phones (<=680px) so #btn-remote-hub never clips
    for token in (
        "#top{flex-direction:column;align-items:stretch",
        "#top>.row{flex-wrap:wrap;flex-shrink:1}",
        "#btn-remote-hub{order:-1",
        'href="/remote?peer=${encodeURIComponent(n)}&amp;tab=live"',
    ):
        assert token in UNIVERSE_DASHBOARD_HTML, f"missing mobile Dashboard token: {token}"

    # 2) /remote must auto-switch off offline default peers, guard H.264 configure, prevent duplicate WS, and fit <=520px
    html = ui.render_remote_html(
        default_peer="DaoChienThang",
        peers=["DaoChienThang", "win-desktop", "svhome"],
        hub_name="svhome",
    ).decode("utf-8")
    for token in (
        "let userPickedPeer = Boolean(qsPeer);",
        "function pickBestOnlinePeer(",
        "function maybeAutoSwitchOnlinePeer(",
        "if (reqPeer !== currentPeer) return;",
        "CHIMERA H.264 VideoDecoder configure error:",
        "const myGen = ++wsSessionGen;",
        ".tv-inline-bar #btnCodeLossless,",
        "#tvFloatBar #btnFloatRetina,",
    ):
        assert token in html, f"missing v64d mobile Remote token: {token}"
