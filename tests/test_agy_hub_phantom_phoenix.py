"""Tests for assimilating `agy --hub --hub-port=18318` into CHIMERA PHANTOM-5MS & CHIMERA-PHOENIX."""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import socket
import threading

from chimera_tp.autopilot import OpsConfig
from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.hook_router import HookRouter
from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex
from chimera_tp.omega_spine.phoenix_reincarnation import (
    PhoenixReincarnationEngine,
    _is_loopback_ls_address,
)
from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine
from chimera_tp.omega_spine.streamable_mcp import OmegaHiveStore, StreamableMcpServer
from chimera_tp.phantom_tunnel import PhantomTunnelClient, PhantomTunnelServer


def test_ops_config_includes_agy_hub_phantom_defaults() -> None:
    cfg = OpsConfig()
    assert cfg.agy_hub_port == 18318
    assert cfg.phantom_agy_hub_port == 18328
    assert cfg.phantom_reverse_agy_hub_port == 0
    assert 18318 in cfg.phantom_allowed_ports
    assert 18318 in cfg.phantom_reverse_allowed_ports


def test_phantom_5ms_tunnels_http_and_websocket_upgrade_to_agy_hub_port() -> None:
    """Prove PHANTOM-5MS L4 stream tunnels HTTP + bidirectional WebSocket upgrade cleanly."""

    received: list[bytes] = []

    def _mock_hub_conn(conn: socket.socket) -> None:
        with conn:
            req = conn.recv(4096)
            received.append(req)
            if b"Upgrade: websocket" in req:
                conn.sendall(
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: websocket\r\n"
                    b"Connection: Upgrade\r\n\r\n"
                )
                frame = conn.recv(1024)
                received.append(frame)
                conn.sendall(b"WS_ACK:" + frame)
            else:
                body = b"<!doctype html><title>Antigravity</title>"
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: text/html\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                    + body
                )

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(8)
    hub_port = srv_sock.getsockname()[1]
    stop = threading.Event()

    def _accept_loop() -> None:
        srv_sock.settimeout(0.2)
        while not stop.is_set():
            try:
                c, _ = srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=_mock_hub_conn, args=(c,), daemon=True).start()

    threading.Thread(target=_accept_loop, daemon=True).start()

    pt_srv = PhantomTunnelServer(fallback_port=0, allowed_forward_ports=[hub_port]).start()

    class _OfferHttp(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            ln = int(self.headers.get("Content-Length") or "0")
            offer = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            ack = pt_srv.accept_offer(offer)
            body = json.dumps(ack).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    hsrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OfferHttp)
    threading.Thread(target=hsrv.serve_forever, daemon=True).start()

    pt_cli = PhantomTunnelClient(
        peer_http_base=f"http://127.0.0.1:{hsrv.server_address[1]}",
        peer_udp_ip="127.0.0.1",
        peer_fallback_port=pt_srv.fallback_port,
        forwards={0: hub_port},
        local_test_mode=True,
    ).start_listeners()

    try:
        st = pt_cli.connect(local_test_mode=True, num_sockets=16, spray_count=64, timeout_s=2.5)
        assert st["connected"] is True
        loc_port = pt_cli.bound_ports[hub_port]

        # 1. HTTP GET through encrypted PHANTOM-5MS tunnel
        with socket.create_connection(("127.0.0.1", loc_port), timeout=4.0) as s:
            s.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            resp = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
        assert b"200 OK" in resp and b"<title>Antigravity</title>" in resp

        # 2. Bidirectional WebSocket Upgrade through encrypted PHANTOM-5MS tunnel
        with socket.create_connection(("127.0.0.1", loc_port), timeout=4.0) as ws:
            ws.sendall(
                b"GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                b"Sec-WebSocket-Version: 13\r\n\r\n"
            )
            hs = ws.recv(4096)
            assert b"101 Switching Protocols" in hs
            ws.sendall(b"PING_AGY_HUB")
            reply = ws.recv(4096)
            assert reply == b"WS_ACK:PING_AGY_HUB"
    finally:
        stop.set()
        pt_cli.close()
        pt_srv.close()
        hsrv.shutdown()
        hsrv.server_close()
        srv_sock.close()


def test_phoenix_ephemeral_ls_registry_ssrf_guard_and_zero_secret_leak(tmp_path: Path) -> None:
    assert _is_loopback_ls_address("127.0.0.1:18318") is True
    assert _is_loopback_ls_address("http://localhost:18318") is True
    assert _is_loopback_ls_address("[::1]:18318") is True
    assert _is_loopback_ls_address("10.0.0.5:18318") is False
    assert _is_loopback_ls_address("evil.example:18318") is False
    assert _is_loopback_ls_address("http://127.0.0.1:18318/extra") is False

    calls: list[tuple[str, dict, dict]] = []

    class _MockHubLS(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            ln = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            calls.append((self.path, body, hdrs))
            if self.path.endswith("/UpdateConversation"):
                resp = {"conversation": {"id": body.get("conversationId")}}
            else:
                resp = {"conversation": {"id": "conv-hub-gen2"}}
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args: object) -> None:
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockHubLS)
    ls_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    aka = AkashicCortex(db_path=tmp_path / "akashic.sqlite")
    mn = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    phx = PhoenixReincarnationEngine(db_path=tmp_path / "phoenix.sqlite")
    hive = OmegaHiveStore()
    qs = QuotaShieldEngine()

    try:
        router = HookRouter(cortex=aka, mnemosyne=mn, hive=hive, quota_shield=qs, phoenix=phx)

        # 1. External caller registration blocked by Law #3 OAuth Air-Gap Diode
        ext_reg = phx.register_antigravity_endpoint(
            "conv-ext", f"127.0.0.1:{ls_port}", "secret-csrf-xyz", caller_source="codex"
        )
        assert ext_reg["ok"] is False and ext_reg["oauth_airgap_blocked"] is True

        # 2. Non-loopback SSRF address blocked
        ssrf_reg = phx.register_antigravity_endpoint(
            "conv-ssrf", "192.168.1.99:18318", "secret-csrf-xyz", caller_source="antigravity"
        )
        assert ssrf_reg["ok"] is False and ssrf_reg["reason"] == "non_loopback_ls_address_blocked"

        # 3. Sanctioned Antigravity SessionStart hook registers endpoint in RAM only
        router.handle_event(
            "SessionStart",
            {
                "conversationId": "conv-hub-gen1",
                "workspace": str(tmp_path),
                "lsAddress": f"127.0.0.1:{ls_port}",
                "csrfToken": "ephemeral-csrf-token-999",
                "projectId": "proj-hub",
                "callerSource": "antigravity",
            },
        )

        st = phx.status()
        assert st["registered_ls_endpoints"] == 1
        assert "ephemeral-csrf-token-999" not in json.dumps(st)

        # 4. Reincarnate WITHOUT passing ls_address/csrf_token explicitly -> resolves from RAM & spawns Gen#2
        res = phx.reincarnate_session(
            "conv-hub-gen1",
            str(tmp_path),
            mission="Continue on agy --hub",
            caller_source="antigravity",
            spawn_antigravity=True,
            archive_old=True,
            quota_shield=qs,
        )
        assert res["ok"] is True
        assert res["antigravity_bridge"]["spawned"] is True
        assert res["antigravity_bridge"]["new_conversation_id"] == "conv-hub-gen2"
        assert res["antigravity_bridge"]["old_archived_safely"] is True
        assert phx.status()["stats"]["antigravity_spawns"] == 1
        assert calls[1][2]["x-antigravity-csrf-token"] == "ephemeral-csrf-token-999"
        assert calls[1][1]["projectId"] == "proj-hub"

        # 5. Direct SSRF attempt via explicit ls_address is rejected even for antigravity caller
        bad_res = phx.reincarnate_session(
            "conv-hub-gen1",
            str(tmp_path),
            mission="Try remote SSRF",
            caller_source="antigravity",
            spawn_antigravity=True,
            ls_address="10.0.0.1:18318",
            csrf_token="tok",
            quota_shield=qs,
        )
        assert bad_res["antigravity_bridge"]["spawned"] is False
        assert bad_res["antigravity_bridge"]["reason"] == "non_loopback_ls_address_blocked"
    finally:
        srv.shutdown()
        srv.server_close()
        phx.close()
        aka.close()
        mn.close()
