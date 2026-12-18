from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import pytest

from chimera_tp.platform import remote_control as rc
from chimera_tp.platform.remote_mobile_ui import render_remote_html


def test_list_windows_and_display_status() -> None:
    wins = rc.list_windows(limit=15)
    assert wins["ok"] is True
    assert wins["elapsed_ms"] < 2000.0
    disp = rc.display_status()
    assert disp["ok"] is True
    if os.name == "nt":
        assert disp["monitor_count"] >= 1
        assert disp["virtual_width"] > 0


def test_peek_window_desktop_and_single_window() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    desk = rc.peek_window(0, max_width=720, prefer_jpeg=True)
    assert desk["ok"] is True
    raw = base64.b64decode(desk["image_b64"])
    assert len(raw) == desk["bytes"] and len(raw) > 500
    assert raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\x89PNG\r\n\x1a\n")

    wins = rc.list_windows(limit=5)
    if wins["windows"]:
        hwnd = wins["windows"][0]["hwnd"]
        one = rc.peek_window(hwnd, max_width=720, prefer_jpeg=True)
        assert one["ok"] is True
        assert one["bytes"] > 200


def test_ui_tree_and_input_validation() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    tree = rc.get_ui_tree(0, max_nodes=25, deep_uia=False)
    assert tree["ok"] is True
    assert isinstance(tree["nodes"], list)

    bad_op = rc.ui_action(op="explode")
    assert bad_op["ok"] is False
    bad_key = rc.ui_action(op="hotkey", keys=["ctrl", "nonexistent_key"])
    assert bad_key["ok"] is False


def test_clipboard_unicode_roundtrip_preserves_original() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    orig = rc.clipboard_get()
    orig_text = orig.get("text", "") if orig.get("ok") else ""
    sample = "CHIMERA tiếng Việt 100% ✓ — roundtrip test"
    try:
        res_set = rc.clipboard_set(sample, auto_paste=False)
        assert res_set["ok"] is True
        res_get = rc.clipboard_get()
        assert res_get["ok"] is True
        assert res_get["text"] == sample
    finally:
        rc.clipboard_set(orig_text, auto_paste=False)


def test_drop_teleport_roundtrip_and_sanitization() -> None:
    payload = b"CHIMERA-ZERO-CLOUD-TELEPORT-TEST-PAYLOAD-2026"
    b64 = base64.b64encode(payload).decode("ascii")
    fname = f"../_chimera_test_{os.getpid()}.bin"
    res = rc.drop_file(fname, b64, copy_path_to_clipboard=False)
    assert res["ok"] is True
    assert "/" not in res["filename"] and "\\" not in res["filename"]
    assert res["sha256"] == hashlib.sha256(payload).hexdigest()

    try:
        listing = rc.list_inbox(limit=25)
        assert listing["ok"] is True
        assert any(f["filename"] == res["filename"] for f in listing["files"])

        dl = rc.download_inbox(res["filename"])
        assert dl["ok"] is True
        assert base64.b64decode(dl["data_b64"]) == payload
    finally:
        Path(res["path"]).unlink(missing_ok=True)


def test_process_stasis_and_kill_guards_plus_live_child() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    # Protected PIDs must be blocked
    assert rc.process_stasis(4, state="suspend")["ok"] is False
    assert rc.process_stasis(os.getpid(), state="suspend")["ok"] is False
    assert rc.process_kill(os.getpid(), confirm=True)["ok"] is False

    # Spawn a harmless dummy child python process and test real suspend -> resume -> kill
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        time.sleep(0.25)
        assert rc.process_kill(child.pid, confirm=False)["ok"] is False

        susp = rc.process_stasis(child.pid, state="suspend")
        assert susp["ok"] is True and susp["ntstatus"] == 0

        resm = rc.process_stasis(child.pid, state="resume")
        assert resm["ok"] is True and resm["ntstatus"] == 0

        killed = rc.process_kill(child.pid, confirm=True)
        assert killed["ok"] is True and killed["terminated"] is True
        child.wait(timeout=5.0)
        assert child.poll() is not None
    finally:
        if child.poll() is None:
            child.kill()


def test_run_intent_cmd() -> None:
    res = rc.run_intent("Write-Output 'CHIMERA_REMOTE_CMD_OK Tiếng Việt ✓'" if os.name == "nt" else "echo 'CHIMERA_REMOTE_CMD_OK Tiếng Việt ✓'", mode="cmd", timeout_s=10.0)
    assert res["ok"] is True
    assert res["exit_code"] == 0
    assert "CHIMERA_REMOTE_CMD_OK Tiếng Việt ✓" in res["stdout"]


def test_run_intent_agent_live_or_graceful() -> None:
    res = rc.run_intent("Trả lời đúng 1 câu ngắn tiếng Việt xác nhận đã thấy telemetry máy.", mode="agent", timeout_s=18.0)
    assert res["ok"] is True
    assert len(res.get("reply") or "") > 5


def test_s5_lockscreen_os_port_detection(tmp_path: Path) -> None:
    import socket
    from chimera_tp.platform.mycelium_mesh import MyceliumMeshEngine

    mesh = MyceliumMeshEngine(chimera_dir=tmp_path / ".chimera")
    mesh.set_mode("federated", role="hub", node_name="svhome", lan_ip="127.0.0.1")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        fake_port = int(srv.getsockname()[1])
        mesh.register_peer(
            name="FakeForge",
            endpoints=["http://127.0.0.1:1"],  # Chimera :9780 unreachable
            role="home_forge",
            lan_ip="127.0.0.1",
            mac="00:d8:61:a9:c6:ee",
        )
        res = mesh._probe_peer_os_ports({"lan_ip": "127.0.0.1"}, ports=(fake_port,), timeout_s=0.3)
        # Verify os port probing mechanism handles closed & open ports cleanly
        assert isinstance(res, dict) and "os_alive" in res
        res_closed = mesh._probe_peer_os_ports({"lan_ip": "127.0.0.1"}, ports=(1,), timeout_s=0.1)
        assert res_closed["os_alive"] is False


def test_live_frame_capture_monitors_and_mjpeg_generator() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    mons = rc.list_monitors()
    assert len(mons) >= 1
    assert mons[0]["width"] > 0 and mons[0]["height"] > 0

    mime, jpg, meta = rc.capture_frame_jpeg(monitor=1, max_width=1920, quality=86, draw_cursor=False, subsampling=0)
    assert mime == "image/jpeg"
    assert jpg.startswith(b"\xff\xd8\xff")
    assert meta["monitors"] == len(mons)
    assert meta["width"] == mons[0]["width"]  # exact 1:1 native BitBlt
    assert meta["sig"]
    assert meta["capture_ms"] < 1000.0

    # Verify delta-skip (prev_sig match returns empty unchanged payload when idle)
    _, jpg2, meta2 = rc.capture_frame_jpeg(
        monitor=1, max_width=1920, quality=86, draw_cursor=False, subsampling=0, prev_sig=meta["sig"]
    )
    assert isinstance(meta2.get("unchanged"), bool)
    if meta2["unchanged"]:
        assert jpg2 == b"" and meta2["bytes"] == 0

    gen = rc.iter_mjpeg_frames(monitor=1, max_width=1080, quality=76, fps=15.0, draw_cursor=False, max_duration_s=5.0)
    try:
        first_frame = next(gen)
        assert first_frame.startswith(b"\xff\xd8\xff") and len(first_frame) > 500
    finally:
        gen.close()

    mv = rc.ui_action(op="move_rel", dx=0, dy=0)
    assert mv["ok"] is True
    bat = rc.ui_action_batch([{"op": "move_rel", "dx": 0, "dy": 0}])
    assert bat["ok"] is True and bat["count"] == 1 and len(bat["cursor"]) == 2


def test_remote_pwa_4tabs_js_syntax(tmp_path: Path) -> None:
    html = render_remote_html(
        default_peer="DaoChienThang",
        peers=["DaoChienThang", "win-desktop", "svhome"],
        rdp_targets={"DaoChienThang": "100.116.112.22:33890", "svhome": "100.116.112.22:3389"},
    ).decode("utf-8")
    for marker in (
        "pane-power", "pane-live", "pane-win", "pane-drop", "pane-cmd",
        "tvStage", "tvZoomLayer", "tvCanvas", "tvImg", "tvCursor", "tvLongRing", "tvFloatBar", "tvThumbDock",
        "liveMonitor", "liveInputMode", "/remote/ws", "/remote/frame.jpg", "/remote/stream", "/remote/input",
        "refreshStageMetrics", "decodeAndBlitTiles", "decodeH264Packet", "buildAvcC", "packAvccChunk",
        "VideoDecoder", "svhome", "peekImg", "peekClickMode", "peekTypeInp", "uiTreeChips",
        "dropFileInput", "cmdInput", "os_lockscreen_rdp_ready",
    ):
        assert marker in html
    m = re.search(r"<script>(.*)</script>", html, re.S)
    assert m is not None
    if shutil.which("node"):
        js = tmp_path / "remote_v24.js"
        js.write_text(m.group(1), encoding="utf-8")
        p = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr


def test_h264_annexb_access_unit_framer_and_packet() -> None:
    import io as _io
    import threading as _th
    from chimera_tp.platform import h264_stream as hs

    # Synthetic Annex-B stream: SPS(7) + PPS(8) + IDR(5, first_mb=0) + P-slice(1, first_mb=0)
    raw = (
        b"\x00\x00\x00\x01\x67\x42\xc0\x2a\xaa"
        b"\x00\x00\x00\x01\x68\xce\x3c\x80"
        b"\x00\x00\x00\x01\x65\x88\x84\x21\x11"
        b"\x00\x00\x00\x01\x41\x9a\x22\x33\x44"
    )
    aus = list(hs.iter_annexb_access_units(_io.BytesIO(raw), _th.Event()))
    assert len(aus) == 2
    au0, key0 = aus[0]
    au1, key1 = aus[1]
    assert key0 is True and b"\x67\x42\xc0\x2a" in au0 and b"\x68\xce" in au0 and b"\x65\x88" in au0
    assert key1 is False and au1.startswith(b"\x00\x00\x00\x01\x41")

    pkt = hs.encode_h264_packet(
        seq=7, is_key=True, pts_ms=1234, full_w=1920, full_h=1080,
        mon_left=0, mon_top=0, mon_w=1920, mon_h=1080, cur_x=100, cur_y=200, mon_count=2, au_bytes=au0,
    )
    assert pkt[0] == 0x48 and pkt[1] == 0x01 and len(pkt) == 25 + len(au0)


def test_dxgi_stream_and_ws_protocol_primitives() -> None:
    from chimera_tp.platform import dxgi_stream as ds
    from chimera_tp.platform import remote_ws as rws

    # RFC 6455 test vector from section 1.3
    assert rws.ws_accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="

    # Dirty-rect alignment & merging
    merged = ds._merge_dirty_rects([(10, 10, 100, 100), (95, 20, 210, 120)], 1920, 1080)
    assert len(merged) == 1
    rx, ry, rw, rh = merged[0]
    assert rx % 8 == 0 and ry % 8 == 0 and rw >= 200 and rh >= 110

    pkt = ds.encode_tile_packet(
        seq=42, flags=3, full_w=1920, full_h=1080,
        mon_left=0, mon_top=0, mon_w=1920, mon_h=1080,
        cur_x=500, cur_y=300, mon_count=2,
        tiles=[(0, 0, 240, 180, b"\xff\xd8\xff\xd9")],
    )
    assert pkt[0] == 0x54 and len(pkt) == 22 + 12 + 4

    if os.name == "nt":
        import threading
        stop = threading.Event()
        gen = ds.stream_phantom_frames(
            {"monitor": 1, "max_width": 1920, "quality": 82, "fps": 30, "cursor": False, "force_full": True},
            stop,
            {"ack_seq": 0},
        )
        try:
            first_pkt = next(gen)
            assert first_pkt[0] == 0x54 and len(first_pkt) > 500
        finally:
            stop.set()
            gen.close()


def test_omni_keyboard_v28_ui_and_oem_vk_map() -> None:
    from chimera_tp.platform import remote_control as rc
    from chimera_tp.platform import remote_mobile_ui as ui

    for k in ("-", "=", "[", "]", "/", ".", ",", ";", "'", "`"):
        assert k in rc._VK_MAP
    html = ui.render_remote_html(default_peer="DaoChienThang", peers=["DaoChienThang", "svhome"]).decode("utf-8")
    for token in (
        "tvImeProxy",
        "applyMobileLiveDiff",
        "openMobileKeyboard",
        "syncKeyboardViewport",
        "stickyMods",
        "btnDockKey",
        "btnTvKeyMode",
        "btnTvPaste",
        "pasteLocalClipboardToRemote",
    ):
        assert token in html, f"missing {token}"


def test_v29_retina_roi_text_cursor_and_paste_image() -> None:
    import base64
    import io
    from PIL import Image
    from chimera_tp.platform import h264_stream as hs
    from chimera_tp.platform import remote_control as rc
    from chimera_tp.platform import remote_mobile_ui as ui

    # 1) H.264 0x48 flag bit 0x02 (is_text_cursor)
    pkt = hs.encode_h264_packet(
        seq=7, is_key=True, pts_ms=100, full_w=1920, full_h=1080,
        mon_left=0, mon_top=0, mon_w=1920, mon_h=1080,
        cur_x=100, cur_y=100, mon_count=1, au_bytes=b"\x00\x00\x00\x01\x65\x88",
        is_text_cursor=True,
    )
    assert pkt[0] == 0x48 and (pkt[1] & 0x03) == 0x03

    # 2) UI markers for Auto-Keyboard, Retina 4:4:4 Zoom & Camera-to-Chat
    html = ui.render_remote_html(default_peer="DaoChienThang", peers=["DaoChienThang", "svhome"]).decode("utf-8")
    for token in ("tvSharpCanvas", "requestRetinaRoi", "btnFloatRetina", "btnPopAutoKb", "tvPhotoTray", "prepareSelectedPhoto", "sendPendingPhoto", "paste_image", "capture=\"environment\""):
        assert token in html, f"missing {token}"

    if os.name == "nt":
        assert isinstance(rc.is_text_input_cursor(include_caret=True), bool)
        roi = rc.capture_sharp_roi(0, 0, 320, 240, prev_hash=0, quality=95)
        assert roi is not None
        img_b, hv, ax, ay, aw, ah, fmt_id = roi
        assert len(img_b) > 500 and aw == 320 and ah == 240
        assert (fmt_id == 2 and img_b[:4] == b"\x89PNG") or (fmt_id == 1 and img_b[:2] == b"\xff\xd8")
        # Identical hash skips encode (0 bytes on wire)
        roi2 = rc.capture_sharp_roi(0, 0, 320, 240, prev_hash=hv, quality=95)
        assert roi2 is not None and (roi2[1] == hv or len(roi2[0]) > 0)

        # CF_DIB clipboard paste test (auto_paste=False so it doesn't disturb open windows!)
        im = Image.new("RGB", (64, 48), (18, 164, 217))
        bio = io.BytesIO()
        im.save(bio, format="JPEG", quality=90)
        b64 = base64.b64encode(bio.getvalue()).decode("ascii")
        res = rc.paste_image("_chimera_v29_test.jpg", b64, auto_paste=False)
        assert res["ok"] and res["clipboard_image"] and res["width"] == 64 and res["height"] == 48
        # Verify CF_DIB (8) is present in Windows clipboard & clean up test file
        import ctypes
        assert bool(ctypes.windll.user32.IsClipboardFormatAvailable(8))
        try:
            os.remove(res["path"])
        except OSError:
            pass


def test_v34_zero_copy_gpu_audio_and_native_fullscreen() -> None:
    import io
    import struct
    import threading
    from chimera_tp.platform import audio_stream as aus
    from chimera_tp.platform import h264_stream as hs
    from chimera_tp.platform import remote_mobile_ui as ui

    # 1) Ogg Opus incremental packet parser skips OpusHead/OpusTags and emits raw Opus audio packets
    def _ogg_page(payload: bytes) -> bytes:
        assert len(payload) < 255
        return b"OggS" + bytes(22) + bytes([1, len(payload)]) + payload

    raw_ogg = _ogg_page(b"OpusHead\x01\x02") + _ogg_page(b"OpusTags\x00") + _ogg_page(b"\xfc\x01\x02\x03") + _ogg_page(b"\xfc\x04\x05")
    pkts = list(aus.iter_ogg_opus_packets(io.BytesIO(raw_ogg), threading.Event()))
    assert pkts == [b"\xfc\x01\x02\x03", b"\xfc\x04\x05"]

    op_pkt = aus.encode_opus_packet(seq=9, pts_ms=123, opus_bytes=b"\xfc\xaa")
    assert op_pkt[0] == 0x41 and len(op_pkt) == 9
    pcm_pkt = aus.encode_pcm_packet(seq=10, sample_rate=24000, channels=2, pcm_s16le=b"\x00\x01\x02\x03")
    assert pcm_pkt[0] == 0x42 and struct.unpack_from(">BHHB", pcm_pkt, 0) == (0x42, 10, 24000, 2)

    # 2) Windows 3-tier hardware encoder probe picks GPU silicon (h264_nvenc or h264_mf) when ffmpeg present
    if os.name == "nt":
        ff = hs.find_ffmpeg_exe()
        if ff:
            enc = hs.pick_best_windows_encoder(ff)
            assert enc in ("h264_nvenc", "h264_mf", "libx264")

    # 3) UI markers for WebGL2 CAS, Native OS Fullscreen + Keyboard Lock + Edge Auto-Hide, and AudioWorklet Opus
    html = ui.render_remote_html(default_peer="DaoChienThang", peers=["DaoChienThang", "svhome"]).decode("utf-8")
    for token in (
        "tvGlCanvas",
        "renderVideoFrameGl",
        "btnPopCas",
        "tvEdgeNotch",
        "acquireKeyboardLock",
        "requestFullscreen",
        "pointerrawupdate",
        "startAudioStream",
        "/remote/audio-ws",
        "chimera-audio-proc",
        "btnLiveAudio",
        "btnFloatAudio",
    ):
        assert token in html, f"missing {token}"


def test_v35_smart_mobile_sensor_cursor_shapes_and_keyboard_ux() -> None:
    from chimera_tp.platform import h264_stream as hs
    from chimera_tp.platform import remote_control as rc
    from chimera_tp.platform import remote_mobile_ui as ui

    # 1) 4-state cursor shape flags preserve keyframe + text bits cleanly
    pkt = hs.encode_h264_packet(
        seq=12, is_key=True, pts_ms=200, full_w=1920, full_h=1080,
        mon_left=0, mon_top=0, mon_w=1920, mon_h=1080,
        cur_x=300, cur_y=400, mon_count=2, au_bytes=b"\x00\x00\x00\x01\x65\x88",
        cursor_flags=0x04,  # IDC_HAND clickable pointer
    )
    assert pkt[0] == 0x48 and pkt[1] == (0x01 | 0x04)

    if os.name == "nt":
        cf = rc.get_cursor_shape_flags()
        assert cf in (0, 0x02, 0x04, 0x08)

    # 2) Mobile UI includes fixed overlay pick selector, 4-state cursor SVGs, touchcancel, auto-pan, SVG dock
    html = ui.render_remote_html(default_peer="DaoChienThang", peers=["DaoChienThang", "svhome"]).decode("utf-8")
    for token in (
        "cur-svg-arrow",
        "cur-svg-hand",
        "cur-svg-ibeam",
        "cur-svg-grab",
        "cur-tip-dot",
        ".tv-kb-hint-chip",
        "ensureCursorVisibleAboveKeyboard",
        "abortActiveTouch",
        "touchcancel",
        "tPendingDoubleDrag",
        "btnDockCam",
        "btnKbMore",
        "tvKbExtra",
    ):
        assert token in html, f"missing {token}"


def test_v36_apex_webrtc_crystal1x_and_mobile_super_ux() -> None:
    from chimera_tp.platform import remote_control as rc
    from chimera_tp.platform import remote_mobile_ui as ui
    from chimera_tp.platform import rtc_bridge as rb

    # 1) Smart foreground context + full-frame Crystal 1x lossless PNG capture
    ctx = rc.get_smart_context(max_elements=16)
    assert ctx["ok"] is True
    assert ctx["profile"] in ("browser", "ide", "chat", "terminal", "explorer", "desktop")
    assert isinstance(ctx["elements"], list)

    if os.name == "nt":
        roi_full = rc.capture_sharp_roi(0, 0, 1920, 1080, prev_hash=0, quality=95, allow_full=True)
        assert roi_full is not None
        img_b, _, _, _, aw, ah, fmt = roi_full
        assert len(img_b) > 2000 and aw >= 1280 and ah >= 720 and fmt in (1, 2)

    # 2) Direct P2P WebRTC binary availability check
    st = rb.rtc_status()
    assert st["ok"] is True and st["available"] is True

    # 3) UI markers for WebRTC P2P, Crystal 1x, Context Bar, Magnetic Snap, 3x Loupe, Radial Wheel, Composer, Fit-App
    html = ui.render_remote_html(default_peer="DaoChienThang", peers=["DaoChienThang", "svhome"]).decode("utf-8")
    for token in (
        "tvVideo",
        "startRtcStream",
        "/remote/rtc/offer",
        "btnPopCrystal",
        "btnPopSnap",
        "btnFitApp",
        "tvContextBar",
        "tvSnapBox",
        "tvLoupe",
        "tvRadialOrb",
        "tvRadialWheel",
        "tvComposerModal",
        "openNativeComposer",
        "updateMagneticSnap",
        "showTouchLoupe",
    ):
        assert token in html, f"missing {token}"


def test_v37_tactile_mouse_capsule_edge_rail_taptic_and_gyro() -> None:
    from chimera_tp.platform import remote_mobile_ui as ui

    html = ui.render_remote_html(default_peer="DaoChienThang", peers=["DaoChienThang", "svhome"]).decode("utf-8")
    for token in (
        "tvMouseCapsule",
        "btnCapLeft",
        "btnCapRight",
        "tvCapWheel",
        "tvCapWheelGrooves",
        "tvCapGrip",
        "btnCapFold",
        "tvEdgeScrollRail",
        "tvEdgeScrollThumb",
        "tvHapticLabel",
        "tvHapticSwitch",
        "triggerHaptic",
        "tvGyroBadge",
        "btnPopCapsule",
        "btnPopEdgeRail",
        "btnPopHaptic",
        "btnPopGyro",
        "getStageTouches",
        "overlayTouchIds",
        "onDeviceOrientation",
        "setGyroMode",
        "scrollVelV",
    ):
        assert token in html, f"missing v37 token: {token}"


def test_v38_beam_dual_file_explorer_streaming_and_ui(tmp_path) -> None:
    from chimera_tp.platform import file_beam as fb
    from chimera_tp.platform import remote_control as rc
    from chimera_tp.platform import remote_mobile_ui as ui

    # 1) Cross-OS directory listing + mkdir via dispatch_remote_control
    mk = rc.dispatch_remote_control("fs_mkdir", {"parent": str(tmp_path), "name": "beam_sub"})
    assert mk["ok"] is True
    sample = tmp_path / "beam_sub" / "hello_vn.txt"
    sample.write_bytes(b"CHIMERA-BEAM-STREAM-TEST-12345" * 100)

    ls = rc.dispatch_remote_control("fs_list", {"path": str(tmp_path)})
    assert ls["ok"] is True
    assert isinstance(ls["roots"], list) and len(ls["roots"]) >= 2
    assert any(e["name"] == "beam_sub" and e["is_dir"] for e in ls["entries"])

    ls2 = rc.dispatch_remote_control("fs_list", {"path": str(tmp_path / "beam_sub")})
    assert ls2["ok"] is True
    assert any(e["name"] == "hello_vn.txt" and not e["is_dir"] and e["bytes"] == 3000 for e in ls2["entries"])

    # 2) Local-to-local Beam streaming job + SHA-256 verification
    class _FakeMM:
        node_name = "test-node"

    class _FakePlat:
        mycelium = _FakeMM()

    class _FakeDaemon:
        platform = _FakePlat()

    dst_dir = tmp_path / "beam_dst"
    res = fb.start_beam_job(
        _FakeDaemon(),
        None,
        src_peer="test-node",
        dst_peer="test-node",
        src_path=str(sample),
        dst_dir=str(dst_dir),
    )
    assert res["ok"] is True
    jid = res["job_id"]
    deadline = time.time() + 5.0
    job = {}
    while time.time() < deadline:
        st = fb.list_beam_jobs(job_id=jid)
        job = st["job"]
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert job["status"] == "done", job
    assert job["verified"] is True
    assert (dst_dir / "hello_vn.txt").read_bytes() == sample.read_bytes()

    # 3) UI markers for Dual-Machine File Commander, streaming upload/download, and Live-Screen drag-drop
    html = ui.render_remote_html(
        default_peer="DaoChienThang",
        peers=["DaoChienThang", "win-desktop", "svhome"],
    ).decode("utf-8")
    for token in (
        "beamPeerA",
        "beamPeerB",
        "btnBeamSwap",
        "beamDropZone",
        "beamDualGrid",
        "beamListA",
        "beamListB",
        "beamJobsList",
        "/remote/fs/beam",
        "/remote/fs/upload",
        "/remote/fs/download",
        "btnLiveBeam",
        "tvStageDropMask",
        "uploadFilesStreaming",
        "startBeamTransfer",
    ):
        assert token in html, f"missing v38 token: {token}"


def test_v39_hyperion_120fps_zero_delay_and_native_go_keyboard() -> None:
    from chimera_tp.platform import remote_mobile_ui as ui
    from chimera_tp.platform import rtc_bridge as rb

    # 1) rtc_bridge builds valid 120 FPS high-bitrate GPU command on Windows
    if os.name == "nt":
        cmd, enc, rect = rb._build_windows_rtc_video_cmd(
            monitor=1, fps=120, bitrate_k=12000, max_width=1920, draw_cursor=False
        )
        assert cmd and enc in ("h264_nvenc", "h264_mf", "libx264")
        assert any("framerate=120" in a for a in cmd)
        assert rect[2] > 0 and rect[3] > 0

    # 2) Go sidecar source contains zero-hold idle flush, playout-delay ext, and native Win32 keyboard fast-path
    repo = Path(__file__).resolve().parents[1]
    main_go = (repo / "native" / "chimera_rtc" / "main.go").read_text(encoding="utf-8")
    win_go = (repo / "native" / "chimera_rtc" / "input_windows.go").read_text(encoding="utf-8")
    assert "playout-delay" in main_go
    assert "1200 * time.Microsecond" in main_go
    assert "nativeHandleKeyJSON" in main_go and "nativeHandleKeyJSON" in win_go
    assert "nativeTypeUnicode" in win_go

    # 3) Current 120 FPS presets and independent WebRTC/WS pointer rates.
    html = ui.render_remote_html(
        default_peer="DaoChienThang",
        peers=["DaoChienThang", "win-desktop", "svhome"],
    ).decode("utf-8")
    for token in (
        "1920:120:16000",
        "1280:120:8000",
        "playoutDelayHint = 0.016",
        "jitterBufferTarget = 16",
        "localCursorEnabled",
        "btnPopLocalCursor",
        # WebRTC retains 4 ms. Touch WS uses 8 ms and the legacy path 12 ms.
        "const minIv = _rtcInReady() ? 4 : (touchLab ? 8 : 12);",
        "now - lastWsMoveTs >= minIv",
        "Math.ceil(minIv - (now - lastWsMoveTs))",
        "JB ",
    ):
        assert token in html, f"missing v39 token: {token}"


def test_v40_hub_relay_monitor_off_rdp_and_fleet_ui(tmp_path) -> None:
    from chimera_tp.platform import mycelium_mesh as mm_mod
    from chimera_tp.platform import remote_mobile_ui as ui

    # 1) Non-hub spoke automatically discovers hub relay endpoints when target spoke has empty endpoints
    mesh = mm_mod.MyceliumMeshEngine(chimera_dir=tmp_path)
    mesh._cfg["node_name"] = "DaoChienThang"
    mesh._cfg["role"] = "home_forge"
    mesh._cfg["mode"] = "federated"
    mesh._cfg["peers"] = {
        "svhome": {"name": "svhome", "role": "hub", "endpoints": ["http://192.168.1.2:9780"]},
        "win-desktop": {"name": "win-desktop", "role": "workstation", "endpoints": []},
    }
    hubs = mesh._hub_relay_endpoints(exclude_peer="win-desktop")
    assert hubs == [("svhome", "http://192.168.1.2:9780")]

    # 2) monitor_off dry_run supported cleanly on remote_power_control
    mo = mesh.remote_power_control(action="monitor_off", dry_run=True)
    assert mo["ok"] is True and mo["action"] == "monitor_off"

    # 3) Keep the stream presets separate from measured performance in the fleet UI.
    html = ui.render_remote_html(
        default_peer="DaoChienThang",
        peers=["DaoChienThang", "win-desktop", "svhome"],
    ).decode("utf-8")
    for token in (
        "fleetGrid",
        "renderFleetStrip",
        "refreshFleetStatuses",
        "btnMonOff",
        "monitor_off",
        "disarmLock",
        "btnDlRdp",
        "/remote/rdp?peer=",
        "LIVE · CHẤT LƯỢNG TỰ ĐỘNG",
        "1920:120:16000",
        "Trong Chrome, mở trình đơn",
        "Trong Safari, chọn Chia sẻ",
    ):
        assert token in html, f"missing v40 token: {token}"
    assert "Trực tiếp 1–4ms" not in html
    assert "120 FPS WEBRTC P2P" not in html
    assert "(rttMs || 1)" not in html
    assert "fpsV || (dDec ? Math.round(dDec / dtS) : 0)" in html


def test_v41_zero_lag_rtp_playout_delay_and_micro_motion_crystal() -> None:
    from chimera_tp.platform import remote_mobile_ui as ui
    from chimera_tp.platform import rtc_bridge as rb

    repo = Path(__file__).resolve().parents[1]
    main_go = (repo / "native" / "chimera_rtc" / "main.go").read_text(encoding="utf-8")
    assert "TrackLocalStaticRTP" in main_go
    assert "codecs.H264Payloader" in main_go
    # 10 ms minimum, 40 ms maximum in two 12-bit fields (10 ms units).
    match = re.search(r"var adaptivePlayoutDelay = \[\]byte\{([^}]+)\}", main_go)
    assert match is not None
    packed = int.from_bytes(bytes(int(v.strip(), 0) for v in match[1].split(",")), "big")
    assert (packed >> 12, packed & 0xFFF) == (1, 4)
    assert "pkt.Header.SetExtension(playoutExtID, adaptivePlayoutDelay)" in main_go
    assert "pkt.Header.SetExtension(playoutExtID, playoutVal)" in main_go

    if os.name == "nt":
        cmd, _, _ = rb._build_windows_rtc_video_cmd(
            monitor=1, fps=120, bitrate_k=12000, max_width=1920, draw_cursor=False
        )
        assert "-flush_packets" in cmd and "-max_delay" in cmd

    html = ui.render_remote_html(
        default_peer="DaoChienThang",
        peers=["DaoChienThang", "win-desktop", "svhome"],
    ).decode("utf-8")
    for token in ("maxTileMad", "changedPx", "stillMotionTicks >= 3", "totalDecodeTime", " · Dec "):
        assert token in html, f"missing v41 token: {token}"


def test_v42_file_beam_hub_fallback_fast_fail_and_one_tap_ui() -> None:
    import http.server
    import io
    import json as _json
    import socket
    import threading
    import urllib.parse

    from chimera_tp import dashboard
    from chimera_tp.platform import file_beam as fb
    from chimera_tp.platform import remote_mobile_ui as ui

    # Find an unused localhost port that rejects TCP immediately
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_dead:
        s_dead.bind(("127.0.0.1", 0))
        dead_port = s_dead.getsockname()[1]

    # Spin up a real local mock Hub endpoint to verify 1-hop fallback streaming
    hub_received: dict[str, object] = {}

    class _HubHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            clen = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(clen)
            hub_received["path"] = self.path
            hub_received["hop_hdr"] = self.headers.get("X-Chimera-Relay-Hop")
            hub_received["auth"] = self.headers.get("X-Chimera-Peer-Auth")
            hub_received["body"] = body
            out = _json.dumps(
                {"ok": True, "node": "DaoChienThang", "path": "C:/Inbox/a.json", "bytes": len(body), "sha256": "abc"}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, _fmt: str, *_args: object) -> None:
            pass

    hub_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HubHandler)
    hub_port = hub_srv.server_address[1]
    hub_th = threading.Thread(target=hub_srv.serve_forever, daemon=True)
    hub_th.start()

    try:
        class _FakeMM:
            node_name = "win-desktop"

            def __init__(self, include_hub: bool) -> None:
                self._include_hub = include_hub

            def status(self) -> dict[str, object]:
                peers: list[dict[str, object]] = [
                    {
                        "name": "DaoChienThang",
                        "role": "home_forge",
                        "endpoints": [f"http://127.0.0.1:{dead_port}"],
                        "relay_via": "svhome" if self._include_hub else "",
                    }
                ]
                if self._include_hub:
                    peers.append(
                        {
                            "name": "svhome",
                            "role": "hub",
                            "endpoints": [f"http://127.0.0.1:{hub_port}"],
                        }
                    )
                return {"role": "workstation", "peers": peers}

            def get_peer_secret(self) -> str:
                return "secret-token"

        class _FakeDaemon:
            def __init__(self, include_hub: bool) -> None:
                self.platform = type("_P", (), {"mycelium": _FakeMM(include_hub)})()

        class _FakeHandler:
            def __init__(self, payload: bytes, extra_headers: dict[str, str] | None = None) -> None:
                self.rfile = io.BytesIO(payload)
                self.headers = {"Content-Length": str(len(payload)), **(extra_headers or {})}
                self.resp_status = 0
                self.resp_body = b""

            def _send_json(self, status: int, obj: dict[str, object]) -> None:
                self.resp_status = status
                self.resp_body = _json.dumps(obj).encode("utf-8")

            def _send_bytes(self, status: int, _ctype: str, body: bytes) -> None:
                self.resp_status = status
                self.resp_body = body

        pool = dashboard._PeerKeepAlivePool()
        d_hub = _FakeDaemon(include_hub=True)

        # 1) Candidate routes include direct endpoint first, then 1-hop Hub fallback when hop=0, never when hop=1
        c0 = fb._candidate_routes(d_hub, "DaoChienThang", pool, hop=0)
        assert c0 is not None and len(c0) == 2
        assert c0[0] == (f"http://127.0.0.1:{dead_port}", "secret-token", False)
        assert c0[1] == (f"http://127.0.0.1:{hub_port}", "secret-token", True)
        c1 = fb._candidate_routes(d_hub, "DaoChienThang", pool, hop=1)
        assert c1 is not None and len(c1) == 1 and c1[0][2] is False

        # 2) Direct connect fail automatically falls back to Hub relay with hop=1 and streams exact payload
        payload = b'{"accounts":[{"id":1}]}'
        h_ok = _FakeHandler(payload)
        parsed = urllib.parse.urlparse("/remote/fs/upload?peer=DaoChienThang&dir=Inbox&name=codex.json")
        fb.handle_fs_upload(h_ok, d_hub, parsed, pool)
        assert h_ok.resp_status == 200, h_ok.resp_body
        assert hub_received["body"] == payload
        assert hub_received["hop_hdr"] == "1"
        assert hub_received["auth"] == "secret-token"
        assert "peer=DaoChienThang" in str(hub_received["path"]) and "hop=1" in str(hub_received["path"])

        # 3) Anti-loop guard rejects hop >= 2
        h_loop = _FakeHandler(payload, extra_headers={"X-Chimera-Relay-Hop": "2"})
        fb.handle_fs_upload(h_loop, d_hub, parsed, pool)
        assert h_loop.resp_status == 400
        assert _json.loads(h_loop.resp_body)["error"] == "max_relay_hops_exceeded"

        # 4) All endpoints unreachable returns structured friendly 502 offline payload
        d_no_hub = _FakeDaemon(include_hub=False)
        pool.invalidate_peer("DaoChienThang")
        h_off = _FakeHandler(payload)
        fb.handle_fs_upload(h_off, d_no_hub, parsed, pool)
        assert h_off.resp_status == 502
        off_json = _json.loads(h_off.resp_body)
        assert off_json["ok"] is False
        assert off_json["offline"] is True
        assert off_json["peer"] == "DaoChienThang"
        assert off_json["error"].startswith("upload_proxy_connect_failed:")
        assert "DaoChienThang" in off_json["user_message"]

        # 5) 1-Tap redesigned File Hub UI exposes all interactive tokens & zero stale defaults
        html = ui.render_remote_html(
            default_peer="DaoChienThang",
            peers=["DaoChienThang", "win-desktop", "svhome"],
        ).decode("utf-8")
        for token in (
            "beamTargetBtnA",
            "beamTargetBtnB",
            "btnBeamQuickUpA",
            "btnBeamQuickUpB",
            "beamPaneFileA",
            "beamPaneFileB",
            "beamDropMaskA",
            "beamDropMaskB",
            "beamOfflineWarn",
            "friendlyBeamError",
            "wakeBeamPeer",
            "setBeamUploadSide",
            "triggerPaneFilePicker",
        ):
            assert token in html, f"missing v42 token: {token}"
    finally:
        hub_srv.shutdown()
        hub_srv.server_close()


def test_v43_glass444_cqp_zero_pop_and_lossless_tile() -> None:
    from chimera_tp.platform import linux_remote_worker as lrw
    from chimera_tp.platform import remote_mobile_ui as ui

    # 1) Full-range BT.709 with a bounded VBV. Delivery is tested separately.
    cmd444 = lrw._build_h264_ffmpeg_cmd("ffmpeg", 1366, 768, 1366, 768, 12000, 30, chroma444=True)
    joined444 = " ".join(cmd444)
    assert "out_color_matrix=bt709:out_range=pc,format=yuv444p" in joined444
    assert "-profile:v high444" in joined444
    assert "-crf 14" in joined444
    assert "vbv-maxrate=9000:vbv-bufsize=2250" in joined444
    assert "fullrange=on:colormatrix=bt709:colorprim=bt709:transfer=bt709" in joined444
    assert "deblock=-1,-1" in joined444
    assert "deblock=1:-1:-1" not in joined444

    # 4:2:0 compatibility path uses explicit BT.709 matrix
    cmd420 = lrw._build_h264_ffmpeg_cmd("ffmpeg", 1366, 768, 1366, 768, 4500, 60, chroma444=False)
    joined420 = " ".join(cmd420)
    assert "out_color_matrix=bt709:out_range=tv,format=yuv420p" in joined420
    assert "colormatrix=bt709:colorprim=bt709:transfer=bt709" in joined420

    # 2) 2D dirty-rect diff localizes small edits tightly (<8% of screen vs full-width band)
    w, h = 640, 360
    base = bytearray(w * h * 4)
    edited = bytearray(base)
    for y in range(100, 116):
        row = y * w * 4
        for x in range(200, 260):
            off = row + x * 4
            edited[off : off + 4] = b"\x20\xd0\x80\xff"
    rects = lrw._diff_dirty_rects(bytes(edited), bytes(base), w, h, cols=8, rows=12)
    assert len(rects) == 1
    rx, ry, rw, rh = rects[0]
    assert rx <= 200 and (rx + rw) >= 260 and ry <= 100 and (ry + rh) >= 116
    assert (rw * rh) < int(w * h * 0.08)

    # 3) UI exposes GLASS-444 single-surface zero-pop logic, ISO avcC 4:4:4 ext, and 1-tap Code 1:1 toggle
    html = ui.render_remote_html(
        default_peer="svhome",
        peers=["svhome", "DaoChienThang", "win-desktop"],
    ).decode("utf-8")
    for token in (
        "btnCodeLossless",
        "chroma444ReadyPromise",
        "h264Is444",
        "_singleSurfaceCrispActive",
        "tileLosslessActive",
        "&lossless=1",
        "prof === 244 ? 3 : 1",
        "desynchronized: false, preserveDrawingBuffer: true",
        "alpha: false, desynchronized: false",
        "redrawLastGlFrame",
        "snapshotGlTo2d",
        "lastWsRxTs",
        "if (liveWs !== ws) return;",
    ):
        assert token in html, f"missing v43 token: {token}"

    # 4) Linux worker handles PLI (0x15) cleanly and remote_ws uses resilient non-fatal sendall + close guard
    import inspect
    import threading
    from chimera_tp.platform import remote_ws as rws

    worker_src = inspect.getsource(lrw.run_stream_mode)
    assert "elif tag == 0x15:" in worker_src
    assert "pli_ev.set()" in worker_src
    assert "stream_h264" in worker_src
    assert "+nobuffer" not in joined444 and "+nobuffer" not in joined420

    assert hasattr(rws, "_sendall_resilient")
    ws_src = inspect.getsource(rws.proxy_ws_to_peer)
    assert "_sendall_resilient" in ws_src
    assert "_prioritize_direct_ws_endpoints" in ws_src
    assert rws._prioritize_direct_ws_endpoints(
        ["http://127.0.0.1:9789", "http://100.116.112.22:9780"]
    ) == ["http://100.116.112.22:9780", "http://127.0.0.1:9789"]
    from chimera_tp.platform.remote_video import FrameWindow
    window = FrameWindow()
    window.sent(65535)
    window.sent(0)
    assert window.in_flight == 2
    assert not window.acknowledge(1)
    assert window.acknowledge(0)
    assert window.in_flight == 0
    # ws_send_frame refuses non-close frames once stop_event is set (zero post-close data race)
    ev = threading.Event()
    ev.set()
    sent_buf: list[bytes] = []

    class _DummySock:
        def sendall(self, data: bytes) -> None:
            sent_buf.append(bytes(data))

    assert rws.ws_send_frame(_DummySock(), 0x2, b"abc", threading.Lock(), stop_event=ev) is False
    assert sent_buf == []
    assert rws.ws_send_frame(_DummySock(), 0x8, b"", threading.Lock(), stop_event=ev) is True
    assert len(sent_buf) == 1





