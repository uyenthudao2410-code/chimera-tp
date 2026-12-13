from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

from chimera_tp.platform.mycelium_mesh import MyceliumMeshEngine
from chimera_tp.platform.phantom_wake_proxy import PhantomRoute, PhantomWakeProxy, parse_route_spec


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_echo_server(port: int, stop_ev: threading.Event) -> threading.Thread:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.settimeout(0.2)
    srv.bind(("127.0.0.1", port))
    srv.listen(16)

    def _run() -> None:
        try:
            while not stop_ev.is_set():
                try:
                    cli, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break

                def _handle(c: socket.socket) -> None:
                    try:
                        c.settimeout(3.0)
                        data = c.recv(4096)
                        if data:
                            c.sendall(b"ECHO:" + data)
                    finally:
                        c.close()

                threading.Thread(target=_handle, args=(cli,), daemon=True).start()
        finally:
            srv.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


def _make_mesh(tmp_path: Path) -> MyceliumMeshEngine:
    mesh = MyceliumMeshEngine(chimera_dir=tmp_path / ".chimera")
    mesh.set_mode("federated", role="hub", node_name="svhome", lan_ip="127.0.0.1")
    mesh.register_peer(
        name="DaoChienThang",
        endpoints=["http://127.0.0.1:9780"],
        role="home_forge",
        lan_ip="127.0.0.1",
        tailscale_ip="127.0.0.1",
        mac="00:d8:61:a9:c6:ee",
    )
    return mesh


def test_parse_route_spec() -> None:
    r1 = parse_route_spec("ssh:100.116.112.22:2222->DaoChienThang:22")
    assert r1.name == "ssh"
    assert r1.listen_host == "100.116.112.22"
    assert r1.listen_port == 2222
    assert r1.peer_name == "DaoChienThang"
    assert r1.target_port == 22
    assert r1.target_host == ""

    r2 = parse_route_spec("127.0.0.1:9788->DaoChienThang:192.168.1.14:9780")
    assert r2.listen_port == 9788
    assert r2.target_host == "192.168.1.14"
    assert r2.target_port == 9780

    with pytest.raises(ValueError):
        parse_route_spec("bad-spec")


def test_phantom_wake_proxy_fast_path(tmp_path: Path) -> None:
    mesh = _make_mesh(tmp_path)
    target_port = _free_port()
    stop_ev = threading.Event()
    _start_echo_server(target_port, stop_ev)

    wakes: list[str] = []
    proxy = PhantomWakeProxy(
        [PhantomRoute("echo", "127.0.0.1", 0, "DaoChienThang", target_port, target_host="127.0.0.1")],
        mesh=mesh,
        fast_connect_timeout_s=0.3,
        wake_timeout_s=5.0,
        poll_interval_s=0.05,
        wake_fn=lambda name: (wakes.append(name) or {"ok": True}),
    ).start()
    try:
        listen_port = proxy.status()["routes"][0]["bound_port"]
        with socket.create_connection(("127.0.0.1", listen_port), timeout=3.0) as cli:
            cli.sendall(b"ping-fast")
            resp = cli.recv(4096)
        assert resp == b"ECHO:ping-fast"
        assert wakes == []
        st = proxy.status()["stats"]
        assert st["fast_path_hits"] == 1
        assert st["cold_wake_hits"] == 0
    finally:
        proxy.stop()
        stop_ev.set()


def test_phantom_wake_proxy_cold_wake_and_coalescing(tmp_path: Path) -> None:
    mesh = _make_mesh(tmp_path)
    target_port = _free_port()
    stop_ev = threading.Event()
    wake_calls: list[str] = []
    wake_lock = threading.Lock()
    server_started = threading.Event()

    def _mock_wake(peer_name: str) -> dict[str, object]:
        with wake_lock:
            wake_calls.append(peer_name)
        if not server_started.is_set():
            server_started.set()

            def _delayed_boot() -> None:
                time.sleep(0.25)
                _start_echo_server(target_port, stop_ev)

            threading.Thread(target=_delayed_boot, daemon=True).start()
        return {"ok": True, "peer": peer_name}

    proxy = PhantomWakeProxy(
        [PhantomRoute("ssh", "127.0.0.1", 0, "DaoChienThang", target_port, target_host="127.0.0.1")],
        mesh=mesh,
        fast_connect_timeout_s=0.12,
        wake_timeout_s=5.0,
        poll_interval_s=0.05,
        wake_cooldown_s=3.0,
        wake_fn=_mock_wake,
    ).start()
    try:
        listen_port = proxy.status()["routes"][0]["bound_port"]
        results: list[bytes] = []
        res_lock = threading.Lock()

        def _client(idx: int) -> None:
            with socket.create_connection(("127.0.0.1", listen_port), timeout=5.0) as cli:
                payload = f"cold-{idx}".encode()
                cli.sendall(payload)
                cli.shutdown(socket.SHUT_WR)
                data = cli.recv(4096)
            with res_lock:
                results.append(data)

        threads = [threading.Thread(target=_client, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=6.0)

        assert sorted(results) == [b"ECHO:cold-0", b"ECHO:cold-1", b"ECHO:cold-2"]
        # Coalesced singleflight: 3 simultaneous callers trigger only 1 WoL burst
        assert len(wake_calls) == 1
        st = proxy.status()["stats"]
        assert st["cold_wake_hits"] >= 1
        assert st["wake_bursts_fired"] == 1
    finally:
        proxy.stop()
        stop_ev.set()


def test_remote_power_control_actions_and_guards(tmp_path: Path) -> None:
    mesh = _make_mesh(tmp_path)

    bad = mesh.remote_power_control(action="rm_rf")
    assert bad["ok"] is False
    assert "disallowed_power_action" in bad["error"]

    st = mesh.remote_power_control(action="status")
    assert st["ok"] is True
    assert st["node_name"] == "svhome"
    assert "active_sessions" in st

    ig_on = mesh.remote_power_control(action="idle_guard", enable_auto_sleep=True)
    assert ig_on["ok"] is True
    assert ig_on["elastic_auto_sleep"] is True

    ig_off = mesh.remote_power_control(action="idle_guard", enable_auto_sleep=False)
    assert ig_off["ok"] is True
    assert ig_off["elastic_auto_sleep"] is False

    locked = []
    lk = mesh.remote_power_control(action="lock", lock_fn=lambda: (locked.append(1) or True))
    assert lk["ok"] is True and lk["locked"] is True and len(locked) == 1

    slept = threading.Event()
    sl = mesh.remote_power_control(
        action="sleep",
        force=True,
        delay_s=0.05,
        sleep_fn=lambda: slept.set(),
    )
    assert sl["ok"] is True
    assert slept.wait(timeout=2.0)

    dry = mesh.remote_power_control(action="sleep", force=True, dry_run=True)
    assert dry["ok"] is True and dry["dry_run"] is True


def test_remote_mobile_pwa_assets_and_js_syntax(tmp_path: Path) -> None:
    import json
    import re
    import shutil
    import struct
    import subprocess
    from chimera_tp.platform.remote_mobile_ui import (
        render_apple_touch_icon_png,
        render_icon_svg,
        render_manifest_json,
        render_remote_html,
    )

    html = render_remote_html(
        default_peer="DaoChienThang",
        rdp_target="100.116.112.22:33890",
        peers=["DaoChienThang", "win-desktop"],
    ).decode("utf-8")
    for marker in (
        'apple-mobile-web-app-capable',
        '/remote/manifest.webmanifest',
        '/remote/apple-touch-icon.png',
        'id="btnWake"',
        'id="btnSleep"',
        'id="btnLock"',
        'id="btnRdp"',
        'id="statusDot"',
        '100.116.112.22:33890',
    ):
        assert marker in html

    # Verify inline JS parses cleanly with node --check if node is installed
    m = re.search(r"<script>(.*)</script>", html, re.S)
    assert m is not None
    if shutil.which("node"):
        js_file = tmp_path / "remote_check.js"
        js_file.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr

    manifest = json.loads(render_manifest_json().decode("utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/remote"

    png = render_apple_touch_icon_png(180)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    w, h = struct.unpack("!II", png[16:24])
    assert (w, h) == (180, 180)

    svg = render_icon_svg().decode("utf-8")
    assert "<svg" in svg and "</svg>" in svg

