"""Preview acceptance checks using only a fake peer and ephemeral loopback sockets."""
from __future__ import annotations

import http.client
import json
import queue
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("websockets.sync.client")
from websockets.sync.client import connect

from benchmarks import serve_remote_preview as preview


class FakeRelay:
    def __init__(self):
        self.opened = threading.Event()
        self.closed = threading.Event()
        self.input = queue.Queue()
        self.output = queue.Queue()
        self.request = None

    def connect(self, request, **options):
        self.request = request
        self.opened.set()
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed.set()

    def send(self, payload):
        self.input.put(payload)

    def recv(self, timeout):
        try:
            return self.output.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None


@pytest.fixture
def local(monkeypatch):
    fake = FakeRelay()
    monkeypatch.setattr(preview, "connect", fake.connect)
    with preview.LocalPreview("fixture", 0) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield server, fake
        finally:
            server.shutdown()
            worker.join(timeout=2)


def request(server, route, *, headers=None, data=None):
    channel = http.client.HTTPConnection(server.host, timeout=3)
    try:
        channel.request("GET" if data is None else "POST", route, headers=headers or {}, body=data)
        response = channel.getresponse()
        return response.status, response.headers, response.read()
    finally:
        channel.close()


@pytest.mark.parametrize("problem", [
    None, "host", "port", "uuid", "suffix", "method", "kind", "redirect", "mime", "status",
])
def test_webkit_viewer_only_ignores_local_image_decodes(problem):
    from types import SimpleNamespace

    pytest.importorskip("playwright.sync_api")
    from benchmarks.check_remote_webkit import WebKitViewer
    from benchmarks.display_clients import local_image_blob

    viewer = WebKitViewer.__new__(WebKitViewer)
    viewer.base = "http://127.0.0.1:16584"
    viewer.local_images = 0
    viewer.errors = []
    url = "blob:" + viewer.base + "/13289b0a-f190-4cde-8ef6-54840a0133db"
    if problem == "host":
        url = url.replace("127.0.0.1", "example.org")
    elif problem == "port":
        url = url.replace("16584", "16585")
    elif problem == "uuid":
        url = url[:-1] + "g"
    elif problem == "suffix":
        url += "?more=1"
    request = SimpleNamespace(url=url, method="POST" if problem == "method" else "GET",
                              resource_type="script" if problem == "kind" else "xhr")
    response = SimpleNamespace(
        url=url + "/other" if problem == "redirect" else url,
        request=request, status=302 if problem == "status" else 200,
        headers={"content-type": "application/json" if problem == "mime" else "image/png"},
    )
    assert local_image_blob(request, viewer.base) is (problem in (None, "redirect", "mime", "status"))
    viewer.network(response)
    assert viewer.local_images == int(problem is None)
    assert len(viewer.errors) == int(problem is not None)
    if problem is None:
        request.resource_type = "image"
        response.headers["content-type"] = "image/jpeg"
        viewer.network(response)
        assert viewer.local_images == 2 and not viewer.errors


def test_preview_exposes_only_the_expected_view(local):
    server, fake = local
    assert server.server_address[0] == "127.0.0.1"
    status, headers, _ = request(server, "/")
    assert status == 302 and headers["Location"] == server.route
    status, headers, data = request(server, server.route)
    assert status == 200
    assert b"new VideoSession" in data and b"ch_tv_clipsync', '0'" in data
    assert headers["Cache-Control"] == "no-store"
    assert "clipboard-write=()" in headers["Permissions-Policy"]
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert request(server, "/health", headers={"Origin": "https://example.invalid"})[0] == 403
    assert request(server, server.route, headers={"Host": "example.invalid"})[0] == 403
    assert request(server, "/remote/ws?peer=fixture")[0] == 403
    assert request(server, "/remote/ws?peer=fixture", headers={"Origin": server.origin})[0] == 400
    assert request(server, "/remote/roi")[0] == 204
    assert request(server, "/remote/audio-ws")[0] == 404
    reply = request(server, "/v1/topology/remote-control", data=b"{}")
    assert json.loads(reply[2]) == {"ok": False, "error": "view_only"}
    assert not fake.opened.is_set()


def test_preview_bounds_video_and_pins_the_peer():
    params = parse_qs("peer=fixture&monitor=9&w=8000&fps=120&br=1&cursor=1&chroma444=1&other=value")
    parsed = urlsplit(preview.video_request("fixture", params))
    assert parsed.netloc == "127.0.0.1:9780" and parsed.path == "/remote/ws"
    query = parse_qs(parsed.query)
    assert query["w"] == ["3840"] and query["fps"] == ["60"] and query["br"] == ["800"]
    assert query["peer"] == ["fixture"] and query["monitor"] == ["1"] and query["cursor"] == ["0"]
    assert query["chroma444"] == ["1"] and "other" not in query
    for bad in ["peer=other", "peer=fixture&peer=other", "peer=fixture&w=nan", "peer=fixture&codec=audio"]:
        with pytest.raises(ValueError):
            preview.video_request("fixture", parse_qs(bad))


def test_preview_filters_both_directions_and_releases_peer(local):
    server, fake = local
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&codec=h264&adaptive=1&copyrect=1"
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None) as browser:
        assert fake.opened.wait(1)
        assert "adaptive=1" in fake.request and "copyrect=1" in fake.request
        for payload in (b"\x01move", b"\x02mouse", b"\x17clipboard", b"\x11{}", b"\x10key",
                        b"\x15extra", b"\x14", b"\x12", b'\x17{"type":"enable","enabled":false}'):
            browser.send(payload)
        # A legal control message fences all the earlier samples in wire order.
        allowed = (b"\x14\0\1", b"\x12" + bytes(8), b"\x15")
        for payload in allowed:
            browser.send(payload)
        assert [fake.input.get(timeout=2) for _ in allowed] == list(allowed)
        assert fake.input.empty()
        for payload in (b"\x17ignored", "ignore", b"\x13", b"\x48h264", b"\x54png", b"\x13" + bytes(8)):
            fake.output.put(payload)
        assert browser.recv(timeout=2) == b"\x48h264"
        assert browser.recv(timeout=2) == b"\x54png"
        assert browser.recv(timeout=2) == b"\x13" + bytes(8)
        browser.send(b'\x11{"force_full":true,"max_width":1280}')
        assert fake.closed.wait(2)
    assert fake.input.empty()
    summary = json.loads(request(server, "/health")[2])
    assert summary["active"] == 0 and summary["video"] == 2
    assert summary["disabled_sync"] == 1 and summary["blocked"] == 7
    assert summary["sessions"] == summary["ack"] == summary["renegotiate"] == 1


@pytest.mark.parametrize("reason", ["guest_slot_busy", "cpu_pressure", "host_load"])
def test_preview_rechecks_capacity_without_opening_duplicate_streams(monkeypatch, reason):
    from benchmarks import standby_video as standby
    from chimera_tp.platform import work_admission

    calls, pauses = [], []

    def assess(policy, *, peer):
        assert peer == "fixture" and policy is standby.LIMITS
        calls.append(reason)
        return {"accepted": len(calls) == 3, "reason": reason}

    monkeypatch.setattr(work_admission, "peer_assessment", assess)
    standby.admit_view("fixture", pause=pauses.append)
    assert len(calls) == 3 and 0 < sum(pauses) < 2


@pytest.mark.parametrize(("reason", "calls"), [
    ("guest_slot_busy", 4), ("cpu_pressure", 4), ("host_load", 4),
    ("service_unhealthy", 1), ("ssh_timeout", 1), ("thermal", 1), ("unknown_secret", 1),
])
def test_preview_never_downgrades_guards_or_exposes_remote_diagnostics(monkeypatch, reason, calls):
    from benchmarks import standby_video as standby
    from chimera_tp.platform import work_admission

    attempts, pauses = [], []

    def assess(*args, **kwargs):
        attempts.append(1)
        return {"accepted": False, "reason": reason, "health": {"details": "private"}}

    monkeypatch.setattr(work_admission, "peer_assessment", assess)
    with pytest.raises(standby.PreviewDeferred) as info:
        standby.admit_view("fixture", pause=pauses.append)
    assert len(attempts) == calls and len(pauses) == calls - 1 and sum(pauses) <= 2
    assert "private" not in str(info.value) and "unknown_secret" not in str(info.value)


def test_busy_viewer_receives_retry_code_and_only_a_category(local):
    from benchmarks.standby_video import PreviewDeferred
    from websockets.exceptions import ConnectionClosedError

    server, fake = local

    def defer(url):
        raise PreviewDeferred("guest_slot_busy")

    server.upstream = defer
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&codec=h264&w=1920"
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None) as browser:
        with pytest.raises(ConnectionClosedError) as error:
            browser.recv(timeout=2)
        assert error.value.rcvd.code == 1013
        assert error.value.rcvd.reason == "guest_slot_busy"
    _, _, data = request(server, "/health")
    summary = json.loads(data)
    assert summary["deferred_guest_slot_busy"] == 1
    assert summary["active"] == summary["sessions"] == 0
    assert not fake.opened.is_set()


def _profile():
    return dict(max_width=1280, bitrate_kbps=3200, fps=60, quality=74, chroma444=False,
                force_full=True, monitor=1, cursor=False)


def test_pinned_profile_is_numeric_only_and_cannot_be_sent_as_ordinary_control():
    import io
    from types import SimpleNamespace
    from benchmarks.standby_video import PipeConnection, video_profile

    expected = bytes.fromhex("11 05 00 0c 80 3c 4a 00")
    assert video_profile(_profile()) == expected
    pipe = PipeConnection([])
    pipe.proc = SimpleNamespace(stdin=io.BytesIO())
    with pytest.raises(ValueError):
        pipe.send_profile(_profile())
    pipe.profiles = True
    with pytest.raises(ValueError):
        pipe.send(expected)
    assert not pipe.proc.stdin.getvalue()
    pipe.send_profile(_profile())
    assert pipe.proc.stdin.getvalue() == len(expected).to_bytes(4, "big") + expected


@pytest.mark.parametrize("edit", [
    {"monitor": 0}, {"monitor": True}, {"cursor": 1}, {"force_full": 1}, {"chroma444": 0},
    {"max_width": True}, {"max_width": 4096}, {"max_width": "1280"}, {"fps": 61},
    {"quality": 0}, {"bitrate_kbps": 800.0}, {"bitrate_kbps": 24001}, {"op": "type_text"},
    {"clipboard": True}, {"_video_epoch": 100}, {"audio": True}, {"peer": "other"},
])
def test_pinned_profile_rejects_malformed_or_nonvideo_fields(edit):
    from benchmarks.standby_video import video_profile
    with pytest.raises(ValueError):
        video_profile({**_profile(), **edit})


def test_real_worker_filter_rebuilds_only_allowed_display_settings():
    import io
    import struct
    from benchmarks.standby_video import WORKER, video_profile
    from chimera_tp.platform.linux_remote_worker import _read_exact_stream

    # Run just the pure framing filter from the pinned worker. Do not
    # initialize any remote transport, compositor or clipboard.
    ns = {"read": _read_exact_stream, "json": json, "struct": struct}
    body = WORKER[WORKER.index("def video_only"):WORKER.index("worker._read_exact_stream = video_only")]
    exec(compile(body, "standby-filter", "exec"), ns)
    read = ns["video_only"]
    rec = video_profile(_profile())
    invalid = [rec[:-1], bytes(8), b"\x10" + rec[1:], rec[:-1] + b"\x02",
               rec[:1] + bytes(2) + rec[3:], rec[:3] + bytes(2) + rec[5:],
               rec[:5] + b"\xff" + rec[6:], rec[:6] + b"\xff" + rec[7:]]
    for payload in invalid:
        assert read(io.BytesIO(struct.pack("!I", 8) + payload), 4) is None
    for invalid_control in (b"\x10", b"\x03ab", b"\x17" + bytes(8)):
        reader = io.BytesIO(struct.pack("!I", len(invalid_control)) + invalid_control)
        length = int.from_bytes(read(reader, 4), "big")
        assert read(reader, length) is None
    for invalid_mode in (b"\x18", b"\x18\x02", b"\x18\0\0", b"\x11\1", b"\x10\0"):
        reader = io.BytesIO(struct.pack("!I", len(invalid_mode)) + invalid_mode)
        length = int.from_bytes(read(reader, 4), "big")
        assert length == len(invalid_mode) and read(reader, length) is None
    for allowed in (b"\x15", b"\x14\0\x07", b"\x12" + bytes(8), b"\x18\x01", b"\x18\x00"):
        reader = io.BytesIO(struct.pack("!I", 8) + rec + struct.pack("!I", len(allowed)) + allowed)
        length = int.from_bytes(read(reader, 4), "big")
        packet = read(reader, length)
        assert len(packet) == length and packet[0] == 0x11
        assert json.loads(packet[1:]) == {k: v for k, v in _profile().items() if k not in ("monitor", "cursor")}
        assert read(reader, int.from_bytes(read(reader, 4), "big")) == allowed
        assert read(reader, 4) is None


@pytest.mark.parametrize("standby", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_preview_config_precedes_first_avc_only_when_negotiated(local, monkeypatch, standby, enabled):
    import struct
    from types import SimpleNamespace

    monkeypatch.delenv("CHIMERA_AVC_INIT", raising=False)
    server, fake = local
    if standby:
        server.standby = SimpleNamespace(open=fake.connect, epoch="verified-lab")
    flags = "codec=h264&desktop=1&adaptive=1&chroma444=1&copyrect=1&switch=1"
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&{flags}&avcinit={int(enabled)}"
    head = struct.pack(">BBHIHH", 0x48, 0x11, 1, 42, 1366, 768) + bytes(13)
    sps, pps = bytes.fromhex("67 f4 00 1f 91 02"), bytes.fromhex("68 ce 01")
    picture = head + b"\0\0\1" + b"\0\0\1".join((sps, pps, b"\x65\x02"))
    hint = struct.pack(">BBHHHH", 0x58, 1, 1366, 768, len(sps), len(pps)) + sps + pps
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None) as browser:
        assert fake.opened.wait(2) and ("avcinit=1" in fake.request) == enabled
        for data in (hint, b"\x01input", b"\x14\0\1"):
            browser.send(data)
        assert fake.input.get(timeout=2) == b"\x14\0\1"
        assert fake.input.empty()
        fake.output.put(b"\x54png")
        if not standby:
            fake.output.put(hint)
        for data in (picture, hint, picture):
            fake.output.put(data)
        assert browser.recv(timeout=2) == b"\x54png"
        if enabled:
            assert browser.recv(timeout=2) == hint
        assert [browser.recv(timeout=2) for _ in range(2)] == [picture, picture]
    assert fake.closed.wait(2)
    assert server.counts["avc_config"] == int(enabled)
    assert server.counts["video"] == 3 and server.counts["blocked"] == 2


def test_view_only_codec_switch_keeps_strict_framing_both_ways(local):
    from types import SimpleNamespace
    from benchmarks.standby_video import PipeConnection, video_args

    connection = PipeConnection([])
    for record in (b"\x18", b"\x18\x00", b"\x18\x02", b"\x18\x01\x00"):
        with pytest.raises(ValueError):
            connection.send(record)
    opts = video_args("ws://127.0.0.1:9780/remote/ws?codec=tile&switch=1")
    assert opts[opts.index("--switch") + 1] == "0"
    server, fake = local
    fake.switchable = True
    server.standby = SimpleNamespace(open=fake.connect, epoch="verified-lab")
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&codec=h264&switch=1"
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None) as browser:
        assert fake.opened.wait(2) and "switch=1" in fake.request
        for outbound in (b"\x18", b"\x18\x02", b"\x18\x00\x01", b"\x18\x01", b"\x18\x00"):
            browser.send(outbound)
        assert [fake.input.get(timeout=2) for _ in range(2)] == [b"\x18\x01", b"\x18\x00"]
        for frame in (b"V", b"V\x02\x01\0\0", b"V\x01\x02\0\0", b"V\x01\x01\x03\x01"):
            fake.output.put(frame)
        assert browser.recv(timeout=2) == b"V\x01\x01\x03\x01"
    summary = json.loads(request(server, "/health")[2])
    assert summary["blocked"] == 3 and summary["mode_updates"] == 2
    assert fake.input.empty()


def test_pinned_preview_switches_profile_with_no_control_or_reconnect(local):
    from types import SimpleNamespace
    from benchmarks.standby_video import video_profile
    server, fake = local
    server.standby = SimpleNamespace(open=fake.connect, epoch="test-desktop")
    fake.profiles = True
    fake.send_profile = lambda obj: fake.input.put(video_profile(obj))
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&codec=h264&desktop=1"
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None) as browser:
        assert fake.opened.wait(1)
        browser.send(b"\x11" + json.dumps({**_profile(), "clipboard": True}).encode())
        browser.send(b"\x11" + json.dumps(_profile()).encode())
        browser.send(b"\x14\0\x07")
        assert fake.input.get(timeout=2) == video_profile(_profile())
        assert fake.input.get(timeout=2) == b"\x14\0\x07"
        assert fake.input.empty() and not fake.closed.is_set()
        summary = json.loads(request(server, "/health")[2])
        assert summary["blocked"] == 1 and summary["profile_updates"] == 1
        assert summary["active"] == 1 and not summary.get("renegotiate")


def test_busy_preview_closes_cleanly_in_chrome_with_a_pending_ping(local):
    """A viewer sends its initial ping while the standby is being admitted."""
    import os
    import time
    from pathlib import Path
    from benchmarks.standby_video import PreviewDeferred

    pw = pytest.importorskip("playwright.sync_api")
    server, fake = local

    def defer(url):
        time.sleep(.2)
        raise PreviewDeferred("host_load")

    server.upstream = defer
    with pw.sync_playwright() as player:
        chrome = os.getenv("CHIMERA_LAB_CHROME")
        if not chrome and os.name == "nt":
            installed = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
            if installed.is_file():
                chrome = str(installed)
        if not chrome and not Path(player.chromium.executable_path).is_file():
            pytest.skip("requires Chrome or Playwright Chromium")
        browser = player.chromium.launch(headless=True, executable_path=chrome)
        try:
            page = browser.new_page()
            page.add_init_script("""
                window.closes = [];
                window.WebSocket = class extends WebSocket {
                    constructor(...args) {
                        super(...args);
                        this.addEventListener('close', ev => {
                            window.closes.push([ev.code, ev.reason, ev.wasClean]);
                        });
                    }
                };
            """)
            page.goto(server.origin + "/")
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not page.evaluate("window.closes.length"):
                page.wait_for_timeout(35)
            assert page.evaluate("window.closes[0]") == [1013, "host_load", True]
            assert "đang bận" in page.locator("#tvFloatStat").text_content()
            assert not fake.opened.is_set() and fake.input.empty()
        finally:
            browser.close()


def test_preview_audit_distinguishes_cumulative_ack_and_unfinished_tail():
    from benchmarks.check_remote_web import PresentationAudit

    audit = PresentationAudit()
    for seq in (65534, 65535):
        audit.received(b"H\x01" + seq.to_bytes(2, "big") + bytes(23))
    audit.sent(b"\x14\xff\xff")
    audit.received(b"V\x01\x01\xff\xff")
    audit.received(b"T\x07\x00\x00" + bytes(19))
    audit.sent(b"\x14\x00\x00")
    audit.received(b"T\x07\x00\x01" + bytes(19))
    row = audit.summary()
    assert row["packets"] == 4 and row["acks"] == 2
    assert row["covered"] == 3 and row["cumulative_extra"] == 1
    assert row["outstanding"] == 1 and row["max_outstanding"] == 2
    assert row["last_seq"] == 1 and row["last_ack"] == 0 and not row["errors"]


@pytest.mark.parametrize("fault", ["future", "duplicate", "truncated", "malformed", "window", "gap"])
def test_preview_audit_rejects_spurious_credits_gaps_and_overrun(fault):
    from benchmarks.check_remote_web import PresentationAudit

    audit = PresentationAudit()
    audit.received(b"H\x01\x00\x01" + bytes(22))
    if fault == "future":
        audit.sent(b"\x14\x00\x02")
    elif fault == "duplicate":
        audit.sent(b"\x14\x00\x01")
        audit.sent(b"\x14\x00\x01")
    elif fault == "truncated":
        audit.received(b"H\x00\x00")
    elif fault == "malformed":
        audit.sent(b"\x14\x00\x01\x99")
    elif fault == "window":
        audit.received(b"T\x00\x00\x02" + bytes(19))
        audit.received(b"T\x00\x00\x03" + bytes(19))
    elif fault == "gap":
        audit.received(b"T\x00\x00\x05" + bytes(19))
    assert audit.summary()["errors"]


def test_preview_reports_packet_interrupted_before_socket_write(local, monkeypatch):
    server, fake = local
    real_send = preview.remote_ws.ws_send_frame

    def reject_video(sock, opcode, payload, lock, *rest, **kwargs):
        if opcode == 2 and payload.startswith(b"H"):
            return False
        return real_send(sock, opcode, payload, lock, *rest, **kwargs)

    monkeypatch.setattr(preview.remote_ws, "ws_send_frame", reject_video)
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&codec=h264"
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None):
        assert fake.opened.wait(1)
        fake.output.put(b"H" + bytes(26))
        assert fake.closed.wait(2)
    stats = json.loads(request(server, "/health")[2])
    assert stats["video"] == stats["video_unsent"] == 1
    assert stats["video_written"] == stats["ack"] == 0


@pytest.mark.parametrize("field", ["covered", "outstanding", "acks", "max_outstanding",
                                    "last_seq", "relay_minus_received", "video_written"])
def test_web_credit_report_rejects_mutated_counts(field):
    from benchmarks.report_remote_web import credits

    audit = {"packets": 4, "acks": 2, "covered": 3, "cumulative_extra": 1, "outstanding": 1,
             "max_outstanding": 2, "last_seq": 0, "last_ack": 65535, "errors": []}
    delta = {"video": 5, "video_written": 4, "video_unsent": 1, "ack": 2}
    log = {"connections": 1, "credit_audit": [audit], "transport_delta": delta,
           "relay_minus_received": 1, "written_minus_received": 0, "sent_minus_relay_acks": 0}
    assert credits(log)["covered"] == 3
    record = audit if field in audit else (delta if field in delta else log)
    record[field] += 1
    with pytest.raises(ValueError):
        credits(log)


@pytest.mark.parametrize(("flags", "expected"), [
    ("&adaptive=1&copyrect=1&switch=1", True),
    ("&adaptive=1&copyrect=1", False),
    ("&adaptive=1&switch=1", False),
    ("&copyrect=1&switch=1", False),
    ("&adaptive=1&copyrect=1&switch=1&chroma444=1", False),
])
def test_touch_lossless_base_requires_the_complete_mobile_handshake(flags, expected):
    from benchmarks.standby_video import video_args

    endpoint = "ws://127.0.0.1:9780/remote/ws?codec=h264&tiles420=1"
    argv = video_args(endpoint + flags)
    assert ("--tiles420" in argv) is expected
    if expected:
        assert argv[argv.index("--tiles420")+1] == "1"
    assert "--tiles420" not in video_args(endpoint.replace("h264", "tile") + flags)


@pytest.mark.parametrize("profile", ["tiles420=1", "chroma444=1&desktop=1"])
def test_preview_forwards_repeated_edges_only_with_negotiated_profile(profile):
    from benchmarks.standby_video import video_args

    prefix = "ws://127.0.0.1:9780/remote/ws?codec=h264&"
    parts = ["switch=1", "copyrect=1", "adaptive=1", "repeat=1", profile]
    args = video_args(prefix + "&".join(parts))
    assert args[args.index("--repeat-rows")+1] == "1"
    for index in range(len(parts)):
        url = prefix + "&".join(parts[:index] + parts[index+1:])
        assert "--repeat-rows" not in video_args(url)
    assert "--repeat-rows" not in video_args(prefix.replace("h264", "tile") + "&".join(parts))


def test_tile_surface_status_does_not_enable_control_or_video_switching(local):
    from types import SimpleNamespace
    from benchmarks.standby_video import PipeConnection, video_args

    prefix = "ws://127.0.0.1:9780/remote/ws?codec=tile&"
    required = ["surface=1", "copyrect=1", "lossless=1"]
    optional = ["columns=1", "repeat=1", "switch=1"]
    for absent in required:
        settings = video_args(prefix + "&".join(opt for opt in required + optional if opt != absent))
        assert set(settings).isdisjoint({"--surface", "--repeat-rows", "--columns"})
    args = video_args(prefix + "&".join(required + optional))
    for key in ("--surface", "--columns", "--repeat-rows"):
        assert args[args.index(key) + 1] == "1"
    assert args[args.index("--switch") + 1] == "0"
    with pytest.raises(ValueError):
        PipeConnection([], surface=True).send(b"\x18\x00")

    server, fake = local
    fake.surface = True
    server.standby = SimpleNamespace(open=fake.connect, epoch="verified-lab")
    endpoint = f"ws://{server.host}/remote/ws?peer=fixture&codec=tile&" + "&".join(required + optional)
    with connect(endpoint, origin=server.origin, close_timeout=1, proxy=None) as browser:
        assert fake.opened.wait(2) and "surface=1" in fake.request
        for command in (b"\x18\x00", b"\x18\x01", b"\x10{}", b"\x01\0\0\0\0"):
            browser.send(command)
        browser.send(b"\x14\0\x01")
        assert fake.input.get(timeout=2) == b"\x14\0\x01"
        for status in (b"V\x01\0\0\0", b"V\x01\x01\x01\x01", b"V\x01\x01\0\0"):
            fake.output.put(status)
        assert browser.recv(timeout=2) == b"V\x01\x01\0\0"
    assert fake.input.empty()


@pytest.mark.parametrize("codec", ["tile&surface=1&lossless=1", "h264&switch=1&adaptive=1&tiles420=1"])
def test_view_only_never_forwards_pixel_capability_or_its_input(local, codec):
    from benchmarks.standby_video import PipeConnection, video_args

    server, fake = local
    path = f"/remote/ws?peer=fixture&codec={codec}&copyrect=1&axis=1"
    assert "--axis" not in video_args("ws://127.0.0.1:9780" + path)
    pixel = b"\x05\x00\x00\x00\x00\x78\x00\x01\x00\x01"
    with pytest.raises(ValueError):
        PipeConnection([], surface=codec.startswith("tile")).send(pixel)
    with connect(f"ws://{server.host}" + path, origin=server.origin, close_timeout=1, proxy=None) as browser:
        assert fake.opened.wait(1)
        assert "axis" not in parse_qs(urlsplit(fake.request).query)
        browser.send(pixel)
        browser.send(b"\x14\x00\x01")
        assert fake.input.get(timeout=2) == b"\x14\x00\x01"
        fake.output.put(b"\x57\x01\x01")
        fake.output.put(b"\x54png")
        assert browser.recv(timeout=2) == b"\x54png"
    assert fake.input.empty()


@pytest.mark.parametrize("profile", [
    "codec=h264&switch=1&adaptive=1&copyrect=1&tiles420=1",
    "codec=h264&switch=1&adaptive=1&copyrect=1&chroma444=1&desktop=1",
    "codec=tile&surface=1&copyrect=1&lossless=1",
])
def test_preview_negotiates_atlas_with_repeated_edges_and_keeps_input_off(profile):
    from benchmarks.standby_video import video_args

    fields = ["peer=fixture", "atlas=1", "repeat=1", "axis=1"]
    options = profile.split("&")[1:]

    def make_url(parts):
        query = "&".join([profile.split("&")[0], *parts])
        return preview.video_request("fixture", parse_qs(query))

    endpoint = make_url(fields + options)
    assert "axis" not in parse_qs(urlsplit(endpoint).query)
    args = video_args(endpoint)
    assert args[args.index("--atlas") + 1] == "1"
    assert "--axis" not in args
    for missing in fields[1:3] + options:
        remaining = [field for field in fields + options if field != missing]
        assert "--atlas" not in video_args(make_url(remaining)), missing
    with pytest.raises(ValueError):
        make_url(fields + options + ["atlas=1"])
    with pytest.raises(ValueError):
        video_args(endpoint + "&atlas=1")
    assert "--atlas" not in video_args(endpoint.replace("atlas=1", "atlas=0"))
