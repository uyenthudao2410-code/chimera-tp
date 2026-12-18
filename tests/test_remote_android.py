"""Verify the Android test origin without sending any commands to Android or a desktop."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import struct
import urllib.error
import urllib.request

import pytest

from benchmarks.bench_remote_android import geometry, score_input, timings
from benchmarks.remote_android_input import Emulator, emulator_serial, physical
from benchmarks.remote_android_lab import serve


@pytest.mark.parametrize("value", ["", "*", "10.0.0.1:5555", "R3CN0TEST", "127.0.0.1:123456",
                                   "127.0.0.1:80", "emulator-1", "emulator-5554;echo"])
def test_emulator_only(value):
    with pytest.raises(ValueError):
        emulator_serial(value)


def test_emulator_rejects_background_input(monkeypatch):
    device = Emulator(Path("missing"), "emulator-5554")
    device.started = True
    invoked = []

    def run(*args):
        invoked.append(args)
        return "mCurrentFocus=Window{abc u0 dev.chimera.other/.Screen}"

    monkeypatch.setattr(device, "command", run)
    with pytest.raises(RuntimeError, match="foreground"):
        device.tap({}, 4, 3)
    assert invoked == [("shell", "dumpsys", "window", "windows")]


def view_fixture():
    return {
        "width": 390, "height": 844, "input": "touch", "scroll": "true",
        "state": {"left": 6, "top": 164, "width": 378, "height": 608, "scale": 1},
        "controls": {k: [0, 0, 36, 38, True]
                     for k in ("btnFloatMode", "btnCapKey", "btnFloatZoom", "btnCapScrollMode")},
        "viewport": [390, 844, 1], "dpr": 2.75,
    }


def test_physical_target_and_hit_testing():
    view = view_fixture()
    assert geometry(view, wide=False) == (195, 468)
    assert physical(view, 195, 468) == (536, 1287)
    view["controls"]["btnCapKey"][-1] = False
    with pytest.raises(ValueError):
        geometry(view, wide=False)
    with pytest.raises(ValueError):
        physical(view, -1, 95)
    view["viewport"][2] = 2
    with pytest.raises(ValueError):
        physical(view, 195, 468)


def sample():
    return dict(view_fixture(), kind="tap", frame=5, events=[
        [2, "touchstart", True, 2, [[195, 468]]],
        [5, "touchend", True, 5, []],
        [6, "send", *struct.pack(">BBBhh", 3, 0, 0, 683, 384)],
    ], response=[[9, "receive", 5], [10, "ack", 5], [18, "raf", 5]])


def test_uses_real_draw_ack_rather_than_timer_or_next_vsync():
    row = sample()
    assert score_input(row) == dict(x=683, y=384, release_to_ack_ms=5,
                                    command_to_ack_ms=4, decode_ms=1)
    row["response"][1][2] = 6
    with pytest.raises(ValueError):
        timings(row)


@pytest.mark.parametrize("corruption", ("repeat", "lost", "outside", "untrusted", "cancel", "early"))
def test_corrupt_android_tap_is_rejected(corruption):
    row = sample()
    if corruption == "repeat":
        row["events"].append(row["events"][-1])
    elif corruption == "lost":
        row["response"] = []
    elif corruption == "outside":
        row["events"][0][4][0][0] -= 33
    elif corruption == "untrusted":
        row["events"][1][2] = False
    elif corruption == "cancel":
        row["events"][1][1] = "touchcancel"
    elif corruption == "early":
        row["response"][0][0] = 1
        row["response"][1][0] = 4
    with pytest.raises(ValueError):
        score_input(row)


def test_browser_server_rotates_restricted_dynamic_port_and_closes_every_socket(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from benchmarks import display_transport

    low = list(range(10000, 10081))
    limit = display_transport._PORT_ATTEMPTS
    assert len(low) < limit <= 128
    ports = iter([*low, 49199] + [10080] * limit)
    closed = []

    @contextmanager
    def ephemeral(address, handler):
        assert address == ("127.0.0.1", 0)
        server = SimpleNamespace(server_port=next(ports))
        try:
            yield server
        finally:
            closed.append(server.server_port)

    monkeypatch.setattr(display_transport, "ThreadingHTTPServer", ephemeral)
    with display_transport.browser_server(object) as server:
        assert closed == low
        assert server.server_port == 49199 and server.daemon_threads
    assert closed == [*low, 49199]
    with pytest.raises(OSError, match="high loopback port"):
        with display_transport.browser_server(object):
            pytest.fail("restricted port was returned")
    assert closed[len(low) + 1:] == [10080] * limit


def test_display_listener_keeps_the_accepted_port_reserved_and_closes_failures(monkeypatch):
    from types import SimpleNamespace

    from benchmarks import display_transport

    addresses = []
    closed = []
    low = list(range(10000, 10081))
    ports = iter([*low, 51001, 51002])

    class Listener:
        def __init__(self):
            self.port = next(ports)

        def bind(self, address):
            addresses.append(address)

        def getsockname(self):
            return "127.0.0.1", self.port

        def listen(self, backlog):
            assert backlog == 6 and self.port > 10080
            if self.port == 51002:
                raise OSError("listen refused")

        def settimeout(self, timeout):
            assert timeout == 20

        def close(self):
            closed.append(self.port)

    monkeypatch.setattr(display_transport, "socket", SimpleNamespace(socket=Listener))
    listener = display_transport.display_listener()
    assert closed == low and listener.port == 51001
    listener.close()
    with pytest.raises(OSError, match="listen refused"):
        display_transport.display_listener()
    assert addresses == [("127.0.0.1", 0)] * (len(low) + 2)
    assert closed == [*low, 51001, 51002]


def test_private_loopback_origin_rejects_foreign_requests():
    with serve() as fixture:
        root = fixture.origin
        for path in ("/remote", "/remote?peer=fixture&ticket=no",
                     "/remote/ws?peer=fixture&ticket=" + fixture.ticket,
                     "/remote?peer=svhome&ticket=" + fixture.ticket):
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(root + path, timeout=2)
            assert error.value.code == 403
        other = urllib.request.Request(root + "/observe", data=b"{}",
                                       headers={"X-Lab": fixture.ticket, "Origin": "http://example.invalid"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(other, timeout=2)
        assert error.value.code == 403
        assert fixture.reports.empty() and fixture.sessions.empty()


def test_rejected_report_returns_403_when_body_arrives_after_headers():
    import socket
    import time

    with serve() as fixture:
        host = fixture.origin.removeprefix("http://")
        port = int(host.rsplit(":", 1)[-1])
        content = b"{}" + bytes(65534)
        for key in ("origin", "ticket", "host"):
            origin = "http://example.invalid" if key == "origin" else fixture.origin
            ticket = "not-the-ticket" if key == "ticket" else fixture.ticket
            dest = "example.invalid" if key == "host" else host
            headers = (
                f"POST /observe HTTP/1.1\r\nHost: {dest}\r\nOrigin: {origin}\r\n"
                f"X-Lab: {ticket}\r\nContent-Length: {len(content)}\r\nConnection: close\r\n\r\n"
            )
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                client.sendall(headers.encode("ascii"))
                time.sleep(.01)
                client.sendall(content)
                with client.makefile("rb") as reply:
                    assert reply.readline(128).split()[1] == b"403"
                    reply.read()
        assert fixture.reports.empty() and fixture.sessions.empty()


def call_in_worker(page, worker, fn):
    task = worker.submit(fn)
    while not task.done():
        page.wait_for_timeout(25)
    return task.result()


@pytest.mark.parametrize("engine", ("chromium", "webkit"))
def test_real_fixture_tap_and_rotate_on_loopback(engine):
    pytest.importorskip("PIL.Image")
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as player, ThreadPoolExecutor(1) as worker, serve() as lab:
        launch = getattr(player, engine)
        default = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"
        custom = os.getenv("CHIMERA_LAB_CHROME") or (str(default) if default.exists() else None)
        opts = {"executable_path": custom} if engine == "chromium" and custom else {}
        if not opts and not Path(launch.executable_path).exists():
            pytest.skip("missing optional browser " + engine)
        browser = launch.launch(headless=True, **opts)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            page.goto(lab.origin + "/remote?tab=live&video=lab&peer=fixture&ticket=" + lab.ticket)
            call_in_worker(page, worker, lab.connect)
            page.wait_for_timeout(350)
            initial = call_in_worker(page, worker, lab.observe)
            x, y = geometry(initial, wide=False)
            page.touchscreen.tap(round(x), round(y))
            page.wait_for_function("window.__chimeraWSStats.lastAck === 2")
            current = call_in_worker(page, worker, lab.observe)
            score = score_input(dict(current, kind="tap"))
            assert abs(score["x"] - 683) <= 3 and abs(score["y"] - 384) <= 3
            page.set_viewport_size({"width": 844, "height": 390})
            page.wait_for_timeout(420)
            wide = call_in_worker(page, worker, lab.observe)
            geometry(wide, wide=True)
            assert lab.inputs == 1 and lab.seq == lab.ack == 2
            assert lab.ticket not in json.dumps([initial, current, wide])
        finally:
            browser.close()


def test_fixed_input_packet_whitelist():
    from benchmarks.remote_android_lab import fixed_key_action

    def packet(value, count=0, enter=False):
        return b"\x10" + json.dumps({"op": "type_text", "text": value, "backspaces": count,
                                     "press_enter": enter}).encode()

    assert fixed_key_action(packet("Tiếng Việt")) == "commit"
    assert fixed_key_action(packet("!")) == "suffix"
    assert fixed_key_action(packet("", 1)) == "backspace"
    for raw in (packet("Tie"), packet("Tiếng Việt", enter=True), packet("", 2),
                b"\x11{}", b"\x10{}", packet("x" * 256)):
        with pytest.raises(ValueError):
            fixed_key_action(raw)


def test_keyboard_geometry_rejects_occlusion_and_shrunken_text():
    from benchmarks.remote_android_ime import keyboard_bounds

    base = view_fixture()
    base["state"].update(width=717, height=327)
    base.update(width=873, height=393, viewport=[873, 393, 1])
    typing = dict(base, height=228, viewport=[873, 228, 1], keyboardFocus=True,
                  controls={"tvKeyInp": [78, 187, 359, 34, True],
                            "btnTvDrawerClose": [484, 187, 36, 36, True]},
                  state={"top": 0, "height": 181, "width": 873,
                         "scale": 327/181, "cursor": [436, 90]})
    assert keyboard_bounds(base, typing)["height_css"] == 165
    with pytest.raises(ValueError, match="shrank"):
        keyboard_bounds(base, dict(typing, state=dict(typing["state"], scale=1)))
    typing["controls"]["tvKeyInp"][1] = 212
    with pytest.raises(ValueError, match="obstructs"):
        keyboard_bounds(base, typing)


def test_offline_keyboard_restores_selection_on_failure(monkeypatch):
    from benchmarks.build_remote_android import TEST_IME
    from benchmarks.remote_android_ime import test_keyboard as select_keyboard

    device = Emulator(Path("missing"), "emulator-5554")
    previous = "dev.example/.Default"
    enabled = {previous}
    selected = previous

    def run(*args):
        nonlocal selected
        if args[1] == "settings":
            return selected
        assert args[:2] == ("shell", "ime")
        if args[2] == "list":
            return "\n".join(enabled | ({TEST_IME} if "-a" in args else set()))
        if args[2] == "enable":
            enabled.add(args[-1])
        elif args[2] == "set":
            assert args[-1] in enabled
            selected = args[-1]
        elif args[2] == "disable":
            enabled.remove(args[-1])
        else:
            pytest.fail("unexpected IME operation")

    monkeypatch.setattr(device, "foreground", lambda: None)
    monkeypatch.setattr(device, "command", run)
    with pytest.raises(RuntimeError, match="interrupted"):
        with select_keyboard(device):
            assert selected == TEST_IME
            raise RuntimeError("interrupted")
    assert selected == previous and enabled == {previous}
    enabled.add(TEST_IME)
    with pytest.raises(ValueError):
        with select_keyboard(device):
            pytest.fail("should refuse to take over an already-enabled keyboard")
    assert selected == previous and enabled == {previous, TEST_IME}


def test_ime_requires_trusted_and_unique_edited_frame():
    from benchmarks.remote_android_ime import keyboard_action

    rec = dict(frame=3, key_actions=["commit"], response=[
        [9, "compositionupdate", True, False], [10, "input", True, True],
        [11, "compositionend", False, False], [12, "keyboard"], [14, "receive", 3], [16, "ack", 3],
    ])
    assert keyboard_action(rec, 2)["edit_to_ack_ms"] == 5
    for index in (0, 1):
        events = [r[:] for r in rec["response"]]
        events[index][2] = False
        with pytest.raises(ValueError, match="trusted"):
            keyboard_action(dict(rec, response=events), 2)
    with pytest.raises(ValueError, match="trusted"):
        keyboard_action(dict(rec, response=rec["response"][1:]), 2)
    with pytest.raises(ValueError):
        keyboard_action(rec, 1)
    for mutation in ([17, "ack", 4], [12, "keyboard"], [17, "input", False, False]):
        with pytest.raises(ValueError):
            keyboard_action(dict(rec, response=[*rec["response"], mutation]), 2)


def receipt_series():
    def echo(frame, red, *times):
        return dict(frame=frame, key_actions=[], errors=[], failures=[], dropped=0,
                    events=[[t, "send", *struct.pack(">Bhh", 1, 321, 203)] for t in times],
                    rgb=[red, 180, 117] if red else [18, 31, 58],
                    response=[[frame * 10, "receive", frame], [frame * 10 + 1, "ack", frame]])

    return dict(records=[echo(1, 0), echo(2, 2, 12, 14), echo(3, 3, 24)], received=3, acknowledged=3)


def test_android_echo_report_credits_opening_and_coalescing_separately():
    from benchmarks.report_remote_android import verify_receipts

    data = receipt_series()
    assert verify_receipts(data, includes_start=True) == [{"record": 1, "commands": 2, "echoes": 1}]
    data["records"].pop(0)
    assert verify_receipts(data, includes_start=False) == [{"record": 0, "commands": 2, "echoes": 1}]
    data["records"][0]["response"].pop()
    data["records"][0]["response"].append([21, "receive", 3])
    data["records"][0]["response"].extend([[22, "ack", 2], [23, "ack", 3]])
    data["records"][0]["frame"] = 3
    data["records"].pop()
    data.update(received=2)
    assert not verify_receipts(data, includes_start=False)


@pytest.mark.parametrize("fault", [
    "dropped", "errors", "failures", "keys", "counter", "bool", "rgb", "missing", "repeat",
    "clock", "nan", "float", "early", "future", "late", "empty", "credit", "no_response",
])
def test_android_echo_report_rejects_corrupted_accounting(fault):
    from benchmarks.report_remote_android import verify_receipts

    data = receipt_series()
    opening, row, last = data["records"]
    events = row["response"]
    if fault in ("dropped", "errors", "failures"):
        row[fault] = 1
    elif fault == "keys":
        row["key_actions"] = ["commit"]
    elif fault == "counter":
        data["received"] -= 1
    elif fault == "bool":
        opening["response"][0][2] = True
    elif fault == "rgb":
        row["rgb"][0] -= 1
    elif fault == "missing":
        events.pop()
    elif fault == "repeat":
        events.extend([e[:] for e in events])
    elif fault == "clock":
        last["response"][0][0] = 19
    elif fault == "nan":
        events[1][0] = float("nan")
    elif fault == "float":
        events[0][2] = 2.0
    elif fault == "early":
        events.reverse()
    elif fault == "future":
        row["events"][1][0] = 25
    elif fault == "late":
        row["events"][1][0] = 20.5
    elif fault == "empty":
        data.update(records=[], received=0, acknowledged=0)
    elif fault == "credit":
        events.extend([[21, "receive", 3], [21, "receive", 4], [22, "receive", 5]])
    elif fault == "no_response":
        opening["events"] = row["events"][:1]
        opening["rgb"] = [1, 180, 117]
    else:
        pytest.fail("missing mutation")
    with pytest.raises(ValueError):
        verify_receipts(data, includes_start=True)


def android_gnome_row():
    """Small deterministic exchange for counter, timeline and packet mutation tests."""
    from benchmarks.display_pointer import LIMITS, TAPS

    query = ("?peer=fixture&codec=h264&cursor=0&monitor=1&tiles420=1&copyrect=1"
             "&columns=1&repeat=1&axis=1&adaptive=1&switch=1")
    events = [[0, "start", query], [1, "connected"], [2, "axis-format", 1, 1],
              [10, "frame", 0xa000, 1366, 768, 9]]
    touches, guest = [], []
    for i in range(TAPS):
        dx = -32 if i % 2 else 32
        time = 20 + 20*i
        x = round(683 + dx*1366/390)
        events.extend([[time, "touchstart", 1], [time+1, "touchend", 0],
                       [time+2, "pointer", 3, x, 384, 0],
                       [time+10, "frame", 0xa001+i, 1366, 768, time+8]])
        touches.extend([[k, 195+dx, 422, True] for k in ("touchstart", "touchend")])
        guest.append(["release-1", i+1, x, 384, time+3])
    t = 20 + TAPS*20
    events.append([t, "touchstart", 1])
    for i in range(4):
        tick = t + 20*i + 1
        events.extend([[tick, "touchmove", 1], [tick+1, "pointer", 5, 683, 552, -1345],
                       [tick+1, "axis-unit", 0],
                       [tick+11, "frame", 0xa401+TAPS+i, 1366, 768, tick+9]])
        guest.append(["scroll-down", TAPS+i+1, 683, 552, tick+4])
    events.append([t+100, "touchend", 0])
    touches.extend([["touchstart", 195, 470, True], ["touchend", 195, 374, True]])
    view = dict(view_fixture(), direct=True, unobstructed=True, stage=[0, 0, 390, 844])
    stats = dict(width=1366, height=768, lastAck=13, received=13, drawn=13, dropped=0,
                 queue=0, switchPending=False, repaintPending=False, errors=0)
    quality = dict(source_sha256="d"*64, received_sha256="d"*64, exact_rgb=True)
    return dict(arm="android", errors=[], exit_code=0, orientation="portrait", view=view,
                events=events, contacts=touches, initial_quality=quality, final_quality=dict(quality),
                guest={"inputs": {"pointer": guest}, "resources": {"limits": dict(LIMITS)}},
                observer=dict(viewer=stats, invalid=0, reads=13, captures=13, key_packets=[], poll_ms=4))


@pytest.mark.parametrize("bad", ["pin", "receipt", "tree", "missing", "both", "unbound", "bad-type"])
def test_android_gnome_rejects_wrong_installed_runtime(bad):
    from benchmarks.display_android_score import verify

    row = android_gnome_row()
    row["standby"] = ["infra_display_v1", "a" * 64]
    row["tree_sha256"] = "c" * 64
    guest = row["guest"]["resources"]
    guest.update(standby=list(row["standby"]), tree_sha256=row["tree_sha256"])
    assert verify(row)["commands"] == 4
    if bad == "pin":
        guest["standby"][0] = "another"
    elif bad == "receipt":
        guest["standby"][1] = "d" * 64
    elif bad == "tree":
        guest["tree_sha256"] = "e" * 64
    elif bad == "missing":
        row.pop("standby")
    elif bad == "both":
        row["standby"][1] = guest["standby"][1] = "not-a-digest"
    elif bad == "unbound":
        row.pop("tree_sha256")
        guest.pop("tree_sha256")
    elif bad == "bad-type":
        row["tree_sha256"] = guest["tree_sha256"] = 123
    with pytest.raises(ValueError, match="installation|identity"):
        verify(row)


def test_android_gnome_timeline_counts_guest_and_decoded_markers_separately():
    from benchmarks.display_android_score import summarize

    row = android_gnome_row()
    values = summarize([row])
    assert values["swipe"] == {"commands": 4, "gtk": 4, "markers": 4}
    assert values["tap"]["release_ms"]["p95"] == 9
    assert values["command_ms"]["p95"] == 10
    row["events"] = [e for e in row["events"] if e[1] != "frame" or e[2] != 0xa40a]
    merged = summarize([row])
    assert merged["swipe"] == {"commands": 4, "gtk": 4, "markers": 3}
    assert merged["command_ms"]["p95"] == 30


@pytest.mark.parametrize("wrong", ["trusted", "target", "frame", "limits", "rgb", "ordering",
                                    "dropped", "axis", "original", "timing", "count"])
def test_android_gnome_rejects_bad_witness(wrong):
    from benchmarks.display_android_score import verify

    row = android_gnome_row()
    if wrong == "trusted":
        row["contacts"][0][-1] = False
    elif wrong == "target":
        row["guest"]["inputs"]["pointer"][1][2] -= 5
    elif wrong == "frame":
        row["events"][-2][2] -= 1
    elif wrong == "limits":
        row["guest"]["resources"]["limits"]["cpu_quota_pct"] = 200
    elif wrong == "rgb":
        row["final_quality"]["received_sha256"] = "e"*64
    elif wrong == "ordering":
        row["events"][6][0] = 99
    elif wrong == "dropped":
        row["observer"]["viewer"]["dropped"] = 1
    elif wrong == "axis":
        row["events"][-3][2] = 1
    elif wrong == "original":
        row["events"][3][3] = 1280
    elif wrong == "timing":
        row["events"][7][5] = 0
    elif wrong == "count":
        row["guest"]["inputs"]["pointer"].pop()
    with pytest.raises(ValueError):
        verify(row)


def repair_trial(mode):
    row = android_gnome_row()
    row.update(repairs=mode, swipe_bytes=1500, packets=[])
    packed = 3 if mode == "atlas" else 0
    row["observer"]["viewer"].update(repairAtlases=packed, atlasRects=4*packed, repeatedEdges=4)
    if packed:
        row["events"][0][2] += "&atlas=1"
    frames = [e for e in row["events"] if e[1] == "frame"]
    for seq, frame in enumerate(frames, 1):
        row["packets"].append([frame[5], "receive", seq, 0x54, 0xc7 if seq == 1 else 0xe6, 400])
        row["packets"].append([frame[5]+1, "ack", seq])
    return row


def contact_row():
    one = [[180, 250]]
    both = [[180, 250], [250, 250]]
    moved = [[180, 186], [250, 186]]
    packet = struct.pack(">BBhhhh", 5, 0, 0, -2048, 683, 384)
    return {
        "state": {"width": 683, "height": 384, "x": 0, "y": 0, "scale": 1, "dragging": False},
        "events": [
            [10, "touchstart", True, 9, one],
            [20, "touchstart", True, 18, both],
            [30, "touchmove", True, 28, [[180, 230], [250, 230]]],
            [50, "touchmove", True, 49, [[180, 215], [250, 215]]],
            [80, "touchmove", True, 77, moved],
            [81, "send", *packet],
            [200, "touchend", True, 199, moved[1:]],
            [220, "touchend", True, 217, []],
        ],
        "kind": "SCROLL_TWO", "frame": 2,
        "response": [[85, "receive", 2], [89, "ack", 2]],
    }


def test_android_multitouch_checks_held_distance_and_zoom_pan():
    from benchmarks.bench_remote_contacts import verify_contacts

    row = contact_row()
    score = verify_contacts(row)
    assert score["travel_css"] == -64 and score["first_command_to_ack_ms"] == 8
    row["kind"] = "CANCEL_TWO"
    row["events"][-2:] = [[202, "touchcancel", True, 200, []]]
    assert verify_contacts(row)["travel_css"] == -64
    row = contact_row()
    row.update(kind="SPREAD", response=[])
    row["state"].update(scale=2, x=-373.5, y=-192)
    row["events"].pop(5)
    row["events"].insert(-1, [210, "touchmove", True, 208, [[218, 186]]])
    assert verify_contacts(row)["pan_css"] == -32
    row["state"]["x"] += 20
    with pytest.raises(ValueError, match="surviving"):
        verify_contacts(row)


@pytest.mark.parametrize("fault", [
    "untrusted", "time", "starts", "missing_lift", "cancel", "click", "no_ack", "wrong_step",
    "duplicate", "held", "zoom", "infinite", "typed",
])
def test_android_multitouch_rejects_inconsistent_measurements(fault):
    from benchmarks.bench_remote_contacts import verify_contacts

    row = contact_row()
    events = row["events"]
    if fault == "untrusted":
        events[0][2] = False
    elif fault == "time":
        events[-1][3] = 12
    elif fault == "starts":
        events.pop(1)
    elif fault == "missing_lift":
        events.pop(-2)
    elif fault == "cancel":
        events[-1][1] = "touchcancel"
    elif fault == "click":
        events.insert(6, [85, "send", *struct.pack(">BBBhh", 3, 0, 0, 25, 35)])
    elif fault == "no_ack":
        row["response"].pop()
    elif fault == "wrong_step":
        events[5] = [81, "send", *struct.pack(">BBhhhh", 5, 0, 0, -128, 683, 384)]
    elif fault == "duplicate":
        events.insert(6, events[5])
    elif fault == "held":
        row["state"]["dragging"] = True
    elif fault == "zoom":
        row["state"]["scale"] = 2
    elif fault == "infinite":
        events[2][4][0][1] = float("inf")
    elif fault == "typed":
        row["key_actions"] = ["unexpected"]
    with pytest.raises(ValueError):
        verify_contacts(row)


def test_android_paired_repairs_keep_disjoint_summaries_and_counterbalance():
    from benchmarks.bench_display_android import schedule
    from benchmarks.display_android_score import summarize

    trials = list(schedule(2, True))
    assert len(trials) == 8 and len(set(trials)) == 8
    assert [arm for _, _, arm in trials] == ["separate", "atlas", "atlas", "separate"] * 2
    assert [side for _, side, _ in schedule(2, False)] == ["portrait", "landscape", "landscape", "portrait"]
    for side in ("portrait", "landscape"):
        order = [mode for _, name, mode in trials if name == side]
        assert order[:2] == list(reversed(order[2:]))
    arms = [repair_trial(mode) for mode in ("atlas", "separate")]
    for row in arms:
        result = summarize([row])
        assert result["receive_to_ack_ms"]["p99"] == 1
        assert result["packed_rects"] == (12 if row["repairs"] == "atlas" else 0)
    with pytest.raises(ValueError, match="cannot pool"):
        summarize(arms)


@pytest.mark.parametrize("fault", [
    "bad_mode", "duplicate", "missing", "received", "excessive", "order", "negative", "ack",
    "counter", "count", "oversize", "unknown", "unrequested",
])
def test_android_rejects_invalid_receipt_or_unnegotiated_atlas(fault):
    from benchmarks.display_android_score import verify

    row = repair_trial("atlas")
    packets = row["packets"]
    if fault == "bad_mode":
        row["repairs"] = "unexpected"
    elif fault == "duplicate":
        packets.insert(1, packets[0])
    elif fault == "missing":
        packets.pop()
    elif fault == "received":
        packets[-2][2] += 1
    elif fault == "excessive":
        packets[:6] = packets[:6:2] + packets[1:6:2]
        for i, packet in enumerate(packets[:6]):
            packet[0] = i
    elif fault == "order":
        packets[-2][0] += 3
    elif fault == "negative":
        packets[0][0] = -1
    elif fault == "ack":
        packets[1][2] += 1
    elif fault == "counter":
        row["observer"]["viewer"]["atlasRects"] = 8
    elif fault == "count":
        row["observer"]["viewer"]["repairAtlases"] = 5
    elif fault == "oversize":
        packets[0][-1] = 6*1024*1024 + 1
    elif fault == "unknown":
        packets[0][3] = 0x55
    elif fault == "unrequested":
        row["events"][0][2] = row["events"][0][2].replace("&atlas=1", "")
    with pytest.raises(ValueError):
        verify(row)


def traced_android():
    row = repair_trial("atlas")
    row["instrumented"] = True
    log = [[1, "sample", 1], [2, "patch", 400]]
    frames = [e for e in row["events"] if e[1] == "frame"]
    for i, frame in enumerate(frames, 1):
        frame.append(i)
    commands = [e for e in row["events"] if e[1] == "pointer"]
    for cmd, host in zip(commands, row["guest"]["inputs"]["pointer"], strict=True):
        # Server and viewer intentionally have unrelated clock origins.
        start = cmd[0] + 1000
        host[4] = (start + 2) * 1_000_000 + 30_000_000_000
        log.extend([[start, "input", 0], [start+1, "dispatch", 0], [start+2, "app", 0],
                    [start+3, "dispatched", 0], [start+4, "sample", 1], [start+5, "patch", 400]])
    row["guest"]["timing"] = log
    return row


@pytest.mark.parametrize("fault", ["valid", "short", "sequence", "early", "late", "nan", "mixed"])
def test_android_readback_cost_is_separate_from_drawing_time(fault):
    from benchmarks.display_android_trace import describe, timeline

    row = traced_android()
    frames = [e for e in row["events"] if e[1] == "frame"]
    acks = [p[0] for p in row["packets"] if p[1] == "ack"]
    starts = [[frame[6], (frame[0] + acks[frame[6] - 1]) / 2] for frame in frames]
    row["observer"]["read_starts"] = starts
    if fault == "valid":
        rows = timeline(row)
        assert rows[0]["ms"]["release_to_ack"] >= rows[0]["ms"]["last_to_ack"]
        for marker in rows:
            times = marker["ms"]
            assert times["ack_to_poll"] + times["readback"] == pytest.approx(times["ack_to_read"])
            assert times["first_to_ack"] + times["ack_to_read"] == pytest.approx(times["first_to_read"])
        return
    if fault == "mixed":
        with pytest.raises(ValueError):
            describe([row, traced_android()])
        return
    if fault == "short":
        starts.pop()
    elif fault == "sequence":
        starts[-1][0] -= 1
    elif fault == "early":
        starts[-1][1] = acks[-1] - 1
    elif fault == "late":
        starts[-1][1] = frames[-1][0] + 1
    else:
        starts[-1][1] = float("nan")
    with pytest.raises(ValueError, match="marker read"):
        timeline(row)


def test_android_trace_reconciles_two_clocks_and_skipped_reads():
    from benchmarks.display_android_trace import describe, timeline

    row = traced_android()
    # Android polls after two consecutive drawing acknowledgements.
    row["events"] = [e for e in row["events"] if e[1] != "frame" or e[2] != 0xa40a]
    markers = timeline(row)
    assert markers[-2] == {
        "sequence": 12, "phase": "drag", "commands": 2,
        "ms": {
            "coalescing": 20, "last_to_receive": 8, "receive_to_ack": 1,
            "first_to_ack": 29, "last_to_ack": 9,
            "ack_to_read": 1, "first_to_read": 30, "last_to_read": 10,
            "worker_queue": 1, "dispatch_to_gtk": 1, "gtk_to_capture": 2,
            "capture_to_write": 1, "worker_total": 5, "outside_worker": 3,
        },
    }
    assert describe([row])["drag"]["observations"] == 3
    assert describe([row])["drag"]["commands"] == 4
    assert describe([row])["tap"]["ms"]["outside_worker"]["p95"] == 1
    other = traced_android()
    other["instrumented"] = False
    other["guest"].pop("timing")
    assert "outside_worker" not in timeline(other)[-1]["ms"]
    with pytest.raises(ValueError):
        describe([row, other])


@pytest.mark.parametrize("fault", [
    "gap", "reversed", "clock", "packet", "count", "dispatch", "errors",
    "early", "sequence", "last_read", "missing", "unmarked", "duration",
])
def test_android_trace_rejects_invalid_evidence(fault):
    from benchmarks.display_android_trace import timeline

    row = traced_android()
    stamps = row["guest"]["timing"]
    frames = [e for e in row["events"] if e[1] == "frame"]
    if fault == "gap":
        stamps[4][1] = "omitted"
    elif fault == "reversed":
        stamps[5][0] = 1
    elif fault == "clock":
        row["guest"]["inputs"]["pointer"][-1][4] += 1_000_000
    elif fault == "packet":
        stamps[-1][-1] += 20
    elif fault == "count":
        stamps.pop()
    elif fault == "dispatch":
        stamps[-5][1] = "note"
    elif fault == "errors":
        stamps[-3][2] = 1
    elif fault == "early":
        stamps[-2][1] = "unused"
    elif fault == "sequence":
        frames[2][-1] += 1
    elif fault == "last_read":
        frames[2].pop()
    elif fault == "missing":
        row["guest"].pop("timing")
    elif fault == "unmarked":
        row["instrumented"] = False
    elif fault == "duration":
        stamps[-1][0] += 40
    with pytest.raises(ValueError):
        timeline(row)
