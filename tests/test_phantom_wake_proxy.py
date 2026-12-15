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


def test_wake_peer_hub_relay_adopts_lockscreen_without_double_wait(tmp_path: Path) -> None:
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hub_hits: list[dict[str, object]] = []

    class _MockHub(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")
            hub_hits.append({"path": self.path, "body": body})
            resp = json.dumps({
                "ok": True,
                "name": "DaoChienThang",
                "mac": "00:d8:61:a9:c6:ee",
                "packets_transmitted": 12,
                "verify_alive": True,
                "alive": True,
                "stage": "os_lockscreen_rdp_ready",
                "rdp_ready": True,
                "ssh_ready": True,
                "reachable_endpoint": "tcp://192.168.1.14:3389",
                "boot_elapsed_s": 4.2,
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    srv = HTTPServer(("127.0.0.1", 0), _MockHub)
    port = int(srv.server_address[1])
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        mesh = MyceliumMeshEngine(chimera_dir=tmp_path / ".chimera", node_name="win-desktop")
        mesh.set_mode("federated", role="workstation", node_name="win-desktop")
        mesh.register_peer(name="svhome", endpoints=[f"http://127.0.0.1:{port}"], role="hub")
        mesh.register_peer(
            name="DaoChienThang",
            endpoints=["http://127.0.0.1:1"],
            role="home_forge",
            lan_ip="127.0.0.1",
            mac="00:d8:61:a9:c6:ee",
            relay_via="svhome",
        )
        t0 = time.monotonic()
        res = mesh.wake_peer(
            name="DaoChienThang",
            broadcast_ip="127.0.0.1",
            port=9,
            relay_via_hub=True,
            verify_alive=True,
            verify_timeout_s=12.0,
        )
        elapsed = time.monotonic() - t0
        assert res["ok"] is True
        assert res["alive"] is True
        assert res["stage"] == "os_lockscreen_rdp_ready"
        assert res["rdp_ready"] is True
        assert res["reachable_endpoint"] == "tcp://192.168.1.14:3389"
        # Must adopt hub result immediately without a second 12s local verify wait
        assert elapsed < 3.0
        assert len(hub_hits) == 1
        assert hub_hits[0]["path"] == "/v1/topology/wake"
    finally:
        srv.shutdown()
        srv.server_close()


def test_wake_peer_rewake_bursts_and_structured_timeout_error(tmp_path: Path) -> None:
    mesh = _make_mesh(tmp_path)
    received: list[bytes] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx:
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(0.05)
        rx_port = int(rx.getsockname()[1])
        stop = threading.Event()

        def _drain() -> None:
            while not stop.is_set():
                try:
                    data, _ = rx.recvfrom(256)
                    received.append(data)
                except socket.timeout:
                    continue
                except OSError:
                    break

        dt = threading.Thread(target=_drain, daemon=True)
        dt.start()
        try:
            t0 = time.monotonic()
            res = mesh.wake_peer(
                name="DaoChienThang",
                broadcast_ip="127.0.0.1",
                port=rx_port,
                burst_count=2,
                burst_interval_s=0.01,
                relay_via_hub=False,
                verify_alive=True,
                verify_timeout_s=0.9,
                verify_interval_s=0.08,
                rewake_interval_s=0.3,
                probe_fn=lambda _n, _cfg: (False, ""),
            )
            elapsed = time.monotonic() - t0
        finally:
            stop.set()
            dt.join(timeout=1.0)

    assert res["ok"] is False
    assert res["alive"] is False
    assert res["stage"] == "offline"
    assert res["error"] == "wol_timeout_peer_offline"
    assert "BIOS" in res["hint"]
    # Initial burst (2) + at least one periodic re-wake burst during verify loop
    assert res["packets_transmitted"] >= 4
    assert len(received) >= 4
    assert elapsed < 2.2


def test_hold_and_wake_surfaces_diagnostics_and_relay_routes_to_hub(tmp_path: Path) -> None:
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer

    mesh = _make_mesh(tmp_path)
    res = mesh.hold_and_wake_peer(
        name="DaoChienThang",
        verify_timeout_s=0.3,
        probe_fn=lambda _n, _cfg: (False, ""),
        wake_fn=lambda _n: {
            "ok": False,
            "mac": "00:d8:61:a9:c6:ee",
            "packets_transmitted": 12,
            "stage": "offline",
            "error": "wol_timeout_peer_offline",
            "hint": "Check BIOS/NIC WoL",
        },
    )
    assert res["ok"] is False
    assert res["error"] == "wol_timeout_peer_offline"
    assert res["packets_transmitted"] == 12
    assert res["mac"] == "00:d8:61:a9:c6:ee"
    assert res["stage"] == "offline"
    assert res["hint"] == "Check BIOS/NIC WoL"

    # Verify relay_to_peer for /v1/topology/hold-and-wake skips sleeping peer's own endpoint and goes directly to Hub
    seen_hub: list[str] = []

    class _HubOnly(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length") or 0)
            _ = self.rfile.read(ln)
            seen_hub.append(self.path)
            resp = json.dumps({"ok": True, "name": "DaoChienThang", "stage": "chimera_ready"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    srv = HTTPServer(("127.0.0.1", 0), _HubOnly)
    hub_port = int(srv.server_address[1])
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        spoke = MyceliumMeshEngine(chimera_dir=tmp_path / ".chimera_spoke", node_name="win-desktop")
        spoke.set_mode("federated", role="workstation", node_name="win-desktop")
        spoke.register_peer(name="svhome", endpoints=[f"http://127.0.0.1:{hub_port}"], role="hub")
        spoke.register_peer(
            name="DaoChienThang",
            # Unroutable TEST-NET-1 endpoint would block 20s if relay_to_peer tried it first!
            endpoints=["http://192.0.2.1:9780"],
            role="home_forge",
            mac="00:d8:61:a9:c6:ee",
            relay_via="svhome",
        )
        t0 = time.monotonic()
        r = spoke.remote_power_control(action="wake", target_peer="DaoChienThang", verify_timeout_s=20.0)
        elapsed = time.monotonic() - t0
        assert r["ok"] is True
        assert r.get("via_hub") == "svhome"
        assert seen_hub == ["/v1/topology/hold-and-wake"]
        assert elapsed < 3.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_remote_power_status_fast_fails_blackhole_endpoint_to_detect_lockscreen(tmp_path: Path) -> None:
    mesh = MyceliumMeshEngine(chimera_dir=tmp_path / ".chimera", node_name="svhome")
    mesh.set_mode("federated", role="hub", node_name="svhome", lan_ip="127.0.0.1")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        fake_rdp_port = int(srv.getsockname()[1])
        mesh.register_peer(
            name="DaoChienThang",
            # Unroutable TEST-NET-1 blackhole simulates offline Tailscale endpoint
            endpoints=["http://192.0.2.1:9780"],
            role="home_forge",
            lan_ip="127.0.0.1",
            mac="00:d8:61:a9:c6:ee",
        )
        orig_probe = mesh._probe_peer_os_ports
        mesh._probe_peer_os_ports = (  # type: ignore[method-assign]
            lambda pcfg, ports=(fake_rdp_port,), timeout_s=0.35: {
                **orig_probe(pcfg, ports=(fake_rdp_port,), timeout_s=timeout_s),
                "os_alive": True,
                "rdp_ready": True,
                "host": "127.0.0.1",
            }
        )
        t0 = time.monotonic()
        st = mesh.remote_power_control(action="status", target_peer="DaoChienThang")
        elapsed = time.monotonic() - t0
    assert st["ok"] is True
    assert st["stage"] == "os_lockscreen_rdp_ready"
    assert st["body"]["rdp_ready"] is True
    # Must complete well under /remote's 4.5s-5.5s timeout (previously blocked 8s-16s!)
    assert elapsed < 3.5
